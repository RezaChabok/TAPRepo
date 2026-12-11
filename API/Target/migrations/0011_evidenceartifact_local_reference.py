import Target.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("Target", "0010_vulnerability_finding_confidence_range"),
    ]

    operations = [
        migrations.AlterField(
            model_name="evidenceartifact",
            name="file",
            field=models.FileField(
                blank=True,
                storage=Target.models.PrivateArtifactStorage(),
                upload_to=Target.models.artifact_upload_path,
            ),
        ),
        migrations.AddField(
            model_name="evidenceartifact",
            name="storage_mode",
            field=models.CharField(
                choices=[("upload", "Private upload"), ("local", "Local reference")],
                default="upload",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="evidenceartifact",
            name="local_root",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="evidenceartifact",
            name="local_path",
            field=models.CharField(blank=True, max_length=1024),
        ),
        migrations.AddField(
            model_name="evidenceartifact",
            name="machine_label",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddConstraint(
            model_name="evidenceartifact",
            constraint=models.UniqueConstraint(
                condition=models.Q(("storage_mode", "local")),
                fields=("workspace", "local_root", "local_path"),
                name="artifact_local_reference_unique",
            ),
        ),
    ]
