from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0011_match_digest_only"),
    ]

    operations = [
        migrations.AlterField(
            model_name="profilebackfillrun",
            name="status",
            field=models.CharField(
                choices=[
                    ("queued", "Queued"),
                    ("running", "Running"),
                    ("succeeded", "Succeeded"),
                    ("partial", "Partial"),
                    ("failed", "Failed"),
                    ("superseded", "Superseded"),
                ],
                default="queued",
                max_length=12,
            ),
        ),
    ]
