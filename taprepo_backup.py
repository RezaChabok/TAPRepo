import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from taprepo_filesystem import secure_output_path

MAX_MANIFEST_BYTES = 64 * 1024
ARTIFACT_NAME_PATTERN = re.compile(r"^[0-9a-f]{32}$")
LATEST_MIGRATIONS = {
    "Workspace": "0002_engagement_engagementevent_and_more",
    "Knowledge": "0002_document_engagement_document_finding_document_target_and_more",
    "Target": "0010_vulnerability_finding_confidence_range",
    "Parameter": "0007_site_workspace_alter_site_address_and_more",
}
REQUIRED_TABLES = {
    "Workspace_workspace",
    "Workspace_workspacemembership",
    "Workspace_engagement",
    "Workspace_engagementevent",
    "Target_target",
    "Target_engagementtarget",
    "Target_evidenceartifact",
    "Parameter_parameter",
    "taprepo_document",
    "taprepo_document_revision",
}
PREVIOUS_LATEST_MIGRATIONS = {
    "Workspace": "0001_initial",
    "Knowledge": "0001_initial",
    "Target": "0007_alter_site_address_alter_target_address_and_more",
    "Parameter": "0007_site_workspace_alter_site_address_and_more",
}
PREVIOUS_REQUIRED_TABLES = {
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
        if "django_migrations" not in tables:
            raise BackupError("The database does not have TAPRepo migration history.")
        applied = {
            (app, name)
            for app, name in connection.execute(
                "SELECT app, name FROM django_migrations"
            )
        }
        is_current = REQUIRED_TABLES.issubset(tables) and all(
            (app, name) in applied for app, name in LATEST_MIGRATIONS.items()
        )
        is_previous = PREVIOUS_REQUIRED_TABLES.issubset(tables) and all(
            (app, name) in applied for app, name in PREVIOUS_LATEST_MIGRATIONS.items()
        )
        if not is_current and not is_previous:
            raise BackupError(
                "The database schema is unsupported or incomplete; migrate it on a disposable copy first."
            )
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise BackupError("SQLite integrity verification failed.")
        return {
            "integrity": integrity,
            "schema_version": 2 if is_current else 1,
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


def _artifact_root(*, create=False) -> Path:
    configured = os.environ.get("TAPREPO_ARTIFACT_ROOT")
    environment_file = Path(__file__).resolve().parent / "API" / ".env"
    if not configured and environment_file.is_file():
        from decouple import Config, RepositoryEnv

        configured = Config(RepositoryEnv(str(environment_file)))(
            "TAPREPO_ARTIFACT_ROOT", default=None
        )
    root = Path(configured).expanduser() if configured else (
        Path.home() / ".local" / "share" / "taprepo" / "artifacts"
    )
    if not root.is_absolute():
        raise BackupError("TAPREPO_ARTIFACT_ROOT must be an absolute path or use ~ for the home directory.")
    root = Path(os.path.abspath(root))
    if not root.exists() and not root.is_symlink() and create:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        info = root.lstat()
    except FileNotFoundError as exc:
        raise BackupError("Private artifact storage is missing.") from exc
    uid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or info.st_uid != uid
        or info.st_mode & 0o077
    ):
        raise BackupError("Artifact storage must be a private directory owned by the current user.")
    return root


def _artifact_rows(connection):
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "Target_evidenceartifact" not in tables:
            return {}
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(Target_evidenceartifact)")
        }
        mode_column = "storage_mode" if "storage_mode" in columns else "'upload'"
        rows = connection.execute(
            f"SELECT file, sha256, size_bytes, {mode_column} "
            "FROM Target_evidenceartifact ORDER BY id"
        ).fetchall()
    except sqlite3.DatabaseError as exc:
        raise BackupError("The artifact table could not be read from this TAPRepo database.") from exc
    result = {}
    for name, digest, size, mode in rows:
        if mode == "local":
            if name not in ("", None):
                raise BackupError("A local artifact reference has a private storage name.")
            continue
        if mode != "upload":
            raise BackupError("An artifact has an unknown storage mode.")
        if not isinstance(name, str) or not ARTIFACT_NAME_PATTERN.fullmatch(name):
            raise BackupError("An artifact has an invalid private storage name.")
        if name in result or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise BackupError("Artifact metadata is invalid or duplicated.")
        if type(size) is not int or size < 0 or size > 50 * 1024 * 1024:
            raise BackupError("Artifact size metadata is invalid.")
        result[name] = (digest, size)
    return result


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _build_artifact_archive(connection, archive_path: Path) -> tuple[Path | None, str | None, int]:
    entries = _artifact_rows(connection)
    if not entries:
        return None, None, 0
    root = _artifact_root()
    temp_path = _new_temp(archive_path)
    try:
        with zipfile.ZipFile(temp_path, mode="w", compression=zipfile.ZIP_STORED) as archive:
            for name, (expected_digest, expected_size) in entries.items():
                path = root / name
                try:
                    before = path.lstat()
                    descriptor = os.open(
                        path,
                        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                    )
                except OSError as exc:
                    raise BackupError("A private artifact file is missing or unsafe.") from exc
                try:
                    opened = os.fstat(descriptor)
                    if (
                        not stat.S_ISREG(opened.st_mode)
                        or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                        or opened.st_uid != (os.geteuid() if hasattr(os, "geteuid") else os.getuid())
                        or opened.st_mode & 0o077
                    ):
                        raise BackupError("A private artifact file is not safely stored.")
                    info = zipfile.ZipInfo(name)
                    info.external_attr = (stat.S_IFREG | 0o600) << 16
                    digest = hashlib.sha256()
                    size = 0
                    with archive.open(info, mode="w") as archived:
                        while chunk := os.read(descriptor, 1024 * 1024):
                            archived.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    if digest.hexdigest() != expected_digest or size != expected_size:
                        raise BackupError("An artifact file does not match its saved hash and size.")
                finally:
                    os.close(descriptor)
        with temp_path.open("rb+") as file:
            os.fsync(file.fileno())
        archive_digest, _ = _hash_file(temp_path)
        return temp_path, archive_digest, len(entries)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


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
    artifact_archive_path = Path(str(output_path) + ".artifacts.zip")

    db_temp = None
    manifest_temp = None
    artifact_temp = None
    published_db = False
    published_artifact_archive = False
    published_manifest = False
    source_connection = None
    try:
        db_temp = _new_temp(output_path)
        manifest_temp = _new_temp(manifest_path)
        source_connection = _readonly_connection(source_path)
        _verify_connection(source_connection)
        _backup_sqlite(source_connection, db_temp)
        verified = verify_database(db_temp)
        with closing(_readonly_connection(db_temp)) as snapshot_connection:
            artifact_entries = _artifact_rows(snapshot_connection)
            artifact_archive_path = _validate_new_path(artifact_archive_path)
            archive_digest = None
            if artifact_entries:
                artifact_temp, archive_digest, _ = _build_artifact_archive(
                    snapshot_connection, artifact_archive_path
                )
        manifest = {
            "application": "TAPRepo",
            "format_version": 1,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "integrity": verified["integrity"],
            "sqlite_version": sqlite3.sqlite_version,
            "migrations": verified["migrations"],
            "artifacts": {
                "count": len(artifact_entries),
                "archive": artifact_archive_path.name if artifact_entries else None,
                "sha256": archive_digest,
            },
        }
        with manifest_temp.open("w", encoding="utf-8") as file:
            json.dump(manifest, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())

        _publish_without_overwrite(db_temp, output_path)
        published_db = True
        if artifact_temp is not None:
            _publish_without_overwrite(artifact_temp, artifact_archive_path)
            published_artifact_archive = True
        _publish_without_overwrite(manifest_temp, manifest_path)
        published_manifest = True
        return {
            "backup": str(output_path),
            "manifest": str(manifest_path),
            "artifacts": str(artifact_archive_path) if published_artifact_archive else None,
            "artifact_count": len(artifact_entries),
            "integrity": verified["integrity"],
            "migrations": len(verified["migrations"]),
        }
    except Exception:
        if published_manifest:
            manifest_path.unlink(missing_ok=True)
        if published_artifact_archive:
            artifact_archive_path.unlink(missing_ok=True)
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
        if artifact_temp is not None:
            artifact_temp.unlink(missing_ok=True)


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
    return manifest


