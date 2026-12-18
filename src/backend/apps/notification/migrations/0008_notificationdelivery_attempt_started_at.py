from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("notification", "0007_notificationchannel_public_endpoints_only")]

    operations = [
        migrations.AddField(
            model_name="notificationdelivery",
            name="attempt_started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="notificationdelivery",
            name="status",
            field=models.CharField(
                choices=[("pending", "Pending"), ("sending", "Sending"), ("sent", "Sent"), ("failed", "Failed")],
                db_index=True, default="pending", max_length=20,
            ),
        ),
    ]
