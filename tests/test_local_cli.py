import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


@contextmanager
def _database_connection(path):
    connection = sqlite3.connect(path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CLI = REPOSITORY_ROOT / "taprepo"


class LocalCliTests(unittest.TestCase):
    def run_cli(self, database_path, *arguments):
        env = os.environ.copy()
        for name in ("SECRET_KEY", "TAPREPO_URL", "TAPREPO_USER", "TAPREPO_PASS"):
            env.pop(name, None)
        env["TAPREPO_DB_PATH"] = str(database_path)
        return subprocess.run(
            [sys.executable, str(CLI), *arguments],
            cwd=REPOSITORY_ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_help_does_not_initialize_django_or_create_a_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "not-created.sqlite3"
            result = self.run_cli(database, "--help")

            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertIn("init", result.stdout)
            self.assertFalse(database.exists())

    def test_init_creates_private_database_and_doctor_reports_capabilities(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "taprepo.sqlite3"
            initialized = self.run_cli(database, "init")

            self.assertEqual(initialized.returncode, 0, msg=initialized.stderr)
            self.assertTrue(database.is_file())
            self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)
            with _database_connection(database) as connection:
                self.assertEqual(
                    connection.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                self.assertTrue(
                    connection.execute(
                        "SELECT 1 FROM django_migrations WHERE app='Parameter' AND name LIKE '0007_%'"
                    ).fetchone()
                )

            doctor = self.run_cli(database, "doctor", "--json")
            report = json.loads(doctor.stdout)
            self.assertEqual(doctor.returncode, 0, msg=doctor.stderr)
            self.assertTrue(report["database"]["initialized"])
            self.assertTrue(report["sqlite"]["fts5"])

    def test_local_workspace_target_and_parameter_crud_needs_no_server(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "taprepo.sqlite3"
            initialized = self.run_cli(database, "init")
            self.assertEqual(initialized.returncode, 0, msg=initialized.stderr)

            created_workspace = self.run_cli(
                database, "workspace", "create", "--name", "demo", "--json"
            )
            self.assertEqual(
                created_workspace.returncode, 0, msg=created_workspace.stderr
            )
            workspace_id = json.loads(created_workspace.stdout)["id"]

            created_target = self.run_cli(
                database,
                "target",
                "add",
                "--workspace",
                str(workspace_id),
                "--address",
                "example.test",
                "--ip",
                "192.0.2.1",
                "--json",
            )
            self.assertEqual(created_target.returncode, 0, msg=created_target.stderr)
            self.assertEqual(
                json.loads(created_target.stdout)["target"]["ips"],
                [{"ip": "192.0.2.1"}],
            )

            parameters = self.run_cli(
                database,
                "parameter",
                "add",
                "--workspace",
                str(workspace_id),
                "--name",
                "user_id",
                "--name",
                "order_id",
                "--site",
                "example.test",
                "--type",
                "IDOR",
                "--json",
            )
            self.assertEqual(parameters.returncode, 0, msg=parameters.stderr)
            listed = self.run_cli(
                database,
                "parameter",
                "list",
                "--workspace",
                str(workspace_id),
                "--site",
                "example.test",
                "--json",
            )
            self.assertEqual(listed.returncode, 0, msg=listed.stderr)
            self.assertEqual(
                {row["name"] for row in json.loads(listed.stdout)},
                {"user_id", "order_id"},
            )

            invalid = self.run_cli(
                database,
                "target",
                "add",
                "--workspace",
                str(workspace_id),
                "--address",
                "invalid.test",
                "--cidr",
                "not-a-cidr",
                "--json",
            )
            self.assertNotEqual(invalid.returncode, 0)
            targets = self.run_cli(
                database, "target", "list", "--workspace", str(workspace_id), "--json"
            )
            self.assertEqual(len(json.loads(targets.stdout)), 1)

    def test_document_add_search_update_delete_and_index_rebuild(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "taprepo.sqlite3"
            note = root / "notes.md"
            note.write_text(
                "FirstRevisionMarker documents a bounded remediation.", encoding="utf-8"
            )
            initialized = self.run_cli(database, "init")
            self.assertEqual(initialized.returncode, 0, msg=initialized.stderr)
            created_workspace = self.run_cli(
                database, "workspace", "create", "--name", "knowledge", "--json"
            )
            workspace_id = json.loads(created_workspace.stdout)["id"]

            added = self.run_cli(
                database,
                "document",
                "add",
                str(note),
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(added.returncode, 0, msg=added.stderr)
            document_id = json.loads(added.stdout)["id"]
            symlink = root / "linked.md"
            symlink.symlink_to(note)
            rejected_link = self.run_cli(
                database,
                "document",
                "add",
                str(symlink),
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertNotEqual(rejected_link.returncode, 0)
            documents = self.run_cli(
                database,
                "document",
                "list",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(len(json.loads(documents.stdout)), 1)

            search = self.run_cli(
                database,
                "search",
                "FirstRevisionMarker",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(search.returncode, 0, msg=search.stderr)
            self.assertEqual(
                json.loads(search.stdout)["sources"][0]["document_id"], document_id
            )

            note.write_text(
                "SecondRevisionMarker replaces the prior evidence.", encoding="utf-8"
            )
            updated = self.run_cli(
                database,
                "document",
                "update",
                str(document_id),
                str(note),
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(updated.returncode, 0, msg=updated.stderr)
            old_search = self.run_cli(
                database,
                "search",
                "FirstRevisionMarker",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            new_search = self.run_cli(
                database,
                "search",
                "SecondRevisionMarker",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(old_search.returncode, 0, msg=old_search.stderr)
            self.assertEqual(json.loads(old_search.stdout)["sources"], [])
            self.assertEqual(json.loads(new_search.stdout)["sources"][0]["revision"], 2)

            index_status = self.run_cli(
                database,
                "index",
                "status",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(index_status.returncode, 0, msg=index_status.stderr)
            self.assertEqual(json.loads(index_status.stdout)["indexed_revisions"], 1)

            rebuilt = self.run_cli(
                database, "index", "rebuild", "--workspace", str(workspace_id), "--json"
            )
            self.assertEqual(rebuilt.returncode, 0, msg=rebuilt.stderr)
            removed = self.run_cli(
                database,
                "document",
                "delete",
                str(document_id),
                "--workspace",
                str(workspace_id),
                "--confirm-delete",
                "--json",
            )
            self.assertEqual(removed.returncode, 0, msg=removed.stderr)
            final_search = self.run_cli(
                database,
                "search",
                "SecondRevisionMarker",
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertEqual(json.loads(final_search.stdout)["sources"], [])

    def test_backup_restore_and_streaming_jsonl_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_db = root / "source.sqlite3"
            source_workspace_result = self.run_cli(
                source_db,
                "init",
            )
            self.assertEqual(
                source_workspace_result.returncode,
                0,
                msg=source_workspace_result.stderr,
            )
            source_workspace = json.loads(
                self.run_cli(
                    source_db, "workspace", "create", "--name", "source", "--json"
                ).stdout
            )["id"]
            self.assertEqual(
                self.run_cli(
                    source_db,
                    "target",
                    "add",
                    "--workspace",
                    str(source_workspace),
                    "--address",
                    "export.test",
                ).returncode,
                0,
            )
            self.assertEqual(
                self.run_cli(
                    source_db,
                    "parameter",
                    "add",
                    "--workspace",
                    str(source_workspace),
                    "--name",
                    "user_id",
                    "--site",
                    "export.test",
                    "--type",
                    "IDOR",
                ).returncode,
                0,
            )
            note = root / "knowledge.md"
            note.write_text("PortableEvidenceMarker is preserved.", encoding="utf-8")
            self.assertEqual(
                self.run_cli(
                    source_db,
                    "document",
                    "add",
                    str(note),
                    "--workspace",
                    str(source_workspace),
                ).returncode,
                0,
            )

            export_path = root / "records.jsonl"
            exported = self.run_cli(
                source_db,
                "export",
                "--workspace",
                str(source_workspace),
                "--format",
                "jsonl",
                "--output",
                str(export_path),
                "--json",
            )
            self.assertEqual(exported.returncode, 0, msg=exported.stderr)
            self.assertEqual(stat.S_IMODE(export_path.stat().st_mode), 0o600)
            self.assertGreater(
                len(export_path.read_text(encoding="utf-8").splitlines()), 0
            )

            import_db = root / "import.sqlite3"
            self.assertEqual(self.run_cli(import_db, "init").returncode, 0)
            import_workspace = json.loads(
                self.run_cli(
                    import_db, "workspace", "create", "--name", "import", "--json"
                ).stdout
            )["id"]
            dry_run = self.run_cli(
                import_db,
                "import",
                str(export_path),
                "--workspace",
                str(import_workspace),
                "--dry-run",
                "--json",
            )
            self.assertEqual(dry_run.returncode, 0, msg=dry_run.stderr)
            self.assertEqual(
                self.run_cli(
                    import_db,
                    "target",
                    "list",
                    "--workspace",
                    str(import_workspace),
                    "--json",
                ).stdout.strip(),
                "[]",
            )
            imported = self.run_cli(
                import_db,
                "import",
                str(export_path),
                "--workspace",
                str(import_workspace),
                "--json",
            )
            self.assertEqual(imported.returncode, 0, msg=imported.stderr)
            self.assertEqual(
                len(
                    json.loads(
                        self.run_cli(
                            import_db,
                            "target",
                            "list",
                            "--workspace",
                            str(import_workspace),
                            "--json",
                        ).stdout
                    )
                ),
                1,
            )
            parameter_rows = json.loads(
                self.run_cli(
                    import_db,
                    "parameter",
                    "list",
                    "--workspace",
                    str(import_workspace),
                    "--json",
                ).stdout
            )
            self.assertEqual([row["name"] for row in parameter_rows], ["user_id"])
            self.assertEqual(parameter_rows[0]["site"], [{"address": "export.test"}])
            self.assertEqual(parameter_rows[0]["type"], [{"name": "IDOR"}])
            search = self.run_cli(
                import_db,
                "search",
                "PortableEvidenceMarker",
                "--workspace",
                str(import_workspace),
                "--json",
            )
            self.assertEqual(len(json.loads(search.stdout)["sources"]), 1)

            backup_path = root / "source-backup.sqlite3"
            backed_up = self.run_cli(
                source_db, "backup", "--output", str(backup_path), "--json"
            )
            self.assertEqual(backed_up.returncode, 0, msg=backed_up.stderr)
            self.assertTrue(Path(str(backup_path) + ".manifest.json").is_file())
            restored_db = root / "restored.sqlite3"
            restored = self.run_cli(
                source_db,
                "restore",
                "--input",
                str(backup_path),
                "--output",
                str(restored_db),
                "--json",
            )
            self.assertEqual(restored.returncode, 0, msg=restored.stderr)
            self.assertEqual(
                len(
                    json.loads(
                        self.run_cli(
                            restored_db,
                            "target",
                            "list",
                            "--workspace",
                            str(source_workspace),
                            "--json",
                        ).stdout
                    )
                ),
                1,
            )
            restored_search = self.run_cli(
                restored_db,
                "search",
                "PortableEvidenceMarker",
                "--workspace",
                str(source_workspace),
                "--json",
            )
            self.assertEqual(len(json.loads(restored_search.stdout)["sources"]), 1)

    def test_import_validation_rejects_whole_batch_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "taprepo.sqlite3"
            self.assertEqual(self.run_cli(database, "init").returncode, 0)
            workspace_id = json.loads(
                self.run_cli(
                    database, "workspace", "create", "--name", "atomic", "--json"
                ).stdout
            )["id"]
            records = [
                {
                    "schema_version": 1,
                    "record_type": "target",
                    "data": {"address": "would-be-created.test"},
                },
                {
                    "schema_version": 1,
                    "record_type": "target",
                    "data": {"address": "invalid.test", "cidrs": ["not-a-cidr"]},
                },
            ]
            source = root / "invalid.jsonl"
            source.write_text(
                "\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8"
            )

            result = self.run_cli(
                database,
                "import",
                str(source),
                "--workspace",
                str(workspace_id),
                "--json",
            )
            self.assertNotEqual(result.returncode, 0)
            targets = self.run_cli(
                database, "target", "list", "--workspace", str(workspace_id), "--json"
            )
            self.assertEqual(targets.stdout.strip(), "[]")

    def test_init_refuses_database_in_group_or_world_writable_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "shared"
            parent.mkdir(mode=0o700)
            parent.chmod(0o777)
            database = parent / "taprepo.sqlite3"

            result = self.run_cli(database, "init")

            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "group/world writable", (result.stdout + result.stderr).lower()
            )
            self.assertFalse(database.exists())

    def test_init_refuses_symlinked_parent_without_creating_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual_parent = root / "actual"
            actual_parent.mkdir(mode=0o700)
            linked_parent = root / "linked"
            linked_parent.symlink_to(actual_parent, target_is_directory=True)
            database = linked_parent / "taprepo.sqlite3"

            result = self.run_cli(database, "init")

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(database.exists())
            self.assertFalse((actual_parent / database.name).exists())

    def test_init_refuses_dangling_database_symlink_without_creating_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "not-created.sqlite3"
            linked_database = root / "linked.sqlite3"
            linked_database.symlink_to(target)

            result = self.run_cli(linked_database, "init")

            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(linked_database.is_symlink())
            self.assertFalse(target.exists())

    def test_init_refuses_preexisting_unmarked_database_without_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "unmarked.sqlite3"
            with _database_connection(database) as connection:
                connection.execute("CREATE TABLE keep_me (value TEXT NOT NULL)")
                connection.execute("INSERT INTO keep_me VALUES ('synthetic')")
            database.chmod(0o600)
            with _database_connection(database) as connection:
                before = (
                    connection.execute(
                        "SELECT sql FROM sqlite_master ORDER BY name"
                    ).fetchall(),
                    connection.execute("SELECT value FROM keep_me").fetchall(),
                )

            result = self.run_cli(database, "init")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("refus", (result.stdout + result.stderr).lower())
            with _database_connection(database) as connection:
                after = (
                    connection.execute(
                        "SELECT sql FROM sqlite_master ORDER BY name"
                    ).fetchall(),
                    connection.execute("SELECT value FROM keep_me").fetchall(),
                )
            self.assertEqual(after, before)

    def test_parameter_site_filter_excludes_foreign_workspace_associations(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "taprepo.sqlite3"
            self.assertEqual(self.run_cli(database, "init").returncode, 0)
            local_workspace = json.loads(
                self.run_cli(
                    database, "workspace", "create", "--name", "local", "--json"
                ).stdout
            )["id"]
            foreign_workspace = json.loads(
                self.run_cli(
                    database, "workspace", "create", "--name", "foreign", "--json"
                ).stdout
            )["id"]
            self.assertEqual(
                self.run_cli(
                    database,
                    "parameter",
                    "add",
                    "--workspace",
                    str(local_workspace),
                    "--name",
                    "local_parameter",
                    "--json",
                ).returncode,
                0,
            )
            self.assertEqual(
                self.run_cli(
                    database,
                    "parameter",
                    "add",
                    "--workspace",
                    str(foreign_workspace),
                    "--name",
                    "foreign_parameter",
                    "--site",
                    "foreign-site.test",
                    "--json",
                ).returncode,
                0,
            )
            with _database_connection(database) as connection:
                parameter_id = connection.execute(
                    "SELECT id FROM Parameter_parameter WHERE workspace_id=? AND name=?",
                    (local_workspace, "local_parameter"),
                ).fetchone()[0]
                site_id = connection.execute(
                    "SELECT id FROM Parameter_site WHERE workspace_id=? AND address=?",
                    (foreign_workspace, "foreign-site.test"),
                ).fetchone()[0]
                connection.execute(
                    "INSERT INTO Parameter_parameter_site(parameter_id, site_id) VALUES (?, ?)",
                    (parameter_id, site_id),
                )

            listed = self.run_cli(
                database,
                "parameter",
                "list",
                "--workspace",
                str(local_workspace),
                "--site",
                "foreign-site.test",
                "--json",
            )

            self.assertEqual(listed.returncode, 0, msg=listed.stderr)
            self.assertEqual(json.loads(listed.stdout), [])

    def test_read_text_file_rejects_growth_after_preflight_without_unbounded_read(self):
        import taprepo_cli

        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "growing.md"
            input_path.write_bytes(b"ok")
            package = types.ModuleType("Knowledge")
            package.__path__ = []
            services = types.ModuleType("Knowledge.services")
            services.__dict__["MAX_DOCUMENT_BYTES"] = 32
            original_read = os.read
            original_open = os.open
            requested_sizes = []
            grew = False

            def grow_then_read(descriptor, size):
                nonlocal grew
                requested_sizes.append(size)
                if not grew:
                    grew = True
                    growth_fd = original_open(input_path, os.O_WRONLY | os.O_APPEND)
                    try:
                        os.write(growth_fd, b"g" * 64)
                    finally:
                        os.close(growth_fd)
                return original_read(descriptor, size)

            with (
                patch.dict(
                    sys.modules, {"Knowledge": package, "Knowledge.services": services}
                ),
                patch("taprepo_cli.os.read", side_effect=grow_then_read),
                self.assertRaises(taprepo_cli.CliError),
            ):
                taprepo_cli.read_text_file(str(input_path))

        self.assertTrue(grew)
        self.assertTrue(requested_sizes)
        self.assertTrue(all(0 < size <= 33 for size in requested_sizes))

    def test_read_text_file_refuses_path_replacement_with_symlink(self):
        import taprepo_cli

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "notes.md"
            secret = root / "secret.md"
            input_path.write_text("original", encoding="utf-8")
            secret.write_text("synthetic-secret", encoding="utf-8")
            package = types.ModuleType("Knowledge")
            package.__path__ = []
            services = types.ModuleType("Knowledge.services")
            services.__dict__["MAX_DOCUMENT_BYTES"] = 1024
            original_open = os.open
            swapped = False

            def replace_with_symlink(path, flags, *args, **kwargs):
                nonlocal swapped
                if Path(path) == input_path and not swapped:
                    input_path.unlink()
                    input_path.symlink_to(secret)
                    swapped = True
                    self.assertTrue(flags & getattr(os, "O_NOFOLLOW", 0))
                return original_open(path, flags, *args, **kwargs)

            with (
                patch.dict(
                    sys.modules, {"Knowledge": package, "Knowledge.services": services}
                ),
                patch("taprepo_cli.os.open", side_effect=replace_with_symlink),
                self.assertRaises(taprepo_cli.CliError),
            ):
                taprepo_cli.read_text_file(str(input_path))

            self.assertTrue(swapped)

    def test_init_refuses_group_or_world_readable_existing_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "exposed.sqlite3"
            with _database_connection(database) as connection:
                connection.execute("CREATE TABLE private_data (value TEXT)")
                connection.execute("INSERT INTO private_data VALUES ('synthetic')")
            database.chmod(0o644)

            result = self.run_cli(database, "init")

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("permission", (result.stdout + result.stderr).lower())
            with _database_connection(database) as connection:
                self.assertEqual(
                    connection.execute("SELECT value FROM private_data").fetchone()[0],
                    "synthetic",
                )


if __name__ == "__main__":
    unittest.main()
