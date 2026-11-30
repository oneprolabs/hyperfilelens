"""Admin entry routes must use the same canonical grants as API and UI."""

from unittest.mock import patch

from django.test import SimpleTestCase

from common.deploy.site import platform_ops_landing_path_for_user
from common.platform_authz import (
    AI_ENGINE_AI_MODELS_DELETE,
    AI_ENGINE_AI_MODELS_MANAGE,
    AI_ENGINE_AI_MODELS_VIEW,
    AI_ENGINE_DATA_GATEWAY_CAPACITY_MANAGE,
    AI_ENGINE_DATA_GATEWAYS_DELETE,
    AI_ENGINE_DATA_GATEWAYS_MANAGE,
    AI_ENGINE_DATA_GATEWAYS_VIEW,
    GOVERNANCE_AUDIT_LOGS_VIEW,
    GOVERNANCE_LICENSE_VIEW,
    GOVERNANCE_ORGANIZATIONS_VIEW,
    GOVERNANCE_ORGANIZATION_PLANS_APPLY,
    GOVERNANCE_ORGANIZATION_QUOTAS_MANAGE,
    GOVERNANCE_SUBSCRIPTION_PLANS_VIEW,
    GOVERNANCE_USERS_MANAGE,
    GOVERNANCE_USERS_VIEW,
    MONITORING_HOST_MONITORING_VIEW,
    MONITORING_SERVER_LOGS_VIEW,
    MONITORING_TASKS_MANAGE,
    MONITORING_TASKS_VIEW,
    PLATFORM_RELEASE_PACKAGES_VIEW,
    ROLE_BILLING_OPERATOR,
    ROLE_INFRA_OPERATOR,
    normalize_platform_permissions,
)


class PlatformOpsLandingTests(SimpleTestCase):
    def landing(self, grants: list[str], role: str = "custom") -> str:
        with patch(
            "common.extension_spi.get_authz_provider", return_value=object(),
        ), patch(
            "common.platform_authz.get_platform_role", return_value=role,
        ), patch(
            "common.platform_authz.list_platform_permissions",
            return_value=sorted(normalize_platform_permissions(grants)),
        ):
            return platform_ops_landing_path_for_user(object())

    def test_canonical_roles_land_on_their_accessible_page(self) -> None:
        cases = [
            (permission, "/platform-ops/engine/gateways")
            for permission in (
                AI_ENGINE_DATA_GATEWAYS_VIEW, AI_ENGINE_DATA_GATEWAYS_MANAGE,
                AI_ENGINE_DATA_GATEWAYS_DELETE,
                AI_ENGINE_DATA_GATEWAY_CAPACITY_MANAGE,
            )
        ] + [
            (permission, "/platform-ops/engine/ai-settings")
            for permission in (
                AI_ENGINE_AI_MODELS_VIEW, AI_ENGINE_AI_MODELS_MANAGE,
                AI_ENGINE_AI_MODELS_DELETE,
            )
        ] + [
            (permission, "/platform-ops/users")
            for permission in (GOVERNANCE_USERS_VIEW, GOVERNANCE_USERS_MANAGE)
        ] + [
            (GOVERNANCE_ORGANIZATIONS_VIEW, "/platform-ops/orgs"),
            (GOVERNANCE_ORGANIZATION_PLANS_APPLY, "/platform-ops/orgs"),
            (GOVERNANCE_LICENSE_VIEW, "/platform-ops/platform/instance-license"),
            (GOVERNANCE_AUDIT_LOGS_VIEW, "/platform-ops/audit-center/audit-logs"),
            (PLATFORM_RELEASE_PACKAGES_VIEW, "/platform-ops/platform/release-packages"),
            (MONITORING_HOST_MONITORING_VIEW, "/platform-ops/overview"),
            (MONITORING_TASKS_VIEW, "/platform-ops/monitoring/tasks"),
            (MONITORING_TASKS_MANAGE, "/platform-ops/monitoring/tasks"),
            (MONITORING_SERVER_LOGS_VIEW, "/platform-ops/monitoring/logs"),
        ]
        for permission, destination in cases:
            with self.subTest(permission=permission):
                self.assertEqual(self.landing([permission]), destination)

    def test_builtin_role_priorities_are_preserved(self) -> None:
        self.assertEqual(
            self.landing(
                [GOVERNANCE_ORGANIZATION_QUOTAS_MANAGE, MONITORING_TASKS_VIEW],
                ROLE_BILLING_OPERATOR,
            ),
            "/platform-ops/platform/quota-usage",
        )
        self.assertEqual(
            self.landing(
                [AI_ENGINE_AI_MODELS_MANAGE, MONITORING_TASKS_VIEW],
                ROLE_INFRA_OPERATOR,
            ),
            "/platform-ops/engine/ai-settings",
        )

    def test_legacy_grants_resolve_through_canonical_dependencies(self) -> None:
        for grant, destination in (
            ("platform.infra.public_gateway.manage", "/platform-ops/engine/gateways"),
            ("platform.infra.public_gateway.capacity.manage", "/platform-ops/engine/gateways"),
            ("platform.admin.users.manage", "/platform-ops/users"),
            ("platform.admin.orgs.view", "/platform-ops/orgs"),
        ):
            with self.subTest(grant=grant):
                self.assertEqual(self.landing([grant]), destination)

    def test_missing_provider_or_grants_keeps_deployment_fallback(self) -> None:
        with patch(
            "common.deploy.site.platform_ops_landing_path",
            return_value="/deployment-default",
        ):
            self.assertEqual(self.landing([]), "/deployment-default")
            with patch(
                "common.extension_spi.get_authz_provider", return_value=None,
            ):
                self.assertEqual(
                    platform_ops_landing_path_for_user(object()),
                    "/deployment-default",
                )

    def test_custom_billing_reader_retains_overview_priority(self) -> None:
        self.assertEqual(
            self.landing([GOVERNANCE_SUBSCRIPTION_PLANS_VIEW]),
            "/platform-ops/overview",
        )

    def test_overview_requires_its_own_grant_even_with_monitoring_access(self) -> None:
        for monitoring in (MONITORING_TASKS_VIEW, MONITORING_SERVER_LOGS_VIEW):
            for overview in (
                MONITORING_HOST_MONITORING_VIEW,
                GOVERNANCE_SUBSCRIPTION_PLANS_VIEW,
            ):
                with self.subTest(monitoring=monitoring, overview=overview):
                    self.assertEqual(
                        self.landing([monitoring, overview]),
                        "/platform-ops/overview",
                    )
