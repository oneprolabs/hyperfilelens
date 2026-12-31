"""Original-key operations inherit the current account, not deployment allowlists."""
import hashlib
import secrets
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential, IntegrationWizardDraft
from apps.agent_integration.tests.permission_helpers import make_reader
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.protection.models import BackupPolicy

BASE = "/api/v1/agent-integration/"
POLICY = {"rule_name": "Confirmed API key policy", "daily_time": "23:00", "schedule_timezone": "Asia/Shanghai",
          "retention_days": 30, "recent_points": 2}


class UserPermissionOperationsTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="operations-key@example.test")
        self.org = Organization.objects.create(name="Operations account", key="operations-account")
        Membership.objects.create(user=self.user, organization=self.org, role=Membership.Role.OWNER)
        self.key, self.secret = self.make_key("Original key")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.secret)
        self.console = APIClient()
        self.console.force_authenticate(self.user)

    def make_key(self, name):
        secret = "hfl_api_" + secrets.token_hex(32)
        key = IntegrationApiKey.objects.create(user=self.user, organization=self.org, name=name,
                                                key_digest=hashlib.sha256(secret.encode()).hexdigest())
        return key, secret

    def draft(self, request_id=None):
        response = self.client.post(BASE + "wizard/drafts/", {
            "request_id": str(request_id or uuid.uuid4()), "kind": "backup_policy", "selection": POLICY,
        }, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        return BASE + "wizard/drafts/" + response.json()["data"]["id"] + "/"

    def confirmation(self, url):
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        return {"version": data["checklist"]["version"], "confirmed": "create_backup_policy",
                "confirmation_token": data["confirmation_token"]}

    def submit(self, url, body):
        return self.client.post(url + "submit/", body, format="json", secure=True)

    def test_original_key_gets_both_help_levels_and_only_confirmed_idempotent_writes(self):
        self.assertFalse(IntegrationDeviceCredential.objects.exists())
        context = self.client.get(BASE + "context/", secure=True).json()["data"]
        self.assertEqual(context["authorization"]["mode"], "user_permissions")
        # Old installed clients still accept their legacy wire label.
        self.assertEqual(context["scope"], "backup_tasks.read")
        response = self.client.get(BASE + "wizard/help/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        help_data = response.json()["data"]
        self.assertEqual([topic["id"] for topic in help_data["topics"]], ["1", "2", "3", "4", "5"])
        self.assertNotIn("personal_subscription", help_data)
        self.assertTrue(all(topic["flows"] for topic in help_data["topics"]))
        self.assertEqual(next(flow for flow in help_data["topics"][2]["flows"] if flow["id"] == "3.4")["create"], "confirmable")
        request_id = uuid.uuid4()
        url = self.draft(request_id)
        self.assertEqual(self.draft(request_id), url)
        confirm = self.confirmation(url)
        self.assertFalse(BackupPolicy.objects.exists())
        self.assertEqual(self.submit(url, {}).status_code, 400)
        self.assertEqual(self.submit(url, {**confirm, "confirmation_token": "invalid"}).status_code, 409)
        result = self.submit(url, confirm)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.submit(url, confirm).json()["data"], result.json()["data"])
        self.assertEqual(BackupPolicy.objects.count(), 1)
        self.assertTrue(AuditLog.objects.filter(resource_id=str(self.key.pk), action="agent_integration.wizard_rule_created",
                                                result="success").exists())

    def test_key_and_optional_device_keep_separate_draft_ownership(self):
        request_id = uuid.uuid4()
        original = self.draft(request_id)
        _, another = self.make_key("Another key")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + another)
        self.assertEqual(self.client.get(original, secure=True).status_code, 404)
        self.assertNotEqual(self.draft(request_id), original)
        legacy = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=hashlib.sha256(legacy.encode()).hexdigest(),
                                                    expires_at=timezone.now() + timedelta(minutes=30))
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + legacy)
        self.assertEqual(self.client.get(original, secure=True).status_code, 404)
        legacy_url = self.draft(request_id)
        device = IntegrationDeviceCredential.objects.get(credential_digest=hashlib.sha256(legacy.encode()).hexdigest())
        late = IntegrationWizardDraft.objects.create(device=device, request_id=uuid.uuid4(), kind="backup_policy",
                                                     selection=POLICY, expires_at=timezone.now() + timedelta(minutes=10))
        late_url = BASE + "wizard/drafts/" + str(late.pk) + "/"
        self.assertEqual(self.client.get(late_url, secure=True).status_code, 200)
        self.assertEqual(self.client.get(late_url + "checklist/", secure=True).status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.secret)
        self.assertEqual(self.client.get(legacy_url, secure=True).status_code, 404)
        self.assertEqual(self.client.get(original, secure=True, HTTP_X_ORG_KEY="another-org").status_code, 403)

    def test_current_read_only_role_cannot_reuse_an_earlier_write_confirmation(self):
        url = self.draft()
        confirm = self.confirmation(url)
        make_reader(self.user, self.org)
        self.assertEqual(self.client.get(BASE + "wizard/help/", secure=True).status_code, 200)
        self.assertEqual(self.submit(url, confirm).status_code, 403)
        self.assertFalse(BackupPolicy.objects.exists())

    def test_disable_and_reenable_cannot_revive_an_old_confirmation(self):
        url = self.draft()
        confirm = self.confirmation(url)
        path = BASE + "keys/" + str(self.key.pk) + "/"
        for operation in ("disable", "enable"):
            response = self.console.patch(path, {"operation": operation}, format="json", HTTP_X_ORG_KEY=self.org.key)
            self.assertEqual(response.status_code, 204, response.data)
            if operation == "disable":
                self.assertEqual(self.client.get(BASE + "context/", secure=True).status_code, 401)
        self.assertEqual(self.submit(url, confirm).status_code, 409)
        self.assertFalse(BackupPolicy.objects.exists())
        self.assertIsNotNone(IntegrationWizardDraft.objects.get(pk=url.strip("/").split("/")[-1]).cancelled_at)

    def test_schema_rollout_fence_keeps_help_available_but_blocks_draft_writes(self):
        with patch("apps.agent_integration.services.access.MigrationRecorder.Migration.objects.filter") as migrations:
            migrations.return_value.exists.return_value = False
            response = self.client.get(BASE + "wizard/help/", secure=True)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["data"]["operations_ready"])
            self.assertEqual(next(flow for flow in response.json()["data"]["topics"][2]["flows"] if flow["id"] == "3.4")["create"], "unavailable")
            with patch("apps.agent_integration.services.wizard.IntegrationWizardDraft.objects.filter") as drafts:
                response = self.client.post(BASE + "wizard/drafts/", {}, format="json", secure=True)
                self.assertEqual(response.status_code, 503)
                drafts.assert_not_called()
