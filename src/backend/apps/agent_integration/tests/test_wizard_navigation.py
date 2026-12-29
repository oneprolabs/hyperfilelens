"""Advanced navigation never promotes read or unrelated subtype grants to writes."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.agent_integration.services import wizard_navigation
from apps.iam.organization_policy import OrganizationPolicy


class WizardNavigationTests(SimpleTestCase):
    def flows(self, *permissions, **options):
        request = SimpleNamespace(auth=SimpleNamespace(organization=SimpleNamespace(pk=1, key="test")))
        authority = SimpleNamespace(has_action=lambda kind, permission: permission in permissions)
        defaults = {"source_add": False, "proxy_add": False,
                    "repository_types": {"s3": "permission_denied", "nas": "permission_denied"},
                    "policy_create": False, "policy_edit": False, "filter_create": False, "filter_edit": False,
                    "deletions": {key: {} for key in ("deregister_agent", "deregister_nas", "remove_proxy",
                                                      "delete_repository", "delete_backup_policy")}}
        with (patch.object(wizard_navigation, "request_authorization", return_value=authority),
              patch.object(wizard_navigation, "resolve_organization_policy", return_value=OrganizationPolicy()),
              patch.object(wizard_navigation, "get_authz_provider", return_value=None)):
            shortcut, resources = wizard_navigation.resource_flows(request, **{**defaults, **options})
        return shortcut, {row["id"]: row for row in resources}

    def test_read_only_proxy_access_does_not_show_source_or_proxy_writes(self):
        shortcut, resources = self.flows("protection.proxy_hosts.view", "protection.object_storage_repositories.view")
        self.assertEqual(shortcut["availability"], "permission_denied")
        self.assertEqual(resources["3.1"]["availability"], "permission_denied")
        self.assertEqual(resources["3.3"]["actions"]["find"]["candidate_kinds"], ["proxy"])
        self.assertEqual(resources["3.3"]["actions"]["remove"]["availability"], "permission_denied")
        self.assertEqual(resources["3.2"]["actions"]["find"]["candidate_kinds"], ["repository"])
        self.assertEqual(resources["3.2"]["actions"]["add"]["availability"], "permission_denied")
        self.assertEqual(resources["3.2"]["actions"]["delete"]["operations"], [])

    def test_source_deregistration_and_proxy_removal_have_separate_grants(self):
        shortcut, resources = self.flows("protection.source_nas.delete", "protection.source_hosts.view")
        self.assertEqual(shortcut["operations"], ["deregister_nas"])
        self.assertEqual(resources["3.1"]["actions"]["find"]["candidate_kinds"], ["source"])
        self.assertEqual(resources["3.1"]["actions"]["deregister"]["operations"], shortcut["operations"])
        self.assertEqual(resources["3.3"]["actions"]["remove"]["operations"], [])

    def test_target_repository_delete_needs_repository_and_data_permissions(self):
        _, denied = self.flows("protection.object_storage_repositories.delete")
        self.assertEqual(denied["3.2"]["actions"]["delete"]["availability"], "permission_denied")
        _, allowed = self.flows("protection.object_storage_repositories.delete", "protection.backup_data.delete")
        self.assertEqual(allowed["3.2"]["actions"]["delete"]["operations"], ["delete_repository"])
