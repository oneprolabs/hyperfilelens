"""Source/NAS and shared proxy onboarding; isolated DB, no real hosts or mounts."""
import hashlib
import secrets
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient, APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationWizardDraft
from apps.audit.models import AuditLog
from apps.iam.models import Organization
from apps.node.models import Node, NodeToken
from apps.protection.models import BackupConfig
from apps.source.models import SourceResource
from apps.task.models import Task

BASE = "/api/v1/agent-integration/wizard/"


class SourceOnboardingTests(APITestCase):
    def setUp(self):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        ExtendedWizardTests.setUp(self)
        self.proxy = Node.objects.create(organization=self.org, name="Existing proxy", role="proxy",
            status="active", availability="online", os_name="linux", installation_id="hfli-source-proxy")
        self.nas_choice = {"source_name": "New source NAS", "nas_protocol": "nfs", "nas_server": "nas.example.test",
                           "nas_path": "/exports/team", "proxy_choice": "existing", "proxy_id": self.proxy.pk}

    def draft(self, kind, selection):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        return ExtendedWizardTests.draft(self, kind, selection)

    def confirm(self, url):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        return ExtendedWizardTests.confirm(self, url)

    def submit(self, url, body):
        return self.client.post(url + "submit/", body, format="json", secure=True)

    def register_proxy(self, token, installation="hfli-new-nas-proxy"):
        response = APIClient().post("/api/v1/node/nodes/heartbeat/", {
            "role": "proxy", "name": "New NAS proxy", "version": "1.0.0", "os_name": "linux",
            "metadata": {"platform": "linux", "hostname": "isolated-proxy"},
            "installation_id": installation, "installation_mode": "system",
            "host_fingerprint": hashlib.sha256(installation.encode()).hexdigest(),
        }, format="json", secure=True, HTTP_X_ORG_KEY=self.org.key, HTTP_X_NODE_TOKEN=token.token)
        self.assertEqual(response.status_code, 200, response.data)
        return Node.objects.get(organization=self.org, installation_id=installation)

    def test_menu_has_source_types_independent_proxy_and_preserves_configuration(self):
        data = self.client.get(BASE + "help/", secure=True).json()["data"]
        flows = {row["id"]: row for topic in data["topics"] for row in topic["flows"]}
        self.assertEqual(flows["1.2"]["flow"], "add_backup_source")
        self.assertEqual(set(flows["1.2"]["source_types"]), {"source_host", "source_nas"})
        self.assertEqual(flows["1.2"]["proxy_choices"], ["existing", "new"])
        self.assertEqual(flows["1.2"]["new_proxy_flow"], "1.3")
        self.assertEqual(flows["1.2"]["deployment_routing"], {
            "local": "local", "remote": {"linux": "ssh", "macos": "manual", "windows": "manual"},
            "explicit_manual": "manual", "same_platform_target": "ask", "method_selection_required": False,
        })
        self.assertEqual(flows["1.2"]["manual_command_delivery"], "same_turn_after_checklist_confirmation")
        self.assertEqual(flows["1.2"]["windows_remote_manual_command"], "same_turn_on_explicit_selection")
        self.assertEqual(flows["1.2"]["windows_remote_manual_command_format"], "console_powershell")
        # Defaults must not remove explicitly requested advanced deployment support.
        self.assertEqual(flows["1.2"]["deployment_methods"], ["manual", "local", "ssh"])
        self.assertEqual(flows["1.3"]["flow"], "add_proxy_host")
        self.assertEqual(flows["1.3"]["availability"], "confirmable")
        self.assertEqual(flows["1.4"]["flow"], "configure_backup")
        self.assertFalse(NodeToken.objects.exists())

    def test_proxy_inventory_excludes_agents_gateways_and_other_organizations(self):
        other = Organization.objects.create(name="Other source organization", key="other-source-org")
        Node.objects.create(organization=other, name="Other proxy", role="proxy")
        Node.objects.create(organization=self.org, name="Not a proxy", role="gateway")
        data = self.client.get(BASE + "candidates/", {"kind": "proxy"}, secure=True).json()["data"]
        self.assertEqual([row["id"] for row in data["items"]], [self.proxy.pk])
        self.assertEqual(data["items"][0]["role"], "proxy")

    def test_standalone_proxy_is_a_distinct_confirmed_system_role_and_creates_no_nas(self):
        url = self.draft("proxy_host", {"host_name": "Independent proxy", "platform": "linux"})
        plan, confirmation = self.confirm(url)
        self.assertEqual(plan["role"], "proxy")
        self.assertEqual(plan["installation_mode"], "system")
        self.assertTrue(plan["requires_administrator"])
        self.assertFalse(plan["starts_nas_creation"])
        self.assertNotIn("return_draft_id", plan)
        self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 400)
        self.assertEqual(self.submit(url, {**confirmation, "confirmed": "prepare_host_enrollment"}).status_code, 409)
        self.assertFalse(NodeToken.objects.exists())
        response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        token = NodeToken.objects.get(pk=data["enrollment_id"])
        self.assertEqual((token.role, token.installation_mode, token.installation_mode_policy), ("proxy", "system", "fixed"))
        self.assertEqual(data["enrollment_status"], "awaiting_installation")
        self.assertNotIn("return_draft_id", data)
        script = self.client.get(url + "host-installer/", secure=True).json()["data"]["script"]
        self.assertIn('HFL_NODE_ROLE="proxy"', script)
        self.assertIn(token.token, script)
        proxy = self.register_proxy(token)
        data = self.client.get(url, secure=True).json()["data"]["execution"]
        self.assertEqual(data["enrollment_status"], "registered")
        self.assertEqual([row["id"] for row in data["proxies"]], [proxy.pk])
        self.assertFalse(SourceResource.objects.filter(resource_type="nas").exists())
        self.assertEqual(NodeToken.objects.count(), 1)
        self.assertEqual(self.submit(url, confirmation).status_code, 200)
        self.assertEqual(NodeToken.objects.count(), 1)

    def test_existing_proxy_nfs_creation_requires_confirmation_and_is_idempotent(self):
        baseline_configs, baseline_tasks = BackupConfig.objects.count(), Task.objects.count()
        url = self.draft("source_nas", self.nas_choice)
        plan, confirmation = self.confirm(url)
        self.assertEqual(plan["proxy"]["id"], self.proxy.pk)
        self.assertFalse(plan["creates_backup_configuration"])
        self.assertFalse(plan["starts_backup"])
        self.assertEqual(self.submit(url, {**confirmation, "confirmation_token": "bad"}).status_code, 409)
        self.assertFalse(SourceResource.objects.filter(name=self.nas_choice["source_name"]).exists())
        result = self.submit(url, confirmation)
        self.assertEqual(result.status_code, 200, result.data)
        data = result.json()["data"]
        source = SourceResource.objects.get(pk=data["source_resource_id"])
        self.assertEqual(source.bound_node_id, self.proxy.pk)
        self.assertEqual(source.config["export_path"], "/exports/team")
        self.assertEqual(data["state"], "source_created")
        self.assertEqual(data["connection_test_status"], "pending")
        self.assertNotEqual(data["availability"], "online")
        self.assertEqual(self.submit(url, confirmation).json()["data"], data)
        self.assertEqual(SourceResource.objects.filter(name=source.name).count(), 1)
        self.assertEqual((BackupConfig.objects.count(), Task.objects.count()), (baseline_configs, baseline_tasks))
        inventory = self.client.get(BASE + "candidates/", {"kind": "nas"}, secure=True).json()["data"]["items"]
        self.assertIn(source.pk, [row["id"] for row in inventory])
        self.assertNotIn("credentials", str(inventory))

    def test_nas_new_proxy_returns_to_saved_draft_after_real_registration(self):
        selection = {key: value for key, value in self.nas_choice.items() if key != "proxy_id"}
        selection["proxy_choice"] = "new"
        nas_url = self.draft("source_nas", selection)
        nas_id = nas_url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(self.client.get(nas_url + "checklist/", secure=True).status_code, 409)
        proxy_url = self.draft("proxy_host", {"host_name": "NAS proxy", "platform": "linux", "return_draft_id": nas_id})
        _, confirmation = self.confirm(proxy_url)
        result = self.submit(proxy_url, confirmation).json()["data"]
        self.assertEqual(result["return_draft_id"], nas_id)
        self.assertEqual(result["return_flow"], "1.2")
        self.assertFalse(SourceResource.objects.filter(name=selection["source_name"]).exists())
        proxy_id = proxy_url.rstrip("/").rsplit("/", 1)[-1]
        # An unrelated existing proxy must not become a fallback while new enrollment is pending.
        pending = {**selection, "proxy_id": self.proxy.pk, "proxy_draft_id": proxy_id}
        response = self.client.patch(nas_url, {"version": 1, "selection": pending}, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.client.get(nas_url + "checklist/", secure=True).status_code, 409)
        token = NodeToken.objects.get(pk=result["enrollment_id"])
        proxy = self.register_proxy(token)
        registered = self.client.get(proxy_url, secure=True).json()["data"]["execution"]
        self.assertEqual(registered["enrollment_status"], "registered")
        self.assertEqual(registered["return_draft_id"], nas_id)
        proxy_id = proxy_url.rstrip("/").rsplit("/", 1)[-1]
        revised = {**selection, "proxy_id": proxy.pk, "proxy_draft_id": proxy_id}
        response = self.client.patch(nas_url, {"version": 2, "selection": revised}, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        plan, confirmation = self.confirm(nas_url)
        self.assertEqual(plan["source_name"], selection["source_name"])
        self.assertEqual(plan["nas_path"], selection["nas_path"])
        self.assertFalse(SourceResource.objects.filter(name=selection["source_name"]).exists())
        response = self.submit(nas_url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        source = SourceResource.objects.get(pk=response.json()["data"]["source_resource_id"])
        self.assertEqual(source.bound_node_id, proxy.pk)

    def test_pending_wrong_or_cancelled_proxy_does_not_bind_or_create_nas(self):
        nas_url = self.draft("source_nas", {**self.nas_choice, "proxy_choice": "new"})
        self.assertEqual(self.client.get(nas_url + "checklist/", secure=True).status_code, 409)
        nas_id = nas_url.rstrip("/").rsplit("/", 1)[-1]
        proxy_url = self.draft("proxy_host", {"host_name": "Pending proxy", "platform": "linux", "return_draft_id": nas_id})
        self.assertEqual(self.client.delete(proxy_url, secure=True).status_code, 204)
        self.assertEqual(self.client.get(proxy_url + "checklist/", secure=True).status_code, 409)
        self.assertFalse(NodeToken.objects.exists())
        self.assertFalse(SourceResource.objects.filter(name=self.nas_choice["source_name"]).exists())

    def test_smb_credentials_are_only_submitted_privately_and_never_persist_in_draft_or_audit(self):
        url = self.draft("source_nas", {**self.nas_choice, "nas_protocol": "smb", "nas_path": "team"})
        plan, confirmation = self.confirm(url)
        self.assertEqual(self.submit(url, confirmation).status_code, 400)
        secret = "private-nas-fixture-" + secrets.token_hex(12)
        response = self.submit(url, {**confirmation, "nas_credentials": {"username": "fixture-user", "password": secret}})
        self.assertEqual(response.status_code, 200, response.data)
        source = SourceResource.objects.get(pk=response.json()["data"]["source_resource_id"])
        from apps.source.services.internal.source_credentials import resolve_source_credentials
        self.assertEqual(resolve_source_credentials(source.credentials)["password"], secret)
        self.assertNotIn(secret, str(source.credentials))
        self.assertNotIn(secret, str(plan))
        self.assertNotIn(secret, str(response.data))
        self.assertNotIn(secret, str(list(IntegrationWizardDraft.objects.values())))
        self.assertNotIn(secret, str(list(AuditLog.objects.values("metadata", "request_body", "request_query"))))
        response = self.client.post(BASE + "drafts/", {"kind": "source_nas", "request_id": str(uuid.uuid4()),
            "selection": {**self.nas_choice, "password": secret}}, format="json", secure=True)
        self.assertEqual(response.status_code, 400)

    def test_nfs_and_other_operations_refuse_smb_credentials(self):
        url = self.draft("source_nas", self.nas_choice)
        _, confirmation = self.confirm(url)
        self.assertEqual(self.submit(url, {**confirmation, "nas_credentials": {"username": "fixture", "password": "fixture"}}).status_code, 400)
        url = self.draft("proxy_host", {"host_name": "No credentials", "platform": "linux"})
        _, confirmation = self.confirm(url)
        self.assertEqual(self.submit(url, {**confirmation, "nas_credentials": {"username": "fixture", "password": "fixture"}}).status_code, 400)
        self.assertFalse(NodeToken.objects.exists())

    def test_proxy_role_organization_state_and_review_binding_are_rechecked(self):
        for identifier in (self.agent.pk, Node.objects.create(organization=self.org, name="Gateway", role="gateway").pk):
            response = self.client.post(BASE + "drafts/", {"kind": "source_nas", "request_id": str(uuid.uuid4()),
                "selection": {**self.nas_choice, "proxy_id": identifier}}, format="json", secure=True)
            self.assertEqual(response.status_code, 404)
        url = self.draft("source_nas", self.nas_choice)
        _, confirmation = self.confirm(url)
        self.proxy.availability = "offline"
        self.proxy.save()
        self.assertEqual(self.submit(url, confirmation).status_code, 409)
        self.assertFalse(SourceResource.objects.filter(name=self.nas_choice["source_name"]).exists())

    def test_parent_draft_is_owned_and_cancelled_nas_cannot_start_proxy_enrollment(self):
        url = self.draft("source_nas", {**self.nas_choice, "proxy_choice": "new"})
        identifier = url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(self.client.delete(url, secure=True).status_code, 204)
        response = self.client.post(BASE + "drafts/", {"kind": "proxy_host", "request_id": str(uuid.uuid4()),
            "selection": {"host_name": "Do not start", "platform": "linux", "return_draft_id": identifier}}, format="json", secure=True)
        self.assertEqual(response.status_code, 409)
        other = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Other caller", key_digest=hashlib.sha256(other.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + other)
        response = self.client.post(BASE + "drafts/", {"kind": "proxy_host", "request_id": str(uuid.uuid4()),
            "selection": {"host_name": "Private parent", "platform": "linux", "return_draft_id": identifier}}, format="json", secure=True)
        self.assertEqual(response.status_code, 404)

    def test_source_permission_does_not_authorize_proxy_or_nas_creation(self):
        context = SimpleNamespace(has_org_action=lambda action: action == "protection.source_hosts.manage")
        with patch("apps.agent_integration.services.wizard_host.get_authz_provider", return_value=object()), \
             patch("apps.agent_integration.services.wizard_host.request_authorization", return_value=context):
            data = self.client.get(BASE + "help/", secure=True).json()["data"]
            flows = {row["id"]: row for topic in data["topics"] for row in topic["flows"]}
            self.assertEqual(flows["1.2"]["source_types"]["source_host"], "confirmable")
            self.assertEqual(flows["1.2"]["source_types"]["source_nas"], "permission_denied")
            self.assertEqual(flows["1.3"]["availability"], "permission_denied")
            url = self.draft("proxy_host", {"host_name": "Denied", "platform": "linux"})
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        self.assertFalse(NodeToken.objects.exists())

    def test_product_boundary_denies_proxy_and_nas_but_not_source_host(self):
        with patch("apps.agent_integration.services.wizard_host.require_organization_capability", side_effect=PermissionDenied), \
             patch("apps.agent_integration.services.wizard_source_nas.require_organization_capability", side_effect=PermissionDenied):
            data = self.client.get(BASE + "help/", secure=True).json()["data"]
            flows = {row["id"]: row for topic in data["topics"] for row in topic["flows"]}
            self.assertEqual(flows["1.3"]["availability"], "permission_denied")
            self.assertEqual(flows["1.2"]["source_types"]["source_nas"], "permission_denied")
            self.assertEqual(flows["1.2"]["source_types"]["source_host"], "confirmable")

    def test_a_proxy_enrollment_cannot_resume_a_different_nas_draft(self):
        selection = {key: value for key, value in self.nas_choice.items() if key != "proxy_id"}
        selection["proxy_choice"] = "new"
        parent = self.draft("source_nas", selection)
        proxy_url = self.draft("proxy_host", {"host_name": "Linked proxy", "platform": "linux",
            "return_draft_id": parent.rstrip("/").rsplit("/", 1)[-1]})
        _, confirmation = self.confirm(proxy_url)
        token_id = self.submit(proxy_url, confirmation).json()["data"]["enrollment_id"]
        proxy = self.register_proxy(NodeToken.objects.get(pk=token_id))
        other = self.draft("source_nas", {**selection, "source_name": "Other NAS", "proxy_id": proxy.pk,
            "proxy_draft_id": proxy_url.rstrip("/").rsplit("/", 1)[-1]})
        self.assertEqual(self.client.get(other + "checklist/", secure=True).status_code, 409)
        self.assertFalse(SourceResource.objects.filter(resource_type="nas").exists())

    def test_existing_or_soft_deleted_nas_names_are_never_overwritten_or_purged(self):
        source = SourceResource.objects.create(organization=self.org, name=self.nas_choice["source_name"],
            resource_type="nas", config={"protocol": "nfs", "server": "old.example.test", "export_path": "/old"},
            bound_node=self.proxy, is_deleted=True)
        url = self.draft("source_nas", self.nas_choice)
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
        source = SourceResource.all_objects.get(pk=source.pk)
        self.assertTrue(source.is_deleted)
        self.assertEqual(source.config["export_path"], "/old")
        self.assertEqual(SourceResource.all_objects.filter(name=source.name).count(), 1)

    def test_foreign_organization_proxy_cannot_be_selected_for_nas(self):
        other = Organization.objects.create(name="Foreign", key="foreign-proxy")
        proxy = Node.objects.create(organization=other, name="Foreign proxy", role="proxy", availability="online")
        response = self.client.post(BASE + "drafts/", {"kind": "source_nas", "request_id": str(uuid.uuid4()),
            "selection": {**self.nas_choice, "proxy_id": proxy.pk}}, format="json", secure=True)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(SourceResource.objects.filter(name=self.nas_choice["source_name"]).exists())

    def test_actual_enterprise_permission_loss_blocks_both_new_write_paths(self):
        from common.extension_spi import get_authz_provider, restore_providers_for_tests
        from apps.agent_integration.tests.permission_helpers import make_reader
        restore_providers_for_tests(self.original_providers)
        if get_authz_provider() is None:
            self.skipTest("Enterprise permission projection is not loaded")
        from apps.membership.models import MemberRole, ResourceOwner
        MemberRole.objects.update_or_create(user=self.user, organization=self.org,
            defaults={"role": "owner", "resource_scope": "organization"})
        ResourceOwner.objects.get_or_create(organization=self.org, resource_type="node", resource_id=self.proxy.pk,
            defaults={"owner": self.user})
        proxy_url = self.draft("proxy_host", {"host_name": "New proxy", "platform": "linux"})
        nas_url = self.draft("source_nas", self.nas_choice)
        confirmations = [self.confirm(url)[1] for url in (proxy_url, nas_url)]
        make_reader(self.user, self.org)
        for url, confirmation in zip((proxy_url, nas_url), confirmations):
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
        self.assertFalse(NodeToken.objects.exists())
        self.assertFalse(SourceResource.objects.filter(name=self.nas_choice["source_name"]).exists())
