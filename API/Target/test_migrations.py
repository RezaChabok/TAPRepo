from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

MIGRATION_FROM = ("Target", "0004_site_target_subsite")
MIGRATION_TO = ("Target", "0006_site_workspace_target_workspace")


class FindingOccurrenceMigrationTests(TransactionTestCase):
    reset_sequences = True

    def test_shared_legacy_finding_is_split_and_classification_backfilled(self):
        executor = MigrationExecutor(connection)
        executor.migrate([MIGRATION_FROM])
        with connection.cursor() as cursor:
            cursor.execute(
                'CREATE UNIQUE INDEX "legacy_finding_name_attack_vector_unique" '
                'ON "Target_vulnerability" ("name", "attack_vector")'
            )
        old_apps = executor.loader.project_state([MIGRATION_FROM]).apps
        Target = old_apps.get_model("Target", "Target")
        Site = old_apps.get_model("Target", "Site")
        Vulnerability = old_apps.get_model("Target", "Vulnerability")

        first_target = Target.objects.create(address="legacy-first.test")
        second_target = Target.objects.create(address="legacy-second.test")
        legacy_site = Site.objects.create(address="legacy-subsite.test")
        shared = Vulnerability.objects.create(
            name="Shared legacy finding",
            attack_vector="IDOR",
            description="Preserve this evidence",
            cvss="7.5",
            write_up="Legacy note",
            report="https://example.test/report",
        )
        first_target.vulnerabilities.add(shared)
        second_target.vulnerabilities.add(shared)
        legacy_site.vulnerabilities.add(shared)

        executor = MigrationExecutor(connection)
        executor.migrate([MIGRATION_TO])
        new_apps = executor.loader.project_state([MIGRATION_TO]).apps
        NewTarget = new_apps.get_model("Target", "Target")
        NewSite = new_apps.get_model("Target", "Site")
        NewFinding = new_apps.get_model("Target", "Vulnerability")
        Workspace = new_apps.get_model("Workspace", "Workspace")
        WorkspaceMembership = new_apps.get_model("Workspace", "WorkspaceMembership")

        related = [
            NewTarget.objects.get(address="legacy-first.test").vulnerabilities.get(),
            NewTarget.objects.get(address="legacy-second.test").vulnerabilities.get(),
            NewSite.objects.get(address="legacy-subsite.test").vulnerabilities.get(),
        ]
        self.assertEqual(len({finding.pk for finding in related}), 3)
        self.assertEqual(NewFinding.objects.count(), 3)
        self.assertEqual({finding.finding_type.name for finding in related}, {"IDOR"})
        self.assertEqual(
            {finding.description for finding in related}, {"Preserve this evidence"}
        )
        self.assertEqual({finding.cvss for finding in related}, {"7.5"})
        workspace_ids = {
            NewTarget.objects.get(address="legacy-first.test").workspace_id,
            NewTarget.objects.get(address="legacy-second.test").workspace_id,
            NewSite.objects.get(address="legacy-subsite.test").workspace_id,
        }
        self.assertEqual(len(workspace_ids), 1)
        workspace = Workspace.objects.get(pk=workspace_ids.pop())
        self.assertTrue(workspace.is_quarantined)
        self.assertFalse(
            WorkspaceMembership.objects.filter(workspace=workspace).exists()
        )
