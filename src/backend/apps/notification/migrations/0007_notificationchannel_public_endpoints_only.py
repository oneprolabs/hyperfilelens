from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notification", "0006_owner_scope"),
    ]

    operations = [
        migrations.AddField(
            model_name="notificationchannel",
            name="public_endpoints_only",
            field=models.BooleanField(default=False),
        ),
    ]
