"""Transient helper node tasks should delay, not hard-block, source deregistration."""

from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.iam.models import Organization
from apps.node.models import Node, NodeTask
from apps.node.services.internal import redis_store
from apps.node.services.internal.agent_task import AgentTaskSyncResult
from apps.node.services.internal.node_workload import config_repository_policy_correlation_id
from apps.node.services.internal.uninstall_readiness import REQUIRED_UNINSTALL_CAPABILITY
from apps.protection.models import BackupConfig, BackupConfigDirectory
from apps.protection.services.backup_config_reset import (
    create_reset_tasks_for_sources,
    ensure_backup_config_reset_task,
)
from apps.protection.services.repository_policy import sync_backup_config_repository_policy
from apps.source.constants import ResourceType
from apps.source.models import SourceResource, SourceUnregisterDispatch
from apps.source.services.internal.backup_source_delete import (
    _complete_unregister_task,
    preflight_delete_backup_sources,
    queue_delete_backup_sources,
)
from apps.source.tasks.source_unregister import execute_source_unregister_task
from apps.storage.repositories.models import Repository
from apps.task.models import Task, TaskResource


class UnregisterTransientNodeTaskTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="unregister-transient", name="Transient")
        self.node = Node.objects.create(
            organization=self.org,
            name="host-166",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            metadata={
                "inventory_session_id": "current",
                "inventory_capabilities_session_id": "current",
                "inventory": {"capabilities": [REQUIRED_UNINSTALL_CAPABILITY]},
            },
        )
        self.source_id = f"agent:{self.node.pk}"
        client = Mock()
        client.get.return_value = redis_store._encode_agent_loc(
            ws_instance_id="api", session_id="current",
        )
        client.exists.return_value = True
        route_patch = patch(
            "apps.node.services.internal.uninstall_readiness.redis_store",
            wraps=redis_store,
        )
        helpers = route_patch.start()
        helpers.get_redis.return_value = client
        self.addCleanup(route_patch.stop)
        status_patch = patch(
            "apps.source.services.internal.backup_source_delete.agent_connection_status",
            return_value=Node.Availability.ONLINE,
        )
        status_patch.start()
        self.addCleanup(status_patch.stop)

    def _node_task(self, *, kind, correlation_type="", status=NodeTask.Status.RUNNING):
        return NodeTask.objects.create(
            organization=self.org,
            requesting_organization_id=self.org.id,
            node=self.node,
            kind=kind,
            correlation_type=correlation_type,
            correlation_id="backup-config:1:directory:1",
            status=status,
            watchdog_deadline_at=timezone.now() + timedelta(minutes=5),
        )

    def preflight(self, *, force=False):
        return preflight_delete_backup_sources(
            organization_id=self.org.pk, ids=[self.source_id], force=force,
        )

    def test_config_policy_apply_is_a_transient_preflight_blocker(self):
        self._node_task(kind="repository.policy.apply", correlation_type="protection.repository_policy")
        response = self.preflight()
        self.assertTrue(response["delete_disabled"])
        reason = response["blocking"][0]
        self.assertEqual(reason["code"], "node_workload_active")
        self.assertTrue(reason["transient"])
        self.assertEqual(reason["reference_task_type"], "repository.policy.apply")
        self.assertNotIn("repository.policy.apply", reason["detail"])
        self.assertIn("synchronizing backup configuration", reason["detail"])

    def test_helper_path_size_is_a_transient_preflight_blocker(self):
        self._node_task(kind="path.size")
        reason = self.preflight()["blocking"][0]
        self.assertTrue(reason["transient"])
        self.assertNotIn("path.size", reason["detail"])

    def test_backup_policy_prepare_stays_a_hard_blocker(self):
        self._node_task(
            kind="repository.policy.apply",
            correlation_type="protection.backup.policy_prepare",
        )
        reason = self.preflight()["blocking"][0]
        self.assertEqual(reason["code"], "node_workload_active")
        self.assertNotIn("transient", reason)
        self.assertNotIn("repository.policy.apply", reason["detail"])
        self.assertIn("preparing a backup", reason["detail"])

    def test_snapshot_delete_stays_a_hard_blocker(self):
        self._node_task(kind="snapshot.delete", correlation_type="protection.snapshot_delete")
        reason = self.preflight()["blocking"][0]
        self.assertEqual(reason["code"], "node_workload_active")
        self.assertNotIn("transient", reason)
        self.assertIn("deleting backup snapshots", reason["detail"])

    @override_settings(SOURCE_UNREGISTER_EAGER=False)
    def test_worker_waits_while_only_transient_tasks_remain(self):
        node_task = self._node_task(
            kind="repository.policy.apply",
            correlation_type="protection.repository_policy",
            status=NodeTask.Status.PENDING,
        )
        response = queue_delete_backup_sources(org=self.org, ids=[self.source_id])
        task = Task.objects.get(pk=response["task_id"])
        self.assertEqual(task.status, Task.Status.PENDING)

        with patch(
            "apps.source.tasks.source_unregister.queue_source_unregister_task",
        ) as requeue, patch(
            "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
        ) as cleanup:
            result = execute_source_unregister_task.run(task_id=task.id)
            cleanup.assert_not_called()
            requeue.assert_called_once_with(task_id=task.id, countdown_seconds=2)
            self.assertEqual(result["result"], "waiting_for_background")

        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.PENDING)
        self.assertTrue(SourceUnregisterDispatch.objects.filter(task=task).exists())

        node_task.status = NodeTask.Status.SUCCESS
        node_task.save(update_fields=["status"])
        with patch(
            "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
            return_value={"result": "cleanup_started"},
        ) as cleanup:
            self.assertEqual(
                execute_source_unregister_task.run(task_id=task.id),
                {"result": "cleanup_started"},
            )
            cleanup.assert_called_once()

    @override_settings(SOURCE_UNREGISTER_EAGER=False)
    def test_worker_fails_after_transient_wait_expires(self):
        self._node_task(
            kind="repository.policy.apply",
            correlation_type="protection.repository_policy",
        )
        response = queue_delete_backup_sources(org=self.org, ids=[self.source_id])
        task = Task.objects.get(pk=response["task_id"])
        payload = dict(task.request_payload or {})
        payload["_transient_wait_until"] = (timezone.now() - timedelta(seconds=1)).isoformat()
        task.request_payload = payload
        task.save(update_fields=["request_payload", "updated_at"])

        with patch(
            "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
        ) as cleanup:
            execute_source_unregister_task.run(task_id=task.id)
            cleanup.assert_not_called()

        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.FAILED)
        self.assertEqual(task.result_payload["reasons"][0]["code"], "node_workload_active")
        self.assertTrue(task.result_payload["reasons"][0]["transient"])
        self.assertFalse(SourceUnregisterDispatch.objects.filter(task=task).exists())

    @override_settings(SOURCE_UNREGISTER_EAGER=False)
    def test_waiting_unregister_reschedules_when_retry_arrives_during_lease(self):
        from apps.source.tasks.source_unregister import _acquire_source_unregister_lease

        self._node_task(
            kind="repository.policy.apply",
            correlation_type="protection.repository_policy",
        )
        response = queue_delete_backup_sources(org=self.org, ids=[self.source_id])
        task = Task.objects.get(pk=response["task_id"])
        with patch(
            "apps.source.tasks.source_unregister.queue_source_unregister_task",
        ):
            execute_source_unregister_task.run(task_id=task.id)
        task.refresh_from_db()
        self.assertIn("_transient_wait_until", task.request_payload)

        lease, _task = _acquire_source_unregister_lease(task_id=task.id)
        self.assertTrue(lease.acquired)
        with patch(
            "apps.source.tasks.source_unregister.queue_source_unregister_task",
        ) as requeue:
            result = execute_source_unregister_task.run(task_id=task.id)
        self.assertEqual(result["status"], "rescheduled")
        requeue.assert_called_once_with(task_id=task.id, countdown_seconds=2)
        from apps.source.tasks.source_unregister import _release_source_unregister_lease
        _release_source_unregister_lease(lease=lease)

    @override_settings(SOURCE_UNREGISTER_EAGER=False)
    def test_waiting_unregister_stays_pending_when_retry_publish_fails(self):
        self._node_task(
            kind="repository.policy.apply",
            correlation_type="protection.repository_policy",
        )
        response = queue_delete_backup_sources(org=self.org, ids=[self.source_id])
        task = Task.objects.get(pk=response["task_id"])
        with patch(
            "apps.source.tasks.source_unregister.queue_source_unregister_task",
            side_effect=OSError("broker unavailable"),
        ), patch(
            "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
        ) as cleanup:
            result = execute_source_unregister_task.run(task_id=task.id)
            cleanup.assert_not_called()

        self.assertEqual(result["result"], "waiting_for_background")
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.PENDING)
        dispatch = SourceUnregisterDispatch.objects.get(task=task)
        self.assertLessEqual(dispatch.next_attempt_at, timezone.now())

    def test_policy_sync_defers_while_source_unregister_is_active(self):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="transient-repo",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_bucket="transient-bucket",
        )
        config = BackupConfig.objects.create(
            organization_id=self.org.id,
            name="transient-config",
            source_type="agent",
            source_ref_id=self.node.id,
            repository_id=repository.id,
        )
        BackupConfigDirectory.objects.create(
            organization_id=self.org.id,
            backup_config=config,
            path="/data",
            path_type=BackupConfigDirectory.PathType.DIRECTORY,
        )
        unregister = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Unregister host",
            status=Task.Status.PENDING,
        )
        TaskResource.objects.create(
            task=unregister,
            resource_type=TaskResource.Type.BACKUP_SOURCE,
            resource_subtype="agent",
            resource_id=self.node.id,
            is_primary=True,
        )

        with patch(
            "apps.protection.services.repository_policy.run_agent_task_sync",
        ) as run_agent, patch(
            "apps.protection.tasks.repository_policy.sync_backup_config_repository_policy_task.apply_async",
        ) as requeue:
            result = sync_backup_config_repository_policy(config_id=config.id)

        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["reason"], "source_unregister_in_progress")
        run_agent.assert_not_called()
        requeue.assert_not_called()

        unregister.status = Task.Status.FAILED
        unregister.save(update_fields=["status", "updated_at"])
        with patch(
            "apps.protection.services.repository_policy.backup_config_directories",
            return_value=[],
        ), patch(
            "apps.protection.services.repository_policy.bt._resolve_execution_target",
        ), patch(
            "apps.protection.services.repository_policy.validate_backup_repository_compatible",
        ), patch(
            "apps.protection.services.repository_policy.repository_uses_bound_proxy",
            return_value=False,
        ), patch(
            "apps.protection.services.repository_policy.build_backup_runtime_policy",
            return_value={"file_filter": {}, "backup_policy": {}, "compression": {}},
        ), patch(
            "apps.protection.services.repository_policy.bt._repository_runtime_payload",
            return_value={},
        ), patch(
            "apps.storage.services.internal.repository_provider.managed_repository_provider",
            return_value=None,
        ), patch(
            "apps.protection.tasks.repository_policy.sync_backup_config_repository_policy_task.apply_async",
        ) as requeue_after:
            resumed = sync_backup_config_repository_policy(config_id=config.id)

        self.assertEqual(resumed["status"], "success")
        requeue_after.assert_not_called()

    def test_failed_unregister_resumes_deferred_policy_sync(self):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="resume-repo",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_bucket="resume-bucket",
        )
        config = BackupConfig.objects.create(
            organization_id=self.org.id,
            name="resume-config",
            source_type="agent",
            source_ref_id=self.node.id,
            repository_id=repository.id,
        )
        unregister = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Unregister host",
            status=Task.Status.PENDING,
        )
        TaskResource.objects.create(
            task=unregister,
            resource_type=TaskResource.Type.BACKUP_SOURCE,
            resource_subtype="agent",
            resource_id=self.node.id,
            is_primary=True,
        )

        with patch(
            "apps.protection.tasks.repository_policy.sync_backup_config_repository_policy_task.delay",
        ) as delay:
            with self.captureOnCommitCallbacks(execute=True):
                _complete_unregister_task(
                    task=unregister,
                    status=Task.Status.FAILED,
                    error_code="SOURCE_UNREGISTER_PREFLIGHT_FAILED",
                    error_message="blocked",
                )

        delay.assert_called_once_with(config_id=config.id)


