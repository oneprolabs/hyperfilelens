"""Migrated S3 scopes need read-only proof, not an unmetered marker exemption."""

from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

from django.test import TransactionTestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.storage.budget.models import RepositoryWriteBudget, RepositoryWriteExecution
from apps.storage.repositories.models import Repository
from apps.storage.services.internal import kopia_cli, repository_ownership as ownership
from apps.storage.services.internal import repository_write_budget as budgets
from apps.storage.services.internal.repository_initializer import (
    RepositoryInitializationError,
    check_s3_repository,
)
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    reserve_repository_location,
)
from apps.storage.services.internal.repository_write_controller import _current
from common.errors import AppError


class LegacyRepositoryWriteBudgetTests(TransactionTestCase):
    def setUp(self):
        organization = Organization.objects.create(key="legacy-budget", name="Legacy")
        self.repository = Repository.objects.create(
            organization_id=organization.pk,
            name="Migrated S3",
            repo_type="s3",
            status="created",
            health="online",
            s3_platform="custom",
            s3_bucket="existing",
            config={
                "endpoint": "s3.example.test",
                "region": "us-east-1",
                "access_key_id": "test-access",
                "secret_access_key": "test-secret",
                "kopia_password": "test-password",
                "prefix": "legacy/",
                "quota_gb": 1,
            },
        )
        self.claim = reserve_repository_location(self.repository)
        mark_repository_location_owned(self.repository)
        self.repository.location_claims.update(legacy_adoption_required=True)
        self.objects = {"legacy/kopia.repository": b"existing-encrypted-format"}
        self.kopia_calls = []
        self.enterContext(mock.patch.object(budgets, "personal_pool", return_value=None))
        self.identify = self.enterContext(
            mock.patch.object(ownership, "identify_s3_namespace", return_value="account")
        )
        self.enterContext(
            mock.patch.object(
                ownership, "read_s3_object",
                side_effect=lambda *, key, **kwargs: self.objects.get(key),
            )
        )
        self.enterContext(
            mock.patch.object(
                ownership, "list_s3_object_keys",
                side_effect=lambda *, prefix, **kwargs: [
                    key for key in self.objects if key.startswith(prefix)
                ],
            )
        )
        self.put = self.enterContext(
            mock.patch.object(
                ownership, "put_s3_object_if_absent", side_effect=self.put_marker
            )
        )
        self.client = mock.Mock()
        self.client.get_paginator.return_value.paginate.side_effect = self.pages
        self.enterContext(
            mock.patch(
                "apps.storage.services.internal.s3_client._client",
                return_value=self.client,
            )
        )
        self.enterContext(
            mock.patch(
                "apps.storage.services.internal.repository_initializer.check_s3_bucket_readable"
            )
        )
        self.enterContext(
            mock.patch(
                "apps.storage.services.internal.repository_write_controller._check_binary"
            )
        )
        self.enterContext(mock.patch.object(kopia_cli, "_kopia_path", return_value="kopia"))
        self.enterContext(mock.patch.object(kopia_cli, "_s3_flags", return_value=[]))
        self.process = self.enterContext(
            mock.patch.object(
                kopia_cli, "_run_repository_process", side_effect=self.readonly_process
            )
        )

    def readonly_process(self, repository, args, *, config_file, **kwargs):
        self.assertEqual(repository.pk, self.repository.pk)
        self.assertEqual(_current.get().environment()["HFL_WRITE_BUDGET_READ_ONLY"], "1")
        self.assertEqual(_current.get().environment()["KOPIA_DISABLE_REPOSITORY_LOG"], "true")
        self.assertIsInstance(config_file, Path)
        self.kopia_calls.append((list(args), config_file))
        return CompletedProcess(args, 0, "{}", "")

    def pages(self, *, Bucket, Prefix):
        self.assertEqual(Bucket, self.repository.s3_bucket)
        self.assertEqual(Prefix, "legacy/")
        return [
            {
                "Contents": [
                    {"Key": key, "Size": len(body)}
                    for key, body in self.objects.items()
                    if key.startswith(Prefix)
                ]
            }
        ]

    def put_marker(self, *, key, body, **kwargs):
        # Even the migration marker must have a live, charged execution first.
        execution = _current.get().execution
        execution.refresh_from_db()
        self.assertGreaterEqual(execution.accounted_bytes, len(body))
        if key in self.objects:
            return False
        self.objects[key] = body
        return True

    def test_full_health_adopts_legacy_scope_with_a_budgeted_marker(self):
        initial_bytes = sum(map(len, self.objects.values()))
        check_s3_repository(self.repository)
        self.claim.refresh_from_db()
        self.assertIsNotNone(self.claim.namespace_resolved_at)
        self.assertIsNotNone(self.claim.ownership_verified_at)
        self.assertFalse(self.claim.legacy_adoption_required)
        self.identify.assert_called_once()
        self.put.assert_called_once()
        marker_bytes = len(self.put.call_args.kwargs["body"])
        budget = RepositoryWriteBudget.objects.get(repository=self.repository)
        self.assertEqual(budget.baseline_bytes, initial_bytes)
        execution = RepositoryWriteExecution.objects.get(budget=budget)
        self.assertEqual(execution.state, "closed")
        self.assertEqual(execution.accounted_bytes, marker_bytes)
        self.assertEqual(
            budgets._exposure(budget), sum(map(len, self.objects.values()))
        )
        self.assertTrue(self.kopia_calls)
        for args, config_file in self.kopia_calls:
            if args[:3] == ["repository", "connect", "s3"]:
                self.assertIn("--readonly", args)
            self.assertFalse(config_file.exists())

    def test_accounting_bootstrap_is_read_only_and_does_not_establish_ownership(self):
        self.assertTrue(budgets.reconcile(self.repository))
        self.claim.refresh_from_db()
        self.assertIsNotNone(self.claim.namespace_resolved_at)
        self.assertIsNone(self.claim.ownership_verified_at)
        self.assertTrue(self.claim.legacy_adoption_required)
        self.put.assert_not_called()
        self.assertEqual(len(self.kopia_calls), 2)
        self.assertFalse(RepositoryWriteExecution.objects.exists())

    def test_unverified_nonlegacy_scope_cannot_use_bootstrap(self):
        self.repository.location_claims.update(legacy_adoption_required=False)
        with self.assertRaises(AppError):
            budgets.reconcile(self.repository)
        self.process.assert_not_called()
        self.client.get_paginator.assert_not_called()
        self.put.assert_not_called()

    def test_wrong_password_cannot_establish_a_baseline_or_write_marker(self):
        self.process.side_effect = None
        self.process.return_value = CompletedProcess([], 1, "", "invalid password")
        with self.assertRaisesMessage(
            ownership.RepositoryOwnershipError, "read-only access could not be verified"
        ):
            budgets.reconcile(self.repository)
        self.client.get_paginator.assert_not_called()
        self.put.assert_not_called()
        self.assertFalse(RepositoryWriteBudget.objects.get().ready)
        self.claim.refresh_from_db()
        self.assertIsNone(self.claim.ownership_verified_at)

    def test_bootstrap_preserves_cancellation_busy_and_lost_lease_signals(self):
        for error_type in (
            kopia_cli.KopiaCliCancelled,
            kopia_cli.KopiaExecutionLeaseLost,
            kopia_cli.KopiaRepositoryBusyError,
        ):
            with self.subTest(error_type=error_type):
                self.process.side_effect = error_type("stop verification")
                with self.assertRaises(error_type):
                    budgets.reconcile(self.repository)
                self.client.get_paginator.assert_not_called()
                self.put.assert_not_called()
                self.assertFalse(RepositoryWriteBudget.objects.get().ready)

    def test_foreign_ancestor_descendant_and_own_markers_are_never_adopted(self):
        marker_path = ownership.OWNERSHIP_MARKER_PATH
        for key in (
            marker_path,
            f"legacy/child/{marker_path}",
            f"legacy/{marker_path}",
        ):
            with self.subTest(key=key):
                self.objects[key] = b"foreign-marker"
                with self.assertRaises(ownership.RepositoryOwnershipError):
                    budgets.reconcile(self.repository)
                del self.objects[key]
                self.process.assert_not_called()
                self.client.get_paginator.assert_not_called()
                self.put.assert_not_called()

    def test_disappeared_verified_marker_is_not_a_legacy_bootstrap(self):
        self.repository.location_claims.update(ownership_verified_at=timezone.now())
        with self.assertRaises(RepositoryInitializationError):
            check_s3_repository(self.repository)
        self.put.assert_not_called()

    def test_legacy_marker_does_not_bypass_storage_quota(self):
        initial_bytes = sum(map(len, self.objects.values()))
        self.repository.config["quota_gb"] = initial_bytes / 1024**3
        self.repository.save(update_fields=["config"])
        with self.assertRaises(AppError) as raised:
            check_s3_repository(self.repository)
        self.assertEqual(raised.exception.code, "STORAGE.WRITE_BUDGET_EXCEEDED")
        self.put.assert_not_called()
        self.claim.refresh_from_db()
        self.assertIsNone(self.claim.ownership_verified_at)
        self.assertTrue(self.claim.legacy_adoption_required)
