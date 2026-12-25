from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.iam.models import Membership, Organization
from apps.node.models import Node, NodeTask
from apps.node.services.internal.task import complete_task
from apps.protection.services.backup_target_validation import (
    _ActivityRegistry,
    _AgentOutcome,
    _execute_agent_task,
    _merge_cleanup_failure,
    _nas_outcome_result,
    reconcile_validation_repository_servers,
    TargetValidationResult,
    validate_backup_targets,
)
from apps.protection.services.source_execution import ExecutionTarget
from apps.source.constants import ResourceType
from apps.restore.services.interface import (
    pending_restore_repository_stop_payload,
    reconcile_pending_restore_repository_stops,
    stop_restore_repository_servers,
)
from apps.task.models import Task
from apps.task.services.interface import complete_task as complete_product_task
from apps.source.models import SourceResource
from apps.storage.repositories.models import Repository, RepositoryLocationClaim
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    mark_repository_location_ownership_verified,
    reserve_direct_nas_location,
)
from apps.storage.services.internal.repository_provider import (
    MANAGED_CREDENTIAL_MODE,
    MANAGED_REPOSITORY_AGENT_CAPABILITY,
)


class BackupTargetValidationApiTests(TransactionTestCase):
    @mock.patch("apps.node.services.internal.task.deliver_agent_task")
    def test_restore_proxy_stop_creation_recovers_after_product_completion(self, _deliver):
        task = Task.objects.create(
            organization_id=self.org.id, task_type=Task.Type.RESTORE,
            status=Task.Status.RUNNING, display_name="Restore with proxy",
            result_payload={"repository_servers": [{
                "session_id": "stop-recovery", "repository_node_id": self.agent.id,
                "password": "must-not-survive-in-terminal-payload",
            }]},
        )
        with mock.patch("apps.restore.services.interface.run_agent_task_async", side_effect=RuntimeError):
            stop_restore_repository_servers(task=task)
        pending = pending_restore_repository_stop_payload(task)
        self.assertTrue(pending["repository_servers"][0]["stop_pending"])
        self.assertNotIn("password", pending["repository_servers"][0])
        complete_product_task(task_uuid=task.task_uuid, organization_id=self.org.id, result_payload=pending)

        reconcile_pending_restore_repository_stops(limit=1)
        reconcile_pending_restore_repository_stops(limit=1)

        stops = NodeTask.objects.filter(kind="repository.server.stop", correlation_id=str(task.task_uuid))
        self.assertEqual(stops.count(), 1)
        task.refresh_from_db()
        self.assertEqual(pending_restore_repository_stop_payload(task), {})

    @mock.patch("apps.node.services.internal.task.deliver_agent_task")
    def test_late_restore_proxy_start_schedules_a_new_stop(self, _deliver):
        start = NodeTask.objects.create(
            organization=self.org, node=self.agent, correlation_type="restore.repository_server",
            correlation_id="1c788c35-9cab-45bb-afcf-d73cceeec06d", kind="repository.server.start",
            status=NodeTask.Status.CANCELED, payload={"session_id": "late-restore"},
            watchdog_deadline_at=timezone.now(),
        )
        stop = NodeTask.objects.create(
            organization=self.org, node=self.agent, correlation_type=start.correlation_type,
            correlation_id=start.correlation_id, kind="repository.server.stop",
            status=NodeTask.Status.SUCCESS,
            payload={"session_id": "late-restore", "repository_start_task_id": str(start.pk)},
            watchdog_deadline_at=timezone.now(),
        )
        for _ in range(2):
            complete_task(task_id=start.pk, node_id=self.agent.pk, status="success")
            reconcile_validation_repository_servers(limit=1)

        replacement = NodeTask.objects.filter(
            correlation_type=start.correlation_type, correlation_id=start.correlation_id,
            kind="repository.server.stop",
        ).exclude(pk=stop.pk).get()
        self.assertTrue(replacement.payload["validation_cleanup_after_late_start"])
        start.refresh_from_db()
        self.assertEqual(start.status, NodeTask.Status.CANCELED)

    @mock.patch("apps.node.services.internal.task.deliver_agent_task")
    def test_abandoned_proxy_validation_schedules_one_durable_cleanup(self, _deliver):
        start = NodeTask.objects.create(
            organization=self.org, node=self.agent,
            correlation_type="protection.target_validation", correlation_id="abandoned",
            kind="repository.server.start", status=NodeTask.Status.SUCCESS,
            payload={"session_id": "abandoned-session", "validation_cleanup_pending": True},
            watchdog_deadline_at=timezone.now(),
        )
        reconcile_validation_repository_servers(limit=10)
        self.assertFalse(NodeTask.objects.filter(kind="repository.server.stop").exists())
        NodeTask.objects.filter(pk=start.pk).update(created_at=timezone.now() - timezone.timedelta(minutes=5))

        reconcile_validation_repository_servers(limit=10)
        reconcile_validation_repository_servers(limit=10)
        stop = NodeTask.objects.get(kind="repository.server.stop", correlation_id="abandoned")
        self.assertEqual(stop.payload["session_id"], "abandoned-session")
        self.assertEqual(stop.payload["repository_start_task_id"], str(start.id))
        self.assertEqual(stop.payload["cleanup_attempt"], 1)

        NodeTask.objects.filter(pk=start.pk).update(status=NodeTask.Status.CANCELED)
        complete_task(task_id=start.id, node_id=self.agent.id, status="success")
        complete_task(task_id=stop.id, node_id=self.agent.id, status="success", result={"already_stopped": True})
        reconcile_validation_repository_servers(limit=10)
        complete_task(task_id=start.id, node_id=self.agent.id, status="success")
        reconcile_validation_repository_servers(limit=10)
        stops = NodeTask.objects.filter(kind="repository.server.stop", correlation_id="abandoned")
        self.assertEqual(stops.count(), 2)
        self.assertTrue(stops.exclude(pk=stop.pk).get().payload["validation_cleanup_after_late_start"])

    @mock.patch("apps.node.services.internal.task.deliver_agent_task")
    def test_blocked_validation_sessions_do_not_consume_cleanup_batch(self, _deliver):
        def create_start(name, status, minutes_ago):
            start = NodeTask.objects.create(
                organization=self.org, node=self.agent,
                correlation_type="protection.target_validation", correlation_id=name,
                kind="repository.server.start", status=status,
                payload={"session_id": name, "validation_cleanup_pending": True},
                watchdog_deadline_at=timezone.now(),
            )
            NodeTask.objects.filter(pk=start.pk).update(
                created_at=timezone.now() - timezone.timedelta(minutes=minutes_ago),
            )
            return start

        create_start("active-start", NodeTask.Status.RUNNING, 7)
        stopping = create_start("active-stop", NodeTask.Status.SUCCESS, 6)
        NodeTask.objects.create(
            organization=self.org, node=self.agent,
            correlation_type=stopping.correlation_type, correlation_id=stopping.correlation_id,
            kind="repository.server.stop", status=NodeTask.Status.RUNNING,
            payload={"session_id": "active-stop", "repository_start_task_id": str(stopping.id)},
            watchdog_deadline_at=timezone.now(),
        )
        create_start("eligible", NodeTask.Status.SUCCESS, 5)

        reconcile_validation_repository_servers(limit=1)
        self.assertTrue(NodeTask.objects.filter(kind="repository.server.stop", correlation_id="eligible").exists())

    def setUp(self):
        self.client = APIClient()
        user = get_user_model().objects.create_user(
            username="target-validation@test.local",
            email="target-validation@test.local",
            password="test-pass",
        )
        self.org = Organization.objects.create(
            key="target-validation-org",
            name="Target Validation Org",
        )
        Membership.objects.create(
            user=user,
            organization=self.org,
            role=Membership.Role.ADMIN,
        )
        self.agent = Node.objects.create(
            organization=self.org,
            name="validation-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.20",
            os_name="linux",
        )
        self.s3_repository = Repository.objects.create(
            organization_id=self.org.id,
            name="validation-s3",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_platform=Repository.S3Platform.CUSTOM,
            s3_bucket="validation-bucket",
            config={
                "endpoint": "s3.example.test:9000",
                "external_endpoint": "s3.example.test:9000",
                "internal_endpoint": "s3.internal.test:9000",
                "region": "test-1",
                "prefix": "kopia",
                "access_key_id": "test-access-key",
                "secret_access_key": "test-secret-key",
                "kopia_password": "test-kopia-password",
                "use_tls": False,
            },
        )
        self.client.force_authenticate(user=user)

    def _headers(self):
        return {"HTTP_X_ORG_KEY": self.org.key}

    def _source(self, *, key: str = "source-row", agent: Node | None = None):
        return {
            "key": key,
            "source_type": "agent",
            "source_ref_id": (agent or self.agent).id,
            "repository_id": self.s3_repository.id,
            "repository_endpoint_type": "external",
        }

    def test_cleanup_failure_preserves_mount_helper_details(self):
        current = TargetValidationResult(
            status="failed",
            code="NAS_MOUNT_FAILED",
            message="mount helper is missing",
            details={
                "stage": "mount_helper",
                "remediation": "install_nas_mount_helper",
                "dependency": "nfs-common",
                "helper": "mount.nfs",
            },
        )

        result = _merge_cleanup_failure(
            current,
            _AgentOutcome(
                ok=False,
                status="failed",
                message="mount remains active",
                result={},
            ),
            repository=self.s3_repository,
            resource_label="NAS validation mount",
        )

        self.assertEqual(result.code, "NAS_MOUNT_FAILED")
        self.assertEqual(result.details, current.details)
        self.assertIn("Cleanup also failed", result.message)

    def test_nas_outcome_result_accepts_only_supported_helper_contracts(self):
        cases = (
            (
                "NAS_MOUNT_HELPER_MISSING",
                "install_nas_mount_helper",
                "cifs-utils",
                "mount.cifs",
                True,
            ),
            (
                "NAS_MOUNT_HELPER_UNUSABLE",
                "repair_nas_mount_helper",
                "cifs-utils",
                "mount.cifs",
                True,
            ),
            (
                "NAS_MOUNT_HELPER_MISSING",
                "install_nas_mount_helper",
                "unexpected-package",
                "unexpected-helper",
                False,
            ),
        )

        for error_code, remediation, dependency, helper, supported in cases:
            with self.subTest(error_code=error_code, dependency=dependency):
                result = _nas_outcome_result(
                    _AgentOutcome(
                        ok=False,
                        status="failed",
                        message="safe helper failure",
                        result={
                            "error_code": error_code,
                            "remediation": remediation,
                            "dependency": dependency,
                            "helper": helper,
                        },
                    ),
                    repository=self.s3_repository,
                    execution_node_name="agent-a",
                    execution_node_address="10.0.0.20",
                )

                self.assertEqual(result.code, "NAS_MOUNT_FAILED")
                if supported:
                    self.assertEqual(result.details["dependency"], dependency)
                    self.assertEqual(result.details["helper"], helper)
                else:
                    self.assertEqual(result.details["execution_node_name"], "agent-a")
                    self.assertEqual(
                        result.details["execution_node_address"], "10.0.0.20"
                    )

    def test_nas_outcome_result_attaches_execution_node_to_unknown_mount_failure(self):
        result = _nas_outcome_result(
            _AgentOutcome(
                ok=False,
                status="failed",
                message="mount SMB share: unexpected operating system error",
                result={},
            ),
            repository=self.s3_repository,
            execution_node_name="restore-proxy-a",
            execution_node_address="10.0.0.31",
        )

        self.assertEqual(result.code, "NAS_MOUNT_FAILED")
        self.assertEqual(result.details["execution_node_name"], "restore-proxy-a")
        self.assertEqual(result.details["execution_node_address"], "10.0.0.31")

    def test_nas_outcome_result_preserves_smb_charset_contract_for_host(self):
        result = _nas_outcome_result(
            _AgentOutcome(
                ok=False,
                status="failed",
                message="Host cannot mount the SMB share because filename charset utf8 requires the nls_utf8 kernel module.",
                result={
                    "error_code": "SMB_CHARSET_UNAVAILABLE",
                    "charset": "utf8",
                    "kernel": "6.8.0-71-generic",
                },
            ),
            repository=self.s3_repository,
            execution_node_name="hfl-agent1",
            execution_node_address="10.0.0.20",
            execution_node_os_name="linux",
            execution_node_inventory={
                "os_family": "linux",
                "os_name": "Ubuntu",
                "os_version": "24.04",
            },
        )

        self.assertEqual(result.code, "SMB_CHARSET_UNAVAILABLE")
        self.assertEqual(result.details["execution_node_name"], "hfl-agent1")
        self.assertEqual(result.details["execution_node_os_name"], "Ubuntu")
        self.assertEqual(result.details["module"], "nls_utf8")

    def test_nas_outcome_result_recognizes_legacy_smb_charset_message(self):
        result = _nas_outcome_result(
            _AgentOutcome(
                ok=False,
                status="failed",
                message=(
                    "mount SMB share failed: iocharset=utf8 requires nls_utf8 "
                    "(mount error(79))"
                ),
                result={},
            ),
            repository=self.s3_repository,
            execution_node_name="restore-agent-a",
            execution_node_address="10.0.0.41",
            execution_node_os_name="Ubuntu 24.04",
            execution_node_inventory={
                "os_family": "linux",
                "os_name": "Ubuntu 24.04",
                "os_version": "24.04",
            },
        )

        self.assertEqual(result.code, "SMB_CHARSET_UNAVAILABLE")
        self.assertEqual(result.details["execution_node_name"], "restore-agent-a")
        self.assertEqual(result.details["execution_node_address"], "10.0.0.41")
        self.assertEqual(result.details["module"], "nls_utf8")
        self.assertNotIn("proxy", result.message.lower())

    def test_nas_write_precheck_returns_actionable_error(self):
        result = _nas_outcome_result(
            _AgentOutcome(
                ok=False,
                status="failed",
                message="NAS share write probe failed: permission denied",
                result={
                    "error_code": "NAS_WRITE_PERMISSION_DENIED",
                    "remediation": "grant_write_access",
                },
            ),
            repository=self.s3_repository,
            execution_node_name="agent-a",
            execution_node_address="10.0.0.20",
        )

        self.assertEqual(result.code, "NAS_WRITE_PERMISSION_DENIED")
        self.assertEqual(result.details["stage"], "write_precheck")
        self.assertEqual(result.details["remediation"], "grant_write_access")
        self.assertEqual(result.details["execution_node_name"], "agent-a")

    def test_nas_repository_write_precheck_preserves_repository_error(self):
        result = _nas_outcome_result(
            _AgentOutcome(
                ok=False,
                status="failed",
                message="The NAS repository directory is not writable.",
                result={"error_code": "NAS_REPOSITORY_WRITE_DENIED"},
            ),
            repository=self.s3_repository,
            execution_node_name="agent-a",
            execution_node_address="10.0.0.20",
        )

        self.assertEqual(result.code, "NAS_REPOSITORY_WRITE_DENIED")
        self.assertEqual(result.details["stage"], "write_precheck")
        self.assertEqual(result.details["remediation"], "grant_write_access")

    @mock.patch(
        "apps.protection.api.views.backup_target_validation.validate_backup_targets"
    )
    def test_post_validates_request_and_returns_service_results(self, validate):
        validate.return_value = {
            "status": "success",
            "results": [
                {
                    "key": "source-row",
                    "status": "success",
                    "code": None,
                    "message": "",
                }
            ],
        }

        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], "success")
        validate.assert_called_once()
        self.assertEqual(validate.call_args.kwargs["organization_id"], self.org.id)

    def test_post_rejects_duplicate_source_row_keys(self):
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source(), self._source()]},
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_s3_routes_are_deduplicated_and_use_selected_endpoint(self, execute):
        execute.return_value = _AgentOutcome(
            ok=True,
            status="success",
            message="",
            result={},
        )
        sources = [
            self._source(key="row-one"),
            self._source(key="row-two"),
        ]

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=sources,
        )

        self.assertEqual(result["status"], "success", result)
        self.assertEqual(
            [item["key"] for item in result["results"]], ["row-one", "row-two"]
        )
        execute.assert_called_once()
        call = execute.call_args.kwargs
        self.assertEqual(call["kind"], "repo.status")
        self.assertEqual(
            call["payload"]["repository"]["endpoint"], "s3.example.test:9000"
        )
        self.assertTrue(call["payload"]["health_only"])
        self.assertNotIn("backup_config_dir_id", call["payload"])

    @mock.patch("apps.node.services.internal.redis_store.is_agent_session_current")
    @mock.patch("apps.storage.services.internal.repository_provider.get_repository_provider")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_only_requires_upgrade_after_verifying_capabilities(
        self, execute, get_provider, is_current_session
    ):
        self.s3_repository.config["credential_mode"] = MANAGED_CREDENTIAL_MODE
        self.s3_repository.save(update_fields=["config"])
        provider = get_provider.return_value
        provider.manages.return_value = True
        provider.runtime_payload.side_effect = lambda _repository, payload: payload
        execute.return_value = _AgentOutcome(ok=True, status="success", message="", result={})
        snapshot = {
            "inventory_session_id": "reported-session",
            "inventory_capabilities_session_id": "reported-session",
            "inventory": {"capabilities": []},
        }
        unverified = "MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED"
        rejection_cases = (
            ({}, True, unverified, "capability_snapshot_missing_or_invalid", False),
            (
                {**snapshot, "inventory": {"capabilities": [None]}},
                True, unverified, "capability_snapshot_missing_or_invalid", False,
            ),
            (
                {**snapshot, "inventory_session_id": "new-session"},
                True, unverified, "capability_snapshot_session_mismatch", False,
            ),
            (snapshot, False, unverified, "agent_route_missing_or_changed", True),
            (snapshot, None, unverified, "agent_route_unverified", True),
            (snapshot, True, "AGENT_UPGRADE_REQUIRED", "capability_unsupported", True),
        )

        for metadata, route_matches, code, reason, checks_route in rejection_cases:
            with self.subTest(reason=reason):
                Node.objects.filter(pk=self.agent.pk).update(metadata=metadata)
                is_current_session.reset_mock()
                is_current_session.return_value = route_matches
                with self.assertLogs("apps.protection.services.backup_target_validation", "INFO") as logs:
                    response = self.client.post(
                        "/api/v1/protection/backup-target-validations/",
                        {"sources": [self._source()]},
                        format="json",
                        **self._headers(),
                    )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                row = response.data["results"][0]
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["code"], code)
                if code == unverified:
                    self.assertNotIn("upgrade", row["message"].lower())
                    self.assertIn("Please try again later.", row["message"])
                    self.assertNotIn("Next", row["message"])
                self.assertEqual(is_current_session.call_count, int(checks_route))
                self.assertTrue(any(f"code={code} reason={reason}" in line for line in logs.output))
                execute.assert_not_called()

        # Positive evidence is accepted only after the current session is verified.
        Node.objects.filter(pk=self.agent.pk).update(metadata={
            **snapshot,
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        is_current_session.reset_mock()
        is_current_session.return_value = True
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["status"], "success")
        is_current_session.assert_called_once()
        execute.assert_called_once()

        execute.reset_mock()
        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "old-session",
            "inventory_capabilities_session_id": "old-session",
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        is_current_session.return_value = False
        with self.assertLogs("apps.protection.services.backup_target_validation", "INFO") as logs:
            response = self.client.post(
                "/api/v1/protection/backup-target-validations/",
                {"sources": [self._source()]},
                format="json",
                **self._headers(),
            )
        row = response.data["results"][0]
        self.assertEqual(row["code"], unverified)
        self.assertNotIn("upgrade", row["message"].lower())
        self.assertTrue(any("reason=agent_route_missing_or_changed" in line for line in logs.output))
        execute.assert_not_called()

        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "reported-session",
            "inventory_capabilities_session_id": "old-session",
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["code"], unverified)
        execute.assert_not_called()

        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "legacy-session",
            "inventory_capabilities_session_id": "legacy-session",
            "capabilities": [],
        })
        is_current_session.return_value = True
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["code"], "AGENT_UPGRADE_REQUIRED")
        execute.assert_not_called()

        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "legacy-session",
            "inventory_capabilities_session_id": "legacy-session",
            "capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY],
        })
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["status"], "success")
        execute.assert_called_once()

    @mock.patch("apps.node.services.internal.redis_store.is_agent_session_current")
    @mock.patch("apps.storage.services.internal.repository_provider.get_repository_provider")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_nas_source_uses_proxy_capability_readiness(
        self, execute, get_provider, is_current_session
    ):
        proxy = Node.objects.create(
            organization=self.org,
            name="nas-managed-proxy",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.42",
        )
        source = SourceResource.objects.create(
            organization=self.org,
            name="nas-managed-source",
            resource_type=ResourceType.NAS,
            bound_node=proxy,
            availability="online",
            config={
                "protocol": "nfs",
                "server": "10.0.0.50",
                "export_path": "/source",
            },
        )
        self.s3_repository.config["credential_mode"] = MANAGED_CREDENTIAL_MODE
        self.s3_repository.save(update_fields=["config"])
        provider = get_provider.return_value
        provider.manages.return_value = True
        provider.runtime_payload.side_effect = lambda _repository, payload: payload
        execute.return_value = _AgentOutcome(ok=True, status="success", message="", result={})
        nas_source = {
            "key": "nas-row",
            "source_type": "nas",
            "source_ref_id": source.id,
            "repository_id": self.s3_repository.id,
            "repository_endpoint_type": "external",
        }

        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [nas_source]},
            format="json",
            **self._headers(),
        )
        row = response.data["results"][0]
        self.assertEqual(row["code"], "MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED")
        self.assertNotIn("upgrade", row["message"].lower())
        self.assertIn("Please try again later.", row["message"])
        self.assertNotIn("Next", row["message"])
        execute.assert_not_called()

        Node.objects.filter(pk=proxy.pk).update(metadata={
            "inventory_session_id": "proxy-session",
            "inventory_capabilities_session_id": "proxy-session",
            "inventory": {"capabilities": []},
        })
        is_current_session.return_value = True
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [nas_source]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["code"], "AGENT_UPGRADE_REQUIRED")
        execute.assert_not_called()

        Node.objects.filter(pk=proxy.pk).update(metadata={
            "inventory_session_id": "proxy-session",
            "inventory_capabilities_session_id": "old-session",
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [nas_source]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(
            response.data["results"][0]["code"],
            "MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED",
        )
        execute.assert_not_called()

        Node.objects.filter(pk=proxy.pk).update(metadata={
            "inventory_session_id": "proxy-session",
            "inventory_capabilities_session_id": "proxy-session",
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        is_current_session.return_value = None
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [nas_source]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(
            response.data["results"][0]["code"],
            "MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED",
        )
        execute.assert_not_called()

        is_current_session.return_value = True
        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [nas_source]},
            format="json",
            **self._headers(),
        )
        self.assertEqual(response.data["results"][0]["status"], "success")
        execute.assert_called_once()
        self.assertEqual(execute.call_args.kwargs["node_id"], proxy.id)

    @mock.patch(
        "apps.protection.services.backup_target_validation.resolve_source_execution_target"
    )
    @mock.patch("apps.node.services.internal.redis_store.is_agent_session_current")
    @mock.patch("apps.storage.services.internal.repository_provider.get_repository_provider")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_refreshes_stale_node_metadata_before_capability_check(
        self, execute, get_provider, is_current_session, resolve_target
    ):
        self.s3_repository.config["credential_mode"] = MANAGED_CREDENTIAL_MODE
        self.s3_repository.save(update_fields=["config"])
        provider = get_provider.return_value
        provider.manages.return_value = True
        provider.runtime_payload.side_effect = lambda _repository, payload: payload
        execute.return_value = _AgentOutcome(ok=True, status="success", message="", result={})
        is_current_session.return_value = True
        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "reported-session",
            "inventory_capabilities_session_id": "reported-session",
            "inventory": {"capabilities": []},
        })
        stale_node = Node.objects.get(pk=self.agent.pk)
        Node.objects.filter(pk=self.agent.pk).update(metadata={
            "inventory_session_id": "reported-session",
            "inventory_capabilities_session_id": "reported-session",
            "inventory": {"capabilities": [MANAGED_REPOSITORY_AGENT_CAPABILITY]},
        })
        resolve_target.return_value = ExecutionTarget(
            node=stale_node,
            source_type="agent",
            source_ref_id=self.agent.id,
        )

        response = self.client.post(
            "/api/v1/protection/backup-target-validations/",
            {"sources": [self._source()]},
            format="json",
            **self._headers(),
        )

        self.assertEqual(response.data["results"][0]["status"], "success")
        execute.assert_called_once()

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_s3_clock_skew_reports_actionable_error_before_generic_status(
        self, execute
    ):
        clock_skew_messages = (
            "The difference between the request time and the server's time is too large.",
            "RequestTimeTooSkewed",
            "request time is too skewed",
        )
        for diagnostic in clock_skew_messages:
            with self.subTest(diagnostic=diagnostic):
                execute.return_value = _AgentOutcome(
                    ok=False,
                    status="failed",
                    message=(
                        "open repository: repository is not connected. "
                        "See https://kopia.io/docs/repositories/"
                    ),
                    result={
                        "repository_connect": {
                            "stderr": f"{diagnostic} test-secret-key",
                        },
                        "repository_status": {
                            "stderr": "open repository: repository is not connected",
                        },
                    },
                )

                result = validate_backup_targets(
                    organization_id=self.org.id,
                    sources=[self._source()],
                )

                row = result["results"][0]
                self.assertEqual(row["code"], "S3_CLOCK_SKEW")
                self.assertIn("source host clock", row["message"].lower())
                self.assertIn("trusted NTP", row["message"])
                self.assertEqual(row["details"]["stage"], "repository_connect")
                self.assertEqual(
                    row["details"]["remediation"],
                    "synchronize_source_time",
                )
                self.assertNotIn("test-secret-key", json.dumps(row))
                self.assertNotIn("repository is not connected", row["message"])

    @mock.patch("apps.protection.services.backup_target_validation._managed_validation_authority")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_reports_execution_agent_clock_skew_without_raw_result(self, execute, authority):
        authority.return_value = {"repository_authority": object()}
        for offset, direction in ((120, "ahead of"), (-125, "behind")):
            with self.subTest(offset=offset):
                execute.return_value = _AgentOutcome(
                    ok=False, status="failed", message="test-secret-key",
                    result={
                        "error_code": "AGENT_CLOCK_SKEW",
                        "clock_limit_seconds": 120,
                        "clock_offset_seconds": offset,
                        "execution_node_name": "Untrusted agent-provided name",
                        "arbitrary_field": "test-secret-key",
                    },
                )
                row = validate_backup_targets(
                    organization_id=self.org.id, sources=[self._source()],
                )["results"][0]
                self.assertEqual(row["code"], "AGENT_CLOCK_SKEW")
                self.assertEqual(row["details"]["clock_offset_seconds"], offset)
                self.assertEqual(row["details"]["clock_limit_seconds"], 120)
                self.assertIn(f"{abs(offset)} seconds {direction}", row["message"])
                self.assertTrue(row["details"]["execution_node_name"])
                self.assertNotIn("Untrusted agent-provided name", json.dumps(row))
                self.assertNotIn("test-secret-key", json.dumps(row))

    @mock.patch("apps.protection.services.backup_target_validation._managed_validation_authority")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_distinguishes_expired_credentials_and_unverified_time(self, execute, authority):
        authority.return_value = {"repository_authority": object()}
        for agent_code, expected in (
            ("REPOSITORY_CREDENTIAL_EXPIRED", "REPOSITORY_CREDENTIAL_EXPIRED"),
            ("AGENT_CLOCK_SKEW", "AGENT_TIME_REFERENCE_UNVERIFIED"),
        ):
            with self.subTest(code=agent_code):
                execute.return_value = _AgentOutcome(
                    ok=False, status="failed", message="test-secret-key",
                    result={"error_code": agent_code, "clock_offset_seconds": -119, "clock_limit_seconds": 120},
                )
                row = validate_backup_targets(
                    organization_id=self.org.id, sources=[self._source()],
                )["results"][0]
                self.assertEqual(row["code"], expected)
                self.assertNotIn("clock_offset_seconds", row["details"])
                self.assertNotIn("test-secret-key", json.dumps(row))

    @mock.patch("apps.protection.services.backup_target_validation._managed_validation_authority")
    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_managed_s3_legacy_failure_and_storage_time_rejection_are_distinct(self, execute, authority):
        authority.return_value = {"repository_authority": object()}
        for result, message, code in (
            ({}, "temporary storage credential refresh failed before the safety deadline",
             "MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED"),
            ({"error_code": "REPOSITORY_CREDENTIAL_INVALID"}, "invalid response",
             "MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED"),
            ({"error_code": "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE", "clock_offset_estimate_seconds": -91},
             "lifetime out of range", "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE"),
            ({"error_code": "S3_REQUEST_TIME_REJECTED", "clock_offset_estimate_seconds": 91},
             "denied by storage", "S3_REQUEST_TIME_REJECTED"),
            ({"error_code": "REPOSITORY_OWNERSHIP_INVALID"}, "RequestTimeTooSkewed", "S3_REQUEST_TIME_REJECTED"),
            ({"error_code": "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED"}, "denied by controller",
             "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED"),
        ):
            with self.subTest(code=code, message=message):
                execute.return_value = _AgentOutcome(
                    ok=False, status="failed", message=message, result=result, task_id="validation-task-id",
                    error_details={"suggestions": [{"detail": "Check NAS share permissions."}]},
                )
                row = validate_backup_targets(organization_id=self.org.id, sources=[self._source()])["results"][0]
                self.assertEqual(row["code"], code)
                self.assertEqual(row["task_id"], "validation-task-id")
                self.assertEqual(row["details"]["execution_node_name"], self.agent.name)
                self.assertEqual(row["details"].get("clock_offset_estimate_seconds"),
                                 result.get("clock_offset_estimate_seconds"))
                self.assertNotIn("clock_limit_seconds", row["details"])
                self.assertNotIn("NAS", str(row))

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_s3_non_clock_failure_keeps_existing_connection_error(self, execute):
        execute.return_value = _AgentOutcome(
            ok=False,
            status="failed",
            message="error connecting to repository: access denied",
            result={
                "repository_connect": {
                    "stderr": "error connecting to repository: access denied",
                }
            },
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[self._source()],
        )

        row = result["results"][0]
        self.assertEqual(row["code"], "S3_CONNECTION_FAILED")
        self.assertEqual(
            row["message"], "error connecting to repository: access denied"
        )

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_s3_ownership_marker_failure_keeps_structured_repository_guidance(
        self, execute
    ):
        for message, reason in (
            ("repository ownership marker is missing", "marker_missing"),
            ("physical repository ownership belongs to another repository", "marker_mismatch"),
            ("selected S3 prefix contains another managed repository", "nested_repository"),
            ("unable to read repository ownership marker: access denied", "ownership_invalid"),
        ):
            with self.subTest(reason=reason):
                execute.return_value = _AgentOutcome(
                    ok=False,
                    status="failed",
                    message=message,
                    result={"error_code": "REPOSITORY_OWNERSHIP_INVALID"},
                    task_id="ownership-task",
                )
                result = validate_backup_targets(
                    organization_id=self.org.id,
                    sources=[self._source()],
                )

                row = result["results"][0]
                self.assertEqual(row["code"], "REPOSITORY_OWNERSHIP_INVALID")
                self.assertEqual(row["details"]["repository_type"], "s3")
                self.assertEqual(row["details"]["ownership_error"], reason)
                self.assertEqual(row["task_id"], "ownership-task")
                self.assertEqual(
                    row["details"]["remediation"], "review_repository_ownership"
                )
                payload = execute.call_args.kwargs["payload"]
                self.assertFalse(payload["skip_ownership_check"])
                self.assertNotIn("allow_ownership_adoption", payload)

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_direct_nas_only_tests_isolated_mount_and_unmounts(self, execute):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="direct-nas",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.UNVERIFIED,
            config={
                "server_address": "10.0.0.30",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        execute.return_value = _AgentOutcome(
            ok=True,
            status="success",
            message="",
            result={},
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        self.assertEqual(result["status"], "success", result)
        self.assertEqual(
            [call.kwargs["kind"] for call in execute.call_args_list],
            ["nas.test", "nas.unmount"],
        )
        test_payload = execute.call_args_list[0].kwargs["payload"]
        self.assertTrue(test_payload["cleanup_after_test"])
        self.assertTrue(test_payload["require_write"])
        self.assertIn("/mounts/validations/", test_payload["mount_point"])
        self.assertNotIn("repository", test_payload)

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_direct_nas_owned_location_repairs_persistent_mount(self, execute):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="active-direct-nas",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            config={
                "server_address": "10.0.0.30",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        repository_subdir = f"hp-repos/agent-{self.agent.id}"
        reserve_direct_nas_location(
            repository=repository,
            node_id=self.agent.id,
            repository_subdir=repository_subdir,
        )
        mark_repository_location_owned(
            repository,
            owner_node_id=self.agent.id,
            repository_subdir=repository_subdir,
        )
        mark_repository_location_ownership_verified(
            repository,
            owner_node_id=self.agent.id,
            repository_subdir=repository_subdir,
        )
        execute.return_value = _AgentOutcome(
            ok=True,
            status="success",
            message="",
            result={"ownership_verified": True},
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        self.assertEqual(result["status"], "success", result)
        execute.assert_called_once()
        self.assertEqual(execute.call_args.kwargs["kind"], "repo.status")
        payload = execute.call_args.kwargs["payload"]
        self.assertTrue(payload["repair_mount"])
        self.assertEqual(payload["repository"]["subdir"], repository_subdir)

    def test_direct_nas_unverified_existing_location_does_not_probe_isolated_mount(
        self,
    ):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="unverified-direct-nas",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.UNVERIFIED,
            config={
                "server_address": "10.0.0.30",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        repository_subdir = f"hp-repos/agent-{self.agent.id}"
        claim = reserve_direct_nas_location(
            repository=repository,
            node_id=self.agent.id,
            repository_subdir=repository_subdir,
        )
        claim.state = RepositoryLocationClaim.State.RESIDUAL
        claim.save(update_fields=["state", "updated_at"])

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["results"][0]["code"], "REPOSITORY_OWNERSHIP_INVALID")

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_direct_nas_reports_structured_mount_helper_guidance(self, execute):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="direct-nas-missing-helper",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.UNVERIFIED,
            config={
                "server_address": "10.0.0.30",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        execute.side_effect = [
            _AgentOutcome(
                ok=False,
                status="failed",
                message=(
                    "mount NFS export: nfs-common is not installed "
                    "(missing mount.nfs helper)"
                ),
                result={
                    "error_code": "NAS_MOUNT_HELPER_MISSING",
                    "remediation": "install_nas_mount_helper",
                    "dependency": "nfs-common",
                    "helper": "mount.nfs",
                    "ignored": "must-not-be-exposed",
                },
            ),
            _AgentOutcome(ok=True, status="success", message="", result={}),
        ]

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        row = result["results"][0]
        self.assertEqual(row["code"], "NAS_MOUNT_FAILED")
        self.assertNotIn("proxy", row["message"].lower())
        self.assertNotIn("on this host", row["message"].lower())
        self.assertEqual(
            row["details"],
            {
                "stage": "mount_helper",
                "remediation": "install_nas_mount_helper",
                "dependency": "nfs-common",
                "helper": "mount.nfs",
                "execution_node_name": "validation-agent",
                "execution_node_address": "10.0.0.20",
            },
        )
        self.assertNotIn("ignored", row["details"])

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_direct_nas_keeps_old_agent_failure_message_generic(self, execute):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="direct-nas-old-agent",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.UNVERIFIED,
            config={
                "server_address": "10.0.0.30",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        execute.side_effect = [
            _AgentOutcome(
                ok=False,
                status="failed",
                message="legacy mount failure",
                result={},
            ),
            _AgentOutcome(ok=True, status="success", message="", result={}),
        ]

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        row = result["results"][0]
        self.assertEqual(row["code"], "NAS_MOUNT_FAILED")
        self.assertEqual(row["message"], "legacy mount failure")
        self.assertEqual(
            row["details"],
            {
                "execution_node_name": "validation-agent",
                "execution_node_address": "10.0.0.20",
            },
        )

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_non_linux_agent_direct_nas_fails_before_task_dispatch(self, execute):
        windows_agent = Node.objects.create(
            organization=self.org,
            name="validation-windows-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.21",
            os_name="Windows Server 2022",
        )

        for protocol in (Repository.NasProtocol.NFS, Repository.NasProtocol.SMB):
            with self.subTest(protocol=protocol):
                repository = Repository.objects.create(
                    organization_id=self.org.id,
                    name=f"direct-{protocol}-windows",
                    repo_type=Repository.Type.NAS,
                    nas_protocol=protocol,
                    status=Repository.Status.CREATED,
                    health=Repository.Health.UNVERIFIED,
                    config={
                        "server_address": "10.0.0.32",
                        "share_path": "/backup",
                        "kopia_password": "direct-kopia-password",
                    },
                )

                result = validate_backup_targets(
                    organization_id=self.org.id,
                    sources=[
                        {
                            "key": f"direct-{protocol}-windows-row",
                            "source_type": "agent",
                            "source_ref_id": windows_agent.id,
                            "repository_id": repository.id,
                            "repository_endpoint_type": "external",
                        }
                    ],
                )

                self.assertEqual(result["status"], "failed", result)
                row = result["results"][0]
                self.assertEqual(row["code"], "REPOSITORY_INCOMPATIBLE")
                self.assertIn("only with Linux Host sources", row["message"])

        execute.assert_not_called()

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_direct_nas_cleanup_failure_fails_the_row(self, execute):
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="direct-nas-cleanup-failure",
            repo_type=Repository.Type.NAS,
            nas_protocol=Repository.NasProtocol.NFS,
            status=Repository.Status.CREATED,
            health=Repository.Health.UNVERIFIED,
            config={
                "server_address": "10.0.0.31",
                "share_path": "/backup",
                "kopia_password": "direct-kopia-password",
            },
        )
        execute.side_effect = [
            _AgentOutcome(ok=True, status="success", message="", result={}),
            _AgentOutcome(
                ok=False,
                status="failed",
                message="device is busy",
                result={},
            ),
        ]

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "direct-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["code"], "CLEANUP_FAILED")
        self.assertIn("device is busy", result["results"][0]["message"])

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_same_proxy_repository_is_probed_directly(self, execute):
        proxy = Node.objects.create(
            organization=self.org,
            name="shared-source-repository-proxy",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.41",
        )
        source = SourceResource.objects.create(
            organization=self.org,
            name="same-proxy-nas-source",
            resource_type=ResourceType.NAS,
            bound_node=proxy,
            availability="online",
            config={
                "protocol": "nfs",
                "server": "10.0.0.50",
                "export_path": "/source",
            },
        )
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="same-proxy-fs",
            repo_type=Repository.Type.PROXY_FS,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            bind_node_type=Repository.BindNodeType.PROXY,
            bind_node_id=proxy.id,
            config={
                "proxy_node_dir": "/srv/backups",
                "kopia_password": "proxy-kopia-password",
            },
        )
        execute.return_value = _AgentOutcome(
            ok=True,
            status="success",
            message="",
            result={},
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "same-proxy-row",
                    "source_type": "nas",
                    "source_ref_id": source.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        self.assertEqual(result["status"], "success", result)
        execute.assert_called_once()
        call = execute.call_args.kwargs
        self.assertEqual(call["node_id"], proxy.id)
        self.assertEqual(call["kind"], "repo.status")
        self.assertTrue(call["payload"]["health_only"])

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_cross_node_proxy_repository_reuses_server_and_stops_it(self, execute):
        proxy = Node.objects.create(
            organization=self.org,
            name="repository-proxy",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.40",
        )
        agent_two = Node.objects.create(
            organization=self.org,
            name="validation-agent-two",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.21",
        )
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="proxy-fs",
            repo_type=Repository.Type.PROXY_FS,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            bind_node_type=Repository.BindNodeType.PROXY,
            bind_node_id=proxy.id,
            config={
                "proxy_node_dir": "/srv/backups",
                "kopia_password": "proxy-kopia-password",
            },
        )

        def outcome(**kwargs):
            if kwargs["kind"] == "repository.server.start":
                return _AgentOutcome(
                    ok=True,
                    status="success",
                    message="",
                    result={
                        "server_url": "https://10.0.0.40:51515",
                        # Agent task results are scrubbed before this outcome is
                        # consumed.  Validation must still pass the original
                        # in-memory password to the cross-node probe.
                        "password": "******",
                        "server_cert_fingerprint": "ABC123",
                    },
                )
            return _AgentOutcome(
                ok=True,
                status="success",
                message="",
                result={},
            )

        execute.side_effect = outcome
        sources = [
            {
                "key": "agent-one",
                "source_type": "agent",
                "source_ref_id": self.agent.id,
                "repository_id": repository.id,
                "repository_endpoint_type": "external",
            },
            {
                "key": "agent-two",
                "source_type": "agent",
                "source_ref_id": agent_two.id,
                "repository_id": repository.id,
                "repository_endpoint_type": "external",
            },
        ]

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=sources,
        )

        self.assertEqual(result["status"], "success", result)
        kinds = [call.kwargs["kind"] for call in execute.call_args_list]
        self.assertEqual(kinds.count("repository.server.start"), 1)
        self.assertEqual(kinds.count("repository.server.stop"), 1)
        self.assertEqual(kinds.count("repo.status"), 2)
        start_call = next(
            call
            for call in execute.call_args_list
            if call.kwargs["kind"] == "repository.server.start"
        )
        self.assertEqual(start_call.kwargs["payload"]["public_host"], "10.0.0.40")
        self.assertEqual(
            start_call.kwargs["payload"]["public_host_source"],
            "node.ip_address",
        )
        probe_passwords = {
            call.kwargs["payload"]["repository"]["password"]
            for call in execute.call_args_list
            if call.kwargs["kind"] == "repo.status"
        }
        self.assertEqual(len(probe_passwords), 1)
        probe_password = probe_passwords.pop()
        self.assertNotEqual(probe_password, "******")
        self.assertEqual(probe_password, start_call.kwargs["payload"]["password"])
        probe_calls = [
            call
            for call in execute.call_args_list
            if call.kwargs["kind"] == "repo.status"
        ]
        self.assertTrue(
            all(call.kwargs["payload"]["health_only"] for call in probe_calls)
        )

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_cross_node_proxy_repository_reports_actionable_failure_codes(
        self, execute
    ):
        proxy = Node.objects.create(
            organization=self.org,
            name="repository-proxy-errors",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            ip_address="10.0.0.45",
        )
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="proxy-fs-errors",
            repo_type=Repository.Type.PROXY_FS,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            bind_node_type=Repository.BindNodeType.PROXY,
            bind_node_id=proxy.id,
            config={
                "proxy_node_dir": "/srv/backups",
                "kopia_password": "proxy-kopia-password",
            },
        )
        source = {
            "key": "proxy-error-row",
            "source_type": "agent",
            "source_ref_id": self.agent.id,
            "repository_id": repository.id,
            "repository_endpoint_type": "external",
        }

        cases = (
            (
                "no available Repository Server port in TCP range 51515-52014",
                None,
                "PROXY_REPOSITORY_SERVER_PORT_EXHAUSTED",
                "server_start",
            ),
            (
                "kopia server failed to start",
                None,
                "PROXY_REPOSITORY_SERVER_START_FAILED",
                "server_start",
            ),
            (
                None,
                "dial tcp 10.0.0.45:51515: i/o timeout",
                "PROXY_REPOSITORY_SERVER_UNREACHABLE",
                "source_probe",
            ),
            (
                None,
                "TLS certificate fingerprint mismatch",
                "PROXY_REPOSITORY_SERVER_CONNECTION_FAILED",
                "source_probe",
            ),
        )
        for start_message, probe_message, expected_code, expected_stage in cases:
            with self.subTest(code=expected_code):
                execute.reset_mock()

                def outcome(**kwargs):
                    kind = kwargs["kind"]
                    if kind == "repository.server.start" and start_message:
                        return _AgentOutcome(
                            ok=False,
                            status="failed",
                            message=start_message,
                            result={},
                        )
                    if kind == "repository.server.start":
                        return _AgentOutcome(
                            ok=True,
                            status="success",
                            message="",
                            result={
                                "server_url": "https://10.0.0.45:51515",
                                "server_cert_fingerprint": "ABC123",
                            },
                        )
                    if kind == "repo.status":
                        return _AgentOutcome(
                            ok=False,
                            status="failed",
                            message=str(probe_message or ""),
                            result={},
                        )
                    return _AgentOutcome(
                        ok=True,
                        status="success",
                        message="",
                        result={},
                    )

                execute.side_effect = outcome
                result = validate_backup_targets(
                    organization_id=self.org.id,
                    sources=[source],
                )

                row = result["results"][0]
                self.assertEqual(row["code"], expected_code, row)
                self.assertEqual(row["details"]["stage"], expected_stage)
                self.assertEqual(row["details"]["proxy_address"], "10.0.0.45")
                self.assertEqual(row["details"]["port_range"], "51515-52014")
                self.assertNotIn("proxy-kopia-password", json.dumps(row))

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_cross_node_proxy_repository_reports_missing_address_without_dispatch(
        self, execute
    ):
        proxy = Node.objects.create(
            organization=self.org,
            name="repository-proxy-no-address",
            role=Node.Role.PROXY,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
        )
        repository = Repository.objects.create(
            organization_id=self.org.id,
            name="proxy-fs-no-address",
            repo_type=Repository.Type.PROXY_FS,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            bind_node_type=Repository.BindNodeType.PROXY,
            bind_node_id=proxy.id,
            config={"proxy_node_dir": "/srv/backups"},
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    "key": "missing-address-row",
                    "source_type": "agent",
                    "source_ref_id": self.agent.id,
                    "repository_id": repository.id,
                    "repository_endpoint_type": "external",
                }
            ],
        )

        row = result["results"][0]
        self.assertEqual(row["code"], "PROXY_REPOSITORY_SERVER_ADDRESS_MISSING")
        self.assertEqual(row["details"]["stage"], "address_resolution")
        execute.assert_not_called()

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_offline_source_returns_row_failure_without_dispatch(self, execute):
        self.agent.availability = Node.Availability.OFFLINE
        self.agent.save(update_fields=["availability"])

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[self._source()],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["code"], "SOURCE_NODE_OFFLINE")
        execute.assert_not_called()

    @mock.patch("apps.protection.services.backup_target_validation._execute_agent_task")
    def test_cross_organization_sources_and_repositories_are_rejected(self, execute):
        other_org = Organization.objects.create(
            key="other-target-validation-org",
            name="Other Target Validation Org",
        )
        other_agent = Node.objects.create(
            organization=other_org,
            name="other-validation-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
        )
        other_repository = Repository.objects.create(
            organization_id=other_org.id,
            name="other-validation-s3",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_platform=Repository.S3Platform.CUSTOM,
            s3_bucket="other-validation-bucket",
            config={
                "endpoint": "other-s3.example.test:9000",
                "access_key_id": "other-access-key",
                "secret_access_key": "other-secret-key",
                "kopia_password": "other-kopia-password",
            },
        )

        result = validate_backup_targets(
            organization_id=self.org.id,
            sources=[
                {
                    **self._source(key="foreign-repository"),
                    "repository_id": other_repository.id,
                },
                {
                    **self._source(key="foreign-source"),
                    "source_ref_id": other_agent.id,
                },
            ],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            [item["code"] for item in result["results"]],
            ["REPOSITORY_NOT_FOUND", "SOURCE_NOT_FOUND"],
        )
        execute.assert_not_called()

    @mock.patch("apps.protection.services.backup_target_validation.cancel_agent_task")
    @mock.patch("apps.protection.services.backup_target_validation.wait_for_agent_task")
    @mock.patch(
        "apps.protection.services.backup_target_validation.run_agent_task_async"
    )
    def test_wait_failure_cancels_task_and_persists_no_plaintext_secret(
        self,
        run_async,
        wait_for_task,
        cancel_task,
    ):
        run_async.return_value = SimpleNamespace(task_id="validation-task-id")
        wait_for_task.side_effect = RuntimeError("transport failed")
        secret = "validation-password-value"

        outcome = _execute_agent_task(
            organization_id=self.org.id,
            node_id=self.agent.id,
            kind="repo.status",
            payload={"repository": {"password": secret}},
            request_id="validation-request-id",
            registry=_ActivityRegistry(),
            deadline=time.monotonic() + 10,
            max_wait_seconds=5,
        )

        self.assertFalse(outcome.ok)
        self.assertNotIn("transport failed", outcome.message)
        cancel_task.assert_called_once_with(
            task_id="validation-task-id",
            reason="backup target validation operation failed",
        )
        persisted = run_async.call_args.kwargs["persisted_payload"]
        self.assertNotIn(secret, json.dumps(persisted))
        self.assertEqual(persisted["repository"]["password"], "******")

    @mock.patch("apps.protection.services.backup_target_validation.cancel_agent_task")
    @mock.patch("apps.protection.services.backup_target_validation.wait_for_agent_task")
    @mock.patch(
        "apps.protection.services.backup_target_validation.run_agent_task_async"
    )
    def test_timeout_cancels_task_and_scrubs_persisted_result(
        self,
        run_async,
        wait_for_task,
        cancel_task,
    ):
        secret = "result-password-value"
        node_task = SimpleNamespace(
            pk="validation-task-id",
            id="validation-task-id",
            status=NodeTask.Status.RUNNING,
            result={"password": secret, "detail": f"password={secret}"},
            last_error=f"password={secret}",
        )
        run_async.return_value = SimpleNamespace(
            task_id="validation-task-id",
            task=node_task,
        )
        wait_for_task.return_value = SimpleNamespace(
            task=node_task,
            ok=False,
            timed_out=True,
        )

        with mock.patch.object(NodeTask.objects, "filter") as task_filter:
            outcome = _execute_agent_task(
                organization_id=self.org.id,
                node_id=self.agent.id,
                kind="repo.status",
                payload={"repository": {"password": secret}},
                request_id="validation-request-id",
                registry=_ActivityRegistry(),
                deadline=time.monotonic() + 10,
                max_wait_seconds=5,
            )

        self.assertTrue(outcome.timed_out)
        self.assertNotIn(secret, json.dumps(outcome.result))
        cancel_task.assert_called_once_with(
            task_id="validation-task-id",
            reason="backup target validation operation timed out",
        )
        update = task_filter.return_value.update.call_args.kwargs
        self.assertNotIn(secret, json.dumps(update))
        self.assertEqual(update["result"]["password"], "******")
