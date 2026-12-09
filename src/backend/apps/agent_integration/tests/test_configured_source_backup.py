"""Configured-source execution and separately confirmed path edits, in a test DB."""
import uuid
from unittest.mock import patch

from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APITestCase, APITransactionTestCase

from apps.agent_integration.models import IntegrationWizardDraft
from apps.node.models import Node
from apps.protection.models import BackupConfigDirectory, BackupSourceSnapshot
from apps.restore.models import RestorePlan
from apps.source.services.internal.backup_source_directory import BackupSourceDirectoryTimeout

BASE = "/api/v1/agent-integration/wizard/"
START = "apps.agent_integration.services.wizard_backup.start_backup_tasks"
BROWSE = "apps.agent_integration.services.wizard_paths.list_backup_source_directories"
PROBE = "apps.agent_integration.services.wizard_backup_paths.get_backup_source_path_info"


class ConfiguredSourceBackupTests(APITestCase):
    def setUp(self):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        ExtendedWizardTests.setUp(self)

    def draft(self, kind="backup", **selection):
        response = self.client.post(BASE + "drafts/", {"kind": kind, "request_id": str(uuid.uuid4()),
                                    "selection": {"source_id": self.agent.pk, **selection}}, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        return BASE + "drafts/" + response.json()["data"]["id"] + "/"

    def confirmation(self, url):
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        return data["checklist"], {"version": data["checklist"]["version"],
                                 "confirmed": data["checklist"]["operation"], "confirmation_token": data["confirmation_token"]}

    def submit(self, url, confirmation):
        return self.client.post(url + "submit/", confirmation, format="json", secure=True)

    def inventory(self, *queries):
        return self.client.post(BASE + "path-inventory/", {"queries": list(queries)}, format="json", secure=True)

    def test_configured_source_candidates_exclude_unconfigured_sources(self):
        response = self.client.get(BASE + "candidates/", {"kind": "configured_source"}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.json()["data"]["items"]
        self.assertEqual([row["id"] for row in rows], [self.agent.pk])
        self.assertEqual(rows[0]["backup_config_id"], self.config.pk)
        self.assertEqual(self.client.get(BASE + "candidates/", {"kind": "configured_source", "source_id": self.target.pk},
                                       secure=True).json()["data"]["items"], [])

    def test_read_current_configuration_and_all_windows_paths_without_starting_backup(self):
        self.config_dir.path = r"E:\hfl-bk"
        self.config_dir.save()
        extra = BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config,
                                                     path=r"E:\veeam_license", path_type="directory", sort_order=1)
        with patch(START) as run:
            response = self.client.get(BASE + f"backup-sources/{self.agent.pk}/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]
        self.assertEqual([row["path"] for row in result["directories"]], [r"E:\hfl-bk", extra.path])
        self.assertEqual(result["scope"], "all_configured_paths")
        self.assertFalse(result["starts_backup"])
        self.assertNotIn("config", result["repository"])
        run.assert_not_called()

    def test_run_all_configured_paths_without_requiring_a_path(self):
        extra = BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config,
                                                      path="/business", path_type="directory", sort_order=1)
        url = self.draft(run_now=True)
        with patch(START, return_value={"results": [{"task_id": 99, "task_uuid": str(uuid.uuid4()), "status": "created"}]}) as run:
            plan, confirmation = self.confirmation(url)
            self.assertEqual(plan["directories"], ["/data", extra.path])
            self.assertEqual(plan["scope"], "all_configured_paths")
            self.assertFalse(plan["configuration_changes"])
            run.assert_not_called()
            self.assertEqual(self.submit(url, {**confirmation, "confirmation_token": "bad"}).status_code, 409)
            run.assert_not_called()
            result = self.submit(url, confirmation)
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual(self.submit(url, confirmation).json()["data"], result.json()["data"])
            run.assert_called_once_with(organization_id=self.org.pk, backup_config_ids=[self.config.pk],
                requested_by_id=self.user.pk, trigger_type="manual", idempotency_key=f"wizard:{url.split('/')[-2]}:1")
        self.assertEqual(list(self.config.directories.order_by("sort_order", "pk").values_list("path", flat=True)), ["/data", "/business"])

    def test_existing_non_s3_repository_uses_normal_backup_admission_instead_of_a_plugin_type_filter(self):
        from apps.storage.repositories.models import Repository
        self.repository.repo_type = Repository.Type.NAS
        self.repository.save()
        url = self.draft(run_now=True)
        plan, confirmation = self.confirmation(url)
        self.assertEqual(plan["repository"]["type"], Repository.Type.NAS)
        with patch(START, return_value={"results": [{"task_id": 99, "task_uuid": str(uuid.uuid4()), "status": "created"}]}) as run:
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(run.call_args.kwargs["backup_config_ids"], [self.config.pk])

    def test_legacy_single_path_intent_is_not_silently_widened(self):
        BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config, path="/business")
        url = self.draft(run_now=True, source_path="/data")
        with patch(START) as run:
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
            run.assert_not_called()

    def test_path_change_after_review_invalidates_a_whole_source_run(self):
        url = self.draft(run_now=True)
        _, confirmation = self.confirmation(url)
        BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config, path="/new-scope")
        with patch(START) as run:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            run.assert_not_called()

    def test_offline_source_still_has_readable_configuration_but_cannot_run(self):
        self.agent.availability = Node.Availability.OFFLINE
        self.agent.save()
        self.assertEqual(self.client.get(BASE + f"backup-sources/{self.agent.pk}/", secure=True).status_code, 200)
        url = self.draft(run_now=True)
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
        with patch(BROWSE) as browse:
            result = self.inventory({"source_id": self.agent.pk}).json()["data"]
            self.assertEqual(result["results"][0]["code"], "SOURCE_NOT_ONLINE")
            browse.assert_not_called()

    def test_batched_directory_metadata_is_bounded_and_never_returns_files_or_raw_payloads(self):
        response_data = {"path": "/", "entries": [
            {"label": "Business data", "path": "/business", "is_dir": True, "size": 0, "mod_time": "2026-12-08", "raw_secret": "must-not-leak"},
            {"label": ".env", "path": "/business/.env", "is_dir": False, "content": "must-not-leak"},
            {"label": "System", "path": "/system", "is_dir": True, "protected": True},
        ], "has_more": True, "next_cursor": "page-two", "cached": True}
        with patch(BROWSE, return_value=response_data) as browse:
            response = self.inventory({"source_id": self.agent.pk, "path": "/", "limit": 100},
                                      {"source_id": self.agent.pk, "path": "/business", "limit": 100})
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]
        self.assertTrue(result["read_only"])
        self.assertFalse(result["file_contents_read"])
        self.assertFalse(result["configuration_changed"])
        self.assertEqual(browse.call_count, 2)
        for call in browse.call_args_list:
            self.assertFalse(call.kwargs["include_files"])
            self.assertEqual(call.kwargs["source_id"], f"agent:{self.agent.pk}")
        first = result["results"][0]
        self.assertEqual(len(first["entries"]), 2)
        self.assertFalse(first["entries"][1]["selectable"])
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_cursor"], "page-two")
        self.assertEqual(first["observation"], "recent_recorded_inventory")
        self.assertNotIn("must-not-leak", str(result))

    def test_directory_batch_supports_several_sources_and_honors_the_returned_cursor(self):
        with patch(BROWSE, return_value={"entries": [], "has_more": False}) as browse:
            response = self.inventory({"source_id": self.agent.pk, "path": "", "cursor": "page-two"},
                                      {"source_id": self.target.pk, "path": ""})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(browse.call_args_list[0].kwargs["cursor"], "page-two")
        self.assertEqual(browse.call_args_list[1].kwargs["source_id"], f"agent:{self.target.pk}")

    def test_failed_directory_reads_are_not_reported_as_empty_directories(self):
        with patch(BROWSE, side_effect=BackupSourceDirectoryTimeout("sensitive raw agent diagnostic")):
            response = self.inventory({"source_id": self.agent.pk, "path": "/"})
        self.assertEqual(response.status_code, 200, response.data)
        row = response.json()["data"]["results"][0]
        self.assertEqual(row["state"], "unavailable")
        self.assertEqual(row["code"], "AGENT_TIMEOUT")
        self.assertNotIn("entries", row)
        self.assertNotIn("sensitive", str(row))

    def test_entire_batch_is_authorized_before_contacting_any_agent(self):
        with patch(BROWSE) as browse:
            self.assertEqual(self.inventory({"source_id": self.agent.pk}, {"source_id": 2**62}).status_code, 404)
            browse.assert_not_called()
        with patch(BROWSE) as browse, patch("apps.agent_integration.services.wizard_paths.assert_resource_access", side_effect=PermissionDenied):
            self.assertEqual(self.inventory({"source_id": self.agent.pk}).status_code, 403)
            browse.assert_not_called()

    def test_path_inventory_rejects_overbroad_secret_and_content_requests(self):
        invalid = [
            [{"source_id": self.agent.pk, "path": "/", "include_files": True}],
            [{"source_id": self.agent.pk, "path": "/../etc"}],
            [{"source_id": self.agent.pk, "path": "/hfl_api_" + "a" * 64}],
            [{"source_id": self.agent.pk, "path": "/", "limit": 101}],
            [{"source_id": self.agent.pk, "path": f"/dir-{n}"} for n in range(7)],
        ]
        with patch(BROWSE) as browse:
            for queries in invalid:
                self.assertEqual(self.inventory(*queries).status_code, 400)
            browse.assert_not_called()

    def test_add_and_remove_paths_requires_confirmation_preserves_history_and_never_runs_backup(self):
        kept = BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config,
                     path="/keep", path_type="directory", display_name="Preserved label", estimated_size_bytes=42, sort_order=1)
        original_snapshot = self.snapshot.pk
        config_fields = {field: getattr(self.config, field) for field in ("repository_id", "backup_policy_id", "file_filter_rule_id", "compression_level")}
        url = self.draft("backup_paths", add_paths=["/new-business"], remove_paths=["/data"])
        with patch(PROBE, return_value={"path": "/new-business", "exists": True, "path_type": "directory", "node_id": self.agent.pk}) as probe, patch(START) as run:
            plan, confirmation = self.confirmation(url)
            self.assertEqual(plan["after"], ["/keep", "/new-business"])
            self.assertFalse(plan["starts_backup"])
            self.assertFalse(plan["deletes_backup_data"])
            probe.assert_not_called()
            self.assertEqual(self.submit(url, {**confirmation, "confirmation_token": "bad"}).status_code, 409)
            probe.assert_not_called()
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.json()["data"]["state"], "directories_updated")
            self.assertEqual(self.submit(url, confirmation).json()["data"], response.json()["data"])
            self.assertEqual(probe.call_count, 1)
            run.assert_not_called()
        self.config.refresh_from_db()
        for field, value in config_fields.items():
            self.assertEqual(getattr(self.config, field), value)
        kept.refresh_from_db()
        self.assertEqual(kept.display_name, "Preserved label")
        self.assertEqual(kept.estimated_size_bytes, 42)
        self.assertEqual(BackupSourceSnapshot.objects.get(pk=original_snapshot).status, "available")
        self.assertEqual(list(self.config.directories.order_by("sort_order").values_list("path", flat=True)), ["/keep", "/new-business"])

    def test_failed_or_changed_path_probe_does_not_save_partial_changes(self):
        for info in ({"exists": False}, {"exists": True, "path": "/different", "path_type": "directory"}):
            url = self.draft("backup_paths", add_paths=["/new-business"])
            _, confirmation = self.confirmation(url)
            with patch(PROBE, return_value=info):
                self.assertEqual(self.submit(url, confirmation).status_code, 409)
            self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])

    def test_directory_changes_and_duplicate_or_empty_scopes_are_rejected(self):
        for changes in ({"remove_paths": ["/data"]}, {"add_paths": ["/data"]}, {"remove_paths": ["/unknown"]},
                        {"add_paths": ["/data/child"]}, {"add_paths": ["/new", "/new"]}):
            url = self.draft("backup_paths", **changes)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)
        url = self.draft("backup_paths", add_paths=["/new"])
        _, confirmation = self.confirmation(url)
        BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config, path="/concurrent")
        with patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            probe.assert_not_called()

    def test_active_jobs_fence_directory_edits_and_recovery_plan_links_are_preserved(self):
        plan = RestorePlan.objects.create(organization_id=self.org.pk, backup_config_id=self.config.pk,
            backup_config_dir_id=self.config_dir.pk, source_type="agent", source_ref_id=self.agent.pk, source_path="/data",
            target_type="agent", target_ref_id=self.target.pk, restore_dir="/restore/data", scope="paths", conflict_mode="skip")
        url = self.draft("backup_paths", add_paths=["/new"], remove_paths=["/data"])
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
        plan.refresh_from_db()
        self.assertEqual(plan.backup_config_dir_id, self.config_dir.pk)
        url = self.draft("backup_paths", add_paths=["/new"])
        _, confirmation = self.confirmation(url)
        from django.core.exceptions import ValidationError as DjangoValidationError
        with patch("apps.agent_integration.services.wizard_backup_paths.assert_no_active_backup_for_sources", side_effect=DjangoValidationError("busy")), patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            probe.assert_not_called()

    def test_windows_drive_roots_and_case_insensitive_add_remove_conflicts(self):
        self.config_dir.path = "E:\\"
        self.config_dir.save()
        url = self.draft("backup_paths", add_paths=["D:\\"], remove_paths=["e:\\"])
        _, confirmation = self.confirmation(url)
        with patch(PROBE, return_value={"exists": True, "path": "D:\\", "path_type": "directory", "node_id": self.agent.pk}):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.config.directories.get().path, "D:\\")

    def test_read_only_and_revoked_account_cannot_edit_configured_paths(self):
        url = self.draft("backup_paths", add_paths=["/new"])
        _, confirmation = self.confirmation(url)
        with patch("apps.agent_integration.services.wizard_backup_paths.can", return_value=False), patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
            probe.assert_not_called()
        from django.utils import timezone
        self.key.revoked_at = timezone.now()
        self.key.save()
        self.assertEqual(self.submit(url, confirmation).status_code, 401)

    def test_heartbeat_timestamps_do_not_invalidate_business_scope_but_reenrollment_does(self):
        from django.utils import timezone
        url = self.draft(run_now=True)
        _, confirmation = self.confirmation(url)
        Node.objects.filter(pk=self.agent.pk).update(updated_at=timezone.now())
        with patch(START, return_value={"results": [{"task_id": 90, "task_uuid": str(uuid.uuid4()), "status": "created"}]}):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        url = self.draft(run_now=True)
        _, confirmation = self.confirmation(url)
        Node.objects.filter(pk=self.agent.pk).update(installation_id="different-installation")
        with patch(START) as run:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            run.assert_not_called()

    def test_real_enterprise_scoped_configured_source_reads_and_later_permission_loss(self):
        from common.extension_spi import get_authz_provider, restore_providers_for_tests
        from apps.agent_integration.tests.permission_helpers import make_reader
        restore_providers_for_tests(self.original_providers)
        if get_authz_provider() is None:
            self.skipTest("Enterprise authorization is not loaded")
        from apps.membership.models import MemberRole, ResourceOwner
        MemberRole.objects.update_or_create(user=self.user, organization=self.org,
                                           defaults={"role": "owner", "resource_scope": "organization"})
        for kind, obj in (("node", self.agent), ("node", self.target), ("repository", self.repository), ("backup_config", self.config)):
            ResourceOwner.objects.get_or_create(organization=self.org, resource_type=kind, resource_id=obj.pk, defaults={"owner": self.user})
        response = self.client.get(BASE + "candidates/", {"kind": "configured_source"}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [self.agent.pk])
        self.assertEqual(self.client.get(BASE + f"backup-sources/{self.agent.pk}/", secure=True).status_code, 200)
        url = self.draft("backup_paths", add_paths=["/new"])
        _, confirmation = self.confirmation(url)
        make_reader(self.user, self.org)
        with patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
            probe.assert_not_called()

    def test_changed_filter_invalidates_a_path_edit_before_probing(self):
        from apps.protection.models import FileFilterRule
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Current filter", ignore_patterns="*.log")
        self.config.file_filter_rule_id = rule.pk
        self.config.save()
        url = self.draft("backup_paths", add_paths=["/new"])
        plan, confirmation = self.confirmation(url)
        self.assertEqual(plan["filter"]["ignore_patterns"], "*.log")
        rule.ignore_patterns = "*.tmp"
        rule.save()
        with patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            probe.assert_not_called()

    def test_remove_only_edit_on_offline_agent_does_not_probe_or_start_backup(self):
        BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config, path="/keep", path_type="directory")
        self.agent.availability = Node.Availability.OFFLINE
        self.agent.save()
        url = self.draft("backup_paths", remove_paths=["/data"])
        _, confirmation = self.confirmation(url)
        with patch(PROBE) as probe, patch(START) as run:
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            probe.assert_not_called()
            run.assert_not_called()


