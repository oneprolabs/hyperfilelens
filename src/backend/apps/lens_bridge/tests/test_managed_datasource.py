from __future__ import annotations

import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from django.utils import timezone

from apps.lens_bridge.services import managed_datasource, sl_client


class ManagedDatasourceTests(SimpleTestCase):
    datasource_uuid = uuid.UUID("39ff860b-866a-4c9c-a2c8-d142156c3a76")

    def _knowledge_source(self):
        knowledge_source = MagicMock()
        knowledge_source.id = 42
        knowledge_source.sl_lensnode_uuid = uuid.UUID(
            "ab38d1f1-2295-4da2-806f-d64f58c6e323"
        )
        knowledge_source.sl_datasource_uuid = None
        knowledge_source.workspace_path_on_lensnode = "/workspace/org-1/data/hfl-ks-42"
        knowledge_source.workspace_binding.workspace_uid = uuid.UUID(
            "5f23a26a-ea7d-4aaf-9a64-6e395fd015af"
        )
        return knowledge_source

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_successful_poll_replaces_stale_progress_with_final_counts(self, get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1", "status": "STARTED",
                "policy_fingerprint": managed_datasource.conversion_policy_fingerprint(policy),
                "progress_percent": 50,
                "progress_counts": {"processed": 4, "candidates": 6},
            },
        }
        summary = {
            "total": 7, "candidates": 6, "success": 6,
            "failed": 0, "skipped": 0, "unsupported": 1,
        }
        get_task.return_value = {
            "task_id": "convert-1", "status": "SUCCESS",
            "result": {"conversion_summary": summary},
            "metadata": {"progress_percent": 50},
        }
        managed_datasource.convert_documents(
            ks=ks, sync_state=sync_state, conversion=policy,
        )
        state = sync_state["conversion"]
        self.assertEqual(state["progress_percent"], 100)
        self.assertEqual(state["progress_counts"]["processed"], 7)
        self.assertEqual(state["progress_counts"]["converted"], 6)
        self.assertEqual(state["progress_step"], "completed")

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_poll_keeps_overall_and_phase_metrics_for_progress_normalization(self, get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "policy_fingerprint": managed_datasource.conversion_policy_fingerprint(policy),
            },
        }
        get_task.return_value = {
            "task_id": "convert-1", "status": "STARTED",
            "metadata": {
                "phase": "FINALIZING", "progress_percent": 90,
                "overall_progress_percent": 99,
            },
        }
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy,
            )
        self.assertEqual(sync_state["conversion"]["overall_progress_percent"], 99)
        self.assertEqual(sync_state["conversion"]["progress_phase"], "FINALIZING")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.create_managed_datasource"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasources",
        return_value=[],
    )
    def test_ensure_persists_remote_datasource_uuid(
        self,
        _list_datasources,
        create_datasource,
    ):
        knowledge_source = self._knowledge_source()
        create_datasource.return_value = {
            "uuid": str(self.datasource_uuid),
        }
        sync_state = {}

        result = managed_datasource.ensure_managed_datasource(
            ks=knowledge_source,
            sync_state=sync_state,
        )

        self.assertEqual(result, self.datasource_uuid)
        self.assertEqual(
            knowledge_source.sl_datasource_uuid,
            self.datasource_uuid,
        )
        self.assertEqual(
            sync_state["managed_datasource"]["operation_status"],
            "confirmed",
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    def test_conversion_persists_partial_failure_as_warning(
        self,
        start_conversion,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        start_conversion.return_value = {
            "task_id": "convert-1",
            "task_execution_id": 9,
            "status": "PENDING",
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "SUCCESS",
            "finished_at": "2026-08-03T04:00:00Z",
            "result": {
                "conversion_summary": {
                    "candidates": 2,
                    "total": 2,
                    "success": 1,
                    "failed": 1,
                    "skipped": 0,
                    "unsupported": 0,
                    "items": [],
                }
            },
            "metadata": {},
        }
        sync_state = {}

        with self.assertRaises(
            managed_datasource.ManagedDatasourcePending
        ):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion={"document": True},
            )

        summary = managed_datasource.convert_documents(
            ks=knowledge_source,
            sync_state=sync_state,
            conversion={"document": True},
        )

        self.assertEqual(summary["success"], 1)
        self.assertIn(
            "CONVERSION_PARTIAL_FAILED",
            sync_state["conversion"]["warnings"],
        )
        self.assertIn(
            "VISUAL_MODEL_NOT_CONFIGURED",
            sync_state["conversion"]["warnings"],
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_dispatched_revocation_waits_for_lensnode_callback(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "REVOKED",
            "updated_at": "2026-08-03T04:00:00Z",
            "metadata": {
                "datasource_conversion_request_id": "request-1",
                "manual_revoked_at": "2026-08-03T04:00:00Z",
            },
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

        get_task.return_value["metadata"]["conversion_summary"] = {}
        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

        get_task.return_value["metadata"][
            "lensnode_final_callback_at"
        ] = "2026-08-03T04:00:01Z"
        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_partial_summary_before_timeout_does_not_confirm_stop(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "updated_at": "2026-08-03T04:00:00Z",
            "metadata": {
                "datasource_conversion_request_id": "request-1",
                "timeout_cancelled_at": "2026-08-03T04:00:00Z",
                "conversion_summary": {"success": 1},
            },
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

        get_task.return_value["metadata"][
            "conversion_stop_acknowledged_at"
        ] = "2026-08-03T04:00:02Z"
        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_revocation_before_dispatch_is_already_stopped(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "REVOKED",
            "metadata": {
                "manual_revoked_at": "2026-08-03T04:00:00Z",
                "stop_confirmation_source": "queued_before_dispatch",
            },
        }

        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_plain_revoked_task_does_not_confirm_stop(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "REVOKED",
            "metadata": {},
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    def test_structured_stop_proves_exact_executor_is_fenced(self):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        ks.sync_state_json = {"conversion": {"task_id": "convert-1"}}
        metadata = {
            "datasource_uuid": str(self.datasource_uuid),
            "stop_confirmation_state": "confirmed",
            "stop_confirmation_task_id": "convert-1",
            "stop_confirmation_source": "lensnode_absent_fenced",
            "stop_confirmed_at": "2026-08-03T04:00:00Z",
        }
        proof = {"task_id": "convert-1", "status": "REVOKED", "metadata": metadata}
        self.assertTrue(managed_datasource.assess_conversion_stop(ks, task_response=proof).confirmed)
        for override in (
            {"stop_confirmation_task_id": "other-task"},
            {"datasource_uuid": "other-source"},
            {"stop_confirmed_at": ""},
            {"stop_confirmation_source": "lensnode_active_operations_absent"},
        ):
            with self.subTest(override=override):
                assessment = managed_datasource.assess_conversion_stop(
                    ks, task_response={**proof, "metadata": {**metadata, **override}},
                )
                self.assertFalse(assessment.confirmed)

    def test_unconfirmed_stop_cannot_be_overridden_by_legacy_proof(self):
        ks = self._knowledge_source()
        ks.sync_state_json = {"conversion": {"task_id": "convert-1"}}
        proof = {
            "task_id": "convert-1", "status": "FAILURE",
            "metadata": {
                "stop_confirmation_state": "unconfirmed",
                "completion_source": "lensnode_callback",
                "stop_confirmation_source": "lensnode_callback",
                "lensnode_final_callback_at": "2026-08-03T04:00:00Z",
                "conversion_summary": {"total": 1},
            },
        }
        self.assertFalse(managed_datasource.assess_conversion_stop(ks, task_response=proof).confirmed)
        proof["metadata"] = {
            "stop_confirmation_source": "lensnode_active_operations_absent",
            "conversion_summary": {"total": 1},
        }
        self.assertFalse(managed_datasource.assess_conversion_stop(ks, task_response=proof).confirmed)

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_lensnode_callback_contract_confirms_stop(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        for status in ("REVOKED", "FAILURE"):
            with self.subTest(status=status):
                get_task.return_value = {
                    "task_id": "convert-1",
                    "status": status,
                    "metadata": {
                        "completion_source": "lensnode_callback",
                        "stop_confirmation_source": "lensnode_callback",
                    },
                }

                assessment = managed_datasource.assess_conversion_stop(
                    knowledge_source
                )

                self.assertTrue(assessment.confirmed)
                self.assertEqual(assessment.task_id, "convert-1")
                self.assertEqual(assessment.remote_status, status)
                self.assertEqual(
                    assessment.stop_confirmation_source,
                    "lensnode_callback",
                )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_partial_lensnode_callback_contract_does_not_confirm_stop(
        self,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "metadata": {"stop_confirmation_source": "lensnode_callback"},
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_audited_manual_confirmation_unblocks_terminal_conversion(self, get_task):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {
                "task_id": "convert-1",
                "manual_stop_confirmation": {
                    "confirmed": True,
                    "task_id": "convert-1",
                },
            }
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "REVOKED",
            "metadata": {
                "datasource_conversion_request_id": "request-1",
                "manual_revoked_at": "2026-08-18T01:00:00Z",
            },
        }

        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_missing_dispatched_task_does_not_prove_conversion_stopped(
        self,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = None

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_mismatched_remote_task_does_not_prove_conversion_stopped(
        self,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "different-task",
            "status": "SUCCESS",
            "metadata": {},
        }

        assessment = managed_datasource.assess_conversion_stop(knowledge_source)

        self.assertFalse(assessment.confirmed)
        self.assertEqual(assessment.reason, "remote_task_identity_mismatch")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks",
        return_value=[],
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value=None,
    )
    def test_missing_known_task_is_not_reposted(
        self,
        _get_task,
        _list_tasks,
        start_conversion,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
                "started_at": timezone.now().isoformat(),
            }
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        start_conversion.assert_not_called()
        self.assertIn("lookup_missing_at", sync_state["conversion"])

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks",
        return_value=[],
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value=None,
    )
    def test_missing_task_reconciliation_does_not_use_conversion_age(
        self, _get_task, _list_tasks
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        state = {
            "task_id": "convert-1",
            "started_at": (timezone.now() - timedelta(hours=11)).isoformat(),
            "policy_fingerprint": (
                managed_datasource.conversion_policy_fingerprint(policy)
            ),
        }
        sync_state = {"conversion": state}

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertNotIn("reconciliation_attention_at", state)

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-1",
            "status": "STARTED",
            "metadata": {"progress_message": "Converting a large document."},
        },
    )
    def test_running_conversion_after_ten_hours_remains_pending(self, _get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "started_at": (timezone.now() - timedelta(hours=11)).isoformat(),
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertEqual(sync_state["conversion"]["status"], "STARTED")

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-1",
            "status": "SUCCESS",
            "result": {"conversion_summary": {"total": 1, "success": 1}},
        },
    )
    def test_success_clears_stale_reconciliation_progress(self, _get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "progress_message": "Document conversion state is being reconciled.",
                "lookup_first_missing_at": timezone.now().isoformat(),
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }

        summary = managed_datasource.convert_documents(
            ks=ks, sync_state=sync_state, conversion=policy
        )
        self.assertEqual(summary["success"], 1)
        self.assertEqual(sync_state["conversion"]["progress_message"], "")
        self.assertNotIn("lookup_first_missing_at", sync_state["conversion"])

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks",
        return_value=[],
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value=None,
    )
    def test_missing_task_keeps_reconciling_after_attention(
        self, _get_task, _list_tasks
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        state = {
            "task_id": "convert-1",
            "lookup_first_missing_at": (
                timezone.now() - timedelta(hours=3)
            ).isoformat(),
            "reconciliation_attention_at": timezone.now().isoformat(),
            "policy_fingerprint": (
                managed_datasource.conversion_policy_fingerprint(policy)
            ),
        }
        sync_state = {"conversion": state}

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertNotIn("error", sync_state["conversion"])
        self.assertIn(
            "needs attention", sync_state["conversion"]["progress_message"]
        )

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks",
        return_value=[{"task_id": "convert-1", "status": "SUCCESS"}],
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value=None,
    )
    def test_listed_success_without_full_result_does_not_complete_conversion(
        self, _get_task, _list_tasks
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        state = {
            "task_id": "convert-1",
            "policy_fingerprint": (
                managed_datasource.conversion_policy_fingerprint(policy)
            ),
        }
        sync_state = {"conversion": state}

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertEqual(sync_state["conversion"]["task_id"], "convert-1")
        self.assertNotEqual(sync_state["conversion"].get("status"), "SUCCESS")
        self.assertIn("full status", sync_state["conversion"]["progress_message"])

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={"task_id": "another-task", "status": "SUCCESS"},
    )
    def test_mismatched_task_response_cannot_complete_conversion(self, _get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertNotEqual(sync_state["conversion"].get("status"), "SUCCESS")
        self.assertEqual(sync_state["conversion"]["task_id"], "convert-1")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        side_effect=sl_client.LensBridgeUnavailable(),
    )
    def test_temporary_poll_failure_is_pending_with_backoff(
        self,
        _get_task,
        start_conversion,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
                "started_at": timezone.now().isoformat(),
            }
        }

        with self.assertRaises(
            managed_datasource.ManagedDatasourcePending
        ) as raised:
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        self.assertGreaterEqual(raised.exception.retry_after_seconds, 15)
        self.assertEqual(
            sync_state["conversion"]["last_transient_operation"],
            "poll_conversion",
        )
        start_conversion.assert_not_called()

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_failed_dispatched_conversion_waits_for_lensnode_callback(
        self,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "metadata": {
                "datasource_conversion_request_id": "request-1",
            },
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

        get_task.return_value["metadata"]["conversion_summary"] = {}
        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={"task_id": "recovered-task", "status": "STARTED"},
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks"
    )
    def test_lost_start_response_is_recovered_without_duplicate_post(
        self,
        list_tasks,
        start_conversion,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        start_conversion.side_effect = sl_client.LensBridgeUnavailable()
        sync_state = {}

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        requested_at = sync_state["conversion"]["start_requested_at"]
        list_tasks.return_value = [
            {
                "id": 17,
                "task_id": "recovered-task",
                "status": "STARTED",
                "created_at": requested_at,
                "metadata": {
                    "conversion": policy,
                    "hfl_operation_id": sync_state["conversion"][
                        "operation_id"
                    ],
                },
            }
        ]

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        self.assertEqual(start_conversion.call_count, 1)
        get_task.assert_called_once_with("recovered-task")
        self.assertEqual(sync_state["conversion"]["task_id"], "recovered-task")
        self.assertIn("recovered_at", sync_state["conversion"])

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value=None,
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks"
    )
    def test_recovered_start_list_success_requires_full_result(
        self, list_tasks, get_task
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        state = {
            "status": "STARTING",
            "operation_id": "operation-1",
            "start_requested_at": timezone.now().isoformat(),
            "policy_fingerprint": (
                managed_datasource.conversion_policy_fingerprint(policy)
            ),
        }
        sync_state = {"conversion": state}
        list_tasks.return_value = [
            {
                "task_id": "convert-1",
                "status": "SUCCESS",
                "created_at": state["start_requested_at"],
                "metadata": {
                    "conversion": policy,
                    "hfl_operation_id": "operation-1",
                },
            }
        ]

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )

        get_task.assert_called_once_with("convert-1")
        self.assertEqual(sync_state["conversion"]["task_id"], "convert-1")
        self.assertEqual(sync_state["conversion"]["status"], "PENDING")
        self.assertNotIn("finished_at", sync_state["conversion"])

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-1",
            "status": "SUCCESS",
            "result": {"conversion_summary": {"total": 1, "success": 1}},
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks"
    )
    def test_recovered_start_completes_with_full_result(self, list_tasks, get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        state = {
            "status": "STARTING",
            "operation_id": "operation-1",
            "start_requested_at": timezone.now().isoformat(),
            "policy_fingerprint": (
                managed_datasource.conversion_policy_fingerprint(policy)
            ),
        }
        sync_state = {"conversion": state}
        list_tasks.return_value = [
            {
                "task_id": "convert-1",
                "status": "SUCCESS",
                "created_at": state["start_requested_at"],
                "metadata": {
                    "conversion": policy,
                    "hfl_operation_id": "operation-1",
                },
            }
        ]

        summary = managed_datasource.convert_documents(
            ks=ks, sync_state=sync_state, conversion=policy
        )
        get_task.assert_called_once_with("convert-1")
        self.assertEqual(summary["success"], 1)
        self.assertEqual(sync_state["conversion"]["status"], "SUCCESS")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks"
    )
    def test_operation_recovery_never_adopts_a_policy_only_match(
        self,
        list_tasks,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "operation_id": "operation-new",
                "status": "STARTING",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
                "start_requested_at": "2026-08-03T04:00:00Z",
            }
        }
        list_tasks.return_value = [
            {
                "task_id": "previous-policy-match",
                "status": "SUCCESS",
                "created_at": "2026-08-03T04:00:01Z",
                "metadata": {"conversion": policy},
            }
        ]

        with patch(
            "apps.lens_bridge.services.managed_datasource."
            "sl_client.start_managed_datasource_conversion"
        ) as start_conversion:
            with self.assertRaises(
                managed_datasource.ManagedDatasourcePending
            ):
                managed_datasource.convert_documents(
                    ks=knowledge_source,
                    sync_state=sync_state,
                    conversion=policy,
                )

        start_conversion.assert_not_called()
        self.assertNotIn("task_id", sync_state["conversion"])

    def test_tagged_start_recovery_does_not_adopt_resumes_or_choose_between_duplicate_roots(self):
        policy = {"document": True}
        tag = sl_client.CONVERSION_OPERATION_POLICY_KEY
        state = {
            "operation_id": "operation-1",
            "policy_fingerprint": managed_datasource.conversion_policy_fingerprint(policy),
        }
        metadata = {
            "datasource_uuid": str(self.datasource_uuid),
            "conversion": {**policy, tag: state["operation_id"]},
        }
        root = {"task_id": "root", "metadata": metadata}
        resumed = {"task_id": "child", "metadata": {**metadata, "resume_of": "root"}}
        with patch.object(sl_client, "list_managed_datasource_conversion_tasks", return_value=[resumed]) as list_tasks:
            recover = managed_datasource._recover_started_conversion
            self.assertIsNone(recover(datasource_uuid=str(self.datasource_uuid), state=state))
            list_tasks.return_value = [resumed, root]
            self.assertEqual(recover(datasource_uuid=str(self.datasource_uuid), state=state), root)
            list_tasks.return_value = [resumed, root, {**root, "task_id": "duplicate"}]
            self.assertIsNone(recover(datasource_uuid=str(self.datasource_uuid), state=state))

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    def test_deterministic_start_rejection_is_not_retried(self, start_conversion):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        rejection = sl_client.LensBridgeError("invalid policy")
        rejection.status_code = 400
        start_conversion.side_effect = rejection
        sync_state = {}

        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError,
            "rejected",
        ):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion={"document": True},
            )

        self.assertEqual(sync_state["conversion"]["status"], "FAILURE")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.list_managed_datasource_conversion_tasks",
        return_value=[],
    )
    def test_unresolved_start_blocks_teardown(self, _list_tasks):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        knowledge_source.sync_state_json = {
            "conversion": {
                "status": "STARTING",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(
                        {"document": True}
                    )
                ),
                "start_requested_at": "2026-08-03T04:00:00Z",
            }
        }

        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

        knowledge_source.sync_state_json["conversion"][
            "cancel_probe_confirmed_empty_at"
        ] = "2026-08-03T04:01:00Z"
        self.assertFalse(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    def test_policy_change_cannot_overwrite_active_conversion(
        self,
        start_conversion,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(
                        {"document": True}
                    )
                ),
            }
        }

        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourcePending,
            "previous document conversion",
        ):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion={"document": True, "image": True},
            )

        start_conversion.assert_not_called()
        self.assertEqual(
            sync_state["conversion"]["task_id"],
            "convert-1",
        )

    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_failed_conversion_before_dispatch_is_already_stopped(
        self,
        get_task,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sync_state_json = {
            "conversion": {"task_id": "convert-1"}
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "metadata": {
                "stop_confirmation_source": "queued_before_dispatch",
            },
        }

        self.assertTrue(
            managed_datasource.conversion_stop_confirmed(knowledge_source)
        )

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value=None,
    )
    def test_failed_conversion_is_reported_without_automatic_restart(
        self,
        recovery,
        get_task,
        start_conversion,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
                "started_at": "2026-08-03T04:00:00+00:00",
            }
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_FAILED",
        }

        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError,
            "DATASOURCE_CONVERSION_FAILED",
        ):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        start_conversion.assert_not_called()
        recovery.assert_called_once_with(str(self.datasource_uuid), "convert-1")
        self.assertEqual(sync_state["conversion"]["status"], "FAILURE")

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery"
    )
    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_orphaned_conversion_resumes_from_source_lens(
        self,
        get_task,
        recovery,
        resume,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "status": "STARTED",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
                "error": "DATASOURCE_CONVERSION_ORPHANED",
            }
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        }
        recovery.return_value = {
            "task_id": "convert-1",
            "orphaned": True,
            "resumable": True,
            "resume_source": "checkpoint",
            "reason": "CHECKPOINT_AVAILABLE",
            "status": "FAILURE",
        }
        resume.return_value = {
            "task_id": "convert-2",
            "status": "PENDING",
            "resumed": True,
            "resume_source": "checkpoint",
            "reason": "CHECKPOINT_AVAILABLE",
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )

        recovery.assert_called_once_with(str(self.datasource_uuid), "convert-1")
        resume.assert_called_once_with(str(self.datasource_uuid), "convert-1")
        self.assertEqual(sync_state["conversion"]["task_id"], "convert-2")
        self.assertEqual(
            sync_state["conversion"]["original_task_id"],
            "convert-1",
        )
        self.assertEqual(
            sync_state["conversion"]["resume_source"],
            "checkpoint",
        )
        self.assertEqual(
            sync_state["conversion"]["recovery"]["task_id"],
            "convert-2",
        )

        sync_state["conversion"]["task_id"] = "convert-2"
        get_task.return_value = {
            "task_id": "convert-2",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        }
        recovery.return_value = {
            "task_id": "convert-2",
            "orphaned": True,
            "resumable": True,
            "resume_source": "checkpoint",
            "reason": "CHECKPOINT_AVAILABLE",
        }
        resume.return_value = {
            "task_id": "convert-3",
            "resumed": True,
            "resume_source": "checkpoint",
            "reason": "CHECKPOINT_AVAILABLE",
            "status": "PENDING",
        }
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=policy,
            )
        self.assertEqual(
            sync_state["conversion"]["original_task_id"],
            "convert-1",
        )
        self.assertNotIn("error", sync_state["conversion"])
        self.assertIn("resume_started_at", sync_state["conversion"])

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery"
    )
    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_rebind_is_bounded_without_consuming_checkpoint_budget(
        self, get_task, recovery, resume
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }
        get_task.return_value = {
            "task_id": "convert-1",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        }
        recovery.return_value = {
            "orphaned": True,
            "resumable": True,
            "resume_source": "lensnode_executor",
            "reason": "EXECUTOR_ACTIVE",
        }
        resume.return_value = {
            "task_id": "convert-1",
            "resumed": True,
            "resume_source": "lensnode_executor",
            "reason": "EXECUTOR_ACTIVE",
            "status": "STARTED",
        }
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertEqual(sync_state["conversion"]["rebind_attempts"], 1)
        self.assertEqual(sync_state["conversion"].get("resume_attempts", 0), 0)

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        resume.assert_called_once()
        sync_state["conversion"]["rebind_attempts"] = (
            managed_datasource.CONVERSION_REBIND_MAX_ATTEMPTS
        )
        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError,
            "DATASOURCE_CONVERSION_REBIND_PAUSED",
        ):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        resume.assert_called_once()

    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-1",
            "status": "STARTED",
            "metadata": {"progress_counts": {"processed": 12}},
        },
    )
    def test_substantive_progress_resets_consecutive_rebind_count(self, _get_task):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "rebind_attempts": 2,
                "progress_counts": {"processed": 11},
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )

        self.assertEqual(sync_state["conversion"]["rebind_attempts"], 0)
        self.assertEqual(sync_state["conversion"]["progress_counts"]["processed"], 12)

    @patch(
        "apps.lens_bridge.services.managed_datasource.conversion_stop_confirmed",
        return_value=True,
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={
            "orphaned": True,
            "resumable": False,
            "restart_required": True,
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "old-conversion",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.start_managed_datasource_conversion"
    )
    def test_manual_restart_waits_for_stop_confirmation(
        self, start, _get_task, _recovery, stop_confirmed
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "old-conversion",
                "manual_retry_pending": True,
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }
        ks.sync_state_json = sync_state
        stop_confirmed.return_value = False
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        start.assert_not_called()
        self.assertEqual(sync_state["conversion"]["task_id"], "old-conversion")

        stop_confirmed.return_value = True
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        start.assert_not_called()
        self.assertNotIn("conversion", sync_state)
        self.assertEqual(sync_state["conversion_history"][-1]["task_id"], "old-conversion")

    @patch(
        "apps.lens_bridge.services.managed_datasource.conversion_stop_confirmed",
        return_value=True,
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={
            "orphaned": False,
            "resumable": False,
            "restart_required": True,
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "old-conversion",
            "status": "FAILURE",
            "error": "INVALID_DOCUMENT",
        },
    )
    def test_manual_retry_can_restart_non_orphan_terminal_task(
        self, _task, _recovery, _stopped
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        policy = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "old-conversion",
                "manual_retry_pending": True,
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(policy)
                ),
            }
        }
        ks.sync_state_json = sync_state

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=policy
            )
        self.assertNotIn("conversion", sync_state)

    @patch(
        "apps.lens_bridge.services.managed_datasource.conversion_stop_confirmed",
        return_value=True,
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={
            "orphaned": False,
            "resumable": True,
            "restart_required": False,
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "old-conversion",
            "status": "FAILURE",
            "error": "INVALID_DOCUMENT",
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    def test_manual_retry_restarts_ordinary_failure_even_with_checkpoint(
        self, resume, _task, _recovery, stop_confirmed
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        conversion = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "old-conversion",
                "manual_retry_pending": True,
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(conversion)
                ),
            }
        }
        ks.sync_state_json = sync_state

        stop_confirmed.return_value = False
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=conversion
            )
        self.assertEqual(sync_state["conversion"]["task_id"], "old-conversion")
        resume.assert_not_called()

        stop_confirmed.return_value = True
        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=conversion
            )
        self.assertNotIn("conversion", sync_state)
        resume.assert_not_called()

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={
            "task_id": "convert-1",
            "orphaned": False,
            "resumable": True,
            "reason": "CHECKPOINT_AVAILABLE",
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={"task_id": "convert-1", "status": "FAILURE", "error": "INVALID_DOCUMENT"},
    )
    def test_ordinary_failure_does_not_resume_even_with_checkpoint(
        self, _get_task, _get_recovery, resume
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        conversion = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-1",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(conversion)
                ),
            }
        }
        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError, "INVALID_DOCUMENT"
        ):
            managed_datasource.convert_documents(
                ks=ks, sync_state=sync_state, conversion=conversion
            )
        resume.assert_not_called()

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery"
    )
    @patch("apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id")
    def test_resume_uses_already_running_task_instead_of_failing(
        self,
        get_task,
        recovery,
        resume,
    ):
        knowledge_source = self._knowledge_source()
        knowledge_source.sl_datasource_uuid = self.datasource_uuid
        conversion = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "orphaned-1",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(conversion)
                ),
            }
        }
        get_task.return_value = {
            "task_id": "orphaned-1",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        }
        recovery.return_value = {
            "task_id": "orphaned-1",
            "orphaned": True,
            "resumable": True,
            "reason": "CHECKPOINT_AVAILABLE",
        }
        resume.return_value = {
            "task_id": "active-2",
            "resumable": True,
            "resumed": False,
            "reason": "CONVERSION_ALREADY_RUNNING",
            "status": "STARTED",
        }

        with self.assertRaises(managed_datasource.ManagedDatasourcePending):
            managed_datasource.convert_documents(
                ks=knowledge_source,
                sync_state=sync_state,
                conversion=conversion,
            )

        self.assertEqual(sync_state["conversion"]["task_id"], "active-2")
        self.assertEqual(
            sync_state["conversion"]["progress_message"],
            "Document conversion is already running.",
        )
        self.assertEqual(sync_state["conversion"].get("resume_attempts", 0), 0)

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={"orphaned": True, "resumable": True},
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-4",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        },
    )
    def test_orphaned_conversion_stops_after_resume_budget(
        self, _get_task, _get_recovery, resume
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        conversion = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-4",
                "resume_attempts": managed_datasource.CONVERSION_RESUME_MAX_ATTEMPTS,
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(conversion)
                ),
            }
        }

        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError,
            "DATASOURCE_CONVERSION_RESUME_EXHAUSTED",
        ):
            managed_datasource.convert_documents(
                ks=ks,
                sync_state=sync_state,
                conversion=conversion,
            )

        resume.assert_not_called()

    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.resume_managed_datasource_conversion"
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource."
        "sl_client.get_managed_datasource_conversion_recovery",
        return_value={
            "orphaned": True,
            "resumable": False,
            "restart_required": True,
            "reason": "EXECUTOR_AND_CHECKPOINT_UNAVAILABLE",
        },
    )
    @patch(
        "apps.lens_bridge.services.managed_datasource.sl_client.get_task_by_id",
        return_value={
            "task_id": "convert-5",
            "status": "FAILURE",
            "error": "DATASOURCE_CONVERSION_ORPHANED",
        },
    )
    def test_orphaned_conversion_surfaces_restart_required(
        self, _get_task, _get_recovery, resume
    ):
        ks = self._knowledge_source()
        ks.sl_datasource_uuid = self.datasource_uuid
        conversion = {"document": True}
        sync_state = {
            "conversion": {
                "task_id": "convert-5",
                "policy_fingerprint": (
                    managed_datasource.conversion_policy_fingerprint(conversion)
                ),
            }
        }

        with self.assertRaisesRegex(
            managed_datasource.ManagedDatasourceError,
            "DATASOURCE_CONVERSION_RESTART_REQUIRED",
        ):
            managed_datasource.convert_documents(
                ks=ks,
                sync_state=sync_state,
                conversion=conversion,
            )

        resume.assert_not_called()

    def test_unchanged_sidecar_counts_as_readable(self):
        self.assertFalse(
            managed_datasource._all_supported_documents_unreadable(
                {
                    "candidates": 1,
                    "unsupported": 0,
                    "success": 0,
                    "items_truncated": 0,
                    "items": [{"reason": "UNCHANGED"}],
                }
            )
        )

    def test_source_lens_total_detects_all_supported_documents_unreadable(self):
        self.assertTrue(
            managed_datasource._all_supported_documents_unreadable(
                {
                    "total": 2,
                    "unsupported": 0,
                    "success": 0,
                    "skipped": 2,
                    "items_truncated": 0,
                    "items": [
                        {"reason": "NO_EXTRACTABLE_TEXT"},
                        {"reason": "FILE_TOO_LARGE"},
                    ],
                }
            )
        )

    def test_unsupported_plain_text_does_not_count_as_unreadable_document(self):
        self.assertFalse(
            managed_datasource._all_supported_documents_unreadable(
                {
                    "total": 1,
                    "unsupported": 1,
                    "success": 0,
                    "items_truncated": 0,
                    "items": [{"reason": "UNSUPPORTED_TYPE"}],
                }
            )
        )

    def test_native_text_keeps_chat_usable_when_document_conversion_fails(self):
        self.assertFalse(
            managed_datasource._all_supported_documents_unreadable(
                {
                    "total": 2,
                    "unsupported": 1,
                    "success": 0,
                    "skipped": 1,
                    "items_truncated": 0,
                    "items": [
                        {"reason": "UNSUPPORTED_TYPE", "name": "notes.txt"},
                        {"reason": "NO_EXTRACTABLE_TEXT", "name": "scan.pdf"},
                    ],
                }
            )
        )


