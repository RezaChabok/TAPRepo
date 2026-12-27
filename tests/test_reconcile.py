import hashlib
import importlib
import json
import sqlite3
import tempfile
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


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.before = self.root / "legacy.sqlite3"
        self.after = self.root / "migrated.sqlite3"
        self._make_before()
        self._make_after()

    def api(self):
        try:
            return importlib.import_module("taprepo_reconcile")
        except ModuleNotFoundError as exc:
            self.fail(f"legacy reconciliation API is missing: {exc}")

    def _make_before(self):
        with _database_connection(self.before) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE Workspace_workspace (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, is_quarantined INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE Target_target (
                    id INTEGER PRIMARY KEY, address TEXT, name TEXT, behind_cdn INTEGER
                );
                CREATE TABLE Target_site (
                    id INTEGER PRIMARY KEY, address TEXT, name TEXT, behind_cdn INTEGER
                );
                CREATE TABLE Target_vulnerability (
                    id INTEGER PRIMARY KEY, name TEXT, attack_vector TEXT, description TEXT,
                    cvss TEXT, write_up TEXT, report TEXT
                );
                CREATE TABLE Target_subdomain (id INTEGER PRIMARY KEY, address TEXT);
                CREATE TABLE Target_target_subdomains (
                    target_id INTEGER REFERENCES Target_target(id),
                    subdomain_id INTEGER REFERENCES Target_subdomain(id),
                    PRIMARY KEY(target_id, subdomain_id)
                );
                CREATE TABLE Target_ip (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_cidr (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_asn (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_target_ips (
                    target_id INTEGER REFERENCES Target_target(id), ip_id INTEGER REFERENCES Target_ip(id),
                    PRIMARY KEY(target_id, ip_id)
                );
                CREATE TABLE Target_target_cidrs (
                    target_id INTEGER REFERENCES Target_target(id), cidr_id INTEGER REFERENCES Target_cidr(id),
                    PRIMARY KEY(target_id, cidr_id)
                );
                CREATE TABLE Target_target_asns (
                    target_id INTEGER REFERENCES Target_target(id), asn_id INTEGER REFERENCES Target_asn(id),
                    PRIMARY KEY(target_id, asn_id)
                );
                CREATE TABLE Target_site_subdomains (
                    site_id INTEGER REFERENCES Target_site(id), subdomain_id INTEGER REFERENCES Target_subdomain(id),
                    PRIMARY KEY(site_id, subdomain_id)
                );
                CREATE TABLE Target_site_ips (
                    site_id INTEGER REFERENCES Target_site(id), ip_id INTEGER REFERENCES Target_ip(id),
                    PRIMARY KEY(site_id, ip_id)
                );
                CREATE TABLE Target_site_cidrs (
                    site_id INTEGER REFERENCES Target_site(id), cidr_id INTEGER REFERENCES Target_cidr(id),
                    PRIMARY KEY(site_id, cidr_id)
                );
                CREATE TABLE Target_site_asns (
                    site_id INTEGER REFERENCES Target_site(id), asn_id INTEGER REFERENCES Target_asn(id),
                    PRIMARY KEY(site_id, asn_id)
                );
                CREATE TABLE Target_target_SubSite (
                    target_id INTEGER REFERENCES Target_target(id),
                    site_id INTEGER REFERENCES Target_site(id),
                    PRIMARY KEY(target_id, site_id)
                );
                CREATE TABLE Target_target_vulnerabilities (
                    target_id INTEGER REFERENCES Target_target(id),
                    vulnerability_id INTEGER REFERENCES Target_vulnerability(id),
                    PRIMARY KEY(target_id, vulnerability_id)
                );
                CREATE TABLE Target_site_vulnerabilities (
                    site_id INTEGER REFERENCES Target_site(id),
                    vulnerability_id INTEGER REFERENCES Target_vulnerability(id),
                    PRIMARY KEY(site_id, vulnerability_id)
                );
                CREATE TABLE Parameter_parameter (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, count INTEGER NOT NULL,
                    workspace_id INTEGER
                );
                CREATE TABLE Parameter_site (id INTEGER PRIMARY KEY, address TEXT NOT NULL UNIQUE);
                CREATE TABLE Parameter_parameter_site (
                    parameter_id INTEGER REFERENCES Parameter_parameter(id),
                    site_id INTEGER REFERENCES Parameter_site(id),
                    PRIMARY KEY(parameter_id, site_id)
                );
                CREATE TABLE Parameter_type (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE Parameter_parameter_type (
                    parameter_id INTEGER REFERENCES Parameter_parameter(id),
                    type_id INTEGER REFERENCES Parameter_type(id),
                    PRIMARY KEY(parameter_id, type_id)
                );
                INSERT INTO Workspace_workspace VALUES (10, 'alpha', 0), (11, 'beta', 0);
                INSERT INTO Target_target VALUES
                    (1, 'one.example', 'One', 0), (2, 'two.example', 'Two', 1);
                INSERT INTO Target_site VALUES (1, 'app.example', 'App', 0);
                INSERT INTO Target_vulnerability VALUES
                    (1, 'IDOR order', 'IDOR', 'evidence retained', '7.5', 'writeup', 'report'),
                    (2, 'Unlinked note', 'XSS', 'orphan retained', NULL, NULL, NULL);
                INSERT INTO Target_subdomain VALUES (1, 'api.example');
                INSERT INTO Target_target_subdomains VALUES (1, 1);
                INSERT INTO Target_target_SubSite VALUES (1, 1);
                INSERT INTO Target_target_vulnerabilities VALUES (1, 1), (2, 1);
                INSERT INTO Target_site_vulnerabilities VALUES (1, 1);
                INSERT INTO Parameter_parameter VALUES
                    (1, 'user_id', 3, 10), (2, 'order_id', 2, 11), (3, 'legacy_id', 1, NULL);
                INSERT INTO Parameter_site VALUES
                    (1, 'shared.example'), (2, 'legacy.example'), (3, 'unlinked.example');
                INSERT INTO Parameter_parameter_site VALUES (1, 1), (2, 1), (3, 2);
                INSERT INTO Parameter_type VALUES (1, 'IDOR');
                INSERT INTO Parameter_parameter_type VALUES (1, 1), (2, 1);
            """)

    def _make_after(self):
        with _database_connection(self.after) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE Workspace_workspace (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, is_quarantined INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE Workspace_workspacemembership (
                    id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES Workspace_workspace(id),
                    user_id INTEGER NOT NULL, role TEXT NOT NULL
                );
                CREATE TABLE Target_target (
                    id INTEGER PRIMARY KEY, address TEXT, name TEXT, behind_cdn INTEGER,
                    workspace_id INTEGER NOT NULL REFERENCES Workspace_workspace(id)
                );
                CREATE TABLE Target_site (
                    id INTEGER PRIMARY KEY, address TEXT, name TEXT, behind_cdn INTEGER,
                    workspace_id INTEGER NOT NULL REFERENCES Workspace_workspace(id)
                );
                CREATE TABLE Target_findingtype (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE Target_vulnerability (
                    id INTEGER PRIMARY KEY, name TEXT, attack_vector TEXT, description TEXT,
                    cvss TEXT, write_up TEXT, report TEXT,
                    finding_type_id INTEGER REFERENCES Target_findingtype(id)
                );
                CREATE TABLE Target_subdomain (id INTEGER PRIMARY KEY, address TEXT);
                CREATE TABLE Target_target_subdomains (
                    target_id INTEGER REFERENCES Target_target(id),
                    subdomain_id INTEGER REFERENCES Target_subdomain(id),
                    PRIMARY KEY(target_id, subdomain_id)
                );
                CREATE TABLE Target_ip (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_cidr (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_asn (id INTEGER PRIMARY KEY, ip TEXT);
                CREATE TABLE Target_target_ips (
                    target_id INTEGER REFERENCES Target_target(id), ip_id INTEGER REFERENCES Target_ip(id),
                    PRIMARY KEY(target_id, ip_id)
                );
                CREATE TABLE Target_target_cidrs (
                    target_id INTEGER REFERENCES Target_target(id), cidr_id INTEGER REFERENCES Target_cidr(id),
                    PRIMARY KEY(target_id, cidr_id)
                );
                CREATE TABLE Target_target_asns (
                    target_id INTEGER REFERENCES Target_target(id), asn_id INTEGER REFERENCES Target_asn(id),
                    PRIMARY KEY(target_id, asn_id)
                );
                CREATE TABLE Target_site_subdomains (
                    site_id INTEGER REFERENCES Target_site(id), subdomain_id INTEGER REFERENCES Target_subdomain(id),
                    PRIMARY KEY(site_id, subdomain_id)
                );
                CREATE TABLE Target_site_ips (
                    site_id INTEGER REFERENCES Target_site(id), ip_id INTEGER REFERENCES Target_ip(id),
                    PRIMARY KEY(site_id, ip_id)
                );
                CREATE TABLE Target_site_cidrs (
                    site_id INTEGER REFERENCES Target_site(id), cidr_id INTEGER REFERENCES Target_cidr(id),
                    PRIMARY KEY(site_id, cidr_id)
                );
                CREATE TABLE Target_site_asns (
                    site_id INTEGER REFERENCES Target_site(id), asn_id INTEGER REFERENCES Target_asn(id),
                    PRIMARY KEY(site_id, asn_id)
                );
                CREATE TABLE Target_target_SubSite (
                    target_id INTEGER REFERENCES Target_target(id),
                    site_id INTEGER REFERENCES Target_site(id),
                    PRIMARY KEY(target_id, site_id)
                );
                CREATE TABLE Target_target_vulnerabilities (
                    target_id INTEGER REFERENCES Target_target(id),
                    vulnerability_id INTEGER REFERENCES Target_vulnerability(id),
                    PRIMARY KEY(target_id, vulnerability_id)
                );
                CREATE TABLE Target_site_vulnerabilities (
                    site_id INTEGER REFERENCES Target_site(id),
                    vulnerability_id INTEGER REFERENCES Target_vulnerability(id),
                    PRIMARY KEY(site_id, vulnerability_id)
                );
                CREATE TABLE Parameter_parameter (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, count INTEGER NOT NULL,
                    workspace_id INTEGER NOT NULL REFERENCES Workspace_workspace(id)
                );
                CREATE TABLE Parameter_site (
                    id INTEGER PRIMARY KEY, address TEXT NOT NULL,
                    workspace_id INTEGER NOT NULL REFERENCES Workspace_workspace(id),
                    UNIQUE(workspace_id, address)
                );
                CREATE TABLE Parameter_parameter_site (
                    parameter_id INTEGER REFERENCES Parameter_parameter(id),
                    site_id INTEGER REFERENCES Parameter_site(id),
                    PRIMARY KEY(parameter_id, site_id)
                );
                CREATE TABLE Parameter_type (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE Parameter_parameter_type (
                    parameter_id INTEGER REFERENCES Parameter_parameter(id),
                    type_id INTEGER REFERENCES Parameter_type(id),
                    PRIMARY KEY(parameter_id, type_id)
                );
                CREATE TABLE Workspace_engagement (id INTEGER PRIMARY KEY);
                CREATE TABLE Workspace_engagementevent (id INTEGER PRIMARY KEY);
                CREATE TABLE Target_engagementtarget (id INTEGER PRIMARY KEY);
                CREATE TABLE Target_evidenceartifact (id INTEGER PRIMARY KEY);
                CREATE TABLE django_migrations (app TEXT NOT NULL, name TEXT NOT NULL);
                INSERT INTO Workspace_workspace VALUES
                    (1, 'Legacy records — review required', 1), (10, 'alpha', 0), (11, 'beta', 0);
                INSERT INTO Workspace_workspacemembership VALUES
                    (1, 10, 101, 'admin'), (2, 11, 102, 'editor');
                INSERT INTO Target_target VALUES
                    (1, 'one.example', 'One', 0, 1), (2, 'two.example', 'Two', 1, 1);
                INSERT INTO Target_site VALUES (1, 'app.example', 'App', 0, 1);
                INSERT INTO Target_findingtype VALUES (1, 'IDOR'), (2, 'XSS');
                INSERT INTO Target_vulnerability VALUES
                    (1, 'IDOR order', 'IDOR', 'evidence retained', '7.5', 'writeup', 'report', 1),
                    (2, 'IDOR order', 'IDOR', 'evidence retained', '7.5', 'writeup', 'report', 1),
                    (3, 'IDOR order', 'IDOR', 'evidence retained', '7.5', 'writeup', 'report', 1),
                    (4, 'Unlinked note', 'XSS', 'orphan retained', NULL, NULL, NULL, 2);
                INSERT INTO Target_subdomain VALUES (1, 'api.example');
                INSERT INTO Target_target_subdomains VALUES (1, 1);
                INSERT INTO Target_target_SubSite VALUES (1, 1);
                INSERT INTO Target_target_vulnerabilities VALUES (1, 1), (2, 2);
                INSERT INTO Target_site_vulnerabilities VALUES (1, 3);
                INSERT INTO Parameter_parameter VALUES
                    (1, 'user_id', 3, 10), (2, 'order_id', 2, 11), (3, 'legacy_id', 1, 1);
                INSERT INTO Parameter_site VALUES
                    (1, 'shared.example', 10), (4, 'shared.example', 11),
                    (2, 'legacy.example', 1), (3, 'unlinked.example', 1);
                INSERT INTO Parameter_parameter_site VALUES (1, 1), (2, 4), (3, 2);
                INSERT INTO Parameter_type VALUES (1, 'IDOR');
                INSERT INTO Parameter_parameter_type VALUES (1, 1), (2, 1);
                INSERT INTO django_migrations VALUES
                    ('Workspace', '0002_engagement_engagementevent_and_more'),
                    ('Knowledge', '0002_document_engagement_document_finding_document_target_and_more'),
                    ('Target', '0010_vulnerability_finding_confidence_range'),
                    ('Parameter', '0007_site_workspace_alter_site_address_and_more');
            """)

    def test_inventory_is_read_only_and_counts_source_rows(self):
        before_hash = hashlib.sha256(self.before.read_bytes()).hexdigest()
        api = self.api()
        report = api.inventory_database(self.before)
        after_hash = hashlib.sha256(self.before.read_bytes()).hexdigest()

        self.assertEqual(report["classification"], "success")
        self.assertTrue(report["read_only"])
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(report["table_counts"]["Target_target"], 2)
        self.assertEqual(before_hash, after_hash)

    def test_inventory_does_not_change_open_wal_database_or_wal_data(self):
        writer = sqlite3.connect(self.before)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO Target_target VALUES (3, 'three.example', 'Three', 0)")
        writer.commit()
        paths = list(self.root.glob("legacy.sqlite3*"))
        data_before = {
            path.name: (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in paths if not path.name.endswith("-shm")
        }
        shm_before = {
            path.name: path.stat().st_mode & 0o777
            for path in paths if path.name.endswith("-shm")
        }

        api = self.api()
        report = api.inventory_database(self.before)
        backup_report = api.create_verified_backup(
            self.before, self.root / "wal-backup.sqlite3"
        )
        backup_inventory = api.inventory_database(self.root / "wal-backup.sqlite3")
        paths = list(self.root.glob("legacy.sqlite3*"))
        data_after = {
            path.name: (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in paths if not path.name.endswith("-shm")
        }
        shm_after = {
            path.name: path.stat().st_mode & 0o777
            for path in paths if path.name.endswith("-shm")
        }

        self.assertEqual(report["table_counts"]["Target_target"], 3)
        self.assertEqual(backup_report["classification"], "success")
        self.assertEqual(backup_inventory["table_counts"]["Target_target"], 3)
        self.assertTrue(backup_report["schema_verified"])
        self.assertEqual(data_after, data_before)
        self.assertEqual(shm_after, shm_before)

    def test_backup_is_private_verified_and_refuses_overwrite(self):
        api = self.api()
        destination = self.root / "protected-copy.sqlite3"
        report = api.create_verified_backup(self.before, destination)

        self.assertEqual(report["classification"], "success")
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(api.ReconciliationError):
            api.create_verified_backup(self.before, destination)

    def test_reconciliation_detects_finding_type_relationship_drift(self):
        with _database_connection(self.after) as db:
            db.execute("UPDATE Target_findingtype SET name='wrong classification' WHERE id=1")
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "failure")
        self.assertTrue(any("finding type" in failure.lower() for failure in report["failures"]))

    def test_reconciliation_accounts_for_only_declared_splits_and_quarantine(self):
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "success", report)
        self.assertEqual(report["preservation"]["status"], "pass")
        self.assertEqual(report["transformations"]["Target_vulnerability"]["split_rows"], 2)
        self.assertEqual(report["transformations"]["Parameter_site"]["split_rows"], 1)
        self.assertEqual(report["quarantine"]["Target_target"], 2)
        self.assertEqual(report["quarantine"]["Target_site"], 1)
        self.assertEqual(report["quarantine"]["Parameter_parameter"], 1)
        self.assertEqual(report["quarantine"]["Parameter_site"], 2)
        self.assertEqual(report["quarantine"]["workspace_count"], 1)
        self.assertEqual(report["quarantine"]["Workspace_workspacemembership"], 0)
        self.assertEqual(report["foreign_keys"]["after_violations"], 0)
        self.assertEqual(report["integrity"]["after"], "ok")

    def test_reconciliation_detects_important_field_changes(self):
        with _database_connection(self.after) as db:
            db.execute("UPDATE Target_target SET name='changed name' WHERE id=1")
            db.execute("UPDATE Target_vulnerability SET description='changed evidence' WHERE id=1")
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "failure")
        self.assertEqual(report["preservation"]["entity_checks"]["target_target"]["status"], "fail")
        self.assertEqual(report["transformations"]["Target_vulnerability"]["status"], "fail")

    def test_reconciliation_detects_missing_records_and_relationships(self):
        with _database_connection(self.after) as db:
            db.execute("DELETE FROM Target_target_subdomains WHERE target_id=1")
            db.execute("DELETE FROM Target_target WHERE id=2")
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "failure")
        self.assertEqual(report["preservation"]["status"], "fail")
        self.assertTrue(report["failures"])

    def test_reconciliation_detects_pre_migration_foreign_key_violations(self):
        with _database_connection(self.before) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("INSERT INTO Target_target_subdomains VALUES (999, 999)")
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "failure")
        self.assertGreater(report["foreign_keys"]["before_violations"], 0)

    def test_reconciliation_detects_post_migration_foreign_key_violations(self):
        with _database_connection(self.after) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("INSERT INTO Target_target_subdomains VALUES (999, 999)")
        report = self.api().reconcile_databases(self.before, self.after)

        self.assertEqual(report["classification"], "failure")
        self.assertGreater(report["foreign_keys"]["after_violations"], 0)

    def test_unrecognized_schema_is_reported_as_uncertain(self):
        unknown_before = self.root / "unknown-before.sqlite3"
        unknown_after = self.root / "unknown-after.sqlite3"
        for path in (unknown_before, unknown_after):
            with _database_connection(path) as db:
                db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        report = self.api().reconcile_databases(unknown_before, unknown_after)

        self.assertEqual(report["classification"], "uncertain")
        self.assertTrue(report["uncertainties"])

    def test_report_filesystem_errors_are_sanitized(self):
        api = self.api()
        with patch(
            "taprepo_reconcile.tempfile.mkstemp",
            side_effect=OSError("permission denied"),
        ), self.assertRaises(api.ReconciliationError):
            api.write_report({"classification": "success"}, self.root / "blocked.json")

    def test_json_report_is_private_and_never_overwritten(self):
        api = self.api()
        report_path = self.root / "reconciliation.json"
        report = api.reconcile_databases(self.before, self.after)
        api.write_report(report, report_path)

        self.assertEqual(report_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(report_path.read_text())["classification"], "success")
        with self.assertRaises(api.ReconciliationError):
            api.write_report(report, report_path)

    def test_missing_same_relationship_schema_is_not_reported_as_success(self):
        for path in (self.before, self.after):
            with _database_connection(path) as db:
                db.execute("DROP TABLE Target_target_subdomains")
                db.execute("DROP TABLE Target_subdomain")

        report = self.api().reconcile_databases(self.before, self.after)

        self.assertNotEqual(report["classification"], "success")
        self.assertIn("target_subdomains", report["preservation"]["relationship_checks"])
        self.assertNotEqual(
            report["preservation"]["relationship_checks"]["target_subdomains"]["status"],
            "pass",
        )


if __name__ == "__main__":
    unittest.main()
