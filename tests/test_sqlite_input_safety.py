import importlib
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class SQLiteInputSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    @staticmethod
    def _make_inventory_database(path, addresses):
        connection = sqlite3.connect(path)
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE Target_target (id INTEGER PRIMARY KEY, address TEXT)"
                )
                connection.executemany(
                    "INSERT INTO Target_target(address) VALUES (?)",
                    [(address,) for address in addresses],
                )
        finally:
            connection.close()

    @staticmethod
    def _make_v2_backup_database(path, addresses):
        connection = sqlite3.connect(path)
        try:
            connection.executescript("""
                CREATE TABLE django_migrations (app TEXT NOT NULL, name TEXT NOT NULL);
                CREATE TABLE Workspace_workspace (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE Workspace_workspacemembership (id INTEGER PRIMARY KEY, workspace_id INTEGER, user_id INTEGER, role TEXT);
                CREATE TABLE Target_target (id INTEGER PRIMARY KEY, address TEXT);
                CREATE TABLE Parameter_parameter (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE taprepo_document (id INTEGER PRIMARY KEY);
                CREATE TABLE taprepo_document_revision (id INTEGER PRIMARY KEY);
                INSERT INTO django_migrations VALUES
                    ('Workspace', '0001_initial'),
                    ('Knowledge', '0001_initial'),
                    ('Target', '0007_alter_site_address_alter_target_address_and_more'),
                    ('Parameter', '0007_site_workspace_alter_site_address_and_more');
            """)
            connection.executemany(
                "INSERT INTO Target_target(address) VALUES (?)",
                [(address,) for address in addresses],
            )
            connection.commit()
        finally:
            connection.close()

    def test_readonly_open_is_nonblocking_when_regular_input_becomes_fifo(self):
        for module_name in ("taprepo_backup", "taprepo_reconcile"):
            with self.subTest(module=module_name):
                source = self.root / f"{module_name}-fifo-race.sqlite3"
                self._make_inventory_database(source, ["regular.example"])
                api = importlib.import_module(module_name)
                error_type = getattr(
                    api, "BackupError", getattr(api, "ReconciliationError", ValueError)
                )
                real_open = os.open
                opened = False

                def replace_with_fifo(
                    path,
                    flags,
                    *args,
                    expected_source=source,
                    original_open=real_open,
                    **kwargs,
                ):
                    nonlocal opened
                    if Path(path) == expected_source:
                        expected_source.unlink()
                        os.mkfifo(expected_source)
                        opened = True
                        self.assertTrue(flags & getattr(os, "O_NONBLOCK", 0))
                    return original_open(path, flags, *args, **kwargs)

                with (
                    patch(f"{module_name}.os.open", side_effect=replace_with_fifo),
                    self.assertRaises(error_type),
                ):
                    api._readonly_connection(source)

                self.assertTrue(opened)

    def test_database_backups_reject_nonsticky_shared_output_parent(self):
        shared = self.root / "shared-output"
        shared.mkdir()
        shared.chmod(0o777)
        backup_source = self.root / "backup-parent-source.sqlite3"
        reconcile_source = self.root / "reconcile-parent-source.sqlite3"
        self._make_v2_backup_database(backup_source, ["backup.example"])
        self._make_inventory_database(reconcile_source, ["reconcile.example"])
        backup_api = importlib.import_module("taprepo_backup")
        reconcile_api = importlib.import_module("taprepo_reconcile")

        with (
            patch(
                "taprepo_backup.tempfile.mkstemp",
                side_effect=AssertionError("temp created"),
            ),
            self.assertRaises(backup_api.BackupError),
        ):
            backup_api.backup_database(backup_source, shared / "backup.sqlite3")
        with (
            patch(
                "taprepo_reconcile.tempfile.mkstemp",
                side_effect=AssertionError("temp created"),
            ),
            self.assertRaises(reconcile_api.ReconciliationError),
        ):
            reconcile_api.create_verified_backup(
                reconcile_source, shared / "reconcile.sqlite3"
            )

        self.assertEqual(list(shared.iterdir()), [])

    def test_sticky_shared_parent_owned_by_untrusted_uid_is_rejected(self):
        shared = self.root / "attacker-owned-sticky"
        shared.mkdir()
        shared.chmod(0o1777)
        filesystem = importlib.import_module("taprepo_filesystem")
        current_uid = os.geteuid()
        original_stat = Path.stat

        def report_attacker_owner(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if path == shared:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=current_uid + 1)
            return info

        with (
            patch("taprepo_filesystem.os.geteuid", return_value=current_uid),
            patch.object(Path, "stat", new=report_attacker_owner),
            self.assertRaises(ValueError),
        ):
            filesystem.secure_output_path(shared / "private-report.json")

    def test_backup_manifest_is_bounded_before_reading(self):
        source = self.root / "manifest-source.sqlite3"
        backup = self.root / "manifest-backup.sqlite3"
        self._make_v2_backup_database(source, ["manifest.example"])
        api = importlib.import_module("taprepo_backup")
        api.backup_database(source, backup)
        manifest = Path(f"{backup}.manifest.json")
        manifest.write_bytes(b" " * (64 * 1024 + 1))

        with (
            patch.object(
                Path, "read_text", side_effect=AssertionError("unbounded read")
            ),
            self.assertRaises(api.BackupError),
        ):
            api._verify_manifest(backup)

    def test_backup_manifest_must_be_a_json_object(self):
        source = self.root / "manifest-shape-source.sqlite3"
        backup = self.root / "manifest-shape-backup.sqlite3"
        self._make_v2_backup_database(source, ["manifest-shape.example"])
        api = importlib.import_module("taprepo_backup")
        api.backup_database(source, backup)
        Path(f"{backup}.manifest.json").write_text("[]", encoding="utf-8")

        with self.assertRaises(api.BackupError):
            api._verify_manifest(backup)

    def test_backup_cleans_first_temp_if_manifest_temp_creation_fails(self):
        source = self.root / "temp-cleanup-source.sqlite3"
        output = self.root / "temp-cleanup-output.sqlite3"
        self._make_v2_backup_database(source, ["temp-cleanup.example"])
        api = importlib.import_module("taprepo_backup")
        created = []
        real_new_temp = api._new_temp
        calls = 0

        def fail_second_temp(path):
            nonlocal calls
            calls += 1
            if calls == 1:
                temporary = real_new_temp(path)
                created.append(temporary)
                return temporary
            raise PermissionError("synthetic temp creation failure")

        with (
            patch("taprepo_backup._new_temp", side_effect=fail_second_temp),
            self.assertRaises(PermissionError),
        ):
            api.backup_database(source, output)

        self.assertEqual(calls, 2)
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())
        self.assertFalse(output.exists())
        self.assertFalse(Path(f"{output}.manifest.json").exists())

    def test_restore_creates_private_verified_output_and_refuses_overwrite(self):
        source = self.root / "restore-source.sqlite3"
        backup = self.root / "restore-backup.sqlite3"
        output = self.root / "restore-output.sqlite3"
        self._make_v2_backup_database(source, ["restore.example"])
        api = importlib.import_module("taprepo_backup")
        api.backup_database(source, backup)

        dry_run = api.restore_database(backup, None, dry_run=True)
        result = api.restore_database(backup, output)

        self.assertEqual(dry_run["status"], "valid")
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["integrity"], "ok")
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(output)) as restored:
            self.assertEqual(
                restored.execute("SELECT address FROM Target_target").fetchall(),
                [("restore.example",)],
            )
        original_output = output.read_bytes()
        with self.assertRaises(api.BackupError):
            api.restore_database(backup, output)
        self.assertEqual(output.read_bytes(), original_output)

    def test_backup_restores_uploads_and_keeps_local_references_as_metadata(self):
        source = self.root / "artifact-source.sqlite3"
        backup = self.root / "artifact-backup.sqlite3"
        output = self.root / "artifact-restored.sqlite3"
        artifact_root = self.root / "artifacts"
        artifact_root.mkdir(mode=0o700)
        private_name = "a" * 32
        private_content = b"private evidence"
        private_file = artifact_root / private_name
        private_file.write_bytes(private_content)
        private_file.chmod(0o600)
        self._make_v2_backup_database(source, ["example.test"])
        with closing(sqlite3.connect(source)) as connection:
            connection.execute("""
                CREATE TABLE Target_evidenceartifact (
                    id INTEGER PRIMARY KEY, file TEXT, sha256 TEXT,
                    size_bytes INTEGER, storage_mode TEXT, local_path TEXT
                )
            """)
            connection.executemany(
                "INSERT INTO Target_evidenceartifact "
                "(file, sha256, size_bytes, storage_mode, local_path) VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        private_name,
                        hashlib.sha256(private_content).hexdigest(),
                        len(private_content),
                        "upload",
                        "",
                    ),
                    ("", "b" * 64, 2_000_000_000, "local", "archive/large.zip"),
                ],
            )
            connection.commit()

        api = importlib.import_module("taprepo_backup")
        with patch.dict(os.environ, {"TAPREPO_ARTIFACT_ROOT": str(artifact_root)}):
            result = api.backup_database(source, backup)
            self.assertEqual(result["artifact_count"], 1)
            manifest = json.loads(Path(f"{backup}.manifest.json").read_text())
            self.assertEqual(manifest["artifacts"]["count"], 1)
            with zipfile.ZipFile(Path(f"{backup}.artifacts.zip")) as archive:
                self.assertEqual(archive.namelist(), [private_name])
                self.assertEqual(archive.read(private_name), private_content)
            self.assertEqual(api.restore_database(backup, None, dry_run=True)["status"], "valid")
            private_file.unlink()
            self.assertEqual(api.restore_database(backup, output)["status"], "restored")

        self.assertEqual(private_file.read_bytes(), private_content)
        with closing(sqlite3.connect(output)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT storage_mode, local_path FROM Target_evidenceartifact ORDER BY id"
                ).fetchall(),
                [("upload", ""), ("local", "archive/large.zip")],
            )

    def test_restore_cleans_temporary_output_after_copy_failure(self):
        source = self.root / "restore-failure-source.sqlite3"
        backup = self.root / "restore-failure-backup.sqlite3"
        output = self.root / "restore-failure-output.sqlite3"
        self._make_v2_backup_database(source, ["restore-failure.example"])
        api = importlib.import_module("taprepo_backup")
        api.backup_database(source, backup)

        with (
            patch(
                "taprepo_backup._backup_sqlite",
                side_effect=sqlite3.OperationalError("synthetic failure"),
            ),
            self.assertRaises(sqlite3.OperationalError),
        ):
            api.restore_database(backup, output)

        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(f".{output.name}.taprepo-*")), [])

    def test_backup_database_includes_committed_rows_from_open_wal_database(self):
        source = self.root / "wal-backup-source.sqlite3"
        backup = self.root / "wal-backup-output.sqlite3"
        self._make_v2_backup_database(source, ["base.example"])
        writer = sqlite3.connect(source)
        self.addCleanup(writer.close)
        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        writer.execute(
            "INSERT INTO Target_target(address) VALUES (?)", ("wal-committed.example",)
        )
        writer.commit()
        self.assertTrue(Path(f"{source}-wal").exists())

        api = importlib.import_module("taprepo_backup")
        api.backup_database(source, backup)

        with closing(sqlite3.connect(backup)) as restored:
            addresses = restored.execute(
                "SELECT address FROM Target_target ORDER BY address"
            ).fetchall()
        self.assertEqual(addresses, [("base.example",), ("wal-committed.example",)])

    def test_inventory_uses_the_opened_database_after_path_replacement(self):
        source = self.root / "source.sqlite3"
        opened_source = self.root / "opened-source.sqlite3"
        decoy = self.root / "decoy.sqlite3"
        self._make_inventory_database(source, ["original.example"])
        self._make_inventory_database(decoy, ["d" * 12000, "e" * 12000])
        source_size = source.stat().st_size
        api = importlib.import_module("taprepo_reconcile")
        real_connect = sqlite3.connect
        replaced = False

        def replace_path_then_connect(database, *args, **kwargs):
            nonlocal replaced
            if not replaced:
                source.rename(opened_source)
                source.symlink_to(decoy)
                replaced = True
            return real_connect(database, *args, **kwargs)

        try:
            with patch(
                "taprepo_reconcile.sqlite3.connect",
                side_effect=replace_path_then_connect,
            ):
                report = api.inventory_database(source)
        finally:
            if source.is_symlink():
                source.unlink()
            if opened_source.exists():
                opened_source.rename(source)

        self.assertTrue(replaced)
        self.assertEqual(report["table_counts"]["Target_target"], 1)
        self.assertEqual(report["database"]["size_bytes"], source_size)

    def test_backup_connection_uses_the_opened_database_after_path_replacement(self):
        source = self.root / "backup-source.sqlite3"
        opened_source = self.root / "backup-opened-source.sqlite3"
        decoy = self.root / "backup-decoy.sqlite3"
        self._make_inventory_database(source, ["original.example"])
        self._make_inventory_database(decoy, ["decoy-one.example", "decoy-two.example"])
        api = importlib.import_module("taprepo_backup")
        real_connect = sqlite3.connect
        replaced = False

        def replace_path_then_connect(database, *args, **kwargs):
            nonlocal replaced
            if not replaced:
                source.rename(opened_source)
                source.symlink_to(decoy)
                replaced = True
            return real_connect(database, *args, **kwargs)

        try:
            with patch(
                "taprepo_backup.sqlite3.connect", side_effect=replace_path_then_connect
            ):
                connection = api._readonly_connection(source)
                try:
                    count = connection.execute(
                        "SELECT COUNT(*) FROM Target_target"
                    ).fetchone()[0]
                finally:
                    connection.close()
        finally:
            if source.is_symlink():
                source.unlink()
            if opened_source.exists():
                opened_source.rename(source)

        self.assertTrue(replaced)
        self.assertEqual(count, 1)

    def test_backup_database_copies_the_opened_source_after_path_replacement(self):
        source = self.root / "backup-operation-source.sqlite3"
        opened_source = self.root / "backup-operation-opened-source.sqlite3"
        decoy = self.root / "backup-operation-decoy.sqlite3"
        output = self.root / "backup-operation-output.sqlite3"
        self._make_v2_backup_database(source, ["original.example"])
        self._make_v2_backup_database(decoy, ["decoy-one.example", "decoy-two.example"])
        api = importlib.import_module("taprepo_backup")
        real_connect = sqlite3.connect
        replaced = False

        def replace_path_then_connect(database, *args, **kwargs):
            nonlocal replaced
            if not replaced:
                source.rename(opened_source)
                source.symlink_to(decoy)
                replaced = True
            return real_connect(database, *args, **kwargs)

        try:
            with patch(
                "taprepo_backup.sqlite3.connect", side_effect=replace_path_then_connect
            ):
                report = api.backup_database(source, output)
        finally:
            if source.is_symlink():
                source.unlink()
            if opened_source.exists():
                opened_source.rename(source)

        with closing(real_connect(output)) as backup:
            count = backup.execute("SELECT COUNT(*) FROM Target_target").fetchone()[0]
        self.assertTrue(replaced)
        self.assertEqual(count, 1)
        self.assertEqual(report["integrity"], "ok")

    def test_reconciliation_backup_copies_the_opened_source_after_path_replacement(
        self,
    ):
        source = self.root / "reconcile-backup-source.sqlite3"
        opened_source = self.root / "reconcile-backup-opened-source.sqlite3"
        decoy = self.root / "reconcile-backup-decoy.sqlite3"
        output = self.root / "reconcile-backup-output.sqlite3"
        self._make_inventory_database(source, ["original.example"])
        self._make_inventory_database(decoy, ["decoy-one.example", "decoy-two.example"])
        api = importlib.import_module("taprepo_reconcile")
        real_connect = sqlite3.connect
        replaced = False

        def replace_path_then_connect(database, *args, **kwargs):
            nonlocal replaced
            if not replaced:
                source.rename(opened_source)
                source.symlink_to(decoy)
                replaced = True
            return real_connect(database, *args, **kwargs)

        try:
            with patch(
                "taprepo_reconcile.sqlite3.connect",
                side_effect=replace_path_then_connect,
            ):
                report = api.create_verified_backup(source, output)
        finally:
            if source.is_symlink():
                source.unlink()
            if opened_source.exists():
                opened_source.rename(source)

        with closing(real_connect(output)) as backup:
            count = backup.execute("SELECT COUNT(*) FROM Target_target").fetchone()[0]
        self.assertTrue(replaced)
        self.assertEqual(count, 1)
        self.assertEqual(report["integrity"], "ok")


if __name__ == "__main__":
    unittest.main()