class ManagedDatasourceSourceLensClientTests(SimpleTestCase):
    @patch("apps.lens_bridge.services.sl_client.request_json")
    def test_conversion_start_sends_stable_operation_headers(self, request_json):
        request_json.return_value = {"task_id": "convert-1"}

        sl_client.start_managed_datasource_conversion(
            datasource_uuid="source-1",
            conversion={"document": True},
            operation_id="operation-1",
        )

        request_json.assert_called_once_with(
            "POST",
            "/api/lens/admin/datasources/source-1/convert/",
            json_body={
                "conversion": {"document": True},
                "force": False,
            },
            extra_headers={
                "Idempotency-Key": "operation-1",
                "X-HFL-Operation-ID": "operation-1",
            },
        )

    @patch("apps.lens_bridge.services.sl_client.request_json")
    def test_tracked_conversion_start_includes_the_operation_in_persisted_policy_json(self, request_json):
        request_json.return_value = {"task_id": "convert-1"}
        policy = {"document": True}
        sl_client.start_managed_datasource_conversion(
            datasource_uuid="source-1", conversion=policy,
            operation_id="operation-1", track_dispatch=True,
        )
        self.assertEqual(policy, {"document": True})
        self.assertEqual(request_json.call_args.kwargs["json_body"]["conversion"], {
            "document": True,
            sl_client.CONVERSION_OPERATION_POLICY_KEY: "operation-1",
        })
        self.assertIs(request_json.call_args.kwargs["track_dispatch"], True)
    @patch("apps.lens_bridge.services.sl_client.request_json")
    def test_conversion_recovery_and_resume_use_task_contract(self, request_json):
        request_json.side_effect = [
            {"task_id": "convert-1", "resumable": True},
            {
                "task_id": "convert-2",
                "resumed": True,
                "resume_source": "checkpoint",
            },
        ]

        recovery = sl_client.get_managed_datasource_conversion_recovery(
            "source-1",
            "convert-1",
        )
        resumed = sl_client.resume_managed_datasource_conversion(
            "source-1",
            "convert-1",
        )

        self.assertTrue(recovery["resumable"])
        self.assertEqual(resumed["task_id"], "convert-2")
        self.assertEqual(
            request_json.call_args_list[0].args[:2],
            (
                "GET",
                "/api/lens/admin/datasources/source-1/"
                "conversion-tasks/convert-1/recovery/",
            ),
        )
        self.assertEqual(
            request_json.call_args_list[1].args[:2],
            (
                "POST",
                "/api/lens/admin/datasources/source-1/"
                "conversion-tasks/convert-1/resume/",
            ),
        )

    @patch("apps.lens_bridge.services.sl_client.request_json")
    def test_conversion_task_list_uses_datasource_route(self, request_json):
        request_json.return_value = {
            "results": [{"task_id": "convert-1"}],
        }

        result = sl_client.list_managed_datasource_conversion_tasks("source-1")

        self.assertEqual(result, [{"task_id": "convert-1"}])
        request_json.assert_called_once_with(
            "GET",
            "/api/lens/admin/datasources/source-1/conversion-tasks/",
            params={"page_size": 100},
        )

    @patch("apps.lens_bridge.services.sl_client.request_json")
    def test_task_lookup_uses_agentcore_execution_route(self, request_json):
        request_json.return_value = {
            "task_id": "convert-1",
            "status": "STARTED",
        }

        result = sl_client.get_task_by_id("convert-1")

        self.assertEqual(result["status"], "STARTED")
        request_json.assert_called_once_with(
            "GET",
            "/api/v1/tasks/executions/by-task-id/convert-1/",
            params={"sync": "false"},
        )
