"""Source-level recovery-plan CLI and instruction contracts, without network I/O."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("restore_plan_cli", ROOT / "package/skills/hfl-backup-ops/scripts/hflctl.py")
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
UUID = "11000000-0000-4000-8000-000000000001"


class RecoveryPlanCliTests(unittest.TestCase):
    def test_source_plan_read_is_one_scoped_read_request(self):
        client = cli.Client("https://hfl.example.test")
        client.request = Mock(return_value={"plan_count": 1, "mappings": []})
        args = cli.arguments(["wizard", "restore-source", "7"])
        client.wizard("fixture", args)
        client.request.assert_called_once_with("wizard/restore-sources/7/", "fixture")

    def test_restore_plan_snapshots_uses_read_only_paginated_route(self):
        client = cli.Client("https://hfl.example.test")
        client.request = Mock(return_value={"items": [], "has_next": False})
        args = cli.arguments(["wizard", "restore-plan-snapshots", "7", "--page", "2", "--page-size", "5"])
        client.wizard("fixture", args)
        client.request.assert_called_once_with("wizard/restore-sources/7/snapshots/", "fixture",
                                              {"page": 2, "page_size": 5})

    def test_whole_snapshot_does_not_invent_path_or_pin_preview_snapshot(self):
        client = cli.Client("https://hfl.example.test")
        client.request = Mock(return_value={"state": "draft"})
        args = cli.arguments(["wizard", "create", "restore_plan", "--request-id", UUID, "--source-id", "7",
            "--scope", "snapshot", "--target-source-id", "7",
            "--target-path", "E:\\restore-independent"])
        client.wizard("fixture", args)
        choice = client.request.call_args[1]["payload"]["selection"]
        self.assertEqual(choice["scope"], "snapshot")
        self.assertNotIn("snapshot_policy", choice)
        self.assertNotIn("source_path", choice)
        self.assertNotIn("snapshot_id", choice)
        self.assertEqual(client.request.call_count, 1)

    def test_creation_and_enable_intents_are_explicit_booleans(self):
        base = ["wizard", "create", "restore_plan", "--request-id", UUID, "--source-id", "7"]
        self.assertNotIn("create_missing_target_directories", cli.wizard_selection(cli.arguments(base)))
        args = cli.arguments(base + ["--create-missing-target-directories", "yes", "--plan-enabled", "no"])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 7, "create_missing_target_directories": True,
                                                      "plan_enabled": False})

    def test_multiple_windows_paths_are_one_draft_with_mapping_list(self):
        choices = [{"scope": "paths", "source_path": path, "target_source_id": 7,
                    "target_path": target} for path, target in ((r"E:\data", r"E:\restore\data"),
                                                               (r"E:\installer.exe", r"E:\restore\software"))]
        argv = ["wizard", "create", "restore_plan", "--request-id", UUID, "--source-id", "7"]
        for choice in choices:
            argv += ["--mapping", json.dumps(choice)]
        client = cli.Client("https://hfl.example.test")
        client.request = Mock(return_value={"state": "draft"})
        client.wizard("fixture", cli.arguments(argv))
        self.assertEqual(client.request.call_count, 1)
        self.assertEqual(client.request.call_args[1]["payload"]["selection"]["mappings"], choices)

    def test_run_source_plan_uses_distinct_run_draft(self):
        args = cli.arguments(["wizard", "create", "restore_plan_run", "--request-id", UUID, "--source-id", "7", "--snapshot-id", "2461"])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 7, "snapshot_id": 2461})
        self.assertEqual(args.kind, "restore_plan_run")

    def test_private_or_unknown_mapping_input_is_rejected_before_request(self):
        for value in ('[]', 'not json', '{"password":"private"}', '{"scope":"snapshot","key":"private"}'):
            with self.subTest(value=value), self.assertRaises(cli.Failure):
                cli.arguments(["wizard", "create", "restore_plan", "--request-id", UUID, "--mapping", value])

    def test_mapping_count_is_bounded(self):
        args = ["wizard", "create", "restore_plan", "--request-id", UUID, "--source-id", "7"]
        for _ in range(21):
            args += ["--mapping", json.dumps({"scope": "snapshot", "target_source_id": 7, "target_path": "/restore"})]
        client = cli.Client("https://hfl.example.test")
        client.request = Mock()
        with self.assertRaises(cli.Failure):
            client.wizard("fixture", cli.arguments(args))
        client.request.assert_not_called()

    def test_skill_distinguishes_plan_mapping_scope_and_save_from_run(self):
        skill = (ROOT / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        for text in ("one backup source", "ONE `restore_plan` draft", "Entire snapshot (recommended",
                     "Selected backed-up paths", "must not be displayed", "create target directories",
                     "snapshot when running it", "Approval to save a plan covers saving only"):
            self.assertTrue(text in skill, text)
        self.assertNotIn("Reusable plan: use the same explicit arguments", skill)

    def test_destination_error_exposes_only_allowlisted_explanation(self):
        response = Mock()
        response.read.return_value = json.dumps({"data": {"code": "AGENT_INTEGRATION.TARGET_PARENT_MISSING",
            "meta": {"diagnostic": "do not print this"},
            "errors": [{"field": "target_path", "message": "/restored/missing"}]}}).encode()
        output = str(cli.wizard_conflict(response))
        self.assertIn("TARGET_PARENT_MISSING", output)
        self.assertIn("select an existing parent", output)
        self.assertIn("/restored/missing", output)
        self.assertNotIn("do not print this", output)
        response.read.return_value = b'{"data":{"code":"AGENT_INTEGRATION.unexpected"}}'
        self.assertNotIn("unexpected", str(cli.wizard_conflict(response)))
