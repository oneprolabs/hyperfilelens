import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("agent_integration", "0002_key_lifecycle"),
    ]

    operations = [
        migrations.CreateModel(
            name="IntegrationApiKeySecret",
            fields=[
                (
                    "api_key",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="encrypted_secret",
                        serialize=False,
                        to="agent_integration.integrationapikey",
                    ),
                ),
                ("ciphertext", models.BinaryField(editable=False)),
                ("nonce", models.BinaryField(editable=False, max_length=12)),
                ("key_version", models.CharField(editable=False, max_length=32)),
                (
                    "format_version",
                    models.PositiveSmallIntegerField(default=1, editable=False),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("key_version", "nonce"),
                        name="integration_secret_unique_nonce",
                    ),
                ],
            },
        ),
    ]
