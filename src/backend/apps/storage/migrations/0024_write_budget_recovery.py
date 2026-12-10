from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("storage", "0023_repository_write_budget")]

    operations = [
        migrations.AddField(
            model_name="repositorywriteexecution", name="recovery_finalization_bytes",
            field=models.PositiveBigIntegerField(default=0, db_default=0),
        ),
        migrations.AddField(
            model_name="repositorywriteexecution", name="recovery_maintenance",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
