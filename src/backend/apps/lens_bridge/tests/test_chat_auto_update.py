"""Regression coverage for Chat snapshot discovery and shared Gateway admission."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from apps.iam.models import Membership, Organization
from apps.iam.profile_models import Profile
from apps.iam.services.registration_service import provision_registered_user_tenant
from apps.lens_bridge.models import (
    LensGatewayChatUpdateSlot,
    LensGatewayLink,
    LensKnowledgeSource,
    LensSessionLink,
    LensWorkspaceBinding,
)
from apps.lens_bridge.services import (
    chat_auto_update,
    chat_data_update,
    gateway_chat_queue,
    ingest_policy,
    knowledge_source_teardown,
    managed_datasource,
    sl_client,
    snapshot_scope_tasks,
)
from apps.lens_bridge.tasks.chat_data_update import (
    discover_chat_auto_updates_task,
    reconcile_chat_data_updates_task,
)
from apps.node.models import Node, NodeTask
from apps.protection.models import BackupSourceSnapshot, BackupSourceSnapshotDirectory, SnapshotUsageLease
from apps.storage.repositories.models import Repository
from common.errors import AppError


def platform_gateway() -> LensGatewayLink:
    gateway = Node.objects.create(
        name="auto-update-gateway", scope=Node.Scope.PLATFORM, role=Node.Role.GATEWAY,
        status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
        metadata={"inventory": {"capabilities": ["chat_workspace_reconcile_v1"]}},
    )
    return LensGatewayLink.objects.create(
        gateway=gateway, scope=LensGatewayLink.GatewayScope.PLATFORM,
        origin=LensGatewayLink.Origin.PLATFORM, workspace_root="/workspace/platform/data",
        chat_prepare_concurrency=1,
    )


class ChatAutoUpdateTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.user = get_user_model().objects.create_user(username="auto-update-owner")
        self.org, _ = provision_registered_user_tenant(self.user)
        self.gateway_link = platform_gateway()
        self.source = Node.objects.create(
            name="auto-update-source", organization=self.org, role=Node.Role.AGENT,
        )
        self.repository = Repository.objects.create(
            organization_id=self.org.pk, name="auto-update-repository",
            repo_type=Repository.Type.S3, status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
        )
        self.initial = self.snapshot(-1)
        self.target = self.snapshot(0)
        self.ks = self.workspace()
        self.chat = self.chat_for(self.ks)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def snapshot(self, seconds, *, status="available", source_id=None, path="/data"):
        uid = uuid.uuid4().hex
        row = BackupSourceSnapshot.objects.create(
            organization_id=self.org.pk, snapshot_uid=uid, idempotency_key=uid,
            source_type="agent", source_ref_id=source_id or self.source.pk,
            backup_config_id=1, repository_id=self.repository.pk, task_id=1,
            status=status, finished_at=self.now + timedelta(seconds=seconds),
        )
        BackupSourceSnapshotDirectory.objects.create(
            organization_id=self.org.pk, source_snapshot=row, backup_config_id=1,
            backup_config_dir_id=1, source_path=path, repository_id=self.repository.pk,
            status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
        )
        return row

    def workspace(self):
        relative_path = f"tenants/{self.org.pk}/knowledge-sources/{uuid.uuid4().hex}"
        ks = LensKnowledgeSource.objects.create(
            organization=self.org, gateway_link=self.gateway_link, gateway=self.gateway_link.gateway,
            name="Chat data", status="ready", linked_version_mode="pinned",
            backup_source_snapshot_id=self.initial.pk, pinned_snapshot_id=self.initial.pk,
            sl_assistant_uuid=uuid.uuid4(), sl_datasource_uuid=uuid.uuid4(), source_path="/data",
            source_scopes_json=[{"source_path": "/data"}], ingest_policy_json={"document": True},
            workspace_path_on_lensnode=f"/workspace/platform/data/{relative_path}",
        )
        LensWorkspaceBinding.objects.create(
            organization=self.org, knowledge_source=ks, gateway_link=self.gateway_link,
            execution_node_id=self.gateway_link.gateway_id, workspace_root="/workspace/platform/data",
            relative_path=relative_path, workspace_kind="managed_restore", state="ready", identity_status="ready",
        )
        return ks

    def chat_for(self, ks):
        return LensSessionLink.objects.create(
            organization=self.org, hfl_user=self.user, gateway_link=self.gateway_link,
            knowledge_source=ks, backup_source_snapshot_id=self.initial.pk, backup_config_id=1,
            sl_session_uuid=uuid.uuid4(), lifecycle_status="ready",
        )

    def enable(self, ks=None):
        LensKnowledgeSource.objects.filter(pk=(ks or self.ks).pk).update(
            chat_auto_update_enabled=True, chat_auto_update_due_at=timezone.now(),
        )

    def claim(self, ks=None):
        return chat_data_update._claim_update(
            organization_id=self.org.pk, knowledge_source_id=(ks or self.ks).pk,
        )

    def run_update(self):
        return chat_data_update.run_chat_data_update(
            organization_id=self.org.pk, knowledge_source_id=self.ks.pk,
        )

    def make_update_due(self):
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_next_poll_at=None)

    def schedule_conversion(self):
        self.enable()
        discover_chat_auto_updates_task()
        token = self.claim()
        self.ks.refresh_from_db()
        scopes = self.ks.sync_state_json["chat_data_update"]["scopes"]
        chat_data_update._finish_update_step(
            self.ks.pk, token, status="running", phase="convert",
            progress={"scopes": [{**scope, "size_bytes": 10, "file_count": 1} for scope in scopes]},
        )
        self.ks.refresh_from_db()
        state = self.ks.sync_state_json
        policy = ingest_policy.normalize_ingest_policy(self.ks.ingest_policy_json)
        state["conversion"] = {
            "task_id": "old-conversion",
            "status": "PENDING",
            "policy_fingerprint": managed_datasource.conversion_policy_fingerprint(
                ingest_policy.conversion_payload_for_sl(policy),
            ),
        }
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        return state

    def test_read_is_nonmutating_and_setting_is_shared(self):
        sibling = self.chat_for(self.ks)
        url = reverse("lens-copilot-session-data-update-settings", args=[self.chat.pk])
        response = self.client.get(url, HTTP_X_ORG_KEY=self.org.key)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        info = payload.get("data", payload)
        self.assertTrue(info["newer_snapshot_available"])
        self.assertFalse(info["auto_update_enabled"])
        self.assertEqual(info["shared_chat_count"], 2)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())

        with self.captureOnCommitCallbacks() as callbacks:
            result = self.client.patch(
                url, {"auto_update_enabled": True}, format="json", HTTP_X_ORG_KEY=self.org.key,
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(callbacks), 1)
        self.assertTrue(chat_auto_update.freshness(LensSessionLink.objects.get(pk=sibling.pk))["auto_update_enabled"])

    def test_another_users_chat_cannot_be_read_or_configured(self):
        other = get_user_model().objects.create_user(username="auto-update-other-owner")
        other_chat = self.chat_for(self.ks)
        other_chat.hfl_user = other
        other_chat.save(update_fields=["hfl_user"])
        url = reverse("lens-copilot-session-data-update-settings", args=[other_chat.pk])
        self.assertEqual(self.client.get(url, HTTP_X_ORG_KEY=self.org.key).status_code, 404)
        self.assertEqual(self.client.patch(
            url, {"auto_update_enabled": True}, format="json", HTTP_X_ORG_KEY=self.org.key,
        ).status_code, 404)

    def test_background_picks_latest_complete_newer_same_source_once(self):
        self.chat_for(self.ks)
        self.snapshot(-10)
        self.snapshot(10, status="partial")
        self.snapshot(20, source_id=self.source.pk + 1000)
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 1)
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        self.ks.refresh_from_db()
        update = self.ks.sync_state_json["chat_data_update"]
        self.assertEqual(update["status"], "pending")
        self.assertEqual(update["target_snapshot_id"], self.target.pk)
        self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
        self.assertEqual(LensGatewayChatUpdateSlot.objects.count(), 1)

    def test_creation_then_manual_work_have_priority_and_waiting_auto_reselects(self):
        provisioning = self.chat_for(self.workspace())
        provisioning.lifecycle_status = "provisioning"
        provisioning.save(update_fields=["lifecycle_status"])
        self.snapshot(5, path="/unrelated")
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        self.assertFalse(SnapshotUsageLease.objects.exists())
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.chat_auto_update_error, "")
        self.assertTrue(gateway_chat_queue.try_acquire_chat_prepare_slot(
            session_link_id=provisioning.pk, expected_generation=provisioning.provision_generation,
        ).acquired)
        gateway_chat_queue.release_chat_prepare_slot(
            session_link_id=provisioning.pk, expected_generation=provisioning.provision_generation,
        )
        provisioning.lifecycle_status = "ready"
        provisioning.save(update_fields=["lifecycle_status"])
        chat_data_update.prepare_chat_data_update(chat=provisioning, snapshot_id=self.target.pk)
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        token = self.claim(provisioning.knowledge_source)
        self.assertIsNotNone(token)
        chat_data_update._finish_update_step(
            provisioning.knowledge_source_id, token, status="failed", phase="validate",
        )
        newest = self.snapshot(20)
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 1)
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["chat_data_update"]["target_snapshot_id"], newest.pk)

    def test_disable_cancels_unclaimed_automatic_work_and_releases_target(self):
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 1)
        chat_auto_update.configure(self.chat, enabled=False)
        self.assertIsNone(self.claim())
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
        self.assertFalse(SnapshotUsageLease.objects.exists())

    def test_disable_does_not_interrupt_running_update_and_completion_releases_slot(self):
        self.enable()
        discover_chat_auto_updates_task()
        token = self.claim()
        chat_auto_update.configure(self.chat, enabled=False)
        self.assertTrue(LensGatewayChatUpdateSlot.objects.exists())
        self.ks.refresh_from_db()
        scopes = self.ks.sync_state_json["chat_data_update"]["scopes"]
        chat_data_update._finish_update_step(
            self.ks.pk, token, status="complete", phase="complete", apply_snapshot=True,
            progress={
                "scopes": [{**scope, "size_bytes": 10, "file_count": 1} for scope in scopes],
            },
        )
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.pinned_snapshot_id, self.target.pk)
        self.assertIsNone(self.ks.chat_auto_update_due_at)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
        self.assertFalse(SnapshotUsageLease.objects.exists())

    def test_creation_waits_for_admitted_update_without_stealing_its_slot(self):
        self.enable()
        discover_chat_auto_updates_task()
        creating = self.chat_for(self.workspace())
        creating.lifecycle_status = "provisioning"
        creating.save(update_fields=["lifecycle_status"])
        self.assertFalse(gateway_chat_queue.try_acquire_chat_prepare_slot(
            session_link_id=creating.pk, expected_generation=creating.provision_generation,
        ).acquired)
        token = self.claim()
        self.assertIsNotNone(token)
        chat_data_update._finish_update_step(self.ks.pk, token, status="failed", phase="validate")
        self.assertTrue(gateway_chat_queue.try_acquire_chat_prepare_slot(
            session_link_id=creating.pk, expected_generation=creating.provision_generation,
        ).acquired)

    def test_missing_paths_pause_without_acquiring_a_slot(self):
        self.snapshot(20, path="/unrelated")
        self.enable()
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        self.ks.refresh_from_db()
        self.assertIn("absent", self.ks.chat_auto_update_error)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
        self.assertEqual(discover_chat_auto_updates_task()["checked"], 0)

    def test_transport_retry_is_bounded_and_keeps_same_target(self):
        self.enable()
        discover_chat_auto_updates_task()
        with patch.object(chat_data_update, "_validate_target_scopes", side_effect=sl_client.LensBridgeUnavailable):
            for index in range(chat_data_update.MAX_AUTO_RETRIES + 1):
                result = chat_data_update.run_chat_data_update(
                    organization_id=self.org.pk, knowledge_source_id=self.ks.pk,
                )
                self.assertEqual(
                    result["status"], "waiting" if index < chat_data_update.MAX_AUTO_RETRIES else "failed",
                )
                LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_next_poll_at=None)
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["chat_data_update"]["target_snapshot_id"], self.target.pk)
        self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
        self.assertTrue(SnapshotUsageLease.objects.filter(snapshot_id=self.target.pk).exists())

    def test_pending_update_cannot_run_after_owner_is_disabled(self):
        self.enable()
        discover_chat_auto_updates_task()
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        with patch.object(chat_data_update, "_validate_target_scopes") as validate:
            result = chat_data_update.run_chat_data_update(
                organization_id=self.org.pk, knowledge_source_id=self.ks.pk,
            )
        self.assertEqual(result["status"], "failed")
        self.assertIn("no longer authorize", result["error"])
        validate.assert_not_called()
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())

    def test_revoked_org_membership_prevents_automatic_admission_and_snapshot_pin(self):
        self.enable()
        Membership.objects.filter(user=self.user, organization=self.org).update(is_active=False)
        self.assertEqual(discover_chat_auto_updates_task()["accepted"], 0)
        self.ks.refresh_from_db()
        self.assertIn("no longer authorize", self.ks.chat_auto_update_error)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
        self.assertFalse(SnapshotUsageLease.objects.exists())

    def test_disabled_organization_prevents_pending_update_from_dispatching(self):
        self.enable()
        discover_chat_auto_updates_task()
        Organization.objects.filter(pk=self.org.pk).update(is_active=False)
        with patch.object(chat_data_update, "_validate_target_scopes") as validate:
            self.assertEqual(self.run_update()["status"], "failed")
        validate.assert_not_called()
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())

    def test_membership_is_checked_again_before_first_restore_dispatch(self):
        self.enable()
        discover_chat_auto_updates_task()
        token = self.claim()
        chat_data_update._finish_update_step(self.ks.pk, token, status="running", phase="restore")
        Membership.objects.filter(user=self.user, organization=self.org).update(is_active=False)
        with patch.object(chat_data_update.knowledge_source_sync, "_run_phase_restore_snapshot") as restore:
            self.assertIn("no longer authorize", self.run_update()["error"])
        restore.assert_not_called()

    def test_trusted_installation_admin_does_not_need_membership_in_active_tenant(self):
        Membership.objects.filter(user=self.user, organization=self.org).update(is_active=False)
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        params = {
            "organization": self.org, "user": self.user,
            "snapshot_id": self.target.pk, "gateway_link_id": self.gateway_link.pk,
        }
        with self.assertRaises(PermissionDenied):
            chat_auto_update.assert_background_update_access(**params)
        Profile.objects.update_or_create(
            user=self.user, defaults={"is_installation_admin": True},
        )
        chat_auto_update.assert_background_update_access(**params)

    def test_scope_timeout_rotates_only_the_scope_correlation_and_retries_same_snapshot(self):
        self.enable()
        discover_chat_auto_updates_task()
        timeout = SimpleNamespace(id=uuid.uuid4(), status=NodeTask.Status.TIMEOUT)
        missing = SimpleNamespace(
            id=uuid.uuid4(), status=NodeTask.Status.FAILED,
            result={"error_code": "INSIGHT_SNAPSHOT_PATH_NOT_FOUND"},
        )
        with (
            patch.object(snapshot_scope_tasks, "scope_task_for_correlation", return_value=None),
            patch.object(snapshot_scope_tasks, "dispatch_scope_resolution", side_effect=[timeout, missing]) as dispatch,
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
            self.make_update_due()
            failure = self.run_update()
        self.assertEqual(failure["status"], "failed")
        self.assertIn("no longer available", failure["error"])
        first, second = [call.kwargs for call in dispatch.call_args_list]
        self.assertEqual(first["backup_source_snapshot_id"], self.target.pk)
        self.assertEqual(second["backup_source_snapshot_id"], self.target.pk)
        self.assertNotEqual(first["correlation_id"], second["correlation_id"])
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["chat_data_update"]["auto_retry_count"], 1)
        self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)

    def test_retryable_gateway_outage_does_not_rotate_an_uncertain_dispatch(self):
        self.enable()
        discover_chat_auto_updates_task()
        unavailable = AppError(
            code="INSIGHT.DATA_GATEWAY_UNAVAILABLE", status=503, retryable=True,
            title="The selected Data Gateway is temporarily unavailable.",
        )
        with (
            patch.object(snapshot_scope_tasks, "scope_task_for_correlation", return_value=None),
            patch.object(snapshot_scope_tasks, "dispatch_scope_resolution", side_effect=unavailable) as dispatch,
        ):
            for attempt in range(chat_data_update.MAX_AUTO_RETRIES):
                self.assertEqual(self.run_update()["status"], "waiting", attempt)
                self.make_update_due()
            self.assertEqual(self.run_update()["error"], unavailable.title)
        self.assertEqual(len({call.kwargs["correlation_id"] for call in dispatch.call_args_list}), 1)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())

    def test_unaccounted_conversion_stops_foreground_polling_but_keeps_gateway_reserved(self):
        state = self.schedule_conversion()
        state["conversion"]["lookup_first_missing_at"] = (
            timezone.now() - timedelta(seconds=managed_datasource.CONVERSION_RECONCILIATION_ATTENTION_SECONDS + 1)
        ).isoformat()
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        with (
            patch.object(sl_client, "get_task_by_id", return_value=None) as poll,
            patch.object(sl_client, "list_managed_datasource_conversion_tasks", return_value=[]),
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
        ):
            self.assertEqual(self.run_update()["status"], "failed")
            with self.assertRaisesMessage(ValidationError, "status is unresolved"):
                chat_data_update.prepare_chat_data_update(chat=self.chat, snapshot_id=self.target.pk)
            self.assertEqual(reconcile_chat_data_updates_task()["queued"], 0)
            poll.return_value = {"task_id": "old-conversion", "status": "REVOKED"}
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
        self.assertTrue(SnapshotUsageLease.objects.filter(snapshot_id=self.target.pk).exists())
        self.ks.refresh_from_db()
        self.assertTrue(self.ks.sync_state_json["chat_data_update"]["conversion_stop_pending"])

    def test_transport_exhaustion_recovers_after_remote_success_without_rerunning_conversion(self):
        self.schedule_conversion()
        with patch.object(sl_client, "get_task_by_id", side_effect=sl_client.LensBridgeUnavailable):
            for _ in range(chat_data_update.MAX_AUTO_RETRIES):
                self.assertEqual(self.run_update()["status"], "waiting")
                self.make_update_due()
            self.assertEqual(self.run_update()["status"], "failed")
        self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
        confirmed = {
            "task_id": "old-conversion", "status": "SUCCESS",
            "result": {"conversion_summary": {"failed": 0, "success": 1, "total": 1}},
        }
        with (
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
            patch.object(sl_client, "get_task_by_id", return_value=confirmed),
            patch.object(sl_client, "start_managed_datasource_conversion") as start,
        ):
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())
            self.ks.refresh_from_db()
            self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
            self.assertNotIn("conversion_stop_pending", self.ks.sync_state_json["chat_data_update"])
            retry = chat_data_update.prepare_chat_data_update(chat=self.chat, snapshot_id=self.target.pk)
            self.assertEqual(retry["status"], "pending")
            self.assertEqual(self.run_update()["status"], "complete")
        start.assert_not_called()
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.pinned_snapshot_id, self.target.pk)

    def test_retry_after_confirmed_remote_failure_can_start_conversion_again(self):
        self.schedule_conversion()
        token = self.claim()
        chat_data_update._finish_update_step(
            self.ks.pk, token, status="failed", progress={"conversion_stop_pending": True},
        )
        acknowledged = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {"stop_confirmation_source": "queued_before_dispatch"},
        }
        with (
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
            patch.object(sl_client, "get_task_by_id", return_value=acknowledged),
        ):
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        chat_data_update.prepare_chat_data_update(chat=self.chat, snapshot_id=self.target.pk)
        with (
            patch.object(sl_client, "get_task_by_id") as poll,
            patch.object(sl_client, "start_managed_datasource_conversion", return_value={"task_id": "new-conversion"}) as start,
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
        start.assert_called_once()
        poll.assert_not_called()
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], "new-conversion")
        self.assertEqual(self.ks.sync_state_json["chat_data_update"]["target_snapshot_id"], self.target.pk)
        self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_failed_conversion_requests_exact_stop_until_confirmation_arrives(self):
        self.schedule_conversion()
        chat_data_update._finish_update_step(
            self.ks.pk, self.claim(), status="failed",
        )
        remote = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {"stop_confirmation_state": "unconfirmed"},
        }
        with (
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
            patch.object(sl_client, "get_task_by_id", return_value=remote),
            patch.object(
                sl_client, "cancel_managed_datasource_conversion",
                side_effect=[sl_client.LensBridgeUnavailable, True],
            ) as cancel,
        ):
            for _ in range(2):
                self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            cancel.assert_called_once()
            self.assertEqual(cancel.call_args.args, (str(self.ks.sl_datasource_uuid),))
            self.assertEqual(cancel.call_args.kwargs["task_id"], remote["task_id"])
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

            next_attempt = timezone.now() + chat_data_update._UPDATE_STOP_REQUEST_INTERVAL
            with patch.object(chat_data_update.timezone, "now", return_value=next_attempt):
                self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
                self.assertEqual(cancel.call_count, 2)
                # Even a successful cancel request is not executor-stop evidence.
                self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
                remote["metadata"].update(
                    stop_confirmation_state="confirmed",
                    stop_confirmation_task_id=remote["task_id"],
                    stop_confirmation_source="lensnode_absent_fenced",
                    stop_confirmed_at=next_attempt.isoformat(),
                )
                self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            self.assertEqual(cancel.call_count, 2)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_deleting_chat_releases_update_slot_after_quarantine_not_full_purge(self):
        self.schedule_conversion()
        sources = LensKnowledgeSource.all_objects.filter(pk=self.ks.pk)
        safety = {
            "cancel_chat_restore": {"status": "success"},
            "cancel_conversion": {"status": "waiting"},
            "workspace_cleanup_safety": {"workspace_quarantined": True, "purge_complete": False},
        }
        sources.update(
            lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETING,
            teardown_state_json=safety,
        )
        with (
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop") as restore,
            patch.object(managed_datasource, "assess_conversion_stop") as convert,
        ):
            reconcile_chat_data_updates_task()
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
            safety["cancel_conversion"]["status"] = "success"
            sources.update(teardown_state_json=safety)
            reconcile_chat_data_updates_task()
            restore.assert_not_called()
            convert.assert_not_called()
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.lifecycle_status, LensKnowledgeSource.LifecycleStatus.DELETING)
        self.assertTrue(SnapshotUsageLease.objects.filter(snapshot_id=self.target.pk).exists())

    def test_deleting_running_update_requests_exact_stop_before_cleaning_workspace(self):
        self.schedule_conversion()
        LensSessionLink.objects.filter(pk=self.chat.pk).update(
            lifecycle_status=LensSessionLink.LifecycleStatus.DELETING,
            cleanup_intent=LensSessionLink.CleanupIntent.DELETE_SESSION,
        )
        remote = {
            "task_id": "old-conversion",
            "status": "FAILURE",
            "metadata": {"stop_confirmation_state": "unconfirmed"},
        }
        teardown = knowledge_source_teardown
        with (
            patch.object(teardown, "assess_chat_restore_stop", return_value=teardown.ChatRestoreStopAssessment(True)),
            patch.object(sl_client, "get_task_by_id", return_value=remote),
            patch.object(sl_client, "cancel_managed_datasource_conversion", side_effect=lambda *args, **kwargs: bool(kwargs.get("task_id"))) as cancel,
            patch.object(sl_client, "delete_managed_datasource") as delete_datasource,
            patch("apps.lens_bridge.services.assistants._delete_sl_assistant"),
            patch.object(teardown, "cleanup_knowledge_source_workspace") as cleanup,
        ):
            for _ in range(2):
                with self.assertRaisesMessage(
                    teardown.KnowledgeSourceTeardownIncompleteError, "Waiting for LensNode",
                ):
                    teardown.run_knowledge_source_teardown(
                        knowledge_source_id=self.ks.pk, owner_session_link_id=self.chat.pk,
                    )
                self.ks.refresh_from_db()
                self.assertEqual(self.ks.sync_state_json["chat_data_update"]["status"], "running")
                self.assertEqual(self.ks.teardown_state_json["cancel_conversion"]["status"], "waiting")
                self.assertFalse(self.ks.teardown_state_json["blocking"]["retry_exhausted"])
                # Force another teardown cycle without advancing the stop rate limit.
                LensKnowledgeSource.all_objects.filter(pk=self.ks.pk).update(teardown_next_retry_at=None)
            exact_calls = [call for call in cancel.call_args_list if call.kwargs.get("task_id")]
            self.assertEqual(len(exact_calls), 1)
            self.assertEqual(exact_calls[0].args, (str(self.ks.sl_datasource_uuid),))
            self.assertEqual(exact_calls[0].kwargs["task_id"], remote["task_id"])
            delete_datasource.assert_not_called()
            cleanup.assert_not_called()
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

            remote["metadata"].update(
                stop_confirmation_state="confirmed",
                stop_confirmation_task_id=remote["task_id"],
                stop_confirmation_source="lensnode_absent_fenced",
                stop_confirmed_at=timezone.now().isoformat(),
            )
            result = teardown.run_knowledge_source_teardown(
                knowledge_source_id=self.ks.pk, owner_session_link_id=self.chat.pk,
            )
            self.assertEqual(result["status"], "deleted")
            cleanup.assert_called_once()
        reconcile_chat_data_updates_task()
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_unsent_conversion_start_can_retry_without_a_remote_task_lookup(self):
        state = self.schedule_conversion()
        state.pop("conversion")
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        with (
            patch.object(
                sl_client, "start_managed_datasource_conversion",
                side_effect=[sl_client.LensBridgeRequestNotSent(), {"task_id": "new-conversion"}],
            ) as start,
            patch.object(sl_client, "list_managed_datasource_conversion_tasks") as list_tasks,
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            self.assertNotIn("conversion", self.ks.sync_state_json)
            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "waiting")
        list_tasks.assert_not_called()
        self.assertEqual(start.call_count, 2)
        self.assertTrue(all(call.kwargs["track_dispatch"] for call in start.call_args_list))
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], "new-conversion")
        self.assertEqual(self.ks.sync_state_json["chat_data_update"]["target_snapshot_id"], self.target.pk)

    def test_ambiguous_conversion_start_never_sends_a_second_start(self):
        state = self.schedule_conversion()
        state.pop("conversion")
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        with (
            patch.object(sl_client, "start_managed_datasource_conversion", side_effect=sl_client.LensBridgeUnavailable) as start,
            patch.object(sl_client, "list_managed_datasource_conversion_tasks", return_value=[]),
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "waiting")
        start.assert_called_once()
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["conversion"]["status"], "STARTING")
        self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_lost_start_is_recovered_with_the_pinned_runtime_conversion_payload(self):
        state = self.schedule_conversion()
        state.pop("conversion")
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        datasource = str(self.ks.sl_datasource_uuid)
        task = {
            "task_id": "committed-conversion", "status": "SUCCESS",
            "result": {"conversion_summary": {"failed": 0, "success": 1, "total": 1}},
        }

        def source_lens(method, path, **kwargs):
            if method == "POST" and path.endswith("/convert/"):
                # The pinned endpoint stores the conversion JSON, not the
                # operation headers. The response is lost after registration.
                task["metadata"] = {
                    "datasource_uuid": datasource,
                    "conversion": kwargs["json_body"]["conversion"],
                }
                raise sl_client.LensBridgeUnavailable()
            if method == "GET" and path.endswith("/conversion-tasks/"):
                return {"results": [task]}
            if method == "GET" and path.endswith("/by-task-id/committed-conversion/"):
                return task
            self.fail(f"Unexpected SourceLens request: {method} {path}")

        with patch.object(sl_client, "request_json", side_effect=source_lens) as request:
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            intent = self.ks.sync_state_json["conversion"]
            self.assertEqual(
                task["metadata"]["conversion"][sl_client.CONVERSION_OPERATION_POLICY_KEY],
                intent["operation_id"],
            )
            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "complete")
        self.assertEqual([call.args[0] for call in request.call_args_list], ["POST", "GET", "GET"])
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.pinned_snapshot_id, self.target.pk)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_unsent_conversion_exhaustion_does_not_hold_the_slot_as_an_unknown_start(self):
        state = self.schedule_conversion()
        state.pop("conversion")
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        with (
            patch.object(sl_client, "start_managed_datasource_conversion", side_effect=sl_client.LensBridgeRequestNotSent),
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
        ):
            for _ in range(chat_data_update.MAX_AUTO_RETRIES):
                self.assertEqual(self.run_update()["status"], "waiting")
                self.make_update_due()
            self.assertEqual(self.run_update()["status"], "failed")
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_revoked_owner_cannot_resume_an_existing_conversion(self):
        self.schedule_conversion()
        Membership.objects.filter(user=self.user, organization=self.org).update(is_active=False)
        orphan = {"task_id": "old-conversion", "status": "FAILURE"}
        with (
            patch.object(sl_client, "get_task_by_id", return_value=orphan) as poll,
            patch.object(
                sl_client, "get_managed_datasource_conversion_recovery",
                return_value={"orphaned": True, "resumable": True, "resume_source": "checkpoint"},
            ),
            patch.object(sl_client, "resume_managed_datasource_conversion") as resume,
        ):
            self.assertIn("no longer authorize", self.run_update()["error"])
        poll.assert_called_once_with("old-conversion")
        resume.assert_not_called()
        self.ks.refresh_from_db()
        self.assertNotIn("resume_pending", self.ks.sync_state_json["conversion"])

    def test_resume_restart_conflict_releases_the_slot_only_after_parent_stop(self):
        self.schedule_conversion()
        parent = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {"stop_confirmation_state": "unconfirmed"},
        }
        conflict = Mock(status_code=409)
        conflict.json.return_value = {"code": 409, "message": "failed", "data": {
            "task_id": parent["task_id"], "original_task_id": parent["task_id"],
            "status": "FAILURE", "reason": "EXECUTOR_AND_CHECKPOINT_UNAVAILABLE",
            "restart_required": True, "resumed": False,
        }}
        with (
            patch.object(sl_client, "get_task_by_id", return_value=parent),
            patch.object(sl_client, "get_managed_datasource_conversion_recovery", return_value={
                "orphaned": True, "resumable": True, "resume_source": "lensnode_executor",
            }),
            patch.object(sl_client, "_base_url", return_value="http://lens"),
            patch.object(sl_client, "_auth_headers", return_value={}),
            patch.object(sl_client.requests, "request", return_value=conflict) as request,
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
            patch.object(sl_client, "cancel_managed_datasource_conversion") as cancel,
        ):
            self.assertEqual(self.run_update()["status"], "failed")
            self.ks.refresh_from_db()
            self.assertNotIn("resume_pending", self.ks.sync_state_json["conversion"])
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            cancel.assert_called_once()
            self.assertEqual(cancel.call_args.kwargs["task_id"], parent["task_id"])
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
            parent["metadata"].update(
                stop_confirmation_state="confirmed",
                stop_confirmation_task_id=parent["task_id"],
                stop_confirmation_source="lensnode_absent_fenced",
                stop_confirmed_at=self.now.isoformat(),
            )
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        request.assert_called_once()
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_disabled_datasource_clears_resume_marker_and_waits_for_parent_stop(self):
        self.schedule_conversion()
        parent = {
            "task_id": "old-conversion",
            "status": "FAILURE",
            "metadata": {"stop_confirmation_state": "unconfirmed"},
        }
        conflict = Mock(status_code=409)
        conflict.json.return_value = {
            "code": 409,
            "message": "failed",
            "data": {"detail": "DATASOURCE_DISABLED"},
        }
        with (
            patch.object(sl_client, "get_task_by_id", return_value=parent),
            patch.object(
                sl_client,
                "get_managed_datasource_conversion_recovery",
                return_value={
                    "orphaned": True,
                    "resumable": True,
                    "resume_source": "checkpoint",
                },
            ),
            patch.object(sl_client, "_base_url", return_value="http://lens"),
            patch.object(sl_client, "_auth_headers", return_value={}),
            patch.object(sl_client.requests, "request", return_value=conflict),
            patch.object(
                knowledge_source_teardown,
                "assess_chat_restore_stop",
                return_value=SimpleNamespace(confirmed=True),
            ),
            patch.object(sl_client, "cancel_managed_datasource_conversion") as cancel,
        ):
            self.assertEqual(self.run_update()["status"], "failed")
            self.ks.refresh_from_db()
            conversion = self.ks.sync_state_json["conversion"]
            self.assertNotIn("resume_pending", conversion)
            self.assertEqual(conversion["status"], "FAILURE")
            self.assertEqual(conversion["error"], "DATASOURCE_DISABLED")
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            cancel.assert_called_once()
            self.assertEqual(cancel.call_args.kwargs["task_id"], parent["task_id"])
            self.assertTrue(
                LensGatewayChatUpdateSlot.objects.filter(
                    knowledge_source=self.ks
                ).exists()
            )
            parent["metadata"].update(
                stop_confirmation_state="confirmed",
                stop_confirmation_task_id=parent["task_id"],
                stop_confirmation_source="lensnode_absent_fenced",
                stop_confirmed_at=self.now.isoformat(),
            )
            self.assertTrue(
                chat_data_update.reconcile_update_slot(
                    knowledge_source_id=self.ks.pk
                )
            )
        self.assertFalse(
            LensGatewayChatUpdateSlot.objects.filter(
                knowledge_source=self.ks
            ).exists()
        )

    def test_resume_busy_same_task_rechecks_without_adopting_the_failed_parent(self):
        self.schedule_conversion()
        parent = {"task_id": "old-conversion", "status": "FAILURE"}
        with (
            patch.object(sl_client, "get_task_by_id", return_value=parent),
            patch.object(sl_client, "get_managed_datasource_conversion_recovery", return_value={
                "orphaned": True, "resumable": True, "resume_source": "checkpoint",
            }),
            patch.object(sl_client, "resume_managed_datasource_conversion", return_value={
                **parent, "original_task_id": parent["task_id"],
                "reason": "CONVERSION_ALREADY_RUNNING", "resumed": False,
            }) as resume,
        ):
            for _ in range(2):
                self.assertEqual(self.run_update()["status"], "waiting")
                self.ks.refresh_from_db()
                self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], parent["task_id"])
                self.assertNotIn("resume_pending", self.ks.sync_state_json["conversion"])
                self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
                self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
                self.make_update_due()
        self.assertEqual(resume.call_count, 2)

    def test_resume_busy_competing_task_is_only_a_stop_barrier(self):
        self.schedule_conversion()
        datasource = str(self.ks.sl_datasource_uuid)
        parent = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {
                "datasource_uuid": datasource, "stop_confirmation_state": "confirmed",
                "stop_confirmation_task_id": "old-conversion",
                "stop_confirmation_source": "lensnode_absent_fenced",
                "stop_confirmed_at": self.now.isoformat(),
            },
        }
        competitor = {
            "task_id": "unrelated", "status": "STARTED",
            "metadata": {"datasource_uuid": datasource, "conversion": {"document": False}},
            "result": {"conversion_summary": {"failed": 0, "success": 50}},
        }
        child = {"task_id": "resumed-child", "status": "SUCCESS", "metadata": {
            "datasource_uuid": datasource, "resume_of": "wrong-parent",
        }, "result": {"conversion_summary": {"failed": 0, "success": 1}}}
        tasks = {task["task_id"]: task for task in (parent, competitor, child)}
        with (
            patch.object(sl_client, "get_task_by_id", side_effect=tasks.get),
            patch.object(sl_client, "get_managed_datasource_conversion_recovery", return_value={
                "orphaned": True, "resumable": True, "resume_source": "checkpoint",
            }),
            patch.object(sl_client, "resume_managed_datasource_conversion", side_effect=[
                {"task_id": competitor["task_id"], "original_task_id": parent["task_id"],
                 "reason": "CONVERSION_ALREADY_RUNNING", "resumed": False},
                {"task_id": child["task_id"], "original_task_id": parent["task_id"],
                 "resumed": True, "resume_source": "checkpoint"},
            ]) as resume,
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            conversion = self.ks.sync_state_json["conversion"]
            self.assertEqual(conversion["task_id"], parent["task_id"])
            self.assertEqual(conversion["resume_busy_task_id"], competitor["task_id"])
            self.assertNotIn("resume_pending", conversion)
            self.assertFalse(managed_datasource.assess_conversion_stop(self.ks).confirmed)

            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "waiting")
            resume.assert_called_once()
            competitor["status"] = "SUCCESS"
            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
            self.make_update_due()
            # Even the reported Resume child cannot be adopted before its own
            # metadata ties it to the update's parent on this datasource.
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], parent["task_id"])
            self.assertEqual(self.ks.pinned_snapshot_id, self.initial.pk)

            child["metadata"]["resume_of"] = parent["task_id"]
            self.make_update_due()
            self.assertEqual(self.run_update()["status"], "complete")
        self.assertEqual(resume.call_count, 2)
        self.ks.refresh_from_db()
        self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], child["task_id"])
        self.assertEqual(self.ks.pinned_snapshot_id, self.target.pk)

    def test_lost_resume_response_requires_stop_evidence_for_the_linked_child(self):
        self.schedule_conversion()
        datasource_id = str(self.ks.sl_datasource_uuid)
        parent = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {
                "datasource_uuid": datasource_id,
                "lensnode_final_callback_at": self.now.isoformat(),
            },
        }
        child = {
            "task_id": "child-conversion", "status": "STARTED",
            "metadata": {"datasource_uuid": datasource_id, "resume_of": "other-conversion"},
        }
        with (
            patch.object(sl_client, "get_task_by_id", return_value=parent) as poll,
            patch.object(
                sl_client, "get_managed_datasource_conversion_recovery",
                return_value={"orphaned": True, "resumable": True, "resume_source": "checkpoint"},
            ),
            patch.object(sl_client, "resume_managed_datasource_conversion", side_effect=sl_client.LensBridgeUnavailable) as resume,
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop", return_value=SimpleNamespace(confirmed=True)),
            patch.object(sl_client, "cancel_managed_datasource_conversion") as cancel,
        ):
            self.assertEqual(self.run_update()["status"], "waiting")
            self.ks.refresh_from_db()
            self.assertEqual(self.ks.sync_state_json["conversion"]["resume_pending"]["task_id"], "old-conversion")
            poll.side_effect = sl_client.LensBridgeUnavailable
            for expected in ("waiting", "failed"):
                self.make_update_due()
                self.assertEqual(self.run_update()["status"], expected)
            poll.side_effect = None
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            parent["metadata"]["resumed_by"] = child["task_id"]
            poll.side_effect = {"old-conversion": parent, "child-conversion": child}.get
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            child["metadata"]["resume_of"] = parent["task_id"]
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            self.ks.refresh_from_db()
            self.assertEqual(self.ks.sync_state_json["conversion"]["task_id"], child["task_id"])
            self.assertNotIn("resume_pending", self.ks.sync_state_json["conversion"])
            self.assertTrue(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())
            child["status"] = "SUCCESS"
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        resume.assert_called_once()
        cancel.assert_not_called()
        self.assertFalse(LensGatewayChatUpdateSlot.objects.filter(knowledge_source=self.ks).exists())

    def test_lost_same_task_rebind_response_does_not_reuse_the_pre_rebind_stop_status(self):
        state = self.schedule_conversion()
        datasource_id = str(self.ks.sl_datasource_uuid)
        state["conversion"]["resume_pending"] = {
            "task_id": "old-conversion", "previous_child": "",
            "previous_resumed_at": self.now.isoformat(),
        }
        LensKnowledgeSource.objects.filter(pk=self.ks.pk).update(sync_state_json=state)
        parent = {
            "task_id": "old-conversion", "status": "FAILURE",
            "metadata": {
                "datasource_uuid": datasource_id, "resume_source": "lensnode_executor",
                "resumed_at": self.now.isoformat(), "lensnode_final_callback_at": self.now.isoformat(),
            },
        }
        with patch.object(sl_client, "get_task_by_id", return_value=parent):
            self.ks.refresh_from_db()
            self.assertEqual(managed_datasource.assess_conversion_stop(self.ks).reason, "unresolved_resume")
            parent["metadata"]["resumed_at"] = (self.now + timedelta(seconds=1)).isoformat()
            parent["status"] = "STARTED"
            self.assertFalse(managed_datasource.assess_conversion_stop(self.ks).confirmed)
        self.ks.refresh_from_db()
        self.assertNotIn("resume_pending", self.ks.sync_state_json["conversion"])
        self.assertEqual(self.ks.sync_state_json["conversion"]["status"], "STARTED")
        parent["status"] = "FAILURE"
        with patch.object(sl_client, "get_task_by_id", return_value=parent):
            # The earlier callback belongs to the pre-rebind execution.
            self.assertFalse(managed_datasource.assess_conversion_stop(self.ks).confirmed)
            parent["metadata"].update(
                stop_confirmation_state="confirmed",
                stop_confirmation_task_id=parent["task_id"],
                stop_confirmation_source="lensnode_absent_fenced",
                stop_confirmed_at=(self.now + timedelta(seconds=2)).isoformat(),
            )
            self.assertTrue(managed_datasource.assess_conversion_stop(self.ks).confirmed)

    def test_failure_does_not_release_slot_until_writers_are_confirmed_stopped(self):
        self.enable()
        discover_chat_auto_updates_task()
        token = self.claim()
        chat_data_update._finish_update_step(self.ks.pk, token, status="failed", phase="convert")
        with (
            patch.object(knowledge_source_teardown, "assess_chat_restore_stop") as restore_stop,
            patch.object(managed_datasource, "assess_conversion_stop") as convert_stop,
        ):
            restore_stop.return_value.confirmed = True
            convert_stop.return_value = managed_datasource.ConversionStopAssessment(False)
            self.assertFalse(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
            self.assertTrue(LensGatewayChatUpdateSlot.objects.exists())
            convert_stop.return_value = managed_datasource.ConversionStopAssessment(True)
            self.assertTrue(chat_data_update.reconcile_update_slot(knowledge_source_id=self.ks.pk))
        self.assertFalse(LensGatewayChatUpdateSlot.objects.exists())


class ChatUpdateGatewayConcurrencyTests(TransactionTestCase):
    def test_two_tenants_cannot_admit_updates_concurrently_on_the_same_public_gateway(self):
        gateway = platform_gateway()
        resource_ids = []
        for index in range(2):
            org = Organization.objects.create(name=f"Tenant {index}", key=f"chat-update-tenant-{index}")
            resource = LensKnowledgeSource.objects.create(
                organization=org, gateway=gateway.gateway, gateway_link=gateway,
                name="Independent workspace", source_path="/data",
            )
            resource_ids.append(resource.pk)
        barrier = Barrier(2)

        def acquire(resource_id):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                with transaction.atomic():
                    locked = LensGatewayLink.objects.select_for_update().get(pk=gateway.pk)
                    return gateway_chat_queue.try_acquire_chat_update_slot(
                        gateway=locked, knowledge_source_id=resource_id,
                        generation=1, automatic=True,
                    )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(acquire, resource_ids)), [False, True])
        self.assertEqual(LensGatewayChatUpdateSlot.objects.count(), 1)
