from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TestCase

from apps.alert.constants import AlertSeverity, AlertType, PolicyScope, ResourceType
from apps.alert.models import AlertPolicy, AlertRecord
from apps.alert.services.internal.lifecycle import _publish_in_app
from apps.alert.services.internal.task_events import handle_task_event
from apps.iam.models import Organization
from apps.storage.repositories.models import Repository, RepositoryExecutionTarget, RepositoryTask
from apps.storage.services.internal.repository_operations import (
    create_repository_operation_task,
    discover_repository_execution_targets,
)
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    mark_repository_location_ownership_verified,
    reserve_repository_location,
)
from apps.task.models import Task


class TaskAlertLinkTests(SimpleTestCase):
    def test_only_active_backup_subscription_alert_links_to_task(self):
        task_uuid = uuid4()
        alert = SimpleNamespace(
            id=1, organization_id=2, type=AlertType.TASK, title="Task failed",
            resource_name="", message="Subscription expired", resource_type="task", severity="warning",
            metadata={"task_type": "backup", "error_code": "SUBSCRIPTION.RECOVERY_ONLY", "task_uuid": str(task_uuid)},
        )
        with patch("apps.alert.services.internal.lifecycle.publish_to_org_members_after_commit") as publish:
            _publish_in_app(alert, resolved=False)
            self.assertEqual(publish.call_args.kwargs["target_url"], f"/ops/tasks?taskUuid={task_uuid}")
            _publish_in_app(alert, resolved=True)
            self.assertEqual(publish.call_args.kwargs["target_url"], "/ops/alerts")
            alert.metadata["task_uuid"] = "invalid"
            _publish_in_app(alert, resolved=False)
            self.assertEqual(publish.call_args.kwargs["target_url"], "/ops/alerts")


class TaskTargetSelectionTests(TestCase):
    """Selected task rules must not silently behave as All rules."""

    def setUp(self):
        self.org = Organization.objects.create(key="task-targets", name="Task Targets")
        self.selected = Task.objects.create(
            organization_id=self.org.pk,
            task_type=Task.Type.BACKUP,
            status=Task.Status.FAILED,
            display_name="Selected backup",
        )
        self.other = Task.objects.create(
            organization_id=self.org.pk,
            task_type=Task.Type.BACKUP,
            status=Task.Status.FAILED,
            display_name="Unselected backup",
        )

    @patch("apps.alert.services.internal.lifecycle.send_notification")
    def test_selected_tasks_match_database_ids_and_legacy_uuids(self, _send):
        identifiers = (
            self.selected.pk,
            str(self.selected.pk),
            str(self.selected.task_uuid),
        )
        for identifier in identifiers:
            with self.subTest(identifier=repr(identifier)):
                policy = AlertPolicy.objects.create(
                    organization=self.org,
                    name="Selected backup failures",
                    type=AlertType.TASK,
                    severity=AlertSeverity.WARNING,
                    resource_type=ResourceType.TASK,
                    scope=PolicyScope.SELECTED,
                    resource_ids=[identifier],
                    trigger_rule={"task_type": "backup", "event_type": "task_failed"},
                )

                handle_task_event(self.selected)
                handle_task_event(self.other)

                self.assertEqual(
                    list(AlertRecord.objects.filter(policy_id=policy.pk).values_list(
                        "resource_id", flat=True,
                    )),
                    [str(self.selected.pk)],
                )

    @patch("apps.alert.services.internal.lifecycle.send_notification")
    def test_empty_selected_task_rule_does_not_match_any_task(self, send):
        policy = AlertPolicy.objects.create(
            organization=self.org,
            name="No selected tasks",
            type=AlertType.TASK,
            severity=AlertSeverity.WARNING,
            resource_type=ResourceType.TASK,
            scope=PolicyScope.SELECTED,
            resource_ids=[],
            trigger_rule={"task_type": "backup", "event_type": "task_failed"},
        )

        handle_task_event(self.selected)
        handle_task_event(self.other)

        self.assertFalse(AlertRecord.objects.filter(policy_id=policy.pk).exists())
        send.assert_not_called()


class RepositoryTaskAlertTests(TestCase):
    def test_repository_task_alert_policy_filters_operation_type(self):
        org = Organization.objects.create(key="repository-alert-org", name="Repository Alert Org")
        repository = Repository.objects.create(
            organization_id=org.id,
            name="alert-repository",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_bucket="alert-bucket",
        )
        reserve_repository_location(repository)
        mark_repository_location_owned(repository)
        mark_repository_location_ownership_verified(repository)
        discover_repository_execution_targets()
        repository_task = create_repository_operation_task(
            target_id=RepositoryExecutionTarget.objects.get(repository=repository).id,
            operation_type=RepositoryTask.OperationType.MAINTENANCE_FULL,
        )
        repository_task.task.status = Task.Status.FAILED
        repository_task.task.error_message = "maintenance failed"
        repository_task.task.save(update_fields=["status", "error_message", "updated_at"])
        matching = AlertPolicy.objects.create(
            organization=org,
            name="Full maintenance failures",
            type=AlertType.TASK,
            severity="warning",
            enabled=True,
            resource_type=ResourceType.TASK,
            scope="all",
            trigger_rule={
                "task_type": Task.Type.REPOSITORY_OPERATION,
                "operation_type": RepositoryTask.OperationType.MAINTENANCE_FULL,
                "event_type": "task_failed",
            },
        )
        AlertPolicy.objects.create(
            organization=org,
            name="Quick maintenance failures",
            type=AlertType.TASK,
            severity="warning",
            enabled=True,
            resource_type=ResourceType.TASK,
            scope="all",
            trigger_rule={
                "task_type": Task.Type.REPOSITORY_OPERATION,
                "operation_type": RepositoryTask.OperationType.MAINTENANCE_QUICK,
                "event_type": "task_failed",
            },
        )

        handle_task_event(repository_task.task)

        alerts = AlertRecord.objects.filter(organization=org)
        self.assertEqual(alerts.count(), 1)
        self.assertEqual(alerts.get().policy_id, matching.id)
        self.assertEqual(alerts.get().metadata["operation_type"], "maintenance.full")

    def test_platform_owned_task_policy_fires_for_tenant_task(self):
        from common.resource_scope import ResourceScope

        org = Organization.objects.create(key="platform-task-alert-org", name="Platform Task Alert Org")
        task = Task.objects.create(
            organization_id=org.id,
            task_type=Task.Type.BACKUP,
            status=Task.Status.FAILED,
            display_name="Backup aimychats.com",
            error_message="Agent source is offline.",
        )
        platform_policy = AlertPolicy.objects.create(
            organization=None,
            owner_scope=ResourceScope.PLATFORM,
            name="Platform backup failures",
            type=AlertType.TASK,
            severity="warning",
            enabled=True,
            resource_type=ResourceType.TASK,
            scope="all",
            trigger_rule={
                "task_type": Task.Type.BACKUP,
                "event_type": "task_failed",
            },
        )

        handle_task_event(task)

        alert = AlertRecord.objects.get(policy_id=platform_policy.id)
        self.assertEqual(alert.owner_scope, ResourceScope.PLATFORM)
        self.assertIsNone(alert.organization_id)
        self.assertEqual(alert.metadata["task_type"], Task.Type.BACKUP)
        self.assertEqual(alert.title, "Task failed: Backup aimychats.com")
        self.assertEqual(alert.resource_name, "Backup aimychats.com")
        self.assertEqual(alert.message, "Agent source is offline.")
