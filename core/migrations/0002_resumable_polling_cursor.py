from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="pollingstate",
            name="window_posted_from",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="pollingstate",
            name="window_posted_to",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="pollingstate",
            name="next_offset",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
