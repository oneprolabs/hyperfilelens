"""Installation command reveal is confirmed, scoped, expiring and never audited verbatim."""
import base64
import hashlib
import secrets
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient, APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationWizardDraft
from apps.audit.models import AuditLog
from apps.node.models import Node, NodeToken, NodeCredential
from apps.node.services.internal.enrollment_installation import installation
from apps.task.models import Task

DIRECT = "/api/v1/agent-integration/wizard/windows-install-command/"
LINUX = "/api/v1/agent-integration/wizard/linux-onboarding/"


class HostInstallationTests(APITestCase):
    def setUp(self):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        ExtendedWizardTests.setUp(self)

    def draft(self, selection):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        return ExtendedWizardTests.draft(self, "host", selection)

    def confirm(self, url):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        return ExtendedWizardTests.confirm(self, url)

    def submit(self, url, confirmation):
        response = self.client.post(url + "submit/", confirmation, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        return NodeToken.objects.get(pk=response.json()["data"]["enrollment_id"])

    def test_linux_onboarding_prepares_one_expiring_source_enrollment_for_both_paths(self):
        payload = {"request_id": str(uuid4())}
        help_data = self.client.get("/api/v1/agent-integration/wizard/help/", secure=True).json()["data"]
        self.assertEqual(help_data["topics"][0]["flows"][1]["linux_remote_onboarding"], "manual_and_private_ssh")
        node_count, task_count = Node.objects.count(), Task.objects.count()
        response = self.client.post(LINUX, payload, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response["Cache-Control"], "no-store")
        result = response.json()["data"]
        self.assertEqual(result["platform"], "linux")
        self.assertEqual(result["deployment"], {"method": "manual"})
        self.assertIs(result["installation_executed"], False)
        self.assertIs(result["starts_backup"], False)
        token = NodeToken.objects.get(pk=result["enrollment_id"])
        self.assertEqual(token.organization_id, self.org.pk)
        self.assertEqual(token.created_by_id, self.user.pk)
        self.assertEqual((token.role, token.target_platform), ("agent", "linux"))
        self.assertLessEqual(token.expires_at, timezone.now() + timedelta(minutes=15))
        self.assertIn(token.token, result["command"])
        self.assertEqual(self.client.post(LINUX, payload, format="json", secure=True).json()["data"], result)
        draft_url = f"/api/v1/agent-integration/wizard/drafts/{result['draft_id']}/"
        receipt = self.client.get(draft_url, secure=True).json()["data"]["execution"]
        self.assertEqual(receipt["enrollment_status"], "awaiting_installation")
        self.assertEqual(receipt["operation"], "prepare_linux_onboarding")
        installer = self.client.get(draft_url + "host-installer/", secure=True)
        self.assertEqual(installer.status_code, 200, installer.data)
        self.assertIn(token.token, installer.json()["data"]["script"])
        self.assertEqual(NodeToken.objects.count(), 1)
        self.assertEqual(Node.objects.count(), node_count)
        self.assertEqual(Task.objects.count(), task_count)
        audits = AuditLog.objects.filter(action="agent_integration.wizard_linux_onboarding_prepared")
        self.assertTrue(audits.exists())
        for surface in (receipt, list(audits.values("metadata"))):
            self.assertNotIn(token.token, str(surface))
            self.assertNotIn(result["command"], str(surface))
        NodeToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(LINUX, payload, format="json", secure=True).status_code, 409)
        self.assertEqual(self.client.get(draft_url + "host-installer/", secure=True).status_code, 409)
        self.assertEqual(NodeToken.objects.count(), 1)

    def test_linux_onboarding_rejects_remote_fields_and_reauthorizes_without_writes(self):
        payload = {"request_id": str(uuid4())}
        self.assertEqual(self.client.post(LINUX, payload, format="json").status_code, 403)
        for field in ("remote_host", "remote_user", "password", "private_key_path", "deployment_method", "role"):
            response = self.client.post(LINUX, {**payload, field: "fixture"}, format="json", secure=True)
            self.assertEqual(response.status_code, 400, response.data)
        with patch("apps.agent_integration.services.wizard_host.can", return_value=False):
            self.assertEqual(self.client.post(LINUX, payload, format="json", secure=True).status_code, 403)
        with patch("apps.node.services.internal.enrollment_installation.installation", side_effect=ValidationError("fixture render failure")):
            self.assertEqual(self.client.post(LINUX, payload, format="json", secure=True).status_code, 400)
        self.assertFalse(NodeToken.objects.exists())
        self.assertFalse(IntegrationWizardDraft.objects.exists())

    def test_direct_windows_matches_pre_integration_console_bytes_for_both_tls_modes(self):
        self.org.key = "tenant-a"
        self.org.save(update_fields=["key"])
        # Exact hashes of the pre-integration browser builder (e2d00eb8),
        # also checked through issueEnrollmentInstall in nodeApi.test.ts.
        for origin, verify_tls, expected in (
            ("https://hfl.example.test:11443", True, "0b03827f88c176e063bb16f5f5b51fd5ca327ef50f120c6b31ea239bc3f9034f"),
            ("https://hfl.example.test:11443", False, "f364fbd14e2f7d0fa2c5d3891b17094ccae5f2a91de194fe2266baa4b0037eef"),
            ("https://[2001:0db8:0:0::1]:443", True, "19ea41203b0c828e5d0956669ab767939c72be5a3b365642270234e9604d16e2"),
            ("https://[2001:0db8:0:0::1]:443", False, "cdd12b761609fd76fe9aabacdb5c8a2dc9e84a906c813124562b9c1a39e7082a"),
        ):
            with (self.subTest(origin=origin, verify_tls=verify_tls), override_settings(HFL_INSECURE_TLS=not verify_tls),
                  patch.object(NodeToken, "generate_token", return_value="a" * 64),
                  patch("apps.node.services.internal.enrollment_installation.configured_external_access_url", return_value=origin)):
                response = self.client.post(DIRECT, {"request_id": str(uuid4()), "command_format": "console_powershell"},
                                            format="json", secure=True)
                self.assertEqual(response.status_code, 200, response.data)
                data = response.json()["data"]
                self.assertEqual(data["command_format"], "console_powershell")
                self.assertEqual(hashlib.sha256(data["command"].encode()).hexdigest(), expected)
                self.assertEqual(data["tls_scope"], "verified" if verify_tls else "child_process")
                NodeToken.objects.filter(pk=data["enrollment_id"]).delete()

    @override_settings(HFL_INSECURE_TLS=True)
    def test_direct_windows_uses_independent_credential_and_durable_receipt(self):
        self.org.key = "tenant-a"
        self.org.save(update_fields=["key"])
        browser = APIClient()
        browser.force_authenticate(user=self.user)
        origin = "https://hfl.example.test:11443"
        payload = {"request_id": str(uuid4())}
        node_count, task_count = Node.objects.count(), Task.objects.count()
        with patch("apps.node.services.internal.enrollment_installation.configured_external_access_url", return_value=origin):
            page = browser.post(reverse("node-token-list"), {"role": "agent", "installation_mode_policy": "auto",
                                "target_platform": "windows", "note": "deploy:agent"},
                                format="json", secure=True, HTTP_X_ORG_KEY=self.org.key)
            self.assertEqual(page.status_code, 201, page.data)
            self.assertNotIn("install_commands", page.data)
            self.assertIs(page.data["tls_verify"], False)
            response = self.client.post(DIRECT, payload, format="json", secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response["Cache-Control"], "no-store")
            result = response.json()["data"]
            self.assertEqual(result["deployment"], {"method": "manual"})
            self.assertEqual(result["instance"], origin)
            self.assertEqual(result["terminal"], "PowerShell")
            self.assertIs(result["verify_tls"], False)
            for field in ("installation_executed", "starts_backup"):
                self.assertIs(result[field], False)
            token = NodeToken.objects.get(pk=result["enrollment_id"])
            self.assertEqual(token.organization_id, self.org.pk)
            self.assertEqual(token.created_by_id, self.user.pk)
            self.assertEqual(token.role, "agent")
            self.assertEqual(token.target_platform, "windows")
            self.assertEqual(token.installation_mode_policy, "auto")
            self.assertEqual(result["expires_at"], token.expires_at.isoformat())
            self.assertNotEqual(token.token, page.data["token"])

            self.assertIn(token.token, result["command"])
            self.assertNotIn(page.data["token"], result["command"])
            normalized = result["command"].replace(token.token, "a" * 64)
            self.assertEqual(hashlib.sha256(normalized.encode()).hexdigest(),
                             "f364fbd14e2f7d0fa2c5d3891b17094ccae5f2a91de194fe2266baa4b0037eef")
            again = self.client.post(DIRECT, payload, format="json", secure=True)
            self.assertEqual(again.json()["data"], result)
            draft_url = f"/api/v1/agent-integration/wizard/drafts/{result['draft_id']}/"
            stored = self.client.get(draft_url, secure=True).json()["data"]
            self.assertEqual(stored["execution"]["enrollment_status"], "awaiting_installation")
            self.assertEqual(self.client.get(draft_url + "host-install-command/", secure=True).json()["data"]["command"], result["command"])
            self.assertEqual(self.client.get(draft_url + "host-installer/", secure=True).status_code, 400)
        self.assertEqual(NodeToken.objects.count(), 2)  # one per channel; retries mint nothing
        self.assertEqual(Node.objects.count(), node_count)
        self.assertEqual(Task.objects.count(), task_count)
        audits = AuditLog.objects.filter(action="agent_integration.wizard_windows_manual_command_issued")
        self.assertTrue(audits.exists())
        for surface in (stored, list(audits.values("metadata"))):
            self.assertNotIn(token.token, str(surface))
            self.assertNotIn(result["command"], str(surface))

    def test_direct_windows_command_has_no_side_effects_on_denial_or_render_failure(self):
        payload = {"request_id": str(uuid4())}
        self.assertEqual(self.client.get(DIRECT, secure=True).status_code, 405)
        self.assertEqual(self.client.post(DIRECT, payload, format="json").status_code, 403)
        for field in ("platform", "role", "deployment_method", "remote_host", "organization", "command_format"):
            self.assertEqual(self.client.post(DIRECT, {**payload, field: "not-allowed"}, format="json", secure=True).status_code, 400)
        with patch("apps.agent_integration.services.wizard_host.can", return_value=False):
            self.assertEqual(self.client.post(DIRECT, payload, format="json", secure=True).status_code, 403)
        with patch("apps.agent_integration.services.windows_console_installation.installation", side_effect=ValidationError("fixture renderer failure")):
            self.assertEqual(self.client.post(DIRECT, payload, format="json", secure=True).status_code, 400)
        self.assertFalse(NodeToken.objects.exists())
        self.assertFalse(IntegrationWizardDraft.objects.exists())

    def test_direct_windows_rejects_expired_enrollment_and_does_not_mint_another(self):
        payload = {"request_id": str(uuid4())}
        response = self.client.post(DIRECT, payload, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        NodeToken.objects.filter(pk=response.json()["data"]["enrollment_id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(DIRECT, payload, format="json", secure=True).status_code, 409)
        self.assertEqual(NodeToken.objects.count(), 1)

    def test_direct_windows_old_renderer_receipt_requires_a_new_request(self):
        from apps.node.services.internal.enrollment_installation import command_revision

        payload = {"request_id": str(uuid4())}
        response = self.client.post(DIRECT, payload, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        draft = IntegrationWizardDraft.objects.get(pk=response.json()["data"]["draft_id"])
        draft.execution_receipt["command_revision"] = command_revision()
        draft.save(update_fields=["execution_receipt"])
        self.assertEqual(self.client.post(DIRECT, payload, format="json", secure=True).status_code, 409)
        self.assertEqual(NodeToken.objects.count(), 1)

    def test_confirmed_windows_still_uses_hardened_command_and_requires_confirmation(self):
        url = self.draft({"platform": "windows"})  # labels are not a prerequisite
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 400)
        plan, confirmation = self.confirm(url)
        self.assertEqual(plan["host_name_source"], "reported_hostname")
        self.assertEqual(plan["deployment"], {"method": "manual"})
        self.assertEqual(plan["execution_policy"], "child_process_bypass")
        self.assertFalse(plan["starts_backup"])
        token = self.submit(url, confirmation)
        response = self.client.get(url + "host-install-command/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response["Cache-Control"], "no-store")
        data = response.json()["data"]
        self.assertEqual(data["terminal"], "PowerShell")
        self.assertEqual(data["command"], installation(token, "windows", "https://testserver")["command"])
        self.assertTrue(data["sensitive"])
        self.assertIn(token.token, base64.b64decode(data["command"].split()[-1]).decode("utf-16-le"))
        self.assertNotIn(token.token, str(plan))
        self.assertNotIn(token.token, str(IntegrationWizardDraft.objects.get(pk=url.split("/")[-2]).execution_receipt))
        metadata = str(list(AuditLog.objects.values("metadata")))
        self.assertNotIn(token.token, metadata)
        self.assertNotIn(data["command"], metadata)

    def test_reveal_is_owned_https_only_and_reauthorizes(self):
        url = self.draft({"platform": "linux"})
        _, confirmation = self.confirm(url)
        self.submit(url, confirmation)
        self.assertEqual(self.client.get(url + "host-install-command/").status_code, 403)
        other = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Other installation key",
                                         key_digest=hashlib.sha256(other.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + other)
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 404)
    def test_expired_revoked_and_changed_installers_are_not_revealed(self):
        url = self.draft({"platform": "linux"})
        _, confirmation = self.confirm(url)
        token = self.submit(url, confirmation)
        token.expires_at = timezone.now() - timedelta(seconds=1)
        token.save()
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)
        token.expires_at = timezone.now() + timedelta(hours=1)
        token.is_active = False
        token.save()
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)
        token.is_active = True
        token.save()
        with patch("apps.agent_integration.services.wizard_host.can", return_value=False):
            self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 403)
        draft = IntegrationWizardDraft.objects.get(pk=url.split("/")[-2])
        draft.execution_receipt["installer_revision"] = "changed"
        draft.save()
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)

    def test_changed_tls_policy_or_command_renderer_requires_a_new_confirmation(self):
        url = self.draft({"platform": "windows"})
        _, confirmation = self.confirm(url)
        self.submit(url, confirmation)
        with patch("apps.agent_integration.services.wizard_host.command_revision", return_value="different-command"):
            self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)
        draft = IntegrationWizardDraft.objects.get(pk=url.split("/")[-2])
        with patch("apps.agent_integration.services.wizard_host.enrollment_tls_verify",
                   return_value=not draft.execution_receipt["verify_tls"]):
            self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)

    def test_ssh_target_and_execution_policy_are_bound_to_the_review(self):
        selection = {"platform": "windows", "deployment_method": "ssh", "remote_host": "windows.example.test",
                     "remote_user": "backup", "remote_port": 2222}
        url = self.draft(selection)
        plan, confirmation = self.confirm(url)
        self.assertEqual(plan["deployment"],
                         {"method": "ssh", "remote_host": "windows.example.test", "remote_user": "backup", "remote_port": 2222})
        self.assertEqual(plan["host_key_verification"], "strict")
        self.assertEqual(plan["remote_authentication"], "existing_keys_only")
        draft = IntegrationWizardDraft.objects.get(pk=url.split("/")[-2])
        draft.selection["remote_host"] = "different.example.test"
        draft.save()
        response = self.client.post(url + "submit/", confirmation, format="json", secure=True)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(NodeToken.objects.exists())

    def test_runtime_public_origin_is_bound_to_confirmation(self):
        module = "apps.node.services.internal.enrollment_installation.configured_external_access_url"
        with patch(module, return_value="https://public-hfl.example.test:11443"):
            url = self.draft({"platform": "linux"})
            plan, confirmation = self.confirm(url)
            self.assertEqual(plan["installation_origin"], "https://public-hfl.example.test:11443")
            token = self.submit(url, confirmation)
            response = self.client.get(url + "host-install-command/", secure=True)
            self.assertEqual(response.status_code, 200, response.data)
            data = response.json()["data"]
            self.assertEqual(data["instance"], plan["installation_origin"])
            self.assertEqual(data["command"], installation(token, "linux", plan["installation_origin"])["command"])
        with patch(module, return_value="https://other-hfl.example.test:11443"):
            self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)

    def test_registered_enrollment_cannot_reveal_another_installer(self):
        url = self.draft({"platform": "linux"})
        _, confirmation = self.confirm(url)
        token = self.submit(url, confirmation)
        NodeCredential.objects.create(organization=self.org, node=self.agent, role="agent", enrollment_token=token,
                                      secret_prefix="fixture", secret_hash=hashlib.sha256(b"fixture credential").hexdigest())
        data = self.client.get(url, secure=True).json()["data"]["execution"]
        self.assertEqual(data["enrollment_status"], "registered")
        self.assertEqual(self.client.get(url + "host-install-command/", secure=True).status_code, 409)
        self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 409)

    def test_invalid_remote_selection_is_not_confirmable(self):
        for choice in ({"deployment_method": "ssh"},
                       {"deployment_method": "local", "remote_host": "other.example.test"}):
            url = self.draft({"platform": "linux", **choice})
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)
        response = self.client.post("/api/v1/agent-integration/wizard/drafts/", {
            "kind": "host", "request_id": "af946d2d-aee4-471a-a12f-cf5017ef849f",
            "selection": {"platform": "linux", "deployment_method": "ssh", "remote_host": "-oProxyCommand=bad",
                          "remote_user": "root"}}, format="json", secure=True)
        self.assertEqual(response.status_code, 400)
