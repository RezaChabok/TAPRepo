from django.conf import settings
from django.db import models
from django.db.models import Q


class Document(models.Model):
    class SourceType(models.TextChoices):
        NOTE = "note", "Note"
        REPORT = "report", "Report"

    workspace = models.ForeignKey(
        "Workspace.Workspace",
        on_delete=models.PROTECT,
        related_name="knowledge_documents",
    )
    engagement = models.ForeignKey(
        "Workspace.Engagement",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="knowledge_documents",
    )
    target = models.ForeignKey(
        "Target.Target",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="knowledge_documents",
    )
    finding = models.ForeignKey(
        "Target.Vulnerability",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="knowledge_documents",
    )
    title = models.CharField(max_length=255)
    source_type = models.CharField(
        max_length=16,
        choices=SourceType.choices,
        default=SourceType.NOTE,
    )
    source_label = models.CharField(max_length=512, blank=True)
    current_revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "taprepo_document"
        indexes = [
            models.Index(fields=("workspace", "source_type", "id"), name="knowledge_scope_type_idx"),
            models.Index(fields=("engagement", "source_type", "id"), name="knowledge_engage_type_idx"),
            models.Index(fields=("target", "source_type", "id"), name="knowledge_target_type_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(current_revision__gte=1),
                name="knowledge_doc_revision_positive",
            ),
        ]

    def __str__(self):
        return self.title


class DocumentRevision(models.Model):
    document = models.ForeignKey(
        Document,
        on_delete=models.CASCADE,
        related_name="revisions",
    )
    number = models.PositiveIntegerField()
    content = models.TextField()
    content_sha256 = models.CharField(max_length=64)
    parser_version = models.CharField(max_length=32, default="text-v1")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "taprepo_document_revision"
        constraints = [
            models.UniqueConstraint(
                fields=("document", "number"),
                name="knowledge_doc_revision_unique",
            ),
        ]
        indexes = [models.Index(fields=("document", "number"), name="knowledge_revision_lookup_idx")]

    def __str__(self):
        return f"{self.document_id}@{self.number}"


class MethodologyProposal(models.Model):
    """Evidence-backed agent suggestions awaiting a human methodology review."""

    class ChangeType(models.TextChoices):
        ADD = "add", "Add"
        UPDATE = "update", "Update"
        DEPRECATE = "deprecate", "Deprecate"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    workspace = models.ForeignKey(
        "Workspace.Workspace",
        on_delete=models.PROTECT,
        related_name="methodology_proposals",
    )
    engagement = models.ForeignKey(
        "Workspace.Engagement",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="methodology_proposals",
    )
    target = models.ForeignKey(
        "Target.Target",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="methodology_proposals",
    )
    accepted_document = models.OneToOneField(
        Document,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="accepted_methodology_proposal",
    )
    methodology_key = models.CharField(max_length=128)
    change_type = models.CharField(max_length=16, choices=ChangeType.choices)
    title = models.CharField(max_length=255)
    change_summary = models.TextField()
    rationale = models.TextField()
    proposed_checks = models.TextField()
    affected_technologies = models.JSONField(default=list, blank=True)
    citations = models.JSONField(default=list)
    confidence = models.DecimalField(max_digits=4, decimal_places=3)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    review_note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="methodology_proposals_created",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="methodology_proposals_reviewed",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("workspace", "status", "id"), name="methodology_review_queue_idx"),
            models.Index(fields=("engagement", "created_at"), name="methodology_engagement_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(confidence__gte=0, confidence__lte=1),
                name="methodology_confidence_range",
            ),
        ]

    def __str__(self):
        return f"{self.methodology_key}: {self.title} ({self.status})"
