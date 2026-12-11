"""Per-source configuration edits, separately confirmed backup continuation, and routing."""
import hashlib
import secrets
import uuid
from unittest.mock import patch

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationWizardDraft
from apps.iam.models import Organization
from apps.protection.models import BackupConfig, BackupPolicy, FileFilterRule
from apps.protection.services.interface import normalize_schedule
from apps.task.models import Task

BASE = "/api/v1/agent-integration/wizard/"
ADAPTER = "apps.agent_integration.services.wizard_backup_paths."
START = "apps.agent_integration.services.wizard_backup.start_backup_tasks"


class BackupSettingsTests(APITestCase):
    def setUp(self):
        from apps.agent_integration.tests.test_configured_source_backup import ConfiguredSourceBackupTests
        ConfiguredSourceBackupTests.setUp(self)
        self.old_policy = self.policy("Old policy")
        self.new_policy = self.policy("New policy")
        self.old_filter = FileFilterRule.objects.create(organization_id=self.org.pk, name="Old filter", ignore_patterns="*.old")
        self.new_filter = FileFilterRule.objects.create(organization_id=self.org.pk, name="New filter", ignore_patterns="*.tmp")
        self.config.backup_policy_id = self.old_policy.pk
        self.config.file_filter_rule_id = self.old_filter.pk
        self.config.save()

    def policy(self, name, scheduled=False):
        return BackupPolicy.objects.create(organization_id=self.org.pk, name=name,
            schedule=normalize_schedule({"enabled": scheduled, "mode": "daily", "time": "23:00", "timezone": "Asia/Shanghai"}))

    def draft(self, kind="backup_settings", **selection):
        from apps.agent_integration.tests.test_configured_source_backup import ConfiguredSourceBackupTests
        return ConfiguredSourceBackupTests.draft(self, kind, **selection)

    def confirmation(self, url):
        from apps.agent_integration.tests.test_configured_source_backup import ConfiguredSourceBackupTests
        return ConfiguredSourceBackupTests.confirmation(self, url)

    def submit(self, url, confirmation):
        return self.client.post(url + "submit/", confirmation, format="json", secure=True)

    def probe(self, **kwargs):
        return {"exists": True, "path": kwargs["path"], "path_type": "directory", "node_id": self.agent.pk, "selectable": True}

    def test_menu_keeps_creation_and_advertises_edit_permissions_separately(self):
        flows = {row["id"]: row for topic in self.client.get(BASE + "help/", secure=True).json()["data"]["topics"]
                 for row in topic["flows"]}
        self.assertEqual(flows["1.1"]["scope"], "all_configured_paths")
        self.assertTrue(flows["1.1"]["configuration_changes_optional"])
        flow = flows["1.4"]
        self.assertEqual(flow["create"], "confirmable")
        self.assertEqual(flow["edit"], "confirmable")
        self.assertEqual(flow["edit_kind"], "backup_settings")
        self.assertEqual(flow["shared_rule_edits"], {"policy": "3.4", "filter": "3.5"})
        with patch("apps.agent_integration.services.wizard_configuration.can_configure", return_value=False):
            flow = self.client.get(BASE + "help/", secure=True).json()["data"]["topics"][0]["flows"][3]
            self.assertEqual(flow["create"], "permission_denied")
            self.assertEqual(flow["edit"], "confirmable")

    def test_authoritative_read_routes_create_or_edit_and_never_treats_hidden_config_as_absent(self):
        source_url = BASE + f"configuration-sources/{self.agent.pk}/"
        response = self.client.get(source_url, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["mode"], "edit")
        self.assertEqual(response.json()["data"]["directories"][0]["path"], "/data")
        self.assertEqual(response["Cache-Control"], "no-store")
        data = self.client.get(BASE + f"configuration-sources/{self.target.pk}/", secure=True).json()["data"]
        self.assertEqual(data["mode"], "create")
        self.assertIsNone(data["backup_config"])
        with patch("apps.agent_integration.services.wizard_backup.describe", side_effect=NotFound("Hidden")):
            response = self.client.get(source_url, secure=True)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('"mode": "create"', response.content.decode())

    def test_rule_association_changes_only_one_config_preserve_directories_and_shared_definitions(self):
        other = BackupConfig.objects.create(organization_id=self.org.pk, name="Another source configuration", source_type="agent",
                    source_ref_id=self.target.pk, repository_id=self.repository.pk,
                    backup_policy_id=self.old_policy.pk, file_filter_rule_id=self.old_filter.pk)
        rules_before = list(BackupPolicy.objects.values()) + list(FileFilterRule.objects.values())
        rows_before = list(self.config.directories.values())
        task_count = Task.objects.count()
        url = self.draft(policy_id=self.new_policy.pk, filter_id=self.new_filter.pk)
        with patch(ADAPTER + "get_backup_source_path_info") as probe, patch(START) as run:
            plan, confirmation = self.confirmation(url)
            self.assertEqual(plan["before_settings"]["policy"]["id"], self.old_policy.pk)
            self.assertEqual(plan["after_settings"]["filter"]["id"], self.new_filter.pk)
            self.assertEqual(plan["affected_configurations"], [{"id": self.config.pk, "name": self.config.name}])
            self.assertFalse(plan["shared_rules_changed"])
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.json()["data"]["state"], "configuration_updated")
            self.assertFalse(response.json()["data"]["starts_backup"])
            self.assertEqual(self.submit(url, confirmation).json()["data"], response.json()["data"])
            probe.assert_not_called()
            run.assert_not_called()
        self.config.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.config.backup_policy_id, self.config.file_filter_rule_id), (self.new_policy.pk, self.new_filter.pk))
        self.assertEqual((other.backup_policy_id, other.file_filter_rule_id), (self.old_policy.pk, self.old_filter.pk))
        self.assertEqual(list(self.config.directories.values()), rows_before)
        self.assertEqual(list(BackupPolicy.objects.values()) + list(FileFilterRule.objects.values()), rules_before)
        self.assertEqual(Task.objects.count(), task_count)

    def test_omitted_fields_are_preserved_and_detach_requires_explicit_clear(self):
        url = self.draft(policy_id=self.new_policy.pk)
        _, confirmation = self.confirmation(url)
        self.assertEqual(self.submit(url, confirmation).status_code, 200)
        self.config.refresh_from_db()
        self.assertEqual(self.config.file_filter_rule_id, self.old_filter.pk)
        url = self.draft(clear_policy=True, clear_filter=True)
        plan, confirmation = self.confirmation(url)
        self.assertIsNone(plan["after_settings"]["policy"])
        self.assertFalse(plan["scheduled_backup_enabled"])
        self.assertEqual(self.submit(url, confirmation).status_code, 200)
        self.config.refresh_from_db()
        self.assertIsNone(self.config.backup_policy_id)
        self.assertIsNone(self.config.file_filter_rule_id)

    def test_combined_path_and_rules_are_atomic_when_probe_fails(self):
        url = self.draft(add_paths=["/business"], policy_id=self.new_policy.pk)
        _, confirmation = self.confirmation(url)
        with patch(ADAPTER + "get_backup_source_path_info", return_value={"exists": False}) as probe:
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 409)
        probe.assert_called_once()
        self.config.refresh_from_db()
        self.assertEqual(self.config.backup_policy_id, self.old_policy.pk)
        self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])
        self.assertFalse(IntegrationWizardDraft.objects.get(pk=url.split("/")[-2]).execution_receipt)

    def test_continue_intent_never_runs_and_old_backup_confirmation_cannot_be_reused(self):
        old_run = self.draft("backup", run_now=True)
        _, old_confirmation = self.confirmation(old_run)
        url = self.draft(add_paths=["/business"], filter_id=self.new_filter.pk, continue_backup=True)
        with patch(ADAPTER + "get_backup_source_path_info", side_effect=self.probe), patch(START) as run:
            plan, confirmation = self.confirmation(url)
            self.assertTrue(plan["continue_backup"])
            self.assertTrue(plan["continuation_requires_new_confirmation"])
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            data = response.json()["data"]
            self.assertEqual(data["continuation"], {"flow": "1.1", "source_id": self.agent.pk,
                                                   "requires_new_checklist": True, "requires_confirmation": True})
            self.assertEqual(self.submit(old_run, old_confirmation).status_code, 409)
            run.assert_not_called()
            new_run = self.draft("backup", run_now=True)
            run_plan, run_confirmation = self.confirmation(new_run)
            self.assertEqual(run_plan["directories"], ["/data", "/business"])
            self.assertEqual(run_plan["filter"]["id"], self.new_filter.pk)
            self.assertEqual(self.submit(new_run, confirmation).status_code, 409)
            run.assert_not_called()
            run.return_value = {"results": [{"task_id": 7, "task_uuid": str(uuid.uuid4()), "status": "created"}]}
            self.assertEqual(self.submit(new_run, run_confirmation).status_code, 200)
            run.assert_called_once()

    def test_changed_config_rule_or_continuation_invalidates_confirmation_before_probing(self):
        for changed in ("rule", "config", "intent"):
            with self.subTest(changed=changed):
                url = self.draft(add_paths=["/business"], policy_id=self.new_policy.pk)
                _, confirmation = self.confirmation(url)
                if changed == "rule":
                    self.new_policy.name += " changed"
                    self.new_policy.save()
                elif changed == "config":
                    self.config.name += " changed"
                    self.config.save()
                else:
                    draft = IntegrationWizardDraft.objects.get(pk=url.split("/")[-2])
                    draft.selection["continue_backup"] = True
                    draft.save()
                with patch(ADAPTER + "get_backup_source_path_info") as probe:
                    self.assertEqual(self.submit(url, confirmation).status_code, 409)
                    probe.assert_not_called()

    def test_effective_scheduled_policy_is_authorized_even_for_filter_only_edit(self):
        self.old_policy.schedule = normalize_schedule({"enabled": True, "mode": "daily", "time": "23:00", "timezone": "Asia/Shanghai"})
        self.old_policy.save()
        url = self.draft(filter_id=self.new_filter.pk)
        with patch(ADAPTER + "assert_scheduled_config_write", side_effect=PermissionDenied("No run access")) as check:
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
            payload = check.call_args.args[1]
            self.assertEqual(payload["backup_policy_id"], self.old_policy.pk)
            self.assertEqual(payload["directories"], [{"path": "/data"}])
        self.config.refresh_from_db()
        self.assertEqual(self.config.file_filter_rule_id, self.old_filter.pk)

    def test_permission_loss_active_work_and_wrong_confirmation_do_not_write(self):
        url = self.draft(policy_id=self.new_policy.pk)
        _, confirmation = self.confirmation(url)
        self.assertEqual(self.submit(url, {**confirmation, "confirmed": "update_backup_directories"}).status_code, 409)
        with patch(ADAPTER + "can", return_value=False):
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
        with patch(ADAPTER + "_assert_idle", side_effect=DjangoValidationError("Active backup")):
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
        self.config.refresh_from_db()
        self.assertEqual(self.config.backup_policy_id, self.old_policy.pk)

    def test_inactive_cross_org_conflicting_and_noop_choices_are_rejected(self):
        other = Organization.objects.create(name="Other settings org", key="other-settings-org")
        other_filter = FileFilterRule.objects.create(organization_id=other.pk, name="Hidden filter")
        response = self.client.post(BASE + "drafts/", {"kind": "backup_settings", "request_id": str(uuid.uuid4()),
                                    "selection": {"source_id": self.agent.pk, "filter_id": other_filter.pk}}, format="json", secure=True)
        self.assertEqual(response.status_code, 404)
        for selection in ({"policy_id": self.old_policy.pk}, {"continue_backup": True},
                          {"policy_id": self.new_policy.pk, "clear_policy": True}):
            url = self.draft(**selection)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)
        self.new_filter.is_active = False
        self.new_filter.save()
        url = self.draft(filter_id=self.new_filter.pk)
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)

    def test_write_scope_forbids_repository_shared_rule_and_run_now_inputs(self):
        for selection in ({"repository_id": self.repository.pk}, {"run_now": True}, {"ignore_patterns": "*"},
                          {"rule_id": self.new_policy.pk}, {"policy_id": None}):
            response = self.client.post(BASE + "drafts/", {"kind": "backup_settings", "request_id": str(uuid.uuid4()),
                                        "selection": {"source_id": self.agent.pk, **selection}}, format="json", secure=True)
            self.assertEqual(response.status_code, 400)
        # The legacy paths-only operation cannot gain settings powers.
        response = self.client.post(BASE + "drafts/", {"kind": "backup_paths", "request_id": str(uuid.uuid4()),
                                    "selection": {"source_id": self.agent.pk, "policy_id": self.new_policy.pk}}, format="json", secure=True)
        self.assertEqual(response.status_code, 400)

    def test_owner_and_https_are_enforced_for_settings_and_read_receipts(self):
        url = self.draft(policy_id=self.new_policy.pk)
        self.assertEqual(self.client.get(url).status_code, 403)
        value = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Other settings key",
                                         key_digest=hashlib.sha256(value.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + value)
        self.assertEqual(self.client.get(url, secure=True).status_code, 404)

    def enterprise_owner(self):
        from common.extension_spi import get_authz_provider, restore_providers_for_tests
        restore_providers_for_tests(self.original_providers)
        if get_authz_provider() is None:
            self.skipTest("Requires the Enterprise permission provider")
        from apps.membership.models import MemberRole, ResourceOwner
        MemberRole.objects.update_or_create(user=self.user, organization=self.org,
                                           defaults={"role": "owner", "resource_scope": "organization"})
        for kind, row in (("node", self.agent), ("repository", self.repository), ("backup_config", self.config),
                          ("backup_policy", self.old_policy), ("backup_policy", self.new_policy),
                          ("file_filter_rule", self.old_filter), ("file_filter_rule", self.new_filter)):
            ResourceOwner.objects.get_or_create(organization=self.org, resource_type=kind, resource_id=row.pk,
                                               defaults={"owner": self.user})

    def test_real_enterprise_permission_loss_blocks_edit_before_probe_and_continuation(self):
        self.enterprise_owner()
        from apps.agent_integration.tests.permission_helpers import make_reader
        url = self.draft(policy_id=self.new_policy.pk, continue_backup=True)
        _, confirmation = self.confirmation(url)
        make_reader(self.user, self.org)
        with patch(ADAPTER + "get_backup_source_path_info") as probe, patch(START) as run:
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
            probe.assert_not_called()
            run.assert_not_called()
        self.config.refresh_from_db()
        self.assertEqual(self.config.backup_policy_id, self.old_policy.pk)

    def test_real_enterprise_config_manager_can_edit_but_cannot_change_scheduled_scope_without_run(self):
        self.enterprise_owner()
        from apps.membership.models import CustomOrganizationRole, MemberRole
        role = CustomOrganizationRole.objects.create(organization=self.org, key="settings-manager-without-run",
                    name="Settings manager without execution", permissions=[
                        "protection.backup_configurations.manage", "protection.backup_configurations.view",
                        "protection.backup_policies.view", "protection.file_filters.view", "protection.source_hosts.view",
                        "protection.object_storage_repositories.view"])
        MemberRole.objects.filter(user=self.user, organization=self.org).update(role=role.key, resource_scope="organization")
        self.old_policy.schedule = normalize_schedule({"enabled": True, "mode": "daily", "time": "23:00", "timezone": "Asia/Shanghai"})
        self.old_policy.save()
        url = self.draft(filter_id=self.new_filter.pk)
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        self.old_policy.schedule = normalize_schedule({"enabled": False, "mode": "daily", "time": "23:00", "timezone": "Asia/Shanghai"})
        self.old_policy.save()
        _, confirmation = self.confirmation(url)
        self.assertEqual(self.submit(url, confirmation).status_code, 200)
        self.config.refresh_from_db()
        self.assertEqual(self.config.file_filter_rule_id, self.new_filter.pk)

    def test_changed_selected_rule_during_probe_prevents_all_settings_from_being_saved(self):
        url = self.draft(add_paths=["/business"], policy_id=self.new_policy.pk, continue_backup=True)
        _, confirmation = self.confirmation(url)
        def changed_rule(**kwargs):
            self.new_policy.is_active = False
            self.new_policy.save()
            return self.probe(**kwargs)
        with patch(ADAPTER + "get_backup_source_path_info", side_effect=changed_rule), patch(START) as run:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            run.assert_not_called()
        self.config.refresh_from_db()
        self.assertEqual(self.config.backup_policy_id, self.old_policy.pk)
        self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])

    def test_real_enterprise_permission_loss_during_probe_is_rechecked_before_save(self):
        self.enterprise_owner()
        from apps.agent_integration.tests.permission_helpers import make_reader
        url = self.draft(add_paths=["/business"], filter_id=self.new_filter.pk, continue_backup=True)
        _, confirmation = self.confirmation(url)
        def lose_permission(**kwargs):
            make_reader(self.user, self.org)
            return self.probe(**kwargs)
        with patch(ADAPTER + "get_backup_source_path_info", side_effect=lose_permission), patch(START) as run:
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
            run.assert_not_called()
        self.config.refresh_from_db()
        self.assertEqual(self.config.file_filter_rule_id, self.old_filter.pk)
        self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])
