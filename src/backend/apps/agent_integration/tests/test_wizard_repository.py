"""Repository wizard contracts. All writes use Django's isolated test database."""
from datetime import datetime, timezone as datetime_timezone
import hashlib
import secrets
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationWizardDraft
from apps.agent_integration.services import wizard_repository
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig
from apps.storage.repositories.models import Credential, Repository, RepositoryLocationClaim, RepositoryTask
from common.extension_spi import clear_providers_for_tests, restore_providers_for_tests

BASE = "/api/v1/agent-integration/wizard/"


class RepositoryWizardTests(APITestCase):
    def setUp(self):
        providers = clear_providers_for_tests()
        self.addCleanup(restore_providers_for_tests, providers)
        self.user = get_user_model().objects.create_user(username="repository-wizard@example.test")
        self.org = Organization.objects.create(name="Repository wizard", key="repository-wizard")
        Membership.objects.create(user=self.user, organization=self.org, role=Membership.Role.OWNER)
        value = "hfl_api_" + secrets.token_hex(32)
        self.key = IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Repository wizard",
                                                    key_digest=hashlib.sha256(value.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + value)
        self.proxy = Node.objects.create(organization=self.org, name="Target proxy", role=Node.Role.PROXY,
                                         status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE)
        self.s3 = {"repository_name": "Object destination", "repo_type": "s3", "s3_platform": "custom",
                   "s3_bucket": "wizard-bucket", "s3_bucket_mode": "existing", "s3_endpoint": "s3.example.test:9000",
                   "s3_region": "test-region", "s3_prefix": "backups", "use_tls": True}
        self.nas = {"repository_name": "NAS destination", "repo_type": "nas", "nas_protocol": "nfs",
                    "nas_server": "nas.example.test", "nas_path": "/exports/backup", "proxy_id": self.proxy.pk}
        self.disk = {"repository_name": "Disk destination", "repo_type": "proxy_fs", "proxy_id": self.proxy.pk,
                     "repository_path": "/srv/backups"}
        self.s3_credentials = {"access_key_id": "fixture-access", "secret_access_key": "fixture-secret"}
        probe = patch("apps.storage.services.interface.preflight_bound_proxy", return_value=self.proxy)
        probe.start()
        self.addCleanup(probe.stop)
        # Stub only storage transport checks, not repository creation or receipts.
        for name, result in (("repository_initializer.resolve_s3_url_style", "path"), ("s3_creation_preflight.verify_empty_prefix", None)):
            probe = patch("apps.storage.services.internal." + name, return_value=result)
            probe.start()
            self.addCleanup(probe.stop)

    def create(self, selection, request_id=None):
        return self.client.post(BASE + "drafts/", {"kind": "repository", "request_id": str(request_id or uuid.uuid4()),
                                                 "selection": selection}, format="json", secure=True)

    def draft(self, selection):
        response = self.create(selection)
        self.assertEqual(response.status_code, 200, response.data)
        return BASE + "drafts/" + response.json()["data"]["id"] + "/"

    def checklist(self, url):
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        return data["checklist"], {"version": data["checklist"]["version"], "confirmed": "create_repository",
                                  "confirmation_token": data["confirmation_token"]}

    def submit(self, url, payload):
        return self.client.post(url + "submit/", payload, format="json", secure=True)

    def test_help_numbering_options_and_rule_jumps(self):
        response = self.client.get(BASE + "help/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        flows = {flow["id"]: flow for topic in response.json()["data"]["topics"] for flow in topic["flows"]}
        self.assertEqual([flows[f"3.{i}"]["flow"] for i in range(1, 6)],
                         ["manage_backup_sources", "manage_backup_repositories", "manage_proxy_hosts",
                          "manage_backup_policy", "manage_file_filter"])
        self.assertEqual(response.json()["data"]["navigation_version"], 2)
        self.assertEqual(flows["3.2"]["actions"]["add"], {"availability": "confirmable", "operation": "add_repository"})
        self.assertEqual(flows["3.2"]["actions"]["find"]["candidate_kinds"], ["repository"])
        self.assertEqual(flows["3.3"]["actions"]["find"]["candidate_kinds"], ["proxy"])
        self.assertEqual(flows["3.3"]["actions"]["add"]["shortcut"], "1.3")
        self.assertEqual(flows["1.4"]["shared_rule_edits"], {"policy": "3.4", "filter": "3.5"})
        response = self.client.get(BASE + "repository-options/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(response.json()["data"]["repository_types"]), {"s3", "nas", "proxy_fs"})
        self.assertEqual(response.json()["data"]["local_disk_binding"], "proxy")
        self.assertIn("custom", [p["id"] for p in response.json()["data"]["s3_providers"]])
        options = response.json()["data"]
        self.assertEqual(options["standard_s3_input"], "private_catalog_region_and_credentials")
        huawei = next(provider for provider in options["s3_providers"] if provider["id"] == "huaweicloud")
        region = next(region for region in huawei["regions"] if region["id"] == "cn-north-1")
        self.assertEqual(region["display_name"], "CN North-Beijing1")
        self.assertTrue(region["region_group_en"])
        self.assertFalse(Repository.objects.exists())

    def test_automatic_s3_defaults_match_ui_formats_and_catalog_display_name(self):
        selection = {"repo_type": "s3", "s3_platform": "huaweicloud", "s3_region": "cn-north-9"}
        now = datetime(2026, 12, 11, 14, 53, 51, tzinfo=datetime_timezone.utc)
        with patch.object(wizard_repository.timezone, "localtime", return_value=now):
            response = self.create(selection)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(data["selection"]["s3_bucket_mode"], "new")
        self.assertEqual(data["selection"]["s3_bucket"], "hfl-20261211145351")
        self.assertEqual(data["selection"]["s3_prefix"], "hfl6L11145351/")
        self.assertEqual(data["selection"]["repository_name"], "Huawei Cloud (hfl-20261211145351)")
        url = BASE + "drafts/" + data["id"] + "/"
        plan, _ = self.checklist(url)
        self.assertEqual(plan["repository"]["config"]["s3_url_style"], "virtual_hosted")
        self.assertEqual(plan["repository"]["config"]["endpoint"], "obs.cn-north-9.myhuaweicloud.com")
        self.assertTrue(plan["creates_bucket"])
        self.assertFalse(Repository.objects.exists())
        self.assertFalse(Credential.objects.exists())

    def test_generated_names_are_stable_across_create_retry_and_region_revision(self):
        selection = {"repo_type": "s3", "s3_platform": "huaweicloud", "s3_region": "cn-north-9"}
        request_id = uuid.uuid4()
        response = self.create(selection, request_id)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        with patch.object(wizard_repository.timezone, "localtime", side_effect=AssertionError("must reuse draft")):
            retry = self.create(selection, request_id)
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.json()["data"], data)
        self.assertEqual(self.create({**selection, "s3_region": "cn-north-4"}, request_id).status_code, 409)
        url = BASE + "drafts/" + data["id"] + "/"
        _, payload = self.checklist(url)
        response = self.client.patch(url, {"version": 1, "selection": {**selection, "s3_region": "cn-north-4"}},
                                     format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        updated = response.json()["data"]["selection"]
        for field in ("repository_name", "s3_bucket", "s3_bucket_mode", "s3_prefix"):
            self.assertEqual(updated[field], data["selection"][field])
        self.assertEqual(self.submit(url, payload).status_code, 409)
        self.assertEqual(IntegrationWizardDraft.objects.count(), 1)

    def test_auto_generation_matches_ui_month_encoding_and_year_boundary(self):
        for month in range(1, 13):
            now = datetime(2030, month, 1)
            self.assertEqual(wizard_repository._s3_object_prefix(now), f"hfl0{'ABCDEFGHIJKL'[month - 1]}01000000/")
        now = datetime(2029, 12, 31, 23, 59, 59)
        self.assertEqual(wizard_repository._s3_bucket_name(now), "hfl-20291231235959")
        self.assertEqual(wizard_repository._s3_object_prefix(now), "hfl9L31235959/")
        self.assertEqual(wizard_repository._s3_object_prefix(datetime(2030, 1, 1)), "hfl0A01000000/")

    def test_custom_url_style_is_explicit_or_auto_without_a_provider_heuristic(self):
        for style in (None, "auto", "path", "virtual_hosted"):
            with self.subTest(style=style):
                selection = {**self.s3, "repository_name": "Style " + str(style)}
                if style is not None:
                    selection["s3_url_style"] = style
                url = self.draft(selection)
                plan, _ = self.checklist(url)
                self.assertEqual(plan["repository"]["config"]["s3_url_style"], style or "auto")
                self.assertEqual(plan["repository"]["config"]["prefix"], "backups/")

    def test_managed_url_style_uses_current_catalog_or_auto_when_absent(self):
        provider = {"config": {"enabled": True, "display_name": "Catalog Display Name", "regions": [{
            "id": "test-region", "external_endpoint": "external.example.test", "internal_endpoint": "internal.example.test",
            "use_tls": True}]}}
        selection = {"repo_type": "s3", "s3_platform": "huaweicloud", "s3_region": "test-region", "s3_bucket": "catalog-bucket"}
        with patch("apps.storage.repositories.serializers.get_effective_storage_provider", return_value=provider), \
             patch.object(wizard_repository, "get_effective_storage_provider", return_value=provider):
            url = self.draft(selection)
            plan, payload = self.checklist(url)
            self.assertEqual(plan["repository"]["name"], "Catalog Display Name (catalog-bucket)")
            self.assertEqual(plan["repository"]["config"]["s3_url_style"], "auto")
            provider["config"]["regions"][0]["s3_url_style"] = "path"
            payload["repository_credentials"] = self.s3_credentials
            self.assertEqual(self.submit(url, payload).status_code, 409)
            plan, _ = self.checklist(url)
            self.assertEqual(plan["repository"]["config"]["s3_url_style"], "path")
        self.assertFalse(Repository.objects.exists())

    def test_explicit_s3_values_and_blank_prefix_are_preserved(self):
        selection = {**self.s3, "s3_prefix": "", "s3_url_style": "path"}
        url = self.draft(selection)
        plan, _ = self.checklist(url)
        self.assertEqual(plan["repository"]["name"], selection["repository_name"])
        self.assertEqual(plan["repository"]["s3_bucket"], selection["s3_bucket"])
        self.assertEqual(plan["repository"]["s3_bucket_mode"], "existing")
        self.assertEqual(plan["repository"]["config"]["prefix"], "")

    def test_nas_and_local_disk_names_follow_their_ui_pages_without_prompting(self):
        nas = {key: value for key, value in self.nas.items() if key != "repository_name"}
        nas["nas_path"] = "/volume1/backup/"
        plan, _ = self.checklist(self.draft(nas))
        self.assertEqual(plan["repository"]["name"], "NFS(nas.example.test/backup)")
        disk = {key: value for key, value in self.disk.items() if key != "repository_name"}
        now = datetime(2026, 12, 11, 14, 53, 51, tzinfo=datetime_timezone.utc)
        with patch.object(wizard_repository.timezone, "localtime", return_value=now):
            url = self.draft(disk)
        plan, _ = self.checklist(url)
        self.assertEqual(plan["repository"]["name"], "Target proxy-repo-202612111453")
        response = self.client.patch(url, {"version": 1, "selection": {**disk, "repository_path": "/srv/new"}},
                                     format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["selection"]["repository_name"], "Target proxy-repo-202612111453")
        self.assertFalse(Repository.objects.exists())

    def test_s3_checklist_is_non_secret_and_preparation_never_writes_resources(self):
        url = self.draft(self.s3)
        plan, _ = self.checklist(url)
        self.assertEqual(plan["repository"]["config"]["prefix"], "backups/")
        self.assertEqual(plan["authentication"], "s3_private_credentials")
        self.assertFalse(plan["creates_bucket"])
        self.assertFalse(plan["overwrites_existing_data"])
        self.assertFalse(plan["starts_backup"])
        self.assertNotIn("credential_payload", plan["repository"])
        self.assertNotIn("private-input", str(plan))
        self.assertFalse(Repository.objects.exists())
        self.assertFalse(Credential.objects.exists())
        self.assertFalse(RepositoryTask.objects.exists())

    def test_s3_create_uses_normal_async_service_encrypted_credentials_and_idempotent_receipt(self):
        url = self.draft(self.s3)
        _, payload = self.checklist(url)
        payload["repository_credentials"] = {**self.s3_credentials, "session_token": "fixture-sts"}
        response = self.submit(url, payload)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        row = Repository.objects.get(pk=data["repository_id"])
        self.assertEqual(row.repo_type, "s3")
        self.assertEqual(row.status, "creating")
        self.assertEqual(data["state"], "repository_created")
        self.assertFalse(data["starts_backup"])
        self.assertEqual(RepositoryTask.objects.filter(repository=row).count(), 1)
        self.assertTrue(RepositoryLocationClaim.objects.filter(repository=row).exists())
        self.assertNotIn("secret_access_key", row.config)
        credential = Credential.objects.get(pk=row.credential_id)
        self.assertEqual(credential.get_secret_payload()["secret_access_key"], "fixture-secret")
        self.assertEqual(credential.get_secret_payload()["session_token"], "fixture-sts")
        self.assertNotIn("fixture-sts", str(data))
        self.assertNotIn("fixture-secret", str(credential.secret_cipher))
        self.assertFalse(BackupConfig.objects.exists())
        # Retrying after a lost response requires no new credentials and makes no second write.
        payload.pop("repository_credentials")
        retry = self.submit(url, payload)
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.json()["data"]["repository_id"], row.pk)
        self.assertEqual(Repository.objects.count(), 1)
        self.assertEqual(Credential.objects.count(), 1)
        shown = self.client.get(url, secure=True)
        self.assertEqual(shown.json()["data"]["execution"]["status"], "creating")
        for content in (response.data, shown.data, IntegrationWizardDraft.objects.get().selection,
                        IntegrationWizardDraft.objects.get().execution_receipt):
            self.assertNotIn("fixture-secret", str(content))

    def test_target_nas_and_disk_create_with_proxy_without_creating_sources_or_backups(self):
        for choice in (self.nas, self.disk, {**self.nas, "repository_name": "SMB destination", "nas_protocol": "smb", "nas_path": "backups"}):
            with self.subTest(kind=choice["repo_type"], protocol=choice.get("nas_protocol")):
                url = self.draft(choice)
                plan, payload = self.checklist(url)
                self.assertEqual(plan["proxy"]["id"], self.proxy.pk)
                if choice.get("nas_protocol") == "smb":
                    payload["repository_credentials"] = {"smb_username": "fixture-user", "smb_password": "fixture-password"}
                response = self.submit(url, payload)
                self.assertEqual(response.status_code, 200, response.data)
                row = Repository.objects.get(pk=response.json()["data"]["repository_id"])
                self.assertEqual(row.bind_node_id, self.proxy.pk)
                self.assertEqual(row.status, "creating")
                if row.repo_type == "proxy_fs":
                    self.assertEqual(row.config["proxy_node_base_dir"], "/srv/backups")
                    self.assertTrue(row.config["proxy_node_dir"].startswith("/srv/backups/hfl-repo-"))
        self.assertFalse(BackupConfig.objects.exists())
        self.assertEqual(Node.objects.count(), 1)

    def test_private_credentials_are_required_and_type_specific(self):
        for choice, invalid in ((self.s3, {}), (self.s3, {"smb_username": "user", "smb_password": "secret"}),
                                (self.nas, self.s3_credentials), (self.disk, self.s3_credentials)):
            url = self.draft(choice)
            _, payload = self.checklist(url)
            payload["repository_credentials"] = invalid
            response = self.submit(url, payload)
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Repository.objects.exists())
        self.assertFalse(Credential.objects.exists())

    def test_secrets_unknown_fields_cross_type_fields_and_noncanonical_locations_rejected(self):
        for extra in ({"credential_payload": self.s3_credentials}, {"repository_credentials": self.s3_credentials},
                      {"secret_access_key": "never-save"}, {"repository_path": "/disk"},
                      {"s3_endpoint": "https://user:secret@s3.example.test/path"},
                      {"s3_prefix": "../escape"}, {"repository_name": "bad\nname"}):
            response = self.create({**self.s3, **extra})
            self.assertEqual(response.status_code, 400, response.data)
        for path in ("/", "/srv/../etc", "relative/path", "C:\\backups"):
            response = self.create({**self.disk, "repository_path": path})
            if response.status_code == 200:
                response = self.client.get(BASE + "drafts/" + response.json()["data"]["id"] + "/checklist/", secure=True)
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Repository.objects.exists())

    def test_missing_information_duplicate_names_and_invalid_proxy_are_not_guessed(self):
        for choice in ({"repo_type": "s3"},
                       {**self.s3, "s3_bucket_mode": "existing", "s3_bucket": None},
                       {**self.nas, "proxy_id": None}):
            choice = {k: v for k, v in choice.items() if v is not None}
            url = self.draft(choice)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)
        agent = Node.objects.create(organization=self.org, name="Not a proxy", role=Node.Role.AGENT)
        self.assertEqual(self.create({**self.disk, "proxy_id": agent.pk}).status_code, 404)
        foreign = Organization.objects.create(key="foreign-repository", name="Foreign")
        other = Node.objects.create(organization=foreign, name="Foreign proxy", role=Node.Role.PROXY)
        self.assertEqual(self.create({**self.disk, "proxy_id": other.pk}).status_code, 404)
        url = self.draft(self.s3)
        Repository.objects.create(organization_id=self.org.pk, name=self.s3["repository_name"], repo_type="s3")
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)

    def test_invalid_confirmation_revision_and_changed_proxy_prevent_writes(self):
        url = self.draft(self.disk)
        _, payload = self.checklist(url)
        self.assertEqual(self.submit(url, {**payload, "confirmation_token": "bad"}).status_code, 409)
        self.proxy.name = "Changed proxy"
        self.proxy.save(update_fields=["name"])
        self.assertEqual(self.submit(url, payload).status_code, 409)
        _, payload = self.checklist(url)
        revised = self.client.patch(url, {"version": 1, "selection": {**self.disk, "repository_path": "/srv/new"}},
                                    format="json", secure=True)
        self.assertEqual(revised.status_code, 200, revised.data)
        self.assertEqual(self.submit(url, payload).status_code, 409)
        self.assertFalse(Repository.objects.exists())

    def test_reauthorization_visibility_and_offline_proxy_are_checked_again(self):
        url = self.draft(self.disk)
        _, payload = self.checklist(url)
        with patch.object(wizard_repository, "can", return_value=False):
            self.assertEqual(self.submit(url, payload).status_code, 403)
            self.assertEqual(self.client.get(BASE + "repository-options/", secure=True).status_code, 403)
            self.assertEqual(self.create(self.s3).status_code, 403)
        self.proxy.availability = Node.Availability.OFFLINE
        self.proxy.save(update_fields=["availability"])
        self.assertEqual(self.submit(url, payload).status_code, 409)
        self.assertFalse(Repository.objects.exists())

    def test_cancelled_draft_and_request_id_reuse(self):
        request_id = uuid.uuid4()
        response = self.create(self.disk, request_id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.create(self.disk, request_id).json()["data"]["id"], response.json()["data"]["id"])
        self.assertEqual(self.create(self.s3, request_id).status_code, 409)
        url = BASE + "drafts/" + response.json()["data"]["id"] + "/"
        _, payload = self.checklist(url)
        self.assertEqual(self.client.delete(url, secure=True).status_code, 204)
        self.assertEqual(self.submit(url, payload).status_code, 409)
        self.assertFalse(Repository.objects.exists())

    def test_domain_failure_rolls_back_credentials_repository_and_receipt(self):
        url = self.draft(self.disk)
        _, payload = self.checklist(url)
        with patch("apps.storage.services.interface.reserve_repository_location", side_effect=ValidationError("Location conflict")):
            response = self.submit(url, payload)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Repository.objects.exists())
        self.assertFalse(Credential.objects.exists())
        self.assertFalse(IntegrationWizardDraft.objects.get().execution_receipt)

    def test_type_permissions_filter_help_options_and_block_submission(self):
        original = wizard_repository.type_allowed
        with patch.object(wizard_repository, "type_allowed", side_effect=lambda request, kind: kind == "s3" and original(request, kind)):
            options = self.client.get(BASE + "repository-options/", secure=True).json()["data"]
            self.assertEqual(options["repository_types"], ["s3"])
            self.assertEqual(self.create(self.disk).status_code, 403)
            self.assertEqual(self.create(self.s3).status_code, 200)

    def test_new_bucket_creation_occurs_only_on_confirmed_submission(self):
        with patch("apps.storage.services.internal.s3_creation_preflight.ensure_s3_bucket_absent") as absent, \
             patch("apps.storage.services.internal.s3_creation_preflight.create_s3_bucket", return_value=True) as create_bucket:
            url = self.draft({**self.s3, "s3_bucket_mode": "new"})
            plan, payload = self.checklist(url)
            self.assertTrue(plan["creates_bucket"])
            self.assertIn("preflight", plan["connection_check"])
            absent.assert_not_called()
            create_bucket.assert_not_called()
            payload["repository_credentials"] = self.s3_credentials
            response = self.submit(url, payload)
            self.assertEqual(response.status_code, 200, response.data)
            absent.assert_called_once()
            create_bucket.assert_called_once()
            self.assertEqual(Repository.objects.get().s3_bucket_mode, "new")

    def test_catalog_endpoint_changes_invalidate_reviewed_checklist(self):
        provider = {"config": {"enabled": True, "regions": [{"id": "test-region",
                    "external_endpoint": "external.example.test", "internal_endpoint": "internal.example.test",
                    "use_tls": True, "s3_url_style": "virtual_hosted"}]}}
        choice = {key: value for key, value in self.s3.items() if key not in ("s3_endpoint", "use_tls")}
        choice["s3_platform"] = "aws"
        with patch("apps.storage.repositories.serializers.get_effective_storage_provider", return_value=provider):
            url = self.draft(choice)
            plan, payload = self.checklist(url)
            self.assertEqual(plan["repository"]["config"]["endpoint"], "external.example.test")
            self.assertTrue(plan["repository"]["config"]["use_tls"])
            provider["config"]["regions"][0]["external_endpoint"] = "changed.example.test"
            payload["repository_credentials"] = self.s3_credentials
            response = self.submit(url, payload)
            self.assertEqual(response.status_code, 409, response.data)
        self.assertFalse(Repository.objects.exists())

    def test_revoking_selected_type_cannot_be_bypassed_by_permission_for_another_type(self):
        url = self.draft(self.s3)
        _, payload = self.checklist(url)
        payload["repository_credentials"] = self.s3_credentials
        original = wizard_repository.type_allowed
        with patch.object(wizard_repository, "type_allowed", side_effect=lambda request, kind: kind != "s3" and original(request, kind)):
            response = self.submit(url, payload)
            self.assertEqual(response.status_code, 403, response.data)
        self.assertFalse(Repository.objects.exists())

    def test_type_authorization_uses_specific_permission_and_product_capability(self):
        with patch("apps.agent_integration.services.wizard_host.can_manage", return_value=True) as allowed:
            self.client.get(BASE + "repository-options/", secure=True)
        requested = {(call.args[1], call.args[2]) for call in allowed.call_args_list}
        self.assertEqual(requested, {("protection.object_storage_repositories.manage", "object_storage"),
                                    ("protection.target_nas_repositories.manage", "target_nas"),
                                    ("protection.local_disk_repositories.manage", "local_disks")})

    def test_drafts_and_tokens_are_key_owned_and_https_only(self):
        url = self.draft(self.disk)
        _, payload = self.checklist(url)
        response = self.client.post(url + "submit/", payload, format="json", secure=False)
        self.assertEqual(response.status_code, 403)
        value = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Other key",
                                          key_digest=hashlib.sha256(value.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + value)
        self.assertEqual(self.client.get(url, secure=True).status_code, 404)
        self.assertEqual(self.submit(url, payload).status_code, 404)
        self.assertFalse(Repository.objects.exists())

    def test_receipt_reports_initialization_failure_and_audit_never_contains_credentials(self):
        url = self.draft(self.s3)
        _, payload = self.checklist(url)
        payload["repository_credentials"] = self.s3_credentials
        response = self.submit(url, payload)
        self.assertEqual(response.status_code, 200, response.data)
        row = Repository.objects.get()
        row.status = Repository.Status.CREATE_FAILED
        row.save(update_fields=["status"])
        data = self.client.get(url, secure=True).json()["data"]["execution"]
        self.assertEqual(data["status"], "create_failed")
        event = AuditLog.objects.filter(action="agent_integration.wizard_operation_submitted").latest("id")
        self.assertEqual(event.metadata["repository_id"], row.pk)
        self.assertNotIn("fixture-secret", str(list(AuditLog.objects.values())))
        self.assertEqual(RepositoryTask.objects.count(), 1)
