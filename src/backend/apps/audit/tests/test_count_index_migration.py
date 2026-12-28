from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from apps.audit.models import AuditLog
from apps.iam.models import Organization


class AuditCountIndexMigrationTests(TransactionTestCase):
    before = [("audit", "0006_platform_audit_scope")]
    after = [("audit", "0007_audit_count_covering_index")]

    def _restore_migration(self) -> None:
        executor = MigrationExecutor(connection)
        if self.after[0] not in executor.loader.applied_migrations:
            with connection.cursor() as cursor:
                cursor.execute("DROP INDEX CONCURRENTLY IF EXISTS audit_org_type_ref_idx")
            executor.migrate(self.after)

    def _index_flags(self) -> tuple[bool, bool] | None:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT indisvalid, indisunique FROM pg_catalog.pg_index
                WHERE indexrelid = pg_catalog.to_regclass('audit_org_type_ref_idx')
                """
            )
            return cursor.fetchone()

    def test_migration_rebuilds_an_invalid_index(self) -> None:
        self.addCleanup(self._restore_migration)
        MigrationExecutor(connection).migrate(self.before)
        self.assertIsNone(self._index_flags())

        org = Organization.objects.create(key="audit-index-retry", name="Audit Index Retry")
        AuditLog.objects.bulk_create([
            AuditLog(organization=org, action="index.retry"),
            AuditLog(organization=org, action="index.retry"),
        ])
        # Duplicates leave an invalid catalog entry without relying on lock timing.
        with connection.cursor() as cursor, self.assertRaises(IntegrityError):
            cursor.execute(
                "CREATE UNIQUE INDEX CONCURRENTLY audit_org_type_ref_idx "
                "ON audit_logs (organization_id, resource_type, resource_id)"
            )
        self.assertEqual(self._index_flags(), (False, True))
        self.assertNotIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)

        MigrationExecutor(connection).migrate(self.after)

        self.assertEqual(self._index_flags(), (True, False))
        self.assertIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)
        self.assertEqual(AuditLog.objects.filter(organization=org).count(), 2)
