"""New source/proxy CLI input contracts; only synthetic private credentials."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

SPEC = importlib.util.spec_from_file_location("onboarding_hflctl", str(Path(__file__).resolve().parents[1] /
                         "package/skills/hfl-backup-ops/scripts/hflctl.py"))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
DRAFT = "11000000-0000-4000-8000-000000000001"


class SourceOnboardingCliTests(unittest.TestCase):
    def test_candidates_include_proxies_and_nas_without_changing_agent_source_inventory(self):
        for kind in ("source", "proxy", "nas"):
            client = hflctl.Client("https://fixture.example.test")
            client.request = Mock(return_value={"items": []})
            client.wizard("fixture-key", hflctl.arguments(["wizard", "candidates", kind]))
            self.assertEqual(client.request.call_args[0][2], {"kind": kind})

    def test_new_proxy_can_be_standalone_or_return_to_a_nas_draft(self):
        args = hflctl.arguments(["wizard", "create", "proxy_host", "--request-id", DRAFT,
            "--host-name", "New proxy", "--platform", "linux", "--return-draft-id", DRAFT])
        self.assertEqual(hflctl.wizard_selection(args), {"host_name": "New proxy", "platform": "linux", "return_draft_id": DRAFT})
        args = hflctl.arguments(["wizard", "create", "proxy_host", "--request-id", DRAFT, "--host-name", "Independent", "--platform", "linux"])
        self.assertNotIn("return_draft_id", hflctl.wizard_selection(args))
        self.assertEqual(hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "prepare_proxy_enrollment"]).confirmed,
                         "prepare_proxy_enrollment")

    def test_nas_choice_and_resume_ids_are_nonsecret_draft_fields(self):
        args = hflctl.arguments(["wizard", "create", "source_nas", "--request-id", DRAFT, "--source-name", "Team NAS",
            "--nas-protocol", "nfs", "--nas-server", "nas.example.test", "--nas-path", "/exports/team",
            "--proxy-choice", "new", "--proxy-id", "42", "--proxy-draft-id", DRAFT])
        self.assertEqual(hflctl.wizard_selection(args), {"source_name": "Team NAS", "nas_protocol": "nfs", "nas_server": "nas.example.test",
            "nas_path": "/exports/team", "proxy_choice": "new", "proxy_id": 42, "proxy_draft_id": DRAFT})

    def test_smb_secret_file_is_read_only_at_confirmed_submit_and_not_in_the_result(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root).resolve() / "private.json"
            credentials = {"username": "fixture-user", "password": " synthetic-secret-with-spaces "}
            path.write_text(json.dumps(credentials))
            path.chmod(0o600)
            args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_source_nas",
                "--nas-credentials-file", str(path)])
            client = hflctl.Client("https://fixture.example.test")
            client.request = Mock(return_value={"state": "source_created"})
            result = client.wizard("fixture-key", args, stdin=io.StringIO("private-checklist-token\n"))
            self.assertEqual(client.request.call_args[1]["payload"]["nas_credentials"], credentials)
            self.assertNotIn("synthetic-secret", str(result))
            self.assertNotIn("nas_credentials", hflctl.wizard_selection(args))
            self.assertEqual(json.loads(path.read_text()), credentials)

    def test_credentials_file_is_rejected_for_other_operations_before_it_is_read(self):
        args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "prepare_proxy_enrollment",
            "--nas-credentials-file", "/does-not-exist/private.json"])
        client = hflctl.Client("https://fixture.example.test")
        client.request = Mock()
        with self.assertRaises(hflctl.Failure):
            client.wizard("fixture-key", args, stdin=io.StringIO("private-checklist-token\n"))
        client.request.assert_not_called()

    def test_private_credentials_reject_symlinks_permissions_hardlinks_and_non_json_content(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root).resolve()
            path = base / "private.json"
            path.write_text('{"username":"fixture","password":"fixture-secret"}')
            path.chmod(0o644)
            for candidate in (str(path), "relative.json"):
                with self.assertRaises(hflctl.Failure):
                    hflctl.read_private_nas_credentials(candidate)
            path.chmod(0o600)
            link = base / "link.json"
            link.symlink_to(path)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_nas_credentials(str(link))
            hardlink = base / "hardlink.json"
            os.link(path, hardlink)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_nas_credentials(str(path))
            hardlink.unlink()
            for value in ('{"token":"fixture-secret"}', 'not-json fixture-secret', 'x' * 8193):
                path.write_text(value)
                with self.assertRaises(hflctl.Failure) as error:
                    hflctl.read_private_nas_credentials(str(path))
                self.assertNotIn("fixture-secret", str(error.exception))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX private-file input only")
    def test_private_credentials_reject_fifo_without_waiting_for_a_writer(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root).resolve() / "private.json"
            os.mkfifo(path, 0o600)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_nas_credentials(str(path))
