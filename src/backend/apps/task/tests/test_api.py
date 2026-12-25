from decimal import Decimal
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.iam.models import Membership, Organization
from apps.protection.models import BackupSourceSnapshot, BackupSourceSnapshotDirectory
from apps.restore.models import RestoreRecord
from apps.storage.repositories.models import Repository, RepositoryTask
from apps.task.api.serializers.task import TaskSerializer, TaskStepInputSerializer
from apps.task.models import Task, TaskEvent, TaskResource, TaskStep
from apps.task.services.interface import (
    cancel_task,
    complete_task,
    create_task,
    retry_task,
)
from common.errors import AppError


class TaskStepInputSerializerTests(SimpleTestCase):
    def test_progress_uses_decimal_bounds_and_default(self):
        default_serializer = TaskStepInputSerializer(data={"step_name": "snapshot"})
        self.assertTrue(default_serializer.is_valid(), default_serializer.errors)
        self.assertEqual(default_serializer.validated_data["progress"], Decimal("0.00"))

        for value, expected in (("0", Decimal("0.00")), ("100", Decimal("100.00"))):
            with self.subTest(value=value):
                serializer = TaskStepInputSerializer(
                    data={"step_name": "snapshot", "progress": value}
                )
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertEqual(serializer.validated_data["progress"], expected)

    def test_progress_rejects_values_outside_decimal_bounds(self):
        for value in ("-0.01", "100.01"):
            with self.subTest(value=value):
                serializer = TaskStepInputSerializer(
                    data={"step_name": "snapshot", "progress": value}
                )
                self.assertFalse(serializer.is_valid())
                self.assertIn("progress", serializer.errors)


