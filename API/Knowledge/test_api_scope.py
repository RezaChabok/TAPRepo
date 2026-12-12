from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from Knowledge.services import create_document
from Target.models import EngagementTarget, Target
from Workspace.models import Engagement, Workspace, WorkspaceMembership


class KnowledgeDocumentScopeAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(
            username="knowledge-editor", password="test-pass"
        )
        self.workspace = Workspace.objects.create(
            name="knowledge workspace",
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
            address="knowledge-target.example",
        )
        self.engagement = Engagement.objects.create(
            workspace=self.workspace,
            title="Knowledge assessment",
        )
        EngagementTarget.objects.create(
            engagement=self.engagement,
            target=self.target,
            scope_status=EngagementTarget.ScopeStatus.PENDING_REVIEW,
        )

    def test_include_all_scopes_finds_target_and_engagement_document_by_label(self):
        document = create_document(
            workspace=self.workspace,
            title="Finding report",
            content="Reviewed report text.",
            source_type="report",
            source_label="local-pentest:knowledge-target/findings/F-01.md",
        )
        document.engagement = self.engagement
        document.target = self.target
        document.save(update_fields=("engagement", "target"))
        create_document(
            workspace=self.workspace,
            title="Unrelated note",
            content="Other note.",
            source_label="unrelated.md",
        )

        response = self.client.get(
            "/api/v1/knowledge/documents/",
            {"include_all_scopes": "true", "source_label_prefix": "local-pentest:"},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row["id"] for row in response.data["results"]], [document.pk])
