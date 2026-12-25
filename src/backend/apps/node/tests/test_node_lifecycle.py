"""Tests for node lifecycle operations."""

from __future__ import annotations

from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.iam.models import Organization
from apps.node import conf as node_conf
from apps.node.exceptions import NodeLifecycleError
from apps.node.models import Node, NodeTask
from apps.node.models.base import NodeRole
from apps.node.services.internal.node_lifecycle import (
    _upgrade_failure_code,
    _source_version_from_task,
    _target_commit_from_task,
    _target_version_from_task,
    _upgrade_verify_ready,
    _upgrade_lifecycle_payload,
    _upgrade_timeout_failure,
    _version_matches_target,
    advance_node_lifecycle,
    compute_node_lifecycle,
    preview_batch_operations,
    queue_detached_remove_verification,
    record_gateway_sidecar_upgrade_progress,
    record_upgrade_disconnect,
    record_upgrade_session_observation,
    start_node_remove,
    start_node_upgrade,
)
from apps.node.services.internal.task import _capture_upgrade_session_baseline
from apps.node.services.internal import redis_store
from apps.node.services.internal.task import (
    _RouteState,
    complete_task,
    create_agent_task,
    deliver_agent_task,
    project_node_lifecycle_task,
    record_task_progress,
)
from apps.task.models import Task, TaskResource


class NodeLifecycleTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="lifecycle-org", name="Lifecycle Org")
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="lifecycle@test.local",
            email="lifecycle@test.local",
            password="test-pass",
        )
        self.node = Node.objects.create(
            organization=self.org,
            name="agent-lifecycle",
            role=NodeRole.AGENT,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
            version="1.0.0",
            metadata={
                "inventory_session_id": "remove-test-session",
                "inventory_capabilities_session_id": "remove-test-session",
                "inventory": {"capabilities": ["detached_uninstall_v2"]},
            },
        )
        self.uninstall_redis = Mock()
        self.uninstall_redis.get.return_value = redis_store._encode_agent_loc(
            ws_instance_id="api", session_id="remove-test-session",
        )
        self.uninstall_redis.exists.return_value = True
        route_patch = patch(
            "apps.node.services.internal.uninstall_readiness.redis_store",
            wraps=redis_store,
        )
        route_helpers = route_patch.start()
        route_helpers.get_redis.return_value = self.uninstall_redis
        self.addCleanup(route_patch.stop)

    def _create_active_source_unregister(self) -> Task:
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Unregister agent source",
            status=Task.Status.RUNNING,
        )
        TaskResource.objects.create(
            task=task,
            resource_type=TaskResource.Type.BACKUP_SOURCE,
            resource_subtype="agent",
            resource_id=self.node.id,
            is_primary=True,
        )
        return task

    def test_lifecycle_failure_projects_operation_specific_node_status(self):
        cases = (
            ("agent.upgrade", Node.Status.UPGRADE_FAILED),
            ("agent.uninstall", Node.Status.DEREGISTRATION_FAILED),
        )
        for kind, expected_status in cases:
            with self.subTest(kind=kind):
                task = NodeTask.objects.create(
                    organization=self.org,
                    node=self.node,
                    kind=kind,
                    status=NodeTask.Status.FAILED,
                    watchdog_deadline_at=timezone.now(),
                    correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
                    correlation_id=f"{kind}:{self.node.id}",
                )

                project_node_lifecycle_task(node_task=task)

                self.node.refresh_from_db()
                self.assertEqual(self.node.status, expected_status)
                self.assertEqual(self.node.availability, Node.Availability.ONLINE)
                self.node.status = Node.Status.ACTIVE
                self.node.save(update_fields=["status", "updated_at"])

    def test_upgrade_task_projects_all_detailed_node_statuses(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        cases = (
            ({}, Node.Status.UPGRADING),
            (
                {"mode": "local_detached", "detached_at": timezone.now().isoformat()},
                Node.Status.RESTARTING,
            ),
            (
                {
                    "mode": "local_detached",
                    "detached_at": timezone.now().isoformat(),
                    "reconnect_session_id": "new",
                },
                Node.Status.VERIFICATION_PENDING,
            ),
            (
                {
                    "mode": "local_detached",
                    "detached_at": timezone.now().isoformat(),
                    "reconnect_session_id": "new",
                    "verify_started_at": timezone.now().isoformat(),
                },
                Node.Status.VERIFYING,
            ),
        )
        for result, expected in cases:
            with self.subTest(expected=expected):
                task.result = result
                task.save(update_fields=["result", "updated_at"])
                project_node_lifecycle_task(node_task=task)
                self.node.refresh_from_db()
                self.assertEqual(self.node.status, expected)

    def test_older_lifecycle_task_cannot_overwrite_newer_operation_status(self):
        old_remove = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.FAILED,
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        new_upgrade = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        project_node_lifecycle_task(node_task=new_upgrade)
        project_node_lifecycle_task(node_task=old_remove)

        self.node.refresh_from_db()
        self.assertEqual(self.node.status, Node.Status.UPGRADING)

    def test_upgrade_is_blocked_by_active_source_unregister(self):
        self._create_active_source_unregister()

        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_upgrade(org=self.org, node=self.node, user=self.user)

        self.assertEqual(raised.exception.code, "source_operation_in_progress")
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())

    def test_account_mode_remove_requires_local_admin_command(self):
        self.node.installation_mode = Node.InstallationMode.ACCOUNT
        self.node.save(update_fields=["installation_mode", "updated_at"])

        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(org=self.org, node=self.node, user=self.user)

        self.assertEqual(raised.exception.code, "local_admin_required")

    def test_force_remove_is_blocked_by_unrelated_source_unregister(self):
        self._create_active_source_unregister()

        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(
                org=self.org,
                node=self.node,
                user=self.user,
                force=True,
            )

        self.assertEqual(raised.exception.code, "source_operation_in_progress")
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_strict_remove_requires_reliable_uninstall_capability(self, _routable):
        self.node.metadata["inventory"]["capabilities"] = ["repository_cleanup_v1"]
        self.node.save(update_fields=["metadata", "updated_at"])

        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(org=self.org, node=self.node, user=self.user)

        self.assertEqual(raised.exception.code, "agent_upgrade_required")
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())

    @patch("apps.node.tasks.uplink_ingest.request_uplink_ingest")
    def test_unready_remove_requests_sync_without_dispatch(self, wake):
        self.node.metadata["inventory_capabilities_session_id"] = "old"
        self.node.save(update_fields=["metadata"])
        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(org=self.org, node=self.node, user=self.user)
        self.assertEqual(raised.exception.code, "agent_capabilities_not_ready")
        wake.assert_called_once_with()
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    def test_force_unready_remove_records_residue_without_remote_dispatch(self):
        self.node.metadata["inventory_capabilities_session_id"] = "old"
        self.node.save(update_fields=["metadata"])
        result = start_node_remove(
            org=self.org, node=self.node, user=self.user, force=True,
        )
        self.assertEqual(
            result["cleanup_failures"][0]["code"], "agent_capabilities_not_ready",
        )
        self.assertFalse(result["cleanup_complete"])
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())
        self.node.refresh_from_db()
        self.assertTrue(self.node.is_deleted)

    @patch("apps.node.tasks.uplink_ingest.request_uplink_ingest")
    @patch("apps.node.services.internal.node_lifecycle.run_agent_task_async")
    def test_redis_failure_blocks_strict_but_allows_force_with_residue(self, dispatch, wake):
        self.uninstall_redis.get.side_effect = RedisConnectionError("Redis unavailable")
        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(org=self.org, node=self.node, user=self.user)
        self.assertEqual(raised.exception.code, "agent_capabilities_unavailable")
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

        result = start_node_remove(
            org=self.org, node=self.node, user=self.user, force=True,
        )
        self.assertEqual(
            result["cleanup_failures"][0]["code"], "agent_capabilities_unavailable",
        )
        self.assertFalse(result["cleanup_complete"])
        self.assertIn("agent_installation", result["retained_resources"])
        self.node.refresh_from_db()
        self.assertTrue(self.node.is_deleted)
        dispatch.assert_not_called()
        wake.assert_not_called()

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    @patch("apps.node.tasks.uplink_ingest.request_uplink_ingest")
    def test_remove_preview_distinguishes_unready_from_unsupported(self, wake, _routable):
        for capabilities, snapshot_session, ready, upgrade in (
            (["detached_uninstall_v2"], "remove-test-session", True, False),
            ([], "remove-test-session", True, True),
            ([], "old-session", False, False),
        ):
            with self.subTest(capabilities=capabilities, session=snapshot_session):
                self.node.metadata["inventory"]["capabilities"] = capabilities
                self.node.metadata["inventory_capabilities_session_id"] = snapshot_session
                self.node.save(update_fields=["metadata"])
                preview = preview_batch_operations(
                    org=self.org, node_ids=[self.node.id], kind="remove",
                )
                item = preview["eligible"][0]
                self.assertEqual(item["capabilities_ready"], ready)
                self.assertEqual(item["upgrade_required"], upgrade)
                self.assertEqual(
                    item["missing_capabilities"],
                    ["detached_uninstall_v2"] if upgrade else [],
                )
                self.assertEqual(
                    item["capability_error"],
                    "agent_upgrade_required" if upgrade else (
                        "" if ready else "agent_capabilities_not_ready"
                    ),
                )
        wake.assert_not_called()

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_force_remove_old_agent_purges_control_plane_and_records_residue(self, _routable):
        self.node.metadata["inventory"]["capabilities"] = []
        self.node.save(update_fields=["metadata", "updated_at"])

        result = start_node_remove(
            org=self.org,
            node=self.node,
            user=self.user,
            force=True,
        )

        self.assertEqual(result["state"], "completed")
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(result["retained_resources"], ["agent_installation"])
        self.assertEqual(result["cleanup_failures"][0]["code"], "agent_upgrade_required")
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_offline_strict_remove_is_blocked_before_task_creation(self, _routable):
        self.uninstall_redis.get.return_value = None
        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(org=self.org, node=self.node, user=self.user)

        self.assertEqual(raised.exception.code, "node_offline")
        self.assertFalse(NodeTask.objects.filter(node=self.node).exists())
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_offline_force_remove_purges_with_residue_summary(self, _routable):
        self.uninstall_redis.get.return_value = None
        result = start_node_remove(
            org=self.org,
            node=self.node,
            user=self.user,
            force=True,
        )
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["outcome"], "force_cleanup_success")
        self.assertFalse(result["cleanup_complete"])
        self.assertEqual(result["retained_resources"], ["agent_installation"])
        self.node.refresh_from_db()
        self.assertTrue(self.node.is_deleted)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_parent_owned_offline_force_remove_defers_control_plane_purge(
        self,
        _routable,
    ):
        self.uninstall_redis.get.return_value = None
        result = start_node_remove(
            org=self.org,
            node=self.node,
            user=self.user,
            force=True,
            triggered_by_task_id=123,
        )

        self.assertFalse(result["purged"])
        self.assertTrue(result["control_plane_purge_deferred"])
        self.assertEqual(result["phase"], "awaiting_parent_finalize")
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_offline_force_gateway_records_agent_and_sidecar_residue(self, _routable):
        self.uninstall_redis.get.return_value = None
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])

        result = start_node_remove(
            org=self.org,
            node=self.node,
            user=self.user,
            force=True,
        )

        self.assertEqual(
            result["retained_resources"],
            ["agent_installation", "lensnode_sidecar"],
        )
        operation = Task.objects.get(task_type=Task.Type.NODE_LIFECYCLE)
        self.assertEqual(operation.status, Task.Status.SUCCESS)
        self.assertEqual(operation.result_payload["result"], "partial_success")
        self.assertFalse(operation.result_payload["cleanup_complete"])
        self.assertEqual(operation.resources.get().resource_id, self.node.id)

    def test_proxy_uninstall_is_projected_to_operations_with_warning_result(self):
        self.node.role = NodeRole.PROXY
        self.node.save(update_fields=["role", "updated_at"])
        node_task = create_agent_task(
            org=self.org,
            node=self.node,
            kind="agent.uninstall",
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
            payload={"force_cleanup": True},
        )

        operation = Task.objects.get(task_type=Task.Type.NODE_LIFECYCLE)
        self.assertEqual(operation.status, Task.Status.PENDING)

        complete_task(
            task_id=node_task.id,
            node_id=self.node.id,
            status=NodeTask.Status.SUCCESS,
            result={
                "cleanup_complete": False,
                "cleanup_failures": [
                    {"code": "agent_offline", "detail": "Agent disconnected."}
                ],
                "retained_resources": ["agent_installation"],
            },
        )

        operation.refresh_from_db()
        self.assertEqual(operation.status, Task.Status.SUCCESS)
        self.assertEqual(operation.result_payload["result"], "partial_success")
        self.assertEqual(
            operation.steps.get(step_name="cleanup_node_endpoint").status,
            "warning",
        )

    def test_proxy_uninstall_delivery_projects_running_state(self):
        self.node.role = NodeRole.PROXY
        self.node.save(update_fields=["role", "updated_at"])
        node_task = create_agent_task(
            org=self.org,
            node=self.node,
            kind="agent.uninstall",
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        with (
            patch(
                "apps.node.services.internal.task._node_route_state",
                return_value=_RouteState.ONLINE,
            ),
            patch("apps.node.services.internal.task._send_task_command"),
        ):
            deliver_agent_task(task=node_task)

        operation = Task.objects.get(task_type=Task.Type.NODE_LIFECYCLE)
        self.assertEqual(operation.status, Task.Status.RUNNING)
        self.assertEqual(
            operation.steps.get(step_name="dispatch_agent_uninstall").status,
            "success",
        )
        self.assertEqual(
            operation.steps.get(step_name="cleanup_node_endpoint").status,
            "running",
        )

    def test_proxy_uninstall_delivery_failure_projects_failed_dispatch(self):
        self.node.role = NodeRole.PROXY
        self.node.save(update_fields=["role", "updated_at"])
        node_task = create_agent_task(
            org=self.org,
            node=self.node,
            kind="agent.uninstall",
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        with (
            patch(
                "apps.node.services.internal.task._node_route_state",
                return_value=_RouteState.ONLINE,
            ),
            patch(
                "apps.node.services.internal.task._send_task_command",
                side_effect=RuntimeError("dispatch unavailable"),
            ),
        ):
            deliver_agent_task(task=node_task)

        node_task.refresh_from_db()
        operation = Task.objects.get(task_type=Task.Type.NODE_LIFECYCLE)
        self.assertEqual(node_task.status, NodeTask.Status.FAILED)
        self.assertEqual(operation.status, Task.Status.FAILED)
        self.assertEqual(float(operation.progress), 35)
        self.assertIn("dispatch unavailable", operation.error_message)
        self.assertEqual(
            operation.steps.get(step_name="dispatch_agent_uninstall").status,
            "failed",
        )
        self.assertEqual(
            operation.steps.get(step_name="cleanup_node_endpoint").status,
            "skipped",
        )

    def test_late_uninstall_success_refreshes_terminal_operation_once(self):
        self.node.role = NodeRole.PROXY
        self.node.save(update_fields=["role", "updated_at"])
        node_task = create_agent_task(
            org=self.org,
            node=self.node,
            kind="agent.uninstall",
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        with (
            patch(
                "apps.node.services.internal.task._node_route_state",
                return_value=_RouteState.ONLINE,
            ),
            patch("apps.node.services.internal.task._send_task_command"),
        ):
            deliver_agent_task(task=node_task)
        complete_task(
            task_id=node_task.id,
            node_id=self.node.id,
            status=NodeTask.Status.FAILED,
            error="callback timed out",
            result={"cleanup_complete": False},
        )
        operation = Task.objects.get(task_type=Task.Type.NODE_LIFECYCLE)
        self.assertEqual(operation.status, Task.Status.FAILED)
        self.assertEqual(
            operation.events.filter(message__startswith="Task finished with status").count(),
            1,
        )

        complete_task(
            task_id=node_task.id,
            node_id=self.node.id,
            status=NodeTask.Status.SUCCESS,
            result={"cleanup_complete": True},
        )

        operation.refresh_from_db()
        self.assertEqual(operation.status, Task.Status.SUCCESS)
        self.assertTrue(operation.result_payload["cleanup_complete"])
        self.assertEqual(operation.result_payload["result"], "success")
        self.assertEqual(
            operation.steps.get(step_name="cleanup_node_endpoint").status,
            "success",
        )
        self.assertEqual(
            operation.events.filter(message__startswith="Task finished with status").count(),
            1,
        )
        self.assertEqual(
            operation.events.filter(
                message="Node removal result reconciled from the authoritative Agent task"
            ).count(),
            1,
        )

    @patch("apps.node.services.internal.node_lifecycle.run_agent_task_async")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_online_remove_dispatches_uninstall(self, _routable, mock_dispatch):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            watchdog_deadline_at=timezone.now(),
        )
        mock_dispatch.return_value = type(
            "Handle",
            (),
            {"task": task, "task_id": str(task.id)},
        )()

        result = start_node_remove(
            org=self.org,
            node=self.node,
            user=self.user,
            triggered_by_task_id=42,
            triggered_by_task_attempt=2,
        )
        self.assertEqual(result["state"], "removing")
        mock_dispatch.assert_called_once()
        self.assertEqual(
            mock_dispatch.call_args.kwargs["payload"]["source_unregister_task_id"],
            42,
        )
        self.assertEqual(
            mock_dispatch.call_args.kwargs["payload"]["source_unregister_attempt"],
            2,
        )

    @patch("apps.node.services.internal.node_lifecycle.validate_agent_upgrade", return_value="1.2.0")
    @patch("apps.node.services.internal.node_lifecycle.run_agent_task_async")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_start_upgrade_dispatches_task(self, _routable, mock_dispatch, _validate):
        self.node.metadata = {"inventory": {"agent_commit": "A" * 40}}
        self.node.save(update_fields=["metadata", "updated_at"])
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={"target_version": "1.2.0"},
            watchdog_deadline_at=timezone.now(),
        )
        mock_dispatch.return_value = type(
            "Handle",
            (),
            {"task": task, "task_id": str(task.id)},
        )()

        result = start_node_upgrade(org=self.org, node=self.node, user=self.user)
        self.assertEqual(result["state"], "upgrading")
        self.assertEqual(result["target_version"], "1.2.0")
        persisted_payload = mock_dispatch.call_args.kwargs["persisted_payload"]
        self.assertEqual(persisted_payload["source_version"], "1.0.0")
        self.assertEqual(persisted_payload["source_commit"], "a" * 40)
        self.assertNotIn("source_version", mock_dispatch.call_args.kwargs["payload"])
        self.assertEqual(
            mock_dispatch.call_args.kwargs["payload"]["min_free_bytes"],
            max(512 * 1024 * 1024, node_conf.UPGRADE_MIN_FREE_BYTES),
        )

    def test_upgrade_lifecycle_keeps_source_version_after_node_updates(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={
                "source_version": "0.2.10",
                "source_commit": "a" * 40,
                "target_version": "0.2.11",
                "target_commit": "b" * 40,
            },
            last_error="Post-upgrade build identity was missing.",
            result={"failure_code": "POST_UPGRADE_BUILD_IDENTITY_MISSING"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        self.node.version = "0.2.11"
        self.node.save(update_fields=["version", "updated_at"])

        lifecycle = _upgrade_lifecycle_payload(
            org=self.org,
            node=self.node,
            task=task,
        )

        self.assertEqual(lifecycle["source_version"], "0.2.10")
        self.assertEqual(lifecycle["current_version"], "0.2.11")
        self.assertEqual(lifecycle["target_version"], "0.2.11")

    def test_upgrade_lifecycle_preserves_local_space_failure_code(self):
        for code in (
            "AGENT_UPGRADE_DISK_SPACE_INSUFFICIENT",
            "AGENT_UPGRADE_DISK_SPACE_UNAVAILABLE",
        ):
            with self.subTest(code=code):
                task = NodeTask.objects.create(
                    organization=self.org, node=self.node, kind="agent.upgrade",
                    status=NodeTask.Status.FAILED,
                    payload={"target_version": "1.2.0"},
                    result={"error_code": code, "old_agent_unchanged": True},
                    last_error=f"{code}: local preflight failed",
                    watchdog_deadline_at=timezone.now(),
                )
                lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=task)
                self.assertEqual(lifecycle["failure_code"], code)

    def test_source_version_falls_back_for_legacy_task(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        self.assertEqual(_source_version_from_task(task), "")
        lifecycle = _upgrade_lifecycle_payload(
            org=self.org,
            node=self.node,
            task=task,
        )
        self.assertEqual(lifecycle["source_version"], "1.0.0")

    def test_stale_failed_upgrade_is_hidden_when_exact_build_is_active(self):
        self.node.status = Node.Status.ACTIVE
        self.node.version = "1.2.0"
        self.node.metadata = {"inventory": {"agent_commit": "a" * 40}}
        self.node.save(update_fields=["status", "version", "metadata", "updated_at"])
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0", "target_commit": "A" * 40},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        self.assertIsNone(
            _upgrade_lifecycle_payload(org=self.org, node=self.node, task=task)
        )

    def test_stale_failed_upgrade_is_visible_if_host_success_lacks_build_evidence(self):
        self.node.status = Node.Status.ACTIVE
        self.node.version = "1.0.0"
        self.node.metadata = {"inventory": {"agent_version": "1.0.0"}}
        self.node.save(update_fields=["status", "version", "metadata", "updated_at"])
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "failure_code": "UPGRADE_VERIFICATION_TIMEOUT",
                "late_result": {
                    "status": "success",
                    "result": {"host_upgrade_status": "success"},
                },
            },
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=task)
        self.assertEqual(lifecycle["state"], "failed")
        self.assertEqual(lifecycle["host_upgrade_status"], "success")
        self.assertEqual(lifecycle["verification_status"], "failed")

    def test_failed_upgrade_remains_visible_when_build_does_not_match(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0", "target_commit": "b" * 40},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = _upgrade_lifecycle_payload(
            org=self.org,
            node=self.node,
            task=task,
        )
        self.assertEqual(lifecycle["state"], "failed")

    def test_legacy_download_error_gets_stable_failure_code(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0"},
            last_error="download stream failed: unexpected EOF",
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = _upgrade_lifecycle_payload(
            org=self.org,
            node=self.node,
            task=task,
        )

        self.assertEqual(
            lifecycle["failure_code"],
            "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED",
        )
        self.assertEqual(task.last_error, "download stream failed: unexpected EOF")

    def test_structured_upgrade_failure_code_takes_precedence(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"target_version": "1.2.0"},
            last_error="download stream failed: unexpected EOF",
            result={"diagnostic_error_code": "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = _upgrade_lifecycle_payload(
            org=self.org,
            node=self.node,
            task=task,
        )

        self.assertEqual(
            lifecycle["failure_code"],
            "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT",
        )

    @patch(
        "apps.node.services.internal.node_lifecycle.agent_release_commit",
        return_value="a" * 40,
    )
    @patch(
        "apps.node.services.internal.node_lifecycle.validate_agent_upgrade",
        return_value="1.0.0",
    )
    def test_already_current_upgrade_repairs_stale_failure_status(
        self,
        _validate,
        _release_commit,
    ):
        from apps.source.constants import SelectableSourceKind
        from apps.source.services.internal.source_pipeline import ensure_pipeline_entry

        self.node.status = Node.Status.DEREGISTRATION_FAILED
        self.node.metadata = {
            "inventory": {
                "agent_version": "1.0.0",
                "agent_commit": "a" * 40,
            }
        }
        self.node.save(update_fields=["status", "metadata", "updated_at"])
        entry = ensure_pipeline_entry(
            organization_id=self.org.id,
            source_kind=SelectableSourceKind.AGENT,
            ref_id=self.node.id,
        )

        result = start_node_upgrade(org=self.org, node=self.node, user=self.user)

        self.assertEqual(result["outcome"], "no_op")
        self.node.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(self.node.status, Node.Status.ACTIVE)
        self.assertEqual(entry.source_status, Node.Status.ACTIVE)

    @patch(
        "apps.node.services.internal.node_lifecycle.agent_release_commit",
        return_value="a" * 40,
    )
    @patch(
        "apps.node.services.internal.node_lifecycle.validate_agent_upgrade",
        return_value="1.0.0",
    )
    @patch("apps.node.services.internal.node_lifecycle.run_agent_task_async")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_already_current_gateway_still_upgrades_unhealthy_sidecar(
        self,
        _routable,
        mock_run,
        _validate,
        _release_commit,
    ):
        from apps.lens_bridge.models import LensGatewayLink

        self.node.role = NodeRole.GATEWAY
        self.node.metadata = {
            "inventory": {
                "agent_version": "1.0.0",
                "agent_commit": "a" * 40,
            }
        }
        self.node.save(update_fields=["role", "metadata", "updated_at"])
        LensGatewayLink.objects.create(
            organization=self.org,
            gateway=self.node,
            owner_user=self.user,
            sidecar_status=LensGatewayLink.SidecarStatus.OFFLINE,
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={"target_version": "1.0.0"},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
        )
        mock_run.return_value = type(
            "Handle",
            (),
            {"task": task, "task_id": str(task.id)},
        )()

        result = start_node_upgrade(org=self.org, node=self.node, user=self.user)

        self.assertEqual(result["state"], "upgrading")
        mock_run.assert_called_once()

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_gateway_upgrade_waits_while_sidecar_progress_advances(self, _routable):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 60
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0"},
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
                "sidecar_progress": {
                    "phase": "download",
                    "bytes_done": 50_000_000,
                    "bytes_total": 300_000_000,
                    "percent": 16,
                    "reported_at": timezone.now().isoformat(),
                },
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertIsNone(summary)
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=task)
        self.assertEqual(lifecycle["phase"], "sidecar_upgrade")
        self.assertEqual(lifecycle["sidecar_progress"]["percent"], 16)
        self.assertEqual(lifecycle["verification_status"], "not_started")

        updated = record_gateway_sidecar_upgrade_progress(
            gateway=self.node,
            progress={"phase": "download", "artifact": "image", "bytes_done": 60_000_000,
                      "bytes_total": 300_000_000, "bytes_per_second": 2_000_000},
        )
        lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=updated)
        self.assertEqual(lifecycle["sidecar_progress"]["artifact"], "image")
        self.assertEqual(lifecycle["sidecar_progress"]["bytes_per_second"], 2_000_000)
        record_gateway_sidecar_upgrade_progress(gateway=self.node, progress={"phase": "reuse_image"})
        updated = record_gateway_sidecar_upgrade_progress(
            gateway=self.node,
            progress={"phase": "install_script", "bytes_done": 8, "bytes_per_second": 2_000_000},
        )
        lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=updated)
        self.assertIs(lifecycle["sidecar_image_reused"], True)
        self.assertNotIn("bytes_per_second", lifecycle["sidecar_progress"])

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_gateway_upgrade_waits_without_progress_until_hard_timeout(self, _routable):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 60
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0"},
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertIsNone(summary)
        self.assertEqual(task.status, NodeTask.Status.RUNNING)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_gateway_upgrade_fails_at_hard_timeout_without_progress(self, _routable):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.GATEWAY_LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 1
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0"},
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.assertEqual((task.result or {}).get("failure_code"), "UPGRADE_VERIFICATION_TIMEOUT")

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_gateway_upgrade_fails_when_sidecar_progress_stalls(self, _routable):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 60
        )
        stalled_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.GATEWAY_SIDECAR_PROGRESS_STALL_SECONDS + 1
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0"},
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
                "sidecar_progress": {
                    "phase": "download",
                    "bytes_done": 10_000_000,
                    "bytes_total": 300_000_000,
                    "percent": 3,
                    "reported_at": stalled_at.isoformat(),
                },
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.assertEqual((task.result or {}).get("failure_code"), "GATEWAY_SIDECAR_PROGRESS_STALLED")

    @patch("apps.node.services.internal.node_workload.get_node_workload_blockers")
    def test_upgrade_blocked_by_workload(self, mock_blockers):
        from apps.node.services.internal.node_workload import NodeWorkloadBlocker

        mock_blockers.return_value = [
            NodeWorkloadBlocker(
                code="backup_running",
                task_uuid="abc",
                task_type="backup",
                label="backup · nightly",
            )
        ]
        with self.assertRaises(NodeLifecycleError) as ctx:
            start_node_upgrade(org=self.org, node=self.node, user=self.user)
        self.assertEqual(ctx.exception.code, "node_workload_active")

    def test_force_gateway_remove_does_not_bypass_knowledge_source_binding(self):
        from apps.lens_bridge.models import LensGatewayLink, LensKnowledgeSource

        gateway = Node.objects.create(
            organization=self.org,
            name="gateway-with-knowledge-source",
            role=NodeRole.GATEWAY,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
        )
        gateway_link = LensGatewayLink.objects.create(
            organization=self.org,
            gateway=gateway,
            owner_user=self.user,
            scope=LensGatewayLink.GatewayScope.USER,
        )
        LensKnowledgeSource.objects.create(
            organization=self.org,
            gateway=gateway,
            gateway_link=gateway_link,
            name="Bound knowledge source",
            source_path="/protected/source",
        )

        with self.assertRaises(NodeLifecycleError) as raised:
            start_node_remove(
                org=self.org,
                node=gateway,
                user=self.user,
                force=True,
            )

        self.assertEqual(raised.exception.code, "node_remove_blocked")
        self.assertTrue(
            any(
                blocker["code"] == "knowledge_source_bound"
                for blocker in raised.exception.blockers
            )
        )
        self.assertFalse(NodeTask.objects.filter(node=gateway).exists())

    def test_preview_gateway_remove_preserves_dependency_blocker_details(self):
        from apps.lens_bridge.models import LensGatewayLink, LensKnowledgeSource

        gateway = Node.objects.create(
            organization=self.org,
            name="gateway-with-knowledge-source",
            role=NodeRole.GATEWAY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
        )
        gateway_link = LensGatewayLink.objects.create(
            organization=self.org,
            gateway=gateway,
            owner_user=self.user,
            scope=LensGatewayLink.GatewayScope.USER,
        )
        LensKnowledgeSource.objects.create(
            organization=self.org,
            gateway=gateway,
            gateway_link=gateway_link,
            name="Bound knowledge source",
            source_path="/protected/source",
        )

        preview = preview_batch_operations(
            org=self.org,
            node_ids=[gateway.id],
            kind="remove",
        )

        self.assertEqual(preview["eligible"], [])
        self.assertEqual(len(preview["skipped_workload"]), 1)
        self.assertEqual(
            preview["skipped_workload"][0]["blockers"][0]["code"],
            "knowledge_source_bound",
        )

    @patch("apps.node.services.internal.node_lifecycle.validate_agent_upgrade", return_value="1.2.0")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_preview_batch_upgrade(self, _routable, _validate):
        preview = preview_batch_operations(
            org=self.org,
            node_ids=[self.node.id],
            kind="upgrade",
        )
        self.assertEqual(len(preview["eligible"]), 1)
        self.assertEqual(preview["eligible"][0]["target_version"], "1.2.0")

    @patch("apps.node.services.internal.node_lifecycle.validate_agent_upgrade", return_value="1.2.0")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_preview_upgrade_defers_aggregate_disk_metrics_to_local_check(self, _routable, _validate):
        for inventory in (
            {"disk_total_bytes": 100 * 1024**3, "disk_free_bytes": 400 * 1024**2},
            {"disk_total_bytes": 100 * 1024**3, "disk_free_bytes": 5 * 1024**3},
            {"disk_total_bytes": 100 * 1024**3, "disk_free_bytes": 0},
            {"storage_inventory_status": "pending", "disk_free_bytes": 0},
            {"disk_total_bytes": "invalid", "disk_free_bytes": "invalid"},
        ):
            for metadata in (inventory, {"inventory": inventory}):
                with self.subTest(metadata=metadata):
                    self.node.metadata = metadata
                    self.node.save(update_fields=["metadata", "updated_at"])
                    preview = preview_batch_operations(
                        org=self.org, node_ids=[self.node.id], kind="upgrade",
                    )
                    self.assertEqual(len(preview["eligible"]), 1)
                    self.assertEqual(preview["skipped_disk_full"], [])

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    @patch("apps.node.services.internal.node_lifecycle.validate_agent_upgrade", return_value="1.2.0")
    def test_preview_batch_upgrade_ignores_missing_disk_metrics(self, _validate, _routable):
        preview = preview_batch_operations(
            org=self.org,
            node_ids=[self.node.id],
            kind="upgrade",
        )

        self.assertEqual(len(preview["eligible"]), 1)
        self.assertEqual(preview["skipped_disk_full"], [])

    def test_upgrade_success_clears_lifecycle_when_version_differs(self):
        """Lifecycle is always cleared on SUCCESS — version was already verified
        by _advance_upgrade_verify before marking the task SUCCESS. A redundant
        post-SUCCESS version check risks false negatives (#639)."""
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.SUCCESS,
            result={"target_version": "1.2.0", "mode": "local_detached"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        with patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True):
            lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertIsNone(lifecycle)

    def test_newer_running_upgrade_replaces_stale_deregistration_failure(self):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.FAILED,
            last_error="Detached uninstall failed.",
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        upgrade = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0"},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)

        self.assertEqual(lifecycle["kind"], "upgrade")
        self.assertEqual(lifecycle["state"], "upgrading")
        self.assertEqual(lifecycle["task_id"], str(upgrade.id))

    def test_successful_newer_upgrade_does_not_reveal_stale_remove_failure(self):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.FAILED,
            last_error="Detached uninstall failed.",
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.SUCCESS,
            result={"target_version": "1.2.0", "mode": "local_detached"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)

        self.assertIsNone(lifecycle)

    def test_newer_remove_replaces_stale_upgrade_failure(self):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            last_error="Upgrade failed.",
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        remove = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)

        self.assertEqual(lifecycle["kind"], "remove")
        self.assertEqual(lifecycle["state"], "removing")
        self.assertEqual(lifecycle["task_id"], str(remove.id))

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_upgrade_success_clears_when_version_matches_despite_stale_ws(self, _routable):
        self.node.version = "1.2.0"
        self.node.save(update_fields=["version"])
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.SUCCESS,
            result={"target_version": "1.2.0", "mode": "local_detached"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertIsNone(lifecycle)

    def test_main_build_version_matches_exact_commit(self):
        self.node.version = "main-123abcd"
        self.assertTrue(
            _version_matches_target(node=self.node, target_version="main-123abcd")
        )

    def test_main_build_version_rejects_different_commit(self):
        self.node.version = "main-7654321"
        self.assertFalse(
            _version_matches_target(node=self.node, target_version="main-123abcd")
        )

    def test_release_version_match_preserves_ordered_semver_behavior(self):
        self.node.version = "1.2.1"
        self.assertTrue(_version_matches_target(node=self.node, target_version="1.2.0"))

    def test_release_identity_requires_target_commit_when_supplied(self):
        self.node.version = "1.2.0"
        self.node.metadata = {"inventory": {"agent_commit": "a" * 40}}
        self.assertTrue(
            _version_matches_target(
                node=self.node,
                target_version="1.2.0",
                target_commit="a" * 40,
            )
        )
        self.assertFalse(
            _version_matches_target(
                node=self.node,
                target_version="1.2.0",
                target_commit="b" * 40,
            )
        )

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_same_version_running_task_not_finalized_on_enrich(self, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0"},
            result={"target_version": "1.0.0", "mode": "local_detached"},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "restarting")

    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_same_version_detached_finalizes_after_reconnect(self, _routable, _session):
        stable_seconds = int(node_conf.UPGRADE_STABLE_SECONDS)
        verify_started = timezone.now() - timezone.timedelta(seconds=stable_seconds + 1)
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0", "target_commit": "a" * 40},
            result={
                "target_version": "1.0.0",
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.0.0",
                "observed_agent_commit": "a" * 40,
                "detached_at": timezone.now().isoformat(),
                "disconnect_observed_at": timezone.now().isoformat(),
                "verify_started_at": verify_started.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.SUCCESS)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_same_version_does_not_verify_before_disconnect(self, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0"},
            result={
                "target_version": "1.0.0",
                "mode": "local_detached",
                "detached_at": timezone.now().isoformat(),
                "verify_started_at": (
                    timezone.now()
                    - timezone.timedelta(seconds=node_conf.UPGRADE_STABLE_SECONDS + 1)
                ).isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        self.assertNotIn("verify_started_at", task.result or {})

    def _ready_expired_upgrade(self, now):
        return NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
            payload={"target_version": "1.2.0", "target_commit": "abc123"},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_at": (now - timezone.timedelta(hours=2)).isoformat(),
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "abc123",
                "observed_capabilities": ["insight_safe_restore_v1"],
            },
            watchdog_deadline_at=now,
        )

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    def test_late_ready_upgrade_finishes_stability_window_after_deadline(self, _session, _route):
        for role in (NodeRole.AGENT, NodeRole.PROXY, NodeRole.GATEWAY):
            with self.subTest(role=role):
                self.node.role = role
                self.node.save(update_fields=["role"])
                now = timezone.now()
                task = self._ready_expired_upgrade(now)
                with patch("apps.node.services.internal.node_lifecycle.timezone", wraps=timezone) as clock:
                    clock.now.return_value = now
                    advance_node_lifecycle(org=self.org, node=self.node)
                    task.refresh_from_db()
                    self.assertEqual(task.status, NodeTask.Status.RUNNING)
                    self.assertEqual(task.result["verify_started_at"], now.isoformat())
                    lifecycle = _upgrade_lifecycle_payload(org=self.org, node=self.node, task=task)
                    self.assertEqual(lifecycle["host_upgrade_status"], "success")
                    self.assertEqual(lifecycle["verification_status"], "verifying")
                    clock.now.return_value += timezone.timedelta(seconds=node_conf.UPGRADE_STABLE_SECONDS)
                    advance_node_lifecycle(org=self.org, node=self.node)
                    task.refresh_from_db()
                    self.assertEqual(task.status, NodeTask.Status.SUCCESS)
                    self.assertTrue(task.result["verified"])
                    self.assertEqual(task.parent_task.result_payload["verification_status"], "verified")

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    def test_session_change_does_not_extend_expired_upgrade_grace(self, session, _route):
        now = timezone.now()
        task = self._ready_expired_upgrade(now)
        with patch("apps.node.services.internal.node_lifecycle.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            advance_node_lifecycle(org=self.org, node=self.node)
            session.return_value = "newer"
            clock.now.return_value += timezone.timedelta(seconds=node_conf.UPGRADE_STABLE_SECONDS)
            record_upgrade_session_observation(
                node_id=self.node.id,
                session_id="newer",
                inventory={"agent_version": "1.2.0", "agent_commit": "abc123"},
            )
            advance_node_lifecycle(org=self.org, node=self.node)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.assertEqual(task.result["failure_code"], "UPGRADE_VERIFICATION_TIMEOUT")
        self.assertEqual(task.result["verify_grace_started_at"], now.isoformat())

    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_upgrade_verify_waits_for_stable_window(self, _routable, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0"},
            result={
                "target_version": "1.0.0",
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.0.0",
                "detached_at": timezone.now().isoformat(),
                "disconnect_observed_at": timezone.now().isoformat(),
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "verifying")

    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_upgrade_verify_starts_clock_on_first_stable_reconnect(self, _routable, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0"},
            result={
                "target_version": "1.0.0",
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.0.0",
                "detached_at": timezone.now().isoformat(),
                "disconnect_observed_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        self.assertIn("verify_started_at", task.result or {})
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "verifying")

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_upgrade_verify_clears_clock_when_ws_drops(self, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0"},
            result={
                "target_version": "1.0.0",
                "mode": "local_detached",
                "detached_at": timezone.now().isoformat(),
                "disconnect_observed_at": timezone.now().isoformat(),
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        task.refresh_from_db()
        self.assertNotIn("verify_started_at", task.result or {})
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "restarting")

    def test_upgrade_session_observation_uses_dispatch_baseline(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"pre_upgrade_session_id": "old"},
            result={"mode": "local_detached"},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
        )
        task.refresh_from_db()
        self.assertEqual(task.result["detached_session_id"], "old")
        self.assertEqual(task.result["reconnect_session_id"], "new")
        self.node.refresh_from_db()
        self.assertEqual(self.node.status, Node.Status.VERIFICATION_PENDING)

        task.result["verify_started_at"] = timezone.now().isoformat()
        task.save(update_fields=["result"])
        record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={
                "agent_version": "1.2.0",
                "agent_commit": "A" * 40,
                "capabilities": ["insight_safe_restore_v1"],
            },
        )
        task.refresh_from_db()
        self.assertEqual(task.result["inventory_session_id"], "new")
        self.assertEqual(task.result["observed_agent_version"], "1.2.0")
        self.assertEqual(task.result["observed_agent_commit"], "a" * 40)
        self.assertEqual(task.result["observed_capabilities"], ["insight_safe_restore_v1"])
        self.assertNotIn("verify_started_at", task.result)

    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    def test_gateway_upgrade_requires_safe_restore_capability(
        self, _routable, _session
    ):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.0.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.0.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": [],
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        self.assertFalse(_upgrade_verify_ready(node=self.node, task=task))
        failure_code, _message = _upgrade_timeout_failure(node=self.node, task=task)
        self.assertEqual(failure_code, "POST_UPGRADE_CAPABILITY_TIMEOUT")
        task.result["observed_capabilities"] = ["insight_safe_restore_v1"]
        task.save(update_fields=["result", "updated_at"])
        self.assertTrue(_upgrade_verify_ready(node=self.node, task=task))

    def test_repeated_upgrade_session_observation_repairs_stale_node_status(self):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"pre_upgrade_session_id": "old"},
            result={
                "mode": "local_detached",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.0.0",
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        self.node.status = Node.Status.UPGRADING
        self.node.save(update_fields=["status", "updated_at"])

        changed = record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={"agent_version": "1.0.0"},
        )

        self.assertFalse(changed)
        self.node.refresh_from_db()
        self.assertEqual(self.node.status, Node.Status.VERIFICATION_PENDING)

    def test_repeated_session_inventory_does_not_erase_build_commit(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        changed = record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={"agent_version": "1.2.0"},
        )

        task.refresh_from_db()
        self.assertFalse(changed)
        self.assertEqual(task.result["observed_agent_commit"], "a" * 40)
        self.assertIn("verify_started_at", task.result)

    def test_same_session_heartbeat_capabilities_do_not_reset_verify_clock(self):
        started = timezone.now().isoformat()
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": [
                    "cache_management_v1",
                    "insight_safe_restore_v1",
                ],
                "verify_started_at": started,
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        changed = record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={"capabilities": ["insight_safe_restore_v1"]},
        )

        task.refresh_from_db()
        self.assertFalse(changed)
        self.assertEqual(task.result["observed_agent_version"], "1.2.0")
        self.assertEqual(
            task.result["observed_capabilities"],
            ["cache_management_v1", "insight_safe_restore_v1"],
        )
        self.assertEqual(task.result["verify_started_at"], started)

    def test_same_session_inventory_capability_can_complete_without_clock_reset(self):
        started = timezone.now().isoformat()
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": ["insight_safe_restore_v1"],
                "verify_started_at": started,
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        changed = record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={
                "agent_version": "1.2.0",
                "agent_commit": "a" * 40,
                "capabilities": [
                    "cache_management_v1",
                    "insight_safe_restore_v1",
                ],
            },
        )

        task.refresh_from_db()
        self.assertTrue(changed)
        self.assertEqual(
            task.result["observed_capabilities"],
            ["cache_management_v1", "insight_safe_restore_v1"],
        )
        self.assertEqual(task.result["verify_started_at"], started)

    def test_same_session_build_change_still_resets_verify_clock(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "b" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": ["insight_safe_restore_v1"],
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={
                "agent_version": "1.2.0",
                "agent_commit": "b" * 40,
                "capabilities": ["insight_safe_restore_v1"],
            },
        )

        task.refresh_from_db()
        self.assertEqual(task.result["observed_agent_commit"], "b" * 40)
        self.assertNotIn("verify_started_at", task.result)

    def test_same_session_material_capability_change_resets_verify_clock(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": [
                    "cache_management_v1",
                    "insight_safe_restore_v1",
                ],
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={
                "agent_version": "1.2.0",
                "agent_commit": "a" * 40,
                "capabilities": ["cache_management_v1"],
            },
        )

        task.refresh_from_db()
        self.assertEqual(task.result["observed_capabilities"], ["cache_management_v1"])
        self.assertNotIn("verify_started_at", task.result)

    def test_new_session_does_not_inherit_previous_inventory_capabilities(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "a" * 40,
                "observed_capabilities": [
                    "cache_management_v1",
                    "insight_safe_restore_v1",
                ],
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="newer",
            inventory={
                "agent_version": "1.2.0",
                "agent_commit": "a" * 40,
                "capabilities": ["insight_safe_restore_v1"],
            },
        )

        task.refresh_from_db()
        self.assertEqual(task.result["inventory_session_id"], "newer")
        self.assertEqual(
            task.result["observed_capabilities"],
            ["insight_safe_restore_v1"],
        )
        self.assertNotIn("verify_started_at", task.result)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=True)
    @patch("apps.node.services.internal.node_lifecycle._current_agent_session", return_value="new")
    def test_grace_survives_same_session_heartbeat_capability_drop(self, _session, _route):
        now = timezone.now()
        task = self._ready_expired_upgrade(now)
        task.result["observed_capabilities"] = [
            "cache_management_v1",
            "insight_safe_restore_v1",
        ]
        task.save(update_fields=["result", "updated_at"])
        with patch("apps.node.services.internal.node_lifecycle.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            advance_node_lifecycle(org=self.org, node=self.node)
            task.refresh_from_db()
            self.assertEqual(task.result["verify_grace_started_at"], now.isoformat())
            record_upgrade_session_observation(
                node_id=self.node.id,
                session_id="new",
                inventory={"capabilities": ["insight_safe_restore_v1"]},
            )
            clock.now.return_value += timezone.timedelta(
                seconds=node_conf.UPGRADE_STABLE_SECONDS
            )
            advance_node_lifecycle(org=self.org, node=self.node)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.SUCCESS)
        self.assertTrue(task.result["verified"])

    def test_upgrade_disconnect_projects_restarting(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={
                "mode": "local_detached",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "verify_started_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        changed = record_upgrade_disconnect(node_id=self.node.id)

        self.assertTrue(changed)
        task.refresh_from_db()
        self.assertNotIn("verify_started_at", task.result)
        self.node.refresh_from_db()
        self.assertEqual(self.node.status, Node.Status.RESTARTING)

    def test_upgrade_session_observation_does_not_mutate_terminal_task(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.FAILED,
            payload={"pre_upgrade_session_id": "old"},
            result={
                "mode": "local_detached",
                "failure_code": "AGENT_RECONNECT_TIMEOUT",
                "lifecycle_terminal_sealed": True,
            },
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        changed = record_upgrade_session_observation(
            node_id=self.node.id,
            session_id="new",
            inventory={"agent_version": "1.0.0"},
        )

        task.refresh_from_db()
        self.assertFalse(changed)
        self.assertNotIn("reconnect_session_id", task.result or {})
        self.assertNotIn("inventory_session_id", task.result or {})

    def test_upgrade_timeout_reports_missing_session_build_commit(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
            },
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        with (
            patch(
                "apps.node.services.internal.node_lifecycle._current_agent_session",
                return_value="new",
            ),
            patch(
                "apps.node.services.internal.node_lifecycle.agent_ws_routable",
                return_value=True,
            ),
        ):
            code, _message = _upgrade_timeout_failure(node=self.node, task=task)

        self.assertEqual(code, "POST_UPGRADE_BUILD_IDENTITY_MISSING")

    def test_upgrade_timeout_reports_explicit_commit_mismatch(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={"target_version": "1.2.0", "target_commit": "a" * 40},
            result={
                "mode": "local_detached",
                "host_upgrade_status": "success",
                "detached_session_id": "old",
                "reconnect_session_id": "new",
                "inventory_session_id": "new",
                "observed_agent_version": "1.2.0",
                "observed_agent_commit": "b" * 40,
            },
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        with (
            patch(
                "apps.node.services.internal.node_lifecycle._current_agent_session",
                return_value="new",
            ),
            patch(
                "apps.node.services.internal.node_lifecycle.agent_ws_routable",
                return_value=True,
            ),
        ):
            code, _message = _upgrade_timeout_failure(node=self.node, task=task)

        self.assertEqual(code, "TARGET_BUILD_MISMATCH")

    @patch(
        "apps.node.services.internal.task.redis_store.get_agent_session",
        return_value="new",
    )
    def test_upgrade_dispatch_refreshes_stale_baseline(self, _session):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.PENDING,
            payload={"pre_upgrade_session_id": "old"},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        _capture_upgrade_session_baseline(task=task)

        task.refresh_from_db()
        self.assertEqual(task.payload["pre_upgrade_session_id"], "new")

    def test_upgrade_target_identity_comes_from_persisted_payload(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            payload={
                "target_version": "1.2.0",
                "target_commit": "a" * 40,
            },
            result={
                "target_version": "9.9.9",
                "target_commit": "b" * 40,
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        self.assertEqual(_target_version_from_task(task), "1.2.0")
        self.assertEqual(_target_commit_from_task(task), "a" * 40)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_remove_does_not_finalize_from_ws_disconnect_alone(self, _routable):
        detached_at = timezone.now() - timezone.timedelta(seconds=35)
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        self.assertIsNone(summary)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["phase"], "waiting_for_completion")
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    def test_remove_fails_when_completion_callback_times_out(self):
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 1
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.node.refresh_from_db()
        self.assertIsNone(summary)
        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.assertIn("timed out", task.last_error)
        self.assertFalse(self.node.is_deleted)

    def test_force_remove_purges_after_completion_callback_timeout(self):
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 1
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            payload={"force_cleanup": True},
            result={
                "mode": "local_detached",
                "detached_at": detached_at.isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.node.refresh_from_db()
        self.assertTrue(summary.get("purged"))
        self.assertEqual(task.status, NodeTask.Status.SUCCESS)
        self.assertFalse(task.result["cleanup_complete"])
        self.assertEqual(task.result["outcome"], "force_cleanup_success")
        self.assertTrue(task.result["completion_timed_out_at"])
        self.assertNotIn("completion_received_at", task.result)
        self.assertTrue(self.node.is_deleted)

    def test_force_gateway_timeout_records_unverified_agent_and_sidecar(self):
        self.node.role = NodeRole.GATEWAY
        self.node.save(update_fields=["role", "updated_at"])
        detached_at = timezone.now() - timezone.timedelta(
            seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 1
        )
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            payload={"force_cleanup": True},
            result={"mode": "local_detached", "detached_at": detached_at.isoformat()},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        advance_node_lifecycle(org=self.org, node=self.node, user=self.user)

        task.refresh_from_db()
        self.assertEqual(
            task.result["retained_resources"],
            ["unverified_agent_installation", "unverified_lensnode_sidecar"],
        )

    @patch("apps.node.tasks.lifecycle.advance_node_lifecycle_for_node.apply_async")
    def test_detached_remove_queues_callback_timeout_verification(self, apply_async):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            result={
                "mode": "local_detached",
                "detached_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        queued = queue_detached_remove_verification(node_task=task)

        self.assertTrue(queued)
        apply_async.assert_called_once_with(
            kwargs={"node_id": self.node.id},
            countdown=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS + 1,
        )

    @patch("apps.source.tasks.source_unregister.queue_source_unregister_task")
    def test_failed_remove_immediately_queues_source_unregister_parent(
        self,
        queue_parent,
    ):
        for status in (
            NodeTask.Status.FAILED,
            NodeTask.Status.TIMEOUT,
            NodeTask.Status.CANCELED,
        ):
            with self.subTest(status=status):
                task = NodeTask.objects.create(
                    organization=self.org,
                    node=self.node,
                    kind="agent.uninstall",
                    status=status,
                    payload={"source_unregister_task_id": 42},
                    watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
                    correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
                    correlation_id=f"remove:{self.node.id}",
                )

                queued = queue_detached_remove_verification(node_task=task)

                self.assertTrue(queued)
                queue_parent.assert_called_once_with(task_id=42)
                queue_parent.reset_mock()

    @patch("apps.source.tasks.source_unregister.queue_source_unregister_task")
    def test_successful_remove_waits_for_signed_completion_callback(self, queue_parent):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.SUCCESS,
            payload={"source_unregister_task_id": 42},
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )

        queued = queue_detached_remove_verification(node_task=task)

        self.assertFalse(queued)
        queue_parent.assert_not_called()

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_pending_remove_does_not_finalize_when_ws_gone(self, _routable):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.PENDING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        summary = advance_node_lifecycle(org=self.org, node=self.node, user=self.user)
        self.assertIsNone(summary)
        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.PENDING)
        self.node.refresh_from_db()
        self.assertFalse(self.node.is_deleted)

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_upgrade_active_detached_task_shows_restarting_when_ws_gone(self, _routable):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={
                "target_version": "1.2.0",
                "mode": "local_detached",
                "detached_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "restarting")

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_running_without_detached_marker_stays_upgrading(self, _routable):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={"target_version": "1.2.0"},
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "upgrading")

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_upgrade_download_progress_is_projected_without_sensitive_fields(
        self, _routable
    ):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.RUNNING,
            result={
                "target_version": "1.2.0",
                "last_progress": {
                    "phase": "download",
                    "download": {
                        "state": "downloading",
                        "downloaded_bytes": 1024,
                        "total_bytes": 4096,
                        "attempt": 1,
                        "max_attempts": 3,
                        "signed_url": "https://example.invalid/?token=secret",
                    },
                },
            },
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )

        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)

        self.assertEqual(lifecycle["state"], "upgrading")
        self.assertEqual(lifecycle["phase"], "download")
        self.assertEqual(lifecycle["download"]["downloaded_bytes"], 1024)
        self.assertNotIn("signed_url", lifecycle["download"])

    @patch("apps.node.services.internal.node_lifecycle.agent_ws_routable", return_value=False)
    def test_remove_active_detached_shows_removing_before_finalize_window(self, _routable):
        NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.uninstall",
            status=NodeTask.Status.RUNNING,
            result={
                "mode": "local_detached",
                "detached_at": timezone.now().isoformat(),
            },
            watchdog_deadline_at=timezone.now() + timezone.timedelta(hours=1),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"remove:{self.node.id}",
        )
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "removing")

    def test_complete_task_running_extends_watchdog_for_detached(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.PENDING,
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        before = timezone.now()
        updated = complete_task(
            task_id=task.id,
            node_id=self.node.id,
            status="running",
            result={
                "mode": "local_detached",
                "target_version": "1.2.0",
            },
        )
        self.assertEqual(updated.status, NodeTask.Status.RUNNING)
        self.assertGreater(
            updated.watchdog_deadline_at,
            before + timezone.timedelta(seconds=node_conf.TASK_WATCHDOG_SECONDS),
        )
        self.assertIn("detached_at", updated.result or {})

    def test_upgrade_handoff_progress_keeps_detached_watchdog(self):
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="agent.upgrade",
            status=NodeTask.Status.PENDING,
            watchdog_deadline_at=timezone.now(),
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=f"upgrade:{self.node.id}",
        )
        before = timezone.now()
        updated = record_task_progress(
            task_id=task.id,
            node_id=self.node.id,
            progress={"phase": "running", "status": "running", "mode": "local_detached", "target_version": "1.2.0"},
        )
        self.assertEqual(updated.status, NodeTask.Status.RUNNING)
        self.assertEqual(updated.result["mode"], "local_detached")
        self.assertEqual(updated.result["target_version"], "1.2.0")
        self.assertIn("detached_at", updated.result)
        self.assertGreater(
            updated.watchdog_deadline_at,
            before + timezone.timedelta(seconds=node_conf.TASK_WATCHDOG_SECONDS),
        )


class UpgradeFailureCodeTests(SimpleTestCase):
    def test_structured_download_failure_survives_generic_host_failure_envelope(self):
        task = NodeTask(last_error="download stream failed: unexpected EOF")

        self.assertEqual(
            _upgrade_failure_code(
                task=task,
                result={
                    "failure_code": "HOST_UPGRADE_FAILED",
                    "error_code": "AGENT_PACKAGE_DOWNLOAD_RETRY_EXHAUSTED",
                    "host_error": "download stream failed: unexpected EOF",
                },
            ),
            "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED",
        )

    def test_structured_download_failure_codes_use_user_facing_categories(self):
        task = NodeTask(last_error="")
        for code in (
            "AGENT_PACKAGE_DOWNLOAD_STREAM_FAILED",
            "AGENT_PACKAGE_DOWNLOAD_NO_PROGRESS",
            "AGENT_PACKAGE_DOWNLOAD_RETRY_EXHAUSTED",
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"error_code": code},
                    ),
                    "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED",
                )
        self.assertEqual(
            _upgrade_failure_code(
                task=task,
                result={"error_code": "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT"},
            ),
            "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT",
        )

    def test_non_string_agent_error_codes_preserve_existing_fallback(self):
        for agent_code in (None, [], {}, ["unexpected"], {"code": "unknown"}, 42, False):
            for message, expected in (
                ("", None),
                ("download stream failed: unexpected EOF", "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED"),
            ):
                with self.subTest(agent_code=agent_code, message=message):
                    task = NodeTask(last_error=message)
                    self.assertEqual(
                        _upgrade_failure_code(
                            task=task, result={"error_code": agent_code},
                        ),
                        expected,
                    )

    def test_installer_failure_survives_legacy_host_envelope(self):
        task = NodeTask(kind="agent.upgrade", last_error="local installer failed")
        for code in node_conf.UPGRADE_INSTALLER_ERRORS:
            with self.subTest(code=code):
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"failure_code": "HOST_UPGRADE_FAILED", "error_code": code},
                    ),
                    code,
                )
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"failure_code": "PRIMARY_FAILURE", "error_code": code},
                    ),
                    "PRIMARY_FAILURE",
                )

    def test_disk_error_codes_keep_existing_diagnostic_precedence(self):
        task = NodeTask(last_error="")
        for code in (
            "AGENT_UPGRADE_DISK_SPACE_INSUFFICIENT",
            "AGENT_UPGRADE_DISK_SPACE_UNAVAILABLE",
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    _upgrade_failure_code(task=task, result={"error_code": code}),
                    code,
                )
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"failure_code": "HOST_UPGRADE_FAILED", "error_code": code},
                    ),
                    code,
                )
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"failure_code": "PRIMARY_FAILURE", "error_code": code},
                    ),
                    "PRIMARY_FAILURE",
                )
                self.assertEqual(
                    _upgrade_failure_code(
                        task=task,
                        result={"diagnostic_error_code": "PRIMARY_DIAGNOSTIC", "error_code": code},
                    ),
                    "PRIMARY_DIAGNOSTIC",
                )
