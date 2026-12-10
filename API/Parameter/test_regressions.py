from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework.throttling import AnonRateThrottle

from Workspace.models import Workspace, WorkspaceMembership
from .models import Parameter, Site, Type
from .serializers import ParameterSerializer


class ParameterAPIRegressionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        user = get_user_model().objects.create_user(username="parameter-tester", password="test-pass")
        self.client.force_authenticate(user)

    def test_batch_creation_assigns_site_and_type_to_every_parameter(self):
        response = self.client.post(
            "/parameters/",
            {
                "site": "example.test",
                "type": "IDOR",
                "params": [{"name": "user_id"}, {"name": "order_id"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Parameter.objects.count(), 2)
        self.assertEqual(Site.objects.get().address, "example.test")
        self.assertEqual(Type.objects.get().name, "IDOR")
        for parameter in Parameter.objects.all():
            self.assertEqual(list(parameter.site.values_list("address", flat=True)), ["example.test"])
            self.assertEqual(list(parameter.type.values_list("name", flat=True)), ["IDOR"])

    def test_malformed_batch_is_rejected_without_partial_writes(self):
        self.client.raise_request_exception = False
        response = self.client.post(
            "/parameters/",
            {"params": [{"name": "first"}, {"missing_name": "second"}]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Parameter.objects.filter(name="first").exists())

    def test_parameter_list_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get("/parameters/")
        self.assertEqual(response.status_code, 401)

    def test_parameter_records_are_not_shared_between_users(self):
        self.client.post("/parameters/", {"name": "private_parameter"}, format="json")
        other = APIClient()
        other_user = get_user_model().objects.create_user(username="other-parameter", password="test-pass")
        other.force_authenticate(other_user)

        created = other.post("/parameters/", {"name": "private_parameter"}, format="json")
        response = other.get("/parameters/")
        self.assertEqual(created.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.data), ["private_parameter"])
        self.assertEqual(Parameter.objects.filter(name="private_parameter").count(), 2)

    def test_viewer_cannot_update_or_delete_parameter(self):
        response = self.client.post("/parameters/", {"name": "shared_parameter"}, format="json")
        self.assertEqual(response.status_code, 200)
        parameter = Parameter.objects.get(name="shared_parameter")
        viewer = get_user_model().objects.create_user(username="parameter-viewer", password="test-pass")
        WorkspaceMembership.objects.create(
            workspace=parameter.workspace,
            user=viewer,
            role=WorkspaceMembership.Role.VIEWER,
        )
        client = APIClient()
        client.force_authenticate(viewer)

        updated = client.patch(f"/parameters/{parameter.pk}/", {"name": "changed"}, format="json")
        deleted = client.delete(f"/parameters/{parameter.pk}/")

        self.assertEqual(updated.status_code, 403)
        self.assertEqual(deleted.status_code, 403)
        parameter.refresh_from_db()
        self.assertEqual(parameter.name, "shared_parameter")

    def test_count_and_top_rank_ignore_cross_workspace_site_links(self):
        created = self.client.post(
            "/parameters/",
            {"name": "foreign-heavy", "site": "owned.test"},
            format="json",
        )
        self.assertEqual(created.status_code, 200)
        parameter = Parameter.objects.get(name="foreign-heavy")
        local_workspace = parameter.workspace
        local_site = Site.objects.get(workspace=local_workspace, address="owned.test")

        leader = Parameter.objects.create(name="two-owned-sites", workspace=local_workspace)
        leader_sites = [
            Site.objects.create(workspace=local_workspace, address="leader-one.test"),
            Site.objects.create(workspace=local_workspace, address="leader-two.test"),
        ]
        leader.site.add(*leader_sites)

        foreign_workspace = Workspace.objects.create(name="foreign-site-workspace")
        foreign_sites = [
            Site.objects.create(workspace=foreign_workspace, address="foreign-one.test"),
            Site.objects.create(workspace=foreign_workspace, address="foreign-two.test"),
        ]
        parameter.site.add(*foreign_sites)

        direct = ParameterSerializer(parameter).data
        detail = self.client.get(f"/parameters/{parameter.pk}/")
        top = self.client.get("/parameters/?top=1")

        self.assertEqual(direct["count"], 1)
        self.assertEqual(direct["site"], [{"address": local_site.address}])
        self.assertEqual(detail.data["count"], 1)
        self.assertEqual(detail.data["site"], [{"address": local_site.address}])
        self.assertEqual(top.status_code, 200)
        self.assertEqual(list(top.data), [leader.name])

    def test_sites_are_workspace_scoped_even_when_addresses_match(self):
        first = self.client.post(
            "/parameters/",
            {"name": "first_param", "site": "shared.test"},
            format="json",
        )
        other = APIClient()
        other_user = get_user_model().objects.create_user(username="site-owner-two", password="test-pass")
        other.force_authenticate(other_user)
        second = other.post(
            "/parameters/",
            {"name": "second_param", "site": "shared.test"},
            format="json",
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(Site.objects.filter(address="shared.test").count(), 2)

    def test_site_filter_excludes_foreign_workspace_associations(self):
        created = self.client.post(
            "/parameters/",
            {"name": "local-parameter", "site": "local-site.test"},
            format="json",
        )
        self.assertEqual(created.status_code, 200)
        parameter = Parameter.objects.get(name="local-parameter")
        foreign_workspace = Workspace.objects.create(name="foreign-filter-workspace")
        foreign_site = Site.objects.create(workspace=foreign_workspace, address="foreign-site.test")
        parameter.site.add(foreign_site)

        local_response = self.client.get("/parameters/?site=local-site.test")
        foreign_response = self.client.get("/parameters/?site=foreign-site.test")

        self.assertEqual(list(local_response.data), ["local-parameter"])
        self.assertEqual(list(foreign_response.data), [])

    def test_token_obtain_endpoint_applies_anonymous_throttle(self):
        cache.clear()
        previous_rates = AnonRateThrottle.THROTTLE_RATES
        AnonRateThrottle.THROTTLE_RATES = {**previous_rates, "anon": "1/minute"}
        try:
            client = APIClient()
            payload = {"username": "does-not-exist", "password": "wrong"}
            first = client.post("/api/token/", payload, format="json")
            second = client.post("/api/token/", payload, format="json")
            self.assertEqual(first.status_code, 401)
            self.assertEqual(second.status_code, 429)
        finally:
            AnonRateThrottle.THROTTLE_RATES = previous_rates
            cache.clear()
