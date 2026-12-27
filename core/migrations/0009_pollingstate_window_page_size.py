from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0008_ratelimitbucket"),
    ]

    operations = [
        migrations.AddField(
            model_name="pollingstate",
            name="window_page_size",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
