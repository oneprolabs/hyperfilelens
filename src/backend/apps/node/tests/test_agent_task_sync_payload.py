"""Synchronous payload protection does not implicitly authorize task redelivery."""

from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.node.api.serializers.node_task import NodeTaskSerializer
from apps.node.models import Node, NodeTask
from apps.node.services.internal.agent_task import (
    AgentTaskSyncResult,
    run_agent_task_sync,
)
from apps.node.services.internal.task import (
    _resolve_task_delivery_payload,
    protect_task_delivery_payload,
    redeliver_pending_agent_task,
)
from apps.source.models import SourceResource
from apps.source.services.internal.nas_agent import dispatch_nas_agent_task


class AgentTaskSyncPayloadTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="sync-payload", name="Sync payload")
        self.node = Node.objects.create(
            organization=self.org,
            name="Sync payload agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            last_seen_at=timezone.now(),
        )
        self.sent = []
        self.route = self.enterContext(
            patch(
                "apps.node.services.internal.task._node_route_state",
                return_value="online",
            )
        )
        self.send = self.enterContext(
            patch(
                "apps.node.services.internal.task._send_task_command",
                side_effect=lambda *, task: self.sent.append(deepcopy(task.payload)),
            )
        )
        self.enterContext(patch("apps.node.services.internal.task._sync_task_info"))
        self.enterContext(
            patch("apps.node.services.internal.task.redis_store.push_task_stream")
        )
        self.enterContext(
            patch(
                "apps.node.services.internal.agent_task.redis_store.task_stream_waiter",
                return_value=nullcontext(True),
            )
        )
        self.wait = self.enterContext(
            patch(
                "apps.node.services.internal.agent_task._wait_for_agent_task",
                side_effect=self._complete,
            )
        )

    def _complete(self, *, task_id, **_kwargs):
        task = NodeTask.objects.get(pk=task_id)
        if task.status == NodeTask.Status.RUNNING:
            task.status = NodeTask.Status.SUCCESS
            task.save(update_fields=["status"])
        return AgentTaskSyncResult(task=task, stream_message=None, timed_out=False)

    def _dispatch(self, *, persisted_payload=None):
        return run_agent_task_sync(
            org=self.org,
            node_id=self.node.pk,
            kind="snapshot.browse",
            payload={
                "repository": {
                    "id": 71,
                    "type": "s3",
                    "kopia_password": "sync-repository-secret",
                },
                "snapshot_id": "snapshot-object",
                "path": "docs",
            },
            persisted_payload=persisted_payload,
            correlation_type="protection.snapshot_browser",
            correlation_id="1",
        )

    def test_sync_dispatch_encrypts_full_payload_without_exposing_it_in_api(self):
        summary = {"snapshot_id": "snapshot-object", "path": "docs"}
        original = deepcopy(summary)
        outcome = self._dispatch(persisted_payload=summary)

        self.assertTrue(outcome.ok)
        task = NodeTask.objects.get(pk=outcome.task_id)
        self.assertEqual(summary, original)
        self.assertEqual(task.payload["path"], "docs")
        self.assertNotIn("repository", task.payload)
        self.assertNotIn("sync-repository-secret", str(task.payload))
        self.assertIn("_delivery_secret", task.payload)
        runtime = _resolve_task_delivery_payload(task.payload)
        self.assertEqual(runtime["repository"]["id"], 71)
        self.assertEqual(runtime["kopia_cache_size_mb"], 8192)
        self.assertEqual(self.sent, [runtime])
        # Neither plaintext credentials nor encrypted command blobs are API data.
        serialized = str(NodeTaskSerializer(task).data)
        self.assertNotIn("sync-repository-secret", serialized)
        self.assertNotIn(task.payload["_delivery_secret"]["ciphertext"], serialized)

    def test_explicit_empty_summary_still_encrypts_the_execution_payload(self):
        outcome = self._dispatch(persisted_payload={})

        task = NodeTask.objects.get(pk=outcome.task_id)
        self.assertIn("_delivery_secret", task.payload)
        self.assertNotIn("sync-repository-secret", str(task.payload))
        self.assertEqual(self.sent[0]["repository"]["id"], 71)

    def test_call_without_summary_keeps_original_dispatch_contract(self):
        outcome = run_agent_task_sync(
            org=self.org,
            node_id=self.node.pk,
            kind="explorer.list",
            payload={"path": "/data"},
        )

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.task.payload, {"path": "/data"})
        self.assertEqual(self.sent, [{"path": "/data"}])

    def test_nas_sync_dispatch_delivers_password_without_persisting_plaintext(self):
        self.node.role = Node.Role.PROXY
        self.node.save(update_fields=["role"])
        for operation, correlation_type in (
            ("test", "source.connection_test"),
            ("mount", "source.mount"),
            ("unmount", "source.unmount"),
        ):
            with self.subTest(operation=operation):
                outcome = dispatch_nas_agent_task(
                    node=self.node,
                    kind=f"nas.{operation}",
                    payload={
                        "protocol": "smb",
                        "server": "nas.test",
                        "username": "backup",
                        "password": "sync-nas-secret",
                    },
                    correlation_type=correlation_type,
                    correlation_id="1",
                )

                self.assertTrue(outcome.ok)
                task = NodeTask.objects.get(pk=outcome.task_id)
                self.assertNotIn("sync-nas-secret", str(task.payload))
                self.assertIn("_delivery_secret", task.payload)
                self.assertEqual(self.sent[-1]["nas"]["password"], "sync-nas-secret")
                self.assertEqual(self.sent[-1]["password"], "sync-nas-secret")

    def test_unmanaged_summary_keeps_request_scoped_reconnect_failure(self):
        self.route.return_value = "reconnecting"
        with patch(
            "apps.node.services.internal.task._schedule_agent_task_redelivery"
        ) as schedule:
            outcome = self._dispatch(
                persisted_payload={"snapshot_id": "snapshot-object"}
            )

        self.assertFalse(outcome.ok)
        self.assertFalse(outcome.timed_out)
        self.assertEqual(outcome.task.status, NodeTask.Status.FAILED)
        self.assertIn("reconnecting", outcome.task.last_error)
        schedule.assert_not_called()
        self.send.assert_not_called()

        self.route.return_value = "online"
        task = redeliver_pending_agent_task(task_id=outcome.task_id)
        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.send.assert_not_called()
        task.refresh_from_db()
        self.assertNotIn("sync-repository-secret", str(task.payload))

    def test_nas_reconnect_does_not_queue_mount_or_unmount(self):
        self.node.role = Node.Role.PROXY
        self.node.save(update_fields=["role"])
        self.route.return_value = "reconnecting"
        for operation, correlation_type in (
            ("test", "source.connection_test"),
            ("mount", "source.mount"),
            ("unmount", "source.unmount"),
        ):
            with (
                self.subTest(operation=operation),
                patch(
                    "apps.node.services.internal.task._schedule_agent_task_redelivery"
                ) as schedule,
            ):
                outcome = dispatch_nas_agent_task(
                    node=self.node,
                    kind=f"nas.{operation}",
                    payload={"protocol": "smb", "password": "sync-nas-secret"},
                    correlation_type=correlation_type,
                    correlation_id="1",
                )

                self.assertEqual(outcome.task.status, NodeTask.Status.FAILED)
                self.assertFalse(outcome.timed_out)
                self.assertIn("_delivery_secret", outcome.task.payload)
                self.assertNotIn("sync-nas-secret", str(outcome.task.payload))
                schedule.assert_not_called()
        self.send.assert_not_called()

    def test_nas_rebind_cannot_replay_an_old_proxy_command(self):
        self.node.role = Node.Role.PROXY
        self.node.save(update_fields=["role"])
        replacement = Node.objects.create(
            organization=self.org,
            name="Replacement proxy",
            role=Node.Role.PROXY,
            availability=Node.Availability.ONLINE,
        )
        source = SourceResource.objects.create(
            organization=self.org,
            name="NAS source",
            resource_type="nas",
            bound_node=self.node,
        )

        def rebind_while_waiting(*, task_id, **_kwargs):
            SourceResource.objects.filter(pk=source.pk).update(bound_node=replacement)
            self.route.return_value = "online"
            task = redeliver_pending_agent_task(task_id=task_id)
            return AgentTaskSyncResult(task=task, stream_message=None, timed_out=False)

        self.wait.side_effect = rebind_while_waiting
        for operation in ("mount", "unmount"):
            SourceResource.objects.filter(pk=source.pk).update(bound_node=self.node)
            self.route.return_value = "reconnecting"
            with (
                self.subTest(operation=operation),
                patch(
                    "apps.node.services.internal.task._schedule_agent_task_redelivery"
                ) as schedule,
            ):
                outcome = dispatch_nas_agent_task(
                    node=self.node,
                    kind=f"nas.{operation}",
                    payload={
                        "resource_id": source.pk,
                        "protocol": "smb",
                        "password": "sync-nas-secret",
                    },
                    correlation_type=f"source.{operation}",
                    correlation_id=str(source.pk),
                )

                source.refresh_from_db()
                self.assertEqual(source.bound_node_id, replacement.pk)
                self.assertEqual(outcome.task.node_id, self.node.pk)
                self.assertEqual(outcome.task.status, NodeTask.Status.FAILED)
                schedule.assert_not_called()
        self.send.assert_not_called()

    def test_corrupt_envelope_fails_closed_without_sending_a_command(self):
        payload = protect_task_delivery_payload(
            delivery_payload={"password": "sync-secret"},
            persisted_payload={"path": "/data"},
        )
        payload["_delivery_secret"]["ciphertext"] = "invalid"
        task = NodeTask.objects.create(
            organization=self.org,
            node=self.node,
            kind="explorer.list",
            payload=payload,
            status=NodeTask.Status.PENDING,
            watchdog_deadline_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        with patch("apps.node.services.internal.task.redis_store.push_task_stream"):
            task = redeliver_pending_agent_task(task_id=task.pk)

        self.assertEqual(task.status, NodeTask.Status.FAILED)
        self.assertIn("envelope cannot be decrypted", task.last_error)
        self.send.assert_not_called()

    def test_terminal_encrypted_tasks_are_not_redelivered(self):
        outcome = self._dispatch(persisted_payload={})
        self.send.reset_mock()
        for status in (
            NodeTask.Status.SUCCESS,
            NodeTask.Status.FAILED,
            NodeTask.Status.CANCELED,
            NodeTask.Status.TIMEOUT,
        ):
            with self.subTest(status=status):
                NodeTask.objects.filter(pk=outcome.task_id).update(status=status)
                task = redeliver_pending_agent_task(task_id=outcome.task_id)
                self.assertEqual(task.status, status)
        self.send.assert_not_called()
