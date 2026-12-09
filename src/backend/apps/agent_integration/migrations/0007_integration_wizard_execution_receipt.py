from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agent_integration", "0006_integration_wizard_draft")]

    operations = [migrations.AddField(
        model_name="integrationwizarddraft", name="execution_receipt", field=models.JSONField(default=dict),
    )]
