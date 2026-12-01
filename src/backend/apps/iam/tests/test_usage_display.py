"""Pure display rules must not turn into resource or quota authorization."""

from django.test import SimpleTestCase

from apps.iam.organization_policy import OrganizationPolicy
from apps.iam.permission_catalog import PERMISSION_KEYS
from apps.iam.usage_display import CONSUMPTION_METERS, usage_display


class UsageDisplayTests(SimpleTestCase):
    def personal(self):
        return OrganizationPolicy(
            kind="personal", mode="personal", managed_storage=True,
            object_storage=False, target_nas=False, local_disks=False,
            source_nas=False, proxy_hosts=False, source_tags=False,
        )

    def test_product_ceiling_applies_even_to_full_permission_set(self):
        keys = usage_display(
            self.personal(), scope="organization_user", permissions=PERMISSION_KEYS,
        )["visible_meter_keys"]
        self.assertEqual(keys, [
            "max_source_hosts", "max_object_storage", "max_protected_sources",
            "max_gateways", "max_alert_policies", *CONSUMPTION_METERS,
        ])

    def test_use_only_and_repository_use_do_not_open_management_counters(self):
        display = usage_display(self.personal(), scope="organization_user", permissions={
            "insights.private_data_gateways.use",
            "protection.object_storage_repositories.view",
        })
        self.assertEqual(display["visible_meter_keys"], list(CONSUMPTION_METERS))

    def test_organization_summary_does_not_require_individual_resource_grants(self):
        keys = usage_display(self.personal(), scope="organization")["visible_meter_keys"]
        self.assertEqual(keys, [
            "max_users", "max_source_hosts", "max_object_storage",
            "max_protected_sources", "max_gateways", "max_alert_policies",
            *CONSUMPTION_METERS,
        ])

    def test_standard_inventory_is_based_on_permissions_not_role_names(self):
        display = usage_display(
            OrganizationPolicy(), scope="organization_user",
            permissions={"protection.proxy_hosts.view"},
        )
        self.assertEqual(display["visible_meter_keys"], ["max_proxies", *CONSUMPTION_METERS])
        self.assertEqual(display["profile"], "standard")

    def test_no_grants_does_not_hide_consumption_history(self):
        self.assertEqual(
            usage_display(self.personal(), scope="organization_user")["visible_meter_keys"],
            list(CONSUMPTION_METERS),
        )

    def test_invalid_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            usage_display(self.personal(), scope="platform")
