from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_email_verification"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="user",
            options={"verbose_name": "user", "verbose_name_plural": "users"},
        ),
    ]
