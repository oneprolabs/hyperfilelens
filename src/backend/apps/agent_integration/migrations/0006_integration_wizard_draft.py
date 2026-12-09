import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agent_integration", "0005_integration_device_credential")]

    operations = [
        migrations.CreateModel(
            name="IntegrationWizardDraft",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("request_id", models.UUIDField()),
                ("kind", models.CharField(max_length=16)),
                ("selection", models.JSONField(default=dict)),
                ("version", models.PositiveIntegerField(default=1)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("cancelled_at", models.DateTimeField(null=True)),
                ("device", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="wizard_drafts",
                                            to="agent_integration.integrationdevicecredential")),
            ],
            options={"default_permissions": (), "constraints": [
                models.UniqueConstraint(fields=("device", "request_id"), name="integration_wizard_unique_request"),
            ]},
        ),
    ]
