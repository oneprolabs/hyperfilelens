"""Deletion integration contracts. All writes are in the Django test database."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from rest_framework.test import APIClient, APITestCase, APITransactionTestCase

from apps.agent_integration.models import IntegrationApiKey
from apps.agent_integration.services import wizard_deletion
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig, BackupPolicy, FileFilterRule
from apps.storage.repositories.models import Repository
from apps.task.models import Task

BASE = "/api/v1/agent-integration/wizard/"


class WizardDeletionTests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="deletion-test", name="Deletion test")
        self.other = Organization.objects.create(key="deletion-foreign", name="Other organization")
        self.user = get_user_model().objects.create_user(username="deletion-test@example.test")
        self.member = Membership.objects.create(organization=self.org, user=self.user, role=Membership.Role.OWNER)
        self._authenticate()

    def _authenticate(self):
        token = "hfl_api_" + uuid4().hex + uuid4().hex
        IntegrationApiKey.objects.create(organization=self.org, user=self.user, name="Deletion test",
                                         key_digest=hashlib.sha256(token.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _get(self, path, **kwargs):
        return self.client.get(BASE + path, secure=True, **kwargs)

    def _create(self, operation, ids, *, force=False):
        return self.client.post(BASE + "drafts/", {"request_id": str(uuid4()), "kind": "deletion", "selection": {
            "deletion_operation": operation, "target_ids": [str(pk) for pk in ids], "force": force,
        }}, format="json", secure=True)

    def _draft(self, operation, ids, *, force=False):
        response = self._create(operation, ids, force=force)
        self.assertEqual(response.status_code, 200, response.data)
        return f'drafts/{response.json()["data"]["id"]}/'

    def _review(self, path):
        response = self._get(path + "checklist/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()["data"]

    def _submit(self, path, review, **overrides):
        return self.client.post(BASE + path + "submit/", {
            "version": review["checklist"]["version"], "confirmation_token": review.get("confirmation_token", "invalid"),
            "confirmed": "execute_deletion", **overrides,
        }, format="json", secure=True)

    def test_checklist_and_invalid_confirmation_do_not_delete(self):
        rule = BackupPolicy.objects.create(organization_id=self.org.pk, name="Nightly")
        path = self._draft("delete_backup_policy", [rule.pk])
        review = self._review(path)
        self.assertEqual(review["checklist"]["display"]["targets"][0]["id"], str(rule.pk))
        self.assertEqual(self._submit(path, review, confirmation_token="invalid").status_code, 409)
        self.assertTrue(BackupPolicy.objects.filter(pk=rule.pk).exists())
        self.assertFalse(Task.objects.exists())
        accepted = self._submit(path, review)
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertFalse(BackupPolicy.objects.filter(pk=rule.pk).exists())
        self.assertEqual(accepted.json()["data"]["state"], "completed")
        self.assertEqual(self._submit(path, review).json(), accepted.json())
        self.assertEqual(self._get(path).json()["data"]["execution"], accepted.json()["data"])
        self.assertTrue(AuditLog.objects.exists())

    def test_foreign_ids_do_not_leak_or_get_confirmed(self):
        rule = BackupPolicy.objects.create(organization_id=self.other.pk, name="Foreign")
        self.assertFalse(self._get("deletion-candidates/", data={"operation": "delete_backup_policy"}).json()["data"]["items"])
        path = self._draft("delete_backup_policy", [rule.pk])
        response = self._get(path + "checklist/")
        self.assertEqual(response.status_code, 404, response.data)
        self.assertNotIn("Foreign", str(response.data))
        self.assertTrue(BackupPolicy.objects.filter(pk=rule.pk).exists())

    def test_token_binds_draft_identity_and_resource_impact(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Ignored")
        path = self._draft("delete_file_filter", [rule.pk])
        review = self._review(path)
        other = self._draft("delete_file_filter", [rule.pk])
        self.assertEqual(self._submit(other, review).status_code, 409)
        self._authenticate()
        self.assertEqual(self._submit(path, review).status_code, 404)
        self.assertTrue(FileFilterRule.objects.filter(pk=rule.pk).exists())

    def _referenced(self, **fields):
        repo = Repository.objects.create(organization_id=self.org.pk, name="Reference destination", repo_type="s3",
                                         status=Repository.Status.CREATED, config={"endpoint": "example.test"})
        return BackupConfig.objects.create(organization_id=self.org.pk, name="Reference configuration", repository_id=repo.pk,
                                           source_type="agent", source_ref_id=77, **fields)

    def test_filter_referenced_after_review_needs_new_checklist(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Ignored")
        path = self._draft("delete_file_filter", [rule.pk])
        review = self._review(path)
        self._referenced(file_filter_rule_id=rule.pk)
        self.assertEqual(self._submit(path, review).status_code, 409)
        blocked = self._review(path)
        self.assertNotIn("confirmation_token", blocked)
        self.assertEqual(blocked["checklist"]["display"]["targets"][0]["blockers"], ["rule_in_use"])
        self.assertTrue(FileFilterRule.objects.filter(pk=rule.pk).exists())

    def test_policy_batch_preserves_referenced_rule_and_identifies_results(self):
        free = BackupPolicy.objects.create(organization_id=self.org.pk, name="Free")
        used = BackupPolicy.objects.create(organization_id=self.org.pk, name="Used")
        self._referenced(backup_policy_id=used.pk)
        path = self._draft("delete_backup_policy", [free.pk, used.pk])
        review = self._review(path)
        response = self._submit(path, review)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["state"], "partial")
        self.assertTrue(BackupPolicy.objects.filter(pk=used.pk).exists())
        self.assertFalse(BackupPolicy.objects.filter(pk=free.pk).exists())

    def test_cancelled_or_unsupported_mode_never_submits(self):
        rule = BackupPolicy.objects.create(organization_id=self.org.pk, name="Nightly")
        self.assertEqual(self._create("delete_backup_policy", [rule.pk], force=True).status_code, 400)
        path = self._draft("delete_backup_policy", [rule.pk])
        review = self._review(path)
        self.assertEqual(self.client.delete(BASE + path, secure=True).status_code, 204)
        self.assertEqual(self._submit(path, review).status_code, 409)
        self.assertTrue(BackupPolicy.objects.filter(pk=rule.pk).exists())

    def test_proxy_blocked_by_binding_without_a_token(self):
        proxy = Node.objects.create(organization=self.org, name="Bound", role=Node.Role.PROXY)
        Repository.objects.create(organization_id=self.org.pk, name="Proxy destination", repo_type="nas",
                                  bind_node_type=Repository.BindNodeType.PROXY, bind_node_id=proxy.pk)
        path = self._draft("remove_proxy", [proxy.pk], force=True)
        with patch("apps.node.services.internal.node_lifecycle.uninstall_readiness_error", return_value=None):
            review = self._review(path)
        self.assertNotIn("confirmation_token", review)
        self.assertIn("proxy_has_bindings", review["checklist"]["display"]["targets"][0]["blockers"])

    def test_repository_preview_reports_registered_scope_without_dispatch(self):
        repo = Repository.objects.create(organization_id=self.org.pk, name="Empty", repo_type="s3", status=Repository.Status.CREATED)
        path = self._draft("delete_repository", [repo.pk])
        with patch.object(wizard_deletion, "_execute") as execute:
            review = self._review(path)
        execute.assert_not_called()
        self.assertEqual(review["checklist"]["display"]["targets"][0]["id"], str(repo.pk))
        self.assertFalse(repo.execution_targets.exists())
        self.assertFalse(Task.objects.exists())

    def test_snapshot_returns_durable_task_and_residue_without_another_enqueue(self):
        from apps.protection.models import BackupSourceSnapshot

        config = self._referenced()
        Repository.objects.filter(pk=config.repository_id).update(
            repo_type=Repository.Type.NAS, status=Repository.Status.CREATED, health=Repository.Health.ONLINE,
        )
        snapshot = BackupSourceSnapshot.objects.create(
            organization_id=self.org.pk, source_type="agent", source_ref_id=config.source_ref_id,
            backup_config_id=config.pk, repository_id=config.repository_id, task_id=1,
            snapshot_uid="snapshot-test", status=BackupSourceSnapshot.Status.FAILED,
        )
        path = self._draft("delete_snapshot", [snapshot.pk])
        review = self._review(path)
        self.assertFalse(Task.objects.exists())
        with self.captureOnCommitCallbacks(execute=False):
            response = self._submit(path, review)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]["results"][0]
        self.assertEqual(result["state"], "submitted", result)
        task = Task.objects.get(task_uuid=result["task_uuid"])
        self.assertEqual(task.task_type, Task.Type.SNAPSHOT_DELETE)
        task.status = Task.Status.SUCCESS
        task.result_payload = {"cleanup_complete": False, "retained_resources": ["private-resource"]}
        task.save(update_fields=["status", "result_payload"])
        execution = self._submit(path, review).json()["data"]
        self.assertEqual(execution["state"], "completed_with_residue")
        self.assertNotIn("private-resource", str(execution))
        self.assertEqual(Task.objects.filter(task_type=Task.Type.SNAPSHOT_DELETE).count(), 1)

    def test_deregister_agent_and_nas_use_typed_source_ids(self):
        from apps.source.models import SourceResource

        agent = Node.objects.create(organization=self.org, name="Unconfigured Agent", role=Node.Role.AGENT)
        nas = SourceResource.objects.create(organization=self.org, name="Unconfigured NAS", resource_type="nas")
        for operation, row in (("deregister_agent", agent), ("deregister_nas", nas)):
            with self.subTest(operation=operation):
                path = self._draft(operation, [row.pk], force=True)
                review = self._review(path)
                self.assertEqual(review["checklist"]["display"]["targets"][0]["name"], row.name)
                self.assertIn("confirmation_token", review)
                response = self._submit(path, review)
                self.assertEqual(response.status_code, 200, response.data)
                result = response.json()["data"]["results"][0]
                self.assertEqual(result["state"], "submitted", result)
                self.assertTrue(Task.objects.filter(task_uuid=result["task_uuid"], task_type=Task.Type.SOURCE_UNREGISTER).exists())

    def test_reset_and_discard_are_separate_from_source_deregistration(self):
        agent = Node.objects.create(organization=self.org, name="Configured Agent", role=Node.Role.AGENT)
        config = self._referenced()
        config.source_ref_id = agent.pk
        config.save(update_fields=["source_ref_id"])
        path = self._draft("reset_agent_backup", [agent.pk])
        response = self._submit(path, self._review(path))
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]["results"][0]
        self.assertEqual(result["state"], "submitted", result)
        self.assertTrue(Task.objects.filter(task_uuid=result["task_uuid"], task_type=Task.Type.BACKUP_CONFIG_RESET).exists())
        self.assertTrue(Node.objects.filter(pk=agent.pk, is_deleted=False).exists())

        other = self._referenced()
        other.status = BackupConfig.Status.PROVISION_FAILED
        other.save(update_fields=["status"])
        path = self._draft("discard_failed_configuration", [other.pk])
        self.assertEqual(self._submit(path, self._review(path)).json()["data"]["state"], "completed")
        self.assertFalse(BackupConfig.objects.filter(pk=other.pk).exists())

    def test_operational_rules_use_console_delete_actions(self):
        from apps.alert.models import AlertPolicy
        from apps.notification.models import NotificationChannel

        channel = NotificationChannel.objects.create(organization=self.org, name="Test channel", channel_type="webhook")
        rule = AlertPolicy.objects.create(organization=self.org, name="Test alerts", notification_channel_ids=[channel.pk])
        path = self._draft("delete_notification_channel", [channel.pk])
        review = self._review(path)
        self.assertEqual(review["checklist"]["display"]["targets"][0]["impact"]["visible_referencing_alert_rules"], 1)
        self.assertEqual(self._submit(path, review).json()["data"]["state"], "completed")
        self.assertTrue(AlertPolicy.objects.filter(pk=rule.pk).exists())
        path = self._draft("delete_alert_policy", [rule.pk])
        self.assertEqual(self._submit(path, self._review(path)).json()["data"]["state"], "completed")
        self.assertFalse(AlertPolicy.objects.filter(pk=rule.pk).exists())

    def test_read_only_account_cannot_confirm_deletion(self):
        from apps.agent_integration.tests.permission_helpers import make_reader

        rule = BackupPolicy.objects.create(organization_id=self.org.pk, name="Read only candidate")
        path = self._draft("delete_backup_policy", [rule.pk])
        review = self._review(path)
        make_reader(self.user, self.org)
        self.assertIn(self._submit(path, review).status_code, {403, 404})
        self.assertTrue(BackupPolicy.objects.filter(pk=rule.pk).exists())

    def test_final_restore_mapping_removal_disables_the_plan_but_preserves_config(self):
        from apps.restore.models import RestorePlan

        agent = Node.objects.create(organization=self.org, name="Plan source", role=Node.Role.AGENT)
        config = self._referenced()
        config.source_ref_id = agent.pk
        config.recovery_plan_enabled = True
        config.save(update_fields=["source_ref_id", "recovery_plan_enabled"])
        mapping = RestorePlan.objects.create(organization_id=self.org.pk, backup_config_id=config.pk,
            source_type="agent", source_ref_id=config.source_ref_id, target_type="agent", target_ref_id=19,
            source_path="/source", restore_dir="/destination")
        path = self._draft("delete_restore_plan", [mapping.pk])
        review = self._review(path)
        self.assertTrue(review["checklist"]["display"]["targets"][0]["impact"]["disables_configuration_recovery_plan"])
        response = self._submit(path, review)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["state"], "completed")
        config.refresh_from_db()
        self.assertFalse(config.recovery_plan_enabled)
        self.assertFalse(RestorePlan.objects.filter(pk=mapping.pk).exists())

    def test_repository_cleanup_submits_one_existing_domain_task(self):
        from apps.storage.services.internal.repository_location import (
            mark_repository_location_owned, mark_repository_location_ownership_verified, reserve_repository_location,
        )

        repo = Repository.objects.create(organization_id=self.org.pk, name="Deletion fixture", repo_type="s3",
            status=Repository.Status.CREATED, health=Repository.Health.ONLINE,
            s3_platform=Repository.S3Platform.AWS, s3_bucket="test-plugin-cleanup-bucket", config={"prefix": "test/plugin"})
        reserve_repository_location(repo)
        mark_repository_location_owned(repo)
        mark_repository_location_ownership_verified(repo)
        path = self._draft("delete_repository", [repo.pk])
        review = self._review(path)
        self.assertIn("confirmation_token", review, review)
        self.assertFalse(repo.execution_targets.exists())
        self.assertFalse(Task.objects.exists())
        response = self._submit(path, review)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]["results"][0]
        self.assertEqual(result["state"], "submitted", result)
        self.assertTrue(Task.objects.filter(task_uuid=result["task_uuid"], task_type=Task.Type.REPOSITORY_OPERATION).exists())
        replay = self._submit(path, review)
        self.assertEqual(replay.json()["data"]["results"][0]["task_uuid"], result["task_uuid"])
        self.assertEqual(Task.objects.filter(task_type=Task.Type.REPOSITORY_OPERATION).count(), 1)

    def test_force_removal_of_offline_proxy_reports_leftover_installation(self):
        proxy = Node.objects.create(organization=self.org, name="Offline proxy", role=Node.Role.PROXY)
        path = self._draft("remove_proxy", [proxy.pk], force=True)
        with patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False):
            review = self._review(path)
            self.assertIn("confirmation_token", review, review)
            response = self._submit(path, review)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["state"], "completed_with_residue")
        self.assertFalse(Node.objects.filter(pk=proxy.pk, is_deleted=False).exists())


    def test_source_tag_deletion_preserves_the_tagged_source(self):
        from apps.source.models import SourceTag, SourceTagAssignment

        node = Node.objects.create(organization=self.org, name="Tagged Agent", role=Node.Role.AGENT)
        tag = SourceTag.objects.create(organization=self.org, name="Nightly sources")
        SourceTagAssignment.objects.create(organization=self.org, tag=tag, source_kind="agent", ref_id=node.pk)
        path = self._draft("delete_source_tag", [tag.pk])
        review = self._review(path)
        self.assertEqual(review["checklist"]["display"]["targets"][0]["impact"]["tag_assignments"], 1)
        self.assertEqual(self._submit(path, review).json()["data"]["state"], "completed")
        self.assertFalse(SourceTag.objects.filter(pk=tag.pk).exists())
        self.assertTrue(Node.objects.filter(pk=node.pk, is_deleted=False).exists())


class ConcurrentDeletionTests(APITransactionTestCase):
    def test_parallel_writes_share_one_receipt(self):
        org = Organization.objects.create(key="deletion-concurrent", name="Concurrent deletion test")
        user = get_user_model().objects.create_user(username="delete-concurrent@example.test")
        Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
        token = "hfl_api_" + uuid4().hex + uuid4().hex
        IntegrationApiKey.objects.create(organization=org, user=user, name="Concurrent deletion test",
                                         key_digest=hashlib.sha256(token.encode()).hexdigest())
        policy = BackupPolicy.objects.create(organization_id=org.pk, name="Concurrent policy")
        credentials = {"HTTP_AUTHORIZATION": "Bearer " + token}
        draft = self.client.post(BASE + "drafts/", {"request_id": str(uuid4()), "kind": "deletion", "selection": {
            "deletion_operation": "delete_backup_policy", "target_ids": [str(policy.pk)], "force": False,
        }}, secure=True, format="json", **credentials)
        self.assertEqual(draft.status_code, 200, draft.data)
        path = BASE + f'drafts/{draft.json()["data"]["id"]}/'
        review = self.client.get(path + "checklist/", secure=True, **credentials).json()["data"]
        data = {"version": 1, "confirmed": "execute_deletion", "confirmation_token": review["confirmation_token"]}
        barrier = Barrier(2, timeout=5)

        def submit():
            try:
                barrier.wait()
                response = APIClient().post(path + "submit/", data, secure=True, format="json", **credentials)
                return response.status_code, response.json()["data"]
            finally:
                connections.close_all()

        with patch.object(wizard_deletion, "_execute", wraps=wizard_deletion._execute) as execute:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = [pool.submit(submit), pool.submit(submit)]
                first, second = [future.result(timeout=15) for future in pending]
        self.assertEqual(first[0], 200, first[1])
        self.assertEqual(first, second)
        execute.assert_called_once()
        self.assertFalse(BackupPolicy.objects.filter(pk=policy.pk).exists())
