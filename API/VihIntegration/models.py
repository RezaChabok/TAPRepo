from django.db import models


class VihArticle(models.Model):
    """One public VIH threat-intelligence article mirrored into TAPRepo."""

    article_id = models.CharField(max_length=128, primary_key=True)
    title = models.CharField(max_length=500)
    source = models.CharField(max_length=200, db_index=True)
    url = models.URLField(max_length=2048)
    published_at = models.CharField(max_length=64, blank=True)
    text = models.TextField()
    record_sha256 = models.CharField(max_length=64)
    chunker_version = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "taprepo_vih_article"
        ordering = ("article_id",)

    def __str__(self):
        return f"{self.article_id}: {self.title}"


class VihArticleChunk(models.Model):
    """Source-exact, citeable chunk retained for lexical retrieval."""

    article = models.ForeignKey(
        VihArticle,
        on_delete=models.CASCADE,
        related_name="chunks",
    )
    chunk_id = models.CharField(max_length=160, unique=True)
    chunker_version = models.CharField(max_length=64)
    ordinal = models.PositiveSmallIntegerField()
    char_start = models.PositiveIntegerField()
    char_end = models.PositiveIntegerField()
    chunk_text = models.TextField()

    class Meta:
        db_table = "taprepo_vih_article_chunk"
        ordering = ("article_id", "ordinal")
        constraints = [
            models.UniqueConstraint(
                fields=("article", "ordinal"),
                name="vih_article_chunk_ordinal_unique",
            ),
        ]
        indexes = [
            models.Index(
                fields=("article", "ordinal"),
                name="vih_article_chunk_order_idx",
            ),
        ]

    def __str__(self):
        return self.chunk_id


class VihArticleRevision(models.Model):
    """Previous source metadata and exact chunks for resolving citations."""

    article_id = models.CharField(max_length=128)
    record_sha256 = models.CharField(max_length=64)
    chunker_version = models.CharField(max_length=64)
    excerpts = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("article_id", "record_sha256", "chunker_version"),
                name="vih_revision_identity_unique",
            )
        ]


class VihArticleEvent(models.Model):
    """Receipt and ordering information for versioned VIH ingestion."""

    article_id = models.CharField(max_length=128)
    sequence = models.PositiveBigIntegerField()
    payload_digest = models.CharField(max_length=64)
    operation = models.CharField(max_length=8)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("article_id", "sequence"), name="vih_event_identity_unique")
        ]


class VihArchiveReceipt(models.Model):
    username = models.CharField(max_length=150)
    article_id = models.CharField(max_length=128)
    record_sha256 = models.CharField(max_length=64)
    chunker_version = models.CharField(max_length=64)
    payload_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("username", "article_id", "record_sha256", "chunker_version"),
            name="vih_archive_receipt_identity",
        )]
