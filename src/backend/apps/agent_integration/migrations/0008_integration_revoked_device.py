import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agent_integration", "0007_integration_wizard_execution_receipt")]

    operations = [
        migrations.CreateModel(
            name="IntegrationRevokedDevice",
            fields=[
                ("credential_digest", models.CharField(editable=False, max_length=64, primary_key=True, serialize=False)),
                ("forget_after", models.DateTimeField(db_index=True)),
                ("api_key", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="agent_integration.integrationapikey")),
            ],
            options={"default_permissions": ()},
        ),
    ]
