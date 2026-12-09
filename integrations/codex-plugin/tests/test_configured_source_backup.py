"""CLI contracts for whole-source backups and separately confirmed directory edits."""
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import Mock

SPEC = importlib.util.spec_from_file_location("configured_hflctl", str(Path(__file__).resolve().parents[1] /
       "package/skills/hfl-backup-ops/scripts/hflctl.py"))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
UUID = "11000000-0000-4000-8000-000000000001"


class ConfiguredSourceCliTests(unittest.TestCase):
    def setUp(self):
        self.client = hflctl.Client("https://hfl.example.test")
        self.client.request = Mock(return_value={"ok": True})

    def test_configured_sources_and_authoritative_configuration_are_supported_reads(self):
        args = hflctl.arguments(["wizard", "candidates", "configured_source", "--source-id", "52"])
        self.client.wizard("fixture-key", args)
        self.assertEqual(self.client.request.call_args[0][0], "wizard/candidates/")
        self.assertEqual(self.client.request.call_args[0][2], {"kind": "configured_source", "source_id": 52})
        args = hflctl.arguments(["wizard", "backup-source", "52"])
        self.client.wizard("fixture-key", args)
        self.assertEqual(self.client.request.call_args[0][0], "wizard/backup-sources/52/")

    def test_whole_source_run_does_not_need_a_path_argument(self):
        args = hflctl.arguments(["wizard", "create", "backup", "--request-id", UUID, "--source-id", "52", "--run-now", "yes"])
        self.assertEqual(hflctl.wizard_selection(args), {"source_id": 52, "run_now": True})

    def test_batch_directory_metadata_and_cursor_binding(self):
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--path", "C:\\", "--path", "E:\\", "--limit", "100"])
        self.client.wizard("fixture-key", args)
        kwargs = self.client.request.call_args[1]
        self.assertEqual(kwargs["payload"]["queries"], [
            {"source_id": 52, "path": "C:\\", "limit": 100, "cursor": ""},
            {"source_id": 52, "path": "E:\\", "limit": 100, "cursor": ""},
        ])
        self.assertEqual(kwargs["timeout"], 60)
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--source-id", "35"])
        self.client.wizard("fixture-key", args)
        self.assertEqual([q["source_id"] for q in self.client.request.call_args[1]["payload"]["queries"]], [52, 35])
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--source-id", "35", "--cursor", "page-two"])
        with self.assertRaises(hflctl.Failure):
            self.client.wizard("fixture-key", args)

    def test_directory_changes_keep_explicit_path_lists_and_distinct_confirmation(self):
        args = hflctl.arguments(["wizard", "create", "backup_paths", "--request-id", UUID, "--source-id", "52",
                                "--add-path", "D:\\Business", "--add-path", "E:\\Work", "--remove-path", "E:\\Old"])
        self.assertEqual(hflctl.wizard_selection(args), {"source_id": 52, "add_paths": ["D:\\Business", "E:\\Work"],
                                                        "remove_paths": ["E:\\Old"]})
        args = hflctl.arguments(["wizard", "submit", UUID, "--version", "1", "--confirmed", "update_backup_directories"])
        self.client.wizard("fixture-key", args, stdin=io.StringIO("private-fixture-token\n"))
        self.assertEqual(self.client.request.call_args[1]["payload"]["confirmed"], "update_backup_directories")
        self.assertEqual(self.client.request.call_args[1]["timeout"], 120)

    def test_overbroad_or_secret_metadata_queries_fail_before_network(self):
        for argv in (["wizard", "paths", "--source-id", "52", "--limit", "101"],
                     ["wizard", "paths", "--source-id", "52", "--path", "/hfl_api_" + "a"*64],
                     ["wizard", "backup-source", "0"]):
            with self.assertRaises(hflctl.Failure):
                self.client.wizard("fixture-key", hflctl.arguments(argv))
        self.client.request.assert_not_called()

    def test_packaged_skill_keeps_intent_isolation_and_stops_asking_for_known_paths(self):
        guide = (Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        self.assertIn("Run a backup of an already configured backup source", guide)
        self.assertIn("wizard backup-source SOURCE_ID", guide)
        self.assertIn("wizard candidates configured_source", guide)
        self.assertIn("with NO `--source-path`", guide)
        self.assertIn("fictional values are not defaults", guide)
        self.assertIn("the assistant's recommendation is NEVER selection", guide)
        self.assertNotIn("The current CLI has no backup-configuration candidate kind", guide)
