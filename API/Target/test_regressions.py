from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from Workspace.models import Workspace, WorkspaceMembership
from .models import Site, Subdomain, Target
from .serializers import TargetSerializer


class TargetAPIRegressionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(username="tester", password="test-pass")
        self.workspace = Workspace.objects.create(
            name="tester workspace",
            personal_owner=self.user,
        )
        WorkspaceMembership.objects.create(
            workspace=self.workspace,
            user=self.user,
            role=WorkspaceMembership.Role.ADMIN,
        )
        self.client.force_authenticate(self.user)

    def test_detail_patch_rejects_empty_address_without_mutating_target(self):
        target = Target.objects.create(address="must-remain.test", workspace=self.workspace)

        response = self.client.patch(
            f"/targets/{target.pk}/",
            {"address": ""},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        target.refresh_from_db()
        self.assertEqual(target.address, "must-remain.test")

    def test_update_target_adds_subdomains_without_dropping_existing_ones(self):
        target = Target.objects.create(address="example.test", workspace=self.workspace)
        target.subdomains.add(Subdomain.objects.create(address="old.example.test"))

        response = self.client.put(
            "/targets/update_target/",
            {"address": "example.test", "subdomains": ["new.example.test"]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {item["address"] for item in response.data["subdomains"]},
            {"old.example.test", "new.example.test"},
        )

    def test_same_finding_on_two_targets_is_stored_as_independent_occurrences(self):
        payload = {
            "address": "first.test",
            "vulnerabilities": [{
                "name": "IDOR on order lookup",
                "attack_vector": "IDOR",
                "description": "First target evidence",
            }],
        }
        first_response = self.client.post("/targets/", payload, format="json")
        self.assertEqual(first_response.status_code, 200)

        payload["address"] = "second.test"
        payload["vulnerabilities"] = [{
            "name": "IDOR on order lookup",
            "attack_vector": "IDOR",
            "description": "Second target evidence",
        }]
        second_response = self.client.post("/targets/", payload, format="json")
        self.assertEqual(second_response.status_code, 200)

        first = Target.objects.get(address="first.test").vulnerabilities.get()
        second = Target.objects.get(address="second.test").vulnerabilities.get()
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.description, "First target evidence")

    def test_target_list_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get("/targets/")
        self.assertEqual(response.status_code, 401)

    def test_target_records_are_not_shared_between_users(self):
        own = self.client.post("/targets/", {"address": "private.test"}, format="json")
        self.assertEqual(own.status_code, 200)
        other = APIClient()
        other_user = get_user_model().objects.create_user(username="other", password="test-pass")
        other.force_authenticate(other_user)

        created = other.post("/targets/", {"address": "private.test"}, format="json")
        response = other.get("/targets/")
        self.assertEqual(created.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(Target.objects.filter(address="private.test").count(), 2)

    def test_cross_workspace_subsite_is_hidden_in_prefetched_and_direct_serialization(self):
        target = Target.objects.create(address="private-parent.test", workspace=self.workspace)
        foreign_workspace = Workspace.objects.create(name="foreign workspace")
        foreign_site = Site.objects.create(
            address="private-child.test",
            workspace=foreign_workspace,
        )
        target.SubSite.add(foreign_site)

        response = self.client.get("/targets/")
        direct = TargetSerializer(instance=Target.objects.get(pk=target.pk)).data
        prefetched = TargetSerializer(
            instance=Target.objects.prefetch_related("SubSite").get(pk=target.pk)
        ).data

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["SubSite"], [])
        self.assertEqual(direct["SubSite"], [])
        self.assertEqual(prefetched["SubSite"], [])

    def test_viewer_cannot_create_target(self):
        viewer = get_user_model().objects.create_user(username="viewer", password="test-pass")
        workspace = Workspace.objects.create(name="view-only", personal_owner=viewer)
        WorkspaceMembership.objects.create(
            workspace=workspace,
            user=viewer,
            role=WorkspaceMembership.Role.VIEWER,
        )
        client = APIClient()
        client.force_authenticate(viewer)

        response = client.post("/targets/", {"address": "forbidden.test"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Target.objects.filter(address="forbidden.test").exists())

    def test_viewer_cannot_update_or_delete_target(self):
        response = self.client.post("/targets/", {"address": "shared.test", "name": "Original"}, format="json")
        self.assertEqual(response.status_code, 200)
        target = Target.objects.get(workspace=self.workspace, address="shared.test")
        viewer = get_user_model().objects.create_user(username="target-viewer", password="test-pass")
        WorkspaceMembership.objects.create(
            workspace=self.workspace,
            user=viewer,
            role=WorkspaceMembership.Role.VIEWER,
        )
        client = APIClient()
        client.force_authenticate(viewer)

        updated = client.patch(f"/targets/{target.pk}/", {"name": "Changed"}, format="json")
        deleted = client.delete(f"/targets/{target.pk}/")

        self.assertEqual(updated.status_code, 403)
        self.assertEqual(deleted.status_code, 403)
        target.refresh_from_db()
        self.assertEqual(target.name, "Original")

    def test_multiple_workspaces_require_explicit_selection(self):
        second = Workspace.objects.create(name="second workspace")
        WorkspaceMembership.objects.create(
            workspace=second,
            user=self.user,
            role=WorkspaceMembership.Role.EDITOR,
        )

        ambiguous = self.client.get("/targets/")
        selected = self.client.get("/targets/", HTTP_X_TAPREPO_WORKSPACE=str(second.pk))
        self.assertEqual(ambiguous.status_code, 400)
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.data, [])

    def test_invalid_cidr_is_rejected_without_creating_target(self):
        response = self.client.post(
            "/targets/",
            {"address": "invalid.test", "cidrs": ["not-a-cidr"]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Target.objects.filter(address="invalid.test").exists())

    def test_bare_ip_is_not_accepted_as_cidr(self):
        response = self.client.post(
            "/targets/",
            {"address": "bare-cidr.test", "cidrs": ["192.0.2.7"]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Target.objects.filter(address="bare-cidr.test").exists())

    def test_replace_and_remove_modes_are_explicit(self):
        target = Target.objects.create(address="replace.test", workspace=self.workspace)
        target.subdomains.add(Subdomain.objects.create(address="old.replace.test"))

        replaced = self.client.put(
            "/targets/update_target/",
            {
                "address": "replace.test",
                "subdomains": ["new.replace.test"],
                "relationship_mode": "replace",
            },
            format="json",
        )
        self.assertEqual(replaced.status_code, 200)
        self.assertEqual(
            list(target.subdomains.values_list("address", flat=True)),
            ["new.replace.test"],
        )

        removed = self.client.put(
            "/targets/update_target/",
            {
                "address": "replace.test",
                "subdomains": ["new.replace.test"],
                "relationship_mode": "remove",
            },
            format="json",
        )
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(target.subdomains.count(), 0)

    def test_remove_unlinks_matching_duplicate_already_attached_to_target(self):
        target = Target.objects.create(address="duplicate-link.test", workspace=self.workspace)
        unrelated = Subdomain.objects.create(address="same-child.test")
        attached = Subdomain.objects.create(address="same-child.test")
        target.subdomains.add(attached)

        target.update_related_items(
            "subdomains", ["same-child.test"], Subdomain, operation="remove"
        )

        self.assertEqual(target.subdomains.count(), 0)
        self.assertTrue(Subdomain.objects.filter(pk=unrelated.pk).exists())

    def test_quarantined_workspace_membership_cannot_access_legacy_records(self):
        Target.objects.create(address="quarantined.test", workspace=self.workspace)
        self.workspace.is_quarantined = True
        self.workspace.save(update_fields=["is_quarantined"])

        response = self.client.get(
            "/targets/", HTTP_X_TAPREPO_WORKSPACE=str(self.workspace.pk)
        )
        implicit = self.client.get("/targets/")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(implicit.status_code, 403)
