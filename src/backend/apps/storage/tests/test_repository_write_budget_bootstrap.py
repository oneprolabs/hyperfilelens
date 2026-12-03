"""Bootstrap must drain possible writers, not its own unstarted work."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import close_old_connections
from django.test import TransactionTestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.node.models import Node, NodeTask
from apps.node.services.internal.task import (
    REPOSITORY_WRITE_BUDGET_GATE,
    _without_delivery_runtime_state,
    create_agent_task,
    deliver_agent_task,
)
from apps.storage.budget.models import RepositoryWriteBudget, RepositoryWriteExecution
from apps.storage.repositories.models import Repository, RepositoryTask
from apps.storage.services.internal import repository_write_budget as budgets
from apps.storage.services.internal.kopia_cli import KopiaExecutionLeaseLost
from apps.storage.services.internal.repository_write_controller import controller_write_budget
from apps.task.models import Task
from common.errors import AppError


class RepositoryWriteBudgetBootstrapTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            key="budget-bootstrap", name="Budget bootstrap",
        )
        self.repository = Repository.objects.create(
            organization_id=self.organization.pk,
            name="Existing repository",
            repo_type="s3",
            status="created",
            s3_bucket="existing",
            config={"quota_gb": 1, "prefix": "repositories/test/"},
        )
        self.node = Node.objects.create(
            organization=self.organization,
            name="Budget Agent",
            role="agent",
            metadata={"capabilities": [budgets.CAPABILITY]},
        )
        self.enterContext(mock.patch.object(budgets, "personal_pool", return_value=None))
        self.listing = self.enterContext(mock.patch.object(
            budgets, "measure_physical_usage", return_value=1024,
        ))
        self.enterContext(mock.patch(
            "apps.node.services.internal.task.project_node_lifecycle_task",
        ))

    def queued_task(self):
        return create_agent_task(
            org=self.organization,
            node=self.node,
            kind="backup.run",
            correlation_type="protection.backup",
            payload={"repository": {"id": self.repository.pk}},
        )

    def maintenance(self, repository=None):
        repository = repository or self.repository
        task = Task.objects.create(
            organization_id=self.organization.pk,
            task_type=Task.Type.REPOSITORY_OPERATION,
            display_name="Full maintenance",
            status="running",
        )
        return RepositoryTask.objects.create(
            repository=repository,
            task=task,
            owner_type="controller",
            operation_type="maintenance.full",
            owner_identity="controller@test",
            execution_token=uuid4(),
            execution_heartbeat_at=timezone.now(),
        )

    def test_queued_new_tasks_can_establish_first_baseline(self):
        first, second = self.queued_task(), self.queued_task()
        self.assertEqual(first.result, {REPOSITORY_WRITE_BUDGET_GATE: True})
        for task in (first, second):
            delivered = budgets.attach_delivery_budget(task, task.payload)
            self.assertIn("write_budget", delivered)
        self.listing.assert_called_once()
        budget = RepositoryWriteBudget.objects.get(repository=self.repository)
        self.assertTrue(budget.ready)
        self.assertEqual(budget.baseline_bytes, 1024)
        self.assertEqual(budget.executions.count(), 2)

    def test_unmarked_legacy_pending_task_still_blocks_measurement(self):
        task = self.queued_task()
        NodeTask.objects.filter(pk=task.pk).update(result={})
        self.assertFalse(budgets.reconcile(self.repository))
        self.listing.assert_not_called()

    def test_parallel_bootstrap_can_retry_without_mutual_waiting(self):
        tasks = [self.queued_task(), self.queued_task()]

        def deliver(identifier):
            close_old_connections()
            try:
                task = NodeTask.objects.get(pk=identifier)
                try:
                    budgets.attach_delivery_budget(task, task.payload)
                except AppError as exc:
                    return exc.code
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(deliver, [task.pk for task in tasks]))
        self.assertIn(None, outcomes)
        for task, outcome in zip(tasks, outcomes):
            if outcome is not None:
                self.assertEqual(outcome, "STORAGE.WRITE_BUDGET_RECONCILING")
                budgets.attach_delivery_budget(task, task.payload)
        budget = RepositoryWriteBudget.objects.get(repository=self.repository)
        self.assertTrue(budget.ready)
        self.assertEqual(budget.executions.count(), 2)

    def test_any_delivery_or_progress_evidence_keeps_the_barrier(self):
        now = timezone.now()
        changes = (
            {"dispatched_at": now},
            {"accepted_at": now},
            {"last_delivery_at": now},
            {"last_progress_at": now},
            {"delivery_attempt_count": 1},
            {"status": "running"},
            {"result": {REPOSITORY_WRITE_BUDGET_GATE: False}},
        )
        for fields in changes:
            with self.subTest(fields=fields):
                task = self.queued_task()
                NodeTask.objects.filter(pk=task.pk).update(**fields)
                self.assertFalse(budgets.reconcile(self.repository))
                self.listing.assert_not_called()
                task.delete()

    def test_existing_open_execution_is_not_ignored_as_queued(self):
        task = self.queued_task()
        budget = RepositoryWriteBudget.objects.create(
            repository=self.repository, ready=False, epoch=1,
        )
        RepositoryWriteExecution.objects.create(
            budget=budget, node_task_id=task.pk, node_id=self.node.pk,
            epoch=1, token_digest="x" * 64, authorized_bytes=128,
            accounted_bytes=128,
        )
        self.assertFalse(budgets.reconcile(self.repository))
        self.listing.assert_not_called()

    def test_task_runtime_gate_is_removed_from_final_results(self):
        self.assertEqual(
            _without_delivery_runtime_state({
                REPOSITORY_WRITE_BUDGET_GATE: True, "backup": "result",
            }),
            {"backup": "result"},
        )

    def test_incompatible_agent_fails_immediately_for_ack_and_legacy_delivery(self):
        from apps.node.services.internal.task import _RouteState
        from apps.protection.services.backup_orchestrator import _node_task_error_code

        for capabilities in (["task_command_ack_v1"], []):
            with self.subTest(capabilities=capabilities):
                self.node.metadata = {"inventory": {"capabilities": capabilities}}
                self.node.save(update_fields=["metadata"])
                task = self.queued_task()
                with (
                    mock.patch(
                        "apps.node.services.internal.task._node_route_state",
                        return_value=_RouteState.ONLINE,
                    ),
                    mock.patch("apps.node.services.internal.task._sync_task_info"),
                    mock.patch("apps.node.services.internal.task.redis_store.push_task_stream"),
                    mock.patch("apps.node.services.internal.task._project_terminal_node_task"),
                    mock.patch("apps.node.services.internal.task._send_task_command") as send,
                ):
                    result = deliver_agent_task(task=task)
                    # Neither a normal delivery nor an ACK retry can revive
                    # this deterministic protocol incompatibility.
                    deliver_agent_task(task=result, allow_ack_redelivery=True)
                self.assertEqual(result.status, "failed")
                self.assertEqual(
                    result.result["diagnostic_error_code"], "AGENT_UPGRADE_REQUIRED",
                )
                self.assertIn("storage quotas", result.last_error)
                self.assertEqual(
                    _node_task_error_code(result),
                    ("AGENT_UPGRADE_REQUIRED", result.last_error),
                )
                self.assertEqual(result.delivery_attempt_count, 0)
                send.assert_not_called()
        self.assertFalse(RepositoryWriteExecution.objects.exists())
        self.listing.assert_not_called()

    def test_current_supervised_maintenance_can_bootstrap_its_budget(self):
        from apps.storage.tasks import _execute_maintenance

        operation = self.maintenance()

        def run_maintenance(repository, **kwargs):
            # Exercise the real coordinator reached by the first Kopia
            # command, without starting a real cloud-facing subprocess.
            with controller_write_budget(repository):
                self.assertTrue(
                    RepositoryWriteExecution.objects.filter(state="open").exists(),
                )
            return SimpleNamespace(
                stdout="", stderr="", maintenance_summary=None,
            )

        with (
            mock.patch(
                "apps.storage.services.internal.repository_provider.managed_repository_provider",
                return_value=None,
            ),
            mock.patch("apps.storage.tasks.run_maintenance", side_effect=run_maintenance),
        ):
            result = _execute_maintenance(
                operation, execution_token=operation.execution_token,
                background_lease=SimpleNamespace(valid=True),
            )
        self.assertFalse(result.waiting)
        self.listing.assert_called_once()
        self.assertTrue(RepositoryWriteBudget.objects.get().ready)
        self.assertEqual(RepositoryWriteExecution.objects.get().state, "closed")
        self.assertIsNone(budgets._controller_preparation.get())

    def test_current_scope_does_not_exempt_another_maintenance(self):
        current = self.maintenance()
        other = self.maintenance()
        with budgets.controller_budget_preparation(current, current.execution_token):
            self.assertFalse(budgets.reconcile(self.repository))
        self.listing.assert_not_called()
        other.task.status = "success"
        other.task.save(update_fields=["status"])
        with budgets.controller_budget_preparation(current, current.execution_token):
            self.assertTrue(budgets.reconcile(self.repository))

    def test_stale_or_cancelled_supervisor_cannot_exempt_itself(self):
        operation = self.maintenance()
        with self.assertRaises(KopiaExecutionLeaseLost):
            with budgets.controller_budget_preparation(operation, uuid4()):
                self.fail("A stale token must not enter the scope.")
        RepositoryTask.objects.filter(pk=operation.pk).update(
            cancel_requested_at=timezone.now(),
        )
        with self.assertRaises(KopiaExecutionLeaseLost):
            with budgets.controller_budget_preparation(
                operation, operation.execution_token,
            ):
                self.fail("A cancelled operation must not enter the scope.")
        self.listing.assert_not_called()
        self.assertIsNone(budgets._controller_preparation.get())

    def test_lease_loss_during_measurement_cannot_publish_baseline(self):
        operation = self.maintenance()

        def revoke(_repository):
            RepositoryTask.objects.filter(pk=operation.pk).update(
                execution_token=uuid4(),
            )
            return 1024

        self.listing.side_effect = revoke
        with budgets.controller_budget_preparation(operation, operation.execution_token):
            with self.assertRaises(KopiaExecutionLeaseLost):
                budgets.reconcile(self.repository)
        budget = RepositoryWriteBudget.objects.get()
        self.assertFalse(budget.ready)
        self.assertEqual(budget.epoch, 0)
        self.assertEqual(budget.baseline_bytes, 0)
        self.assertIsNone(budgets._controller_preparation.get())

    def test_current_scope_cannot_exempt_a_sibling_repository(self):
        current = self.maintenance()
        sibling = Repository.objects.create(
            organization_id=self.organization.pk, name="Sibling",
            repo_type="s3", status="created", s3_bucket="existing",
            config={"quota_gb": 1, "prefix": "repositories/sibling/"},
        )
        self.maintenance(sibling)
        pool = {"repository_ids": [self.repository.pk, sibling.pk], "limit_bytes": 4096}
        with (
            mock.patch.object(budgets, "personal_pool", return_value=pool),
            budgets.controller_budget_preparation(current, current.execution_token),
        ):
            with self.assertRaises(AppError):
                budgets.prepare_scope(self.repository)
        self.listing.assert_called_once_with(self.repository)
