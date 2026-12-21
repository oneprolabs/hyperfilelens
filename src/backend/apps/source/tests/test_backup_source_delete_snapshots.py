from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.audit.constants import AuditResult
from apps.audit.models import AuditLog
from apps.audit.services.interface import write_audit_log as persist_audit_log
from apps.iam.models import Membership, Organization
from apps.node import agent_paths
from apps.node.models import Node, NodeTask
from apps.node.services.internal import redis_store
from apps.protection.models import (
    BackupConfig,
    BackupConfigDirectory,
    BackupSourceSnapshot,
    BackupSourceSnapshotDirectory,
    SnapshotUsageLease,
)
from apps.protection.services.backup_source_snapshot import create_source_snapshot
from apps.protection.services.snapshot_delete import (
    _finish_transferred_source_cleanup,
    create_snapshot_delete_task,
    fail_snapshot_delete_task,
    reconcile_snapshot_delete_tasks,
    run_snapshot_delete_task,
)
from apps.source.models import BackupSourceRepositoryPurgePending, SourceResource, SourceUnregisterDispatch
from apps.source.services.internal.backup_source_delete import (
    BackupSourceDeleteFailed,
    _create_source_unregister_task,
    _enqueue_repository_purge_pending,
    _merge_unregister_checkpoint,
    _prepare_delete_batch,
    _repository_purge_idempotency_key,
    _resolve_context,
    _snapshot_delete_error_detail,
    _snapshot_delete_for_unregister,
    _snapshot_delete_owned_by_unregister_attempt,
    delete_backup_sources,
    preflight_delete_backup_sources,
    queue_delete_backup_sources,
    run_source_unregister_task,
)
from apps.storage.repositories.models import Repository
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    mark_repository_location_ownership_verified,
    reserve_repository_location,
)
from apps.task.models import Task
from apps.task.services.interface import start_task


MOUNTS_ROOT = agent_paths.agent_mounts_dir()


def custom_mount(leaf: str) -> str:
    return f"{MOUNTS_ROOT}/custom/{leaf}"


