"""Read-only inventory and reconciliation for TAPRepo SQLite migrations.

This utility never runs Django migrations. Inventory and comparison connections
are opened read-only; backups are made with SQLite's online backup API.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import cast
from urllib.parse import quote

from taprepo_filesystem import secure_output_path

LATEST_MIGRATIONS = {
    "Workspace": "0002_engagement_engagementevent_and_more",
    "Knowledge": "0002_document_engagement_document_finding_document_target_and_more",
    "Target": "0010_vulnerability_finding_confidence_range",
    "Parameter": "0007_site_workspace_alter_site_address_and_more",
}
CORE_TABLES = {
    "target_target",
    "target_site",
    "target_vulnerability",
    "parameter_parameter",
    "parameter_site",
}
V2_TABLES = CORE_TABLES | {
    "workspace_workspace",
    "workspace_workspacemembership",
}
POST_REQUIRED_TABLES = V2_TABLES | {
    "target_findingtype",
    "workspace_engagement",
    "workspace_engagementevent",
    "target_engagementtarget",
    "target_evidenceartifact",
}
ENTITY_PROJECTIONS = {
    "target_target": ("id", "address", "name", "behind_cdn"),
    "target_site": ("id", "address", "name", "behind_cdn"),
    "parameter_parameter": ("id", "name", "count"),
    "target_subdomain": ("id", "address"),
    "target_ip": ("id", "ip"),
    "target_cidr": ("id", "ip"),
    "target_asn": ("id", "ip"),
    "parameter_type": ("id", "name"),
}
FINDING_FIELDS = ("name", "attack_vector", "description", "cvss", "write_up", "report")
RELATION_SPECS = (
    (
        "target_subdomains",
        ("target_target_subdomains",),
        "target_target",
        "target_id",
        "target_subdomain",
        "subdomain_id",
        ("address",),
    ),
    (
        "target_ips",
        ("target_target_ips",),
        "target_target",
        "target_id",
        "target_ip",
        "ip_id",
        ("ip",),
    ),
    (
        "target_cidrs",
        ("target_target_cidrs",),
        "target_target",
        "target_id",
        "target_cidr",
        "cidr_id",
        ("ip",),
    ),
    (
        "target_asns",
        ("target_target_asns",),
        "target_target",
        "target_id",
        "target_asn",
        "asn_id",
        ("ip",),
    ),
    (
        "target_vulnerabilities",
        ("target_target_vulnerabilities",),
        "target_target",
        "target_id",
        "target_vulnerability",
        "vulnerability_id",
        FINDING_FIELDS,
    ),
    (
        "target_sites",
        ("target_target_subsite", "target_target_SubSite"),
        "target_target",
        "target_id",
        "target_site",
        "site_id",
        ("address", "name", "behind_cdn"),
    ),
    (
        "site_subdomains",
        ("target_site_subdomains",),
        "target_site",
        "site_id",
        "target_subdomain",
        "subdomain_id",
        ("address",),
    ),
    (
        "site_ips",
        ("target_site_ips",),
        "target_site",
        "site_id",
        "target_ip",
        "ip_id",
        ("ip",),
    ),
    (
        "site_cidrs",
        ("target_site_cidrs",),
        "target_site",
        "site_id",
        "target_cidr",
        "cidr_id",
        ("ip",),
    ),
    (
        "site_asns",
        ("target_site_asns",),
        "target_site",
        "site_id",
        "target_asn",
        "asn_id",
        ("ip",),
    ),
    (
        "site_vulnerabilities",
        ("target_site_vulnerabilities",),
        "target_site",
        "site_id",
        "target_vulnerability",
        "vulnerability_id",
        FINDING_FIELDS,
    ),
    (
        "parameter_sites",
        ("parameter_parameter_site",),
        "parameter_parameter",
        "parameter_id",
        "parameter_site",
        "site_id",
        ("address",),
    ),
    (
        "parameter_types",
        ("parameter_parameter_type", "parameter_parameter_types"),
        "parameter_parameter",
        "parameter_id",
        "parameter_type",
        "type_id",
        ("name",),
    ),
)


class ReconciliationError(ValueError):
    """An unsafe path or unsupported SQLite operation."""


def _absolute_path(value: str | os.PathLike) -> Path:
    return Path(value).expanduser().absolute()


def _regular_input(value: str | os.PathLike) -> Path:
    path = _absolute_path(value)
    if path.is_symlink() or not path.is_file():
        raise ReconciliationError(
            "Database input must be an existing regular file, not a symlink."
        )
    return path


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


class _ReadOnlyInput(sqlite3.Connection):
    """Keep the validated input descriptor tied to its SQLite connection."""

    _input_descriptor: int | None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._input_descriptor = None

    @property
    def input_size_bytes(self) -> int:
        if self._input_descriptor is None:
            raise ReconciliationError(
                "Read-only SQLite input descriptor is already closed."
            )
        return os.fstat(self._input_descriptor).st_size

    def close(self):
        try:
            super().close()
        finally:
            if self._input_descriptor is not None:
                os.close(self._input_descriptor)
                self._input_descriptor = None


def _readonly_connection(path: Path) -> _ReadOnlyInput:
    path = Path(path).absolute()
    descriptor = None
    connection = None
    try:
        entry = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(entry.st_mode):
            raise ReconciliationError(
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
            raise ReconciliationError(
                "Database input changed during secure open; refusing access."
            )

        proc_path = Path(f"/proc/self/fd/{descriptor}")
        if not proc_path.exists():
            raise ReconciliationError(
                "Secure SQLite input requires /proc/self/fd descriptor access."
            )
        uri = f"file:{quote(proc_path.as_posix(), safe='/')}?mode=ro"
        connection = cast(
            _ReadOnlyInput,
            sqlite3.connect(uri, uri=True, timeout=5.0, factory=_ReadOnlyInput),
        )
        database_path = connection.execute("PRAGMA database_list").fetchone()[2]
        attached = os.stat(database_path)
        if (attached.st_dev, attached.st_ino) != (opened.st_dev, opened.st_ino):
            raise ReconciliationError(
                "SQLite opened a different database than the validated input."
            )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection._input_descriptor = descriptor
        descriptor = None
        return connection
    except ReconciliationError:
        if connection is not None:
            connection.close()
        raise
    except (OSError, sqlite3.DatabaseError) as exc:
        if connection is not None:
            connection.close()
        raise ReconciliationError(
            "Database input could not be opened safely as read-only SQLite."
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _table_map(connection: sqlite3.Connection) -> dict[str, str]:
    names = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    return {row[0].lower(): row[0] for row in names if not row[0].startswith("sqlite_")}


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        row[1].lower()
        for row in connection.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
    }


def _integrity(connection: sqlite3.Connection) -> tuple[str, int, list[str]]:
    error_count = 0
    sample = []
    cursor = connection.execute("PRAGMA integrity_check")
    while rows := cursor.fetchmany(128):
        for row in rows:
            if row[0] != "ok":
                error_count += 1
                if len(sample) < 10:
                    sample.append(str(row[0]))
    if not error_count:
        return "ok", 0, []
    return "failed", error_count, sample


def _foreign_key_violations(connection: sqlite3.Connection) -> tuple[int, list[dict]]:
    count = 0
    sample = []
    for row in connection.execute("PRAGMA foreign_key_check"):
        count += 1
        if len(sample) < 10:
            sample.append(
                {"table": row[0], "rowid": row[1], "parent": row[2], "fk": row[3]}
            )
    return count, sample


def _migration_rows(
    connection: sqlite3.Connection, tables: dict[str, str]
) -> list[dict]:
    table = tables.get("django_migrations")
    if table is None:
        return []
    columns = _columns(connection, table)
    if not {"app", "name"}.issubset(columns):
        return []
    return [
        {"app": row[0], "name": row[1]}
        for row in connection.execute(
            f"SELECT app, name FROM {_quote(table)} ORDER BY app, name"
        )
    ]


def _inventory(connection: _ReadOnlyInput, path: Path) -> dict:
    tables = _table_map(connection)
    counts = {}
    schemas = {}
    for normalized, actual in sorted(tables.items()):
        counts[actual] = connection.execute(
            f"SELECT COUNT(*) FROM {_quote(actual)}"
        ).fetchone()[0]
        schemas[actual] = [
            row[1]
            for row in connection.execute(
                f"PRAGMA table_info({_quote(actual)})"
            ).fetchall()
        ]
    integrity, integrity_error_count, integrity_sample = _integrity(connection)
    fk_count, fk_sample = _foreign_key_violations(connection)
    migrations = _migration_rows(connection, tables)
    known = CORE_TABLES.issubset(tables)
    if integrity != "ok" or fk_count:
        classification = "failure"
    elif known:
        classification = "success"
    else:
        classification = "uncertain"
    return {
        "report_version": 1,
        "operation": "read_only_inventory",
        "classification": classification,
        "read_only": True,
        "access": {
            "sqlite_mode": "ro",
            "query_only": True,
            "wal_shm_bookkeeping_may_change": True,
        },
        "database": {"name": path.name, "size_bytes": connection.input_size_bytes},
        "recognized_taprepo_core": known,
        "table_counts": counts,
        "table_columns": schemas,
        "migrations": migrations,
        "integrity": integrity,
        "integrity_error_count": integrity_error_count,
        "integrity_error_sample": integrity_sample,
        "foreign_keys": {"violations": fk_count, "sample": fk_sample},
    }


def inventory_database(database_path: str | os.PathLike) -> dict:
    """Inventory a SQLite database without opening it for writes."""
    path = _regular_input(database_path)
    try:
        with closing(_readonly_connection(path)) as connection:
            return _inventory(connection, path)
    except sqlite3.DatabaseError as exc:
        raise ReconciliationError("Input is not a readable SQLite database.") from exc


def _validate_new_path(value: str | os.PathLike) -> Path:
    try:
        path = secure_output_path(value)
    except ValueError as exc:
        raise ReconciliationError(
            "Output directory is not safe for private file creation."
        ) from exc
    if path.exists() or path.is_symlink():
        raise ReconciliationError(
            f"Refusing to overwrite an existing output path: {path.name}"
        )
    return path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def create_verified_backup(
    source_path: str | os.PathLike,
    output_path: str | os.PathLike,
) -> dict:
    """Create a no-overwrite online SQLite backup with private permissions."""
    source = _regular_input(source_path)
    output = _validate_new_path(output_path)
    if source.resolve() == output.resolve(strict=False):
        raise ReconciliationError("Backup output must not be the source database.")
    descriptor = None
    temporary = None
    source_connection = None
    try:
        source_connection = _readonly_connection(source)
        source_inventory = _inventory(source_connection, source)
        if source_inventory["integrity"] != "ok":
            raise ReconciliationError(
                "Refusing to back up a database that fails SQLite integrity_check."
            )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.taprepo-", dir=output.parent
        )
        temporary = Path(temporary_name)
        os.close(descriptor)
        descriptor = None
        os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
        with closing(sqlite3.connect(temporary)) as backup_connection:
            source_connection.backup(backup_connection, pages=256, sleep=0.01)
            backup_connection.commit()
        backup_inventory = inventory_database(temporary)
        if backup_inventory["integrity"] != "ok":
            raise ReconciliationError(
                "SQLite integrity verification failed for the backup copy."
            )
        if source_inventory["table_counts"] != backup_inventory["table_counts"]:
            raise ReconciliationError(
                "Backup verification found a table-count mismatch."
            )
        if source_inventory["table_columns"] != backup_inventory["table_columns"]:
            raise ReconciliationError("Backup verification found a schema mismatch.")
        backup_size = temporary.stat().st_size
        backup_mode = stat.S_IMODE(temporary.stat().st_mode)
        backup_sha256 = _sha256_file(temporary)
        os.link(temporary, output)
        classification = (
            "success"
            if not backup_inventory["foreign_keys"]["violations"]
            else "uncertain"
        )
        return {
            "report_version": 1,
            "operation": "verified_sqlite_backup",
            "classification": classification,
            "backup": output.name,
            "size_bytes": backup_size,
            "mode": backup_mode,
            "sha256": backup_sha256,
            "integrity": backup_inventory["integrity"],
            "foreign_key_violations": backup_inventory["foreign_keys"]["violations"],
            "table_counts_verified": True,
            "schema_verified": True,
        }
    except ReconciliationError:
        raise
    except OSError as exc:
        raise ReconciliationError(
            "The protected backup could not be created or published safely."
        ) from exc
    except sqlite3.DatabaseError as exc:
        raise ReconciliationError("SQLite backup or verification failed.") from exc
    finally:
        if source_connection is not None:
            source_connection.close()
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _normalized(value):
    if value is None:
        return ["null", None]
    if isinstance(value, bytes):
        return ["blob", value.hex()]
    if isinstance(value, bool):
        return ["integer", int(value)]
    if isinstance(value, int):
        return ["integer", value]
    if isinstance(value, float):
        return ["real", value]
    return ["text", str(value)]


def _digest(row) -> str:
    encoded = json.dumps(
        [_normalized(value) for value in row], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class _DigestStore:
    """Private disk-backed counters keep reconciliation memory bounded."""

    def __init__(self):
        self._directory = tempfile.TemporaryDirectory(prefix="taprepo-reconcile-")
        path = Path(self._directory.name) / "signatures.sqlite3"
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(descriptor)
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            "CREATE TABLE signature_count (scope TEXT NOT NULL, digest TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(scope, digest))"
        )

    def add(self, scope: str, row, count: int = 1):
        if count <= 0:
            return
        self.connection.execute(
            "INSERT INTO signature_count(scope, digest, count) VALUES (?, ?, ?) "
            "ON CONFLICT(scope, digest) DO UPDATE SET count=count+excluded.count",
            (scope, _digest(row), count),
        )

    def add_many(self, scope: str, rows):
        for row in rows:
            self.add(scope, row)
        self.connection.commit()

    def compare(self, expected_scope: str, actual_scope: str) -> dict:
        expected = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(count), 0) FROM signature_count WHERE scope=?",
            (expected_scope,),
        ).fetchone()
        actual = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(count), 0) FROM signature_count WHERE scope=?",
            (actual_scope,),
        ).fetchone()
        mismatch_groups = missing = extra = 0
        query = """
            SELECT e.digest, e.count, COALESCE(a.count, 0)
              FROM signature_count e LEFT JOIN signature_count a ON a.scope=? AND a.digest=e.digest
             WHERE e.scope=? AND e.count != COALESCE(a.count, 0)
            UNION ALL
            SELECT a.digest, 0, a.count
              FROM signature_count a LEFT JOIN signature_count e ON e.scope=? AND e.digest=a.digest
             WHERE a.scope=? AND e.digest IS NULL
        """
        for _, expected_count, actual_count in self.connection.execute(
            query, (actual_scope, expected_scope, expected_scope, actual_scope)
        ):
            mismatch_groups += 1
            missing += max(0, expected_count - actual_count)
            extra += max(0, actual_count - expected_count)
        return {
            "status": "pass" if mismatch_groups == 0 else "fail",
            "expected_rows": expected[1],
            "actual_rows": actual[1],
            "mismatch_groups": mismatch_groups,
            "missing_rows": missing,
            "extra_rows": extra,
        }

    def close(self):
        self.connection.close()
        self._directory.cleanup()


def _iter_query(connection: sqlite3.Connection, sql: str, params=()):
    cursor = connection.execute(sql, params)
    while rows := cursor.fetchmany(512):
        for row in rows:
            yield tuple(row)


def _table_projection(connection, tables, table_key: str, fields: tuple[str, ...]):
    table = tables.get(table_key)
    if table is None:
        return None
    columns = _columns(connection, table)
    if not set(fields).issubset(columns):
        return None
    select = ", ".join(_quote(field) for field in fields)
    return _iter_query(connection, f"SELECT {select} FROM {_quote(table)}")


def _through_table(tables: dict[str, str], candidates: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        if candidate.lower() in tables:
            return tables[candidate.lower()]
    return None


def _relation_rows(connection, tables, spec):
    _, candidates, parent_key, parent_column, child_key, child_column, child_fields = (
        spec
    )
    through = _through_table(tables, candidates)
    parent = tables.get(parent_key)
    child = tables.get(child_key)
    if not through or not parent or not child:
        return None
    through_columns = _columns(connection, through)
    parent_columns = _columns(connection, parent)
    child_columns = _columns(connection, child)
    if (
        parent_column not in through_columns
        or child_column not in through_columns
        or "id" not in parent_columns
        or "id" not in child_columns
        or not set(child_fields).issubset(child_columns)
    ):
        return None
    identity_fields = (
        () if child_key in {"target_vulnerability", "parameter_site"} else ("id",)
    )
    selected_child_fields = identity_fields + child_fields
    values = ", ".join(f"c.{_quote(field)}" for field in selected_child_fields)
    select = f"p.id, {values}" if values else "p.id"
    sql = (
        f"SELECT {select} FROM {_quote(through)} r "
        f"JOIN {_quote(parent)} p ON p.id=r.{_quote(parent_column)} "
        f"JOIN {_quote(child)} c ON c.id=r.{_quote(child_column)}"
    )
    return _iter_query(connection, sql)


def _expected_finding_rows(connection, tables, store: _DigestStore, scope: str):
    vuln = tables.get("target_vulnerability")
    if vuln is None or not set(FINDING_FIELDS).issubset(_columns(connection, vuln)):
        return None
    target_link = _through_table(tables, ("target_target_vulnerabilities",))
    site_link = _through_table(tables, ("target_site_vulnerabilities",))
    counts = []
    for table, owner_col in ((target_link, "target_id"), (site_link, "site_id")):
        if table:
            columns = _columns(connection, table)
            if "vulnerability_id" in columns and owner_col in columns:
                counts.append(
                    f"SELECT vulnerability_id AS finding_id FROM {_quote(table)}"
                )
    if counts:
        count_sql = (
            "SELECT finding_id, COUNT(*) AS owner_count FROM ("
            + " UNION ALL ".join(counts)
            + ") GROUP BY finding_id"
        )
        join = f"LEFT JOIN ({count_sql}) owners ON owners.finding_id=v.id"
        owner_expr = "COALESCE(owners.owner_count, 0)"
    else:
        join = ""
        owner_expr = "0"
    fields = ", ".join(f"v.{_quote(field)}" for field in FINDING_FIELDS)
    sql = f"SELECT {fields}, {owner_expr} FROM {_quote(vuln)} v {join}"
    for row in _iter_query(connection, sql):
        values, owner_count = row[:-1], row[-1]
        store.add(scope, values, max(1, owner_count))
    return True


def _finding_type_check(source, source_tables, destination, destination_tables, store):
    source_vulnerability = source_tables.get("target_vulnerability")
    destination_vulnerability = destination_tables.get("target_vulnerability")
    finding_type = destination_tables.get("target_findingtype")
    if not source_vulnerability or not destination_vulnerability or not finding_type:
        return None
    if "attack_vector" not in _columns(source, source_vulnerability):
        return None
    destination_vulnerability_columns = _columns(destination, destination_vulnerability)
    if not {"attack_vector", "finding_type_id"}.issubset(
        destination_vulnerability_columns
    ):
        return None
    if not {"id", "name"}.issubset(_columns(destination, finding_type)):
        return None

    expected_scope, actual_scope = (
        "expected:finding_type_catalog",
        "actual:finding_type_catalog",
    )
    store.add_many(
        expected_scope,
        _iter_query(
            source,
            f"SELECT DISTINCT attack_vector FROM {_quote(source_vulnerability)} "
            "WHERE attack_vector IS NOT NULL AND attack_vector != ''",
        ),
    )
    store.add_many(
        actual_scope,
        _iter_query(destination, f"SELECT name FROM {_quote(finding_type)}"),
    )
    catalog_check = store.compare(expected_scope, actual_scope)
    mismatch_count = destination.execute(
        f"SELECT COUNT(*) FROM {_quote(destination_vulnerability)} v "
        f"LEFT JOIN {_quote(finding_type)} ft ON ft.id=v.finding_type_id "
        "WHERE (v.attack_vector IS NOT NULL AND v.attack_vector != '' "
        "AND (ft.id IS NULL OR ft.name IS NOT v.attack_vector)) "
        "OR ((v.attack_vector IS NULL OR v.attack_vector='') AND v.finding_type_id IS NOT NULL)"
    ).fetchone()[0]
    status = (
        "pass" if catalog_check["status"] == "pass" and mismatch_count == 0 else "fail"
    )
    return {
        "status": status,
        "finding_type_catalog": catalog_check,
        "vulnerability_relationship_mismatches": mismatch_count,
    }


def _workspace_id(connection, tables) -> int | None:
    table = tables.get("workspace_workspace")
    if not table or "is_quarantined" not in _columns(connection, table):
        return None
    rows = connection.execute(
        f"SELECT id FROM {_quote(table)} WHERE is_quarantined=1 ORDER BY id LIMIT 2"
    ).fetchall()
    if len(rows) > 1:
        return -1
    if not rows:
        return None
    value = rows[0][0]
    return value if isinstance(value, int) and value >= 0 else -1


def _add_workspace_mapping(
    connection,
    tables,
    table_key,
    quarantine_id,
    store,
    expected_scope,
    actual_scope,
    after_connection,
    after_tables,
):
    source_table = tables.get(table_key)
    destination_table = after_tables.get(table_key)
    if not source_table or not destination_table:
        return None
    source_columns = _columns(connection, source_table)
    destination_columns = _columns(after_connection, destination_table)
    if "id" not in source_columns or not {"id", "workspace_id"}.issubset(
        destination_columns
    ):
        return None
    if "workspace_id" in source_columns:
        source_sql = f"SELECT id, workspace_id FROM {_quote(source_table)}"
    else:
        source_sql = f"SELECT id, NULL FROM {_quote(source_table)}"
    for row_id, source_workspace in _iter_query(connection, source_sql):
        target_workspace = (
            source_workspace if source_workspace is not None else quarantine_id
        )
        store.add(expected_scope, (row_id, target_workspace))
    store.add_many(
        actual_scope,
        _iter_query(
            after_connection,
            f"SELECT id, workspace_id FROM {_quote(destination_table)}",
        ),
    )
    store.connection.commit()
    return store.compare(expected_scope, actual_scope)


def _parameter_site_scope_rows(connection, tables, quarantine_id):
    site = tables.get("parameter_site")
    parameter = tables.get("parameter_parameter")
    link = _through_table(tables, ("parameter_parameter_site",))
    if not site or not parameter or not link or quarantine_id == -1:
        return None
    site_columns = _columns(connection, site)
    parameter_columns = _columns(connection, parameter)
    link_columns = _columns(connection, link)
    if not {"id", "address"}.issubset(site_columns) or not {
        "parameter_id",
        "site_id",
    }.issubset(link_columns):
        return None
    if "workspace_id" in parameter_columns:
        workspace_expr = (
            f"COALESCE(p.workspace_id, {int(quarantine_id)})"
            if quarantine_id is not None
            else "p.workspace_id"
        )
    else:
        workspace_expr = (
            str(int(quarantine_id)) if quarantine_id is not None else "NULL"
        )
    sql = (
        f"SELECT DISTINCT s.address, {workspace_expr} AS workspace_id "
        f"FROM {_quote(site)} s "
        f"LEFT JOIN {_quote(link)} l ON l.site_id=s.id "
        f"LEFT JOIN {_quote(parameter)} p ON p.id=l.parameter_id"
    )
    return _iter_query(connection, sql)


def _quarantine_counts(connection, tables, quarantine_id) -> dict:
    workspace = tables.get("workspace_workspace")
    if workspace and "is_quarantined" in _columns(connection, workspace):
        workspace_count = connection.execute(
            f"SELECT COUNT(*) FROM {_quote(workspace)} WHERE is_quarantined=1"
        ).fetchone()[0]
    else:
        workspace_count = None
    counts = {
        "workspace_id": quarantine_id
        if quarantine_id is not None and quarantine_id >= 0
        else None,
        "workspace_count": workspace_count,
        "Target_target": 0,
        "Target_site": 0,
        "Parameter_parameter": 0,
        "Parameter_site": 0,
        "Workspace_workspacemembership": 0,
    }
    if quarantine_id is None or quarantine_id < 0:
        return counts
    labels = {
        "target_target": "Target_target",
        "target_site": "Target_site",
        "parameter_parameter": "Parameter_parameter",
        "parameter_site": "Parameter_site",
    }
    for table_key, label in labels.items():
        table = tables.get(table_key)
        if table and "workspace_id" in _columns(connection, table):
            counts[label] = connection.execute(
                f"SELECT COUNT(*) FROM {_quote(table)} WHERE workspace_id=?",
                (quarantine_id,),
            ).fetchone()[0]
    membership = tables.get("workspace_workspacemembership")
    if membership and "workspace_id" in _columns(connection, membership):
        counts["Workspace_workspacemembership"] = connection.execute(
            f"SELECT COUNT(*) FROM {_quote(membership)} WHERE workspace_id=?",
            (quarantine_id,),
        ).fetchone()[0]
    return counts


def _scope_consistency(connection, tables) -> dict:
    checks = {}
    pairs = (
        (
            "parameter_site_links",
            "parameter_parameter_site",
            "parameter_id",
            "parameter_parameter",
            "site_id",
            "parameter_site",
        ),
        (
            "target_site_links",
            "target_target_subsite",
            "target_id",
            "target_target",
            "site_id",
            "target_site",
        ),
    )
    for label, relation_key, parent_col, parent_key, child_col, child_key in pairs:
        candidates = (
            (relation_key, "Target_target_SubSite")
            if relation_key.endswith("subsite")
            else (relation_key,)
        )
        relation = _through_table(tables, candidates)
        parent = tables.get(parent_key)
        child = tables.get(child_key)
        if not relation or not parent or not child:
            continue
        relation_columns = _columns(connection, relation)
        if parent_col not in relation_columns or child_col not in relation_columns:
            checks[label] = {"status": "uncertain", "violations": None}
            continue
        if "workspace_id" not in _columns(
            connection, parent
        ) or "workspace_id" not in _columns(connection, child):
            checks[label] = {"status": "uncertain", "violations": None}
            continue
        count = connection.execute(
            f"SELECT COUNT(*) FROM {_quote(relation)} r "
            f"JOIN {_quote(parent)} p ON p.id=r.{_quote(parent_col)} "
            f"JOIN {_quote(child)} c ON c.id=r.{_quote(child_col)} "
            "WHERE p.workspace_id != c.workspace_id"
        ).fetchone()[0]
        checks[label] = {
            "status": "pass" if count == 0 else "fail",
            "violations": count,
        }
    return checks


def _latest_schema(connection, tables) -> bool:
    if not POST_REQUIRED_TABLES.issubset(tables):
        return False
    if not set(ENTITY_PROJECTIONS).issubset(tables):
        return False
    if any(_through_table(tables, spec[1]) is None for spec in RELATION_SPECS):
        return False
    workspace = tables.get("workspace_workspace")
    membership = tables.get("workspace_workspacemembership")
    if not workspace or not {"id", "name", "is_quarantined"}.issubset(
        _columns(connection, workspace)
    ):
        return False
    if not membership or not {"workspace_id", "user_id", "role"}.issubset(
        _columns(connection, membership)
    ):
        return False
    migrations = _migration_rows(connection, tables)
    applied = {(row["app"], row["name"]) for row in migrations}
    if not all((app, name) in applied for app, name in LATEST_MIGRATIONS.items()):
        return False
    for table in (
        "target_target",
        "target_site",
        "parameter_parameter",
        "parameter_site",
    ):
        actual = tables.get(table)
        if not actual or "workspace_id" not in _columns(connection, actual):
            return False
    return True


def reconcile_databases(
    before_path: str | os.PathLike, after_path: str | os.PathLike
) -> dict:
    """Compare a legacy source and migrated copy without exposing source values."""
    before = _regular_input(before_path)
    after = _regular_input(after_path)
    if before.resolve() == after.resolve():
        raise ReconciliationError(
            "Pre- and post-migration databases must be different files."
        )

    store = _DigestStore()
    failures = []
    uncertainties = []
    transformations = {}
    table_checks = {}
    relation_checks = {}
    try:
        with (
            closing(_readonly_connection(before)) as source,
            closing(_readonly_connection(after)) as destination,
        ):
            source_tables = _table_map(source)
            destination_tables = _table_map(destination)
            source_inventory = _inventory(source, before)
            destination_inventory = _inventory(destination, after)

            missing_source = sorted(CORE_TABLES - set(source_tables))
            missing_after = sorted(POST_REQUIRED_TABLES - set(destination_tables))
            source_recognized = not missing_source
            if missing_source:
                uncertainties.append(
                    "Source schema is not a recognized TAPRepo legacy schema."
                )
            if missing_after:
                missing_names = ", ".join(missing_after)
                if source_recognized:
                    failures.append(
                        f"Post-migration schema is missing required v2 tables: {missing_names}."
                    )
                else:
                    uncertainties.append(
                        "Destination core/v2 tables cannot be assessed against an unrecognized source schema."
                    )
            destination_is_latest = _latest_schema(destination, destination_tables)
            if not destination_is_latest:
                uncertainties.append(
                    "Post-migration schema does not match the recorded latest v2 migrations."
                )

            if source_inventory["integrity"] != "ok":
                failures.append("Source database fails SQLite integrity_check.")
            if source_inventory["foreign_keys"]["violations"]:
                failures.append(
                    "Source database has foreign-key violations; migration input integrity is not clean."
                )
            if destination_inventory["integrity"] != "ok":
                failures.append("Post-migration database fails SQLite integrity_check.")
            if destination_inventory["foreign_keys"]["violations"]:
                failures.append("Post-migration database has foreign-key violations.")

            for table_key, fields in ENTITY_PROJECTIONS.items():
                if table_key not in source_tables:
                    continue
                if table_key not in destination_tables:
                    failures.append(f"Post-migration table {table_key} is missing.")
                    table_checks[table_key] = {
                        "status": "fail",
                        "reason": "missing_after_table",
                    }
                    continue
                old_rows = _table_projection(source, source_tables, table_key, fields)
                new_rows = _table_projection(
                    destination, destination_tables, table_key, fields
                )
                if old_rows is None or new_rows is None:
                    uncertainties.append(
                        f"Could not verify projected fields for {table_key}."
                    )
                    table_checks[table_key] = {
                        "status": "uncertain",
                        "fields": list(fields),
                    }
                    continue
                old_scope, new_scope = f"old:{table_key}", f"new:{table_key}"
                store.add_many(old_scope, old_rows)
                store.add_many(new_scope, new_rows)
                check = store.compare(old_scope, new_scope)
                table_checks[table_key] = check
                if check["status"] != "pass":
                    failures.append(
                        f"Preserved fields or row multiplicity changed in {table_key}."
                    )

            if "parameter_site" in source_tables:
                if "parameter_site" not in destination_tables:
                    failures.append("Post-migration Parameter Site table is missing.")
                    transformations["Parameter_site"] = {"status": "fail"}
                else:
                    quarantine_id = _workspace_id(destination, destination_tables)
                    expected_rows = _parameter_site_scope_rows(
                        source, source_tables, quarantine_id
                    )
                    actual_site = destination_tables["parameter_site"]
                    if expected_rows is None or "workspace_id" not in _columns(
                        destination, actual_site
                    ):
                        uncertainties.append(
                            "Could not verify workspace splitting for legacy Parameter Sites."
                        )
                        transformations["Parameter_site"] = {"status": "uncertain"}
                    else:
                        old_scope, new_scope = (
                            "old:parameter_site_scope",
                            "new:parameter_site_scope",
                        )
                        store.add_many(old_scope, expected_rows)
                        store.add_many(
                            new_scope,
                            _iter_query(
                                destination,
                                f"SELECT address, workspace_id FROM {_quote(actual_site)}",
                            ),
                        )
                        check = store.compare(old_scope, new_scope)
                        before_count = source_inventory["table_counts"].get(
                            source_tables["parameter_site"], 0
                        )
                        after_count = destination_inventory["table_counts"].get(
                            actual_site, 0
                        )
                        expected_count = check["expected_rows"]
                        transformations["Parameter_site"] = {
                            **check,
                            "source_rows": before_count,
                            "post_rows": after_count,
                            "expected_rows_after_workspace_split": expected_count,
                            "split_rows": expected_count - before_count,
                            "status": check["status"],
                        }
                        if check["status"] != "pass":
                            failures.append(
                                "Parameter Site workspace split lost, duplicated, or mis-scoped records."
                            )

            if "target_vulnerability" in source_tables:
                expected_scope, actual_scope = (
                    "old:finding_occurrences",
                    "new:finding_occurrences",
                )
                if not _expected_finding_rows(
                    source, source_tables, store, expected_scope
                ):
                    uncertainties.append(
                        "Could not verify legacy vulnerability evidence fields."
                    )
                elif "target_vulnerability" not in destination_tables:
                    failures.append("Post-migration vulnerability table is missing.")
                else:
                    destination_vuln = destination_tables["target_vulnerability"]
                    if not set(FINDING_FIELDS).issubset(
                        _columns(destination, destination_vuln)
                    ):
                        uncertainties.append(
                            "Post-migration vulnerability fields do not match the known schema."
                        )
                    else:
                        select = ", ".join(_quote(field) for field in FINDING_FIELDS)
                        store.add_many(
                            actual_scope,
                            _iter_query(
                                destination,
                                f"SELECT {select} FROM {_quote(destination_vuln)}",
                            ),
                        )
                        finding_check = store.compare(expected_scope, actual_scope)
                        before_count = source_inventory["table_counts"].get(
                            source_tables["target_vulnerability"], 0
                        )
                        after_count = destination_inventory["table_counts"].get(
                            destination_vuln, 0
                        )
                        transformations["Target_vulnerability"] = {
                            **finding_check,
                            "source_rows": before_count,
                            "post_rows": after_count,
                            "split_rows": finding_check["expected_rows"] - before_count,
                            "expected_rows_after_occurrence_split": finding_check[
                                "expected_rows"
                            ],
                            "status": finding_check["status"],
                        }
                        if finding_check["status"] != "pass":
                            failures.append(
                                "Vulnerability fields or occurrence-preserving split counts changed."
                            )

                type_check = _finding_type_check(
                    source, source_tables, destination, destination_tables, store
                )
                if type_check is None:
                    uncertainties.append(
                        "Could not verify the derived finding-type catalog and links."
                    )
                    transformations["Target_findingtype"] = {"status": "uncertain"}
                else:
                    transformations["Target_findingtype"] = type_check
                    if type_check["status"] != "pass":
                        failures.append(
                            "Finding type records or finding type relationships changed."
                        )

            for spec in RELATION_SPECS:
                label = spec[0]
                source_link = _through_table(source_tables, spec[1])
                destination_link = _through_table(destination_tables, spec[1])
                old_rows = _relation_rows(source, source_tables, spec)
                new_rows = _relation_rows(destination, destination_tables, spec)
                if source_link is None and destination_link is None:
                    if not destination_is_latest:
                        uncertainties.append(
                            f"Relationship schema for {label} is absent from both databases."
                        )
                        relation_checks[label] = {
                            "status": "uncertain",
                            "reason": "missing_from_both",
                        }
                    continue
                if old_rows is None:
                    uncertainties.append(
                        f"Could not safely map the source relationship schema for {label}."
                    )
                    relation_checks[label] = {"status": "uncertain"}
                    continue
                if new_rows is None:
                    failures.append(
                        f"Post-migration relationship {label} is missing or malformed."
                    )
                    relation_checks[label] = {"status": "fail"}
                    continue
                old_scope, new_scope = f"old:relation:{label}", f"new:relation:{label}"
                store.add_many(old_scope, old_rows)
                store.add_many(new_scope, new_rows)
                check = store.compare(old_scope, new_scope)
                relation_checks[label] = check
                if check["status"] != "pass":
                    failures.append(f"Relationship preservation failed for {label}.")

            source_migration_table = source_tables.get("django_migrations")
            source_migration_history_available = bool(
                source_migration_table
                and {"app", "name"}.issubset(_columns(source, source_migration_table))
            )

            quarantine_id = _workspace_id(destination, destination_tables)
            quarantine_counts = _quarantine_counts(
                destination, destination_tables, quarantine_id
            )
            if quarantine_id == -1:
                failures.append("More than one quarantined workspace exists.")
            if quarantine_id is None and any(
                source_tables.get(table) is None
                or "workspace_id" not in _columns(source, source_tables[table])
                or source.execute(
                    f"SELECT COUNT(*) FROM {_quote(source_tables[table])} WHERE workspace_id IS NULL"
                    if source_tables.get(table)
                    and "workspace_id" in _columns(source, source_tables[table])
                    else f"SELECT COUNT(*) FROM {_quote(source_tables[table])}"
                ).fetchone()[0]
                > 0
                for table in ("target_target", "target_site", "parameter_parameter")
                if table in source_tables
            ):
                failures.append(
                    "Unowned legacy records exist but no quarantine workspace is present."
                )

            workspace_checks = {}
            for table_key in ("target_target", "target_site", "parameter_parameter"):
                if table_key not in source_tables:
                    continue
                old_scope, new_scope = (
                    f"old:workspace:{table_key}",
                    f"new:workspace:{table_key}",
                )
                check = _add_workspace_mapping(
                    source,
                    source_tables,
                    table_key,
                    quarantine_id,
                    store,
                    old_scope,
                    new_scope,
                    destination,
                    destination_tables,
                )
                if check is None:
                    workspace_checks[table_key] = {"status": "uncertain"}
                    uncertainties.append(
                        f"Could not verify workspace ownership mapping for {table_key}."
                    )
                else:
                    workspace_checks[table_key] = check
                    if check["status"] != "pass":
                        failures.append(
                            f"Workspace ownership changed unexpectedly for {table_key}."
                        )
            scope_checks = _scope_consistency(destination, destination_tables)
            for label, check in scope_checks.items():
                if check["status"] == "fail":
                    failures.append(f"Cross-workspace relation found in {label}.")
                elif check["status"] == "uncertain":
                    uncertainties.append(
                        f"Could not verify workspace consistency for {label}."
                    )
            if quarantine_counts.get("Workspace_workspacemembership", 0):
                failures.append(
                    "Quarantined workspace has memberships and is not isolated."
                )

            if failures:
                classification = "failure"
            elif uncertainties:
                classification = "uncertain"
            else:
                classification = "success"
            return {
                "report_version": 1,
                "operation": "legacy_migration_reconciliation",
                "classification": classification,
                "source": {
                    "name": before.name,
                    "table_counts": source_inventory["table_counts"],
                    "migration_history_available": source_migration_history_available,
                },
                "destination": {
                    "name": after.name,
                    "table_counts": destination_inventory["table_counts"],
                },
                "integrity": {
                    "before": source_inventory["integrity"],
                    "after": destination_inventory["integrity"],
                },
                "foreign_keys": {
                    "before_violations": source_inventory["foreign_keys"]["violations"],
                    "after_violations": destination_inventory["foreign_keys"][
                        "violations"
                    ],
                },
                "preservation": {
                    "status": "fail"
                    if failures
                    else ("uncertain" if uncertainties else "pass"),
                    "entity_checks": table_checks,
                    "relationship_checks": relation_checks,
                    "workspace_checks": workspace_checks,
                    "scope_consistency": scope_checks,
                },
                "transformations": transformations,
                "quarantine": quarantine_counts,
                "failures": failures,
                "uncertainties": uncertainties,
            }
    except sqlite3.DatabaseError as exc:
        raise ReconciliationError(
            "One of the SQLite databases could not be read or reconciled."
        ) from exc
    finally:
        store.close()


def write_report(report: dict, output_path: str | os.PathLike) -> Path:
    """Write a machine-readable report privately and refuse to overwrite."""
    output = _validate_new_path(output_path)
    descriptor = None
    temporary = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.taprepo-", dir=output.parent
        )
        temporary = Path(temporary_name)
        os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
        stream = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = None
        with stream as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.link(temporary, output)
        return output
    except OSError as exc:
        raise ReconciliationError(
            "The report could not be created or published safely."
        ) from exc
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _emit(report: dict, output_path: str | None):
    if output_path:
        output = write_report(report, output_path)
        report = {**report, "report_file": output.name}
    print(json.dumps(report, ensure_ascii=False, indent=2))


def _exit_code(classification: str) -> int:
    return {"success": 0, "uncertain": 3, "failure": 4}.get(classification, 2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taprepo-reconcile",
        description="Read-only TAPRepo SQLite inventory and legacy migration reconciliation",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser(
        "inventory", help="inventory a SQLite database read-only"
    )
    inventory.add_argument("database")
    inventory.add_argument("--output", help="new private JSON report path")
    backup = commands.add_parser(
        "backup", help="create a verified private SQLite backup"
    )
    backup.add_argument("database")
    backup.add_argument("--output", required=True)
    compare = commands.add_parser(
        "compare", help="reconcile before/after migration database copies"
    )
    compare.add_argument("--before", required=True)
    compare.add_argument("--after", required=True)
    compare.add_argument("--output", help="new private JSON report path")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "inventory":
            report = inventory_database(args.database)
        elif args.command == "backup":
            report = create_verified_backup(args.database, args.output)
        else:
            report = reconcile_databases(args.before, args.after)
        _emit(
            report, getattr(args, "output", None) if args.command != "backup" else None
        )
        return _exit_code(report["classification"])
    except ReconciliationError as exc:
        print(
            json.dumps(
                {"classification": "failure", "error": str(exc)}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
