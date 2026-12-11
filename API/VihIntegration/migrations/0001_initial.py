from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="VihArticle",
            fields=[
                ("article_id", models.CharField(max_length=128, primary_key=True, serialize=False)),
                ("title", models.CharField(max_length=500)),
                ("source", models.CharField(db_index=True, max_length=200)),
                ("url", models.URLField(max_length=2048)),
                ("published_at", models.CharField(blank=True, max_length=64)),
                ("text", models.TextField()),
                ("record_sha256", models.CharField(max_length=64)),
                ("chunker_version", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "taprepo_vih_article",
                "ordering": ("article_id",),
            },
        ),
        migrations.CreateModel(
            name="VihArticleChunk",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("chunk_id", models.CharField(max_length=160, unique=True)),
                ("chunker_version", models.CharField(max_length=64)),
                ("ordinal", models.PositiveSmallIntegerField()),
                ("char_start", models.PositiveIntegerField()),
                ("char_end", models.PositiveIntegerField()),
                ("chunk_text", models.TextField()),
                (
                    "article",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="chunks",
                        to="VihIntegration.viharticle",
                    ),
                ),
            ],
            options={
                "db_table": "taprepo_vih_article_chunk",
                "ordering": ("article_id", "ordinal"),
            },
        ),
        migrations.AddConstraint(
            model_name="viharticlechunk",
            constraint=models.UniqueConstraint(
                fields=("article", "ordinal"),
                name="vih_article_chunk_ordinal_unique",
            ),
        ),
        migrations.AddIndex(
            model_name="viharticlechunk",
            index=models.Index(
                fields=["article", "ordinal"],
                name="vih_article_chunk_order_idx",
            ),
        ),
    ]
