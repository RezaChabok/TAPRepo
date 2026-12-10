import datetime as dt
import json
import os
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from taprepo_filesystem import secure_output_path

MAX_MANIFEST_BYTES = 64 * 1024
LATEST_MIGRATIONS = {
    "Workspace": "0001_initial",
    "Knowledge": "0001_initial",
    "Target": "0007_alter_site_address_alter_target_address_and_more",
    "Parameter": "0007_site_workspace_alter_site_address_and_more",
}
REQUIRED_TABLES = {
    "Workspace_workspace",
    "Workspace_workspacemembership",
    "Target_target",
    "Parameter_parameter",
    "taprepo_document",
    "taprepo_document_revision",
}


class BackupError(ValueError):
    """An unsafe or invalid backup/restore request."""


def _readonly_connection(path: Path):
    path = Path(path).expanduser().absolute()
    descriptor = None
    connection = None
    try:
        entry = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(entry.st_mode):
            raise BackupError(
                "Database input must be an existing regular file, not a symlink."
            )
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            entry.st_dev,
            entry.st_ino,
        ):
            raise BackupError(
                "Database input changed during secure open; refusing access."
            )
        proc_path = Path(f"/proc/self/fd/{descriptor}")
        if not proc_path.exists():
            raise BackupError(
                "Secure SQLite input requires /proc/self/fd descriptor access."
            )
        uri = f"file:{quote(proc_path.as_posix(), safe='/')}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
        database_path = connection.execute("PRAGMA database_list").fetchone()[2]
        attached = os.stat(database_path)
        if (attached.st_dev, attached.st_ino) != (opened.st_dev, opened.st_ino):
            raise BackupError(
                "SQLite opened a different database than the validated input."
            )
        return connection
    except BackupError:
        if connection is not None:
            connection.close()
        raise
    except (OSError, sqlite3.DatabaseError) as exc:
        if connection is not None:
            connection.close()
        raise BackupError(
            "Database input could not be opened safely as read-only SQLite."
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _verify_connection(connection) -> dict:
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "django_migrations" not in tables or not REQUIRED_TABLES.issubset(tables):
            raise BackupError("The database is not a complete TAPRepo v2 database.")
        applied = {
            (app, name)
            for app, name in connection.execute(
                "SELECT app, name FROM django_migrations"
            )
        }
        if not all((app, name) in applied for app, name in LATEST_MIGRATIONS.items()):
            raise BackupError(
                "The database schema is legacy or incomplete; migrate it explicitly first."
            )
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise BackupError("SQLite integrity verification failed.")
        return {
            "integrity": integrity,
            "schema_version": 1,
            "migrations": [
                {"app": app, "name": name}
                for app, name in sorted(applied)
                if app in LATEST_MIGRATIONS
            ],
        }
    except sqlite3.DatabaseError as exc:
        raise BackupError("The SQLite database could not be verified.") from exc


def verify_database(path: Path) -> dict:
    try:
        with closing(_readonly_connection(path)) as connection:
            return _verify_connection(connection)
    except BackupError:
        raise
    except sqlite3.DatabaseError as exc:
        raise BackupError("The SQLite database could not be verified.") from exc


def _validate_new_path(path: Path) -> Path:
    try:
        path = secure_output_path(path)
    except ValueError as exc:
        raise BackupError(
            "Output directory is not safe for private backup creation."
        ) from exc
    if path.exists() or path.is_symlink():
        raise BackupError(f"Refusing to overwrite an existing output path: {path.name}")
    return path


def _new_temp(path: Path):
    descriptor, name = tempfile.mkstemp(
        prefix=f".{path.name}.taprepo-", dir=path.parent
    )
    temp_path = Path(name)
    try:
        os.fchmod(descriptor, 0o600)
        os.close(descriptor)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _publish_without_overwrite(temp_path: Path, output_path: Path):
    os.link(temp_path, output_path)
    temp_path.unlink()


def _backup_sqlite(source, destination_path: Path):
    with closing(sqlite3.connect(destination_path)) as destination:
        source.backup(destination, pages=256, sleep=0.01)
        destination.commit()


def backup_database(source_path: Path, output_path: Path) -> dict:
    source_path = source_path.expanduser().absolute()
    output_path = _validate_new_path(output_path)
    manifest_path = Path(str(output_path) + ".manifest.json")
    manifest_path = _validate_new_path(manifest_path)

    db_temp = None
    manifest_temp = None
    published_db = False
    source_connection = None
    try:
        db_temp = _new_temp(output_path)
        manifest_temp = _new_temp(manifest_path)
        source_connection = _readonly_connection(source_path)
        source_manifest = _verify_connection(source_connection)
        _backup_sqlite(source_connection, db_temp)
        verified = verify_database(db_temp)
        manifest = {
            "application": "TAPRepo",
            "format_version": 1,
            "created_at": dt.datetime.now(dt.UTC).isoformat(),
            "integrity": verified["integrity"],
            "sqlite_version": sqlite3.sqlite_version,
            "migrations": verified["migrations"],
        }
        with manifest_temp.open("w", encoding="utf-8") as file:
            json.dump(manifest, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())

        _publish_without_overwrite(db_temp, output_path)
        published_db = True
        _publish_without_overwrite(manifest_temp, manifest_path)
        return {
            "backup": str(output_path),
            "manifest": str(manifest_path),
            "integrity": verified["integrity"],
            "migrations": len(source_manifest["migrations"]),
        }
    except Exception:
        if published_db:
            output_path.unlink(missing_ok=True)
        raise
    finally:
        if source_connection is not None:
            source_connection.close()
        if db_temp is not None:
            db_temp.unlink(missing_ok=True)
        if manifest_temp is not None:
            manifest_temp.unlink(missing_ok=True)


def _read_manifest_bounded(manifest_path: Path) -> bytes | None:
    try:
        entry = os.stat(manifest_path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BackupError("Backup manifest could not be inspected safely.") from exc
    if not stat.S_ISREG(entry.st_mode):
        raise BackupError("Backup manifest must be a regular file.")
    if entry.st_size > MAX_MANIFEST_BYTES:
        raise BackupError("Backup manifest exceeds the maximum size.")

    descriptor = None
    try:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open(manifest_path, flags)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            entry.st_dev,
            entry.st_ino,
        ):
            raise BackupError("Backup manifest changed during secure open.")
        if opened.st_size > MAX_MANIFEST_BYTES:
            raise BackupError("Backup manifest exceeds the maximum size.")

        chunks = []
        total = 0
        while total <= MAX_MANIFEST_BYTES:
            chunk = os.read(descriptor, min(8192, MAX_MANIFEST_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_MANIFEST_BYTES:
            raise BackupError("Backup manifest exceeds the maximum size.")
        return b"".join(chunks)
    except BackupError:
        raise
    except OSError as exc:
        raise BackupError("Backup manifest could not be read safely.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _verify_manifest(backup_path: Path):
    manifest_path = Path(str(backup_path) + ".manifest.json")
    manifest_bytes = _read_manifest_bounded(manifest_path)
    if manifest_bytes is None:
        return
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise BackupError("Backup manifest is invalid.") from exc
    if not isinstance(manifest, dict):
        raise BackupError("Backup manifest must contain a JSON object.")
    if (
        not isinstance(manifest.get("application"), str)
        or manifest["application"] != "TAPRepo"
        or type(manifest.get("format_version")) is not int
        or manifest["format_version"] != 1
    ):
        raise BackupError("Backup manifest format is unsupported.")


def restore_database(
    input_path: Path, output_path: Path | None, *, dry_run: bool = False
) -> dict:
    input_path = input_path.expanduser().absolute()
    source_connection = _readonly_connection(input_path)
    try:
        verified = _verify_connection(source_connection)
        _verify_manifest(input_path)
        if dry_run:
            return {
                "status": "valid",
                "integrity": verified["integrity"],
                "output": None,
            }
        if output_path is None:
            raise BackupError("Specify --output for a non-dry-run restore.")
        output_path = _validate_new_path(output_path)

        temp_path = _new_temp(output_path)
        published = False
        try:
            _backup_sqlite(source_connection, temp_path)
            copied = verify_database(temp_path)
            _publish_without_overwrite(temp_path, output_path)
            published = True
            return {
                "status": "restored",
                "integrity": copied["integrity"],
                "output": str(output_path),
            }
        except Exception:
            if published:
                output_path.unlink(missing_ok=True)
            raise
        finally:
            temp_path.unlink(missing_ok=True)
    finally:
        source_connection.close()
