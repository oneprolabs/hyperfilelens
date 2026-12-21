from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.node.models import Node
from apps.source.models import SourceUnregisterDispatch
from apps.source.services.internal.backup_source_delete import queue_delete_backup_sources
from apps.source.services.internal.source_unregister_dispatch import dispatch_due_source_unregisters
from apps.task.models import Task


class SourceUnregisterDispatchTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(key="unregister-dispatch", name="Dispatch")
        self.source = Node.objects.create(organization=self.org, name="Linux source", role=Node.Role.AGENT)
        self.source_ids = [f"agent:{self.source.pk}"]

    def test_handoff_is_durable_idempotent_and_retries_until_worker_acknowledgement(self):
        response = queue_delete_backup_sources(org=self.org, ids=self.source_ids, idempotency_key="initial-dispatch")
        replay = queue_delete_backup_sources(org=self.org, ids=self.source_ids, idempotency_key="initial-dispatch")
        task_id = response["task_id"]
        self.assertEqual(replay["task_id"], task_id)
        self.assertEqual(SourceUnregisterDispatch.objects.count(), 1)
        task = Task.objects.get(pk=task_id)
        self.assertEqual(task.status, Task.Status.PENDING)
        self.assertIsNone(task.started_at)

        def make_due():
            SourceUnregisterDispatch.objects.filter(task_id=task_id).update(
                next_attempt_at=timezone.now() - timedelta(seconds=1),
            )

        with patch(
            "apps.source.services.internal.source_unregister_dispatch._publish_initial_unregister",
            side_effect=[OSError("Broker unavailable"), None, None],
        ) as publish:
            self.assertEqual(dispatch_due_source_unregisters(), {"published": 0, "failed": 1})
            self.assertTrue(SourceUnregisterDispatch.objects.filter(task=task).exists())
            self.assertEqual(dispatch_due_source_unregisters(), {"published": 0, "failed": 0})
            make_due()
            self.assertEqual(dispatch_due_source_unregisters(), {"published": 1, "failed": 0})
            self.assertTrue(SourceUnregisterDispatch.objects.filter(task=task).exists())
            make_due()
            self.assertEqual(dispatch_due_source_unregisters(), {"published": 1, "failed": 0})
            self.assertEqual(publish.call_count, 3)
            publish.assert_called_with(task_id)

    def test_dispatch_creation_failure_rolls_back_task(self):
        with patch.object(SourceUnregisterDispatch.objects, "create", side_effect=RuntimeError("Storage error")):
            with self.assertRaisesRegex(RuntimeError, "Storage error"):
                queue_delete_backup_sources(org=self.org, ids=self.source_ids)
        self.assertFalse(Task.objects.filter(organization_id=self.org.id, task_type=Task.Type.SOURCE_UNREGISTER).exists())
        self.assertFalse(SourceUnregisterDispatch.objects.exists())
