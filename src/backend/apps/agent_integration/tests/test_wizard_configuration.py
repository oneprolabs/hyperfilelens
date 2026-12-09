import hashlib
import secrets
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig, BackupSourceSnapshot
from apps.storage.repositories.models import Repository
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    mark_repository_location_ownership_verified,
    reserve_repository_location,
)
from apps.task.models import Task
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/wizard/"
PROBE = "apps.agent_integration.services.wizard_configuration.get_backup_source_path_info"
START = "apps.agent_integration.services.wizard_configuration.start_backup_tasks"


class WizardConfigurationTests(APITestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="config-wizard@example.test", email="config-wizard@example.test")
        self.org = Organization.objects.create(name="Configuration wizard", key="configuration-wizard")
        Membership.objects.create(user=user, organization=self.org, role=Membership.Role.OWNER)
        self.key = IntegrationApiKey.objects.create(user=user, organization=self.org, name="Config wizard",
                                                    key_digest=hashlib.sha256(secrets.token_bytes(32)).hexdigest())
        token = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=hashlib.sha256(token.encode()).hexdigest(),
                                                   expires_at=timezone.now() + timedelta(hours=1))
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + token)
        self.source = Node.objects.create(organization=self.org, name="Test Agent", role=Node.Role.AGENT,
                                          availability=Node.Availability.ONLINE, status=Node.Status.ACTIVE)
        self.repo = Repository.objects.create(
            organization_id=self.org.pk, name="Existing test repository", repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED, health=Repository.Health.ONLINE,
            usage_probe_status=Repository.MetricProbeStatus.SUCCESS, usage_last_success_at=timezone.now(),
            s3_platform=Repository.S3Platform.CUSTOM, s3_bucket="wizard-config-existing-bucket",
            config={"endpoint": "s3.example.test", "region": "test-1", "prefix": "wizard-config-fixture"},
        )
        reserve_repository_location(self.repo)
        mark_repository_location_owned(self.repo)
        mark_repository_location_ownership_verified(self.repo)
        if get_authz_provider() is not None:
            from apps.membership.models import ResourceOwner

            for resource_type, obj in (("node", self.source), ("repository", self.repo)):
                ResourceOwner.objects.create(organization=self.org, resource_type=resource_type, resource_id=obj.pk, owner=user)
        self.probe_result = {"path": "/data/music", "node_id": self.source.pk, "exists": True, "is_dir": True}

    def grants(self, *, create=True, run=False):
        ids = {str(self.key.pk)}
        return override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS=ids,
                                 HFL_INTEGRATION_WIZARD_BACKUP_CONFIG_KEY_IDS=ids if create else set(),
                                 HFL_INTEGRATION_WIZARD_BACKUP_RUN_KEY_IDS=ids if run else set())

    def draft(self, *, run_now=False, **extra):
        result = self.client.post(BASE + "drafts/", {"request_id": str(uuid.uuid4()), "kind": "backup", "selection": {
            "configuration_name": "Music backup", "source_id": self.source.pk, "source_path": "/data/music",
            "repository_id": self.repo.pk, "run_now": run_now, **extra,
        }}, format="json", secure=True)
        self.assertEqual(result.status_code, 200, result.data)
        return BASE + "drafts/" + result.json()["data"]["id"] + "/"

    def confirmation(self, url):
        result = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(result.status_code, 200, result.data)
        data = result.json()["data"]
        return data["checklist"], {"version": data["checklist"]["version"], "confirmed": data["checklist"]["operation"],
                                    "confirmation_token": data["confirmation_token"]}

    def submit(self, url, payload):
        return self.client.post(url + "submit/", payload, format="json", secure=True)

    def test_save_does_not_start_or_modify_an_existing_configuration(self):
        with self.grants(), patch(PROBE, return_value=self.probe_result) as probe, patch(START) as run:
            url = self.draft()
            plan, confirm = self.confirmation(url)
            self.assertEqual(plan["operation"], "save_backup_configuration")
            probe.assert_not_called()
            self.assertFalse(BackupConfig.objects.exists())
            self.assertEqual(self.submit(url, {**confirm, "confirmation_token": "bogus"}).status_code, 409)
            probe.assert_not_called()
            response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            saved = response.json()["data"]
            self.assertEqual(saved["initial_backup"], "not_requested")
            self.assertEqual(saved["state"], "configuration_saved")
            self.assertEqual(BackupConfig.objects.get(pk=saved["backup_config_id"]).directories.get().path, "/data/music")
            self.assertEqual(self.submit(url, confirm).json()["data"], saved)
            self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], saved)
            self.assertEqual(self.client.get(self.draft() + "checklist/", secure=True).status_code, 409)
            probe.assert_called_once()
            run.assert_not_called()
            self.assertFalse(Task.objects.filter(task_type=Task.Type.BACKUP).exists())

    def test_create_and_run_persists_real_domain_task_and_reuses_receipt(self):
        with self.grants(run=True), patch(PROBE, return_value=self.probe_result) as probe:
            url = self.draft(run_now=True)
            plan, confirm = self.confirmation(url)
            self.assertEqual(plan["operation"], "create_and_run_backup")
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            saved = response.json()["data"]
            self.assertEqual(saved["initial_backup"], "submitted")
            task = Task.objects.get(task_uuid=saved["task_uuid"])
            self.assertEqual(task.request_payload["backup_config_id"], saved["backup_config_id"])
            self.assertTrue(BackupSourceSnapshot.objects.filter(task_uuid=task.task_uuid).exists())
            self.assertGreaterEqual(len(callbacks), 1)
            self.assertEqual(self.submit(url, confirm).json()["data"]["task_id"], task.pk)
            self.assertEqual(Task.objects.filter(task_type=Task.Type.BACKUP).count(), 1)
            self.assertEqual(BackupConfig.objects.count(), 1)
            probe.assert_called_once()
            logs = AuditLog.objects.filter(action="agent_integration.wizard_backup_configuration_submitted")
            self.assertTrue(logs.filter(metadata__task_uuid=str(task.task_uuid)).exists())
            self.assertTrue(all(not event.request_body for event in logs))

    def test_bad_path_or_changed_repository_stops_before_persistence(self):
        with self.grants(), patch(PROBE) as probe:
            url = self.draft()
            _, confirm = self.confirmation(url)
            probe.return_value = {**self.probe_result, "is_dir": False}
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            self.assertFalse(BackupConfig.objects.exists())

            def probe_then_change(**_kwargs):
                self.repo.name = "Changed after confirmation"
                self.repo.save(update_fields=["name", "updated_at"])
                return self.probe_result

            probe.side_effect = probe_then_change
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            self.assertFalse(BackupConfig.objects.exists())

    def test_initial_run_rejection_preserves_configuration_without_retrying(self):
        with self.grants(run=True), patch(PROBE, return_value=self.probe_result), patch(START) as run:
            run.return_value = {"results": [{"status": "conflict", "task_uuid": str(uuid.uuid4())}]}
            url = self.draft(run_now=True)
            _, confirm = self.confirmation(url)
            response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "configuration_saved")
            self.assertEqual(result["initial_backup"], "rejected")
            self.assertNotIn("task_uuid", result)
            self.assertEqual(self.submit(url, confirm).json()["data"], result)
            run.assert_called_once()
            self.assertEqual(BackupConfig.objects.count(), 1)

    def test_account_write_permissions_replace_deployment_opt_in(self):
        from apps.agent_integration.tests.permission_helpers import make_reader

        with self.grants():
            url = self.draft()
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 200)
            self.assertEqual(self.client.get(self.draft(run_now=True) + "checklist/", secure=True).status_code, 200)
            make_reader(self.key.user, self.org)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        self.assertFalse(BackupConfig.objects.exists())
