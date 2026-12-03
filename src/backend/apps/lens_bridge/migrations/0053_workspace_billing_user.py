from django.db import migrations, models
from django.db.models import Count, OuterRef, Subquery


def preserve_known_users(apps, schema_editor):
    Binding = apps.get_model("lens_bridge", "LensWorkspaceBinding")
    Session = apps.get_model("lens_bridge", "LensSessionLink")
    alias = schema_editor.connection.alias
    # Do not infer consumption from a creator, a name, or a foreign-org Chat.
    # Include soft-deleted sessions: visibility is not cleanup/ownership evidence.
    owners = (
        Session._base_manager.using(alias)
        .filter(
            knowledge_source_id=OuterRef("knowledge_source_id"),
            organization_id=OuterRef("organization_id"),
        ).order_by().values("knowledge_source_id")
        .annotate(owner_count=Count("hfl_user_id", distinct=True))
        .filter(owner_count=1)
        .annotate(owner_id=models.Min("hfl_user_id"))
        .values("owner_id")[:1]
    )
    Binding._base_manager.using(alias).filter(
        billing_user_id__isnull=True,
    ).update(billing_user_id=Subquery(owners))


class Migration(migrations.Migration):
    dependencies = [("lens_bridge", "0052_usage_provider_error_state")]

    operations = [
        migrations.AddField(
            model_name="lensworkspacebinding",
            name="billing_user_id",
            field=models.PositiveBigIntegerField(blank=True, null=True, db_index=True),
        ),
        migrations.RunPython(preserve_known_users, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="lensworkspacebinding",
            index=models.Index(
                fields=["organization", "billing_user_id"],
                name="lens_bws_org_billusr_idx",
            ),
        ),
    ]
