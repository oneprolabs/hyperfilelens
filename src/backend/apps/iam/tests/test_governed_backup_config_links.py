"""Backup configuration writes use business read access for linked resources."""

from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from rest_framework.response import Response
from rest_framework.test import APITestCase

from apps.iam.models import Membership, Organization
from apps.iam.organization_policy import OrganizationPolicy
from apps.protection.api.views.backup_config import _BackupConfigViewSetBase


class GovernedBackupConfigLinkTests(APITestCase):
    url = "/api/v1/protection/backup-configs/"
    readable_policy = 101
    readable_filter = 201

    def setUp(self):
        self.org = Organization.objects.create(key="linked-backup", name="Linked backup")
        user = get_user_model().objects.create_user(username="linked-backup-operator")
        Membership.objects.create(organization=self.org, user=user)
        self.client.force_authenticate(user)
        self.headers = {"HTTP_X_ORG_KEY": self.org.key}
        context = Mock()
        context.has_org_action.side_effect = (
            lambda action: action == "protection.backup_configurations.manage"
        )
        context.has_action.side_effect = (
            lambda kind, action: (kind, action) == ("backup_config", "resource.manage")
        )
        context.visible_refs.side_effect = self._visible_refs
        provider = Mock()
        provider.authorization_context.return_value = context
        provider.organization_policy.return_value = OrganizationPolicy(kind="personal")
        self.enterContext(patch("common.extension_spi._authz_provider", provider))

    def _visible_refs(self, refs, *, action):
        # This operator can read the linked business resources, but not the
        # governance resource directory or any other policy/filter references.
        readable = {
            ("backup_policy", self.readable_policy),
            ("file_filter_rule", self.readable_filter),
        }
        return readable.intersection(refs) if action == "resource.view" else set()

    def test_create_accepts_readable_policy_and_filter_independently_or_together(self):
        policy = {"backup_policy_id": self.readable_policy}
        rule = {"file_filter_rule_id": self.readable_filter}
        for payload in ({}, policy, rule, policy | rule):
            with self.subTest(payload=payload), patch.object(
                _BackupConfigViewSetBase, "create", return_value=Response(status=201),
            ) as create:
                response = self.client.post(self.url, payload, format="json", **self.headers)
                self.assertEqual(response.status_code, 201, response.data)
                create.assert_called_once()

    def test_update_accepts_readable_policy_and_filter(self):
        payload = {"backup_policy_id": self.readable_policy, "file_filter_rule_id": self.readable_filter}
        with patch.object(
            _BackupConfigViewSetBase, "update", return_value=Response(status=200),
        ) as update:
            response = self.client.patch(f"{self.url}1/", payload, format="json", **self.headers)
        self.assertEqual(response.status_code, 200, response.data)
        update.assert_called_once()

    def test_create_and_update_deny_unreadable_links_before_writing(self):
        for field in ("backup_policy_id", "file_filter_rule_id"):
            for method, url, handler in (
                (self.client.post, self.url, "create"),
                (self.client.patch, f"{self.url}1/", "update"),
            ):
                with self.subTest(field=field, handler=handler), patch.object(
                    _BackupConfigViewSetBase, handler,
                ) as write:
                    response = method(url, {field: 999}, format="json", **self.headers)
                    self.assertEqual(response.status_code, 403, response.data)
                    write.assert_not_called()
