from django.conf import settings
from django.db import models
from django.db.models import F, Q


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


class Engagement(models.Model):
    """One authorized assessment carried out against assets in a workspace."""

    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="engagements"
    )
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PLANNED)
    methodology_key = models.CharField(max_length=128, blank=True)
    methodology_version = models.CharField(max_length=64, blank=True)
    current_phase = models.CharField(max_length=128, blank=True)
    authorization_reference = models.CharField(max_length=512, blank=True)
    rules_of_engagement = models.TextField(blank=True)
    state = models.JSONField(default=dict, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="taprepo_engagements_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at", "-id")
        indexes = [
            models.Index(fields=("workspace", "status", "id"), name="engage_scope_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(start_date__isnull=True) | Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="engage_date_order_valid",
            ),
        ]

    def __str__(self):
        return self.title


class EngagementEvent(models.Model):
    """Append-only operational timeline for human and agent activity."""

    class Kind(models.TextChoices):
        NOTE = "note", "Note"
        PHASE = "phase", "Phase update"
        STATUS = "status", "Status update"
        DECISION = "decision", "Decision"
        SCOPE = "scope", "Scope update"
        AGENT_ACTION = "agent_action", "Agent action"

    engagement = models.ForeignKey(
        Engagement, on_delete=models.CASCADE, related_name="events"
    )
    kind = models.CharField(max_length=24, choices=Kind.choices, default=Kind.NOTE)
    summary = models.CharField(max_length=1000)
    details = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="taprepo_engagement_events",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("engagement", "created_at"), name="engage_event_time_idx"),
        ]

    def __str__(self):
        return f"{self.engagement_id}: {self.summary[:80]}"
