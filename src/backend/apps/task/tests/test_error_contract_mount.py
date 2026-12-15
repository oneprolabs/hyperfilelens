from types import SimpleNamespace
from uuid import uuid4

from django.test import SimpleTestCase

from apps.task.error_contract import node_task_error_contract


class NodeTaskErrorContractTests(SimpleTestCase):
    def credential_failure(self, **overrides):
        values = {
            "id": uuid4(), "node_id": 42, "kind": "repo.status",
            "status": "failed", "correlation_id": "target-validation",
            "last_error": "temporary storage credential authorization failed",
            "payload": {"repository_id": 9}, "result": {},
        }
        return SimpleNamespace(**{**values, **overrides})

    def test_managed_s3_legacy_refresh_failure_never_uses_nas_guidance(self):
        task = self.credential_failure(
            correlation_type="protection.target_validation",
            payload={"probe": "backup_target_validation", "repository": {
                "id": 9, "type": "s3", "credential_mode": "repository_temporary_identity_v1",
            }},
            last_error="temporary storage credential refresh failed before the safety deadline",
            result={"suggestions": [{"code": "review_mount", "detail": "Check the NAS address."}]},
        )
        contract = node_task_error_contract(task)
        self.assertEqual(contract["error_code"], "MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED")
        self.assertEqual(contract["task_uuid"], str(task.id))
        self.assertIn("task ID", contract["suggestions"][0]["detail"])
        self.assertNotIn("NAS", str(contract))
        self.assertNotIn("have expired", str(contract))

        # Restoration and static S3 cannot opt into the presentation via Agent output.
        for probe, mode in (("restore_target_validation", "repository_temporary_identity_v1"),
                            ("backup_target_validation", "static")):
            task.payload["probe"] = probe
            task.payload["repository"]["credential_mode"] = mode
            self.assertEqual(node_task_error_contract(task)["error_code"], "AGENT.TASK_FAILED")

    def test_managed_s3_structured_time_error_uses_bound_execution_node(self):
        task = self.credential_failure(
            correlation_type="protection.target_validation",
            payload={"probe": "backup_target_validation", "repository": {
                "id": 9, "type": "s3", "credential_mode": "repository_temporary_identity_v1",
            }},
            node=SimpleNamespace(name="execution-proxy"),
            result={"error_code": "AGENT_CLOCK_SKEW", "clock_limit_seconds": 120,
                    "clock_offset_seconds": -145, "execution_node_name": "untrusted name"},
        )
        contract = node_task_error_contract(task)
        self.assertIn("execution-proxy is at least 145 seconds behind", contract["summary"])
        self.assertNotIn("untrusted name", str(contract))

    def test_managed_s3_lifetime_mismatch_advises_checking_executor_without_asserting_skew(self):
        code = "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE"
        task = self.credential_failure(
            correlation_type="protection.target_validation",
            payload={"probe": "backup_target_validation", "repository": {
                "id": 9, "type": "s3", "credential_mode": "repository_temporary_identity_v1",
            }},
            node=SimpleNamespace(name="execution-proxy"),
            result={"error_code": code, "clock_offset_seconds": -90},
        )
        contract = node_task_error_contract(task)
        self.assertEqual(contract["error_code"], code)
        self.assertIn("before connecting", contract["summary"])
        self.assertIn("does not confirm", contract["summary"])
        self.assertIn("system time on execution-proxy", contract["suggestions"][0]["detail"])
        self.assertNotRegex(contract["summary"], r"(?i)credential|lease")
        self.assertIn("retry validation", contract["suggestions"][0]["detail"])
        self.assertNotIn("clock_offset_seconds", str(contract))
        self.assertNotIn("NAS", str(contract))

        for estimate, expected in ((-91, "behind"), (91, "ahead of"), (True, None), (86401, None), (0, None)):
            with self.subTest(estimate=estimate):
                task.result["clock_offset_estimate_seconds"] = estimate
                converted = node_task_error_contract(task)
                if expected:
                    self.assertEqual(converted["technical_detail"]["clock_offset_estimate_seconds"], estimate)
                    self.assertIn(f"about 91 seconds {expected}", converted["summary"])
                    self.assertNotIn("120", converted["summary"])
                else:
                    self.assertNotIn("clock_offset_estimate_seconds", converted["technical_detail"])

    def test_existing_agent_credential_denial_gets_repository_guidance(self):
        contract = node_task_error_contract(self.credential_failure())

        self.assertEqual(contract["error_code"], "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED")
        self.assertEqual(contract["summary"], "Temporary storage credential authorization failed.")
        self.assertEqual(contract["suggestions"][0]["code"], "review_repository_authorization")
        self.assertIn("Retry validation", contract["suggestions"][0]["detail"])
        self.assertNotIn("NAS", str(contract))
        self.assertNotIn("share permissions", str(contract))

    def test_known_credential_denial_replaces_inapplicable_agent_suggestions(self):
        contract = node_task_error_contract(self.credential_failure(result={
            "suggestions": [{"code": "review_mount", "detail": "Check NAS share permissions."}],
        }))
        self.assertEqual(contract["suggestions"][0]["code"], "review_repository_authorization")
        self.assertNotIn("NAS", str(contract["suggestions"]))

    def test_unrelated_denials_and_explicit_agent_codes_are_not_reclassified(self):
        for overrides in (
            {"last_error": "HTTP 403 Forbidden"},
            {"last_error": "untrusted response: temporary storage credential authorization failed"},
            {"kind": "nas.test"},
            {"result": {"error_code": "ANOTHER_FAILURE"}},
        ):
            with self.subTest(overrides=overrides):
                contract = node_task_error_contract(self.credential_failure(**overrides))
                self.assertNotEqual(
                    contract["error_code"], "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED",
                )

    def test_timeout_and_cancellation_keep_their_original_outcome(self):
        timeout = node_task_error_contract(self.credential_failure(), timed_out=True)
        self.assertEqual(timeout["error_code"], "AGENT.TIMEOUT")
        self.assertEqual(timeout["outcome"], "timeout")
        cancelled = node_task_error_contract(self.credential_failure(status="canceled"))
        self.assertEqual(cancelled["outcome"], "cancelled")
        self.assertNotEqual(cancelled["error_code"], "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED")

    def test_connection_test_timeout_uses_connection_step_and_timeout_code(self):
        task = SimpleNamespace(
            id=uuid4(),
            node_id=42,
            kind="nas.test",
            status="running",
            correlation_id="source-9",
            last_error="",
            payload={"resource_id": 9},
            result={},
        )

        contract = node_task_error_contract(task, timed_out=True)

        self.assertEqual(contract["error_code"], "AGENT.TIMEOUT")
        self.assertEqual(contract["failed_step"], "connection test")
        self.assertEqual(contract["outcome"], "timeout")

    def test_failed_nas_mount_exposes_safe_structured_details(self):
        task = SimpleNamespace(
            id=uuid4(),
            node_id=42,
            kind="nas.mount",
            status="failed",
            correlation_id="source-7",
            last_error="permission denied password=secret-value",
            payload={"source_resource_id": 7, "source_name": "NAS source"},
            result={"error_code": "NAS.PERMISSION_DENIED", "endpoint": "nas.example"},
        )

        contract = node_task_error_contract(task)

        self.assertEqual(contract["severity"], "error")
        self.assertEqual(contract["outcome"], "failed")
        self.assertEqual(contract["error_code"], "NAS.PERMISSION_DENIED")
        self.assertEqual(contract["task_uuid"], str(task.id))
        self.assertEqual(contract["correlation_id"], "source-7")
        self.assertNotIn("secret-value", str(contract))
        self.assertEqual(contract["entities"][0]["type"], "source")

    def test_unmount_residue_is_a_warning(self):
        task = SimpleNamespace(
            id=uuid4(),
            node_id=42,
            kind="nas.unmount",
            status="success",
            correlation_id="source-8",
            last_error="",
            payload={"source_resource_id": 8},
            result={
                "cleanup_complete": False,
                "retained_resources": ["mount"],
                "warnings": [{"code": "MOUNT_BUSY", "detail": "Mount is busy"}],
            },
        )

        contract = node_task_error_contract(task)

        self.assertEqual(contract["severity"], "warning")
        self.assertEqual(contract["outcome"], "partial")
        self.assertFalse(contract["cleanup_complete"])
        self.assertEqual(contract["retained_resources"], ["mount"])

    def test_s3_repository_ownership_failure_does_not_use_nas_guidance(self):
        task = SimpleNamespace(
            id=uuid4(),
            node_id=42,
            kind="repo.status",
            status="failed",
            correlation_id="repository-9",
            last_error="repository ownership marker is missing",
            payload={"repository_id": 9},
            result={
                "repository_type": "s3",
                "error_code": "REPOSITORY_OWNERSHIP_INVALID",
            },
        )

        contract = node_task_error_contract(task)

        self.assertEqual(
            contract["summary"],
            "S3 repository ownership could not be verified.",
        )
        self.assertEqual(
            contract["suggestions"][0]["code"],
            "review_repository_ownership",
        )
        self.assertNotIn("NAS address", str(contract))
