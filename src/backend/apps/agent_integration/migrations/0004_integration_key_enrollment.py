import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agent_integration", "0003_integration_api_key_secret")]

    operations = [
        migrations.CreateModel(
            name="IntegrationKeyEnrollment",
            fields=[
                (
                    "api_key",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="enrollment",
                        serialize=False,
                        to="agent_integration.integrationapikey",
                    ),
                ),
                (
                    "code_digest",
                    models.CharField(editable=False, max_length=64, unique=True),
                ),
                ("expires_at", models.DateTimeField()),
                ("consumed_at", models.DateTimeField(null=True)),
            ],
            options={"default_permissions": ()},
        ),
    ]
