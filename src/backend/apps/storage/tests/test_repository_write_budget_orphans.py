"""Orphan cleanup may bootstrap only its exact, unstarted deletion executor."""

from datetime import timedelta
from subprocess import CompletedProcess
from unittest import mock
from uuid import uuid4

from django.test import TransactionTestCase
from django.utils import timezone

from apps.storage.budget.models import RepositoryWriteBudget
from apps.storage.repositories.models import (
    OrphanSnapshotDeleteAttempt, RepositoryOrphanSnapshot, RepositoryTask,
)
from apps.storage.services.internal import repository_write_budget as budgets
from apps.storage.services.internal.kopia_cli import KopiaExecutionLeaseLost
from apps.storage.services.internal.orphan_delete_execution import (
    ControllerDelete, controller_delete_execution,
)
from apps.storage.services.internal.orphan_reconciliation_errors import (
    classify_reconciliation_error,
)
from apps.storage.services.internal.orphan_snapshots import run_orphan_reconciliation
from apps.storage.services.internal.repository_operations import (
    create_repository_operation_task, discover_repository_execution_targets,
)
from apps.storage.tests import test_repository_tasks as fixtures
from apps.task.models import Task
from common.errors import AppError

SID = "a" * 32
ITEM = {"snapshot_id": SID, "source": {}, "operation_id": ""}


class OrphanRepositoryWriteBudgetTests(TransactionTestCase):
    def setUp(self):
        fixtures.RepositoryTaskTests.setUp(self)
        self.repository.config["quota_gb"] = 1
        self.repository.save(update_fields=["config"])
        discover_repository_execution_targets()
        self.target = self.repository.execution_targets.get()
        self.operation = create_repository_operation_task(
            target_id=self.target.pk,
            operation_type=RepositoryTask.OperationType.SNAPSHOT_RECONCILE,
        )
        Task.objects.filter(pk=self.operation.task_id).update(status="running")
        self.operation.task.refresh_from_db()
        self.candidate = RepositoryOrphanSnapshot.objects.create(
            target=self.target, snapshot_id=SID, source={},
            first_seen_at=timezone.now() - timedelta(days=3),
            last_seen_at=timezone.now(),
        )
        self.enterContext(mock.patch.object(budgets, "personal_pool", return_value=None))
        self.listing = self.enterContext(mock.patch.object(
            budgets, "measure_physical_usage", return_value=1024,
        ))

    def test_existing_candidate_can_bootstrap_and_delete_without_self_waiting(self):
        with (
            mock.patch(
                "apps.storage.services.internal.orphan_snapshots.controller_snapshot_inventory",
                return_value=[ITEM],
            ),
            mock.patch(
                "apps.storage.services.internal.repository_ownership.verify_s3_repository_ownership",
            ),
            mock.patch(
                "apps.storage.services.internal.kopia_cli._kopia_path",
                return_value="/unused/test-kopia",
            ),
            mock.patch(
                "apps.storage.services.internal.kopia_cli._s3_flags", return_value=[],
            ),
            mock.patch(
                "apps.storage.services.internal.repository_write_controller._check_binary",
            ),
            mock.patch(
                "apps.storage.services.internal.kopia_cli._run_repository_process",
                return_value=CompletedProcess([], 0, "", ""),
            ) as process,
        ):
            result = run_orphan_reconciliation(self.operation.pk)
        self.assertEqual(result["status"], "success")
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, "deleted")
        self.listing.assert_called_once()
        self.assertTrue(RepositoryWriteBudget.objects.get().ready)
        self.assertGreaterEqual(process.call_count, 2)
        self.assertIsNone(budgets._controller_preparation.get())

    def test_bootstrap_requires_the_current_unstarted_deletion_context(self):
        execution = ControllerDelete(self.operation, self.candidate)
        with self.assertRaises(KopiaExecutionLeaseLost):
            budgets.prepare_orphan_write_budget(execution)
        with controller_delete_execution(self.operation, self.candidate) as execution:
            execution.attempt = object()
            with self.assertRaises(KopiaExecutionLeaseLost):
                budgets.prepare_orphan_write_budget(execution)
        self.listing.assert_not_called()
        self.assertIsNone(budgets._controller_preparation.get())

    def test_existing_unconfirmed_intent_is_not_exempted(self):
        other = RepositoryOrphanSnapshot.objects.create(
            target=self.target, snapshot_id="b" * 32, source={},
            first_seen_at=timezone.now() - timedelta(days=3),
            last_seen_at=timezone.now(),
        )
        # Even an inconsistent candidate projection cannot hide a durable,
        # unresolved intent. No journal files or physical writes are created.
        OrphanSnapshotDeleteAttempt.objects.create(
            candidate=other, repository_task=self.operation,
            observation_revision="review", journal_root="/unused/test-journal",
            executor_identity="test",
        )
        with controller_delete_execution(self.operation, self.candidate) as execution:
            with self.assertRaises(AppError) as raised:
                budgets.prepare_orphan_write_budget(execution)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_UNSETTLED")
        self.listing.assert_not_called()

    def test_other_controller_operations_still_block_bootstrap(self):
        task = Task.objects.create(
            organization_id=self.org.pk, task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Previous maintenance", status="running",
        )
        RepositoryTask.objects.create(
            repository=self.repository, task=task, owner_type="controller",
            operation_type="maintenance.full", owner_identity="old-controller",
        )
        with controller_delete_execution(self.operation, self.candidate) as execution:
            with self.assertRaises(AppError) as raised:
                budgets.prepare_orphan_write_budget(execution)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_RECONCILING")
        self.listing.assert_not_called()

    def test_target_or_token_loss_during_scan_cannot_publish_baseline(self):
        for change in ("target", "token", "candidate"):
            with self.subTest(change=change):
                self.target.active_task_id = self.operation.task_id
                self.target.save(update_fields=["active_task"])
                self.operation.execution_token = None
                self.operation.save(update_fields=["execution_token"])
                self.candidate.status = "candidate"
                self.candidate.save(update_fields=["status"])

                def revoke(_repository):
                    if change == "target":
                        self.target.active_task = None
                        self.target.save(update_fields=["active_task"])
                    elif change == "token":
                        RepositoryTask.objects.filter(pk=self.operation.pk).update(
                            execution_token=uuid4(),
                        )
                    else:
                        RepositoryOrphanSnapshot.objects.filter(pk=self.candidate.pk).update(
                            status="managed",
                        )
                    return 1024

                self.listing.side_effect = revoke
                with controller_delete_execution(self.operation, self.candidate) as execution:
                    with self.assertRaises(KopiaExecutionLeaseLost):
                        budgets.prepare_orphan_write_budget(execution)
                budget = RepositoryWriteBudget.objects.get()
                self.assertFalse(budget.ready)
                self.assertEqual(budget.epoch, 0)
                self.assertEqual(budget.baseline_bytes, 0)
                self.assertIsNone(budgets._controller_preparation.get())

    def test_budget_diagnostics_are_not_misreported_as_internal_errors(self):
        result = classify_reconciliation_error(
            budgets._error("UNSETTLED"), "run_repository_operation",
        )
        self.assertEqual(result["error_code"], "STORAGE.WRITE_BUDGET_UNSETTLED")
        self.assertEqual(result["message"], budgets.MESSAGES["UNSETTLED"])
        self.assertFalse(result["execution_unknown"])
