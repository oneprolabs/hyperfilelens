"""Host support monitoring SPI stays optional and fails closed under Enterprise."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.iam.resource_access import visible_resource_refs


class SupportMonitorAccessTests(SimpleTestCase):
    def setUp(self):
        self.request = SimpleNamespace(
            headers={"X-Org-Key": "support-org"}, query_params={},
            method="GET", hfl_support_readonly=True,
        )
        self.refs = (("node", 10), ("node", 20), ("repository", 30))

    def test_community_preserves_no_provider_fallback(self):
        with patch("apps.iam.resource_access.get_authz_provider", return_value=None):
            self.assertIsNone(visible_resource_refs(
                self.request, self.refs, action="monitor.view",
            ))

    def test_support_reads_intersect_product_fence_with_requested_refs(self):
        adapter = Mock(return_value={("node", 10), ("node", 999)})
        provider = SimpleNamespace(
            visible_resource_refs=Mock(), monitorable_resource_refs=adapter,
        )
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            self.assertEqual(visible_resource_refs(
                self.request, self.refs, action="monitor.view",
            ), {("node", 10)})
        adapter.assert_called_once_with("support-org", self.refs)
        provider.visible_resource_refs.assert_not_called()

    def test_enterprise_support_monitoring_without_adapter_denies(self):
        provider = SimpleNamespace(visible_resource_refs=Mock())
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            self.assertEqual(visible_resource_refs(
                self.request, self.refs, action="monitor.view",
            ), set())

    def test_support_monitoring_cannot_authorize_unsafe_methods_or_writes(self):
        provider = SimpleNamespace(
            visible_resource_refs=Mock(), monitorable_resource_refs=Mock(),
        )
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                with self.subTest(method=method):
                    self.request.method = method
                    self.assertEqual(visible_resource_refs(
                        self.request, self.refs, action="monitor.view",
                    ), set())
            self.request.method = "GET"
            self.assertEqual(visible_resource_refs(
                self.request, self.refs, action="resource.manage",
            ), set())
        provider.monitorable_resource_refs.assert_not_called()

    def test_unrelated_historical_read_semantics_are_unchanged(self):
        provider = SimpleNamespace(visible_resource_refs=Mock())
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            self.assertEqual(visible_resource_refs(
                self.request, self.refs, action="operations.tasks.view",
            ), set(self.refs))

    def test_missing_organization_never_calls_support_adapter(self):
        self.request.headers = {}
        provider = SimpleNamespace(
            visible_resource_refs=Mock(), monitorable_resource_refs=Mock(),
        )
        with patch("apps.iam.resource_access.get_authz_provider", return_value=provider):
            self.assertEqual(visible_resource_refs(
                self.request, self.refs, action="monitor.view",
            ), set())
        provider.monitorable_resource_refs.assert_not_called()
