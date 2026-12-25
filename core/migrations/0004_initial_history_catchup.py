from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0003_profile_backfill_cursor")]
    operations = [
        migrations.AddField(
            model_name="pollingstate",
            name="initial_backfill_complete",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="pollingstate",
            name="catchup_required",
            field=models.BooleanField(default=False),
        ),
    ]
