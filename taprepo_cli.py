"""Local-first TAPRepo command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
import stat
import sys
from pathlib import Path
from urllib.parse import quote


REPOSITORY_ROOT = Path(__file__).resolve().parent
API_ROOT = REPOSITORY_ROOT / "API"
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


class CliError(Exception):
    """An expected, user-actionable command error."""


def database_path() -> Path:
    configured = os.environ.get("TAPREPO_DB_PATH")
    if configured:
        requested = Path(configured).expanduser()
    else:
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        requested = data_home / "taprepo" / "taprepo.sqlite3"
    # Keep symlinks visible so secure initialization can reject them rather than
    # silently resolving them to a different database pathname.
    return Path(os.path.abspath(requested))


def _open_secure_parent(path: Path, *, create: bool) -> tuple[int, Path]:
    """Open a private parent directory without following any path symlink."""
    if (
        os.name != "posix"
        or not hasattr(os, "O_NOFOLLOW")
        or os.open not in getattr(os, "supports_dir_fd", set())
        or os.mkdir not in getattr(os, "supports_dir_fd", set())
    ):
        raise CliError("Secure database paths require POSIX no-follow directory support.")

    path = Path(os.path.abspath(path.expanduser()))
    if not path.name:
        raise CliError("Database path must name a file.")

    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | os.O_NOFOLLOW
    )
    try:
        parent_fd = os.open(os.sep, directory_flags)
    except OSError as exc:
        raise CliError("Could not securely open the filesystem root.") from exc

    uid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
    components = path.parent.parts[1:]
    try:
        for index, component in enumerate(components):
            is_final_parent = index == len(components) - 1
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=parent_fd)
                except FileExistsError:
                    pass
            try:
                next_fd = os.open(component, directory_flags, dir_fd=parent_fd)
            except OSError as exc:
                raise CliError("Database parent must contain only real directories, not symlinks.") from exc

            info = os.fstat(next_fd)
            if not stat.S_ISDIR(info.st_mode):
                os.close(next_fd)
                raise CliError("Database parent path contains a non-directory component.")
            writable_by_others = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            if is_final_parent:
                if info.st_uid != uid or writable_by_others:
                    os.close(next_fd)
                    raise CliError(
                        "Database parent must be owned by the current user and not group/world writable."
                    )
            elif writable_by_others and not (info.st_mode & stat.S_ISVTX):
                os.close(next_fd)
                raise CliError("Database path has an unsafe group/world-writable ancestor.")

            os.close(parent_fd)
            parent_fd = next_fd
        if not components:
            info = os.fstat(parent_fd)
            if info.st_uid != uid or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise CliError(
                    "Database parent must be owned by the current user and not group/world writable."
                )
        return parent_fd, path
    except Exception:
        os.close(parent_fd)
        raise


def _open_database_file(path: Path, parent_fd: int, *, create: bool) -> tuple[int, bool]:
    """Open a regular owned database, or exclusively create a private new one."""
    try:
        entry = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        if not create:
            raise CliError("Database does not exist; run 'taprepo init' first.")
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | os.O_NOFOLLOW
        )
        try:
            descriptor = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
        except FileExistsError as exc:
            raise CliError("Database path appeared during initialization; refusing the race.") from exc
        except OSError as exc:
            raise CliError("Could not create the database file securely.") from exc
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            os.close(descriptor)
            raise CliError("Could not set private permissions on the new database file.")
        return descriptor, True
    except OSError as exc:
        raise CliError("Could not inspect the database path safely.") from exc

    uid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
    if not stat.S_ISREG(entry.st_mode) or entry.st_uid != uid:
        raise CliError("Database path must be a regular file owned by the current user.")
    if entry.st_mode & 0o077:
        raise CliError("Database file permissions must be private (0600 or stricter).")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW
    try:
        descriptor = os.open(path.name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise CliError("Database path changed or is a symbolic link; refusing access.") from exc
    opened = os.fstat(descriptor)
    if (
        not stat.S_ISREG(opened.st_mode)
        or opened.st_uid != uid
        or opened.st_mode & 0o077
        or (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino)
    ):
        os.close(descriptor)
        raise CliError("Database path changed during validation; refusing access.")
    return descriptor, False


def _readonly_connection(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(path.as_posix(), safe='/')}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=1.0)


def inspect_database(path: Path, *, check_integrity: bool = True) -> dict:
    result = {
        "path": str(path),
        "exists": path.exists() or path.is_symlink(),
        "initialized": False,
        "integrity": "not_checked",
        "state": "missing",
    }
    if path.is_symlink():
        result["state"] = "unrecognized"
        return result
    if not result["exists"]:
        return result
    if not path.is_file() or path.stat().st_size == 0:
        result["state"] = "unrecognized"
        return result

    try:
        with _readonly_connection(path) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "django_migrations" not in tables:
                result["state"] = "unrecognized"
                return result
            applied = {
                (app, name)
                for app, name in connection.execute(
                    "SELECT app, name FROM django_migrations"
                )
            }
            complete = all((app, name) in applied for app, name in LATEST_MIGRATIONS.items())
            result["initialized"] = complete and REQUIRED_TABLES.issubset(tables)
            result["state"] = "initialized" if result["initialized"] else "legacy_or_incomplete"
            if check_integrity:
                result["integrity"] = connection.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.DatabaseError:
        result["state"] = "unrecognized"
    return result


def fts5_available() -> bool:
    try:
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE VIRTUAL TABLE taprepo_fts_probe USING fts5(content)")
        return True
    except sqlite3.DatabaseError:
        return False


def emit(data, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    elif isinstance(data, str):
        print(data)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def configure_django(path: Path) -> None:
    if str(API_ROOT) not in sys.path:
        sys.path.insert(0, str(API_ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "API.settings")
    os.environ["TAPREPO_DB_PATH"] = str(path)
    # The local CLI does not issue or verify tokens. This per-process key keeps
    # local ORM use independent of API credentials and is never persisted.
    if not os.environ.get("SECRET_KEY"):
        os.environ["SECRET_KEY"] = secrets.token_urlsafe(48)
    import django

    django.setup()


def ensure_initialized(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        raise CliError(f"Database is not initialized; run 'taprepo init' ({path}).")
    parent_fd, path = _open_secure_parent(path, create=False)
    try:
        database_fd, _ = _open_database_file(path, parent_fd, create=False)
        os.close(database_fd)
    finally:
        os.close(parent_fd)

    state = inspect_database(path, check_integrity=False)
    if not state["initialized"]:
        raise CliError(
            "Database is not a verified current TAPRepo database. Refusing implicit use; "
            "back it up and inspect or migrate it explicitly."
        )


def command_init(args) -> int:
    path = database_path()
    parent_fd, path = _open_secure_parent(path, create=True)
    try:
        database_fd, created = _open_database_file(path, parent_fd, create=True)
        try:
            if not created:
                state = inspect_database(path)
                if state["initialized"] and state["integrity"] == "ok":
                    emit({"status": "already_initialized", "database": str(path)}, args.json)
                    return 0
                raise CliError(
                    "Refusing to initialize an existing unrecognized, legacy, or incomplete database. "
                    "Back it up and inspect or migrate it explicitly."
                )

            old_umask = os.umask(0o077)
            try:
                configure_django(path)
                from django.core.management import call_command

                call_command("migrate", interactive=False, verbosity=0)
            finally:
                os.umask(old_umask)

            os.fchmod(database_fd, stat.S_IRUSR | stat.S_IWUSR)
            state = inspect_database(path)
            if not state["initialized"] or state["integrity"] != "ok":
                raise CliError("The initialized database failed its integrity or schema verification.")
            emit({"status": "initialized", "database": str(path)}, args.json)
            return 0
        finally:
            os.close(database_fd)
    finally:
        os.close(parent_fd)


def command_doctor(args) -> int:
    path = database_path()
    state = inspect_database(path)
    report = {
        "status": "ok" if state["initialized"] and state["integrity"] == "ok" else state["state"],
        "python": sys.version.split()[0],
        "sqlite": {"version": sqlite3.sqlite_version, "fts5": fts5_available()},
        "database": state,
        "offline_mode": True,
    }
    emit(report, args.json)
    return 0 if state["state"] in {"initialized", "missing"} else 1


def _load_models(path: Path):
    ensure_initialized(path)
    configure_django(path)
    from Workspace.models import Workspace
    from Target.models import Target
    from Parameter.models import Parameter

    return Workspace, Target, Parameter


def resolve_workspace(Workspace, workspace_id: int | None):
    workspaces = Workspace.objects.filter(is_quarantined=False)
    if workspace_id is not None:
        try:
            return workspaces.get(pk=workspace_id)
        except Workspace.DoesNotExist as exc:
            raise CliError("The selected workspace does not exist or is quarantined.") from exc
    candidates = list(workspaces.order_by("pk")[:2])
    if not candidates:
        raise CliError("No local workspace exists; create one with 'taprepo workspace create'.")
    if len(candidates) > 1:
        raise CliError("More than one workspace exists; select one with --workspace ID.")
    return candidates[0]


def command_workspace(args) -> int:
    path = database_path()
    Workspace, _, _ = _load_models(path)
    if args.workspace_command == "list":
        rows = list(
            Workspace.objects.order_by("is_quarantined", "name", "pk").values(
                "id", "name", "is_quarantined", "created_at"
            )
        )
        emit(rows, args.json)
        return 0
    if args.workspace_command == "create":
        name = args.name.strip()
        if not name or len(name) > 128:
            raise CliError("Workspace name must contain 1–128 characters.")
        workspace = Workspace.objects.create(name=name)
        emit({"id": workspace.pk, "name": workspace.name, "is_quarantined": False}, args.json)
        return 0
    raise CliError("Choose a workspace command.")


def command_target(args) -> int:
    Workspace, Target, _ = _load_models(database_path())
    from django.db.models import Prefetch
    from Target.models import Site as TargetSite
    from Target.serializers import TargetSerializer, TargetWriteSerializer
    from Target.services import save_target

    workspace = resolve_workspace(Workspace, args.workspace)
    if args.target_command == "add":
        payload = {
            "address": args.address,
            "relationship_mode": args.relationship_mode,
        }
        for name in ("name", "behind_cdn"):
            value = getattr(args, name)
            if value is not None:
                payload[name] = value
        for cli_name, field_name in (
            ("subdomain", "subdomains"),
            ("ip", "ips"),
            ("cidr", "cidrs"),
            ("asn", "asns"),
        ):
            values = getattr(args, cli_name)
            if values:
                payload[field_name] = values
        serializer = TargetWriteSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        target, created = save_target(serializer.validated_data, workspace=workspace)
        result = {"created": created, "target": TargetSerializer(target).data}
        emit(result, args.json)
        return 0
    queryset = (
        Target.objects.filter(workspace=workspace)
        .prefetch_related(
            "subdomains", "ips", "cidrs", "asns", "vulnerabilities",
            Prefetch(
                "SubSite",
                queryset=TargetSite.objects.filter(workspace=workspace).prefetch_related(
                    "subdomains", "ips", "cidrs", "asns", "vulnerabilities",
                ),
            ),
        )
        .order_by("pk")[: args.limit]
    )
    emit(TargetSerializer(queryset, many=True).data, args.json)
    return 0


def command_parameter(args) -> int:
    Workspace, _, Parameter = _load_models(database_path())
    from django.db.models import Count, Prefetch, Q
    from Parameter.models import Site as ParameterSite
    from Parameter.serializers import ParameterSerializer, ParameterWriteSerializer
    from Parameter.services import store_parameters

    workspace = resolve_workspace(Workspace, args.workspace)
    if args.parameter_command == "add":
        payload = {"name": args.name[0]} if len(args.name) == 1 else {
            "params": [{"name": name} for name in args.name]
        }
        if args.site:
            payload["site"] = args.site
        if args.type:
            payload["type"] = args.type
        serializer = ParameterWriteSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        records = store_parameters(
            values["names"],
            workspace=workspace,
            site_address=values.get("site"),
            type_name=values.get("type"),
        )
        emit(ParameterSerializer(records, many=True).data, args.json)
        return 0

    queryset = (
        Parameter.objects.filter(workspace=workspace)
        .annotate(
            site_count=Count(
                "site",
                filter=Q(site__workspace=workspace),
                distinct=True,
            ),
        )
        .prefetch_related(
            Prefetch("site", queryset=ParameterSite.objects.filter(workspace=workspace)),
            "type",
        )
    )
    if args.site:
        queryset = queryset.filter(site__workspace=workspace, site__address=args.site)
    if args.type:
        queryset = queryset.filter(type__name=args.type)
    queryset = queryset.distinct()
    if args.top is not None:
        if not 0 <= args.top <= 10000:
            raise CliError("--top must be between 0 and 10000.")
        queryset = queryset.order_by("-site_count", "name")[: args.top]
    else:
        queryset = queryset.order_by("name")[: args.limit]
    emit(ParameterSerializer(queryset, many=True).data, args.json)
    return 0


def read_text_file(input_path: str):
    from Knowledge.services import MAX_DOCUMENT_BYTES

    path = Path(input_path).expanduser()
    if path.is_symlink():
        raise CliError("Symbolic-link inputs are not accepted.")
    try:
        resolved = path.resolve(strict=True)
        before = resolved.stat(follow_symlinks=False)
    except (OSError, RuntimeError) as exc:
        raise CliError("The requested input file does not exist or cannot be accessed.") from exc
    if not stat.S_ISREG(before.st_mode) or resolved.suffix.lower() not in {".txt", ".md"}:
        raise CliError("Only regular UTF-8 .txt and .md files are supported.")
    if before.st_size > MAX_DOCUMENT_BYTES:
        raise CliError(f"Input file exceeds the {MAX_DOCUMENT_BYTES}-byte limit.")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(resolved, flags)
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
        ):
            raise CliError("Input file changed during secure open; refusing access.")

        chunks = []
        total = 0
        while total <= MAX_DOCUMENT_BYTES:
            chunk = os.read(descriptor, min(64 * 1024, MAX_DOCUMENT_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_DOCUMENT_BYTES:
            raise CliError(f"Input file exceeds the {MAX_DOCUMENT_BYTES}-byte limit.")
        raw = b"".join(chunks)
    except CliError:
        raise
    except OSError as exc:
        raise CliError("The requested input file could not be read safely.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)

    try:
        return resolved, raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CliError("Input file must be valid UTF-8 text.") from exc


def command_document(args) -> int:
    Workspace, _, _ = _load_models(database_path())
    from Knowledge.models import Document
    from Knowledge.services import create_document, delete_document, update_document

    workspace = resolve_workspace(Workspace, args.workspace)
    if args.document_command == "add":
        path, content = read_text_file(args.path)
        document = create_document(
            workspace=workspace,
            title=args.title or path.stem,
            content=content,
            source_type=args.type,
            source_label=path.name,
        )
        emit({"id": document.pk, "title": document.title, "revision": 1}, args.json)
        return 0

    if args.document_command == "list":
        documents = list(
            Document.objects.filter(workspace=workspace)
            .order_by("pk")[: args.limit]
            .values("id", "title", "source_type", "source_label", "current_revision", "updated_at")
        )
        emit(documents, args.json)
        return 0

    try:
        document = Document.objects.get(pk=args.document_id, workspace=workspace)
    except Document.DoesNotExist as exc:
        raise CliError("Document not found in the selected workspace.") from exc

    if args.document_command == "update":
        path, content = read_text_file(args.path)
        revision = update_document(
            document,
            title=args.title,
            content=content,
            source_type=args.type,
            source_label=path.name,
        )
        document.refresh_from_db()
        emit({"id": document.pk, "title": document.title, "revision": revision.number}, args.json)
        return 0

    if args.document_command == "delete":
        if not args.confirm_delete:
            raise CliError("Pass --confirm-delete to remove this document and its revisions.")
        delete_document(document)
        emit({"deleted": True, "id": document.pk}, args.json)
        return 0

    raise CliError("Choose a document command.")


def command_search(args) -> int:
    Workspace, _, _ = _load_models(database_path())
    from Knowledge.services import SearchUnavailable, search_documents

    workspace = resolve_workspace(Workspace, args.workspace)
    try:
        sources = search_documents(workspace, args.query, limit=args.limit)
    except SearchUnavailable as exc:
        emit({
            "status": "unavailable",
            "requested_mode": args.mode,
            "used_mode": "none",
            "degraded_reason": "bounded_fallback_limit",
            "answer": None,
            "sources": [],
            "message": str(exc),
        }, args.json)
        return 2

    degraded_reason = None
    used_mode = "lexical"
    if args.mode in {"hybrid", "semantic"}:
        degraded_reason = "semantic_provider_disabled"
    elif sources and sources[0]["score_type"] != "bm25":
        degraded_reason = "fts5_unavailable_bounded_fallback"
    status = "insufficient_evidence" if not sources else ("degraded" if degraded_reason else "ok")
    emit({
        "status": status,
        "requested_mode": args.mode,
        "used_mode": used_mode,
        "degraded_reason": degraded_reason,
        "answer": None,
        "sources": sources,
    }, args.json)
    return 0


def command_index(args) -> int:
    Workspace, _, _ = _load_models(database_path())
    from django.db.models import F
    from Knowledge.models import DocumentRevision
    from Knowledge.services import FTS_TABLE, _fts_table_exists, rebuild_lexical_index

    workspace = resolve_workspace(Workspace, args.workspace)
    if args.index_command == "rebuild":
        result = rebuild_lexical_index(workspace)
        emit(result, args.json)
        return 0 if result["available"] else 1

    indexed = None
    if _fts_table_exists():
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT COUNT(*) FROM {FTS_TABLE} WHERE CAST(workspace_id AS INTEGER)=%s",
                [workspace.pk],
            )
            indexed = cursor.fetchone()[0]
    current = DocumentRevision.objects.filter(
        document__workspace=workspace,
        number=F("document__current_revision"),
    ).count()
    result = {
        "workspace_id": workspace.pk,
        "documents": current,
        "fts5_available": fts5_available(),
        "index_exists": indexed is not None,
        "indexed_revisions": indexed,
    }
    emit(result, args.json)
    return 0


def command_export(args) -> int:
    Workspace, _, _ = _load_models(database_path())
    from taprepo_jsonl import export_jsonl

    workspace = resolve_workspace(Workspace, args.workspace)
    result = export_jsonl(workspace, Path(args.output))
    emit(result, args.json)
    return 0


def command_import(args) -> int:
    Workspace, _, _ = _load_models(database_path())
    from taprepo_jsonl import import_jsonl

    workspace = resolve_workspace(Workspace, args.workspace)
    result = import_jsonl(
        Path(args.input),
        workspace,
        dry_run=args.dry_run,
        on_conflict=args.on_conflict,
    )
    emit(result, args.json)
    return 0


def command_backup(args) -> int:
    from taprepo_backup import backup_database

    emit(backup_database(database_path(), Path(args.output)), args.json)
    return 0


def command_restore(args) -> int:
    from taprepo_backup import restore_database

    result = restore_database(
        Path(args.input),
        Path(args.output) if args.output else None,
        dry_run=args.dry_run,
    )
    emit(result, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="taprepo", description="Local-first TAPRepo repository CLI")
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser("init", help="initialize a new local database")
    init_parser.add_argument("--json", action="store_true", help="emit JSON")
    init_parser.set_defaults(handler=command_init)

    doctor_parser = subparsers.add_parser("doctor", help="check local runtime and database capabilities")
    doctor_parser.add_argument("--json", action="store_true", help="emit JSON")
    doctor_parser.set_defaults(handler=command_doctor)

    workspace_parser = subparsers.add_parser("workspace", help="manage local workspaces")
    workspace_subparsers = workspace_parser.add_subparsers(dest="workspace_command", required=True)
    for subcommand in ("list", "create"):
        child = workspace_subparsers.add_parser(subcommand)
        child.add_argument("--json", action="store_true", help="emit JSON")
        if subcommand == "create":
            child.add_argument("--name", required=True)
        child.set_defaults(handler=command_workspace)

    target_parser = subparsers.add_parser("target", help="manage scoped targets")
    target_subparsers = target_parser.add_subparsers(dest="target_command", required=True)
    target_add = target_subparsers.add_parser("add")
    target_add.add_argument("--workspace", type=int)
    target_add.add_argument("--address", required=True)
    target_add.add_argument("--name")
    target_add.add_argument("--behind-cdn", action=argparse.BooleanOptionalAction, default=None)
    target_add.add_argument("--subdomain", action="append")
    target_add.add_argument("--ip", action="append")
    target_add.add_argument("--cidr", action="append")
    target_add.add_argument("--asn", action="append")
    target_add.add_argument("--relationship-mode", choices=("add", "remove", "replace"), default="add")
    target_add.add_argument("--json", action="store_true")
    target_add.set_defaults(handler=command_target)
    target_list = target_subparsers.add_parser("list")
    target_list.add_argument("--workspace", type=int)
    target_list.add_argument("--limit", type=int, default=100, choices=range(1, 1001))
    target_list.add_argument("--json", action="store_true")
    target_list.set_defaults(handler=command_target)

    parameter_parser = subparsers.add_parser("parameter", help="manage scoped parameters")
    parameter_subparsers = parameter_parser.add_subparsers(dest="parameter_command", required=True)
    parameter_add = parameter_subparsers.add_parser("add")
    parameter_add.add_argument("--workspace", type=int)
    parameter_add.add_argument("--name", action="append", required=True)
    parameter_add.add_argument("--site")
    parameter_add.add_argument("--type")
    parameter_add.add_argument("--json", action="store_true")
    parameter_add.set_defaults(handler=command_parameter)
    parameter_list = parameter_subparsers.add_parser("list")
    parameter_list.add_argument("--workspace", type=int)
    parameter_list.add_argument("--site")
    parameter_list.add_argument("--type")
    parameter_list.add_argument("--top", type=int)
    parameter_list.add_argument("--limit", type=int, default=100, choices=range(1, 1001))
    parameter_list.add_argument("--json", action="store_true")
    parameter_list.set_defaults(handler=command_parameter)

    document_parser = subparsers.add_parser("document", help="manage local text and Markdown knowledge")
    document_subparsers = document_parser.add_subparsers(dest="document_command", required=True)
    document_add = document_subparsers.add_parser("add")
    document_add.add_argument("path")
    document_add.add_argument("--workspace", type=int)
    document_add.add_argument("--title")
    document_add.add_argument("--type", choices=("note", "report"), default="note")
    document_add.add_argument("--json", action="store_true")
    document_add.set_defaults(handler=command_document)
    document_list = document_subparsers.add_parser("list")
    document_list.add_argument("--workspace", type=int)
    document_list.add_argument("--limit", type=int, default=100, choices=range(1, 1001))
    document_list.add_argument("--json", action="store_true")
    document_list.set_defaults(handler=command_document)
    document_update = document_subparsers.add_parser("update")
    document_update.add_argument("document_id", type=int)
    document_update.add_argument("path")
    document_update.add_argument("--workspace", type=int)
    document_update.add_argument("--title")
    document_update.add_argument("--type", choices=("note", "report"))
    document_update.add_argument("--json", action="store_true")
    document_update.set_defaults(handler=command_document)
    document_delete = document_subparsers.add_parser("delete")
    document_delete.add_argument("document_id", type=int)
    document_delete.add_argument("--workspace", type=int)
    document_delete.add_argument("--confirm-delete", action="store_true")
    document_delete.add_argument("--json", action="store_true")
    document_delete.set_defaults(handler=command_document)

    search_parser = subparsers.add_parser("search", help="search authorized local knowledge sources")
    search_parser.add_argument("query")
    search_parser.add_argument("--workspace", type=int)
    search_parser.add_argument("--mode", choices=("lexical", "semantic", "hybrid"), default="lexical")
    search_parser.add_argument("--limit", type=int, default=5, choices=range(1, 51))
    search_parser.add_argument("--json", action="store_true")
    search_parser.set_defaults(handler=command_search)

    index_parser = subparsers.add_parser("index", help="inspect or rebuild the lexical index")
    index_subparsers = index_parser.add_subparsers(dest="index_command", required=True)
    index_status = index_subparsers.add_parser("status")
    index_status.add_argument("--workspace", type=int)
    index_status.add_argument("--json", action="store_true")
    index_status.set_defaults(handler=command_index)
    index_rebuild = index_subparsers.add_parser("rebuild")
    index_rebuild.add_argument("--workspace", type=int)
    index_rebuild.add_argument("--json", action="store_true")
    index_rebuild.set_defaults(handler=command_index)

    export_parser = subparsers.add_parser("export", help="export one authorized workspace as JSONL")
    export_parser.add_argument("--workspace", type=int)
    export_parser.add_argument("--format", choices=("jsonl",), default="jsonl")
    export_parser.add_argument("--output", required=True)
    export_parser.add_argument("--json", action="store_true")
    export_parser.set_defaults(handler=command_export)

    import_parser = subparsers.add_parser("import", help="validate or import a versioned JSONL file")
    import_parser.add_argument("input")
    import_parser.add_argument("--workspace", type=int)
    import_parser.add_argument("--dry-run", action="store_true")
    import_parser.add_argument("--on-conflict", choices=("error", "skip", "replace"), default="error")
    import_parser.add_argument("--json", action="store_true")
    import_parser.set_defaults(handler=command_import)

    backup_parser = subparsers.add_parser("backup", help="create a verified database and private artifact backup")
    backup_parser.add_argument("--output", required=True)
    backup_parser.add_argument("--json", action="store_true")
    backup_parser.set_defaults(handler=command_backup)

    restore_parser = subparsers.add_parser("restore", help="verify a backup or restore it to a new path")
    restore_parser.add_argument("--input", required=True)
    restore_parser.add_argument("--output")
    restore_parser.add_argument("--dry-run", action="store_true")
    restore_parser.add_argument("--json", action="store_true")
    restore_parser.set_defaults(handler=command_restore)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "handler"):
        parser.print_help()
        return 0
    try:
        return args.handler(args)
    except CliError as exc:
        print(f"taprepo: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Avoid dumping record payloads or secrets in a local command traceback.
        print(f"taprepo: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
