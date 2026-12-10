from django.db import models


class Document(models.Model):
    class SourceType(models.TextChoices):
        NOTE = "note", "Note"
        REPORT = "report", "Report"

    workspace = models.ForeignKey(
        "Workspace.Workspace",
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
