from django.apps.registry import Apps
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

INDEX_NAME = "audit_org_type_ref_idx"


def drop_invalid_index(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Remove the invalid index left by an interrupted concurrent build."""
    audit_log = apps.get_model("audit", "AuditLog")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pg_catalog.quote_ident(ns.nspname) || '.' ||
                   pg_catalog.quote_ident(idx.relname)
            FROM pg_catalog.pg_index AS i
            JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
            JOIN pg_catalog.pg_namespace AS ns ON ns.oid = idx.relnamespace
            WHERE i.indrelid = pg_catalog.to_regclass(%s)
              AND idx.relname = %s
              AND NOT i.indisvalid
            """,
            [schema_editor.quote_name(audit_log._meta.db_table), INDEX_NAME],
        )
        invalid_index = cursor.fetchone()
    if invalid_index is not None:
        schema_editor.execute(f"DROP INDEX CONCURRENTLY {invalid_index[0]}", params=None)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("audit", "0006_platform_audit_scope"),
    ]

    operations = [
        migrations.RunPython(
            drop_invalid_index,
            reverse_code=migrations.RunPython.noop,
            hints={"model_name": "auditlog"},
        ),
        AddIndexConcurrently(
            model_name="auditlog",
            index=models.Index(
                fields=["organization", "resource_type", "resource_id"],
                name=INDEX_NAME,
            ),
        ),
    ]
