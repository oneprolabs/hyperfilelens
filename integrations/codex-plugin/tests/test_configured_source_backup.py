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
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--path", "C:\\", "--path", "E:\\",
                                 "--path", "E:\\folder\\data", "--limit", "100"])
        self.client.wizard("fixture-key", args)
        kwargs = self.client.request.call_args[1]
        self.assertEqual(kwargs["payload"]["queries"], [
            {"source_id": 52, "path": "C:\\", "limit": 100, "cursor": ""},
            {"source_id": 52, "path": "E:\\", "limit": 100, "cursor": ""},
            {"source_id": 52, "path": "E:\\folder\\data", "limit": 100, "cursor": ""},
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

    @staticmethod
    def inventory_page(path, entries=()):
        return {"results": [{"source_id": 52, "requested_path": path, "state": "listed",
                             "path": path, "root": {"path": path, "selectable": True, "protected": False},
                             "entries": list(entries), "has_more": False,
                             "next_cursor": ""}]}

    @staticmethod
    def directory(path, name):
        return {"path": path, "name": name, "path_type": "directory", "selectable": True,
                "protected": False}

    def test_shell_damaged_windows_path_recovers_a_unique_agent_directory(self):
        root = self.inventory_page("E:\\", [self.directory("E:\\TestDirectory", "TestDirectory")])
        parent = self.inventory_page("E:\\TestDirectory", [
            self.directory("E:\\TestDirectory\\BackupFolder", "BackupFolder"),
        ])
        confirmed = self.inventory_page("E:\\TestDirectory\\BackupFolder")
        self.client.request.side_effect = [root, parent, confirmed]
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--path",
                                 "E:TestDirectoryBackupFolder", "--limit", "100"])

        result = self.client.wizard("fixture-key", args)

        self.assertEqual(result["results"][0]["requested_path"], "E:\\TestDirectory\\BackupFolder")
        self.assertEqual(result["path_recovery"], {
            "status": "resolved",
            "submitted_path": "E:TestDirectoryBackupFolder",
            "resolved_path": "E:\\TestDirectory\\BackupFolder",
            "confirmation": "agent_directory_listing",
        })
        self.assertEqual([call.kwargs["payload"]["queries"][0]["path"]
                          for call in self.client.request.call_args_list], [
            "E:\\", "E:\\TestDirectory", "E:\\TestDirectory\\BackupFolder",
        ])

    def test_shell_damaged_windows_path_with_ambiguous_match_stops_before_confirmation(self):
        root = self.inventory_page("E:\\", [
            self.directory("E:\\Foo", "Foo"), self.directory("E:\\Fo", "Fo"),
        ])
        foo = self.inventory_page("E:\\Foo", [self.directory("E:\\Foo\\bar", "bar")])
        fo = self.inventory_page("E:\\Fo", [self.directory("E:\\Fo\\obar", "obar")])
        self.client.request.side_effect = [root, fo, foo]
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--path", "E:Foobar"])
        with self.assertRaisesRegex(hflctl.Failure, "quote Windows paths"):
            self.client.wizard("fixture-key", args)
        self.assertEqual(self.client.request.call_count, 3)

    def test_shell_damaged_windows_path_requires_selectable_confirmed_root(self):
        root = self.inventory_page("E:\\", [self.directory("E:\\System", "System")])
        confirmed = self.inventory_page("E:\\System")
        confirmed["results"][0]["root"].update(selectable=False, protected=True)
        self.client.request.side_effect = [root, confirmed]
        args = hflctl.arguments(["wizard", "paths", "--source-id", "52", "--path", "E:System"])
        with self.assertRaisesRegex(hflctl.Failure, "could not be confirmed by the Agent"):
            self.client.wizard("fixture-key", args)
        self.assertEqual(self.client.request.call_count, 2)

    def test_unresolved_windows_path_and_path_writes_keep_quoting_guidance(self):
        self.client.request.return_value = self.inventory_page("E:\\")
        cases = (
            ["wizard", "paths", "--source-id", "52", "--path", "E:folder"],
            ["wizard", "create", "backup_paths", "--request-id", UUID, "--source-id", "52",
             "--add-path", "E:folder"],
            ["wizard", "create", "repository", "--request-id", UUID, "--repository-path", "C:"],
            ["wizard", "create", "restore", "--request-id", UUID, "--mapping",
             '{"scope":"paths","source_path":"E:folder","target_source_id":1,"target_path":"D:\\\\restore"}'],
        )
        for argv in cases[1:]:
            with self.subTest(argv=argv), self.assertRaisesRegex(
                hflctl.Failure, "single quotes on macOS/Linux or double quotes in PowerShell"
            ):
                self.client.wizard("fixture-key", hflctl.arguments(argv))
        with self.assertRaisesRegex(hflctl.Failure, "single quotes on macOS/Linux or double quotes in PowerShell"):
            self.client.wizard("fixture-key", hflctl.arguments(cases[0]))

    def test_packaged_skill_requires_shell_safe_windows_paths(self):
        guide = (Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        self.assertIn("single quotes on macOS/Linux", guide)
        self.assertIn("double quotes in PowerShell", guide)
        self.assertIn("If `hflctl wizard paths` receives a drive-relative value", guide)

    def test_packaged_skill_keeps_intent_isolation_and_stops_asking_for_known_paths(self):
        guide = (Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        self.assertIn("Run a backup of an already configured backup source", guide)
        self.assertIn("wizard backup-source SOURCE_ID", guide)
        self.assertIn("wizard candidates configured_source", guide)
        self.assertIn("with NO `--source-path`", guide)
        self.assertIn("fictional values are not defaults", guide)
        self.assertIn("the assistant's recommendation is NEVER selection", guide)
        self.assertNotIn("The current CLI has no backup-configuration candidate kind", guide)
