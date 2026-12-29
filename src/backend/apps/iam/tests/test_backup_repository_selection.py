"""Host adapters remain inert outside Personal selection and target changes."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from rest_framework.exceptions import PermissionDenied

from apps.iam.backup_repository_selection import (
    backup_repository_update_guard, filter_backup_repository_choices, new_backup_repository_choices,
    validate_backup_repository_choice,
)
from apps.iam.resource_access import record_resource_owner


class BackupRepositorySelectionAdapterTests(SimpleTestCase):
    def test_general_inventory_does_not_enter_the_selection_policy(self):
        request = SimpleNamespace(query_params={})
        queryset = object()
        with patch("apps.iam.backup_repository_selection.resolve_organization_policy") as policy:
            self.assertIs(filter_backup_repository_choices(request, queryset), queryset)
        policy.assert_not_called()

    def test_same_target_and_unrelated_updates_do_not_enter_the_new_policy(self):
        config = SimpleNamespace(repository_id=7, source_type="agent", source_ref_id=1)
        with patch("apps.iam.backup_repository_selection.resolve_organization_policy") as policy:
            for data in (
                {"name": "Renamed"}, {"remark": "Changed"}, {"repository_id": 7},
                {"source_type": "agent", "source_ref_id": 1, "repository_id": 7},
                {"source_type": " AGENT ", "source_ref_id": 1},
            ):
                validate_backup_repository_choice(object(), data, config)
        policy.assert_not_called()

    def test_standard_and_community_operations_do_not_require_enterprise_hooks(self):
        request = SimpleNamespace(query_params={"backup_target_selection": "new"})
        queryset = object()
        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="standard")),
            patch("apps.iam.backup_repository_selection.get_authz_provider") as provider,
        ):
            self.assertIs(filter_backup_repository_choices(request, queryset), queryset)
            self.assertEqual(new_backup_repository_choices(request, queryset, source_ref="agent:1"), (queryset, None))
            validate_backup_repository_choice(request, {"repository_id": 7})
            validate_backup_repository_choice(
                request, {"source_ref_id": 2},
                SimpleNamespace(repository_id=7, source_type="agent", source_ref_id=1),
            )
        provider.assert_not_called()

    def test_personal_choice_and_actual_target_change_delegate_to_the_adapter(self):
        request = SimpleNamespace(query_params={"backup_target_selection": "new"})
        queryset = object()
        provider = Mock()
        provider.validate_backup_repository_choice.return_value = 12
        config = SimpleNamespace(repository_id=7, source_type="agent", source_ref_id=1)
        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="personal")),
            patch("apps.iam.backup_repository_selection.get_authz_provider", return_value=provider),
        ):
            self.assertIs(
                filter_backup_repository_choices(request, queryset),
                provider.filter_backup_repository_choices.return_value,
            )
            validate_backup_repository_choice(request, {"repository_id": 8}, config)
        provider.filter_backup_repository_choices.assert_called_once_with(request=request, queryset=queryset)
        provider.validate_backup_repository_choice.assert_called_once_with(
            request=request, repository_id=8, config=config, data={"repository_id": 8},
        )

    def test_personal_source_change_is_validated_even_with_the_saved_repository(self):
        request = SimpleNamespace()
        config = SimpleNamespace(repository_id=7, source_type="agent", source_ref_id=1)
        provider = Mock()
        provider.validate_backup_repository_choice.return_value = 12
        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="personal")),
            patch("apps.iam.backup_repository_selection.get_authz_provider", return_value=provider),
        ):
            for data in (
                {"source_ref_id": 2},
                {"source_ref_id": 2, "repository_id": 7},
                {"source_type": "nas"},
            ):
                with self.subTest(data=data):
                    self.assertEqual(validate_backup_repository_choice(request, data, config), 12)
                    provider.validate_backup_repository_choice.assert_called_with(
                        request=request, repository_id=7, config=config, data=data,
                    )

    def test_only_personal_source_rebind_keeps_validation_and_write_in_one_transaction(self):
        config = SimpleNamespace(repository_id=7, source_type="agent", source_ref_id=1)
        active = []

        @contextmanager
        def atomic_scope():
            active.append(True)
            try:
                yield
            finally:
                active.pop()

        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="personal")) as policy,
            patch("apps.iam.backup_repository_selection.transaction.atomic", side_effect=atomic_scope) as atomic,
            patch("apps.iam.backup_repository_selection.validate_backup_repository_choice") as validate,
        ):
            validate.side_effect = lambda *_args: self.assertEqual(active, [True])
            with backup_repository_update_guard(object(), {"source_ref_id": 2}, config):
                self.assertEqual(active, [True])
            self.assertEqual(active, [])
            atomic.assert_called_once()
            atomic.reset_mock()
            policy.return_value.mode = "standard"
            validate.side_effect = lambda *_args: self.assertEqual(active, [])
            with backup_repository_update_guard(object(), {"source_ref_id": 2}, config):
                self.assertEqual(active, [])
            atomic.assert_not_called()
            policy.return_value.mode = "personal"
            with backup_repository_update_guard(object(), {"name": "Renamed"}, config):
                self.assertEqual(active, [])
            atomic.assert_not_called()

    def test_missing_personal_adapter_is_not_a_fallback_to_unrestricted_choices(self):
        request = SimpleNamespace(query_params={"backup_target_selection": "new"})
        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="personal")),
            patch("apps.iam.backup_repository_selection.get_authz_provider", return_value=None),
        ):
            with self.assertRaises(PermissionDenied):
                filter_backup_repository_choices(request, object())
            with self.assertRaises(PermissionDenied):
                validate_backup_repository_choice(request, {"repository_id": 7})

    def test_personal_creation_cannot_fall_back_to_actor_when_owner_resolution_fails(self):
        request = SimpleNamespace()
        provider = Mock()
        provider.validate_backup_repository_choice.return_value = None
        with (
            patch("apps.iam.backup_repository_selection.require_org", return_value=SimpleNamespace(pk=1)),
            patch("apps.iam.backup_repository_selection.resolve_organization_policy",
                  return_value=SimpleNamespace(mode="personal")),
            patch("apps.iam.backup_repository_selection.get_authz_provider", return_value=provider),
            self.assertRaises(PermissionDenied),
        ):
            validate_backup_repository_choice(request, {"repository_id": 7})

    def test_ownership_projection_preserves_actor_without_changing_legacy_calls(self):
        provider = Mock()
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            record_resource_owner(
                organization_id=1, resource_type="backup_config", resource_id=3,
                owner_id=4, created_by_id=5,
            )
        provider.record_resource_owner.assert_called_once_with(
            organization_id=1, resource_type="backup_config", resource_id=3, owner_id=4, created_by_id=5,
        )
        provider.reset_mock()
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            record_resource_owner(organization_id=1, resource_type="backup_config", resource_id=3, owner_id=4)
        provider.record_resource_owner.assert_called_once_with(
            organization_id=1, resource_type="backup_config", resource_id=3, owner_id=4,
        )
