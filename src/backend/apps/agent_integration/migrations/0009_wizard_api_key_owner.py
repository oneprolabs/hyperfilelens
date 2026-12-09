"""Preserve legacy device drafts and support original-key operation drafts."""
import django.db.models.deletion
from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def bind_existing_drafts(apps, schema_editor):
    drafts = apps.get_model("agent_integration", "IntegrationWizardDraft")
    devices = apps.get_model("agent_integration", "IntegrationDeviceCredential")
    alias = schema_editor.connection.alias
    owners = devices.objects.using(alias).filter(pk=OuterRef("device_id")).values("api_key_id")[:1]
    drafts.objects.using(alias).update(api_key_id=Subquery(owners))


class Migration(migrations.Migration):
    dependencies = [("agent_integration", "0008_integration_revoked_device")]
    operations = [
        migrations.AddField(model_name="integrationwizarddraft", name="api_key", field=models.ForeignKey(
            null=True, blank=True, on_delete=django.db.models.deletion.CASCADE, related_name="wizard_drafts",
            to="agent_integration.integrationapikey")),
        migrations.RunPython(bind_existing_drafts, migrations.RunPython.noop),
        migrations.AlterField(model_name="integrationwizarddraft", name="device", field=models.ForeignKey(
            null=True, blank=True, on_delete=django.db.models.deletion.CASCADE, related_name="wizard_drafts",
            to="agent_integration.integrationdevicecredential")),
        migrations.AddConstraint(model_name="integrationwizarddraft", constraint=models.UniqueConstraint(
            fields=("api_key", "request_id"), condition=models.Q(device__isnull=True), name="integration_wizard_key_request")),
        migrations.AddConstraint(model_name="integrationwizarddraft", constraint=models.CheckConstraint(
            condition=models.Q(api_key__isnull=False) | models.Q(device__isnull=False), name="integration_wizard_has_owner")),
    ]
