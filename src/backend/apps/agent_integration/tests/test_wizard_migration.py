"""Backfill legacy ownership without dropping drafts or widening their principal."""
import hashlib
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class WizardOwnershipMigrationTests(TransactionTestCase):
    def test_existing_device_draft_is_preserved_and_key_drafts_can_be_created(self):
        old_target = ("agent_integration", "0008_integration_revoked_device")
        target = ("agent_integration", "0009_wizard_api_key_owner")
        executor = MigrationExecutor(connection)
        executor.migrate([old_target])
        try:
            apps = executor.loader.project_state([old_target]).apps
            user = apps.get_model(*settings.AUTH_USER_MODEL.split(".")).objects.create(username="draft-migration@example.test")
            org = apps.get_model("iam", "Organization").objects.create(name="Migration fixture", key="draft-migration")
            key = apps.get_model("agent_integration", "IntegrationApiKey").objects.create(
                user_id=user.pk, organization_id=org.pk, name="Migration key", key_digest=hashlib.sha256(b"non-secret-migration-fixture").hexdigest())
            device = apps.get_model("agent_integration", "IntegrationDeviceCredential").objects.create(
                api_key_id=key.pk, credential_digest=hashlib.sha256(b"non-secret-device-fixture").hexdigest(),
                expires_at=timezone.now() + timedelta(hours=1))
            request_id = uuid.uuid4()
            draft = apps.get_model("agent_integration", "IntegrationWizardDraft").objects.create(
                device_id=device.pk, request_id=request_id, kind="backup", selection={"run_now": False}, version=3,
                expires_at=timezone.now() + timedelta(minutes=20))
            executor = MigrationExecutor(connection)
            executor.migrate([target])
            migrated = executor.loader.project_state([target]).apps.get_model("agent_integration", "IntegrationWizardDraft")
            existing = migrated.objects.get(pk=draft.pk)
            self.assertEqual(existing.api_key_id, key.pk)
            self.assertEqual(existing.device_id, device.pk)
            self.assertEqual(existing.version, 3)
            self.assertEqual(existing.selection, {"run_now": False})
            direct = migrated.objects.create(api_key_id=key.pk, request_id=request_id, kind="backup", selection={},
                                             expires_at=timezone.now() + timedelta(minutes=10))
            self.assertIsNone(direct.device_id)
            self.assertNotEqual(existing.pk, direct.pk)
        finally:
            MigrationExecutor(connection).migrate([("agent_integration", "0010_desktop_oauth")])
