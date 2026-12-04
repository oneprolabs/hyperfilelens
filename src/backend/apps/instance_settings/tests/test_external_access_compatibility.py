"""External Access commits address and compatibility drafts atomically."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.configuration.models.platform_runtime_setting import PlatformRuntimeSetting
from apps.configuration.services.runtime_settings import (
    KEY_ALIYUN_STS_PROXY_COMPATIBILITY,
    aliyun_sts_proxy_compatibility_enabled,
    set_bool,
)
from apps.instance_settings.services.external_access import (
    configured_external_access_url,
    has_external_access_runtime_override,
    set_external_access_url,
)
from apps.instance_settings.services.product_website import (
    configured_product_website_url,
    set_product_website_url,
)
from apps.instance_settings.tests.helpers import ensure_ops_staff_role


FIELD = "aliyun_sts_proxy_compatibility_enabled"
VIEWS = "apps.instance_settings.api.views.settings"


@override_settings(
    ALLOWED_HOSTS=["*"],
    FRONTEND_URL="https://deployment.example:11443",
    HFL_WEBSITE_PORT=11442,
    HFL_INSECURE_TLS=True,
)
class ExternalAccessCompatibilityTests(TestCase):
    path = "/api/v1/instance-settings/external-access"

    def setUp(self):
        self.admin = User.objects.create_user(
            username="external-access-combined-admin", password="Test-only-123", is_staff=True,
        )
        ensure_ops_staff_role(self.admin)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.client.defaults.update({
            "HTTP_X_HFL_SITE_ROLE": "ops",
            "HTTP_HOST": "public.example:11444",
        })
        provider = patch(f"{VIEWS}.get_repository_provider", return_value=object())
        provider.start()
        self.addCleanup(provider.stop)

    def save(self, body):
        return self.client.patch(self.path, body, format="json")

    def seed_overrides(self):
        set_external_access_url("https://original-agents.example", user=self.admin)
        set_product_website_url("https://original-website.example/", user=self.admin)
        set_bool(KEY_ALIYUN_STS_PROXY_COMPATIBILITY, True, user=self.admin)

    def assert_original_settings(self):
        self.assertEqual(configured_external_access_url(), "https://original-agents.example")
        self.assertEqual(configured_product_website_url(), "https://original-website.example/")
        self.assertTrue(aliyun_sts_proxy_compatibility_enabled())

    def test_get_includes_deployment_default_when_runtime_override_is_present(self):
        self.seed_overrides()
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["effective_url"], "https://original-agents.example")
        self.assertEqual(
            response.data["default_external_access_url"], "https://deployment.example:11443",
        )
        self.assertEqual(response.data["compatibility"], {FIELD: True})

    def test_switch_only_patch_does_not_pin_or_clear_addresses(self):
        self.seed_overrides()
        with patch(f"{VIEWS}.write_platform_audit_log") as audit:
            response = self.save({FIELD: False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["compatibility"], {FIELD: False})
        self.assertEqual(configured_external_access_url(), "https://original-agents.example")
        self.assertEqual(configured_product_website_url(), "https://original-website.example/")
        audit.assert_called_once()
        self.assertEqual(audit.call_args.kwargs["details"], {"previous": True, "enabled": False})
        row = PlatformRuntimeSetting.objects.get(key=KEY_ALIYUN_STS_PROXY_COMPATIBILITY)
        self.assertEqual(row.updated_by_id, self.admin.pk)

    def test_all_three_fields_are_saved_and_audited_together(self):
        with patch(f"{VIEWS}.write_platform_audit_log") as audit:
            response = self.save({
                "external_access_url": "https://New-Agents.example:443/",
                "product_website_url": "https://Website.example:443/",
                FIELD: True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(configured_external_access_url(), "https://new-agents.example")
        self.assertEqual(configured_product_website_url(), "https://website.example/")
        self.assertTrue(aliyun_sts_proxy_compatibility_enabled())
        self.assertEqual(
            {call.kwargs["action"] for call in audit.call_args_list},
            {"platform_settings.compatibility.update", "platform_settings.external_access.update"},
        )

    def test_restore_payload_clears_overrides_and_disables_switch(self):
        self.seed_overrides()
        response = self.save({
            "external_access_url": None, "product_website_url": "", FIELD: False,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(has_external_access_runtime_override())
        self.assertEqual(configured_product_website_url(), "")
        self.assertFalse(aliyun_sts_proxy_compatibility_enabled())
        self.assertEqual(response.data["effective_url"], "https://deployment.example:11443")

    def test_invalid_boolean_never_changes_either_address(self):
        self.seed_overrides()
        for value in (None, 0, 1, "true", "false", [], {}):
            with self.subTest(value=value):
                response = self.save({
                    "external_access_url": "https://changed.example",
                    "product_website_url": "https://changed-website.example/",
                    FIELD: value,
                })
                self.assertEqual(response.status_code, 400)
                self.assert_original_settings()

    def test_invalid_address_never_changes_switch_or_other_address(self):
        self.seed_overrides()
        for addresses in (
            {"external_access_url": "not a URL", "product_website_url": "https://changed.example/"},
            {"external_access_url": "https://changed.example", "product_website_url": "javascript:alert(1)"},
        ):
            with self.subTest(addresses=addresses):
                response = self.save({**addresses, FIELD: False})
                self.assertEqual(response.status_code, 400)
                self.assert_original_settings()

    @override_settings(HFL_INSECURE_TLS=False)
    def test_tls_policy_failure_does_not_change_switch(self):
        self.seed_overrides()
        response = self.save({
            "external_access_url": "http://insecure.example",
            "product_website_url": "https://changed-website.example/",
            FIELD: False,
        })
        self.assertEqual(response.status_code, 400)
        self.assert_original_settings()

    def test_audit_failure_rolls_back_all_three_settings(self):
        self.seed_overrides()
        for failure_action in (
            "platform_settings.compatibility.update", "platform_settings.external_access.update",
        ):
            with self.subTest(failure_action=failure_action):
                def fail_audit(**kwargs):
                    if kwargs["action"] == failure_action:
                        raise RuntimeError("Audit unavailable")

                with patch(f"{VIEWS}.write_platform_audit_log", side_effect=fail_audit):
                    with self.assertRaises(RuntimeError):
                        self.save({
                            "external_access_url": "https://changed.example",
                            "product_website_url": "https://changed-website.example/",
                            FIELD: False,
                        })
                self.assert_original_settings()

    def test_failed_first_switch_save_does_not_leave_a_runtime_row(self):
        with patch(
            f"{VIEWS}.write_platform_audit_log", side_effect=RuntimeError("Audit unavailable"),
        ), self.assertRaises(RuntimeError):
            self.save({
                "external_access_url": "https://changed.example",
                "product_website_url": "https://changed-website.example/",
                FIELD: True,
            })
        self.assertFalse(PlatformRuntimeSetting.objects.filter(
            key=KEY_ALIYUN_STS_PROXY_COMPATIBILITY,
        ).exists())
        self.assertFalse(has_external_access_runtime_override())
        self.assertEqual(configured_product_website_url(), "")

    def test_missing_extension_rejects_combined_patch_without_any_changes(self):
        self.seed_overrides()
        with patch(f"{VIEWS}.get_repository_provider", return_value=None):
            response = self.save({
                "external_access_url": None, "product_website_url": "", FIELD: False,
            })
        self.assertEqual(response.status_code, 403)
        self.assert_original_settings()

    def test_wrong_site_and_regular_user_cannot_save_combined_settings(self):
        self.seed_overrides()
        response = self.client.patch(
            self.path, {FIELD: False}, format="json", HTTP_X_HFL_SITE_ROLE="tenant",
        )
        self.assertEqual(response.status_code, 403)
        user = User.objects.create_user(username="external-access-regular", password="Test-only-123")
        self.client.force_authenticate(user)
        self.assertEqual(self.save({FIELD: False}).status_code, 403)
        self.assert_original_settings()
