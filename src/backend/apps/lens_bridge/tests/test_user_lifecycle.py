"""Account deletion cannot orphan asynchronous Chat resources."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Event
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, transaction
from django.test import TransactionTestCase

from apps.lens_bridge.models import LensSessionLink
from apps.lens_bridge.services.public_gateway_capacity import (
    org_public_gateway_used_bytes, user_public_gateway_usage,
)
from apps.lens_bridge.services.user_lifecycle import (
    UserChatCleanupRequired, lock_chat_user, users_pending_chat_cleanup,
)
from apps.lens_bridge.tests.test_chat_capacity import UserPublicGatewayUsageTests


class UserChatLifecycleTests(UserPublicGatewayUsageTests):
    def test_user_delete_and_bulk_delete_preserve_live_chat_resources(self):
        source, binding, session = self.workspace(amount=3096)
        for bulk in (False, True):
            with self.subTest(bulk=bulk):
                with self.assertRaises(UserChatCleanupRequired), transaction.atomic():
                    if bulk:
                        get_user_model().objects.filter(pk=self.user.pk).delete()
                    else:
                        self.user.delete()
                self.assertTrue(LensSessionLink.all_objects.filter(pk=session.pk).exists())
                source.refresh_from_db()
                binding.refresh_from_db()
                self.assertEqual(source.created_by_id, self.user.pk)
                self.assertEqual(binding.state, "ready")

    def test_hidden_incomplete_cleanup_still_blocks_deletion(self):
        _, _, session = self.workspace()
        session.is_deleted = True
        session.lifecycle_status = "deleted"
        session.cleanup_status = "complete"
        session.save()
        self.assertIn(self.user.pk, users_pending_chat_cleanup([self.user.pk]))

    def test_shared_cleanup_does_not_discard_hidden_live_session(self):
        from apps.lens_bridge.services.chat_lifecycle import _claim_shared_chat_resource_teardown

        source, _, owner = self.workspace()
        LensSessionLink.objects.create(
            organization=self.org, hfl_user=self.other, knowledge_source=source,
            lifecycle_status="deleted", is_deleted=True,
        )
        self.assertFalse(_claim_shared_chat_resource_teardown(
            knowledge_source=source, owner_session_link_id=owner.pk,
        ))
        source.refresh_from_db()
        self.assertEqual(source.lifecycle_status, "ready")

    def test_completed_cleanup_allows_deletion(self):
        source, binding, session = self.workspace()
        source.lifecycle_status = "deleted"
        source.save()
        binding.state = "deleted"
        binding.save()
        session.lifecycle_status = "deleted"
        session.cleanup_status = "complete"
        session.knowledge_source = None
        session.save()
        uid = self.user.pk
        self.user.delete()
        self.assertFalse(get_user_model().objects.filter(pk=uid).exists())

    def test_durable_workspace_identity_blocks_even_without_a_session(self):
        _, binding, session = self.workspace()
        binding.billing_user_id = self.user.pk
        binding.save()
        session.delete()
        self.assertIn(self.user.pk, users_pending_chat_cleanup([self.user.pk]))
        with self.assertRaises(UserChatCleanupRequired), transaction.atomic():
            self.user.delete()

    def test_creator_alone_does_not_identify_consumer(self):
        source, _, session = self.workspace(user=self.other)
        source.created_by = self.user
        source.save()
        self.assertNotIn(self.user.pk, users_pending_chat_cleanup([self.user.pk]))
        self.user.delete()
        self.assertTrue(LensSessionLink.objects.filter(pk=session.pk).exists())

    def test_unassigned_history_does_not_block_a_new_user(self):
        source, _, session = self.workspace(amount=3096)
        session.delete()
        source.created_by = None
        source.save()
        self.assertEqual(self.usage(), {
            "used": 0, "known_used": 0, "status": "complete", "reason": "",
        })
        self.assertEqual(org_public_gateway_used_bytes(
            organization_id=self.org.pk,
        ), (3096, False))

    def test_orphan_with_known_billing_user_remains_charged_only_to_that_user(self):
        _, binding, session = self.workspace(amount=3096)
        binding.billing_user_id = self.user.pk
        binding.save()
        session.delete()
        self.assertEqual(self.usage()["used"], 3096)
        self.assertEqual(user_public_gateway_usage(
            organization_id=self.org.pk, user_id=self.other.pk,
        )["used"], 0)

    def test_hidden_provisioning_reservation_is_not_released_by_visibility(self):
        LensSessionLink.objects.create(
            organization=self.org, hfl_user=self.user, gateway_link=self.link,
            lifecycle_status="provisioning", is_deleted=True,
            capacity_reservation_status="reserved", capacity_reserved_bytes=40,
        )
        self.assertEqual(self.usage()["used"], 40)
        self.assertEqual(org_public_gateway_used_bytes(
            organization_id=self.org.pk,
        ), (40, False))

    def test_hidden_workspace_is_still_metered_until_cleanup(self):
        _, binding, _ = self.workspace(amount=40)
        binding.is_deleted = True
        binding.save()
        self.assertEqual(self.usage()["used"], 40)
        self.assertEqual(org_public_gateway_used_bytes(
            organization_id=self.org.pk,
        ), (40, False))

    def test_conflicting_snapshot_never_means_zero_or_transfers_billing(self):
        _, binding, _ = self.workspace()
        binding.billing_user_id = self.other.pk
        binding.save()
        self.assertIsNone(self.usage()["used"])
        self.assertEqual(self.usage()["reason"], "workspace_attribution_conflict")
        binding.billing_user_id = self.user.pk
        with self.assertRaises(ValueError):
            binding.save()

    def test_backfill_uses_only_exclusive_same_org_sessions(self):
        _, known, session = self.workspace()
        source, mixed, _ = self.workspace()
        LensSessionLink.objects.create(
            organization=self.org, hfl_user=self.other, knowledge_source=source,
        )
        _, orphan, orphan_session = self.workspace()
        orphan_session.delete()
        # Hidden history is still reliable, unlike the source's nullable creator.
        session.is_deleted = True
        session.save()
        migration = import_module("apps.lens_bridge.migrations.0053_workspace_billing_user")
        migration.preserve_known_users(apps, SimpleNamespace(connection=connection))
        known.refresh_from_db()
        mixed.refresh_from_db()
        orphan.refresh_from_db()
        self.assertEqual(known.billing_user_id, self.user.pk)
        self.assertIsNone(mixed.billing_user_id)
        self.assertIsNone(orphan.billing_user_id)

    def test_admission_rechecks_disabled_or_deleted_identity(self):
        uid = self.user.pk
        self.user.is_active = False
        self.user.save()
        from rest_framework.exceptions import ValidationError

        with self.assertRaises(ValidationError), transaction.atomic():
            lock_chat_user(user_id=uid)
        self.user.delete()
        with self.assertRaises(ValidationError), transaction.atomic():
            lock_chat_user(user_id=uid)


class UserChatDeletionConcurrencyTests(TransactionTestCase):
    """The collector's earlier snapshot cannot bypass the live deletion fence."""

    def setUp(self):
        from apps.iam.models import Organization

        self.org = Organization.objects.create(key="delete-race", name="Delete Race")
        self.user = get_user_model().objects.create_user(username="delete-race")

    def test_chat_admission_wins_and_user_deletion_is_blocked(self):
        locked = Event()
        deleting = Event()
        uid, org_id = self.user.pk, self.org.pk

        def admit():
            close_old_connections()
            try:
                with transaction.atomic():
                    lock_chat_user(user_id=uid)
                    locked.set()
                    if not deleting.wait(10):
                        raise AssertionError("Deletion did not start")
                    return LensSessionLink.objects.create(
                        organization_id=org_id, hfl_user_id=uid,
                    ).pk
            finally:
                close_old_connections()

        def delete():
            close_old_connections()
            try:
                if not locked.wait(10):
                    raise AssertionError("Admission did not acquire the user lock")
                user = get_user_model().objects.get(pk=uid)
                deleting.set()
                try:
                    user.delete()
                except UserChatCleanupRequired:
                    return "protected"
                return "deleted"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            admitted = pool.submit(admit)
            deleted = pool.submit(delete)
            session_id = admitted.result(timeout=20)
            self.assertEqual(deleted.result(timeout=20), "protected")
        self.assertTrue(get_user_model().objects.filter(pk=uid).exists())
        self.assertTrue(LensSessionLink.objects.filter(pk=session_id).exists())

    def test_committed_user_deletion_prevents_later_admission(self):
        from rest_framework.exceptions import ValidationError

        uid = self.user.pk
        self.user.delete()
        with self.assertRaises(ValidationError), transaction.atomic():
            lock_chat_user(user_id=uid)
