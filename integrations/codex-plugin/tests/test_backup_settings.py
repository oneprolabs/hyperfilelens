"""Fixed-route settings reads and explicit change/continuation intent; no live HFL."""
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import Mock

SKILL = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops"
SPEC = importlib.util.spec_from_file_location("settings_hflctl", str(SKILL / "scripts/hflctl.py"))
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
ID = "11000000-0000-4000-8000-000000000001"


class BackupSettingsCliTests(unittest.TestCase):
    def setUp(self):
        self.client = cli.Client("https://hfl.example.test")
        self.client.request = Mock(return_value={"state": "configuration_updated", "starts_backup": False})

    def test_configuration_read_uses_a_fixed_source_scoped_route(self):
        self.client.wizard("fixture-key", cli.arguments(["wizard", "configuration-source", "52"]))
        self.client.request.assert_called_once_with("wizard/configuration-sources/52/", "fixture-key")
        for value in ("0", "-1", str(2**63)):
            with self.assertRaises(cli.Failure):
                self.client.wizard("fixture-key", cli.arguments(["wizard", "configuration-source", value]))

    def test_edit_intent_is_explicit_and_keeps_omitted_fields_out(self):
        args = cli.arguments(["wizard", "create", "backup_settings", "--request-id", ID, "--source-id", "52",
                              "--add-path", "/business", "--policy-id", "12", "--continue-backup", "yes"])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 52, "add_paths": ["/business"], "policy_id": 12,
                                                    "continue_backup": True})
        self.client.wizard("fixture-key", args)
        payload = self.client.request.call_args[1]["payload"]
        self.assertEqual(payload["kind"], "backup_settings")
        self.assertNotIn("filter_id", payload["selection"])
        self.assertNotIn("run_now", payload["selection"])
        self.assertNotIn("source_path", payload["selection"])

    def test_detach_requires_clear_flag_and_continuation_defaults_to_absent(self):
        args = cli.arguments(["wizard", "create", "backup_settings", "--request-id", ID, "--source-id", "52", "--clear-policy"])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 52, "clear_policy": True})
        args = cli.arguments(["wizard", "create", "backup_settings", "--request-id", ID, "--source-id", "52",
                              "--clear-filter", "--continue-backup", "no"])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 52, "clear_filter": True, "continue_backup": False})

    def test_edit_submit_sends_distinct_confirmation_via_private_stdin(self):
        args = cli.arguments(["wizard", "submit", ID, "--version", "2", "--confirmed", "update_backup_configuration"])
        result = self.client.wizard("fixture-key", args, stdin=io.StringIO("private-fixture-confirmation\n"))
        self.assertFalse(result["starts_backup"])
        self.client.request.assert_called_once_with("wizard/drafts/" + ID + "/submit/", "fixture-key",
            payload={"version": 2, "confirmed": "update_backup_configuration", "confirmation_token": "private-fixture-confirmation"},
            timeout=120)

    def test_edit_path_limits_are_the_same_as_legacy_path_edits(self):
        argv = ["wizard", "create", "backup_settings", "--request-id", ID, "--source-id", "52"]
        for i in range(13):
            argv += ["--add-path", "/business-" + str(i)]
        with self.assertRaises(cli.Failure):
            self.client.wizard("fixture-key", cli.arguments(argv))
        self.client.request.assert_not_called()

    def test_help_example_is_source_level_and_settings_have_a_separate_run_gate(self):
        guide = (SKILL / "SKILL.md").read_text()
        example = next(row for row in guide.splitlines() if '"Example: 1.1,' in row)
        sample = example.split('"Example:', 1)[1].split('"', 1)[0]
        self.assertIn("backup source", sample)
        self.assertNotIn("/", sample)
        self.assertNotIn(chr(92), sample)
        self.assertNotIn("directory on", sample)
        self.assertIn("wizard configuration-source SOURCE_ID", guide)
        self.assertIn("update_backup_configuration", guide)
        self.assertIn("--continue-backup yes", guide)
        self.assertIn("Do not add a separate mandatory yes/no question", guide)
        self.assertIn("Never reuse the old draft/token", guide)