class TaskApiTests(TestCase):
    def setUp(self):
        from common.extension_spi import clear_providers_for_tests, restore_providers_for_tests

        # These exercise the Community generic task API. Enterprise grants
        # and business-specific task gates have separate governance tests.
        previous = clear_providers_for_tests()
        self.addCleanup(restore_providers_for_tests, previous)
        self.client = APIClient()
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="task-api@test.local",
            email="task-api@test.local",
            password="test-pass",
        )
        self.org = Organization.objects.create(
            key="task-test-org", name="Task Test Org"
        )
        Membership.objects.create(
            user=self.user,
            organization=self.org,
            role=Membership.Role.ADMIN,
        )
        self.client.force_authenticate(user=self.user)

    def _headers(self, org: Organization | None = None):
        return {"HTTP_X_ORG_KEY": (org or self.org).key}

    def test_serializer_exposes_sanitized_terminal_error_contract(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Failed backup",
            status=Task.Status.FAILED,
            error_code="BACKUP_SOURCE_READ_FAILED",
            error_message="password=secret-value",
            result_payload={
                "failure_details": {"category": "source_read_failed", "count": 1},
                "suggestions": [{"code": "retry", "detail": "Retry after password=secret-value"}],
                "authorization": "Bearer secret-token",
                "endpoint": "https://storage.example.test/upload?access_key=query-secret&retry=1",
            },
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["task_uuid"], str(task.task_uuid))
        self.assertNotIn("secret-value", str(contract))
        self.assertNotIn("secret-token", str(data))
        self.assertNotIn("query-secret", str(data))

    def test_serializer_keeps_skipped_items_out_of_fatal_entities(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Backup with skipped items",
            status=Task.Status.FAILED,
            error_code="KOPIA_PROCESS_DIED",
            error_message="Backup processing failed: Device or resource busy.",
            result_payload={
                "terminal_failure": {
                    "error_code": "KOPIA_PROCESS_DIED",
                    "message": "Backup processing failed: Device or resource busy.",
                },
                "skipped_details": {
                    "category": "source_items_skipped",
                    "count": 1,
                    "items": [{
                        "path": "Documents and Settings",
                        "error": "permission denied",
                        "disposition": "skipped",
                    }],
                },
            },
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(contract["entities"], [])
        self.assertEqual(
            contract["skipped_items"]["items"][0]["path"],
            "Documents and Settings",
        )

    def test_backup_quota_failure_suggests_reviewing_resource_usage(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Quota backup failure",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_EXCEEDED",
            error_message="Personal backup storage quota exhausted.",
            result_payload={
                "error_meta": {
                    "scope": "personal_subscription",
                    "quota_type": "max_storage_bytes",
                    "used": 1_151_951_612,
                    "limit": 50 * 10**9,
                },
            },
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(
            contract["suggestions"][0]["code"],
            "review_personal_backup_storage",
        )
        self.assertNotIn("administrator", contract["suggestions"][0]["detail"].lower())

    def test_backup_quota_failure_omits_precheck_reason_and_keeps_assignment_guidance(self):
        personal = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Personal quota backup failure",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_EXCEEDED",
            error_message="Personal backup storage quota exhausted.",
            result_payload={
                "error_meta": {
                    "scope": "personal_subscription",
                    "quota_type": "max_storage_bytes",
                    "used": 1_151_951_612,
                    "limit": 50 * 10**9,
                },
                "failure_details": {"category": "backup_precheck_failed"},
            },
        )
        personal_contract = TaskSerializer(personal).data["error_details"]
        self.assertEqual(
            [reason["code"] for reason in personal_contract["reasons"]],
            ["SUBSCRIPTION.QUOTA_EXCEEDED"],
        )
        assigned = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Assigned quota backup failure",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_EXCEEDED",
            error_message="Personal Edition user quota would be exceeded.",
            result_payload={
                "error_meta": {
                    "scope": "organization_user",
                    "quota_type": "max_storage_bytes",
                },
            },
        )
        assigned_contract = TaskSerializer(assigned).data["error_details"]
        self.assertEqual(
            assigned_contract["suggestions"][0]["code"],
            "review_user_resource_usage",
        )
        organization = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Organization usage unavailable",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
            error_message="Quota usage cannot be measured completely.",
            result_payload={
                "error_meta": {
                    "scope": "organization",
                    "quota_type": "max_storage_bytes",
                },
                "failure_details": {"category": "backup_precheck_failed"},
            },
        )
        organization_contract = TaskSerializer(organization).data["error_details"]
        self.assertEqual(
            [reason["code"] for reason in organization_contract["reasons"]],
            ["SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE"],
        )
        self.assertEqual(
            organization_contract["suggestions"][0]["code"],
            "review_backup_diagnostics",
        )
        organization_quota = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Organization quota backup failure",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_EXCEEDED",
            error_message="Organization quota is full.",
            result_payload={
                "error_meta": {
                    "scope": "organization",
                    "quota_type": "max_storage_bytes",
                },
            },
        )
        self.assertEqual(
            TaskSerializer(organization_quota).data["error_details"]["suggestions"][0]["code"],
            "review_backup_diagnostics",
        )
        recovery = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Personal recovery backup failure",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.RECOVERY_ONLY",
            error_message="New personal backups are paused while the subscription is expired.",
            result_payload={
                "error_meta": {
                    "scope": "personal_subscription",
                    "quota_type": "max_storage_bytes",
                },
            },
        )
        self.assertEqual(
            TaskSerializer(recovery).data["error_details"]["suggestions"][0]["code"],
            "review_personal_subscription",
        )
        unavailable = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Personal usage unavailable",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
            error_message="Personal backup storage usage is not yet available.",
            result_payload={"error_meta": {"quota_type": "max_storage_bytes"}},
        )
        self.assertEqual(
            TaskSerializer(unavailable).data["error_details"]["suggestions"][0]["code"],
            "retry_backup_storage_usage",
        )
        unavailable_scoped = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Personal usage unavailable with scope",
            status=Task.Status.FAILED,
            error_code="SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
            error_message="Personal backup storage usage is not yet available.",
            result_payload={"error_meta": {
                "scope": "personal_subscription",
                "quota_type": "max_storage_bytes",
                "user_id": 11,
            }},
        )
        self.assertEqual(
            TaskSerializer(unavailable_scoped).data["error_details"]["suggestions"][0]["code"],
            "retry_backup_storage_usage",
        )

    def test_backup_unknown_failure_uses_backup_specific_fallback_suggestion(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Unknown backup failure",
            status=Task.Status.FAILED,
            error_code="KOPIA_PROCESS_DIED",
            error_message="Backup processing failed.",
            result_payload={},
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(
            contract["suggestions"][0]["code"],
            "review_backup_diagnostics",
        )

    def test_serializer_omits_clean_success_contract(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Clean backup",
            status=Task.Status.SUCCESS,
            result_payload={"outcome": "success"},
        )
        self.assertIsNone(TaskSerializer(task).data["error_details"])

    def test_serializer_produces_error_details_for_failed_repository_operation(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Create repository: test-repo",
            status=Task.Status.FAILED,
            error_code="STORAGE.S3_VALIDATION_FAILED",
            error_message="Object storage validation failed.",
            result_payload={
                "summary": "Repository creation failed",
                "reasons": [
                    "Object storage validation failed. Check the connection settings and IAM permissions, then try again."
                ],
                "resolutions": [
                    "Open the repository form and verify the S3 connection settings, IAM permissions, and bucket access, then retry."
                ],
                "technical_detail": {
                    "repo_type": "s3",
                    "provider": "aws",
                    "endpoint": "s3.amazonaws.com",
                    "bucket": "test-bucket",
                },
            },
        )
        TaskResource.objects.create(
            task=task,
            resource_type=TaskResource.Type.REPOSITORY,
            resource_id=1,
            is_primary=True,
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertIsNotNone(contract)
        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["outcome"], "failed")
        self.assertEqual(contract["task_uuid"], str(task.task_uuid))
        self.assertIsNotNone(contract["summary"])
        self.assertNotEqual(contract["summary"], "")
        self.assertGreater(len(contract["reasons"]), 0)
        self.assertGreater(len(contract["suggestions"]), 0)
        self.assertIsNotNone(contract["technical_detail"])
        self.assertNotEqual(contract["technical_detail"], {})

    def test_controller_interruption_uses_recovery_guidance_not_repository_configuration(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Full maintenance",
            status=Task.Status.FAILED,
            error_code="CONTROL_PLANE_RESTART_INTERRUPTED",
            error_message="Controller repository maintenance lost its execution heartbeat.",
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(
            contract["suggestions"],
            [{
                "code": "recover_controller_interruption",
                "detail": "recover_controller_interruption",
            }],
        )

    def test_managed_authorization_denial_does_not_recommend_restart_recovery(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Quick maintenance",
            status=Task.Status.FAILED,
            error_code="MANAGED_REPOSITORY_AUTHORIZATION_LOST",
            error_message="Managed repository execution authorization is no longer valid.",
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(contract["reasons"][0]["code"], task.error_code)
        self.assertEqual(
            contract["suggestions"][0]["code"], "review_managed_repository_authorization",
        )

    def test_repository_timeout_separates_legacy_reason_from_guidance(self):
        legacy_message = (
            "Repository maintenance exceeded its execution time limit. Check "
            "the repository owner's activity and storage connectivity before retrying."
        )
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Quick maintenance",
            status=Task.Status.FAILED,
            error_code="REPOSITORY_OPERATION_TIMEOUT",
            error_message=legacy_message,
        )
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(contract["reasons"], [{
            "code": "REPOSITORY_OPERATION_TIMEOUT",
            "detail": "Repository maintenance did not finish within the execution time limit.",
        }])
        self.assertEqual(contract["suggestions"][0]["code"], "investigate_repository_timeout")
        task.refresh_from_db()
        self.assertEqual(task.error_message, legacy_message)
        task.error_message = "Repository maintenance exceeded its execution time limit. Last progress: compacting indexes."
        self.assertEqual(
            TaskSerializer(task).data["error_details"]["reasons"][0]["detail"],
            task.error_message,
        )

    def test_repository_agent_route_failure_uses_connectivity_guidance(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Full maintenance",
            status=Task.Status.FAILED,
            error_code="REPOSITORY_OPERATION_FAILED",
            error_message="agent websocket is not routable",
        )
        data = TaskSerializer(task).data
        self.assertEqual(data["error_details"]["reasons"], [{
            "code": "repository_host_unreachable",
            "detail": "The maintenance command could not be sent because the host connection is unavailable.",
        }])
        self.assertEqual(
            data["error_details"]["suggestions"][0]["code"],
            "reconnect_repository_host",
        )
        self.assertEqual(data["error_message"], "agent websocket is not routable")
        self.assertEqual(data["error_code"], "REPOSITORY_OPERATION_FAILED")
        task.refresh_from_db()
        self.assertEqual(task.error_message, "agent websocket is not routable")
        task.error_message = "Repository location ownership requires verification."
        contract = TaskSerializer(task).data["error_details"]
        self.assertEqual(contract["reasons"][0]["detail"], task.error_message)
        self.assertEqual(contract["suggestions"][0]["code"], "review_repository_operation")

    def test_repository_connection_role_uses_binding_and_recorded_owner(self):
        for repo_type, bind_type, bind_id, owner_id, expected_role in [
            ("nas", "proxy", 29, 29, "proxy"),
            ("proxy_fs", "proxy", 29, 29, "proxy"),
            ("proxy_fs", None, 29, 29, "proxy"),
            ("nas", None, None, 47, "backup_host"),
            ("nas", "proxy", 29, 47, "host"),
        ]:
            with self.subTest(repo_type=repo_type, bind_type=bind_type, owner_id=owner_id):
                repository = Repository.objects.create(
                    organization_id=self.org.id,
                    name="Misleading proxy or backup name",
                    repo_type=repo_type,
                    bind_node_type=bind_type,
                    bind_node_id=bind_id,
                )
                task = Task.objects.create(
                    organization_id=self.org.id,
                    task_type=Task.Type.REPOSITORY_OPERATION,
                    display_name="Full maintenance",
                    status=Task.Status.FAILED,
                    error_code="REPOSITORY_OPERATION_FAILED",
                    error_message="agent websocket is not routable",
                )
                RepositoryTask.objects.create(
                    task=task,
                    repository=repository,
                    operation_type="maintenance.full",
                    owner_type="node",
                    owner_node_id=owner_id,
                    owner_identity=f"maintenance@node-{owner_id}",
                )
                contract = TaskSerializer(task).data["error_details"]
                self.assertEqual(
                    contract["reasons"][0]["code"],
                    f"repository_{expected_role}_unreachable",
                )
                self.assertEqual(
                    contract["suggestions"][0]["code"],
                    f"reconnect_repository_{expected_role}",
                )
                self.assertNotIn("Agent", contract["reasons"][0]["detail"])

    def test_statistics_honors_task_type_and_created_range(self):
        now = timezone.now()
        recent_restore = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.RESTORE,
            display_name="Recent restore",
            status=Task.Status.SUCCESS,
        )
        recent_failure = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.RESTORE,
            display_name="Recent failed restore",
            status=Task.Status.FAILED,
        )
        old_restore = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.RESTORE,
            display_name="Old restore",
            status=Task.Status.SUCCESS,
        )
        Task.objects.filter(pk=recent_restore.pk).update(
            created_at=now - timedelta(hours=1)
        )
        Task.objects.filter(pk=recent_failure.pk).update(
            created_at=now - timedelta(hours=2)
        )
        Task.objects.filter(pk=old_restore.pk).update(
            created_at=now - timedelta(days=2)
        )
        Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Recent backup",
            status=Task.Status.SUCCESS,
        )

        response = self.client.get(
            "/api/v1/tasks/statistics/",
            {
                "task_type": Task.Type.RESTORE,
                "created_after": (now - timedelta(hours=24)).isoformat(),
            },
            follow=True,
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.data["total"], 2)
        self.assertEqual(response.data["success"], 1)
        self.assertEqual(response.data["failed"], 1)
        self.assertEqual(response.data["by_task_type"], {Task.Type.RESTORE: 2})

    def test_list_and_statistics_honor_finished_range_and_terminal_only(self):
        now = timezone.now()
        completed_success = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Completed successfully",
            status=Task.Status.SUCCESS,
            finished_at=now - timedelta(hours=2),
        )
        completed_timeout = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Completed with timeout",
            status=Task.Status.TIMEOUT,
            finished_at=now - timedelta(hours=3),
        )
        Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Still running",
            status=Task.Status.RUNNING,
        )
        Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Completed yesterday",
            status=Task.Status.SUCCESS,
            finished_at=now - timedelta(days=2),
        )

        params = {
            "finished_after": (now - timedelta(days=1)).isoformat(),
            "finished_before": now.isoformat(),
            "terminal_only": "true",
        }
        listing = self.client.get(
            "/api/v1/tasks/", params, follow=True, **self._headers()
        )
        self.assertEqual(listing.status_code, status.HTTP_200_OK, listing.content)
        self.assertEqual(listing.data["data"]["pagination"]["total"], 2)
        self.assertEqual(
            {row["task_uuid"] for row in listing.data["data"]["list"]},
            {str(completed_success.task_uuid), str(completed_timeout.task_uuid)},
        )

        statistics = self.client.get(
            "/api/v1/tasks/statistics/",
            params,
            follow=True,
            **self._headers(),
        )
        self.assertEqual(statistics.status_code, status.HTTP_200_OK, statistics.content)
        self.assertEqual(statistics.data["total"], 2)
        self.assertEqual(statistics.data["success"], 1)
        self.assertEqual(statistics.data["timeout"], 1)
        self.assertEqual(statistics.data["running"], 0)

    def test_statistics_reports_all_task_statuses(self):
        for task_status in (
            Task.Status.PENDING,
            Task.Status.RUNNING,
            Task.Status.SUCCESS,
            Task.Status.FAILED,
            Task.Status.CANCELLED,
            Task.Status.TIMEOUT,
        ):
            Task.objects.create(
                organization_id=self.org.id,
                task_type=Task.Type.BACKUP,
                display_name=f"{task_status} task",
                status=task_status,
            )

        response = self.client.get(
            "/api/v1/tasks/statistics/",
            follow=True,
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.data["total"], 6)
        self.assertEqual(response.data["running"], 1)
        self.assertEqual(response.data["success"], 1)
        self.assertEqual(response.data["failed"], 1)
        self.assertEqual(response.data["cancelled"], 1)
        self.assertEqual(response.data["timeout"], 1)
        self.assertEqual(response.data["by_status"][Task.Status.PENDING], 1)

    def test_create_task_persists_after_listing_refresh(self):
        response = self.client.post(
            "/api/v1/tasks/",
            {
                "task_type": Task.Type.BACKUP,
                "display_name": "Daily backup",
                "trigger_type": Task.TriggerType.MANUAL,
                "request_payload": {"source": "backup-source-1"},
                "resources": [
                    {
                        "resource_type": TaskResource.Type.BACKUP_SOURCE,
                        "resource_subtype": "agent",
                        "resource_id": 1,
                        "is_primary": True,
                    },
                    {
                        "resource_type": TaskResource.Type.REPOSITORY,
                        "resource_id": 2,
                    },
                ],
                "steps": [
                    {"step_name": "snapshot"},
                    {"step_name": "upload"},
                    {"step_name": "finalize"},
                ],
            },
            format="json",
            **self._headers(),
        )

        self.assertEqual(
            response.status_code, status.HTTP_201_CREATED, response.content
        )
        task_uuid = response.data["task_uuid"]

        listing = self.client.get("/api/v1/tasks/", **self._headers())
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        rows = listing.data["data"]["list"]
        self.assertIn(task_uuid, [row["task_uuid"] for row in rows])

        detail = self.client.get(f"/api/v1/tasks/{task_uuid}/", **self._headers())
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["display_name"], "Daily backup")
        self.assertEqual(len(detail.data["resources"]), 2)
        source_resource = next(
            row
            for row in detail.data["resources"]
            if row["resource_type"] == TaskResource.Type.BACKUP_SOURCE
        )
        self.assertEqual(source_resource["resource_subtype"], "agent")
        self.assertTrue(source_resource["is_primary"])
        self.assertEqual(detail.data["primary_resource"]["resource_id"], 1)
        repository_resource = next(
            row
            for row in detail.data["resources"]
            if row["resource_type"] == TaskResource.Type.REPOSITORY
        )
        self.assertEqual(repository_resource["resource_id"], 2)
        self.assertFalse(repository_resource["is_primary"])
        self.assertEqual(len(detail.data["steps"]), 3)
        task = Task.objects.get(task_uuid=task_uuid)
        first_step = task.steps.get(step_name="snapshot")
        self.assertEqual(
            TaskEvent.objects.get(task=task, message="Task created").step_id,
            first_step.id,
        )

        filtered = self.client.get(
            "/api/v1/tasks/?resource_type=backup_source&resource_subtype=agent&resource_id=1",
            **self._headers(),
        )
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertIn(
            task_uuid, [row["task_uuid"] for row in filtered.data["data"]["list"]]
        )

    def test_create_task_rejects_multiple_primary_resources(self):
        response = self.client.post(
            "/api/v1/tasks/",
            {
                "task_type": Task.Type.BACKUP,
                "display_name": "Invalid task",
                "resources": [
                    {
                        "resource_type": TaskResource.Type.BACKUP_SOURCE,
                        "resource_id": 1,
                        "is_primary": True,
                    },
                    {
                        "resource_type": TaskResource.Type.REPOSITORY,
                        "resource_id": 2,
                        "is_primary": True,
                    },
                ],
            },
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["data"]["errors"][0]["field"], "resources")

    def test_create_task_rejects_domain_managed_types(self):
        for task_type in (
            Task.Type.RESTORE,
            Task.Type.INSIGHT_WORKSPACE_RESTORE,
            Task.Type.NODE_LIFECYCLE,
        ):
            with self.subTest(task_type=task_type):
                response = self.client.post(
                    "/api/v1/tasks/",
                    {
                        "task_type": task_type,
                        "display_name": f"Forged {task_type}",
                    },
                    format="json",
                    **self._headers(),
                )

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_new_source_scoped_tasks_only_persist_backup_source_resources(self):
        source_scoped_types = (
            Task.Type.SNAPSHOT_DOWNLOAD,
            Task.Type.SNAPSHOT_DELETE,
            Task.Type.BACKUP_CONFIG_RESET,
            Task.Type.SOURCE_UNREGISTER,
        )

        for task_type in source_scoped_types:
            with self.subTest(task_type=task_type):
                task = create_task(
                    organization_id=self.org.id,
                    task_type=task_type,
                    display_name=f"{task_type} task",
                    resources=[
                        {
                            "resource_type": TaskResource.Type.BACKUP_SOURCE,
                            "resource_subtype": "agent",
                            "resource_id": 1,
                            "is_primary": True,
                        },
                        {
                            "resource_type": TaskResource.Type.REPOSITORY,
                            "resource_id": 2,
                        },
                        {
                            "resource_type": TaskResource.Type.SNAPSHOT,
                            "resource_id": 3,
                        },
                    ],
                )

                self.assertEqual(
                    list(task.resources.values_list("resource_type", flat=True)),
                    [TaskResource.Type.BACKUP_SOURCE],
                )

    def test_repository_backed_tasks_persist_source_and_repository_resources(self):
        for task_type in (
            Task.Type.BACKUP,
            Task.Type.RESTORE,
            Task.Type.INSIGHT_WORKSPACE_RESTORE,
        ):
            with self.subTest(task_type=task_type):
                task = create_task(
                    organization_id=self.org.id,
                    task_type=task_type,
                    display_name=f"{task_type} task",
                    resources=[
                        {
                            "resource_type": TaskResource.Type.BACKUP_SOURCE,
                            "resource_subtype": "agent",
                            "resource_id": 1,
                            "is_primary": True,
                        },
                        {
                            "resource_type": TaskResource.Type.REPOSITORY,
                            "resource_id": 2,
                        },
                        {
                            "resource_type": TaskResource.Type.SNAPSHOT,
                            "resource_id": 3,
                        },
                    ],
                )

                self.assertEqual(
                    list(task.resources.values_list("resource_type", flat=True)),
                    [TaskResource.Type.BACKUP_SOURCE, TaskResource.Type.REPOSITORY],
                )

    def test_new_task_creation_does_not_rewrite_existing_resource_associations(self):
        existing_task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Existing backup",
        )
        TaskResource.objects.create(
            task=existing_task,
            resource_type=TaskResource.Type.REPOSITORY,
            resource_id=2,
        )

        create_task(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="New backup",
            resources=[
                {
                    "resource_type": TaskResource.Type.BACKUP_SOURCE,
                    "resource_subtype": "agent",
                    "resource_id": 1,
                }
            ],
        )

        self.assertTrue(
            TaskResource.objects.filter(
                task=existing_task,
                resource_type=TaskResource.Type.REPOSITORY,
                resource_id=2,
            ).exists()
        )

    def test_repository_operation_keeps_repository_resource_association(self):
        task = create_task(
            organization_id=self.org.id,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Repository maintenance",
            resources=[
                {
                    "resource_type": TaskResource.Type.REPOSITORY,
                    "resource_id": 2,
                    "is_primary": True,
                }
            ],
        )

        self.assertEqual(
            list(task.resources.values_list("resource_type", flat=True)),
            [TaskResource.Type.REPOSITORY],
        )

    def test_task_list_is_tenant_scoped(self):
        other_user = get_user_model().objects.create_user(
            username="task-other@test.local",
            password="test-pass",
        )
        other_org = Organization.objects.create(
            key="task-other-org", name="Task Other Org"
        )
        Membership.objects.create(
            user=other_user,
            organization=other_org,
            role=Membership.Role.ADMIN,
        )
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Org task",
            status=Task.Status.PENDING,
            trigger_type=Task.TriggerType.MANUAL,
        )

        self.client.force_authenticate(user=other_user)
        response = self.client.get("/api/v1/tasks/", **self._headers(other_org))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data["data"]["list"]
        self.assertNotIn(str(task.task_uuid), [row["task_uuid"] for row in rows])

    def test_task_list_paginates_only_matching_backup_configuration(self):
        matching = [
            Task.objects.create(
                organization_id=self.org.id, task_type=Task.Type.BACKUP,
                display_name="Matching configuration", request_payload={"backup_config_id": value},
            )
            for value in (42, "42")
        ]
        Task.objects.create(
            organization_id=self.org.id, task_type=Task.Type.BACKUP,
            display_name="Other configuration", request_payload={"backup_config_id": 43},
        )
        found = []
        for page in (1, 2):
            response = self.client.get(
                "/api/v1/tasks/",
                {"task_type": "backup", "backup_config_id": 42, "page_size": 1, "page": page},
                secure=True, **self._headers(),
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertEqual(response.data["data"]["pagination"]["total"], 2)
            found.extend(row["task_uuid"] for row in response.data["data"]["list"])
        self.assertCountEqual(found, [str(task.task_uuid) for task in matching])

    def test_task_list_exact_uuids_are_tenant_scoped(self):
        other = Organization.objects.create(key="task-list-other-tenant", name="Other tenant")
        own = Task.objects.create(organization_id=self.org.id, task_type=Task.Type.BACKUP)
        foreign = Task.objects.create(organization_id=other.id, task_type=Task.Type.BACKUP)
        response = self.client.get(
            "/api/v1/tasks/", {"task_uuids": f"{own.task_uuid},{foreign.task_uuid}", "page_size": 2},
            secure=True, **self._headers(),
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([row["task_uuid"] for row in response.data["data"]["list"]], [str(own.task_uuid)])

    def test_task_list_search_field_filters_name_and_uuid(self):
        named_task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Nightly database backup",
            status=Task.Status.PENDING,
            trigger_type=Task.TriggerType.MANUAL,
        )
        other_task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name=str(named_task.task_uuid),
            status=Task.Status.PENDING,
            trigger_type=Task.TriggerType.MANUAL,
        )

        name_response = self.client.get(
            "/api/v1/tasks/?search=database&search_field=name",
            **self._headers(),
        )
        self.assertEqual(name_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row["task_uuid"] for row in name_response.data["data"]["list"]],
            [str(named_task.task_uuid)],
        )

        uuid_response = self.client.get(
            f"/api/v1/tasks/?search={named_task.task_uuid}&search_field=uuid",
            **self._headers(),
        )
        self.assertEqual(uuid_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row["task_uuid"] for row in uuid_response.data["data"]["list"]],
            [str(named_task.task_uuid)],
        )
        self.assertNotIn(
            str(other_task.task_uuid),
            [row["task_uuid"] for row in uuid_response.data["data"]["list"]],
        )

    def test_backup_retry_quota_rejection_preserves_failure(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Backup blocked by quota",
            status=Task.Status.FAILED,
            error_code="ORIGINAL_FAILURE",
            error_message="The original backup failed.",
        )
        with patch(
            "apps.protection.services.backup_orchestrator.assert_backup_retry_quota",
            side_effect=AppError(code="SUBSCRIPTION.QUOTA_EXCEEDED", status=403),
        ) as check:
            with self.assertRaises(AppError):
                retry_task(task_uuid=task.task_uuid, organization_id=self.org.id)

        check.assert_called_once_with(task=task)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.FAILED)
        self.assertEqual(task.error_code, "ORIGINAL_FAILURE")
        self.assertEqual(task.retry_count, 0)

    def test_backup_retry_resets_cancelled_directories_only_for_whole_task(self):
        directory_statuses = {
            1: BackupSourceSnapshotDirectory.Status.FAILED,
            2: BackupSourceSnapshotDirectory.Status.FAILED,
            3: BackupSourceSnapshotDirectory.Status.AVAILABLE,
            4: BackupSourceSnapshotDirectory.Status.CANCELLED,
            5: BackupSourceSnapshotDirectory.Status.DELETED,
        }
        for selected, expected in ((None, {1, 2, 4}), (1, {1}), (4, set())):
            with self.subTest(selected=selected):
                task = Task.objects.create(
                    organization_id=self.org.id, task_type=Task.Type.BACKUP,
                    display_name="Retry cancelled backup", status=Task.Status.CANCELLED,
                )
                snapshot = BackupSourceSnapshot.objects.create(
                    organization_id=self.org.id, task_id=task.pk, task_uuid=task.task_uuid,
                    backup_config_id=task.pk, repository_id=1, source_type="agent", source_ref_id=1,
                    snapshot_uid=str(task.task_uuid), idempotency_key=str(task.task_uuid),
                    status=BackupSourceSnapshot.Status.PARTIAL, finished_at=timezone.now(),
                )
                for directory_id, directory_status in directory_statuses.items():
                    snapshot.directories.create(
                        organization_id=self.org.id, backup_config_id=snapshot.backup_config_id,
                        repository_id=snapshot.repository_id, backup_config_dir_id=directory_id,
                        source_path=f"/dir-{directory_id}",
                        status=directory_status,
                        cancel_requested_at=timezone.now() if directory_id == 4 else None,
                    )
                with patch(
                    "apps.protection.services.backup_orchestrator.assert_backup_retry_quota",
                    return_value=snapshot,
                ):
                    if expected:
                        retry_task(task_uuid=task.task_uuid, organization_id=self.org.id, backup_config_dir_id=selected)
                    else:
                        with self.assertRaisesMessage(DjangoValidationError, "Failed directory not found"):
                            retry_task(task_uuid=task.task_uuid, organization_id=self.org.id, backup_config_dir_id=selected)

                self.assertEqual(set(snapshot.directories.filter(
                    status=BackupSourceSnapshotDirectory.Status.PENDING, retry_count=1,
                ).values_list("backup_config_dir_id", flat=True)), expected)
                for directory in snapshot.directories.exclude(backup_config_dir_id__in=expected):
                    self.assertEqual(directory.status, directory_statuses[directory.backup_config_dir_id])
                    self.assertEqual(directory.retry_count, 0)
                cancelled = snapshot.directories.get(backup_config_dir_id=4)
                self.assertEqual(cancelled.cancel_requested_at is None, 4 in expected)
                task.refresh_from_db()
                snapshot.refresh_from_db()
                if expected:
                    self.assertEqual(task.status, Task.Status.PENDING)
                    self.assertEqual(snapshot.status, BackupSourceSnapshot.Status.CREATING)
                    self.assertIsNone(snapshot.finished_at)
                else:
                    self.assertEqual(task.status, Task.Status.CANCELLED)
                    self.assertEqual(snapshot.status, BackupSourceSnapshot.Status.PARTIAL)

    def test_cleanup_tasks_cannot_cancel_from_generic_task_api(self):
        for task_type in (Task.Type.SNAPSHOT_DELETE, Task.Type.BACKUP_CONFIG_RESET):
            with self.subTest(task_type=task_type):
                task = Task.objects.create(
                    organization_id=self.org.id, task_type=task_type,
                    display_name="Pending cleanup", status=Task.Status.PENDING,
                )
                task_url = f"/api/v1/tasks/{task.task_uuid}/"
                detail = self.client.get(task_url, **self._headers())
                self.assertEqual(detail.status_code, status.HTTP_200_OK)
                self.assertFalse(detail.data["actions"]["can_cancel"])

                response = self.client.post(f"{task_url}cancel/", {}, format="json", **self._headers())
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("cannot be cancelled", str(response.data))
                task.refresh_from_db()
                self.assertEqual(task.status, Task.Status.PENDING)

    def test_cleanup_tasks_cannot_retry_from_generic_task_api(self):
        for task_type, workflow in (
            (Task.Type.SNAPSHOT_DELETE, "snapshot workflow"),
            (Task.Type.BACKUP_CONFIG_RESET, "backup configuration reset workflow"),
        ):
            with self.subTest(task_type=task_type):
                task = Task.objects.create(
                    organization_id=self.org.id, task_type=task_type,
                    display_name="Failed cleanup", status=Task.Status.FAILED,
                )
                task_url = f"/api/v1/tasks/{task.task_uuid}/"
                detail = self.client.get(task_url, **self._headers())
                self.assertEqual(detail.status_code, status.HTTP_200_OK)
                self.assertFalse(detail.data["actions"]["can_retry"])

                response = self.client.post(f"{task_url}retry/", {}, format="json", **self._headers())
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(workflow, str(response.data))
                task.refresh_from_db()
                self.assertEqual(task.status, Task.Status.FAILED)
                self.assertEqual(task.retry_count, 0)

    def test_cancel_and_retry_generic_task(self):
        created = self.client.post(
            "/api/v1/tasks/",
            {
                "task_type": Task.Type.BACKUP,
                "display_name": "Back up files",
                "trigger_type": Task.TriggerType.API,
            },
            format="json",
            **self._headers(),
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.content)
        self.assertEqual(created.data["trigger_type"], Task.TriggerType.MANUAL)
        task_uuid = created.data["task_uuid"]

        cancelled = self.client.post(
            f"/api/v1/tasks/{task_uuid}/cancel/",
            {"reason": "no longer needed"},
            format="json",
            **self._headers(),
        )
        self.assertEqual(cancelled.status_code, status.HTTP_200_OK)
        self.assertEqual(cancelled.data["status"], Task.Status.CANCELLED)

        retried = self.client.post(
            f"/api/v1/tasks/{task_uuid}/retry/",
            {"reason": "run again"},
            format="json",
            **self._headers(),
        )
        self.assertEqual(retried.status_code, status.HTTP_200_OK)
        self.assertEqual(retried.data["status"], Task.Status.PENDING)
        self.assertEqual(retried.data["retry_count"], 1)
        task = Task.objects.get(task_uuid=task_uuid)
        first_step = task.steps.order_by("step_index").first()
        self.assertIsNotNone(first_step)
        self.assertEqual(
            TaskEvent.objects.get(task=task, message="Task cancelled").step_id,
            first_step.id,
        )
        self.assertEqual(
            TaskEvent.objects.get(task=task, message="Task queued for retry").step_id,
            first_step.id,
        )

    def test_restore_task_family_rejects_generic_cancel_and_retry(self):
        for task_type in (
            Task.Type.RESTORE,
            Task.Type.INSIGHT_WORKSPACE_RESTORE,
        ):
            with self.subTest(task_type=task_type):
                running = Task.objects.create(
                    organization_id=self.org.id,
                    task_type=task_type,
                    display_name=f"Running {task_type}",
                    status=Task.Status.RUNNING,
                )
                detail = self.client.get(
                    f"/api/v1/tasks/{running.task_uuid}/",
                    **self._headers(),
                )
                cancelled = self.client.post(
                    f"/api/v1/tasks/{running.task_uuid}/cancel/",
                    {"reason": "generic cancel"},
                    format="json",
                    **self._headers(),
                )

                self.assertEqual(detail.status_code, status.HTTP_200_OK)
                self.assertTrue(detail.data["actions"]["can_cancel"])
                self.assertEqual(cancelled.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("restore workflow", str(cancelled.data))
                with self.assertRaisesMessage(
                    DjangoValidationError,
                    "restore service",
                ):
                    cancel_task(
                        task_uuid=running.task_uuid,
                        organization_id=self.org.id,
                        reason="direct service call",
                    )
                running.refresh_from_db()
                self.assertEqual(running.status, Task.Status.RUNNING)

                failed = Task.objects.create(
                    organization_id=self.org.id,
                    task_type=task_type,
                    display_name=f"Failed {task_type}",
                    status=Task.Status.FAILED,
                )
                detail = self.client.get(
                    f"/api/v1/tasks/{failed.task_uuid}/",
                    **self._headers(),
                )
                retried = self.client.post(
                    f"/api/v1/tasks/{failed.task_uuid}/retry/",
                    {"reason": "generic retry"},
                    format="json",
                    **self._headers(),
                )

                self.assertEqual(detail.status_code, status.HTTP_200_OK)
                self.assertFalse(detail.data["actions"]["can_retry"])
                self.assertEqual(retried.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("originating restore workflow", str(retried.data))
                with self.assertRaisesMessage(
                    DjangoValidationError,
                    "originating restore workflow",
                ):
                    retry_task(
                        task_uuid=failed.task_uuid,
                        organization_id=self.org.id,
                        reason="direct service call",
                    )
                failed.refresh_from_db()
                self.assertEqual(failed.status, Task.Status.FAILED)
                self.assertEqual(failed.retry_count, 0)

    def test_list_tasks_can_exclude_insight_workspace_restores(self):
        user_restore = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.RESTORE,
            display_name="User data restore",
        )
        Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.INSIGHT_WORKSPACE_RESTORE,
            display_name="Insight workspace restore",
            trigger_type=Task.TriggerType.SYSTEM,
        )
        legacy_insight_restore = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.RESTORE,
            display_name="Legacy active insight workspace restore",
            trigger_type=Task.TriggerType.SYSTEM,
        )
        RestoreRecord.objects.create(
            organization_id=self.org.id,
            requesting_organization_id=self.org.id,
            target_execution_organization_id=self.org.id,
            target_execution_node_id=100,
            purpose=RestoreRecord.Purpose.LENS_WORKSPACE,
            idempotency_key="task-list-legacy-insight",
            workspace_binding_id=200,
            restore_uid="task-list-legacy-insight",
            source_mode=RestoreRecord.SourceMode.MANUAL,
            task_id=legacy_insight_restore.id,
            task_uuid=legacy_insight_restore.task_uuid,
            source_type=RestoreRecord.EndpointType.AGENT,
            source_ref_id=300,
            source_snapshot_id=400,
            target_type=RestoreRecord.EndpointType.AGENT,
            target_ref_id=100,
            target_path="/tmp/legacy-insight",
            scope=RestoreRecord.Scope.PATHS,
            conflict_mode=RestoreRecord.ConflictMode.OVERWRITE,
        )
        other_org = Organization.objects.create(
            key="task-exclude-other-org",
            name="Task Exclude Other Org",
        )
        other_restore = Task.objects.create(
            organization_id=other_org.id,
            task_type=Task.Type.RESTORE,
            display_name="Other organization restore",
        )

        response = self.client.get(
            "/api/v1/tasks/",
            {"exclude_insight_workspace_restores": "true"},
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        task_uuids = {row["task_uuid"] for row in response.data["data"]["list"]}
        self.assertIn(str(user_restore.task_uuid), task_uuids)
        self.assertNotIn(str(legacy_insight_restore.task_uuid), task_uuids)
        self.assertNotIn(str(other_restore.task_uuid), task_uuids)
        self.assertEqual(len(task_uuids), 1)

    def test_source_unregister_task_cannot_be_cancelled_generically(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Unregister backup source",
            status=Task.Status.RUNNING,
            trigger_type=Task.TriggerType.MANUAL,
        )

        response = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/cancel/",
            {"reason": "cancel cleanup"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("cannot be cancelled", str(response.data))
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.RUNNING)

    def test_legacy_deferred_source_unregister_exposes_no_user_actions(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Legacy deferred deregistration",
            status=Task.Status.WAITING,
            error_code="SOURCE_UNREGISTER_WAITING",
        )

        detail = self.client.get(
            f"/api/v1/tasks/{task.task_uuid}/",
            **self._headers(),
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data["actions"]["can_cancel"])
        self.assertFalse(detail.data["actions"]["can_recheck"])

        cancelled = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/cancel/",
            {"reason": "keep the source"},
            format="json",
            **self._headers(),
        )
        rechecked = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/recheck/",
            format="json",
            **self._headers(),
        )

        self.assertEqual(cancelled.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(rechecked.status_code, status.HTTP_404_NOT_FOUND)
        with self.assertRaisesMessage(
            DjangoValidationError,
            "Source deregistration tasks cannot be cancelled",
        ):
            cancel_task(
                task_uuid=task.task_uuid,
                organization_id=self.org.id,
                reason="direct service call",
            )
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.WAITING)

    def test_backup_config_provision_cannot_be_cancelled_through_task_api_or_service(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP_CONFIG_PROVISION,
            display_name="Validate backup target",
            status=Task.Status.WAITING,
        )

        detail = self.client.get(
            f"/api/v1/tasks/{task.task_uuid}/",
            **self._headers(),
        )
        cancelled = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/cancel/",
            {"reason": "cancel validation"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data["actions"]["can_cancel"])
        self.assertEqual(cancelled.status_code, status.HTTP_400_BAD_REQUEST)
        with self.assertRaisesMessage(
            DjangoValidationError,
            "Storage validation is controlled by the backup configuration workflow",
        ):
            cancel_task(
                task_uuid=task.task_uuid,
                organization_id=self.org.id,
                reason="direct service call",
            )
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.WAITING)

    def test_legacy_cancelled_source_unregister_requires_a_new_submission(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Legacy cancelled deregistration",
            status=Task.Status.CANCELLED,
            error_code="TASK_CANCELLED",
        )

        detail = self.client.get(
            f"/api/v1/tasks/{task.task_uuid}/",
            **self._headers(),
        )
        retried = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/retry/",
            {"reason": "prerequisite resolved"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data["actions"]["can_retry"])
        self.assertEqual(retried.status_code, status.HTTP_400_BAD_REQUEST)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.CANCELLED)

    def test_node_lifecycle_task_cannot_be_cancelled_or_retried_generically(self):
        running = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Delete proxy host",
            status=Task.Status.RUNNING,
            trigger_type=Task.TriggerType.MANUAL,
        )

        cancelled = self.client.post(
            f"/api/v1/tasks/{running.task_uuid}/cancel/",
            {"reason": "cancel projected task"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(cancelled.status_code, status.HTTP_400_BAD_REQUEST)

        running.refresh_from_db()
        self.assertEqual(running.status, Task.Status.RUNNING)

        failed = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Failed proxy removal",
            status=Task.Status.FAILED,
            trigger_type=Task.TriggerType.MANUAL,
        )
        retried = self.client.post(
            f"/api/v1/tasks/{failed.task_uuid}/retry/",
            {"reason": "retry projected task"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(retried.status_code, status.HTTP_400_BAD_REQUEST)
        failed.refresh_from_db()
        self.assertEqual(failed.status, Task.Status.FAILED)

    def test_node_lifecycle_failed_task_exposes_error_details_with_reasons_and_suggestions(self):
        """Failed NODE_LIFECYCLE task should surface structured reasons & suggestions."""
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Remove proxy host",
            status=Task.Status.FAILED,
            error_code="NODE_REMOVE_FAILED",
            error_message="Node removal did not complete.",
            result_payload={
                "result": "failed",
                "cleanup_complete": False,
                "cleanup_failures": [{"code": "agent_unreachable", "detail": "Agent did not respond to uninstall request."}],
                "retained_resources": ["agent_installation"],
                "reasons": [{"code": "NODE_REMOVE_FAILED", "detail": "Node removal did not complete successfully."}],
                "suggestions": [
                    {"code": "manual_cleanup_required", "detail": "Physical resources remain on the host."},
                    {"code": "retry_or_force_cleanup", "detail": "Retry the uninstall or use Force Cleanup."},
                ],
            },
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertIsNotNone(contract)
        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["outcome"], "failed")
        self.assertFalse(contract["cleanup_complete"])
        self.assertEqual(contract["retained_resources"], ["agent_installation"])
        # Structured reasons from result_payload appear first
        self.assertTrue(any(r["code"] == "NODE_REMOVE_FAILED" for r in contract["reasons"]))
        # Structured suggestions appear
        self.assertTrue(any(s["code"] == "manual_cleanup_required" for s in contract["suggestions"]))
        self.assertTrue(any(s["code"] == "retry_or_force_cleanup" for s in contract["suggestions"]))
        # Generic cleanup review suggestion is also appended
        self.assertTrue(any(s["code"] == "review_cleanup" for s in contract["suggestions"]))

    def test_node_lifecycle_force_cleanup_partial_success_produces_warning_contract(self):
        """Force cleanup with retained resources should produce warning severity."""
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Force remove offline host",
            status=Task.Status.SUCCESS,
            result_payload={
                "result": "partial_success",
                "cleanup_complete": False,
                "cleanup_failures": [{"code": "node_offline", "detail": "Node is offline."}],
                "retained_resources": ["agent_installation"],
                "outcome": "force_cleanup_success",
                "suggestions": [
                    {"code": "manual_cleanup_required", "detail": "Physical resources remain on the host."},
                ],
            },
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertIsNotNone(contract)
        self.assertEqual(contract["severity"], "warning")
        self.assertEqual(contract["outcome"], "partial")
        self.assertFalse(contract["cleanup_complete"])
        self.assertEqual(contract["retained_resources"], ["agent_installation"])
        self.assertTrue(any(s["code"] == "manual_cleanup_required" for s in contract["suggestions"]))

    def test_node_lifecycle_timeout_task_exposes_error_details(self):
        """Timeout NODE_LIFECYCLE task should surface timeout outcome with suggestions."""
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Uninstall timed out",
            status=Task.Status.TIMEOUT,
            error_code="NODE_REMOVE_TIMEOUT",
            error_message="Uninstall timed out waiting for its completion callback.",
            result_payload={
                "result": "failed",
                "cleanup_complete": False,
                "retained_resources": ["unverified_agent_installation"],
                "reasons": [{"code": "NODE_REMOVE_TIMEOUT", "detail": "Node removal did not complete successfully."}],
                "suggestions": [
                    {"code": "check_agent_process", "detail": "The agent process may still be running."},
                    {"code": "manual_cleanup_required", "detail": "Physical resources remain on the host."},
                ],
            },
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertIsNotNone(contract)
        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["outcome"], "timeout")
        self.assertFalse(contract["cleanup_complete"])
        self.assertTrue(any(r["code"] == "NODE_REMOVE_TIMEOUT" for r in contract["reasons"]))
        self.assertTrue(any(s["code"] == "check_agent_process" for s in contract["suggestions"]))

    def test_node_lifecycle_upgrade_failure_exposes_reasons_and_suggestions(self):
        """Failed NODE_LIFECYCLE upgrade task should surface upgrade-specific reasons."""
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.NODE_LIFECYCLE,
            display_name="Upgrade agent",
            status=Task.Status.FAILED,
            error_code="NODE_UPGRADE_FAILED",
            error_message="Agent upgrade did not complete successfully.",
            result_payload={
                "result": "failed",
                "failure_code": "AGENT_DOWNLOAD_FAILED",
                "cleanup_complete": True,
                "reasons": [{"code": "AGENT_DOWNLOAD_FAILED", "detail": "Agent upgrade did not complete successfully."}],
                "suggestions": [
                    {"code": "review_upgrade_details", "detail": "Review the upgrade timeline before retrying."},
                ],
            },
        )
        data = TaskSerializer(task).data
        contract = data["error_details"]
        self.assertIsNotNone(contract)
        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["outcome"], "failed")
        self.assertTrue(any(r["code"] == "AGENT_DOWNLOAD_FAILED" for r in contract["reasons"]))
        self.assertTrue(any(s["code"] == "review_upgrade_details" for s in contract["suggestions"]))

    def test_preflight_failed_source_unregister_requires_a_new_submission(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.SOURCE_UNREGISTER,
            display_name="Rejected source deregistration",
            status=Task.Status.FAILED,
            error_code="SOURCE_UNREGISTER_PREFLIGHT_FAILED",
        )

        detail = self.client.get(
            f"/api/v1/tasks/{task.task_uuid}/",
            **self._headers(),
        )
        retried = self.client.post(
            f"/api/v1/tasks/{task.task_uuid}/retry/",
            {"reason": "prerequisite resolved"},
            format="json",
            **self._headers(),
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertFalse(detail.data["actions"]["can_retry"])
        self.assertEqual(retried.status_code, status.HTTP_400_BAD_REQUEST)
        from apps.source.services.internal.backup_source_delete import (
            retry_source_unregister_task,
        )

        with self.assertRaisesMessage(
            DjangoValidationError,
            "This deregistration did not start",
        ):
            retry_source_unregister_task(
                task_uuid=task.task_uuid,
                organization_id=self.org.id,
                reason="direct service call",
            )
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.FAILED)

    def test_failed_complete_task_stores_explicit_progress(self):
        task = Task.objects.create(
            organization_id=self.org.id,
            task_type=Task.Type.BACKUP,
            display_name="Failed backup",
            status=Task.Status.RUNNING,
            progress=87,
            trigger_type=Task.TriggerType.MANUAL,
        )
        step = TaskStep.objects.create(
            task=task,
            step_index=1,
            step_name="snapshot",
            status=TaskStep.Status.RUNNING,
        )
        task.current_step = "snapshot"
        task.save(update_fields=["current_step", "updated_at"])

        updated = complete_task(
            task_uuid=task.task_uuid,
            organization_id=self.org.id,
            status=Task.Status.FAILED,
            progress=45,
            error_code="FAILED",
            error_message="failed",
        )

        self.assertEqual(updated.status, Task.Status.FAILED)
        self.assertEqual(float(updated.progress), 45)
        self.assertEqual(
            TaskEvent.objects.get(
                task=task, message="Task finished with status failed"
            ).step_id,
            step.id,
        )