class BackupSourceDeleteSnapshotTaskTests(TestCase):
    def setUp(self):
        uninstall_redis = Mock()
        uninstall_redis.get.return_value = redis_store._encode_agent_loc(
            ws_instance_id="api", session_id="snapshot-delete-test-session",
        )
        uninstall_redis.exists.return_value = True
        route_patch = patch(
            "apps.node.services.internal.uninstall_readiness.redis_store",
            wraps=redis_store,
        )
        helpers = route_patch.start()
        helpers.get_redis.return_value = uninstall_redis
        self.addCleanup(route_patch.stop)
        self.client = APIClient()
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="nas-delete-snap@test.local",
            email="nas-delete-snap@test.local",
            password="test-pass",
        )
        self.org = Organization.objects.create(key="nas-delete-snap-org", name="NAS Delete Snap Org")
        Membership.objects.create(
            user=self.user,
            organization=self.org,
            role=Membership.Role.ADMIN,
        )
        self.proxy = Node.objects.create(
            organization=self.org,
            name="proxy-delete-snap",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
        )
        self.resource = SourceResource.objects.create(
            organization_id=self.org.id,
            name="nas-delete-snap",
            resource_type="nas",
            config={
                "protocol": "nfs",
                "server": "192.168.7.61",
                "export_path": "/data/nfs_backup",
                "path": custom_mount("nfs-delete-snap"),
            },
            bound_node=self.proxy,
            availability="online",
            mount_status="mounted",
            mount_point=custom_mount("nfs-delete-snap"),
        )
        self.repository = Repository.objects.create(
            organization_id=self.org.id,
            name="s3-delete-snap-repo",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_platform=Repository.S3Platform.CUSTOM,
            s3_bucket="delete-snap-bucket",
            config={
                "endpoint": "s3.example.internal:9000",
                "region": "cn-test-1",
                "prefix": "kopia/delete",
                "access_key_id": "ak",
                "secret_access_key": "sk",
                "kopia_password": "123456",
                "use_tls": False,
            },
        )
        reserve_repository_location(self.repository)
        mark_repository_location_owned(self.repository)
        mark_repository_location_ownership_verified(self.repository)
        self.config = BackupConfig.objects.create(
            organization_id=self.org.id,
            name="NAS delete snap config",
            source_type="nas",
            source_ref_id=self.resource.id,
            repository_id=self.repository.id,
        )
        self.directory = BackupConfigDirectory.objects.create(
            organization_id=self.org.id,
            backup_config=self.config,
            path="/data",
            display_name="data",
        )
        self.backup_task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="NAS delete snap backup",
        )
        self.snapshot = create_source_snapshot(
            organization_id=self.org.id,
            source_type="nas",
            source_ref_id=self.resource.id,
            backup_config_id=self.config.id,
            repository_id=self.repository.id,
            task_id=self.backup_task.id,
            task_uuid=self.backup_task.task_uuid,
            idempotency_key="nas-delete-snap",
        )
        self.snapshot.status = BackupSourceSnapshot.Status.AVAILABLE
        self.snapshot.save(update_fields=["status"])
        BackupSourceSnapshotDirectory.objects.create(
            source_snapshot=self.snapshot,
            organization_id=self.org.id,
            backup_config_id=self.config.id,
            backup_config_dir_id=self.directory.id,
            source_path="/data",
            repository_id=self.repository.id,
            kopia_snapshot_id="kopia-delete-fail",
            status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
        )
        self.client.force_authenticate(user=self.user)

    def _headers(self):
        return {"HTTP_X_ORG_KEY": self.org.key}

    def _create_unregister_parent(self) -> Task:
        return _create_source_unregister_task(
            org=self.org,
            selectable_id=f"nas:{self.resource.id}",
            force=False,
        )

    def test_failed_snapshot_cleanup_preserves_child_error_in_unregister_reason(self):
        parent = self._create_unregister_parent()
        child = create_snapshot_delete_task(
            source_snapshot=self.snapshot, source_unregister_task=parent,
        )
        error = "Kopia S3 capability check timed out; retry the operation."
        Task.objects.filter(pk=child.pk).update(
            status=Task.Status.FAILED,
            error_code="SNAPSHOT_DELETE_FAILED",
            error_message=error,
            result_payload={"results": [], "failed_count": 1},
        )
        state, detail, payload = _snapshot_delete_for_unregister(
            source_snapshot=self.snapshot, unregister_task=parent,
        )
        self.assertFalse(state)
        self.assertIn(error, detail)
        self.assertIn(str(child.task_uuid), detail)
        self.assertEqual(payload["error_message"], error)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.pk).exists())
        self.snapshot.refresh_from_db()
        self.assertNotEqual(self.snapshot.status, "deleted")

    def test_snapshot_cleanup_error_supports_legacy_tasks_and_result_items(self):
        detail = _snapshot_delete_error_detail(
            SimpleNamespace(last_error="Legacy task failure", task_uuid="child-task"),
            {"results": [{
                "status": "failed", "kopia_snapshot_id": "snapshot-one",
                "error_message": "Physical cleanup failed",
            }]},
        )
        self.assertIn("Legacy task failure", detail)
        self.assertIn("snapshot-one: Physical cleanup failed", detail)
        self.assertIn("(task child-task)", detail)

    def test_snapshot_cleanup_error_redacts_sensitive_child_details(self):
        detail = _snapshot_delete_error_detail(
            SimpleNamespace(
                error_message="Request failed with secret=private-value",
                task_uuid="child-task",
            ),
            {},
        )
        self.assertIn("Request failed", detail)
        self.assertIn("[REDACTED]", detail)
        self.assertNotIn("private-value", detail)

    def _create_agent_unregister_with_snapshot_delete(
        self,
        *,
        attempt_offset: int,
        force: bool = True,
    ) -> tuple[Node, Task, Task, NodeTask]:
        agent = Node.objects.create(
            organization=self.org,
            name=f"agent-with-snapshot-delete-{attempt_offset}",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            metadata={
                "inventory_session_id": "snapshot-delete-test-session",
                "inventory_capabilities_session_id": "snapshot-delete-test-session",
                "inventory": {"capabilities": ["detached_uninstall_v2"]},
            },
        )
        parent = _create_source_unregister_task(
            org=self.org,
            selectable_id=f"agent:{agent.id}",
            force=force,
        )
        child = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SNAPSHOT_DELETE,
            display_name="Snapshot delete during source unregister",
            status=Task.Status.RUNNING,
            request_payload={
                "source_unregister_task_id": parent.id,
                "source_unregister_attempt": parent.retry_count + attempt_offset,
            },
        )
        node_task = NodeTask.objects.create(
            organization=self.org,
            requesting_organization_id=self.org.id,
            node=agent,
            kind="snapshot.delete",
            correlation_type="protection.snapshot_delete",
            correlation_id=str(child.task_uuid),
            parent_task=child,
            status=NodeTask.Status.RUNNING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        return agent, parent, child, node_task

    @override_settings(SOURCE_FORCE_UNREGISTER_CLEANUP_WAIT_SECONDS=0)
    def test_force_snapshot_wait_becomes_durable_residue_before_control_purge(self):
        from apps.source.services.internal.backup_source_delete import _delete_repository_snapshots

        BackupSourceSnapshotDirectory.objects.filter(
            source_snapshot=self.snapshot,
        ).update(repository_locator={
            "version": 1,
            "repository_type": "s3",
            "repository_subdir": "hfl/source",
            "writer_node_id": 7,
            "access_node_id": 8,
            "secret_token": "must-not-persist",
        })
        parent = self._create_unregister_parent()
        ctx = _resolve_context(organization_id=self.org.pk, selectable_id=f"nas:{self.resource.pk}")
        warnings, reasons = [], []
        with (
            patch("apps.source.services.internal.backup_source_delete._renew_unregister_execution_lease"),
            patch("apps.source.services.internal.backup_source_delete._snapshot_delete_for_unregister",
                  return_value=(None, None, {"task_uuid": "pending-child", "status": "running"})),
        ):
            result = _delete_repository_snapshots(
                organization_id=self.org.pk, ctx=ctx, force=True,
                warnings=warnings, reasons=reasons, unregister_task=parent, lease_owner_token="lease",
            )
        self.assertFalse(result["_snapshot_cleanup_waiting"])
        self.assertEqual(result["repository_purge_pending"], 1)
        self.assertEqual(reasons, [])
        pending = BackupSourceRepositoryPurgePending.objects.get()
        self.assertEqual(pending.payload["source_snapshot_ids"], [self.snapshot.pk])
        self.assertEqual(pending.payload["kopia_snapshot_ids"], ["kopia-delete-fail"])
        locator = pending.payload["snapshot_locations"][0]["repository_locator"]
        self.assertEqual(
            set(locator), {
                "version", "repository_id", "repository_type", "repository_subdir",
                "writer_node_id", "access_node_id",
            },
        )
        self.assertNotIn("secret_token", str(pending.payload))
        self.assertIn(f"repository_cleanup_record:{pending.pk}", warnings[0].retained_resources)
        # Recording residue alone must not prematurely purge any live control rows.
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.pk).exists())

    @override_settings(SOURCE_UNREGISTER_CLEANUP_WAIT_SECONDS=0)
    def test_strict_snapshot_wait_times_out_without_discarding_control_records(self):
        from apps.source.services.internal.backup_source_delete import _delete_repository_snapshots

        parent = self._create_unregister_parent()
        ctx = _resolve_context(organization_id=self.org.pk, selectable_id=f"nas:{self.resource.pk}")
        warnings, reasons = [], []
        with (
            patch("apps.source.services.internal.backup_source_delete._renew_unregister_execution_lease"),
            patch("apps.source.services.internal.backup_source_delete._snapshot_delete_for_unregister",
                  return_value=(None, None, {"task_uuid": "pending-child", "status": "running"})),
        ):
            result = _delete_repository_snapshots(
                organization_id=self.org.pk, ctx=ctx, force=False,
                warnings=warnings, reasons=reasons, unregister_task=parent, lease_owner_token="lease",
            )
        self.assertFalse(result["_snapshot_cleanup_waiting"])
        self.assertEqual(reasons[0].code, "repository_snapshot_delete_failed")
        self.assertEqual(warnings, [])
        self.assertFalse(BackupSourceRepositoryPurgePending.objects.exists())
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.pk).exists())

    @override_settings(SOURCE_FORCE_UNREGISTER_CLEANUP_WAIT_SECONDS=0)
    def test_force_unregister_finalizes_control_plane_with_pending_snapshot_child(self):
        parent = _create_source_unregister_task(
            org=self.org, selectable_id=f"nas:{self.resource.pk}", force=True,
        )
        parent = start_task(task_uuid=parent.task_uuid, organization_id=self.org.pk)
        child = create_snapshot_delete_task(
            source_snapshot=self.snapshot, source_unregister_task=parent,
        )
        with (
            patch("apps.source.services.internal.backup_source_delete._renew_unregister_execution_lease"),
            patch("apps.source.services.internal.backup_source_delete._snapshot_delete_for_unregister",
                  return_value=(None, None, {"task_uuid": "pending-child", "status": "running"})),
            patch("apps.source.services.internal.backup_source_delete._strict_nas_umount",
                  return_value={"failed": False}),
        ):
            result = run_source_unregister_task(
                organization_id=self.org.pk, task_uuid=str(parent.task_uuid), lease_owner_token="lease",
            )
        parent.refresh_from_db()
        self.assertEqual(parent.status, Task.Status.SUCCESS)
        self.assertEqual(result["control_plane_status"], "completed")
        self.assertEqual(result["physical_cleanup_status"], "partial")
        self.assertEqual(result["result"], "partial_success")
        self.assertFalse(result["cleanup_complete"])
        self.assertFalse(SourceResource.objects.filter(pk=self.resource.pk).exists())
        self.assertFalse(BackupConfig.objects.filter(pk=self.config.pk).exists())
        pending = BackupSourceRepositoryPurgePending.objects.get()
        self.assertEqual(pending.payload["kopia_snapshot_ids"], ["kopia-delete-fail"])
        self.assertEqual(
            pending.payload["snapshot_locations"][0]["source_snapshot_id"], self.snapshot.pk,
        )
        for child_status, age in (
            (Task.Status.PENDING, timezone.timedelta(minutes=6)),
            (Task.Status.RUNNING, timezone.timedelta(hours=3)),
        ):
            with self.subTest(child_status=child_status):
                Task.objects.filter(pk=child.pk).update(
                    status=child_status,
                    error_code=None,
                    result_payload=None,
                    finished_at=None,
                    updated_at=timezone.now() - age,
                )
                with patch(
                    "apps.protection.services.snapshot_delete.queue_snapshot_delete_task"
                ) as queue_child:
                    reconciled = reconcile_snapshot_delete_tasks()
                child.refresh_from_db()
                self.assertEqual(child.status, Task.Status.FAILED)
                self.assertEqual(child.error_code, "SNAPSHOT_CLEANUP_RETAINED")
                self.assertEqual(reconciled["transferred_residue"], 1)
                self.assertEqual(reconciled["recovered_running"], 0)
                queue_child.assert_not_called()
        # Redelivery is idempotent and does not duplicate residue or revive the source.
        self.assertEqual(run_source_unregister_task(
            organization_id=self.org.pk, task_uuid=str(parent.task_uuid),
        ), parent.result_payload)
        self.assertEqual(BackupSourceRepositoryPurgePending.objects.count(), 1)
        child.request_payload["source_unregister_attempt"] = parent.retry_count + 1
        self.assertIsNone(_finish_transferred_source_cleanup(
            task=child, source_snapshot_id=self.snapshot.pk,
        ))
        child.request_payload["source_unregister_attempt"] = parent.retry_count
        # A queued/late child sees a trusted transfer, not an INTERNAL_ERROR,
        # and cannot recreate the removed protection rows.
        late_result = run_snapshot_delete_task(
            organization_id=self.org.pk, task_uuid=str(child.task_uuid),
            source_snapshot_id=self.snapshot.pk,
        )
        child.refresh_from_db()
        self.assertEqual(child.error_code, "SNAPSHOT_CLEANUP_RETAINED")
        self.assertFalse(late_result["cleanup_complete"])
        self.assertFalse(BackupConfig.objects.filter(pk=self.config.pk).exists())

    @override_settings(SOURCE_FORCE_UNREGISTER_CLEANUP_WAIT_SECONDS=0)
    def test_control_plane_transaction_failure_never_reports_completed(self):
        from apps.source.services.internal.backup_source_delete import _purge_source_control_plane

        parent = _create_source_unregister_task(
            org=self.org, selectable_id=f"nas:{self.resource.pk}", force=True,
        )
        parent = start_task(task_uuid=parent.task_uuid, organization_id=self.org.pk)

        def fail_after_purge(**kwargs):
            _purge_source_control_plane(**kwargs)
            raise RuntimeError("Simulated control-plane transaction failure")

        with (
            patch("apps.source.services.internal.backup_source_delete._renew_unregister_execution_lease"),
            patch("apps.source.services.internal.backup_source_delete._snapshot_delete_for_unregister",
                  return_value=(None, None, {"task_uuid": "pending-child", "status": "running"})),
            patch("apps.source.services.internal.backup_source_delete._strict_nas_umount",
                  return_value={"failed": False}),
            patch("apps.source.services.internal.backup_source_delete._purge_source_control_plane",
                  side_effect=fail_after_purge),
            self.assertRaisesRegex(RuntimeError, "transaction failure"),
        ):
            run_source_unregister_task(
                organization_id=self.org.pk, task_uuid=str(parent.task_uuid), lease_owner_token="lease",
            )
        parent.refresh_from_db()
        self.assertEqual(parent.status, Task.Status.RUNNING)
        self.assertNotEqual((parent.result_payload or {}).get("control_plane_status"), "completed")
        self.assertTrue(SourceResource.objects.filter(pk=self.resource.pk).exists())
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.pk).exists())
        self.assertTrue(BackupSourceRepositoryPurgePending.objects.exists())

    def test_checkpoint_uses_latest_snapshot_child_state(self):
        previous = {
            "result": "waiting",
            "cleanup_complete": True,
            "snapshot_cleanup_tasks": [
                {"task_id": 17, "task_uuid": "child-17", "status": Task.Status.PENDING}
            ],
            "sources": [],
        }
        current = {
            "result": "success",
            "cleanup_complete": True,
            "snapshot_cleanup_tasks": [
                {"task_id": 17, "task_uuid": "child-17", "status": Task.Status.SUCCESS}
            ],
            "sources": [],
        }

        merged = _merge_unregister_checkpoint(previous, current)

        self.assertEqual(len(merged["snapshot_cleanup_tasks"]), 1)
        self.assertEqual(
            merged["snapshot_cleanup_tasks"][0]["status"],
            Task.Status.SUCCESS,
        )

    def test_checkpoint_deduplicates_failure_after_source_identity_is_known(self):
        previous = {
            "result": "waiting",
            "cleanup_complete": False,
            "cleanup_failures": [
                {
                    "source_id": "",
                    "code": "agent_offline",
                    "detail": "Agent is offline.",
                },
            ],
            "sources": [
                {
                    "source_id": f"nas:{self.resource.id}",
                    "source_name": self.resource.name,
                    "cleanup_complete": False,
                    "cleanup_failures": [],
                }
            ],
        }
        current = {
            "result": "partial_success",
            "cleanup_complete": False,
            "cleanup_failures": [
                {
                    "source_id": f"nas:{self.resource.id}",
                    "code": "agent_offline",
                    "detail": "Agent  is offline.",
                },
            ],
            "sources": previous["sources"],
        }

        merged = _merge_unregister_checkpoint(previous, current)

        self.assertEqual(len(merged["cleanup_failures"]), 1)
        self.assertEqual(
            merged["cleanup_failures"][0]["source_id"],
            f"nas:{self.resource.id}",
        )

    def test_snapshot_terminal_failure_queues_current_unregister_attempt(self):
        parent = self._create_unregister_parent()
        child = create_snapshot_delete_task(
            source_snapshot=self.snapshot,
            source_unregister_task=parent,
        )

        with (
            patch(
                "apps.source.tasks.source_unregister.queue_source_unregister_task"
            ) as queue_parent,
            self.captureOnCommitCallbacks(execute=True),
        ):
            fail_snapshot_delete_task(
                task=child,
                source_snapshot=self.snapshot,
                error_code="SNAPSHOT_DELETE_FAILED",
                error_message="physical cleanup failed",
            )

        queue_parent.assert_called_once_with(
            task_id=parent.id,
            countdown_seconds=1,
        )

    def test_unregister_snapshot_failure_is_not_retried_by_generic_reconciler(self):
        parent = self._create_unregister_parent()
        child = create_snapshot_delete_task(
            source_snapshot=self.snapshot,
            source_unregister_task=parent,
        )
        now = timezone.now()
        Task.objects.filter(pk=child.pk).update(
            status=Task.Status.FAILED,
            finished_at=now,
            error_code="SNAPSHOT_DELETE_FAILED",
            error_message="physical cleanup failed",
        )
        type(self.snapshot).objects.filter(pk=self.snapshot.pk).update(
            status=self.snapshot.Status.DELETE_FAILED,
        )

        with patch(
            "apps.protection.services.snapshot_delete.queue_snapshot_delete_task"
        ) as queue_child:
            result = reconcile_snapshot_delete_tasks(
                now=now + timezone.timedelta(hours=3),
            )

        child.refresh_from_db()
        self.assertEqual(result["retried_failed"], 0)
        self.assertEqual(child.status, Task.Status.FAILED)
        queue_child.assert_not_called()

    def test_new_unregister_attempt_explicitly_retries_failed_snapshot_child(self):
        parent = self._create_unregister_parent()
        child = create_snapshot_delete_task(
            source_snapshot=self.snapshot,
            source_unregister_task=parent,
        )
        Task.objects.filter(pk=child.pk).update(
            status=Task.Status.FAILED,
            finished_at=timezone.now(),
            error_code="SNAPSHOT_DELETE_FAILED",
            error_message="physical cleanup failed",
        )
        type(self.snapshot).objects.filter(pk=self.snapshot.pk).update(
            status=self.snapshot.Status.DELETE_FAILED,
        )
        parent.retry_count = 1
        parent.save(update_fields=["retry_count", "updated_at"])

        with patch(
            "apps.protection.services.snapshot_delete.queue_snapshot_delete_task"
        ):
            state, error, payload = _snapshot_delete_for_unregister(
                source_snapshot=self.snapshot,
                unregister_task=parent,
            )

        child.refresh_from_db()
        self.assertIsNone(state)
        self.assertIsNone(error)
        self.assertEqual(payload["task_id"], child.id)
        self.assertEqual(child.status, Task.Status.PENDING)
        self.assertEqual(
            child.request_payload["source_unregister_attempt"],
            1,
        )

    def test_unregister_preflight_ignores_snapshot_delete_owned_by_current_attempt(
        self,
    ):
        agent, parent, _child, _node_task = (
            self._create_agent_unregister_with_snapshot_delete(
                attempt_offset=0,
            )
        )

        prepared = _prepare_delete_batch(
            org=self.org,
            ids=[f"agent:{agent.id}"],
            force=True,
            executing_task_uuid=str(parent.task_uuid),
        )

        self.assertEqual([item[0].agent_node.id for item in prepared], [agent.id])

    def test_unregister_preflight_keeps_snapshot_delete_from_other_attempt_blocking(
        self,
    ):
        agent, parent, _child, _node_task = (
            self._create_agent_unregister_with_snapshot_delete(
                attempt_offset=1,
            )
        )

        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            _prepare_delete_batch(
                org=self.org,
                ids=[f"agent:{agent.id}"],
                force=True,
                executing_task_uuid=str(parent.task_uuid),
            )

        self.assertEqual(raised.exception.reasons[0].code, "node_workload_active")

    def test_strict_running_unregister_resumes_around_owned_snapshot_children(self):
        agent, parent, running_child, running_node_task = (
            self._create_agent_unregister_with_snapshot_delete(
                attempt_offset=0,
                force=False,
            )
        )
        completed_child = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SNAPSHOT_DELETE,
            display_name="Completed owned snapshot delete",
            status=Task.Status.SUCCESS,
            request_payload={
                "source_unregister_task_id": parent.id,
                "source_unregister_attempt": parent.retry_count,
            },
        )
        NodeTask.objects.create(
            organization=self.org,
            requesting_organization_id=self.org.id,
            node=agent,
            kind="snapshot.delete",
            correlation_type="protection.snapshot_delete",
            correlation_id=str(completed_child.task_uuid),
            parent_task=completed_child,
            status=NodeTask.Status.SUCCESS,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        parent = start_task(
            task_uuid=parent.task_uuid,
            organization_id=self.org.id,
        )
        parent.result_payload = {
            "result": "waiting",
            "snapshot_cleanup_tasks": [],
        }
        parent.save(update_fields=["result_payload", "updated_at"])

        with (
            patch(
                "apps.source.services.internal.backup_source_delete.agent_connection_status",
                return_value="online",
            ),
            patch(
                "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
                return_value={"result": "waiting", "status": Task.Status.RUNNING},
            ) as execute_unregister,
        ):
            waiting = run_source_unregister_task(
                organization_id=self.org.id,
                task_uuid=str(parent.task_uuid),
            )

            parent.refresh_from_db()
            self.assertEqual(waiting["result"], "waiting")
            self.assertEqual(parent.status, Task.Status.RUNNING)
            self.assertEqual(parent.result_payload["result"], "waiting")
            self.assertFalse(execute_unregister.call_args.kwargs["force"])

            Task.objects.filter(id=running_child.id).update(
                status=Task.Status.SUCCESS,
                finished_at=timezone.now(),
            )
            NodeTask.objects.filter(id=running_node_task.id).update(
                status=NodeTask.Status.SUCCESS,
            )
            execute_unregister.return_value = {
                "result": "continued",
                "status": Task.Status.RUNNING,
            }

            continued = run_source_unregister_task(
                organization_id=self.org.id,
                task_uuid=str(parent.task_uuid),
            )

        self.assertEqual(continued["result"], "continued")
        self.assertEqual(execute_unregister.call_count, 2)

    def test_unregister_snapshot_ownership_requires_both_exact_markers(self):
        parent = self._create_unregister_parent()
        child = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SNAPSHOT_DELETE,
            display_name="Snapshot delete ownership check",
            status=Task.Status.RUNNING,
        )
        incomplete_or_stale_payloads = [
            {},
            {"source_unregister_task_id": parent.id},
            {"source_unregister_attempt": parent.retry_count},
            {
                "source_unregister_task_id": parent.id + 1,
                "source_unregister_attempt": parent.retry_count,
            },
            {
                "source_unregister_task_id": parent.id,
                "source_unregister_attempt": parent.retry_count + 1,
            },
        ]

        for payload in incomplete_or_stale_payloads:
            child.request_payload = payload
            self.assertFalse(
                _snapshot_delete_owned_by_unregister_attempt(
                    product_task=child,
                    unregister_task=parent,
                )
            )

        child.request_payload = {
            "source_unregister_task_id": parent.id,
            "source_unregister_attempt": parent.retry_count,
        }
        self.assertTrue(
            _snapshot_delete_owned_by_unregister_attempt(
                product_task=child,
                unregister_task=parent,
            )
        )

    @override_settings(
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        SOURCE_UNREGISTER_EAGER=True,
    )
    @patch("apps.protection.services.snapshot_delete.run_agent_task_async")
    def test_bulk_delete_keeps_failed_snapshot_remove_task(self, mock_run_agent_task_sync):
        mock_run_agent_task_sync.return_value = SimpleNamespace(
            task=SimpleNamespace(id="node-delete-fail", status="failed", last_error="kopia delete failed"),
            result={
                "deleted_count": 0,
                "failed_count": 1,
                "results": [
                    {
                        "kopia_snapshot_id": "kopia-delete-fail",
                        "status": "failed",
                        "error_message": "snapshot not found",
                    }
                ],
            },
            ok=False,
            timed_out=False,
        )

        nas_key = f"nas:{self.resource.id}"
        response = self.client.post(
            "/api/v1/source/backup-selectable/bulk-delete/",
            {"ids": [nas_key], "force": False, "confirmation": "DEREGISTER"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.resource.refresh_from_db()
        self.assertFalse(self.resource.is_deleted)
        failed_tasks = Task.objects.filter(
            organization_id=self.org.id,
            task_type=Task.Type.SNAPSHOT_DELETE,
            status=Task.Status.FAILED,
        )
        self.assertEqual(failed_tasks.count(), 1)
        self.assertIn("kopia delete failed", failed_tasks.first().error_message or "")

    @override_settings(
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        SOURCE_UNREGISTER_EAGER=True,
    )
    @patch(
        "apps.source.services.internal.backup_source_delete.agent_connection_status",
        return_value="online",
    )
    @patch("apps.protection.services.snapshot_delete.run_agent_task_async")
    def test_strict_online_agent_keeps_source_when_snapshot_cleanup_fails(
        self,
        mock_run_agent_task_sync,
        _agent_status,
    ):
        agent = Node.objects.create(
            organization=self.org,
            name="agent-delete-snap",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
            metadata={
                "inventory_session_id": "snapshot-delete-test-session",
                "inventory_capabilities_session_id": "snapshot-delete-test-session",
                "inventory": {"capabilities": ["detached_uninstall_v2"]},
            },
        )
        self.config.source_type = "agent"
        self.config.source_ref_id = agent.id
        self.config.save(update_fields=["source_type", "source_ref_id"])
        mock_run_agent_task_sync.return_value = SimpleNamespace(
            task=SimpleNamespace(
                id="node-delete-fail",
                status="failed",
                last_error="kopia delete failed",
            ),
            result={"deleted_count": 0, "failed_count": 1, "results": []},
            ok=False,
            timed_out=False,
        )

        response = self.client.post(
            "/api/v1/source/backup-selectable/bulk-delete/",
            {
                "ids": [f"agent:{agent.id}"],
                "force": False,
                "confirmation": "DEREGISTER",
            },
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        agent.refresh_from_db()
        self.assertFalse(agent.is_deleted)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.id).exists())
        self.assertFalse(
            BackupSourceRepositoryPurgePending.objects.filter(
                organization_id=self.org.id,
                source_kind="agent",
                source_ref_id=agent.id,
            ).exists()
        )

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={"success": True},
    )
    @patch(
        "apps.source.services.internal.backup_source_delete._snapshot_delete_strict",
        side_effect=RuntimeError("snapshot cleanup transport failed"),
    )
    def test_force_snapshot_exception_records_per_source_residue_and_partial_audit(
        self,
        _snapshot_delete,
        _unmount_resource,
    ):
        result = delete_backup_sources(
            org=self.org,
            ids=[f"nas:{self.resource.id}"],
            force=True,
            user=self.user,
        )

        pending = BackupSourceRepositoryPurgePending.objects.get(
            organization_id=self.org.id,
            source_kind="nas",
            source_ref_id=self.resource.id,
        )
        source_result = result["sources"][0]
        self.assertEqual(result["result"], "partial_success")
        self.assertFalse(result["cleanup_complete"])
        self.assertFalse(source_result["cleanup_complete"])
        self.assertEqual(
            source_result["cleanup_failures"][0]["code"],
            "repository_cleanup_required",
        )
        self.assertEqual(
            source_result["retained_resources"],
            [f"repository_cleanup_record:{pending.id}"],
        )
        audit = AuditLog.objects.filter(
            organization_id=self.org.id,
            resource_type="backup_source",
        ).latest("id")
        self.assertEqual(audit.result, AuditResult.PARTIAL)

    def test_force_delete_cannot_bypass_active_snapshot_usage(self):
        SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="active-chat",
        )

        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=True,
                user=self.user,
            )

        self.resource.refresh_from_db()
        self.assertEqual(raised.exception.reasons[0].code, "snapshot_in_use")
        self.assertFalse(self.resource.is_deleted)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.id).exists())
        self.assertFalse(
            BackupSourceRepositoryPurgePending.objects.filter(
                organization_id=self.org.id,
                source_kind="nas",
                source_ref_id=self.resource.id,
            ).exists()
        )

    def test_snapshot_usage_blocks_strict_and_force_preflight(self):
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="unknown-chat",
        )
        for force in (False, True):
            with self.subTest(force=force):
                preflight = preflight_delete_backup_sources(
                    organization_id=self.org.id,
                    ids=[f"nas:{self.resource.id}"],
                    force=force,
                )
                self.assertTrue(preflight["delete_disabled"])
                reason = preflight["blocking"][0]
                self.assertEqual(reason["code"], "snapshot_in_use")
                self.assertEqual(reason["snapshot_id"], self.snapshot.id)
                self.assertEqual(reason["consumers"], [
                    {"type": "chat", "status": "unknown"},
                ])
        self.assertTrue(SnapshotUsageLease.objects.filter(pk=lease.id).exists())
        self.resource.refresh_from_db()
        self.assertFalse(self.resource.is_deleted)

    def test_snapshot_usage_preflight_preserves_failed_chat_without_private_title(self):
        from apps.lens_bridge.models import LensSessionLink

        chat = LensSessionLink.objects.create(
            organization=self.org,
            hfl_user=self.user,
            lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            title="Private Chat title",
        )
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id=str(chat.id),
        )
        preflight = preflight_delete_backup_sources(
            organization_id=self.org.id,
            ids=[f"nas:{self.resource.id}"],
            force=True,
        )
        reason = preflight["blocking"][0]
        self.assertEqual(reason["consumers"], [{"type": "chat", "status": "failed"}])
        self.assertIn("failed Chat", reason["detail"])
        self.assertNotIn(chat.title, str(preflight))
        self.assertNotIn("consumer_id", str(preflight))
        self.assertTrue(SnapshotUsageLease.objects.filter(pk=lease.id).exists())

    def test_snapshot_usage_blocks_admission_before_any_cleanup_dispatch(self):
        SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.RESTORE,
            consumer_id="restore-record",
        )
        with patch(
            "apps.source.services.internal.source_unregister_dispatch._publish_initial_unregister"
        ) as dispatch:
            with self.assertRaises(BackupSourceDeleteFailed) as raised:
                queue_delete_backup_sources(
                    org=self.org, ids=[f"nas:{self.resource.id}"], force=True,
                    user=self.user,
                )
        dispatch.assert_not_called()
        self.assertEqual(raised.exception.reasons[0].code, "snapshot_in_use")
        self.assertFalse(Task.objects.filter(task_type=Task.Type.SOURCE_UNREGISTER).exists())
        self.assertFalse(SourceUnregisterDispatch.objects.exists())


    def test_queued_unregister_rechecks_a_new_snapshot_lease_before_starting_cleanup(self):
        from apps.source.tasks.source_unregister import execute_source_unregister_task

        result = queue_delete_backup_sources(
            org=self.org, ids=[f"nas:{self.resource.id}"], force=True, user=self.user,
        )
        task = Task.objects.get(pk=result["task_id"])
        self.assertEqual(task.status, Task.Status.PENDING)
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.RESTORE,
            consumer_id="late-restore",
        )
        with patch("apps.source.services.internal.backup_source_delete._execute_source_unregister_work") as cleanup:
            execute_source_unregister_task.run(task_id=task.id)
        cleanup.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.FAILED)
        self.assertEqual(task.result_payload["reasons"][0]["code"], "snapshot_in_use")
        self.assertTrue(SnapshotUsageLease.objects.filter(pk=lease.pk).exists())
        self.assertFalse(SourceUnregisterDispatch.objects.filter(task_id=task.id).exists())

    def test_execution_still_blocks_lease_acquired_after_admission(self):
        parent = self._create_unregister_parent()
        start_task(task_uuid=parent.task_uuid, organization_id=self.org.id)
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="late-chat",
        )
        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            run_source_unregister_task(
                organization_id=self.org.id, task_uuid=str(parent.task_uuid),
            )
        self.assertEqual(raised.exception.reasons[0].code, "snapshot_in_use")
        self.assertIn("cannot bypass", raised.exception.hint)
        parent.refresh_from_db()
        self.assertEqual(parent.error_code, "SOURCE_UNREGISTER_FAILED")
        self.assertIn("cannot bypass", parent.result_payload["hint"])
        self.resource.refresh_from_db()
        self.assertFalse(self.resource.is_deleted)
        self.assertTrue(SnapshotUsageLease.objects.filter(pk=lease.id).exists())

    def test_releasing_usage_allows_preflight_without_changing_snapshot(self):
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="chat",
        )
        lease.delete()
        preflight = preflight_delete_backup_sources(
            organization_id=self.org.id,
            ids=[f"nas:{self.resource.id}"], force=True,
        )
        self.assertFalse(preflight["delete_disabled"])
        self.assertFalse(preflight["blocking"])

    def test_other_organization_usage_does_not_block_preflight(self):
        other_org = Organization.objects.create(key="other-usage-org", name="Other")
        SnapshotUsageLease.objects.create(
            organization_id=other_org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="foreign-chat",
        )
        preflight = preflight_delete_backup_sources(
            organization_id=self.org.id,
            ids=[f"nas:{self.resource.id}"], force=True,
        )
        self.assertFalse(preflight["delete_disabled"])

    def test_preflight_matches_cleanup_for_legacy_host_snapshot(self):
        agent = Node.objects.create(
            organization=self.org,
            name="legacy-snapshot-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
        )
        self.config.source_type = "agent"
        self.config.source_ref_id = agent.id
        self.config.save(update_fields=["source_type", "source_ref_id"])
        self.snapshot.source_type = "host"
        self.snapshot.source_ref_id = agent.id
        self.snapshot.save(update_fields=["source_type", "source_ref_id"])
        lease = SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=self.snapshot.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="legacy-chat",
        )
        preflight = preflight_delete_backup_sources(
            organization_id=self.org.id,
            ids=[f"agent:{agent.id}"], force=True,
        )
        self.assertTrue(preflight["delete_disabled"])
        self.assertEqual(preflight["blocking"][0]["snapshot_id"], self.snapshot.id)
        self.assertTrue(SnapshotUsageLease.objects.filter(pk=lease.id).exists())
        # A source without ownership of that configuration is not blocked.
        nas_preflight = preflight_delete_backup_sources(
            organization_id=self.org.id,
            ids=[f"nas:{self.resource.id}"], force=True,
        )
        self.assertFalse(nas_preflight["delete_disabled"])

    @patch(
        "apps.source.services.internal.backup_source_delete._soft_delete_identity",
        side_effect=RuntimeError("database finalization failed"),
    )
    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={"success": True},
    )
    @patch(
        "apps.source.services.internal.backup_source_delete._snapshot_delete_strict",
        side_effect=RuntimeError("snapshot cleanup transport failed"),
    )
    def test_repository_purge_pending_is_idempotent_across_redelivery(
        self,
        _snapshot_delete,
        _unmount_resource,
        _soft_delete,
    ):
        legacy_pending = BackupSourceRepositoryPurgePending.objects.create(
            organization_id=self.org.id,
            source_kind="nas",
            source_ref_id=self.resource.id,
            repository_id=self.repository.id,
            payload={
                "source_snapshot_ids": [self.snapshot.id],
                "kopia_snapshot_ids": ["kopia-delete-fail"],
                "error": "legacy cleanup failure",
            },
            last_error="legacy cleanup failure",
        )

        with self.assertRaises(RuntimeError):
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=True,
                user=self.user,
            )
        unregister_task = Task.objects.get(task_type=Task.Type.SOURCE_UNREGISTER)
        first_pending = BackupSourceRepositoryPurgePending.objects.get(
            organization_id=self.org.id,
            source_ref_id=self.resource.id,
        )
        self.assertEqual(first_pending.id, legacy_pending.id)

        with self.assertRaises(RuntimeError):
            run_source_unregister_task(
                organization_id=self.org.id,
                task_uuid=str(unregister_task.task_uuid),
            )

        pending_rows = BackupSourceRepositoryPurgePending.objects.filter(
            organization_id=self.org.id,
            source_ref_id=self.resource.id,
        )
        self.assertEqual(pending_rows.count(), 1)
        self.assertEqual(pending_rows.get().id, first_pending.id)
        self.assertTrue(pending_rows.get().idempotency_key)

    def test_repository_purge_pending_merges_keyed_and_legacy_rows(self):
        key = _repository_purge_idempotency_key(
            organization_id=self.org.id,
            source_kind="nas",
            source_ref_id=self.resource.id,
            repository_id=self.repository.id,
            snapshot_ids=[self.snapshot.id],
        )
        common = {
            "organization_id": self.org.id,
            "source_kind": "nas",
            "source_ref_id": self.resource.id,
            "repository_id": self.repository.id,
        }
        canonical = BackupSourceRepositoryPurgePending.objects.create(
            **common,
            idempotency_key=key,
            payload={
                "source_snapshot_ids": [self.snapshot.id],
                "kopia_snapshot_ids": ["canonical-snapshot"],
            },
            retry_count=1,
        )
        BackupSourceRepositoryPurgePending.objects.create(
            **common,
            payload={
                "source_snapshot_ids": [self.snapshot.id],
                "kopia_snapshot_ids": ["legacy-snapshot"],
            },
            retry_count=3,
        )
        ctx = _resolve_context(
            organization_id=self.org.id,
            selectable_id=f"nas:{self.resource.id}",
        )
        self.assertIsNotNone(ctx)

        pending_id = _enqueue_repository_purge_pending(
            organization_id=self.org.id,
            ctx=ctx,
            repository_id=self.repository.id,
            snapshot_ids=[self.snapshot.id],
            kopia_snapshot_ids=["current-snapshot"],
            error="current failure",
        )

        rows = BackupSourceRepositoryPurgePending.objects.filter(**common)
        self.assertEqual(pending_id, canonical.id)
        self.assertEqual(rows.count(), 1)
        pending = rows.get()
        self.assertEqual(pending.retry_count, 3)
        self.assertEqual(
            pending.payload["kopia_snapshot_ids"],
            ["canonical-snapshot", "legacy-snapshot", "current-snapshot"],
        )
        self.assertEqual(pending.last_error, "current failure")

    def test_repository_purge_pending_is_idempotent_when_repository_is_missing(self):
        ctx = _resolve_context(
            organization_id=self.org.id,
            selectable_id=f"nas:{self.resource.id}",
        )
        self.assertIsNotNone(ctx)
        missing_repository_id = self.repository.id + 1000

        first_id = _enqueue_repository_purge_pending(
            organization_id=self.org.id,
            ctx=ctx,
            repository_id=missing_repository_id,
            snapshot_ids=[self.snapshot.id],
            kopia_snapshot_ids=["missing-repository-snapshot"],
            error="repository record missing",
        )
        second_id = _enqueue_repository_purge_pending(
            organization_id=self.org.id,
            ctx=ctx,
            repository_id=missing_repository_id,
            snapshot_ids=[self.snapshot.id],
            kopia_snapshot_ids=["missing-repository-snapshot"],
            error="repository record still missing",
        )

        self.assertEqual(second_id, first_id)
        self.assertEqual(
            BackupSourceRepositoryPurgePending.objects.filter(
                organization_id=self.org.id,
                repository_id=missing_repository_id,
            ).count(),
            1,
        )

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={"success": True},
    )
    def test_final_audit_failure_rolls_back_strict_control_plane_delete(
        self,
        _unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        def fail_final_audit(**kwargs):
            if kwargs.get("resource_type") == "backup_source":
                raise RuntimeError("audit database unavailable")
            return persist_audit_log(**kwargs)

        with (
            patch(
                "apps.source.services.internal.backup_source_delete.write_audit_log",
                side_effect=fail_final_audit,
            ),
            self.assertRaises(RuntimeError),
        ):
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=False,
                user=self.user,
            )

        unregister_task = Task.objects.get(task_type=Task.Type.SOURCE_UNREGISTER)
        self.resource.refresh_from_db()
        self.assertEqual(unregister_task.status, Task.Status.RUNNING)
        self.assertFalse(self.resource.is_deleted)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.id).exists())

    def test_pending_idempotency_migration_backfills_and_deduplicates(self):
        common = {
            "organization_id": self.org.id,
            "source_kind": "nas",
            "source_ref_id": self.resource.id,
            "repository_id": self.repository.id,
        }
        first = BackupSourceRepositoryPurgePending.objects.create(
            **common,
            payload={
                "source_snapshot_ids": [self.snapshot.id],
                "kopia_snapshot_ids": ["snapshot-a"],
            },
            retry_count=1,
            last_error="first failure",
        )
        BackupSourceRepositoryPurgePending.objects.create(
            **common,
            payload={
                "source_snapshot_ids": [self.snapshot.id],
                "kopia_snapshot_ids": ["snapshot-b"],
            },
            retry_count=2,
            last_error="latest failure",
        )
        malformed = BackupSourceRepositoryPurgePending.objects.create(
            organization_id=self.org.id,
            source_kind="nas",
            source_ref_id=self.resource.id + 1000,
            repository_id=self.repository.id,
            payload={"source_snapshot_ids": ["not-an-id"]},
            last_error="malformed legacy payload",
        )
        migration = import_module(
            "apps.source.migrations.0009_repository_purge_pending_idempotency_key"
        )

        migration.backfill_pending_keys(django_apps, None)

        pending = BackupSourceRepositoryPurgePending.objects.get(**common)
        self.assertEqual(pending.id, first.id)
        self.assertTrue(pending.idempotency_key)
        self.assertEqual(pending.retry_count, 2)
        self.assertEqual(pending.last_error, "latest failure")
        self.assertEqual(
            pending.payload["kopia_snapshot_ids"],
            ["snapshot-a", "snapshot-b"],
        )
        malformed.refresh_from_db()
        self.assertIsNone(malformed.idempotency_key)

    @patch(
        "apps.source.services.internal.backup_source_delete._snapshot_delete_strict",
        side_effect=RuntimeError("snapshot cleanup transport failed"),
    )
    def test_strict_snapshot_exception_fails_task_and_keeps_source(
        self,
        _snapshot_delete,
    ):
        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=False,
                user=self.user,
            )

        unregister_task = Task.objects.get(task_type=Task.Type.SOURCE_UNREGISTER)
        self.resource.refresh_from_db()
        self.assertEqual(
            raised.exception.reasons[0].code,
            "repository_snapshot_delete_failed",
        )
        self.assertEqual(unregister_task.status, Task.Status.FAILED)
        self.assertFalse(self.resource.is_deleted)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.id).exists())

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        side_effect=RuntimeError("proxy dispatch failed"),
    )
    def test_force_nas_unmount_exception_records_residue_and_continues(
        self,
        _unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        result = delete_backup_sources(
            org=self.org,
            ids=[f"nas:{self.resource.id}"],
            force=True,
            user=self.user,
        )

        self.resource.refresh_from_db()
        self.assertEqual(result["result"], "partial_success")
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(
            result["cleanup_failures"][0]["code"],
            "nas_umount_failed",
        )
        self.assertEqual(
            result["retained_resources"],
            [f"source_nas_mount:{self.resource.id}"],
        )
        self.assertTrue(self.resource.is_deleted)

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={
            "success": True,
            "cleanup_complete": False,
            "retained_resources": [
                "nas_mount_reference",
                "nas_mount_directory",
            ],
            "warnings": ["The NAS mount was lazily detached."],
        },
    )
    def test_force_nas_unmount_namespaces_agent_residue(self, _unmount_resource):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        result = delete_backup_sources(
            org=self.org,
            ids=[f"nas:{self.resource.id}"],
            force=True,
            user=self.user,
        )

        self.assertEqual(result["result"], "partial_success")
        self.assertIn(
            f"source_nas_mount:{self.resource.id}",
            result["retained_resources"],
        )
        self.assertIn(
            f"source_nas_mount_directory:{self.resource.id}",
            result["retained_resources"],
        )

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={
            "success": True,
            "cleanup_complete": False,
            "retained_resources": ["nas_mount_reference"],
            "warnings": ["The NAS mount still has local references."],
        },
    )
    def test_strict_nas_unmount_rejects_success_with_residue(
        self,
        _unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=False,
                user=self.user,
            )

        self.resource.refresh_from_db()
        self.assertEqual(raised.exception.reasons[0].code, "nas_umount_retained")
        self.assertFalse(self.resource.is_deleted)

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource"
    )
    def test_force_nas_unmount_merges_compensating_task_residue(
        self,
        unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        def complete_with_compensation_residue(**_kwargs):
            NodeTask.objects.create(
                organization=self.org,
                requesting_organization_id=self.org.id,
                node=self.proxy,
                kind="nas.unmount",
                correlation_type="source.unmount",
                correlation_id=str(self.resource.id),
                status=NodeTask.Status.SUCCESS,
                result={
                    "cleanup_complete": False,
                    "retained_resources": ["nas_mount_reference"],
                    "warnings": ["The NAS mount was lazily detached."],
                },
                watchdog_deadline_at=timezone.now(),
            )
            return {"success": True, "cleanup_complete": True}

        unmount_resource.side_effect = complete_with_compensation_residue

        result = delete_backup_sources(
            org=self.org,
            ids=[f"nas:{self.resource.id}"],
            force=True,
            user=self.user,
        )

        self.assertEqual(result["result"], "partial_success")
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(
            result["retained_resources"],
            [f"source_nas_mount:{self.resource.id}"],
        )

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        return_value={
            "success": False,
            "message": "cleanup mount directory: directory not empty",
        },
    )
    def test_force_nas_directory_failure_uses_stable_residue_id(
        self,
        _unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        result = delete_backup_sources(
            org=self.org,
            ids=[f"nas:{self.resource.id}"],
            force=True,
            user=self.user,
        )

        self.assertEqual(result["result"], "partial_success")
        self.assertEqual(
            result["retained_resources"],
            [f"source_nas_mount_directory:{self.resource.id}"],
        )

    @patch(
        "apps.source.services.internal.backup_source_delete.unmount_resource",
        side_effect=RuntimeError("proxy dispatch failed"),
    )
    def test_strict_nas_unmount_exception_fails_task_and_keeps_source(
        self,
        _unmount_resource,
    ):
        self.snapshot.status = self.snapshot.Status.DELETED
        self.snapshot.save(update_fields=["status", "updated_at"])

        with self.assertRaises(BackupSourceDeleteFailed) as raised:
            delete_backup_sources(
                org=self.org,
                ids=[f"nas:{self.resource.id}"],
                force=False,
                user=self.user,
            )

        unregister_task = Task.objects.get(task_type=Task.Type.SOURCE_UNREGISTER)
        self.resource.refresh_from_db()
        self.assertEqual(raised.exception.reasons[0].code, "nas_umount_failed")
        self.assertEqual(unregister_task.status, Task.Status.FAILED)
        self.assertFalse(self.resource.is_deleted)
        self.assertTrue(BackupConfig.objects.filter(pk=self.config.id).exists())

    def test_delete_preflight_ignores_existing_snapshots_when_repo_online(self):
        nas_key = f"nas:{self.resource.id}"
        response = self.client.post(
            "/api/v1/source/backup-selectable/delete-preflight/",
            {"ids": [nas_key]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["strict_may_fail"])
        self.assertEqual(response.data["risks"], [])

    def test_delete_preflight_flags_offline_repository(self):
        self.repository.health = Repository.Health.OFFLINE
        self.repository.save(update_fields=["health"])
        nas_key = f"nas:{self.resource.id}"
        response = self.client.post(
            "/api/v1/source/backup-selectable/delete-preflight/",
            {"ids": [nas_key]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["strict_may_fail"])
        self.assertTrue(any(row["code"] == "repository_unreachable" for row in response.data["risks"]))
