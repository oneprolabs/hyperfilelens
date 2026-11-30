"""Exercise lifecycle watchdog selection against real JSON database lookups."""

from copy import deepcopy
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.node import conf as node_conf
from apps.node.models import Node, NodeTask
from apps.node.models.base import NodeRole
from apps.node.services.internal.node_lifecycle import (
    _active_lifecycle_task,
    compute_node_lifecycle,
)
from apps.node.services.internal.node_lifecycle_task import (
    create_node_upgrade_operation_task,
)
from apps.node.services.internal.task import (
    project_node_lifecycle_task,
    sweep_watchdog_timeouts,
)
from apps.task.models import Task

_TASK_SERVICE = "apps.node.services.internal.task"


class LifecycleWatchdogTests(TestCase):
    def setUp(self) -> None:
        self.org = Organization.objects.create(
            key="lifecycle-watchdog", name="Lifecycle Watchdog",
        )
        self.node = Node.objects.create(
            organization=self.org,
            name="watchdog-proxy",
            role=NodeRole.PROXY,
            status=Node.Status.UPGRADING,
            availability=Node.Availability.ONLINE,
            version="0.3.16",
        )
        self.now = timezone.now()
        self.activity = self.start_patch(
            f"{_TASK_SERVICE}.redis_store.get_task_uplink_activities",
            return_value={},
        )
        self.start_patch(f"{_TASK_SERVICE}.redis_store.get_redis", return_value=None)
        self.start_patch(f"{_TASK_SERVICE}.redis_store.set_task_info")
        self.stream = self.start_patch(f"{_TASK_SERVICE}.redis_store.push_task_stream")
        self.cancel = self.start_patch(f"{_TASK_SERVICE}._send_cancel_command")

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def task(self, **overrides) -> NodeTask:
        values = {
            "organization": self.org,
            "node": self.node,
            "kind": "agent.upgrade",
            "correlation_type": node_conf.LIFECYCLE_CORRELATION_TYPE,
            "correlation_id": f"upgrade:{self.node.pk}",
            "status": NodeTask.Status.RUNNING,
            "payload": {"source_version": "0.3.16", "target_version": "0.3.17"},
            "dispatched_at": self.now - timezone.timedelta(days=2),
            "last_progress_at": self.now - timezone.timedelta(days=2),
            "delivery_attempt_count": 1,
            "watchdog_deadline_at": self.now - timezone.timedelta(days=2),
        }
        values.update(overrides)
        return NodeTask.objects.create(**values)

    def test_default_sweep_includes_missing_and_non_detached_json_paths(self) -> None:
        for kind in ("agent.upgrade", "agent.uninstall"):
            for result in (
                {},
                {"last_progress": {}},
                {"mode": "foreground"},
                {"last_progress": {"mode": "foreground"}},
                {"last_progress": {"phase": "prepare"}},
                {"mode": None},
                {"last_progress": None},
                {"last_progress": {"mode": None}},
                {"mode": None, "last_progress": {"mode": "foreground"}},
            ):
                with self.subTest(kind=kind, result=result):
                    task = self.task(kind=kind, result=deepcopy(result))

                    self.assertEqual(sweep_watchdog_timeouts(), 1)

                    task.refresh_from_db()
                    self.assertEqual(task.status, NodeTask.Status.TIMEOUT)

    def test_default_sweep_excludes_either_detached_marker(self) -> None:
        tasks = [
            self.task(kind=kind, result=deepcopy(result))
            for kind in ("agent.upgrade", "agent.uninstall")
            for result in (
                {"mode": "local_detached"},
                {"last_progress": {"mode": "local_detached"}},
                {"mode": "local_detached", "last_progress": {"mode": "foreground"}},
                {"mode": "foreground", "last_progress": {"mode": "local_detached"}},
            )
        ]

        self.assertEqual(sweep_watchdog_timeouts(), 0)

        self.activity.assert_called_once_with(task_ids=[])
        self.cancel.assert_not_called()
        for task in tasks:
            task.refresh_from_db()
            self.assertEqual(task.status, NodeTask.Status.RUNNING)

    def test_detached_tasks_do_not_consume_the_sweep_limit(self) -> None:
        self.task(
            result={"mode": "local_detached"},
            watchdog_deadline_at=self.now - timezone.timedelta(days=3),
        )
        expired = self.task()

        self.assertEqual(sweep_watchdog_timeouts(limit=1), 1)

        self.activity.assert_called_once_with(task_ids=[str(expired.pk)])
        expired.refresh_from_db()
        self.assertEqual(expired.status, NodeTask.Status.TIMEOUT)

    def test_custom_queryset_still_skips_detached_tasks_under_lock(self) -> None:
        task = self.task(result={"last_progress": {"mode": "local_detached"}})

        self.assertEqual(
            sweep_watchdog_timeouts(queryset=NodeTask.objects.filter(pk=task.pk)), 0,
        )

        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        self.cancel.assert_not_called()

    def test_non_lifecycle_task_keeps_the_generic_watchdog(self) -> None:
        task = self.task(
            kind="agent.ping",
            correlation_type="",
            result={"mode": "local_detached"},
        )

        self.assertEqual(sweep_watchdog_timeouts(), 1)

        task.refresh_from_db()
        self.assertEqual(task.last_error, "watchdog timeout (no progress)")

    def test_future_terminal_and_deleted_tasks_are_unchanged(self) -> None:
        tasks = [
            self.task(watchdog_deadline_at=self.now + timezone.timedelta(hours=1)),
            self.task(status=NodeTask.Status.SUCCESS),
            self.task(status=NodeTask.Status.CANCELED),
            self.task(is_deleted=True),
        ]
        statuses = [task.status for task in tasks]

        self.assertEqual(sweep_watchdog_timeouts(), 0)

        for task, status in zip(tasks, statuses):
            task.refresh_from_db()
            self.assertEqual(task.status, status)
        self.cancel.assert_not_called()

    def test_unaccepted_ack_command_stays_with_delivery_reconciliation(self) -> None:
        task = self.task(
            kind="nas.test",
            correlation_type="source.connection_probe",
            status=NodeTask.Status.PENDING,
        )

        self.assertEqual(sweep_watchdog_timeouts(), 0)

        task.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.PENDING)
        self.cancel.assert_not_called()

    def test_timeout_converges_node_and_operation_with_retry_guidance(self) -> None:
        task = self.task()
        parent = create_node_upgrade_operation_task(
            node_task=task, target_version="0.3.17",
        )
        project_node_lifecycle_task(node_task=task)
        parent.refresh_from_db()
        self.assertEqual(parent.status, Task.Status.RUNNING)

        self.assertEqual(sweep_watchdog_timeouts(), 1)

        task.refresh_from_db()
        parent.refresh_from_db()
        self.node.refresh_from_db()
        self.assertEqual(task.status, NodeTask.Status.TIMEOUT)
        self.assertEqual(self.node.status, Node.Status.UPGRADE_FAILED)
        self.assertEqual(self.node.version, "0.3.16")
        self.assertEqual(parent.status, Task.Status.TIMEOUT)
        self.assertIsNotNone(parent.finished_at)
        self.assertEqual(parent.error_code, "AGENT_UPGRADE_PROGRESS_TIMEOUT")
        self.assertEqual(
            task.last_error,
            "Timed out waiting for upgrade progress. Please retry the upgrade.",
        )
        lifecycle = compute_node_lifecycle(org=self.org, node=self.node)
        self.assertEqual(lifecycle["state"], "failed")
        self.assertEqual(lifecycle["failure_code"], "AGENT_UPGRADE_PROGRESS_TIMEOUT")
        self.assertIsNone(_active_lifecycle_task(org=self.org, node=self.node))
        self.assertEqual(Node.objects.count(), 1)
        self.assertEqual(NodeTask.objects.count(), 1)
        self.cancel.assert_called_once()

        previous_updated_at = task.updated_at
        self.assertEqual(sweep_watchdog_timeouts(), 0)
        task.refresh_from_db()
        self.assertEqual(task.updated_at, previous_updated_at)
        self.cancel.assert_called_once()
        self.stream.assert_called_once()

    def test_download_stall_retains_its_specific_diagnostic(self) -> None:
        task = self.task(result={
            "last_progress": {
                "phase": "download",
                "download": {"state": "waiting_for_data", "downloaded_bytes": 1024},
            },
        })

        self.assertEqual(sweep_watchdog_timeouts(), 1)

        task.refresh_from_db()
        self.assertEqual(
            task.result["diagnostic_error_code"],
            "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT",
        )

    def test_queued_result_keeps_its_existing_projection_grace(self) -> None:
        task = self.task()
        self.activity.return_value = {
            str(task.pk): {
                "message_type": "task.result",
                "received_at": timezone.now().timestamp(),
            },
        }

        self.assertEqual(sweep_watchdog_timeouts(), 0)

        task.refresh_from_db()
        self.assertGreater(task.watchdog_deadline_at, timezone.now())
        self.assertEqual(task.status, NodeTask.Status.RUNNING)
        self.cancel.assert_not_called()

    def test_stale_queued_result_keeps_ack_timeout_diagnostic(self) -> None:
        task = self.task()
        self.activity.return_value = {
            str(task.pk): {
                "message_type": "task.result",
                "received_at": (
                    self.now - timezone.timedelta(
                        seconds=node_conf.TASK_RESULT_UPLINK_PROJECTION_GRACE_SECONDS + 1,
                    )
                ).timestamp(),
            },
        }

        self.assertEqual(sweep_watchdog_timeouts(), 1)

        task.refresh_from_db()
        self.assertEqual(task.result["diagnostic_error_code"], "RESULT_ACK_TIMEOUT")
        self.assertEqual(task.last_error, "result acknowledgement timeout")