class RepositoryPolicyAdmissionTests(TransactionTestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="policy-admission", name="Policy admission")
        self.node = Node.objects.create(
            organization=self.org,
            name="policy-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            last_seen_at=timezone.now(),
        )
        repository = Repository.objects.create(
            organization_id=self.org.pk,
            name="policy-repository",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
        )
        self.config = BackupConfig.objects.create(
            organization_id=self.org.pk, name="policy-config",
            source_type="agent", source_ref_id=self.node.pk, repository_id=repository.pk,
        )
        for path in ("/one", "/two"):
            BackupConfigDirectory.objects.create(
                organization_id=self.org.pk, backup_config=self.config, path=path,
                path_type=BackupConfigDirectory.PathType.DIRECTORY,
            )
        self.enterContext(patch(
            "apps.protection.services.repository_policy.build_backup_runtime_policy",
            return_value={"file_filter": {}, "backup_policy": {}, "compression": {}},
        ))
        self.enterContext(patch(
            "apps.protection.services.repository_policy.bt._repository_runtime_payload",
            return_value={"type": "s3", "id": repository.pk},
        ))
        self.enterContext(patch(
            "apps.node.services.internal.agent_task.redis_store.task_stream_waiter",
            side_effect=lambda **_kwargs: nullcontext(),
        ))

    def _start_source_control(self, *, task_type):
        task = Task.objects.create(
            organization_id=self.org.pk, task_type=task_type,
            display_name="Source control", status=Task.Status.PENDING,
        )
        TaskResource.objects.create(
            task=task, resource_type=TaskResource.Type.BACKUP_SOURCE,
            resource_subtype="agent", resource_id=self.node.pk, is_primary=True,
        )

    def _assert_sync_stops_after_first_directory(self, *, task_type, reason):
        def deliver(*, task, **_kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual(NodeTask.objects.get(pk=task.pk).status, NodeTask.Status.PENDING)
            if task_type == Task.Type.SOURCE_UNREGISTER:
                # If the policy task wins admission, the existing unregister
                # preflight can see it even before it is sent to the Agent.
                preflight = preflight_delete_backup_sources(
                    organization_id=self.org.pk, ids=[f"agent:{self.node.pk}"], force=True,
                )
                self.assertTrue(preflight["delete_disabled"])
                self.assertTrue(preflight["blocking"][0]["transient"])
            self._start_source_control(task_type=task_type)
            return task

        def finish(*, task_id, **_kwargs):
            task = NodeTask.objects.get(pk=task_id)
            task.status = NodeTask.Status.SUCCESS
            task.save(update_fields=["status"])
            return AgentTaskSyncResult(task=task, stream_message=None, timed_out=False)

        with (
            patch("apps.node.services.internal.agent_task.deliver_agent_task", side_effect=deliver) as dispatch,
            patch("apps.node.services.internal.agent_task._wait_for_agent_task", side_effect=finish),
        ):
            result = sync_backup_config_repository_policy(config_id=self.config.pk)

        self.assertEqual((result["status"], result["reason"]), ("deferred", reason))
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(NodeTask.objects.filter(kind="repository.policy.apply").count(), 1)
        dispatch.assert_called_once()

    def test_unregister_blocks_new_policy_tasks_but_observes_the_pending_first_one(self):
        self._assert_sync_stops_after_first_directory(
            task_type=Task.Type.SOURCE_UNREGISTER, reason="source_unregister_in_progress",
        )

    def test_reset_blocks_new_policy_tasks_after_admission_of_the_first_one(self):
        self._assert_sync_stops_after_first_directory(
            task_type=Task.Type.BACKUP_CONFIG_RESET, reason="source_reset_in_progress",
        )

    def _nas_config(self, *, proxy, name):
        source = SourceResource.objects.create(
            organization=self.org, name=name, resource_type=ResourceType.NAS,
            bound_node=proxy, mount_point=f"/mnt/{name}", availability="online",
        )
        return BackupConfig.objects.create(
            organization_id=self.org.pk, name=name, source_type="nas",
            source_ref_id=source.id, repository_id=self.config.repository_id,
        )

    def _pending_policy_sync(self, *, config, node):
        return NodeTask.objects.create(
            organization=self.org, requesting_organization_id=self.org.pk, node=node,
            kind="repository.policy.apply", correlation_type="protection.repository_policy",
            correlation_id=config_repository_policy_correlation_id(
                backup_config_id=config.pk, directory_id=1,
            ),
            status=NodeTask.Status.PENDING,
            watchdog_deadline_at=timezone.now() + timedelta(minutes=5),
        )

    def _nas_proxy(self):
        return Node.objects.create(
            organization=self.org, name="policy-proxy", role=Node.Role.PROXY,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
            last_seen_at=timezone.now(),
        )

    @override_settings(SOURCE_UNREGISTER_EAGER=False)
    def test_nas_unregister_waits_only_for_its_own_policy_sync(self):
        proxy = self._nas_proxy()
        config = self._nas_config(proxy=proxy, name="selected")
        other_config = self._nas_config(proxy=proxy, name="neighbor")
        sync = self._pending_policy_sync(config=config, node=proxy)
        other_sync = self._pending_policy_sync(config=other_config, node=proxy)
        source_id = f"nas:{config.source_ref_id}"

        preflight = preflight_delete_backup_sources(
            organization_id=self.org.pk, ids=[source_id],
        )
        self.assertTrue(preflight["delete_disabled"])
        self.assertEqual(len(preflight["blocking"]), 1)
        reason = preflight["blocking"][0]
        self.assertEqual(reason["code"], "node_workload_active")
        self.assertEqual(reason["reference_id"], str(sync.pk))
        self.assertTrue(reason["transient"])

        response = queue_delete_backup_sources(org=self.org, ids=[source_id])
        with (
            patch("apps.source.tasks.source_unregister.queue_source_unregister_task") as requeue,
            patch("apps.source.services.internal.backup_source_delete._execute_source_unregister_work") as cleanup,
        ):
            result = execute_source_unregister_task.run(task_id=response["task_id"])
            self.assertEqual(result["result"], "waiting_for_background")
            requeue.assert_called_once_with(task_id=response["task_id"], countdown_seconds=2)
            cleanup.assert_not_called()

        sync.status = NodeTask.Status.SUCCESS
        sync.save(update_fields=["status"])
        with patch(
            "apps.source.services.internal.backup_source_delete._execute_source_unregister_work",
            return_value={"result": "cleanup_started"},
        ) as cleanup:
            result = execute_source_unregister_task.run(task_id=response["task_id"])
            self.assertEqual(result["result"], "cleanup_started")
            cleanup.assert_called_once()
        other_sync.refresh_from_db()
        self.assertEqual(other_sync.status, NodeTask.Status.PENDING)

    def test_reset_blocks_agent_and_nas_policy_syncs_without_blocking_other_configs(self):
        self._pending_policy_sync(config=self.config, node=self.node)
        proxy = self._nas_proxy()
        nas = self._nas_config(proxy=proxy, name="selected")
        other_nas = self._nas_config(proxy=proxy, name="neighbor")
        self._pending_policy_sync(config=nas, node=proxy)
        blocked_sources = [self.config, nas]

        for config in blocked_sources:
            with (
                self.subTest(source_type=config.source_type),
                self.assertRaisesMessage(ValidationError, "Backup configuration is still synchronizing."),
            ):
                ensure_backup_config_reset_task(
                    organization_id=self.org.pk,
                    source_type=config.source_type, source_ref_id=config.source_ref_id,
                )
            config.refresh_from_db()
            self.assertEqual(config.status, BackupConfig.Status.ACTIVE)
        self.assertFalse(Task.objects.filter(task_type=Task.Type.BACKUP_CONFIG_RESET).exists())

        with patch("apps.protection.services.backup_config_reset.queue_backup_config_reset_task") as queue:
            result = create_reset_tasks_for_sources(
                organization_id=self.org.pk, confirmation="RESET",
                source_ids=[
                    f"{config.source_type}:{config.source_ref_id}"
                    for config in [*blocked_sources, other_nas]
                ],
            )
        self.assertEqual(result["created_count"], 1)
        self.assertEqual([item["status"] for item in result["results"]], ["blocked", "blocked", "pending"])
        self.assertEqual(queue.call_args.kwargs["source_ref_id"], other_nas.source_ref_id)
