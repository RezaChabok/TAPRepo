from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from Target.models import EngagementTarget, EvidenceArtifact, Target
from Workspace.models import Engagement, Workspace, WorkspaceMembership


class EvidenceArtifactAssociationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(
            username="artifact-editor", password="test-pass"
        )
        self.workspace = Workspace.objects.create(
            name="artifact workspace",
            personal_owner=self.user,
        )
        WorkspaceMembership.objects.create(
            workspace=self.workspace,
            user=self.user,
            role=WorkspaceMembership.Role.ADMIN,
        )
        self.client.force_authenticate(self.user)
        self.target = Target.objects.create(
            workspace=self.workspace,
            address="artifact-target.example",
            name="artifact-target",
        )
        self.engagement = Engagement.objects.create(
            workspace=self.workspace,
            title="Artifact assessment",
        )
        self.link = EngagementTarget.objects.create(
            engagement=self.engagement,
            target=self.target,
            scope_status=EngagementTarget.ScopeStatus.PENDING_REVIEW,
        )

    def test_bulk_associate_links_existing_artifact_without_changing_review_scope(self):
        artifact = EvidenceArtifact.objects.create(
            workspace=self.workspace,
            created_by=self.user,
            storage_mode=EvidenceArtifact.StorageMode.LOCAL,
            local_root="pentest",
            local_path="artifact-target/reports/result.md",
            machine_label="main-laptop",
            title="result.md",
            kind=EvidenceArtifact.Kind.REPORT,
            original_filename="result.md",
            sha256="a" * 64,
            size_bytes=12,
            content_type="text/markdown",
        )

        response = self.client.post(
            "/api/v1/artifacts/bulk-associate/",
            {
                "items": [
                    {
                        "id": artifact.pk,
                        "engagement": self.engagement.pk,
                        "target": self.target.pk,
                    }
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["updated"], 1)
        artifact.refresh_from_db()
        self.assertEqual(artifact.engagement_id, self.engagement.pk)
        self.assertEqual(artifact.target_id, self.target.pk)
        self.link.refresh_from_db()
        self.assertEqual(
            self.link.scope_status,
            EngagementTarget.ScopeStatus.PENDING_REVIEW,
        )

    def test_invalid_item_does_not_roll_back_other_associations_in_batch(self):
        artifact = EvidenceArtifact.objects.create(
            workspace=self.workspace,
            created_by=self.user,
            storage_mode=EvidenceArtifact.StorageMode.LOCAL,
            local_root="pentest",
            local_path="artifact-target/evidence/request.txt",
            machine_label="main-laptop",
            title="request.txt",
            kind=EvidenceArtifact.Kind.EVIDENCE,
            original_filename="request.txt",
            sha256="b" * 64,
            size_bytes=8,
            content_type="text/plain",
        )

        response = self.client.post(
            "/api/v1/artifacts/bulk-associate/",
            {
                "items": [
                    {"id": artifact.pk, "target": self.target.pk},
                    {"id": 999999, "target": self.target.pk},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["updated"], 1)
        self.assertEqual(len(response.data["errors"]), 1)
        artifact.refresh_from_db()
        self.assertEqual(artifact.target_id, self.target.pk)
