from django.conf import settings
from django.db import models


class Workspace(models.Model):
    name = models.CharField(max_length=128)
    personal_owner = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="taprepo_personal_workspace",
    )
    is_quarantined = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class WorkspaceMembership(models.Model):
    class Role(models.TextChoices):
        VIEWER = "viewer", "Viewer"
        EDITOR = "editor", "Editor"
        ADMIN = "admin", "Admin"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="taprepo_workspace_memberships")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.EDITOR)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("workspace", "user"), name="workspace_user_membership_unique"),
        ]
        indexes = [models.Index(fields=("user", "workspace"), name="workspace_member_lookup_idx")]

    def __str__(self):
        return f"{self.user_id}@{self.workspace_id}:{self.role}"
