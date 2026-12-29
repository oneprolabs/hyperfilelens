"""Source-level plan configuration contracts in an isolated database only."""
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.tests.test_wizard_extended import BASE, ExtendedWizardTests, PROBE
from apps.protection.models import BackupConfigDirectory, BackupSourceSnapshot, BackupSourceSnapshotDirectory
from apps.restore.models import RestorePlan, RestoreRecord
from apps.task.models import Task


class RecoveryPlanConfigurationTests(APITestCase):
    setUp = ExtendedWizardTests.setUp
    draft = ExtendedWizardTests.draft
    confirm = ExtendedWizardTests.confirm
    submit = ExtendedWizardTests.submit

    def mapping(self, scope="snapshot", path=None, target="/restored/all"):
        value = {"scope": scope, "target_source_id": self.target.pk, "target_path": target}
        if path is not None:
            value["source_path"] = path
        return value

    def plan_draft(self, mappings, **options):
        return self.draft("restore_plan", {"source_id": self.agent.pk, "mappings": mappings, **options})

    def add_path(self, path, path_type="directory"):
        config_dir = BackupConfigDirectory.objects.create(organization_id=self.org.pk, backup_config=self.config,
                        path=path, path_type=path_type, sort_order=self.config.directories.count())
        return BackupSourceSnapshotDirectory.objects.create(organization_id=self.org.pk, source_snapshot=self.snapshot,
                backup_config_id=self.config.pk, backup_config_dir_id=config_dir.pk, source_path=path,
                path_type=path_type, repository_id=self.repository.pk, kopia_snapshot_id="kopia-" + str(config_dir.pk),
                status=BackupSourceSnapshotDirectory.Status.AVAILABLE)

    def new_snapshot(self):
        row = BackupSourceSnapshot.objects.create(organization_id=self.org.pk, snapshot_uid="new-snapshot",
            idempotency_key="new-snapshot", source_type="agent", source_ref_id=self.agent.pk,
            backup_config_id=self.config.pk, repository_id=self.repository.pk, task_id=2,
            status=BackupSourceSnapshot.Status.AVAILABLE, finished_at=timezone.now() + timedelta(seconds=1))
        for item in self.snapshot.directories.all():
            item.pk = None
            item.source_snapshot = row
            item.kopia_snapshot_id += "-new"
            item.save()
        return row

    def test_whole_snapshot_is_one_plan_one_mapping_including_single_file(self):
        self.add_path("/licenses")
        self.add_path("/installer.exe", "file")
        task_count = Task.objects.count()
        url = self.plan_draft([self.mapping()])
        checklist, approval = self.confirm(url)
        self.assertEqual(checklist["plan_count"], 1)
        self.assertEqual(checklist["mapping_count"], 1)
        self.assertEqual(checklist["snapshot_selection"], "at_execution")
        self.assertNotIn("backup_config", checklist["display"])
        self.assertEqual(checklist["display"]["action"], "save_recovery_plan_configuration")
        self.assertEqual(checklist["display"]["plan_count"], 1)
        self.assertFalse(checklist["display"]["writes_restored_files"])
        self.assertIn("backup_config", checklist)  # retained for signed internal admission, not user display
        self.assertIsNone(checklist["snapshot"])
        self.assertEqual(checklist["mappings"][0]["preview"], [])
        self.assertFalse(checklist["starts_restore"])
        self.assertFalse(checklist["creates_target_directories"])
        with patch(PROBE) as probe:
            response = self.submit(url, approval)
            probe.assert_not_called()
        self.assertEqual(response.status_code, 200, response.data)
        result = response.json()["data"]
        self.assertEqual(result["plan_count"], 1)
        self.assertEqual(result["mapping_count"], 1)
        self.assertFalse(result["starts_restore"])
        row = RestorePlan.objects.get()
        self.assertEqual(row.scope, "snapshot")
        self.assertEqual(row.source_path, "")
        self.assertIsNone(row.backup_config_dir_id)
        self.assertEqual(Task.objects.count(), task_count)
        self.assertFalse(RestoreRecord.objects.exists())
        self.assertEqual(self.submit(url, approval).json()["data"], result)
        self.assertEqual(RestorePlan.objects.count(), 1)

    def test_path_mappings_are_one_source_plan_and_group_run_is_separately_confirmed(self):
        self.add_path("/installer.exe", "file")
        url = self.plan_draft([self.mapping("paths", "/data"), self.mapping("paths", "/installer.exe")])
        checklist, approval = self.confirm(url)
        self.assertEqual(checklist["plan_count"], 1)
        self.assertEqual(checklist["mapping_count"], 2)
        result = self.submit(url, approval).json()["data"]
        self.assertEqual(result["plan_count"], 1)
        self.assertEqual(len(result["restore_plan_ids"]), 2)  # internal mapping IDs, not two UI plans
        self.assertFalse(RestoreRecord.objects.exists())
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, approval = self.confirm(run)
        self.assertTrue(checklist["starts_restore"])
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(run, approval)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(RestoreRecord.objects.count(), 1)
        self.assertEqual(RestoreRecord.objects.get().items.count(), 2)

    def test_saved_whole_snapshot_plan_runs_a_snapshot_selected_after_save(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        latest = self.new_snapshot()
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": latest.pk})
        checklist, approval = self.confirm(run)
        self.assertEqual(checklist["snapshot"]["id"], latest.pk)
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(run, approval)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(RestoreRecord.objects.get().source_snapshot_id, latest.pk)

    def test_source_read_shows_configured_roots_without_filesystem_access(self):
        self.add_path("/installer.exe", "file")
        response = self.client.get(BASE + f"restore-sources/{self.agent.pk}/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        state = response.json()["data"]
        self.assertEqual(state["recommended_scope"], "snapshot")
        self.assertEqual(state["plan_count"], 0)
        self.assertEqual({item["path"] for item in state["configured_paths"]}, {"/data", "/installer.exe"})
        self.assertTrue(state["read_only"])

    def test_updating_existing_group_reuses_rows_and_explicitly_disables_obsolete_mappings(self):
        self.add_path("/licenses")
        original = self.plan_draft([self.mapping("paths", "/data"), self.mapping("paths", "/licenses")])
        _, approval = self.confirm(original)
        self.assertEqual(self.submit(original, approval).status_code, 200)
        ids = list(RestorePlan.objects.values_list("pk", flat=True))
        url = self.plan_draft([self.mapping()])
        checklist, approval = self.confirm(url)
        self.assertEqual(len(checklist["before"]), 2)
        self.assertEqual(len(checklist["disabled_mapping_ids"]), 1)
        response = self.submit(url, approval)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(RestorePlan.objects.values_list("pk", flat=True)), set(ids))
        self.assertEqual(RestorePlan.objects.filter(enabled=True).count(), 1)
        self.assertEqual(RestorePlan.objects.get(enabled=True).scope, "snapshot")
        self.assertFalse(RestoreRecord.objects.exists())
        state = self.client.get(BASE + f"restore-sources/{self.agent.pk}/", secure=True).json()["data"]
        self.assertEqual(state["plan_count"], 1)
        self.assertEqual(len(state["mappings"]), 1)

    def test_path_plan_saves_without_snapshots(self):
        self.snapshot.directories.all().delete()
        self.snapshot.delete()
        url = self.plan_draft([self.mapping("paths", "/data")])
        checklist, approval = self.confirm(url)
        self.assertIsNone(checklist["snapshot"])
        self.assertEqual(self.submit(url, approval).status_code, 200)
        self.assertEqual(RestorePlan.objects.get().source_path, "/data")

    def test_snapshot_candidates_report_missing_paths_and_bind_the_selected_history(self):
        self.add_path("/licenses")
        latest = self.new_snapshot()
        latest.directories.filter(source_path="/licenses").delete()
        url = self.plan_draft([self.mapping("paths", "/data/child"), self.mapping("paths", "/data/sibling"),
                               self.mapping("paths", "/licenses")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        endpoint = BASE + f"restore-sources/{self.agent.pk}/snapshots/"
        with patch(PROBE) as probe:
            first = self.client.get(endpoint, {"page_size": 1}, secure=True).json()["data"]
            self.assertTrue(first["has_next"])
            self.assertEqual(first["items"][0]["id"], latest.pk)
            self.assertEqual(first["items"][0]["missing_paths"], ["/licenses"])
            self.assertFalse(first["items"][0]["compatible"])
            second = self.client.get(endpoint, {"page": 2, "page_size": 1}, secure=True).json()["data"]
            self.assertFalse(second["has_next"])
            self.assertEqual(second["items"][0]["id"], self.snapshot.pk)
            self.assertTrue(second["items"][0]["compatible"])
            probe.assert_not_called()
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, approval = self.confirm(run)
        self.assertEqual(checklist["display"]["snapshot"]["id"], self.snapshot.pk)
        self.assertEqual(checklist["display"]["mappings"][0]["source_paths"], ["/data/child"])
        self.assertEqual(checklist["display"]["mappings"][0]["resulting_paths"], ["/restored/all/child"])
        self.assertEqual(checklist["display"]["mappings"][1]["resulting_paths"], ["/restored/all/sibling"])
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(run, approval)
        self.assertEqual(response.status_code, 200, response.data)
        record = RestoreRecord.objects.get()
        self.assertEqual(record.source_snapshot_id, self.snapshot.pk)
        self.assertEqual(set(record.items.values_list("target_path", flat=True)),
                         {"/restored/all/child", "/restored/all/sibling", "/restored/all/licenses"})

    def test_run_needs_explicit_snapshot_and_stops_if_snapshot_becomes_unusable(self):
        url = self.plan_draft([self.mapping("paths", "/data")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        missing = self.draft("restore_plan_run", {"source_id": self.agent.pk})
        self.assertEqual(self.client.get(missing + "checklist/", secure=True).status_code, 400)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        _, approval = self.confirm(run)
        self.snapshot.directories.update(status="failed")
        with patch(PROBE) as probe:
            failed = self.submit(run, approval)
        probe.assert_not_called()
        self.assertEqual(failed.status_code, 400, failed.data)
        self.assertEqual(failed.json()["data"]["errors"][0]["field"], "snapshot_id")
        self.assertFalse(RestoreRecord.objects.exists())

    def test_observation_timestamp_changes_do_not_invalidate_unchanged_configuration(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        type(self.target).objects.filter(pk=self.target.pk).update(updated_at=timezone.now())
        type(self.repository).objects.filter(pk=self.repository.pk).update(updated_at=timezone.now())
        response = self.submit(url, approval)
        self.assertEqual(response.status_code, 200, response.data)

    def test_repository_connection_change_invalidates_run_approval(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        url = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        _, approval = self.confirm(url)
        self.repository.config = {**self.repository.config, "endpoint": "another-repository.test"}
        self.repository.save()
        self.assertEqual(self.submit(url, approval).status_code, 409)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_new_existing_mapping_invalidates_approval(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        RestorePlan.objects.create(organization_id=self.org.pk, backup_config_id=self.config.pk,
            source_type="agent", source_ref_id=self.agent.pk, scope="snapshot", target_type="agent",
            target_ref_id=self.target.pk, restore_dir="/another/root", conflict_mode="skip")
        self.assertEqual(self.submit(url, approval).status_code, 409)
        self.assertEqual(RestorePlan.objects.count(), 1)

    def test_partial_snapshot_whole_scope_previews_only_usable_roots(self):
        self.add_path("/licenses").__class__.objects.filter(source_path="/licenses").update(status="failed")
        self.snapshot.status = BackupSourceSnapshot.Status.PARTIAL
        self.snapshot.save(update_fields=["status"])
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, _ = self.confirm(run)
        self.assertEqual(checklist["display"]["snapshot"]["status"], "partial")
        self.assertEqual(checklist["display"]["mappings"][0]["source_paths"], ["/data"])

    def test_invalid_mapping_shapes_and_cross_operation_inputs_are_rejected(self):
        import uuid
        for mappings in ([], [{"scope": "snapshot", "source_path": "/data", **self.mapping()}],
                         [{**self.mapping(), "scope": "paths"}], [{**self.mapping(), "conflict_mode": "overwrite"}],
                         [{**self.mapping(), "target_path": "/"}]):
            with self.subTest(mappings=mappings):
                response = self.client.post(BASE + "drafts/", {"kind": "restore_plan", "request_id": str(uuid.uuid4()),
                    "selection": {"source_id": self.agent.pk, "mappings": mappings}}, format="json", secure=True)
                self.assertEqual(response.status_code, 400, response.data)
        response = self.client.post(BASE + "drafts/", {"kind": "backup", "request_id": str(uuid.uuid4()),
                    "selection": {"source_id": self.agent.pk, "mappings": [self.mapping()]}}, format="json", secure=True)
        self.assertEqual(response.status_code, 400)

    def test_no_implicit_target_or_scope_or_subdirectory_selection(self):
        for selection in ({"source_id": self.agent.pk, "scope": "snapshot", "target_path": "/restored/all"},
                          {"source_id": self.agent.pk, "target_source_id": self.target.pk, "target_path": "/restored/all"},
                          {"source_id": self.agent.pk, "mappings": [self.mapping("paths", "/unconfigured/subdir")]}):
            url = self.draft("restore_plan", selection)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)

    def test_overlapping_targets_and_foreign_mapping_ids_are_rejected(self):
        for mappings in ([self.mapping(), self.mapping("paths", "/data")],
                         [{**self.mapping(), "mapping_id": 999999}]):
            url = self.plan_draft(mappings)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)

    def test_target_must_remain_outside_source_directories(self):
        url = self.plan_draft([{**self.mapping(), "target_source_id": self.agent.pk, "target_path": "/data/recovery"}])
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 400)

    def test_bad_confirmation_never_saves_mappings(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, {**approval, "confirmation_token": "bad"}).status_code, 409)
        self.assertEqual(self.submit(url, {**approval, "confirmed": "restore_once"}).status_code, 409)
        self.assertFalse(RestorePlan.objects.exists())
        self.assertFalse(RestoreRecord.objects.exists())

    def test_distinct_target_directories_on_one_agent_run_as_one_restore(self):
        self.add_path("/licenses")
        url = self.plan_draft([self.mapping("paths", "/data", "/restored/a"),
                               self.mapping("paths", "/licenses", "/restored/b")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        snapshots = self.client.get(BASE + f"restore-sources/{self.agent.pk}/snapshots/", secure=True)
        self.assertEqual(snapshots.status_code, 200, snapshots.data)
        self.assertTrue(snapshots.json()["data"]["items"][0]["compatible"])
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, approval = self.confirm(run)
        self.assertEqual([row["resulting_paths"] for row in checklist["display"]["mappings"]],
                         [["/restored/a/data"], ["/restored/b/licenses"]])
        self.assertEqual({row["path"] for row in checklist["display"]["target_directories"]},
                         {"/restored/a", "/restored/b"})
        with patch(PROBE, return_value={"status": "success"}) as probe:
            response = self.submit(run, approval)
            replay = self.submit(run, approval)
            self.assertEqual(replay.status_code, 200, replay.data)
            self.assertEqual(replay.json()["data"]["task_uuid"], response.json()["data"]["task_uuid"])
            probe.assert_called_once()
        self.assertEqual(response.status_code, 200, response.data)
        record = RestoreRecord.objects.get()
        self.assertEqual(set(record.items.values_list("target_path", flat=True)),
                         {"/restored/a/data", "/restored/b/licenses"})
        self.assertEqual(record.conflict_mode, "skip")

    def test_missing_second_target_directory_blocks_the_entire_run(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        self.add_path("/licenses")
        url = self.plan_draft([self.mapping("paths", "/data", "/restored/a"),
                               self.mapping("paths", "/licenses", "/restored/b")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        _, approval = self.confirm(run)
        self.directory_probe.side_effect = [
            {"path": "/restored/a", "exists": True, "is_dir": True},
            service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND"),
        ]
        with patch(PROBE) as probe:
            response = self.submit(run, approval)
        probe.assert_not_called()
        self.assertEqual(response.status_code, 409, response.data)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_mappings_to_different_agents_cannot_run_together(self):
        self.add_path("/licenses")
        url = self.plan_draft([self.mapping("paths", "/data", "/restored/a"),
            {**self.mapping("paths", "/licenses", "/restored/b"), "target_source_id": self.agent.pk}])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        self.assertEqual(self.client.get(run + "checklist/", secure=True).status_code, 400)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_preview_disambiguates_equal_leaf_names_exactly_like_execution(self):
        self.add_path("/alpha/shared")
        self.add_path("/beta/shared")
        url = self.plan_draft([self.mapping("paths", "/alpha/shared"), self.mapping("paths", "/beta/shared")])
        checklist, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, approval = self.confirm(run)
        targets = [row["preview"][0]["target_path"] for row in checklist["mappings"]]
        self.assertEqual(len(set(targets)), 2)
        with patch(PROBE, return_value={"status": "success"}):
            response = self.submit(run, approval)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(RestoreRecord.objects.get().items.values_list("target_path", flat=True)), set(targets))

    def test_windows_whole_snapshot_preserves_directory_and_file_names(self):
        self.config_dir.path = "E:\\hfl-bk"
        self.config_dir.save()
        self.snapshot_dir.source_path = self.config_dir.path
        self.snapshot_dir.save()
        self.add_path("E:\\veeam_license")
        self.add_path("E:\\setup.exe", "file")
        target = "E:\\HFL-Restore"
        url = self.plan_draft([self.mapping(target=target)])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        checklist, _ = self.confirm(run)
        self.assertEqual({item["target_path"] for item in checklist["mappings"][0]["preview"]},
                         {target + "\\hfl-bk", target + "\\veeam_license", target + "\\setup.exe"})

    def test_foreign_target_and_denied_repository_cannot_be_used(self):
        from rest_framework.exceptions import PermissionDenied
        from apps.iam.models import Organization
        other = Organization.objects.create(key="foreign-restore-target", name="Other")
        type(self.target).objects.filter(pk=self.target.pk).update(organization=other)
        url = self.plan_draft([self.mapping()])
        self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 404)
        type(self.target).objects.filter(pk=self.target.pk).update(organization=self.org)
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        url = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        from apps.agent_integration.services import wizard_restore_plan
        real = wizard_restore_plan.assert_resource_access
        def denied(request, resource, resource_id, **kwargs):
            if resource == "repository":
                raise PermissionDenied("Denied repository")
            return real(request, resource, resource_id, **kwargs)
        with patch.object(wizard_restore_plan, "assert_resource_access", side_effect=denied):
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_partial_mapping_update_rolls_back_the_entire_source_plan(self):
        from django.core.exceptions import ValidationError
        from apps.agent_integration.services import wizard_restore_plan
        self.add_path("/licenses")
        url = self.plan_draft([self.mapping("paths", "/data"), self.mapping("paths", "/licenses")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        before = list(RestorePlan.objects.order_by("pk").values())
        update = self.plan_draft([self.mapping("paths", "/data", "/another/root"),
                                  self.mapping("paths", "/licenses", "/another/root")])
        _, approval = self.confirm(update)
        original = wizard_restore_plan.restores.update_restore_plan
        calls = []
        def fail_second(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise ValidationError("Admission rejected")
            return original(**kwargs)
        with patch.object(wizard_restore_plan.restores, "update_restore_plan", side_effect=fail_second):
            self.assertEqual(self.submit(update, approval).status_code, 409)
        self.assertEqual(list(RestorePlan.objects.order_by("pk").values()), before)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_target_installation_change_invalidates_approval(self):
        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        type(self.target).objects.filter(pk=self.target.pk).update(installation_id="different-installation")
        self.assertEqual(self.submit(url, approval).status_code, 409)
        self.assertFalse(RestorePlan.objects.exists())

    def test_explicit_mapping_identity_is_reserved_when_adding_before_it(self):
        url = self.plan_draft([self.mapping("paths", "/data")])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        row = RestorePlan.objects.get()
        self.add_path("/licenses")
        update = self.plan_draft([self.mapping("paths", "/licenses"),
                                 {**self.mapping("paths", "/data"), "mapping_id": row.pk}])
        checklist, approval = self.confirm(update)
        self.assertIsNone(checklist["mappings"][0]["mapping_id"])
        self.assertEqual(checklist["mappings"][1]["mapping_id"], row.pk)
        self.assertEqual(self.submit(update, approval).status_code, 200)
        self.assertEqual(RestorePlan.objects.filter(enabled=True).count(), 2)
        row.refresh_from_db()
        self.assertEqual(row.source_path, "/data")

    def test_competing_drafts_cannot_silently_replace_another_reviewed_save(self):
        first = self.plan_draft([self.mapping()])
        second = self.plan_draft([self.mapping(target="/restored/other")])
        _, first_approval = self.confirm(first)
        _, second_approval = self.confirm(second)
        self.assertEqual(self.submit(first, first_approval).status_code, 200)
        self.assertEqual(self.submit(second, second_approval).status_code, 409)
        self.assertEqual(RestorePlan.objects.filter(enabled=True).count(), 1)
        self.assertEqual(RestorePlan.objects.get(enabled=True).restore_dir, "/restored/all")

    def test_missing_windows_destination_is_created_once_only_after_confirmation(self):
        from apps.agent_integration.services import wizard_restore_destinations as service
        from apps.node.services.capabilities import RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY

        self.add_path("/licenses")
        type(self.target).objects.filter(pk=self.target.pk).update(
            os_name="Windows Server", metadata={"capabilities": [RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY]},
        )
        target = r"E:\HFL-Restore-52"
        paths = {"E:\\"}

        def probe(**params):
            path = params["path"]
            self.assertTrue(params["restore_target"])
            if path not in paths:
                raise service.BackupSourceDirectoryError("path not found", agent_error_code="PATH_NOT_FOUND")
            return {"path": path, "exists": True, "is_dir": True}

        def mkdir(**params):
            self.assertEqual(params, {"organization_id": self.org.pk, "source_id": f"agent:{self.target.pk}",
                                      "parent_path": "E:\\", "name": "HFL-Restore-52"})
            paths.add(target)
            return {"task_id": "mkdir-1"}

        self.directory_probe.side_effect = probe
        url = self.plan_draft([self.mapping("paths", "/data", target), self.mapping("paths", "/licenses", target)],
                              create_missing_target_directories=True)
        with patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create:
            checklist, approval = self.confirm(url)
            self.assertTrue(checklist["creates_target_directories"])
            self.assertEqual([item["action"] for item in checklist["display"]["target_directories"]], ["create"])
            self.assertEqual(checklist["display"]["plan_status"], "enabled")
            self.assertFalse(RestorePlan.objects.exists())
            self.assertEqual(self.submit(url, {**approval, "confirmation_token": "unapproved"}).status_code, 409)
            create.assert_not_called()
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "plan_saved")
            self.assertEqual(result["enabled_mapping_count"], 2)
            self.assertEqual(result["directories"][0]["status"], "created")
            self.assertTrue(result["directories"][0]["verified"])
            self.assertEqual(self.submit(url, approval).json()["data"], result)
            self.assertEqual(create.call_count, 1)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_recovery_plan_creates_nested_destination_parent_first(self):
        from pathlib import PureWindowsPath

        from apps.agent_integration.services import wizard_restore_destinations as service
        from apps.node.services.capabilities import RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY

        self.target.os_name = "Windows Server"
        self.target.metadata = {"capabilities": [RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY]}
        self.target.save(update_fields=["os_name", "metadata"])
        drive = "E:\\"
        target = r"E:\restore\ttt\kk\2469"
        present = {drive}

        def probe(**params):
            path = params["path"]
            if path not in present:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"path": path, "exists": True, "is_dir": True}

        def mkdir(**params):
            self.assertIn(params["parent_path"], present)
            present.add(str(PureWindowsPath(params["parent_path"]) / params["name"]))
            return {"task_id": "mkdir-plan-nested"}

        self.directory_probe.side_effect = probe
        url = self.plan_draft([self.mapping("paths", "/data", target)], create_missing_target_directories=True)
        with patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create:
            checklist, approval = self.confirm(url)
            self.assertEqual(
                [item["path"] for item in checklist["display"]["target_directories"]],
                [r"E:\restore", r"E:\restore\ttt", r"E:\restore\ttt\kk", target],
            )
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual([row["path"] for row in result["directories"]],
                             [r"E:\restore", r"E:\restore\ttt", r"E:\restore\ttt\kk", target])
            self.assertTrue(all(row["status"] == "created" and row["verified"] for row in result["directories"]))
            self.assertEqual(create.call_count, 4)
        self.assertEqual(RestorePlan.objects.count(), 1)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_running_recovery_plan_can_create_missing_nested_destination_after_confirmation(self):
        from pathlib import PurePosixPath

        from apps.agent_integration.services import wizard_restore_destinations as service
        from apps.node.services.capabilities import RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY

        target = "/restored/ttt/2469"
        plan_url = self.plan_draft([self.mapping("paths", "/data", target)])
        _, plan_approval = self.confirm(plan_url)
        self.assertEqual(self.submit(plan_url, plan_approval).status_code, 200)

        self.target.metadata = {"capabilities": [RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY]}
        self.target.save(update_fields=["metadata"])
        present = {"/"}

        def probe(**params):
            path = params["path"]
            if path not in present:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"path": path, "exists": True, "is_dir": True}

        def mkdir(**params):
            self.assertIn(params["parent_path"], present)
            present.add(str(PurePosixPath(params["parent_path"]) / params["name"]))
            return {"task_id": "mkdir-run-plan-nested"}

        self.directory_probe.side_effect = probe
        run = self.draft("restore_plan_run", {
            "source_id": self.agent.pk, "snapshot_id": self.snapshot.pk,
            "create_missing_target_directories": True,
        })
        with patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create, \
             patch(PROBE, return_value={"status": "success"}):
            checklist, approval = self.confirm(run)
            self.assertEqual(
                [item["path"] for item in checklist["display"]["target_directories"]],
                ["/restored", "/restored/ttt", target],
            )
            response = self.submit(run, approval)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "submitted")
            self.assertEqual([row["path"] for row in result["directories"]],
                             ["/restored", "/restored/ttt", target])
            self.assertTrue(all(row["status"] == "created" and row["verified"] for row in result["directories"]))
            self.assertEqual(create.call_count, 3)
        self.assertEqual(RestoreRecord.objects.count(), 1)

    def test_reuse_approval_does_not_authorize_creating_a_now_missing_directory(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        url = self.plan_draft([self.mapping()], create_missing_target_directories=True)
        checklist, approval = self.confirm(url)
        self.assertEqual(checklist["display"]["target_directories"][0]["action"], "reuse")
        self.directory_probe.side_effect = service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
        with patch.object(service, "create_backup_source_directory") as create:
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["data"]["code"], "AGENT_INTEGRATION.TARGET_MISSING")
            create.assert_not_called()
        self.assertFalse(RestorePlan.objects.exists())

    def test_probe_failure_or_existing_file_never_authorizes_creation(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        url = self.plan_draft([self.mapping()], create_missing_target_directories=True)
        with patch.object(service, "create_backup_source_directory") as create:
            self.directory_probe.side_effect = service.BackupSourceDirectoryError("generic Agent error")
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
            self.directory_probe.side_effect = lambda **params: {"path": params["path"], "exists": True, "is_dir": False}
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 409)
            create.assert_not_called()

    def test_missing_parent_and_unadvertised_creation_are_rejected_before_approval(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        self.directory_probe.side_effect = service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
        with patch.object(service, "create_backup_source_directory") as create:
            legacy = self.plan_draft([self.mapping()])
            self.assertEqual(self.client.get(legacy + "checklist/", secure=True).status_code, 409)
            modern = self.plan_draft([self.mapping()], create_missing_target_directories=True)
            self.assertEqual(self.client.get(modern + "checklist/", secure=True).status_code, 409)
            with patch.object(service, "node_supports_capability", return_value=True):
                self.assertEqual(self.client.get(modern + "checklist/", secure=True).status_code, 409)
            create.assert_not_called()

    def test_disabled_source_remains_visible_and_edit_preserves_state_unless_explicit(self):
        url = self.plan_draft([self.mapping()], plan_enabled=False)
        checklist, approval = self.confirm(url)
        self.assertEqual(checklist["display"]["plan_status"], "disabled")
        self.assertEqual(self.submit(url, approval).json()["data"]["plan_status"], "disabled")
        source_url = BASE + f"restore-sources/{self.agent.pk}/"
        state = self.client.get(source_url, secure=True).json()["data"]
        self.assertEqual((state["plan_count"], state["enabled_plan_count"], state["plan_status"]), (1, 0, "disabled"))
        self.assertEqual(len(state["disabled_mappings"]), 1)
        self.assertEqual(state["mappings"], [])
        for flags, expected in (({}, "disabled"), ({"plan_enabled": True}, "enabled")):
            edit = self.plan_draft([self.mapping(target="/restored/new")], **flags)
            _, approval = self.confirm(edit)
            self.assertEqual(self.submit(edit, approval).json()["data"]["plan_status"], expected)
        self.assertTrue(RestorePlan.objects.get().enabled)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_missing_destination_at_run_time_never_creates_or_runs(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        run = self.draft("restore_plan_run", {"source_id": self.agent.pk, "snapshot_id": self.snapshot.pk})
        _, approval = self.confirm(run)
        self.directory_probe.side_effect = service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
        with patch(PROBE) as repo, patch.object(service, "create_backup_source_directory") as create:
            self.assertEqual(self.submit(run, approval).status_code, 409)
            repo.assert_not_called()
            create.assert_not_called()
        self.assertFalse(RestoreRecord.objects.exists())

    def test_partial_directory_result_is_durable_if_plan_save_fails(self):
        from django.core.exceptions import ValidationError
        from apps.agent_integration.services import wizard_restore_plan, wizard_restore_destinations as service

        url = self.plan_draft([self.mapping()])
        _, approval = self.confirm(url)
        self.assertEqual(self.submit(url, approval).status_code, 200)
        prior = list(RestorePlan.objects.values())
        present = {"/restored"}

        def probe(**params):
            if params["path"] not in present:
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"path": params["path"], "exists": True, "is_dir": True}

        def mkdir(**params):
            present.add("/restored/new")
            return {"task_id": "mkdir-1"}

        self.directory_probe.side_effect = probe
        edit = self.plan_draft([self.mapping(target="/restored/new")], create_missing_target_directories=True)
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory", side_effect=mkdir) as create,
              patch.object(wizard_restore_plan.restores, "update_restore_plan", side_effect=ValidationError("rejected"))):
            _, approval = self.confirm(edit)
            response = self.submit(edit, approval)
            self.assertEqual(response.status_code, 200, response.data)
            outcome = response.json()["data"]
            self.assertEqual(outcome["state"], "plan_not_saved")
            self.assertEqual(outcome["directories"][0]["status"], "created")
            self.assertEqual(self.client.get(edit, secure=True).json()["data"]["execution"], outcome)
            self.assertEqual(self.submit(edit, approval).json()["data"], outcome)
            self.assertEqual(create.call_count, 1)
        self.assertEqual(list(RestorePlan.objects.values()), prior)
        self.assertFalse(RestoreRecord.objects.exists())

    def test_legacy_agent_explicit_not_found_uses_the_shared_console_services(self):
        from types import SimpleNamespace
        from apps.node.services.capabilities import RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY
        from apps.source.services.internal import backup_source_directory as service

        self._restore_directory_probe.stop()
        type(self.target).objects.filter(pk=self.target.pk).update(
            metadata={"capabilities": [RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY]},
        )
        present = {"/restored"}

        def agent(**params):
            self.assertEqual(params["node_id"], self.target.pk)
            self.assertTrue(params["payload"]["restore_target"])
            path = params["payload"]["path"]
            if params["kind"] == "path.mkdir":
                present.add(path)
            found = path in present
            return SimpleNamespace(ok=found, timed_out=False, result={"path": path, "exists": found, "is_dir": found},
                                   task_id="agent-task", task=SimpleNamespace(id="agent-task", status="done" if found
                                   else "failed", last_error="" if found else "path not found"))

        url = self.plan_draft([self.mapping()], create_missing_target_directories=True)
        with patch.object(service, "run_agent_task_sync", side_effect=agent) as tasks:
            checklist, approval = self.confirm(url)
            self.assertEqual(checklist["display"]["target_directories"][0]["action"], "create")
            self.assertEqual({call.kwargs["kind"] for call in tasks.call_args_list}, {"path.info"})
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.json()["data"]["directories"][0]["status"], "created")
            mkdir = [call.kwargs for call in tasks.call_args_list if call.kwargs["kind"] == "path.mkdir"]
            self.assertEqual([call["payload"]["path"] for call in mkdir], ["/restored/all"])
        self.assertFalse(RestoreRecord.objects.exists())

    def test_directory_create_permission_is_rechecked_before_submit(self):
        from rest_framework.exceptions import PermissionDenied
        from apps.agent_integration.services import wizard_restore_destinations as service

        def probe(**params):
            if params["path"] == "/restored/all":
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"path": params["path"], "exists": True, "is_dir": True}

        self.directory_probe.side_effect = probe
        url = self.plan_draft([self.mapping()], create_missing_target_directories=True)
        with patch.object(service, "node_supports_capability", return_value=True):
            _, approval = self.confirm(url)
        with (patch.object(service, "_assert_create", side_effect=PermissionDenied("mkdir permission removed")),
              patch.object(service, "create_backup_source_directory") as create):
            self.assertEqual(self.submit(url, approval).status_code, 403)
            create.assert_not_called()
        self.assertFalse(RestorePlan.objects.exists())

    def test_agent_mkdir_timeout_does_not_save_and_is_not_blindly_retried(self):
        from apps.agent_integration.services import wizard_restore_destinations as service

        def probe(**params):
            if params["path"] == "/restored/all":
                raise service.BackupSourceDirectoryError("missing", agent_error_code="PATH_NOT_FOUND")
            return {"path": params["path"], "exists": True, "is_dir": True}

        self.directory_probe.side_effect = probe
        url = self.plan_draft([self.mapping()], create_missing_target_directories=True)
        with (patch.object(service, "node_supports_capability", return_value=True),
              patch.object(service, "create_backup_source_directory", side_effect=service.BackupSourceDirectoryTimeout) as mkdir):
            _, approval = self.confirm(url)
            response = self.submit(url, approval)
            self.assertEqual(response.status_code, 200, response.data)
            outcome = response.json()["data"]
            self.assertEqual(outcome["state"], "plan_not_saved")
            self.assertEqual(outcome["error"]["code"], "TARGET_CREATE_TIMEOUT")
            self.assertEqual(outcome["directories"][0]["status"], "creation_unconfirmed")
            self.assertEqual(self.submit(url, approval).json()["data"], outcome)
            self.assertEqual(mkdir.call_count, 1)
        self.assertFalse(RestorePlan.objects.exists())
        self.assertFalse(RestoreRecord.objects.exists())