def _open_pinned_file(path: Path):
    try:
        before = path.lstat()
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
        opened = os.fstat(descriptor)
    except OSError as exc:
        raise BackupError("Artifact archive could not be opened safely.") from exc
    if not stat.S_ISREG(opened.st_mode) or stat.S_ISLNK(before.st_mode) or (
        before.st_dev,
        before.st_ino,
    ) != (opened.st_dev, opened.st_ino):
        os.close(descriptor)
        raise BackupError("Artifact archive must be an unchanged regular file.")
    return os.fdopen(descriptor, "rb")


def _verify_artifact_archive(connection, backup_path: Path, manifest):
    entries = _artifact_rows(connection)
    if manifest is None or "artifacts" not in manifest:
        if entries:
            raise BackupError("This backup has artifact records but no companion artifact archive.")
        return None

    metadata = manifest["artifacts"]
    if not isinstance(metadata, dict) or type(metadata.get("count")) is not int:
        raise BackupError("Artifact archive metadata is invalid.")
    if metadata["count"] != len(entries):
        raise BackupError("Artifact archive metadata does not match the database.")
    archive_name = metadata.get("archive")
    expected_digest = metadata.get("sha256")
    if not entries:
        if archive_name is not None or expected_digest is not None:
            raise BackupError("An empty artifact set must not name an archive.")
        return None
    expected_name = backup_path.name + ".artifacts.zip"
    if archive_name != expected_name or not isinstance(expected_digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_digest
    ):
        raise BackupError("Artifact archive reference is invalid.")
    archive_path = backup_path.parent / expected_name
    with _open_pinned_file(archive_path) as archive_file:
        digest = hashlib.sha256()
        while chunk := archive_file.read(1024 * 1024):
            digest.update(chunk)
        if digest.hexdigest() != expected_digest:
            raise BackupError("Artifact archive hash verification failed.")
        archive_file.seek(0)
        try:
            with zipfile.ZipFile(archive_file, "r") as archive:
                infos = archive.infolist()
                names = [info.filename for info in infos]
                if len(names) != len(entries) or set(names) != set(entries):
                    raise BackupError("Artifact archive contents do not match the database.")
                for info in infos:
                    if not ARTIFACT_NAME_PATTERN.fullmatch(info.filename):
                        raise BackupError("Artifact archive contains an unsafe filename.")
                    mode = info.external_attr >> 16
                    if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                        raise BackupError("Artifact archive may contain regular files only.")
                    expected_file_hash, expected_size = entries[info.filename]
                    if info.file_size != expected_size:
                        raise BackupError("An archived artifact size does not match the database.")
                    file_hash = hashlib.sha256()
                    size = 0
                    with archive.open(info, "r") as content:
                        while chunk := content.read(1024 * 1024):
                            file_hash.update(chunk)
                            size += len(chunk)
                    if size != expected_size or file_hash.hexdigest() != expected_file_hash:
                        raise BackupError("An archived artifact failed hash verification.")
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            raise BackupError("Artifact archive is invalid or could not be read.") from exc
    return archive_path


