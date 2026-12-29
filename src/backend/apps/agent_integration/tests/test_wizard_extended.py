"""End-to-end HTTP contracts for confirmed host, restore and rule edit flows.

Fixtures live in Django's isolated test database. Admission probes are stubbed;
normal domain writes and receipts are not, and no production Agent is contacted.
"""
import hashlib
import secrets
import uuid
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient, APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationWizardDraft
from apps.audit.models import AuditLog
from apps.iam.models import Organization
from apps.node.models import NodeToken
from apps.protection.models import BackupPolicy, FileFilterRule, BackupConfig, BackupConfigDirectory, BackupSourceSnapshot, BackupSourceSnapshotDirectory
from apps.restore.models import RestorePlan, RestoreRecord
from apps.source.models import SourceBackupPipelineEntry
from apps.task.models import Task
from common.errors import AppError

BASE = "/api/v1/agent-integration/wizard/"
PROBE = "apps.agent_integration.services.wizard_restore.validate_restore_targets"


class ExtendedWizardTests(APITestCase):
    def setUp(self):
        from apps.restore.tests.test_restore_api import RestoreApiTests
        from common.extension_spi import clear_providers_for_tests, restore_providers_for_tests
        self.original_providers = clear_providers_for_tests()
        self.addCleanup(restore_providers_for_tests, self.original_providers)
        RestoreApiTests.setUp(self)
        dispatch = patch("apps.restore.services.interface._dispatch_restore_items")
        dispatch.start()
        self.addCleanup(dispatch.stop)
        # Directory verification is an Agent read; isolate these API tests from
        # the control plane and supply an existing directory by default.
        self._restore_directory_probe = patch(
            "apps.agent_integration.services.wizard_restore_destinations.get_backup_source_path_info",
            side_effect=lambda **kwargs: {"exists": True, "is_dir": True, "path": kwargs["path"]},
        )
        self.directory_probe = self._restore_directory_probe.start()
        self.addCleanup(self._restore_directory_probe.stop)

        self.client.force_authenticate(user=None)
        value = "hfl_api_" + secrets.token_hex(32)
        self.key = IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Extended wizard",
                                                    key_digest=hashlib.sha256(value.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + value)
        self.selection = {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk, "source_path": "/data",
                          "target_source_id": self.target.pk, "target_path": "/restored/separate"}

    def draft(self, kind, selection):
        response = self.client.post(BASE + "drafts/", {"kind": kind, "request_id": str(uuid.uuid4()),
                                    "selection": selection}, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        return BASE + "drafts/" + response.json()["data"]["id"] + "/"

    def confirm(self, url):
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        return data["checklist"], {"version": data["checklist"]["version"],
                                 "confirmed": data["checklist"]["operation"], "confirmation_token": data["confirmation_token"]}

    def submit(self, url, confirmation):
        return self.client.post(url + "submit/", confirmation, format="json", secure=True)

    def test_help_advertises_reviewed_deletion_at_the_matching_resource_entry(self):
        response = self.client.get(BASE + "help/", secure=True)
        flows = {row["id"]: row for topic in response.json()["data"]["topics"] for row in topic["flows"]}
        for identifier in ("1.2", "2.2", "2.3", "2.4"):
            self.assertEqual(flows[identifier]["availability"], "confirmable")
        for identifier in ("3.4", "3.5"):
            self.assertEqual(flows[identifier]["edit"], "confirmable")
        self.assertEqual(response.json()["data"]["destructive_operations"], "review_and_confirm")
        self.assertNotIn("3.6", flows)
        self.assertEqual(flows["1.5"]["flow"], "deregister_backup_source")
        self.assertEqual(flows["1.5"]["operations"], ["deregister_agent", "deregister_nas"])
        self.assertEqual(flows["1.5"]["operations"], flows["3.1"]["actions"]["deregister"]["operations"])
        self.assertEqual(flows["3.1"]["actions"]["add"]["shortcut"], "1.2")
        self.assertEqual(flows["3.2"]["actions"]["delete"]["operations"], ["delete_repository"])
        self.assertEqual(flows["3.3"]["actions"]["remove"]["operations"], ["remove_proxy"])
        self.assertEqual(flows["3.4"]["actions"]["delete"]["operations"], ["delete_backup_policy"])
        self.assertEqual(flows["3.5"]["actions"]["delete"]["operations"], ["delete_file_filter"])
        self.assertIn("delete_snapshot", response.json()["data"]["deletion_operations"])
        self.assertIn("delete_backup_policy", response.json()["data"]["deletion_operations"])
        self.assertEqual(flows["2.2"]["source_candidates"], "restore_source")
        self.assertEqual(flows["2.2"]["snapshot_candidates"], "restore_snapshot")
        self.assertEqual(flows["2.2"]["root_candidates"], "restore_root")

    def test_one_time_restore_candidates_match_configured_step3_agents(self):
        for node in (self.agent, self.target):
            node.os_name = "Linux"
            node.save(update_fields=["os_name"])
        browser = APIClient()
        browser.force_authenticate(user=self.user)
        for node in (self.agent, self.target):
            SourceBackupPipelineEntry.objects.update_or_create(
                organization=self.org, source_kind="agent", ref_id=node.pk, defaults={"step": 3},
            )
        for mode in ("legacy", "pipeline"):
            with self.subTest(mode=mode), override_settings(SOURCE_BACKUP_SELECTABLE_QUERY_MODE=mode):
                page = browser.get("/api/v1/source/backup-selectable/", {"step": 3, "scope": "backup_configurations"},
                                   secure=True, HTTP_X_ORG_KEY=self.org.key)
                self.assertEqual(page.status_code, 200, page.data)
                expected = {row["ref_id"] for row in page.json()["data"]["results"] if row["kind"] == "agent"}
                self.assertEqual(expected, {self.agent.pk})
                for filters in ({}, {"name": self.agent.name}, {"source_id": self.agent.pk}):
                    response = self.client.get(BASE + "candidates/", {"kind": "restore_source", **filters}, secure=True)
                    self.assertEqual(response.status_code, 200, response.data)
                    self.assertEqual({row["id"] for row in response.json()["data"]["items"]}, expected)
        result = self.client.get(BASE + "candidates/", {"kind": "restore_source", "source_id": self.target.pk}, secure=True)
        self.assertEqual(result.json()["data"]["items"], [])

    def test_one_time_restore_distinguishes_no_snapshot_from_unavailable_source(self):
        self.agent.os_name = "Linux"
        self.agent.save(update_fields=["os_name"])
        query = {"kind": "restore_snapshot", "source_id": self.agent.pk}
        response = self.client.get(BASE + "candidates/", query, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [self.snapshot.pk])
        filtered = self.client.get(BASE + "candidates/", {**query, "source_path": "/data"}, secure=True)
        self.assertEqual(filtered.json()["data"], response.json()["data"])

        BackupSourceSnapshot.objects.filter(pk=self.snapshot.pk).update(status=BackupSourceSnapshot.Status.FAILED)
        response = self.client.get(BASE + "candidates/", query, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"], {"kind": "restore_snapshot", "items": [], "truncated": False})
        response = self.client.get(BASE + "candidates/", {**query, "source_id": self.target.pk}, secure=True)
        self.assertEqual(response.status_code, 404, response.data)
        response = self.client.get(BASE + "candidates/", {"kind": "restore_snapshot"}, secure=True)
        self.assertEqual(response.status_code, 400, response.data)
        with patch("apps.agent_integration.services.wizard_restore.can", return_value=False):
            for kind in ("restore_source", "restore_snapshot"):
                response = self.client.get(BASE + "candidates/", {**query, "kind": kind}, secure=True)
                self.assertEqual(response.status_code, 403, response.data)
        with patch("apps.agent_integration.services.wizard_restore_inventory.visible_configurations", side_effect=PermissionDenied):
            self.assertEqual(self.client.get(BASE + "candidates/", query, secure=True).status_code, 403)
        with patch("apps.agent_integration.services.wizard_restore_inventory.visible_configurations", return_value=BackupConfig.objects.none()):
            self.assertEqual(self.client.get(BASE + "candidates/", query, secure=True).status_code, 404)
        self.assertFalse(IntegrationWizardDraft.objects.exists())
        self.assertFalse(RestoreRecord.objects.exists())

    def test_one_time_restore_roots_are_bound_to_selected_snapshot_and_permissions(self):
        self.agent.os_name = "Linux"
        self.agent.save(update_fields=["os_name"])
        query = {"kind": "restore_root", "source_id": self.agent.pk, "snapshot_id": self.snapshot.pk}
        file_root = BackupSourceSnapshotDirectory.objects.create(
            organization_id=self.org.pk, source_snapshot=self.snapshot, backup_config_id=self.config.pk,
            backup_config_dir_id=self.config_dir.pk + 100, source_path="/fixture/file", path_type="file",
            repository_id=self.repository.pk, kopia_snapshot_id="fixture-file", status="available",
        )
        response = self.client.get(BASE + "candidates/", query, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"], {"kind": "restore_root", "truncated": False, "items": [
            {"id": self.snapshot_dir.pk, "source_path": "/data", "path_type": "directory"},
            {"id": file_root.pk, "source_path": "/fixture/file", "path_type": "file"},
        ]})
        response = self.client.get(BASE + "candidates/", {**query, "source_path": "/fixture/file"}, secure=True)
        self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [file_root.pk])
        for mismatch in ({"source_id": self.target.pk}, {"snapshot_id": self.snapshot.pk + 1000}):
            self.assertEqual(self.client.get(BASE + "candidates/", {**query, **mismatch}, secure=True).status_code, 404)
        self.assertEqual(self.client.get(BASE + "candidates/", {"kind": "restore_root", "source_id": self.agent.pk},
                                         secure=True).status_code, 400)

        from apps.agent_integration.services import wizard

        original = wizard.visible

        def hide_repository(request, kind):
            rows = original(request, kind)
            return rows.none() if kind == "repository" else rows

        with patch.object(wizard, "visible", side_effect=hide_repository):
            response = self.client.get(BASE + "candidates/", query, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["items"], [])

        # Two available roots with the same path are not a valid checklist choice.
        file_root.source_path = "/data"
        file_root.save(update_fields=["source_path"])
        response = self.client.get(BASE + "candidates/", {**query, "source_path": "/data"}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json()["data"]["items"], [])

        self.snapshot_dir.status = BackupSourceSnapshotDirectory.Status.FAILED
        self.snapshot_dir.save(update_fields=["status"])
        file_root.source_path = "/"
        file_root.save(update_fields=["source_path"])
        response = self.client.get(BASE + "candidates/", query, secure=True)
        self.assertEqual(response.json()["data"], {"kind": "restore_root", "items": [], "truncated": False})
        response = self.client.get(BASE + "candidates/", {"kind": "restore_snapshot", "source_id": self.agent.pk}, secure=True)
        self.assertEqual([row["id"] for row in response.json()["data"]["items"]], [self.snapshot.pk])
        self.assertFalse(IntegrationWizardDraft.objects.exists())
        self.assertFalse(RestoreRecord.objects.exists())

    def test_single_restore_uses_real_domain_and_is_confirmed_and_idempotent(self):
        url = self.draft("restore", self.selection)
        plan, confirmation = self.confirm(url)
        self.assertFalse(plan["overwrites"])
        self.assertFalse(RestoreRecord.objects.exists())
        with patch(PROBE, return_value={"status": "success"}) as probe:
            self.assertEqual(self.submit(url, {**confirmation, "confirmation_token": "bad"}).status_code, 409)
            probe.assert_not_called()
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "submitted")
            record = RestoreRecord.objects.get(pk=result["restore_record_id"])
            self.assertEqual(record.conflict_mode, "skip")
            self.assertEqual(record.target_path, self.selection["target_path"])
            self.assertEqual(Task.objects.get(pk=record.task_id).task_type, Task.Type.RESTORE)
            again = self.submit(url, confirmation)
            self.assertEqual(again.status_code, 200, again.data)
            self.assertEqual(again.json()["data"], result)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(
                probe.call_args.kwargs["targets"][0]["source_snapshot_directory_ids"],
                [self.snapshot_dir.id],
            )
        self.assertEqual(RestoreRecord.objects.count(), 1)
        self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], result)
        self.assertEqual(self.client.delete(url, secure=True).status_code, 409)

    def add_backup_root(self, path, *, status=BackupSourceSnapshotDirectory.Status.AVAILABLE):
        config_dir = BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config,
            path=path, sort_order=self.config.directories.count())
        return BackupSourceSnapshotDirectory.objects.create(
            organization_id=self.org.pk, source_snapshot=self.snapshot, backup_config_id=self.config.pk,
            backup_config_dir_id=config_dir.pk, source_path=path, status=status,
            repository_id=self.repository.pk, kopia_snapshot_id="kopia-" + str(config_dir.pk))

    def test_whole_snapshot_restores_available_roots_in_one_task_using_console_layout(self):
        second = self.add_backup_root("/docs")
        self.add_backup_root("/unavailable", status=BackupSourceSnapshotDirectory.Status.FAILED)
        self.snapshot.status = BackupSourceSnapshot.Status.PARTIAL
        self.snapshot.save(update_fields=["status"])
        selection = {key: value for key, value in self.selection.items() if key != "source_path"}
        url = self.draft("restore", {**selection, "scope": "snapshot"})
        plan, confirmation = self.confirm(url)
        self.assertEqual(plan["snapshot"]["status"], "partial")
        self.assertEqual(plan["unavailable_roots"], ["/unavailable"])
        self.assertEqual([row["target_path"] for row in plan["mappings"]],
                         ["/restored/separate/data", "/restored/separate/docs"])
        with patch(PROBE, return_value={"status": "success"}) as admit:
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(self.submit(url, confirmation).json()["data"], response.json()["data"])
            self.assertEqual([item["source_snapshot_directory_ids"] for item in admit.call_args.kwargs["targets"]],
                             [[self.snapshot_dir.pk], [second.pk]])
            admit.assert_called_once()
        record = RestoreRecord.objects.get()
        self.assertEqual(record.scope, "snapshot")
        self.assertEqual(set(record.items.values_list("target_path", flat=True)),
                         {"/restored/separate/data", "/restored/separate/docs"})
        self.assertEqual(Task.objects.filter(task_type=Task.Type.RESTORE).count(), 1)

    def test_selected_restore_admits_all_mappings_before_submitting_one_task(self):
        second = self.add_backup_root("/docs")
        mappings = [{"scope": "paths", "source_path": path, "target_source_id": self.target.pk, "target_path": target}
                    for path, target in (("/data", "/restore/first"), ("/docs", "/restore/second"))]
        url = self.draft("restore", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk,
                                     "scope": "paths", "mappings": mappings})
        plan, confirmation = self.confirm(url)
        self.assertEqual([row["target_path"] for row in plan["mappings"]],
                         ["/restore/first/data", "/restore/second/docs"])
        failed = {"status": "failed", "results": [{"status": "failed", "key": str(second.pk)}]}
        with patch(PROBE, return_value=failed):
            rejected = self.submit(url, confirmation)
        self.assertEqual(rejected.status_code, 409)
        self.assertIn("/docs", str(rejected.data))
        self.assertFalse(RestoreRecord.objects.exists())
        self.assertFalse(Task.objects.filter(task_type=Task.Type.RESTORE).exists())
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        record = RestoreRecord.objects.get()
        self.assertEqual(record.scope, "paths")
        self.assertEqual(record.items.count(), 2)

    def test_whole_snapshot_creates_reviewed_destination_after_admission_only(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        roots = {"/restored"}
        destination = "/restored/point"

        def probe(**params):
            path = params["path"]
            if path not in roots:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"exists": True, "is_dir": True, "path": path}

        def mkdir(**params):
            roots.add(f"{params['parent_path']}/{params['name']}")
            return {"task_id": "mkdir-fixture"}

        self.directory_probe.side_effect = probe
        selection = {key: value for key, value in self.selection.items() if key != "source_path"}
        url = self.draft("restore", {**selection, "scope": "snapshot", "target_path": destination,
                                     "create_missing_target_directories": True})
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create,
              patch(PROBE, return_value={"status": "failed"}) as admission):
            plan, confirmation = self.confirm(url)
            self.assertEqual(plan["target_directories"][0]["action"], "create")
            create.assert_not_called()
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            create.assert_not_called()
            admission.return_value = {"status": "success"}
            response = self.submit(url, confirmation)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(self.submit(url, confirmation).json()["data"], response.json()["data"])
            create.assert_called_once()
        self.assertIn(destination, roots)
        self.assertEqual(RestoreRecord.objects.count(), 1)

    def windows_snapshot_restore(self, path, *, create=True):
        self.target.os_name = "Windows"
        self.target.save(update_fields=["os_name"])
        return self.draft("restore", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk,
            "scope": "snapshot", "target_source_id": self.target.pk, "target_path": path,
            "create_missing_target_directories": create})

    def test_nested_windows_directories_are_created_parent_first_under_one_confirmation(self):
        from pathlib import PureWindowsPath

        from apps.agent_integration.services import wizard_restore_destinations as service

        parent, child, other = r"E:\restore", r"E:\restore\2462", r"E:\restore\2463"
        drive = "E:\\"
        present = {drive}
        transaction_depth = len(connection.atomic_blocks)
        self.target.os_name = "Windows"
        self.target.save(update_fields=["os_name"])
        self.add_backup_root("/docs")
        url = self.draft("restore", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk,
            "scope": "paths", "create_missing_target_directories": True, "mappings": [
                {"scope": "paths", "source_path": source, "target_path": target, "target_source_id": self.target.pk}
                for source, target in (("/data", child), ("/docs", other))]})

        def probe(**params):
            self.assertEqual(len(connection.atomic_blocks), transaction_depth)
            self.assertTrue(params["enforce_protected_paths"])
            path = params["path"]
            if path not in present:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"exists": True, "is_dir": True, "path": path}

        def mkdir(**params):
            self.assertEqual(len(connection.atomic_blocks), transaction_depth)
            self.assertTrue(params["enforce_protected_paths"])
            self.assertIn(params["parent_path"], present)
            present.add(str(PureWindowsPath(params["parent_path"]) / params["name"]))
            return {"task_id": "mkdir-fixture"}

        self.directory_probe.side_effect = probe
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create,
              patch(PROBE, return_value={"status": "success"})):
            plan, approval = self.confirm(url)
            self.assertEqual([entry["path"] for entry in plan["reused_ancestors"]], [drive, drive])
            self.assertEqual([entry["path"] for entry in plan["target_directories"]], [parent, child, other])
            self.assertEqual([entry["target_path"] for entry in plan["mappings"]], [child + r"\data", other + r"\docs"])
            create.assert_not_called()
            self.assertFalse(RestoreRecord.objects.exists())
            result = self.submit(url, approval)
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual([call.kwargs["name"] for call in create.call_args_list], ["restore", "2462", "2463"])
            self.assertTrue(all(row["verified"] for row in result.json()["data"]["directories"]))
        self.assertEqual(RestoreRecord.objects.get().items.count(), 2)

    def test_nested_restore_reports_partial_creation_and_replays_without_retry(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        drive, parent, child = "E:\\", r"E:\restore", r"E:\restore\2462"
        existing = {drive}
        url = self.windows_snapshot_restore(child)

        def probe(**params):
            path = params["path"]
            if path not in existing:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"exists": True, "is_dir": True, "path": path}

        def mkdir(**params):
            if params["name"] == "restore":
                existing.add(parent)
                return {"task_id": "mkdir-parent"}
            raise service.BackupSourceDirectoryTimeout("No response from target")

        self.directory_probe.side_effect = probe
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create,
              patch(PROBE, return_value={"status": "success"})):
            _, approval = self.confirm(url)
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "restore_not_submitted")
            self.assertFalse(result["starts_restore"])
            self.assertEqual(result["error"]["target_path"], child)
            self.assertEqual(result["error"]["code"], "TARGET_CREATE_TIMEOUT")
            self.assertEqual([(row["path"], row["status"], row["verified"]) for row in result["directories"]],
                             [(parent, "created", True), (child, "creation_unconfirmed", False)])
            self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], result)
            self.assertEqual(self.submit(url, approval).json()["data"], result)
            self.assertEqual(create.call_count, 2)
        self.assertEqual(existing, {drive, parent})
        self.assertFalse(RestoreRecord.objects.exists())

    def test_nested_restore_does_not_treat_unverified_ancestors_as_missing(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        parent, child = r"E:\restore", r"E:\restore\2462"
        url = self.windows_snapshot_restore(child)
        cases = (
            ({"exists": True, "is_dir": False, "path": parent}, "TARGET_NOT_DIRECTORY"),
            (service.BackupSourceDirectoryError("denied", agent_error_code="PATH_READ_PERMISSION_DENIED"), "TARGET_ACCESS_DENIED"),
            (service.BackupSourceDirectoryTimeout("No response from target"), "TARGET_CHECK_TIMEOUT"),
            (service.BackupSourceDirectoryError("protected", agent_error_code="AGENT_PATH_FORBIDDEN"), "TARGET_PATH_PROTECTED"),
        )
        with patch.object(service, "create_backup_source_directory") as create:
            for parent_result, code in cases:
                with self.subTest(code=code):
                    # An unclassified leaf error can also result from a file parent.
                    leaf_code = "" if code == "TARGET_NOT_DIRECTORY" else "PATH_NOT_FOUND"
                    self.directory_probe.side_effect = [service.BackupSourceDirectoryError("leaf", agent_error_code=leaf_code), parent_result]
                    response = self.client.get(url + "checklist/", secure=True)
                    self.assertEqual(response.status_code, 409, response.data)
                    self.assertIn(code, str(response.data))
                    self.assertIn("restore", str(response.data))
            create.assert_not_called()
        self.assertFalse(RestoreRecord.objects.exists())

    def test_nested_restore_reuses_concurrent_creation_but_cannot_expand_approval(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        drive, parent, child = "E:\\", r"E:\restore", r"E:\restore\2462"
        present = {drive, parent}
        url = self.windows_snapshot_restore(child)

        def probe(**params):
            path = params["path"]
            if path not in present:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"exists": True, "is_dir": True, "path": path}

        self.directory_probe.side_effect = probe
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory") as create,
              patch(PROBE, return_value={"status": "success"}) as admission):
            plan, approval = self.confirm(url)
            self.assertEqual([item["path"] for item in plan["target_directories"]], [child])
            present.remove(parent)
            self.assertEqual(self.submit(url, approval).status_code, 409)
            admission.assert_not_called()
            present.update({parent, child})
            result = self.submit(url, approval)
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual(result.json()["data"]["directories"][0]["status"], "reused")
            create.assert_not_called()
        self.assertEqual(RestoreRecord.objects.count(), 1)

    def test_nested_restore_reuse_only_and_cancel_never_create_directories(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        child = r"E:\restore\2462"
        existing = set()

        def probe(**params):
            path = params["path"]
            if path not in existing:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"exists": True, "is_dir": True, "path": path}

        self.directory_probe.side_effect = probe
        url = self.windows_snapshot_restore(child, create=False)
        with patch.object(service, "create_backup_source_directory") as create:
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
            existing.add(child)
            plan, approval = self.confirm(url)
            self.assertEqual(plan["target_directories"][0]["action"], "reuse")
            self.assertEqual(self.client.delete(url, secure=True).status_code, 204)
            self.assertEqual(self.submit(url, approval).status_code, 409)
            create.assert_not_called()
        self.assertFalse(RestoreRecord.objects.exists())

    def test_backup_task_status_links_only_its_own_usable_recovery_point(self):
        task = Task.objects.create(organization_id=self.org.pk, task_type=Task.Type.BACKUP, status=Task.Status.SUCCESS)
        url = f"/api/v1/agent-integration/operations/tasks/{task.task_uuid}/"
        response = self.client.get(url, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.json()["data"]["recovery_point"])
        BackupSourceSnapshot.objects.filter(pk=self.snapshot.pk).update(task_id=task.pk, task_uuid=task.task_uuid)
        data = self.client.get(url, secure=True).json()["data"]
        self.assertEqual(data["recovery_point"]["id"], self.snapshot.pk)
        self.assertEqual(data["recovery_point"]["source_id"], self.agent.pk)
        Task.objects.filter(pk=task.pk).update(status=Task.Status.RUNNING)
        self.assertNotIn("recovery_point", self.client.get(url, secure=True).json()["data"])

    def test_restore_plan_save_and_separately_confirmed_run(self):
        url = self.draft("restore_plan", {key: value for key, value in self.selection.items() if key != "snapshot_id"})
        plan, confirmation = self.confirm(url)
        self.assertFalse(plan["starts_restore"])
        response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]
        row = RestorePlan.objects.get(pk=result["restore_plan_id"])
        self.assertEqual(row.restore_dir, self.selection["target_path"])
        self.assertFalse(RestoreRecord.objects.exists())
        candidates = self.client.get(BASE + "candidates/", {"kind": "restore_plan"}, secure=True)
        self.assertIn(row.pk, [item["id"] for item in candidates.json()["data"]["items"]])
        run_url = self.draft("restore_plan_run", {"plan_id": row.pk, "snapshot_id": self.snapshot.pk})
        _, confirmation = self.confirm(run_url)
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(run_url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(RestoreRecord.objects.get().plan_id, row.pk)

    def test_changed_snapshot_or_destination_invalidates_reviewed_checklist(self):
        url = self.draft("restore", self.selection)
        _, confirmation = self.confirm(url)
        self.snapshot_dir.kopia_snapshot_id = "different-recovery-point"
        self.snapshot_dir.save()
        with patch(PROBE) as probe:
            self.assertEqual(self.submit(url, confirmation).status_code, 409)
            probe.assert_not_called()
        self.assertFalse(RestoreRecord.objects.exists())

    def test_failed_repository_admission_does_not_create_a_restore(self):
        url = self.draft("restore", self.selection)
        _, confirmation = self.confirm(url)
        with patch(PROBE, return_value={"status": "failed"}):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(RestoreRecord.objects.exists())
        self.assertFalse(IntegrationWizardDraft.objects.get(pk=url.split("/")[-2]).execution_receipt)

    def test_restore_subscription_hold_keeps_its_code_without_submitting(self):
        url = self.draft("restore", self.selection)
        _, confirmation = self.confirm(url)
        error = AppError(code="SUBSCRIPTION.PAYMENT_CONFIRMATION_PENDING", status=409)
        with (patch(PROBE, return_value={"status": "success"}), patch(
            "apps.agent_integration.services.wizard_restore.restores.create_manual_restore_record", side_effect=error,
        )):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["data"]["code"], error.code)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_overlapping_source_directories_are_never_restore_destinations(self):
        for path in ("/data", "/data/subdir", "/"):
            selection = {**self.selection, "target_source_id": self.agent.pk, "target_path": path}
            if path == "/":
                response = self.client.post(BASE + "drafts/", {"kind": "restore", "request_id": str(uuid.uuid4()),
                                            "selection": selection}, format="json", secure=True)
                self.assertEqual(response.status_code, 400)
            else:
                url = self.draft("restore", selection)
                self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)

    def test_overwrite_plan_and_cross_org_plan_are_not_executable(self):
        row = RestorePlan.objects.create(organization_id=self.org.pk, backup_config_id=self.config.pk,
                  backup_config_dir_id=self.config_dir.pk, scope="paths", source_type="agent", source_ref_id=self.agent.pk,
                  source_path="/data", target_type="agent", target_ref_id=self.target.pk,
                  restore_dir="/restored/data", conflict_mode="overwrite")
        url = self.draft("restore_plan_run", {"plan_id": row.pk, "snapshot_id": self.snapshot.pk})
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)
        other = Organization.objects.create(name="Other", key="extended-other")
        row.organization_id = other.pk
        row.conflict_mode = "skip"
        row.save()
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 404)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_foreign_snapshot_and_invalid_fields_are_rejected(self):
        response = self.client.post(BASE + "drafts/", {"kind": "restore", "request_id": str(uuid.uuid4()),
            "selection": {**self.selection, "conflict_mode": "overwrite"}}, format="json", secure=True)
        self.assertEqual(response.status_code, 400)
        other = Organization.objects.create(name="Other", key="other-snapshot")
        BackupSourceSnapshot.objects.filter(pk=self.snapshot.pk).update(organization_id=other.pk)
        response = self.client.post(BASE + "drafts/", {"kind": "restore", "request_id": str(uuid.uuid4()),
                                    "selection": self.selection}, format="json", secure=True)
        self.assertEqual(response.status_code, 404)

    def test_host_enrollment_is_confirmed_exports_privately_and_does_not_claim_registered(self):
        url = self.draft("host", {"host_name": "Isolated test host", "platform": "linux"})
        self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 400)
        plan, confirmation = self.confirm(url)
        self.assertFalse(plan["starts_backup"])
        self.assertFalse(NodeToken.objects.exists())
        self.assertEqual(self.submit(url, {**confirmation, "confirmed": "restore_once"}).status_code, 409)
        response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]
        token = NodeToken.objects.get(pk=result["enrollment_id"])
        self.assertEqual(result["enrollment_status"], "awaiting_installation")
        self.assertNotIn(token.token, str(plan))
        self.assertNotIn(token.token, str(result))
        self.assertEqual(token.installation_mode_policy, "auto")
        self.assertEqual(token.target_platform, "linux")
        installer = self.client.get(url + "host-installer/", secure=True)
        self.assertEqual(installer.status_code, 200, installer.data)
        self.assertTrue(installer.json()["data"]["sensitive"])
        self.assertIn(token.token, installer.json()["data"]["script"])
        self.assertEqual(self.submit(url, confirmation).json()["data"], result)
        self.assertEqual(NodeToken.objects.count(), 1)
        self.assertFalse(RestoreRecord.objects.exists())
        self.assertNotIn(token.token, str(list(AuditLog.objects.values("metadata"))))
        token.is_active = False
        token.save()
        self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 409)

    def test_draft_owner_and_https_are_enforced_for_new_operations(self):
        url = self.draft("host", {"host_name": "Test host", "platform": "macos"})
        self.assertEqual(self.client.get(url, secure=False).status_code, 403)
        other = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Other key",
                                        key_digest=hashlib.sha256(other.encode()).hexdigest())
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + other)
        self.assertEqual(self.client.get(url, secure=True).status_code, 404)
        self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 404)

    def test_policy_and_filter_edit_are_revision_bound_and_preserve_unedited_fields(self):
        from apps.protection.services.interface import normalize_retention, normalize_schedule, normalize_throttling, normalize_error_handling
        policy = BackupPolicy.objects.create(organization_id=self.org.pk, name="Existing policy",
            schedule=normalize_schedule({"mode": "daily", "time": "23:00", "timezone": "Asia/Shanghai", "enabled": True}),
            retention=normalize_retention({"enabled": True, "recent_points": 3, "daily_enabled": True, "daily_days": 30,
                                         "hourly_enabled": False, "weekly_enabled": False, "monthly_enabled": False, "annual_enabled": False}), throttling=normalize_throttling({"enabled": True, "unlimited": False, "rate_mbps": 10}),
            error_handling=normalize_error_handling({}))
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Existing filter", ignore_patterns="*.old")
        cases = [("backup_policy", policy, {"rule_id": policy.pk, "rule_name": "Updated policy"}),
                 ("file_filter_rule", rule, {"rule_id": rule.pk, "ignore_patterns": "*.tmp"})]
        for kind, obj, selection in cases:
            with self.subTest(kind=kind):
                url = self.draft(kind, selection)
                plan, confirmation = self.confirm(url)
                self.assertIn("before", plan)
                self.assertEqual(plan["affected_configurations"], [])
                response = self.submit(url, confirmation)
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.json()["data"]["state"], "rule_updated")
                self.assertEqual(self.submit(url, confirmation).json()["data"], response.json()["data"])
                obj.refresh_from_db()
        self.assertEqual(policy.name, "Updated policy")
        self.assertEqual(policy.throttling["rate_mbps"], 10)
        self.assertEqual(policy.schedule["time"], "23:00")
        self.assertEqual(rule.ignore_patterns, "*.tmp")
        self.assertFalse(RestoreRecord.objects.exists())

    def test_rule_changed_after_preview_requires_new_confirmation(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Filter", ignore_patterns="old")
        url = self.draft("file_filter_rule", {"rule_id": rule.pk, "ignore_patterns": "new"})
        _, confirmation = self.confirm(url)
        rule.name = "Changed concurrently"
        rule.save()
        self.assertEqual(self.submit(url, confirmation).status_code, 409)
        rule.refresh_from_db()
        self.assertEqual(rule.ignore_patterns, "old")

    def test_revoked_key_cannot_submit_a_reviewed_restore(self):
        url = self.draft("restore", self.selection)
        _, confirmation = self.confirm(url)
        self.key.revoked_at = timezone.now()
        self.key.save()
        self.assertEqual(self.submit(url, confirmation).status_code, 401)
        self.assertFalse(RestoreRecord.objects.exists())


    def test_windows_paths_are_canonical_and_overlap_checks_are_case_insensitive(self):
        from apps.agent_integration.api.wizard import Selection
        from apps.agent_integration.services.wizard_restore import _separate_path
        self.assertEqual(Selection._path(r"C:\restored\data"), r"C:\restored\data")
        self.assertFalse(_separate_path(r"C:\DATA\nested", r"c:\data"))
        self.assertTrue(_separate_path(r"D:\restored", r"C:\data"))
        for invalid in ("C:\\", r"C:\data\..\source", r"\\server\share", "relative"):
            from rest_framework.exceptions import ValidationError
            with self.assertRaises(ValidationError):
                Selection._path(invalid)

    def test_actual_account_permission_loss_blocks_restore_host_and_rule_edit(self):
        from common.extension_spi import get_authz_provider, restore_providers_for_tests
        from apps.agent_integration.tests.permission_helpers import make_reader
        restore_providers_for_tests(self.original_providers)
        if get_authz_provider() is None:
            self.skipTest("Enterprise permission projection is not loaded in this test environment")
        from apps.membership.models import ResourceOwner, MemberRole
        MemberRole.objects.update_or_create(user=self.user, organization=self.org, defaults={"role": "owner", "resource_scope": "organization"})
        for kind, obj in (("node", self.agent), ("node", self.target), ("repository", self.repository), ("backup_config", self.config)):
            ResourceOwner.objects.get_or_create(organization=self.org, resource_type=kind, resource_id=obj.pk, defaults={"owner": self.user})
        urls = []
        urls.append(self.draft("restore", self.selection))
        urls.append(self.draft("host", {"host_name": "Private host", "platform": "linux"}))
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Managed filter", ignore_patterns="old")
        ResourceOwner.objects.create(organization=self.org, resource_type="file_filter_rule", resource_id=rule.pk, owner=self.user)
        urls.append(self.draft("file_filter_rule", {"rule_id": rule.pk, "ignore_patterns": "new"}))
        confirmations = [self.confirm(url)[1] for url in urls]
        make_reader(self.user, self.org)
        for url, confirmation in zip(urls, confirmations):
            self.assertEqual(self.submit(url, confirmation).status_code, 403)
        self.assertFalse(NodeToken.objects.exists())
        self.assertFalse(RestoreRecord.objects.exists())
        rule.refresh_from_db()
        self.assertEqual(rule.ignore_patterns, "old")

    def test_shared_rule_checklist_is_invalidated_when_a_configuration_is_attached(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Shared filter", ignore_patterns="old")
        url = self.draft("file_filter_rule", {"rule_id": rule.pk, "ignore_patterns": "new"})
        _, confirmation = self.confirm(url)
        self.config.file_filter_rule_id = rule.pk
        self.config.save()
        self.assertEqual(self.submit(url, confirmation).status_code, 409)
        plan, current = self.confirm(url)
        self.assertEqual([row["id"] for row in plan["affected_configurations"]], [self.config.pk])
        self.assertEqual(self.submit(url, current).status_code, 200)

    def test_shared_rule_edit_rejects_out_of_scope_configurations(self):
        rule = FileFilterRule.objects.create(organization_id=self.org.pk, name="Shared filter", ignore_patterns="old")
        self.config.file_filter_rule_id = rule.pk
        self.config.save()
        url = self.draft("file_filter_rule", {"rule_id": rule.pk, "ignore_patterns": "new"})
        with patch("apps.agent_integration.services.wizard_rules.filter_resource_queryset", return_value=BackupConfig.objects.none()):
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        rule.refresh_from_db()
        self.assertEqual(rule.ignore_patterns, "old")

    def test_host_installer_template_change_requires_fresh_confirmation(self):
        url = self.draft("host", {"host_name": "Template check", "platform": "linux"})
        _, confirmation = self.confirm(url)
        response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            template = Path(root) / "changed.sh"
            template.write_text("different installer")
            with patch("apps.node.api.views.bootstrap_templates.resolve_bootstrap_template_path", return_value=template):
                self.assertEqual(self.client.get(url + "host-installer/", secure=True).status_code, 409)

    def test_host_enrollment_completes_through_normal_agent_registration_protocol(self):
        from rest_framework.test import APIClient
        from apps.node.models import Node
        for platform, os_name in (("linux", "linux"), ("macos", "darwin"), ("windows", "windows")):
            with self.subTest(platform=platform):
                url = self.draft("host", {"host_name": "Isolated " + platform, "platform": platform})
                _, confirmation = self.confirm(url)
                response = self.submit(url, confirmation)
                self.assertEqual(response.status_code, 200, response.data)
                token = NodeToken.objects.get(pk=response.json()["data"]["enrollment_id"])
                installer = self.client.get(url + "host-installer/", secure=True)
                self.assertEqual(installer.status_code, 200, installer.data)
                agent = APIClient()
                response = agent.post("/api/v1/node/nodes/heartbeat/", {
                    "role": "agent", "name": "isolated-" + platform, "version": "1.0.0", "os_name": os_name,
                    "metadata": {"platform": os_name, "hostname": "isolated-" + platform,
                                 "runtime_principal": {"id": "1001", "name": "test-user"}},
                    "installation_id": "hfli-isolated-" + platform, "installation_mode": "system",
                    "host_fingerprint": hashlib.sha256(("test-host-" + platform).encode()).hexdigest(),
                }, format="json", secure=True, HTTP_X_ORG_KEY=self.org.key, HTTP_X_NODE_TOKEN=token.token)
                self.assertEqual(response.status_code, 200, "Isolated Agent registration failed")
                data = self.client.get(url, secure=True).json()["data"]["execution"]
                self.assertEqual(data["enrollment_status"], "registered")
                registered = Node.objects.get(organization=self.org, installation_id="hfli-isolated-" + platform)
                self.assertEqual([source["id"] for source in data["sources"]], [registered.pk])
                self.assertFalse(data["starts_backup"])

    def test_windows_non_overwriting_restore_uses_normal_restore_domain(self):
        self.agent.os_name = "windows"
        self.agent.save()
        self.target.os_name = "windows"
        self.target.save()
        self.config_dir.path = r"C:\data"
        self.config_dir.save()
        self.snapshot_dir.source_path = r"C:\data"
        self.snapshot_dir.save()
        url = self.draft("restore", {**self.selection, "source_path": r"C:\data", "target_path": r"D:\restored\data"})
        _, confirmation = self.confirm(url)
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(url, confirmation)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(RestoreRecord.objects.get().target_path, r"D:\restored\data")
        self.assertEqual(RestoreRecord.objects.get().conflict_mode, "skip")

    def test_invalid_policy_timezone_is_a_validation_error_without_modification(self):
        from apps.agent_integration.tests.test_wizard_rules import POLICY
        from apps.agent_integration.services.wizard_rules import _rule
        policy = BackupPolicy.objects.create(organization_id=self.org.pk, **_rule("backup_policy", POLICY))
        url = self.draft("backup_policy", {"rule_id": policy.pk, "schedule_timezone": "Invalid/Timezone"})
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 400, response.data)
        policy.refresh_from_db()
        self.assertEqual(policy.schedule["timezone"], POLICY["schedule_timezone"])
