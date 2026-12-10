from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


MIGRATION_FROM = ("Parameter", "0006_parameter_workspace_alter_parameter_name_and_more")
MIGRATION_TO = ("Parameter", "0007_site_workspace_alter_site_address_and_more")


class ParameterSiteWorkspaceMigrationTests(TransactionTestCase):
    reset_sequences = True

    def test_legacy_shared_site_is_split_by_parameter_workspace(self):
        executor = MigrationExecutor(connection)
        executor.migrate([MIGRATION_FROM])
        old_apps = executor.loader.project_state([MIGRATION_FROM]).apps
        Workspace = old_apps.get_model("Workspace", "Workspace")
        Parameter = old_apps.get_model("Parameter", "Parameter")
        Site = old_apps.get_model("Parameter", "Site")

        first_workspace = Workspace.objects.create(name="first")
        second_workspace = Workspace.objects.create(name="second")
        first_parameter = Parameter.objects.create(name="first-param", workspace=first_workspace)
        second_parameter = Parameter.objects.create(name="second-param", workspace=second_workspace)
        shared_site = Site.objects.create(address="shared.example.test")
        Site.objects.create(address="unused.example.test")
        first_parameter.site.add(shared_site)
        second_parameter.site.add(shared_site)

        MigrationExecutor(connection).migrate([MIGRATION_TO])
        new_apps = MigrationExecutor(connection).loader.project_state([MIGRATION_TO]).apps
        NewWorkspace = new_apps.get_model("Workspace", "Workspace")
        NewParameter = new_apps.get_model("Parameter", "Parameter")
        NewSite = new_apps.get_model("Parameter", "Site")

        scoped_sites = list(
            NewSite.objects.filter(address="shared.example.test")
            .order_by("workspace_id")
            .values_list("id", "workspace_id")
        )
        self.assertEqual(len(scoped_sites), 2)
        self.assertEqual(
            set(NewParameter.objects.get(name="first-param").site.values_list("workspace_id", flat=True)),
            {first_workspace.pk},
        )
        self.assertEqual(
            set(NewParameter.objects.get(name="second-param").site.values_list("workspace_id", flat=True)),
            {second_workspace.pk},
        )
        quarantine = NewWorkspace.objects.get(is_quarantined=True)
        self.assertEqual(
            NewSite.objects.get(address="unused.example.test").workspace_id,
            quarantine.pk,
        )