def _restore_artifacts(connection, archive_path: Path | None) -> list[Path]:
    entries = _artifact_rows(connection)
    if not entries:
        return []
    if archive_path is None:
        raise BackupError("Artifact files are missing from this backup.")
    root = _artifact_root(create=True)
    created = []
    try:
        with _open_pinned_file(archive_path) as archive_file:
            with zipfile.ZipFile(archive_file, "r") as archive:
                for name, (expected_digest, expected_size) in entries.items():
                    destination = root / name
                    if destination.exists() or destination.is_symlink():
                        try:
                            info = destination.lstat()
                            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                                raise BackupError("An existing artifact destination is unsafe.")
                            with _open_pinned_file(destination) as existing_file:
                                opened = os.fstat(existing_file.fileno())
                                if opened.st_uid != (os.geteuid() if hasattr(os, "geteuid") else os.getuid()):
                                    raise BackupError("An existing artifact destination is not user-owned.")
                                digest = hashlib.sha256()
                                current_size = 0
                                while chunk := existing_file.read(1024 * 1024):
                                    digest.update(chunk)
                                    current_size += len(chunk)
                                current_hash = digest.hexdigest()
                        except OSError as exc:
                            raise BackupError("An existing artifact destination is unsafe.") from exc
                        if (
                            stat.S_ISLNK(info.st_mode)
                            or not stat.S_ISREG(info.st_mode)
                            or info.st_mode & 0o077
                            or current_hash != expected_digest
                            or current_size != expected_size
                        ):
                            raise BackupError("Restore would overwrite a different existing artifact.")
                        continue
                    temp_path = _new_temp(destination)
                    try:
                        digest = hashlib.sha256()
                        size = 0
                        with archive.open(name, "r") as source, temp_path.open("wb") as target:
                            while chunk := source.read(1024 * 1024):
                                target.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                            target.flush()
                            os.fsync(target.fileno())
                        if size != expected_size or digest.hexdigest() != expected_digest:
                            raise BackupError("An artifact changed while it was being restored.")
                        os.chmod(temp_path, 0o600)
                        _publish_without_overwrite(temp_path, destination)
                        created.append(destination)
                    finally:
                        temp_path.unlink(missing_ok=True)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return created


def restore_database(
    input_path: Path, output_path: Path | None, *, dry_run: bool = False
) -> dict:
    input_path = input_path.expanduser().absolute()
    source_connection = _readonly_connection(input_path)
    try:
        verified = _verify_connection(source_connection)
        manifest = _verify_manifest(input_path)
        artifact_archive = _verify_artifact_archive(source_connection, input_path, manifest)
        artifact_count = len(_artifact_rows(source_connection))
        if dry_run:
            return {
                "status": "valid",
                "integrity": verified["integrity"],
                "artifact_count": artifact_count,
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
            _restore_artifacts(source_connection, artifact_archive)
            return {
                "status": "restored",
                "integrity": copied["integrity"],
                "artifact_count": artifact_count,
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
