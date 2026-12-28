from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("audit", "0006_platform_audit_scope"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="auditlog",
            index=models.Index(
                fields=["organization", "resource_type", "resource_id"],
                name="audit_org_type_ref_idx",
            ),
        ),
    ]