class ConfiguredPathTransactionTests(APITransactionTestCase):
    """Exercise true autocommit boundaries, not APITestCase's outer atomic block."""
    draft = ConfiguredSourceBackupTests.draft
    confirmation = ConfiguredSourceBackupTests.confirmation
    submit = ConfiguredSourceBackupTests.submit

    def setUp(self):
        ConfiguredSourceBackupTests.setUp(self)

    def test_agent_probe_runs_outside_atomic_and_configuration_save_inside_atomic(self):
        from django.db import connection
        from apps.protection.services.backup_config import update_backup_config
        calls = []
        def probe(**kwargs):
            calls.append(("probe", connection.in_atomic_block))
            return {"node_id": self.agent.pk, "exists": True, "path": kwargs["path"], "path_type": "directory"}
        def save(**kwargs):
            calls.append(("save", connection.in_atomic_block))
            return update_backup_config(**kwargs)
        url = self.draft("backup_paths", add_paths=["/new-business"])
        _, confirmation = self.confirmation(url)
        with patch(PROBE, side_effect=probe), patch("apps.agent_integration.services.wizard_backup_paths.update_backup_config", side_effect=save):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(calls, [("probe", False), ("save", True)])

    def test_draft_change_during_external_probe_does_not_save(self):
        def probe(**kwargs):
            IntegrationWizardDraft.objects.filter(pk=url.split("/")[-2]).update(version=2)
            return {"node_id": self.agent.pk, "exists": True, "path": kwargs["path"], "path_type": "directory"}
        url = self.draft("backup_paths", add_paths=["/new-business"])
        _, confirmation = self.confirmation(url)
        with patch(PROBE, side_effect=probe):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])

    def test_key_revocation_during_probe_is_checked_again_before_write(self):
        from django.utils import timezone
        def probe(**kwargs):
            self.key.revoked_at = timezone.now()
            self.key.save()
            return {"node_id": self.agent.pk, "exists": True, "path": kwargs["path"], "path_type": "directory"}
        url = self.draft("backup_paths", add_paths=["/new-business"])
        _, confirmation = self.confirmation(url)
        with patch(PROBE, side_effect=probe):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(list(self.config.directories.values_list("path", flat=True)), ["/data"])
