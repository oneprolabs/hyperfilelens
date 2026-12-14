from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from time import monotonic, sleep
from unittest import mock
from datetime import timedelta
from uuid import uuid4
from types import SimpleNamespace

from django.db import close_old_connections, connection, transaction
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from apps.iam.models import Organization
from apps.node.models import Node, NodeTask
from apps.storage.budget.models import RepositoryWriteBudget, RepositoryWriteExecution
from apps.storage.repositories.models import Repository
from apps.storage.services.internal import repository_write_budget as budgets
from common.errors import AppError
from apps.storage.views.write_budget import RepositoryWriteBudgetView

MiB = 1024**2


class WriteBudgetCompatibilityTests(SimpleTestCase):
    def test_old_extension_cannot_silently_remove_personal_growth_limits(self):
        repository = Repository(
            repo_type="s3",
            config={"credential_mode": "repository_temporary_identity_v1"},
        )
        with mock.patch.object(
            budgets, "get_quota_provider", return_value=SimpleNamespace()
        ):
            with self.assertRaises(AppError) as raised:
                budgets.personal_pool(repository)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_NOT_READY")


class RepositoryWriteBudgetTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            key="write-budget", name="Write budget"
        )
        self.repository = Repository.objects.create(
            organization_id=self.organization.pk,
            name="Repo",
            repo_type="s3",
            status="created",
            s3_bucket="existing",
            config={"quota_gb": 1, "prefix": "repositories/test/"},
        )
        self.provider = mock.patch.object(budgets, "personal_pool", return_value=None)
        self.provider.start()
        self.addCleanup(self.provider.stop)

    def execution(self, *, baseline=0):
        budget, _ = RepositoryWriteBudget.objects.get_or_create(
            repository=self.repository,
            defaults={"ready": True, "epoch": 1, "baseline_bytes": baseline},
        )
        return RepositoryWriteExecution.objects.create(
            budget=budget,
            epoch=budget.epoch,
            token_digest="x" * 64,
        )

    def test_remaining_24_mib_does_not_authorize_30_mib_object(self):
        execution = self.execution(baseline=1024 * MiB - 24 * MiB)
        with self.assertRaises(AppError) as raised:
            budgets.reserve(execution.pk, sequence=1, minimum=30 * MiB)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_EXCEEDED")
        self.assertEqual(raised.exception.meta["limit_scope"], "repository")
        result = budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        self.assertEqual(result["granted_bytes"], 16 * MiB)

    def test_replayed_request_is_not_another_grant(self):
        execution = self.execution()
        first = budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        self.assertEqual(first, budgets.reserve(execution.pk, sequence=1, minimum=MiB))
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 128 * MiB)
        with self.assertRaises(AppError):
            budgets.reserve(execution.pk, sequence=1, minimum=2 * MiB)
        with self.assertRaises(AppError):
            budgets.reserve(execution.pk, sequence=1, minimum=MiB, control_write=True)

    def test_paused_pool_blocks_new_executions_and_grants_but_allows_settlement(self):
        execution = self.execution()
        grant = budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        with mock.patch.object(budgets, "personal_pool", return_value={"writes_paused": True}):
            with self.assertRaises(AppError):
                budgets.open_prepared_execution(self.repository)
            self.assertEqual(budgets.reserve(execution.pk, sequence=1, minimum=MiB), grant)
            with self.assertRaises(AppError):
                budgets.reserve(execution.pk, sequence=2, minimum=MiB, control_write=True)
            budgets.settle(execution.pk, consumed=MiB, uncertain=False)
        execution.refresh_from_db()
        self.assertEqual(execution.state, "closed")

    def test_paused_pool_identifies_unsent_backup_without_revoking_dispatched_execution(self):
        self.execution()
        node = Node.objects.create(organization=self.organization, name="Recovery Agent", role="agent")
        task = NodeTask.objects.create(
            organization=self.organization, node=node, kind="backup.snapshot.create", correlation_type="protection.backup",
            watchdog_deadline_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        execution, _ = budgets.open_prepared_execution(self.repository, node_task=task)
        with (
            mock.patch.object(budgets, "personal_pool", return_value={"writes_paused": True}),
            mock.patch("apps.iam.resource_access.get_resource_owner_id", return_value=12),
        ):
            with self.assertRaises(AppError) as raised:
                budgets.open_prepared_execution(self.repository, node_task=task)
            self.assertEqual(raised.exception.code, "SUBSCRIPTION.RECOVERY_ONLY")
            self.assertEqual(raised.exception.meta["user_id"], 12)
            task.delivery_attempt_count = 1
            task.dispatched_at = timezone.now()
            dispatched, _ = budgets.open_prepared_execution(self.repository, node_task=task)
            self.assertEqual(dispatched.pk, execution.pk)

    def test_recovery_allows_only_bounded_finalization_and_cleanup(self):
        execution = self.execution()
        execution.node_task_id = uuid4()
        execution.save(update_fields=["node_task_id"])
        pool = {"limit_bytes": MiB, "repository_ids": [self.repository.pk], "writes_paused": True,
                "recovery_paid_end": timezone.now(), "recovery_limit_bytes": 100 * MiB}
        with mock.patch.object(budgets, "personal_pool", return_value=pool):
            with self.assertRaises(AppError):
                budgets.reserve(execution.pk, sequence=1, minimum=MiB)
            budgets.reserve(execution.pk, sequence=1, minimum=budgets.FINALIZATION_BYTES, control_write=True)
            with self.assertRaises(AppError):
                budgets.reserve(execution.pk, sequence=2, minimum=1, control_write=True)
            with mock.patch.object(budgets, "_preparing_controller_operation_id", return_value=1):
                maintenance, _ = budgets.open_prepared_execution(self.repository)
                budgets.reserve(maintenance.pk, sequence=1, minimum=MiB)
                pool["checkout_hold"] = True
                with self.assertRaises(AppError):
                    budgets.open_prepared_execution(self.repository)
                with self.assertRaises(AppError):
                    budgets.reserve(maintenance.pk, sequence=2, minimum=1, control_write=True)

    def test_controller_snapshot_cleanup_recovery_is_scoped_and_blocked_during_checkout(self):
        self.execution(baseline=100 * MiB)
        sibling = Repository.objects.create(organization_id=self.organization.pk, name="Sibling", repo_type="s3")
        RepositoryWriteBudget.objects.create(repository=sibling, ready=True, epoch=1)
        pool = {"limit_bytes": 100 * MiB, "repository_ids": [self.repository.pk, sibling.pk], "writes_paused": True,
                "recovery_paid_end": timezone.now(), "recovery_limit_bytes": 100 * MiB}
        with mock.patch.object(budgets, "personal_pool", return_value=pool):
            with budgets.controller_snapshot_cleanup_budget(self.repository):
                with self.assertRaises(AppError):
                    budgets.open_prepared_execution(sibling)
                cleanup, _ = budgets.open_prepared_execution(self.repository)
                self.assertTrue(cleanup.recovery_maintenance)
                with self.assertRaises(AppError):
                    budgets.reserve(cleanup.pk, sequence=1, minimum=budgets.BATCH_BYTES + 1, control_write=True)
                budgets.reserve(cleanup.pk, sequence=1, minimum=MiB, control_write=True)
                pool["checkout_hold"] = True
                with self.assertRaises(AppError):
                    budgets.open_prepared_execution(self.repository)
                with self.assertRaises(AppError):
                    budgets.reserve(cleanup.pk, sequence=2, minimum=1, control_write=True)
                pool["checkout_hold"] = False
            with self.assertRaises(AppError):
                budgets.open_prepared_execution(self.repository)

    def test_settlement_returns_only_unused_bytes_and_cannot_reopen(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=20 * MiB, uncertain=False)
        budgets.settle(execution.pk, consumed=20 * MiB, uncertain=False)
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 20 * MiB)
        with self.assertRaises(AppError):
            budgets.reserve(execution.pk, sequence=2, minimum=MiB)
        with self.assertRaises(AppError):
            budgets.settle(execution.pk, consumed=0, uncertain=False)

    def test_reconcile_releases_confirmed_writes_but_keeps_uncertain_exposure(self):
        safe = self.execution(baseline=100 * MiB)
        unknown = self.execution()
        budgets.reserve(safe.pk, sequence=1, minimum=MiB)
        budgets.reserve(unknown.pk, sequence=1, minimum=MiB)
        budgets.settle(safe.pk, consumed=20 * MiB, uncertain=False)
        budgets.settle(unknown.pk, consumed=10 * MiB, uncertain=True)
        with mock.patch.object(
            budgets, "measure_physical_usage", return_value=130 * MiB
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        safe.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(safe.accounted_bytes, 0)
        self.assertEqual(unknown.accounted_bytes, 10 * MiB)
        self.assertEqual(budgets._exposure(safe.budget), 140 * MiB)

    def test_receipt_during_list_retains_charge_until_next_reconciliation(self):
        execution = self.execution(baseline=100 * MiB)
        node = Node.objects.create(
            organization=self.organization, name="Late Agent", role="agent"
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="backup.run",
            status="running",
            watchdog_deadline_at=timezone.now() + timedelta(hours=1),
        )
        execution.node_task_id = task.pk
        execution.node_id = node.pk
        execution.runner_id = uuid4()
        execution.save()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        task.status = "canceled"
        task.save(update_fields=["status"])

        def list_with_late_receipt(repository):
            self.assertEqual(repository.pk, self.repository.pk)
            execution.refresh_from_db()
            self.assertEqual(execution.state, "uncertain")
            # LIST passed the object's key range before the PUT completed.
            budgets.settle_task_receipt(
                task,
                {
                    "repository_write_budget": {
                        "runner_id": str(execution.runner_id),
                        "consumed_bytes": 20 * MiB,
                        "uncertain": False,
                    }
                },
            )
            return 100 * MiB

        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=list_with_late_receipt
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertEqual(execution.state, "closed")
        self.assertEqual(execution.accounted_bytes, 20 * MiB)
        self.assertEqual(budgets._exposure(execution.budget), 120 * MiB)

        with mock.patch.object(
            budgets, "measure_physical_usage", return_value=120 * MiB
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 0)
        self.assertEqual(budgets._exposure(execution.budget), 120 * MiB)

    def test_operator_confirmation_during_list_does_not_release_charge(self):
        execution = self.execution(baseline=100 * MiB)
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)

        def list_with_confirmation(repository):
            budgets.confirm_no_pending_writes(repository, [execution.pk])
            return 100 * MiB

        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=list_with_confirmation
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertEqual(execution.state, "closed")
        self.assertEqual(execution.accounted_bytes, 128 * MiB)
        self.assertEqual(budgets._exposure(execution.budget), 228 * MiB)

        with mock.patch.object(
            budgets, "measure_physical_usage", return_value=120 * MiB
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 0)
        self.assertEqual(budgets._exposure(execution.budget), 120 * MiB)

    def test_changed_target_during_list_cannot_publish_or_refund(self):
        execution = self.execution(baseline=100 * MiB)
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=20 * MiB, uncertain=False)

        def list_with_target_change(repository):
            Repository.objects.filter(pk=repository.pk).update(
                config={"quota_gb": 1, "prefix": "repositories/changed/"}
            )
            return 0

        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=list_with_target_change
        ):
            with self.assertRaises(AppError) as raised:
                budgets.reconcile(self.repository)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_NOT_READY")
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertFalse(execution.budget.ready)
        self.assertEqual(execution.budget.baseline_bytes, 100 * MiB)
        self.assertEqual(execution.accounted_bytes, 20 * MiB)

    def test_initial_reconciliation_does_not_deadlock_with_cleanup(self):
        self._assert_cleanup_lock_order(existing_budget=False)

    def test_reconciliation_publication_does_not_deadlock_with_cleanup(self):
        self.execution()
        RepositoryWriteExecution.objects.all().update(state="closed")
        self._assert_cleanup_lock_order(existing_budget=True)

    def _assert_cleanup_lock_order(self, *, existing_budget):
        """Exercise the real cleanup row-lock/budget-lock order on PostgreSQL."""
        start_cleanup = Event()
        repository_locked = Event()
        reconcile_pid = None

        def measure(repository):
            self.assertEqual(repository.pk, self.repository.pk)
            start_cleanup.set()
            self.assertTrue(repository_locked.wait(5))
            return 0

        def reconcile_worker():
            nonlocal reconcile_pid
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    reconcile_pid = cursor.fetchone()[0]
                if not existing_budget:
                    start_cleanup.set()
                    self.assertTrue(repository_locked.wait(5))
                return budgets.reconcile(self.repository)
            finally:
                connection.close()

        def cleanup_worker():
            close_old_connections()
            try:
                self.assertTrue(start_cleanup.wait(5))
                with transaction.atomic():
                    locked = Repository.objects.select_for_update().get(
                        pk=self.repository.pk
                    )
                    repository_locked.set()
                    # Let reconciliation reach the contested row before
                    # requesting the budget lock; no timing-only sleeps.
                    deadline = monotonic() + 5
                    with connection.cursor() as cursor:
                        while True:
                            cursor.execute(
                                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                                [reconcile_pid],
                            )
                            if cursor.fetchone()[0]:
                                break
                            self.assertLess(monotonic(), deadline)
                            sleep(0.01)
                    budgets.assert_no_active_writers(locked)
            finally:
                connection.close()

        with mock.patch.object(budgets, "measure_physical_usage", side_effect=measure):
            with ThreadPoolExecutor(max_workers=2) as pool:
                reconciliation = pool.submit(reconcile_worker)
                cleanup = pool.submit(cleanup_worker)
                self.assertTrue(reconciliation.result(timeout=15))
                cleanup.result(timeout=15)
        self.repository.refresh_from_db()
        self.assertEqual(self.repository.physical_usage_bytes, 0)
        self.assertTrue(RepositoryWriteBudget.objects.get().ready)

    def test_measurement_failure_keeps_barrier_closed(self):
        execution = self.execution()
        budgets.settle(execution.pk, consumed=0, uncertain=False)
        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=OSError("offline")
        ):
            with self.assertRaises(OSError):
                budgets.reconcile(self.repository)
            with self.assertRaises(OSError):
                budgets.open_execution(self.repository)
        execution.budget.refresh_from_db()
        self.assertFalse(execution.budget.ready)

    def test_no_ttl_or_task_failure_releases_unknown_grants(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        with mock.patch.object(budgets, "measure_physical_usage", return_value=0):
            # A dead controller's dedicated session lock has gone away, but
            # its old budget is retained against possible late object writes.
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        self.assertEqual(execution.state, "uncertain")
        self.assertEqual(execution.accounted_bytes, 128 * MiB)

    def test_shared_repository_concurrent_writers_do_not_duplicate_space(self):
        first = self.execution(baseline=1024 * MiB - 136 * MiB)
        second = self.execution()

        def claim(identifier):
            close_old_connections()
            try:
                try:
                    return budgets.reserve(identifier, sequence=1, minimum=128 * MiB)[
                        "granted_bytes"
                    ]
                except AppError:
                    return 0
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            grants = list(pool.map(claim, (first.pk, second.pk)))
        self.assertEqual(sum(grants), 128 * MiB)

    def test_personal_siblings_share_one_pool_even_with_no_repo_limit(self):
        self.repository.config = {"prefix": "repositories/a/"}
        self.repository.save(update_fields=["config"])
        second = Repository.objects.create(
            organization_id=self.organization.pk,
            name="Sibling",
            repo_type="s3",
            status="created",
            config={"prefix": "repositories/b/"},
        )
        execution = self.execution(baseline=100 * MiB)
        sibling_budget = RepositoryWriteBudget.objects.create(
            repository=second,
            ready=True,
            epoch=1,
            baseline_bytes=100 * MiB,
        )
        scope = {
            "repository_ids": [self.repository.pk, second.pk],
            "limit_bytes": 240 * MiB,
        }
        with mock.patch.object(budgets, "personal_pool", return_value=scope):
            sibling_execution = RepositoryWriteExecution.objects.create(
                budget=sibling_budget, epoch=1, accounted_bytes=20 * MiB,
                authorized_bytes=20 * MiB, token_digest="s" * 64,
            )
            with self.assertRaises(AppError) as temporarily_blocked:
                budgets.reserve(execution.pk, sequence=1, minimum=24 * MiB)
            self.assertEqual(temporarily_blocked.exception.code, "STORAGE.WRITE_BUDGET_RESERVED")
            with self.assertRaises(AppError) as raised:
                budgets.reserve(execution.pk, sequence=1, minimum=40 * MiB)
            self.assertEqual(raised.exception.meta["limit_scope"], "repository_owner")
            sibling_execution.state = RepositoryWriteExecution.State.UNCERTAIN
            sibling_execution.save(update_fields=["state"])
            with self.assertRaises(AppError) as unsettled:
                budgets.reserve(execution.pk, sequence=1, minimum=24 * MiB)
            self.assertEqual(unsettled.exception.code, "STORAGE.WRITE_BUDGET_UNSETTLED")
            with self.assertRaises(AppError) as still_full:
                budgets.reserve(execution.pk, sequence=1, minimum=40 * MiB)
            self.assertEqual(still_full.exception.code, "STORAGE.WRITE_BUDGET_EXCEEDED")
            sibling_execution.state = RepositoryWriteExecution.State.OPEN
            sibling_execution.save(update_fields=["state"])
            budgets.settle(sibling_execution.pk, consumed=0, uncertain=False)
            self.assertEqual(
                budgets.reserve(execution.pk, sequence=1, minimum=MiB)["granted_bytes"],
                32 * MiB,
            )

    def test_downgrade_rejects_new_grants_without_erasing_old_ones(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        self.repository.config["quota_gb"] = 0.1
        self.repository.save(update_fields=["config"])
        with self.assertRaises(AppError):
            budgets.reserve(execution.pk, sequence=2, minimum=MiB)
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 128 * MiB)

    def test_data_cannot_spend_finalization_reserve(self):
        execution = self.execution(baseline=1024 * MiB - 8 * MiB)
        with self.assertRaises(AppError):
            budgets.reserve(execution.pk, sequence=1, minimum=1)
        result = budgets.reserve(
            execution.pk, sequence=1, minimum=1024, control_write=True
        )
        self.assertEqual(result["granted_bytes"], 64 * 1024)

    def test_failed_create_cannot_discard_previously_granted_bytes(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=MiB, uncertain=True)
        self.assertFalse(budgets.discard_unwritten_budget(self.repository))
        self.assertTrue(RepositoryWriteBudget.objects.exists())

    def test_only_confirmed_physical_cleanup_releases_retained_budget(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=MiB, uncertain=True)
        self.repository.status = "removed"
        self.repository.cleanup_result = "force_skipped"
        self.repository.save(update_fields=["status", "cleanup_result"])
        with self.assertRaises(AppError):
            budgets.release_deleted_budget(self.repository)
        self.repository.cleanup_result = "deleted"
        self.repository.save(update_fields=["cleanup_result"])
        budgets.release_deleted_budget(self.repository)
        self.assertFalse(RepositoryWriteBudget.objects.exists())
        self.assertFalse(RepositoryWriteExecution.objects.exists())

    def test_task_api_binds_runner_and_rejects_cancelled_growth(self):
        self.execution()  # Prepare a trusted baseline, without a cloud call.
        node = Node.objects.create(
            organization=self.organization, name="Agent", role="agent"
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="backup.run",
            watchdog_deadline_at=timezone.now() + timedelta(hours=1),
        )
        execution, token = budgets.open_execution(self.repository, node_task=task)
        factory = APIRequestFactory()
        runner = str(uuid4())

        def call(action, *, runner_id=runner, **kwargs):
            request = factory.post(
                "/",
                {"action": action, "runner_id": runner_id, **kwargs},
                format="json",
                HTTP_X_NODE_ID=str(node.pk),
                HTTP_X_NODE_TOKEN="node-token",
                HTTP_X_ORG_KEY=self.organization.key,
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )
            return RepositoryWriteBudgetView.as_view()(
                request, execution_id=execution.pk
            )

        with (
            mock.patch(
                "apps.storage.views.write_budget.node_for_transport", return_value=node
            ),
            mock.patch(
                "apps.storage.views.write_budget.validate_agent_ws_credentials",
                return_value=True,
            ),
        ):
            self.assertEqual(call("start").status_code, 200)
            self.assertEqual(call("start", runner_id=str(uuid4())).status_code, 403)
            self.assertEqual(
                call("reserve", sequence=1, minimum_bytes=MiB).status_code, 200
            )
            task.cancel_requested_at = timezone.now()
            task.save(update_fields=["cancel_requested_at"])
            self.assertEqual(
                call("reserve", sequence=2, minimum_bytes=MiB).status_code, 403
            )
            self.assertEqual(
                call("settle", consumed_bytes=MiB, uncertain=True).status_code, 200
            )
            self.assertEqual(call("start").status_code, 403)

    def test_delivery_uses_persisted_repository_type_and_reuses_authority(self):
        self.execution()
        node = Node.objects.create(
            organization=self.organization,
            name="Budget Agent",
            role="agent",
            metadata={"capabilities": [budgets.CAPABILITY]},
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="backup.run",
            watchdog_deadline_at=timezone.now() + timedelta(hours=1),
        )
        # Managed delivery may initially contain only the persisted ID. A
        # missing caller-supplied "type" must not bypass the budget adapter.
        payload = {"repository": {"id": self.repository.pk}}
        first = budgets.attach_delivery_budget(task, payload)
        second = budgets.attach_delivery_budget(task, payload)
        self.assertEqual(first["write_budget"], second["write_budget"])
        self.assertEqual(
            RepositoryWriteExecution.objects.filter(node_task_id=task.pk).count(), 1
        )
        node.metadata = {}
        node.save(update_fields=["metadata"])
        with self.assertRaises(ValidationError):
            budgets.attach_delivery_budget(task, payload)

    def test_restore_does_not_require_growth_policy_or_physical_reconciliation(self):
        from apps.storage.services.internal.repository_write_controller import (
            controller_write_budget,
        )

        node = Node.objects.create(
            organization=self.organization,
            name="Restore Agent",
            role="agent",
            metadata={"capabilities": [budgets.CAPABILITY]},
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="restore.run",
            watchdog_deadline_at=timezone.now() + timedelta(hours=1),
        )
        with mock.patch.object(
            budgets, "personal_pool", side_effect=AssertionError("growth check on read")
        ):
            payload = budgets.attach_delivery_budget(
                task,
                {"repository": {"id": self.repository.pk}},
            )
            self.assertEqual(payload["write_budget"], {"read_only": True})
            with controller_write_budget(self.repository, read_only=True) as guard:
                self.assertEqual(guard.environment()["HFL_WRITE_BUDGET_READ_ONLY"], "1")
        self.assertFalse(RepositoryWriteBudget.objects.exists())

    def test_late_closure_receipt_settles_quarantined_execution(self):
        execution = self.execution()
        node = Node.objects.create(
            organization=self.organization, name="Late Agent", role="agent"
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="backup.run",
            status="running",
            watchdog_deadline_at=timezone.now(),
        )
        execution.node_task_id = task.pk
        execution.node_id = node.pk
        execution.runner_id = uuid4()
        execution.save()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        task.status = "canceled"
        task.save(update_fields=["status"])
        with mock.patch.object(
            budgets, "measure_physical_usage", return_value=20 * MiB
        ):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        self.assertEqual(execution.state, "uncertain")
        budgets.settle_task_receipt(
            task,
            {
                "repository_write_budget": {
                    "runner_id": str(execution.runner_id),
                    "consumed_bytes": 20 * MiB,
                    "uncertain": False,
                }
            },
        )
        execution.refresh_from_db()
        self.assertEqual(execution.state, "closed")
        self.assertEqual(execution.accounted_bytes, 20 * MiB)
        with self.assertRaises(AppError):
            budgets.settle_task_receipt(
                task,
                {
                    "repository_write_budget": {
                        "runner_id": str(uuid4()),
                        "consumed_bytes": 0,
                        "uncertain": False,
                    }
                },
            )

    def test_operator_confirmation_does_not_refund_until_physical_reconciliation(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        with mock.patch.object(budgets, "measure_physical_usage", return_value=0):
            self.assertTrue(budgets.reconcile(self.repository))
        output = StringIO()
        call_command(
            "reconcile_repository_write_budget",
            repository_id=self.repository.pk,
            stdout=output,
        )
        self.assertIn(str(execution.pk), output.getvalue())
        execution.refresh_from_db()
        self.assertEqual(execution.state, "uncertain")
        budgets.confirm_no_pending_writes(self.repository, [execution.pk])
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 128 * MiB)
        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=OSError("offline")
        ):
            with self.assertRaises(OSError):
                budgets.reconcile(self.repository)
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 128 * MiB)
        with mock.patch.object(budgets, "measure_physical_usage", return_value=0):
            self.assertTrue(budgets.reconcile(self.repository))
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, 0)

    def test_recovery_command_retries_after_scan_failure_without_rewriting_closure(self):
        execution = self.execution(baseline=100 * MiB)
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=20 * MiB, uncertain=True)
        options = {
            "repository_id": self.repository.pk,
            "execution": [str(execution.pk)],
            "confirm_no_pending_writes": True,
            "stdout": StringIO(),
        }
        with mock.patch.object(
            budgets, "measure_physical_usage", side_effect=OSError("temporary outage")
        ):
            with self.assertRaisesMessage(CommandError, "retry the same"):
                call_command("reconcile_repository_write_budget", **options)
        execution.refresh_from_db()
        closed_at = execution.closed_at
        self.assertEqual(execution.state, "closed")
        self.assertEqual(execution.accounted_bytes, 20 * MiB)

        with mock.patch.object(
            budgets, "measure_physical_usage", return_value=120 * MiB
        ) as listing:
            call_command("reconcile_repository_write_budget", **options)
            # Repeating a completed command must not resurrect its charge.
            call_command("reconcile_repository_write_budget", **options)
        self.assertEqual(listing.call_count, 2)
        execution.refresh_from_db()
        execution.budget.refresh_from_db()
        self.assertEqual(execution.closed_at, closed_at)
        self.assertEqual(execution.accounted_bytes, 0)
        self.assertEqual(execution.consumed_bytes, 20 * MiB)
        self.assertEqual(budgets._exposure(execution.budget), 120 * MiB)

    def test_confirmation_rejects_open_and_foreign_execution_ids_atomically(self):
        closed = self.execution()
        unknown = self.execution()
        active = self.execution()
        for execution in (closed, unknown, active):
            budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(closed.pk, consumed=MiB, uncertain=False)
        budgets.settle(unknown.pk, consumed=MiB, uncertain=True)
        for invalid_id in (active.pk, uuid4()):
            with self.subTest(invalid_id=invalid_id):
                with self.assertRaises(AppError):
                    budgets.confirm_no_pending_writes(
                        self.repository, [closed.pk, unknown.pk, invalid_id]
                    )
                unknown.refresh_from_db()
                self.assertEqual(unknown.state, "uncertain")
                self.assertEqual(unknown.accounted_bytes, MiB)
        closed.refresh_from_db()
        closed_at = closed.closed_at
        budgets.confirm_no_pending_writes(self.repository, [closed.pk, unknown.pk])
        closed.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(closed.closed_at, closed_at)
        self.assertEqual(closed.accounted_bytes, MiB)
        self.assertEqual(unknown.state, "closed")
        self.assertEqual(unknown.accounted_bytes, MiB)

    def test_confirmation_retry_still_checks_live_task_and_controller_fence(self):
        execution = self.execution()
        budgets.reserve(execution.pk, sequence=1, minimum=MiB)
        budgets.settle(execution.pk, consumed=MiB, uncertain=False)
        node = Node.objects.create(
            organization=self.organization, name="Confirm Agent", role="agent"
        )
        task = NodeTask.objects.create(
            organization=self.organization,
            node=node,
            kind="backup.run",
            status="running",
            watchdog_deadline_at=timezone.now() + timedelta(hours=1),
        )
        execution.node_task_id = task.pk
        execution.save(update_fields=["node_task_id"])
        with self.assertRaises(AppError):
            budgets.confirm_no_pending_writes(self.repository, [execution.pk])
        execution.node_task_id = None
        execution.save(update_fields=["node_task_id"])
        owner_connection = connection.copy(alias="confirmation-test-owner")
        try:
            with owner_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_lock(%s)",
                    [budgets.controller_lock_id(execution.pk)],
                )
            with self.assertRaises(AppError):
                budgets.confirm_no_pending_writes(self.repository, [execution.pk])
        finally:
            owner_connection.close()
        budgets.confirm_no_pending_writes(self.repository, [execution.pk])
        execution.refresh_from_db()
        self.assertEqual(execution.accounted_bytes, MiB)

    def test_controller_coordinator_holds_a_crash_fence_and_settles(self):
        import requests
        from apps.storage.services.internal.repository_write_controller import (
            ControllerWriteBudget,
        )

        self.execution()  # Zero-authorized abandoned fixture is conservative.
        RepositoryWriteExecution.objects.all().update(state="closed")
        coordinator = ControllerWriteBudget(self.repository)
        try:
            with mock.patch.object(budgets, "measure_physical_usage") as listing:
                self.assertFalse(budgets.reconcile(self.repository))
                listing.assert_not_called()
            environment = coordinator.environment()
            payload = {
                "operation": "f" * 64,
                "bytes": MiB,
                "control_write": False,
            }
            url = environment["HFL_WRITE_BUDGET_URL"]
            headers = {"X-HFL-Write-Token": environment["HFL_WRITE_BUDGET_TOKEN"]}
            session = requests.Session()
            session.trust_env = False
            with session:
                self.assertEqual(
                    session.post(
                        url + "/reserve", json=payload, headers=headers, timeout=5
                    ).status_code,
                    204,
                )
                payload["success"] = True
                self.assertEqual(
                    session.post(
                        url + "/finish", json=payload, headers=headers, timeout=5
                    ).status_code,
                    204,
                )
        finally:
            coordinator.close()
        coordinator.execution.refresh_from_db()
        self.assertEqual(coordinator.execution.state, "closed")
        self.assertEqual(coordinator.execution.accounted_bytes, MiB)
