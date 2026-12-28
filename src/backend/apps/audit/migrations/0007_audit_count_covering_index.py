from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

AUDIT_COUNT_INDEX = models.Index(
    fields=["organization", "resource_type", "resource_id"],
    name="audit_org_type_ref_idx",
)


def ensure_audit_count_index(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Recover a concurrent build interrupted before the migration was recorded."""
    audit_log = apps.get_model("audit", "AuditLog")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pg_catalog.quote_ident(ns.nspname) || '.' ||
                   pg_catalog.quote_ident(idx.relname),
                   i.indisvalid,
                   pg_catalog.pg_get_indexdef(idx.oid) = pg_catalog.format(
                       'CREATE INDEX %%I ON %%I.%%I USING btree '
                       '(organization_id, resource_type, resource_id)',
                       idx.relname, ns.nspname, tbl.relname
                   )
            FROM pg_catalog.pg_index AS i
            JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
            JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
            JOIN pg_catalog.pg_namespace AS ns ON ns.oid = idx.relnamespace
            WHERE i.indrelid = pg_catalog.to_regclass(%s)
              AND idx.relname = %s
            """,
            [schema_editor.quote_name(audit_log._meta.db_table), AUDIT_COUNT_INDEX.name],
        )
        existing = cursor.fetchone()
    if existing is not None:
        qualified_name, is_valid, matches_definition = existing
        if is_valid:
            if not matches_definition:
                raise RuntimeError(
                    f"Existing index {qualified_name} does not match the audit count index definition"
                )
            # The build committed, but Django did not record the migration.
            return
        schema_editor.execute(f"DROP INDEX CONCURRENTLY {qualified_name}", params=None)
    schema_editor.add_index(audit_log, AUDIT_COUNT_INDEX, concurrently=True)


def remove_audit_count_index(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Remove the index on rollback without blocking audit writes."""
    audit_log = apps.get_model("audit", "AuditLog")
    schema_editor.remove_index(audit_log, AUDIT_COUNT_INDEX, concurrently=True)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("audit", "0006_platform_audit_scope"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    ensure_audit_count_index,
                    reverse_code=remove_audit_count_index,
                    hints={"model_name": "auditlog"},
                ),
            ],
            state_operations=[
                migrations.AddIndex(model_name="auditlog", index=AUDIT_COUNT_INDEX),
            ],
        ),
    ]
