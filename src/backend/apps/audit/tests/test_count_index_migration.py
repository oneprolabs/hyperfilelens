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

    def _index_info(self) -> tuple[int, bool, bool] | None:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT indexrelid, indisvalid, indisunique FROM pg_catalog.pg_index
                WHERE indexrelid = pg_catalog.to_regclass('audit_org_type_ref_idx')
                """
            )
            return cursor.fetchone()

    def test_migration_rebuilds_an_invalid_index(self) -> None:
        self.addCleanup(self._restore_migration)
        MigrationExecutor(connection).migrate(self.before)
        self.assertIsNone(self._index_info())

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
        _, valid, unique = self._index_info()
        self.assertEqual((valid, unique), (False, True))
        self.assertNotIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)

        MigrationExecutor(connection).migrate(self.after)

        _, valid, unique = self._index_info()
        self.assertEqual((valid, unique), (True, False))
        self.assertIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)
        self.assertEqual(AuditLog.objects.filter(organization=org).count(), 2)

    def test_migration_reuses_a_valid_index_after_recording_was_interrupted(self) -> None:
        self.addCleanup(self._restore_migration)
        MigrationExecutor(connection).migrate(self.before)
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE INDEX CONCURRENTLY audit_org_type_ref_idx "
                "ON audit_logs (organization_id, resource_type, resource_id)"
            )
        existing_index = self._index_info()
        self.assertIsNotNone(existing_index)
        self.assertNotIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)

        MigrationExecutor(connection).migrate(self.after)

        self.assertEqual(self._index_info(), existing_index)
        self.assertIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)

    def test_migration_does_not_adopt_or_drop_a_different_valid_index(self) -> None:
        self.addCleanup(self._restore_migration)
        MigrationExecutor(connection).migrate(self.before)
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE INDEX CONCURRENTLY audit_org_type_ref_idx "
                "ON audit_logs (organization_id, resource_type, resource_id) "
                "WHERE resource_id <> ''"
            )
        existing_index = self._index_info()
        self.assertIsNotNone(existing_index)

        with self.assertRaisesRegex(RuntimeError, "does not match the audit count index definition"):
            MigrationExecutor(connection).migrate(self.after)

        self.assertEqual(self._index_info(), existing_index)
        self.assertNotIn(self.after[0], MigrationExecutor(connection).loader.applied_migrations)
