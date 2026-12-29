import hashlib
import secrets
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential, IntegrationWizardDraft
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig, BackupConfigDirectory, BackupPolicy, BackupSourceSnapshot, FileFilterRule
from apps.storage.repositories.models import Repository
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/wizard/"


class WizardPreparationTests(APITestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(username="wizard-test@example.test", email="wizard-test@example.test")
        self.org = Organization.objects.create(name="Wizard test", key="wizard-test")
        self.foreign = Organization.objects.create(name="Foreign test", key="wizard-foreign")
        Membership.objects.create(user=user, organization=self.org, role=Membership.Role.OWNER)
        self.raw_key = "hfl_api_" + secrets.token_hex(32)
        self.key = IntegrationApiKey.objects.create(user=user, organization=self.org, name="Wizard test",
                                                    key_digest=self.digest(self.raw_key))
        self.device_credential = self.device()
        self.authenticate(self.device_credential)

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def device(self):
        token = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=self.digest(token),
                                                   expires_at=timezone.now() + timedelta(minutes=10))
        return token

    def authenticate(self, token):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + token)

    def create(self, selection=None, **kwargs):
        payload = {"request_id": str(uuid.uuid4()), "kind": "backup", "selection": selection or {}, **kwargs}
        return self.client.post(BASE + "drafts/", payload, format="json", secure=True)

    def test_original_keys_and_legacy_devices_use_account_permissions_over_https(self):
        for token in (self.raw_key, self.device_credential):
            self.authenticate(token)
            self.assertEqual(self.create().status_code, 200)
            response = self.client.get(BASE + "candidates/", {"kind": "source"})
            self.assertEqual(response.status_code, 403)
            foreign = self.client.get(BASE + "candidates/", {"kind": "source", "org": self.foreign.key}, secure=True)
            self.assertEqual(foreign.status_code, 403)
        self.assertEqual(IntegrationWizardDraft.objects.count(), 2)

    def test_duplicate_names_return_candidates_but_exclude_foreign_tenant(self):
        if get_authz_provider() is not None:
            self.skipTest("The Enterprise visibility contract is tested separately")
        for org in (self.org, self.org, self.foreign):
            Node.objects.create(organization=org, name="same-name", role=Node.Role.AGENT)
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}):
            response = self.client.get(BASE + "candidates/", {"kind": "source", "name": "same-name"}, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]["items"]), 2)

    def test_policy_candidates_supply_schedule_and_retention_without_foreign_rules(self):
        schedule = {"enabled": True, "mode": "daily", "time": "02:00", "timezone": "Asia/Shanghai"}
        retention = {"enabled": True, "daily_enabled": True, "daily_days": 30, "recent_points": 3}
        policy = BackupPolicy.objects.create(organization_id=self.org.pk, name="Fixture policy",
                                             schedule=schedule, retention=retention)
        BackupPolicy.objects.create(organization_id=self.foreign.pk, name=policy.name)
        response = self.client.get(BASE + "candidates/", {"kind": "policy", "name": policy.name}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["items"], [{
            "id": policy.pk, "name": policy.name, "is_active": True, "schedule": schedule, "retention": retention,
        }])
        self.assertFalse(IntegrationWizardDraft.objects.exists())

    def test_filter_candidates_supply_bounded_patterns_and_options(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Fixture filter",
                                             ignore_patterns="*.tmp\n" + "x" * 700,
                                             ignore_cache_directories=True, current_filesystem_only=True,
                                             large_file_limit_enabled=True, large_file_bytes_max=2048)
        FileFilterRule.objects.create(organization_id=self.foreign.pk, name=rule.name, ignore_patterns="foreign")
        response = self.client.get(BASE + "candidates/", {"kind": "filter", "name": rule.name}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["items"], [{
            "id": rule.pk, "name": rule.name, "is_active": True, "ignore_patterns_preview": "*.tmp",
            "ignore_patterns_truncated": True, "ignore_cache_directories": True, "current_filesystem_only": True,
            "large_file_limit_enabled": True, "large_file_bytes_max": 2048,
        }])
        rule.ignore_patterns = "*.tmp\n.cache"
        rule.save(update_fields=["ignore_patterns"])
        response = self.client.get(BASE + "candidates/", {"kind": "filter", "name": rule.name}, secure=True)
        item = response.json()["data"]["items"][0]
        self.assertEqual(item["ignore_patterns_preview"], rule.ignore_patterns)
        self.assertFalse(item["ignore_patterns_truncated"])
        self.assertFalse(IntegrationWizardDraft.objects.exists())

    def test_existing_snapshot_draft_does_not_accept_a_different_target_agent(self):
        if get_authz_provider() is not None:
            self.skipTest("Community snapshot fixture")
        source = Node.objects.create(organization=self.org, name="Source Agent", role=Node.Role.AGENT)
        other = Node.objects.create(organization=self.org, name="Other Agent", role=Node.Role.AGENT)
        config = BackupConfig.objects.create(organization_id=self.org.pk, name="Restore fixture", source_type="agent",
                                             source_ref_id=source.pk, repository_id=1)
        snapshot = BackupSourceSnapshot.objects.create(
            organization_id=self.org.pk, backup_config_id=config.pk, source_type="agent", source_ref_id=source.pk,
            repository_id=1, task_id=1, snapshot_uid="restore-fixture", idempotency_key="restore-fixture",
            status=BackupSourceSnapshot.Status.AVAILABLE,
        )
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}):
            selection = {"source_id": source.pk, "snapshot_id": snapshot.pk, "target_path": "/restore/reports"}
            response = self.create(selection, kind="restore")
            self.assertEqual(response.status_code, 200, response.data)
            self.assertFalse(response.json()["data"]["ready_to_submit"])
            self.assertEqual(self.create({**selection, "source_id": other.pk}, kind="restore").status_code, 400)
            snapshot.status = BackupSourceSnapshot.Status.DELETED
            snapshot.save(update_fields=["status"])
            detail = BASE + "drafts/" + response.json()["data"]["id"] + "/"
            self.assertEqual(self.client.get(detail, secure=True).status_code, 404)

    def test_enterprise_inventory_does_not_return_other_owners_agents(self):
        if get_authz_provider() is None:
            self.skipTest("Requires the platform extension")
        from django.contrib.auth import get_user_model
        from apps.membership.models import CustomOrganizationRole, MemberRole, ResourceOwner

        user = self.key.user
        other = get_user_model().objects.create_user(username="wizard-other@example.test", email="wizard-other@example.test")
        Membership.objects.create(user=other, organization=self.org, role=Membership.Role.OPERATOR)
        role = CustomOrganizationRole.objects.create(organization=self.org, key="wizard-reader", name="Wizard reader",
                                                     permissions=["protection.source_hosts.view"])
        MemberRole.objects.filter(organization=self.org, user=user).update(role=role.key, resource_scope="own")
        allowed = Node.objects.create(organization=self.org, name="Visible Agent", role=Node.Role.AGENT)
        denied = Node.objects.create(organization=self.org, name="Private Agent", role=Node.Role.AGENT)
        for row, owner in [(allowed, user), (denied, other)]:
            ResourceOwner.objects.create(organization=self.org, resource_type="node", resource_id=row.pk, owner=owner)
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}):
            response = self.client.get(BASE + "candidates/", {"kind": "source"}, secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [allowed.pk])
            self.assertEqual(self.create({"source_id": denied.pk}).status_code, 404)

    def test_revision_retry_device_isolation_and_expiry_never_execute(self):
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}):
            request_id = str(uuid.uuid4())
            response = self.create({"source_path": "/data", "run_now": False}, request_id=request_id)
            self.assertEqual(response.status_code, 200, response.data)
            draft = response.json()["data"]
            self.assertEqual(draft, self.create({"source_path": "/data", "run_now": False}, request_id=request_id).json()["data"])
            self.assertFalse(draft["ready_to_submit"])
            self.assertEqual(IntegrationWizardDraft.objects.count(), 1)
            detail = BASE + "drafts/" + draft["id"] + "/"
            revised = self.client.patch(detail, {"version": 1, "selection": {"source_path": "/data/reports"}},
                                        format="json", secure=True)
            self.assertEqual(revised.status_code, 200)
            self.assertEqual(revised.json()["data"]["version"], 2)
            stale = self.client.patch(detail, {"version": 1, "selection": {}}, format="json", secure=True)
            self.assertEqual(stale.status_code, 409)
            self.authenticate(self.device())
            self.assertEqual(self.client.get(detail, secure=True).status_code, 404)
            self.authenticate(self.device_credential)
            self.assertEqual(self.client.post(detail, {}, secure=True).status_code, 405)
            IntegrationWizardDraft.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
            expired = self.client.get(detail, secure=True).json()["data"]
            self.assertEqual((expired["state"], expired["selection"]), ("expired", {}))
            self.assertEqual(self.client.delete(detail, secure=True).status_code, 204)
            self.assertEqual(IntegrationWizardDraft.objects.get().selection, {})

    def test_rejects_unknown_fields_and_rechecks_current_resource_access(self):
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}):
            self.assertEqual(self.create({"credential": "test placeholder"}).status_code, 400)
            self.assertEqual(self.create({"source_path": "/data/../target"}).status_code, 400)
            self.assertEqual(self.create({"target_path": "/a/new"}).status_code, 400)
            self.assertEqual(self.create({"source_id": 2**62}).status_code, 404)


    def backup_fixture(self):
        source = Node.objects.create(organization=self.org, name="Test source", role=Node.Role.AGENT,
                                     availability=Node.Availability.ONLINE)
        repository = Repository.objects.create(organization_id=self.org.pk, name="Test repository", repo_type=Repository.Type.S3,
                                               status=Repository.Status.CREATED)
        config = BackupConfig.objects.create(organization_id=self.org.pk, name="Test backup", source_type="agent",
                                             source_ref_id=source.pk, repository_id=repository.pk)
        BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=config, path="/data/music", path_type="directory")
        if get_authz_provider() is not None:
            from apps.membership.models import ResourceOwner

            for resource_type, obj in (("node", source), ("repository", repository), ("backup_config", config)):
                ResourceOwner.objects.create(organization=self.org, resource_type=resource_type, resource_id=obj.pk, owner=self.key.user)
        return config, {"source_id": source.pk, "source_path": "/data/music", "run_now": True}

    def run_settings(self):
        keys = {str(self.key.pk)}
        return override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS=keys, HFL_INTEGRATION_WIZARD_BACKUP_RUN_KEY_IDS=keys)

    def test_existing_backup_requires_checklist_and_only_submits_once(self):
        config, selection = self.backup_fixture()
        with self.run_settings(), patch("apps.agent_integration.services.wizard_backup.start_backup_tasks") as run:
            run.return_value = {"results": [{"task_id": 9, "task_uuid": str(uuid.uuid4()), "status": "created"}]}
            created = self.create(selection)
            self.assertEqual(created.status_code, 200, created.data)
            draft = created.json()["data"]
            url = BASE + "drafts/" + draft["id"] + "/"
            self.assertEqual(self.client.post(url + "submit/", {"version": 1}, format="json", secure=True).status_code, 400)
            response = self.client.get(url + "checklist/", secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            data = response.json()["data"]
            self.assertEqual(data["checklist"]["directories"], ["/data/music"])
            self.assertFalse(data["checklist"]["configuration_changes"])
            run.assert_not_called()
            payload = {"version": 1, "confirmation_token": data["confirmation_token"], "confirmed": "run_existing_backup"}
            submitted = self.client.post(url + "submit/", payload, format="json", secure=True)
            self.assertEqual(submitted.status_code, 200, submitted.data)
            repeated = self.client.post(url + "submit/", payload, format="json", secure=True)
            result = submitted.json()["data"]
            self.assertEqual(result, repeated.json()["data"])
            self.assertEqual(result["state"], "submitted")
            entries = AuditLog.objects.filter(resource_id=str(self.key.pk), action="agent_integration.wizard_backup_submitted", result="success")
            self.assertTrue(entries.filter(metadata__task_uuid=result["task_uuid"]).exists())
            self.assertTrue(all(not row.request_body for row in entries))
            self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], result)
            self.assertEqual(self.client.delete(url, secure=True).status_code, 409)
            run.assert_called_once_with(organization_id=self.org.pk, backup_config_ids=[config.pk],
                                        requested_by_id=self.key.user_id, trigger_type="manual",
                                        idempotency_key=f"wizard:{draft['id']}:1")

    def test_confirmed_wizard_persists_real_backup_task_and_snapshot(self):
        # Run the real domain service over PostgreSQL. This test stops before
        # the worker boundary, so no Agent or repository is contacted.
        from apps.storage.services.internal.repository_location import (
            mark_repository_location_owned, mark_repository_location_ownership_verified, reserve_repository_location,
        )
        from apps.task.models import Task

        config, selection = self.backup_fixture()
        repo = Repository.objects.get(pk=config.repository_id)
        repo.health = Repository.Health.ONLINE
        repo.usage_probe_status = Repository.MetricProbeStatus.SUCCESS
        repo.usage_last_success_at = timezone.now()
        repo.s3_platform = Repository.S3Platform.CUSTOM
        repo.s3_bucket = "wizard-test-bucket"
        repo.config = {"endpoint": "s3.example.test", "region": "test-1", "prefix": "wizard-fixture"}
        repo.save()
        reserve_repository_location(repo)
        mark_repository_location_owned(repo)
        mark_repository_location_ownership_verified(repo)
        with self.run_settings():
            draft = self.create(selection).json()["data"]
            url = BASE + "drafts/" + draft["id"] + "/"
            checklist = self.client.get(url + "checklist/", secure=True)
            self.assertEqual(checklist.status_code, 200, checklist.data)
            payload = {"version": 1, "confirmation_token": checklist.json()["data"]["confirmation_token"],
                       "confirmed": "run_existing_backup"}
            self.assertFalse(Task.objects.filter(organization_id=self.org.pk, task_type=Task.Type.BACKUP).exists())
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(url + "submit/", payload, format="json", secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            task_uuid = response.json()["data"]["task_uuid"]
            self.assertTrue(Task.objects.filter(organization_id=self.org.pk, task_uuid=task_uuid, task_type=Task.Type.BACKUP).exists())
            self.assertTrue(BackupSourceSnapshot.objects.filter(organization_id=self.org.pk, task_uuid=task_uuid).exists())
            self.assertGreaterEqual(len(callbacks), 1)
            self.client.post(url + "submit/", payload, format="json", secure=True)
            self.assertEqual(Task.objects.filter(organization_id=self.org.pk, task_type=Task.Type.BACKUP).count(), 1)

    def test_submit_rejects_previous_draft_version_and_wrong_device(self):
        _, selection = self.backup_fixture()
        with self.run_settings(), patch("apps.agent_integration.services.wizard_backup.start_backup_tasks") as run:
            draft = self.create(selection).json()["data"]
            url = BASE + "drafts/" + draft["id"] + "/"
            token = self.client.get(url + "checklist/", secure=True).json()["data"]["confirmation_token"]
            payload = {"version": 1, "confirmation_token": token, "confirmed": "run_existing_backup"}
            self.authenticate(self.device())
            self.assertEqual(self.client.post(url + "submit/", payload, format="json", secure=True).status_code, 404)
            self.authenticate(self.device_credential)
            updated = self.client.patch(url, {"version": 1, "selection": selection}, format="json", secure=True)
            self.assertEqual(updated.status_code, 200, updated.data)
            self.assertEqual(self.client.post(url + "submit/", payload, format="json", secure=True).status_code, 409)
            run.assert_not_called()

    def test_configuration_change_and_extra_directory_prevent_execution(self):
        config, selection = self.backup_fixture()
        with self.run_settings(), patch("apps.agent_integration.services.wizard_backup.start_backup_tasks") as run:
            draft = self.create(selection).json()["data"]
            url = BASE + "drafts/" + draft["id"] + "/"
            response = self.client.get(url + "checklist/", secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            token = response.json()["data"]["confirmation_token"]
            config.name = "Changed configuration"
            config.save(update_fields=["name", "updated_at"])
            payload = {"version": 1, "confirmation_token": token, "confirmed": "run_existing_backup"}
            self.assertEqual(self.client.post(url + "submit/", payload, format="json", secure=True).status_code, 409)
            BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=config, path="/another/path")
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
            run.assert_not_called()

    def test_read_only_account_cannot_execute_or_use_destructive_routes(self):
        from apps.agent_integration.tests.permission_helpers import make_reader

        make_reader(self.key.user, self.org)
        selection = {}
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS={str(self.key.pk)}, HFL_INTEGRATION_WIZARD_BACKUP_RUN_KEY_IDS=set()):
            help_data = self.client.get(BASE + "help/", secure=True).json()["data"]
            self.assertEqual(help_data["topics"][0]["flows"][0]["availability"], "draft_only")
            self.assertNotIn("delete_backup_policy", help_data["deletion_operations"])
            flows = {flow["id"]: flow for topic in help_data["topics"] for flow in topic["flows"]}
            self.assertEqual(flows["1.5"]["operations"], [])
            self.assertEqual(flows["3.3"]["actions"]["remove"]["availability"], "permission_denied")
            self.assertNotIn("3.6", flows)
            draft = self.create(selection).json()["data"]
            url = BASE + "drafts/" + draft["id"] + "/"
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
            payload = {"version": 1, "confirmation_token": "not-a-token", "confirmed": "run_existing_backup"}
            self.assertEqual(self.client.post(url + "submit/", payload, format="json", secure=True).status_code, 403)
            self.assertEqual(self.client.post(BASE + "repositories/1/delete/", {}, secure=True).status_code, 404)
