from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0002_resumable_polling_cursor")]
    operations = [
        migrations.AddField(
            model_name="profilebackfillrun",
            name="last_notice_posted_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="profilebackfillrun",
            name="last_notice_pk",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
    ]
