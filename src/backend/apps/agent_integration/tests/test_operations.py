import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential
from apps.alert.constants import AlertSeverity, AlertType
from apps.alert.models import AlertRecord
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig, BackupSourceSnapshot, BackupSourceSnapshotDirectory
from apps.task.models import Task, TaskStep
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/"


class OperationsTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ops-test@example.test")
        self.org = Organization.objects.create(key="ops-test", name="Operations test")
        self.other = Organization.objects.create(key="ops-other", name="Foreign test")
        Membership.objects.create(organization=self.org, user=self.user, role=Membership.Role.OWNER)
        self.parent = "hfl_api_" + secrets.token_hex(32)
        self.key = IntegrationApiKey.objects.create(organization=self.org, user=self.user, name="Ops key",
                                                    key_digest=self.digest(self.parent))
        self.device = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=self.digest(self.device),
                                                   expires_at=timezone.now() + timedelta(minutes=15))
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.device)
        now = timezone.now()
        self.window = {"start": (now - timedelta(days=1)).isoformat(), "end": (now + timedelta(hours=1)).isoformat()}

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def opted_in(self):
        keys = {str(self.key.pk)}
        return override_settings(HFL_INTEGRATION_OPERATIONS_KEY_IDS=keys, HFL_INTEGRATION_OPERATIONS_AUDIT_KEY_IDS=keys,
                                 HFL_INTEGRATION_WIZARD_KEY_IDS=keys)

    def test_task_upgrade_hint_is_only_for_the_connected_storage_owner(self):
        meta = {"scope": "personal_subscription", "quota_type": "max_storage_bytes", "user_id": self.user.pk}
        task = Task.objects.create(organization_id=self.org.pk, task_type=Task.Type.BACKUP, status=Task.Status.FAILED,
                                   error_code="SUBSCRIPTION.QUOTA_EXCEEDED", result_payload={"error_meta": meta})
        url = BASE + f"operations/tasks/{task.task_uuid}/"
        own = self.client.get(url, secure=True).json()["data"]["diagnosis"]
        self.assertEqual(own["upgrade_meter"], "storage")
        meta["user_id"] = self.user.pk + 1
        task.save(update_fields=["result_payload"])
        other = self.client.get(url, secure=True).json()["data"]["diagnosis"]
        self.assertNotIn("upgrade_meter", other)
        self.assertNotIn("user_id", other)

    def test_task_is_account_type_and_tenant_scoped_and_excludes_raw_diagnostics(self):
        task = Task.objects.create(organization_id=self.org.pk, task_type=Task.Type.RESTORE, status=Task.Status.FAILED,
                                   display_name="Private label", error_code="private-error", error_message="private-message",
                                   request_payload={"sensitive": "private-payload"})
        other = Task.objects.create(organization_id=self.other.pk, task_type=Task.Type.RESTORE, display_name="Foreign")
        TaskStep.objects.create(task=task, step_name="prepare_restore", status=TaskStep.Status.FAILED, step_index=0)
        TaskStep.objects.create(task=task, step_name="private-step", status=TaskStep.Status.FAILED, step_index=1)
        url = BASE + f"operations/tasks/{task.task_uuid}/"
        self.assertEqual(self.client.get(url, secure=True).status_code, 200)
        with self.opted_in():
            response = self.client.get(url, secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            data = response.json()["data"]
            self.assertEqual(data["status"], "failed")
            self.assertEqual(data["diagnosis"], {"category": "unknown", "failed_steps": ["prepare_restore"], "raw_error_included": False})
            self.assertNotIn("private", str(data))
            self.assertEqual(self.client.get(BASE + f"operations/tasks/{other.task_uuid}/", secure=True).status_code, 404)
            listing = self.client.get(BASE + "operations/tasks/", {"kind": "restore"}, secure=True)
            self.assertEqual(listing.status_code, 200, listing.data)
            self.assertEqual([row["task_uuid"] for row in listing.json()["data"]["items"]], [str(task.task_uuid)])
            self.assertEqual(self.client.post(url, {}, secure=True).status_code, 405)
            self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.parent)
            self.assertEqual(self.client.get(url, secure=True).status_code, 200)

    def test_revoked_or_expired_device_cannot_list_tasks(self):
        url = BASE + "operations/tasks/"
        with self.opted_in():
            self.assertEqual(self.client.get(url, secure=True).status_code, 200)
            IntegrationDeviceCredential.objects.filter(api_key=self.key).update(expires_at=timezone.now() - timedelta(seconds=1))
            self.assertEqual(self.client.get(url, secure=True).status_code, 401)
            IntegrationDeviceCredential.objects.filter(api_key=self.key).update(expires_at=timezone.now() + timedelta(minutes=5))
            IntegrationApiKey.objects.filter(pk=self.key.pk).update(revoked_at=timezone.now())
            self.assertEqual(self.client.get(url, secure=True).status_code, 401)

    def test_health_is_bounded_and_alert_text_and_other_tenant_are_not_exposed(self):
        for org in (self.org, self.other):
            AlertRecord.objects.create(organization=org, type=AlertType.HEALTH, severity=AlertSeverity.WARNING,
                                       title="private title", message="private message", fingerprint=org.key)
        with self.opted_in():
            response = self.client.get(BASE + "operations/health/", {"kind": "alerts"}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(len(data["items"]), 1)
        self.assertNotIn("private", str(data))

    def test_audit_shows_only_current_key_writes_and_no_payload(self):
        for action, identifier in (("wizard_backup_submitted", self.key.pk), ("operations_audit_read", self.key.pk),
                                   ("wizard_backup_submitted", self.other.pk), ("key_created", self.key.pk)):
            AuditLog.objects.create(organization=self.org, user=self.user, action="agent_integration." + action,
                                    resource_type="integration_api_key", resource_id=str(identifier),
                                    request_body={"hidden": "private"}, metadata={"hidden": "private"})
        with self.opted_in():
            response = self.client.get(BASE + "operations/audit/", self.window, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual([row["action"] for row in data["items"]], ["agent_integration.wizard_backup_submitted"])
        self.assertNotIn("private", str(data))

    def test_restore_point_filters_match_configured_roots_and_exclusive_bounds(self):
        source = Node.objects.create(organization=self.org, name="Ops source", role=Node.Role.AGENT)
        config = BackupConfig.objects.create(organization_id=self.org.pk, name="Ops config", source_type="agent",
                                             source_ref_id=source.pk, repository_id=1)
        if get_authz_provider() is not None:
            from apps.membership.models import ResourceOwner

            for item, kind in ((source, "node"), (config, "backup_config")):
                ResourceOwner.objects.create(organization=self.org, resource_id=item.pk, resource_type=kind, owner=self.user)
        for label, path, offset in (("matching", "/reports", 0), ("other", "/reports-old", 0), ("later", "/reports", 2)):
            snapshot = BackupSourceSnapshot.objects.create(
                organization_id=self.org.pk, backup_config_id=config.pk, source_type="agent", source_ref_id=source.pk,
                repository_id=1, task_id=1, snapshot_uid=label, idempotency_key=label, status=BackupSourceSnapshot.Status.AVAILABLE,
            )
            if label == "matching":
                expected = snapshot.pk
            BackupSourceSnapshot.objects.filter(pk=snapshot.pk).update(created_at=timezone.now() + timedelta(hours=offset))
            BackupSourceSnapshotDirectory.objects.create(source_snapshot=snapshot, organization_id=self.org.pk, backup_config_id=config.pk,
                                                          backup_config_dir_id=1, source_path=path, repository_id=1,
                                                          status=BackupSourceSnapshotDirectory.Status.AVAILABLE)
        with self.opted_in():
            response = self.client.get(BASE + "wizard/candidates/", {"kind": "snapshot", "source_id": source.pk,
                                                                   "source_path": "/reports", **self.window}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [expected])
