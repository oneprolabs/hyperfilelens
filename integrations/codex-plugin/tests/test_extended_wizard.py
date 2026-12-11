"""Native CLI contracts for the newly confirmed operations; no live secrets."""
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

SPEC = importlib.util.spec_from_file_location("extended_hflctl", str(Path(__file__).resolve().parents[1] /
                         "package/skills/hfl-backup-ops/scripts/hflctl.py"))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
DRAFT = "11000000-0000-4000-8000-000000000001"


class ExtendedCliTests(unittest.TestCase):
    def test_one_time_restore_inventories_are_read_only_and_source_scoped(self):
        client = hflctl.Client("https://hfl.example.test")
        empty = {"kind": "restore_snapshot", "items": [], "truncated": False}
        client.request = Mock(return_value=empty)
        args = hflctl.arguments(["wizard", "candidates", "restore_snapshot"])
        with self.assertRaises(hflctl.Failure):
            client.wizard("fixture-key", args)
        client.request.assert_not_called()

        args = hflctl.arguments(["wizard", "candidates", "restore_source", "--source-id", "53"])
        client.wizard("fixture-key", args)
        client.request.assert_called_once_with("wizard/candidates/", "fixture-key",
                                               {"kind": "restore_source", "source_id": 53})
        args = hflctl.arguments(["wizard", "candidates", "restore_snapshot", "--source-id", "53"])
        self.assertEqual(client.wizard("fixture-key", args), empty)
        client.request.assert_called_with("wizard/candidates/", "fixture-key",
                                          {"kind": "restore_snapshot", "source_id": 53})
        client.request.side_effect = hflctl.Failure("permission denied")
        with self.assertRaisesRegex(hflctl.Failure, "permission denied"):
            client.wizard("fixture-key", args)

    def test_restore_roots_require_source_and_snapshot_and_use_only_a_read(self):
        client = hflctl.Client("https://hfl.example.test")
        client.request = Mock(return_value={"kind": "restore_root", "items": [], "truncated": False})
        for argv in (("restore_root", "--source-id", "53"), ("restore_root", "--snapshot-id", "41"),
                     ("snapshot", "--source-id", "53", "--snapshot-id", "41")):
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", hflctl.arguments(["wizard", "candidates", *argv]))
        client.request.assert_not_called()
        args = hflctl.arguments(["wizard", "candidates", "restore_root", "--source-id", "53", "--snapshot-id", "41",
                                 "--source-path", "/fixture/file"])
        result = client.wizard("fixture-key", args)
        self.assertEqual(result["kind"], "restore_root")
        client.request.assert_called_once_with("wizard/candidates/", "fixture-key", {
            "kind": "restore_root", "source_id": 53, "snapshot_id": 41, "source_path": "/fixture/file",
        })

    def test_remote_windows_issues_once_and_returns_the_server_command_verbatim(self):
        client = hflctl.Client("https://hfl.example.test")
        server_result = {"state": "enrollment_prepared", "draft_id": DRAFT, "platform": "windows",
                         "command_format": "console_powershell",
                         "deployment": {"method": "manual"}, "sensitive": True,
                         "installation_executed": False, "starts_backup": False, "command": "server-command-fixture  "}
        client.request = Mock(return_value=server_result)
        argv = ["wizard", "windows-install-command", "--request-id", DRAFT]
        with self.assertRaises(hflctl.Failure):
            client.wizard("fixture-api-credential", hflctl.arguments(argv))
        client.request.assert_not_called()
        args = hflctl.arguments(argv + ["--show-sensitive-command"])
        result = client.wizard("fixture-api-credential", args)
        self.assertEqual(result, server_result)
        client.request.assert_called_once_with("wizard/windows-install-command/", "fixture-api-credential",
                                               payload={"request_id": DRAFT, "command_format": "console_powershell"})
        client.request.return_value = {**server_result, "deployment": {"method": "local"}}
        with self.assertRaises(hflctl.Failure):
            client.wizard("fixture-api-credential", args)
        client.request.return_value = {**server_result, "command_format": None}
        with self.assertRaises(hflctl.Failure):
            client.wizard("fixture-api-credential", args)

    def test_automatic_cli_never_runs_a_direct_manual_windows_enrollment(self):
        client = Mock()
        client.request.return_value = {"kind": "host", "execution": {"state": "enrollment_prepared",
                                        "operation": "issue_windows_manual_command"}}
        with self.assertRaises(hflctl.Failure):
            hflctl.install_host(client, "fixture-api-credential", "wizard/drafts/fixture/", DRAFT)
        client.request.assert_called_once_with("wizard/drafts/fixture/", "fixture-api-credential")

    def test_every_new_kind_and_explicit_confirmation_are_supported(self):
        for kind, operation in (("host", "prepare_host_enrollment"), ("restore", "restore_once"),
                                ("restore_plan", "create_restore_plan"), ("restore_plan_run", "run_restore_plan"),
                                ("backup_policy", "update_backup_policy"), ("file_filter_rule", "update_file_filter_rule")):
            with self.subTest(kind=kind):
                args = hflctl.arguments(["wizard", "create", kind, "--request-id", DRAFT])
                self.assertEqual(args.kind, kind)
                client = hflctl.Client("https://hfl.example.test")
                client.request = Mock(return_value={"state": "submitted"})
                args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", operation])
                client.wizard("fixture-api-credential", args, stdin=io.StringIO("private-fixture-token\n"))
                self.assertEqual(client.request.call_args[1]["payload"]["confirmed"], operation)

    def test_restore_and_rule_edit_selection_keep_explicit_ids_and_booleans(self):
        args = hflctl.arguments(["wizard", "create", "restore", "--request-id", DRAFT,
            "--source-id", "1", "--snapshot-id", "2", "--source-path", "/data", "--target-source-id", "3", "--target-path", "/restore/data"])
        self.assertEqual(hflctl.wizard_selection(args)["target_source_id"], 3)
        args = hflctl.arguments(["wizard", "create", "backup_policy", "--request-id", DRAFT,
                                "--rule-id", "4", "--is-active", "no", "--rule-name", "Renamed"])
        self.assertEqual(hflctl.wizard_selection(args), {"rule_id": 4, "is_active": False, "rule_name": "Renamed"})
        self.assertEqual(hflctl.arguments(["wizard", "candidates", "restore_plan"]).kind, "restore_plan")

    def test_host_export_is_private_exclusive_and_never_prints_the_script(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root).resolve() / "installer.sh"
            client = Mock()
            client.request.return_value = {"sensitive": True, "platform": "linux", "script": "#!/bin/sh\nsecret_fixture\n"}
            output = hflctl.export_host_installer(client, "fixture-key", "wizard/drafts/fixture/", str(path))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("secret_fixture", str(output))
            self.assertFalse(output["executed"])
            self.assertIn("secret_fixture", path.read_text())
            with self.assertRaises(hflctl.Failure):
                hflctl.export_host_installer(client, "fixture-key", "wizard/drafts/fixture/", str(path))
            self.assertEqual(client.request.call_count, 1)

    def test_host_export_rejects_symlinks_and_relative_or_insecure_paths(self):
        client = Mock()
        with tempfile.TemporaryDirectory() as root:
            base = Path(root).resolve()
            (base / "target").write_text("must remain unchanged")
            (base / "link").symlink_to(base / "target")
            for output in ("relative.sh", str(base / "link")):
                with self.assertRaises(hflctl.Failure):
                    hflctl.export_host_installer(client, "fixture-key", "wizard/drafts/fixture/", output)
            base.chmod(0o777)
            try:
                with self.assertRaises(hflctl.Failure):
                    hflctl.export_host_installer(client, "fixture-key", "wizard/drafts/fixture/", str(base / "new.sh"))
            finally:
                base.chmod(0o700)
        client.request.assert_not_called()
