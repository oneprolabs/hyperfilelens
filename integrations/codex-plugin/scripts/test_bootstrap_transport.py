"""Python 3.6-compatible bootstrap contracts, independent of release build tools."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

INSTALLER = Path(__file__).resolve().parents[3] / "src/backend/apps/agent_integration/assets/install.py"
SPEC = importlib.util.spec_from_file_location("bootstrap_transport", str(INSTALLER))
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)
ID = "11000000-0000-4000-8000-000000000001"


class BootstrapTransportTests(unittest.TestCase):
    def test_installation_and_connection_have_separate_receipt_states(self):
        for previous, unchanged, expected in ((None, False, "installed"), ("0.7.0", False, "upgraded"),
                                               ("0.7.1", True, "already_current"), ("0.8.0", False, "rolled_back"),
                                               ("0.7.1", False, "reinstalled")):
            args = SimpleNamespace(connect_stdin=True)
            buffer = io.StringIO()
            with self.subTest(expected=expected), contextlib.redirect_stdout(buffer), \
                 patch.object(bootstrap, "connect_device", return_value="connected"):
                bootstrap.report_installation(args, [], Path("."), {}, "0.7.1", previous, unchanged)
            receipt = json.loads(buffer.getvalue().split("=", 1)[1])
            self.assertEqual(receipt["installation"], expected)
            self.assertEqual(receipt["connection"], "connected")
            self.assertEqual(receipt["version"], "0.7.1")

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), patch.object(bootstrap, "connect_device", side_effect=bootstrap.Failure("Denied")):
            with self.assertRaises(bootstrap.Failure):
                bootstrap.report_installation(SimpleNamespace(connect_stdin=True), [], Path("."), {}, "0.7.1", None, False)
        self.assertEqual(json.loads(buffer.getvalue().split("=", 1)[1]),
                         {"version": "0.7.1", "installation": "installed", "connection": "failed"})

    def test_verification_never_reports_an_organization_from_an_unverified_context(self):
        command = ["python", "-I", "-S", "verified-cli.py"]
        cases = (({"instance": "https://other.example.test", "organization": {"name": "Wrong organization"}},
                  {"verification": "context_unverified"}),
                 ({"instance": "https://hfl.example.test", "organization": {"name": "Verified organization"}},
                  {"verification": "verified", "organization": "Verified organization"}))
        for identity, expected in cases:
            with self.subTest(expected=expected), patch.object(bootstrap, "call", side_effect=[
                json.dumps(identity).encode(), b'{"tasks": []}',
            ]):
                self.assertEqual(bootstrap.verify_connection(command, Path("."), {}, "https://hfl.example.test"), expected)

    def test_user_permission_connection_verifies_menu_without_requiring_backup_read_permission(self):
        identity = {"instance": "https://hfl.example.test", "organization": {"name": "Verified organization"},
                    "authorization": {"mode": "user_permissions"}}
        for ready in (False, True):
            with self.subTest(ready=ready), patch.object(bootstrap, "call", side_effect=[
                json.dumps(identity).encode(),
                json.dumps({"topics": [{"id": "1", "flows": []}], "operations_ready": ready}).encode(),
            ]) as call:
                result = bootstrap.verify_connection(["verified-cli"], Path("."), {}, "https://hfl.example.test")
                self.assertEqual(result, {"verification": "verified", "organization": "Verified organization",
                                          "authorization": "user_permissions", "operations_ready": ready})
                self.assertEqual(call.call_args[0][0], ["verified-cli", "wizard", "help"])

    def test_lan_compatibility_is_forwarded_only_as_a_mode_not_as_a_credential_argument(self):
        args = SimpleNamespace(origin="https://192.0.2.10:11443", key_id=ID, standalone=False, allow_unverified_tls=True)
        with patch.object(bootstrap.subprocess, "run", return_value=Mock(returncode=0)) as run:
            bootstrap.connect_device(args, ["verified-cli.py"], Path("."), {})
        self.assertEqual(run.call_args[0][0], ["verified-cli.py", "connect", "--url", args.origin,
                                             "--enrollment-stdin", "--key-id", ID, "--allow-unverified-tls"])
        self.assertNotIn("input", run.call_args[1])
        self.assertNotIn("stdin", run.call_args[1])

    def test_terminal_token_goes_to_verified_cli_through_a_pipe(self):
        args = SimpleNamespace(origin="https://hfl.example.test", key_id=ID, standalone=False)
        token = "hfl_connect_" + "a" * 64
        with patch.object(sys, "stdin", Mock(isatty=lambda: True)), \
             patch.object(bootstrap.getpass, "getpass", return_value=token) as read, \
             patch.object(bootstrap.subprocess, "run", return_value=Mock(returncode=0)) as run:
            self.assertEqual(bootstrap.connect_device(args, ["verified-cli.py"], Path("."), {}), "connected")
        self.assertIn("HFL_ENROLLMENT_READY", read.call_args[0][0])
        self.assertNotIn(token, run.call_args[0][0])
        self.assertEqual(run.call_args[1]["input"], (token + "\n").encode("ascii"))
        self.assertEqual(run.call_args[1]["env"], {})

    def test_terminal_without_no_echo_support_cannot_redeem_a_token(self):
        args = SimpleNamespace(origin="https://hfl.example.test", key_id=ID, standalone=False)
        with patch.object(sys, "stdin", Mock(isatty=lambda: True)), \
             patch.object(bootstrap.getpass, "getpass", side_effect=bootstrap.getpass.GetPassWarning), \
             patch.object(bootstrap.subprocess, "run") as run:
            with self.assertRaisesRegex(bootstrap.Failure, "without echoing"):
                bootstrap.connect_device(args, ["verified-cli.py"], Path("."), {})
        run.assert_not_called()

    def test_wrong_origin_or_missing_deployment_opt_in_stops_before_codex_or_archive(self):
        origin = "https://192.0.2.10:11443"
        for advertised in (None, "https://another.example.test"):
            with self.subTest(advertised=advertised), patch.object(sys, "argv", [
                "install.py", "--allow-unverified-tls", "--connect-stdin", "--key-id", ID, origin, "0.7.9",
            ]), patch.object(sys, "stdin", io.StringIO()), patch.object(bootstrap, "native_target", return_value="macos"), \
                 patch.object(bootstrap, "download", return_value=json.dumps({"unverified_tls_origin": advertised}).encode()) as download, \
                 patch.object(bootstrap, "codex_command") as codex, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bootstrap.main(), 1)
                download.assert_called_once_with(origin, False, "", 16384, allow_unverified_tls=True)
                codex.assert_not_called()

    def test_download_only_accepts_http_200_and_never_follows_redirects(self):
        response = Mock(status=302)
        connection = Mock()
        connection.getresponse.return_value = response
        with patch.object(bootstrap.http.client, "HTTPSConnection", return_value=connection) as factory:
            with self.assertRaisesRegex(bootstrap.Failure, "redirects are not allowed"):
                bootstrap.download("https://192.0.2.10:11443", False, "install.py", 100000, allow_unverified_tls=True)
        factory.assert_called_once()
        self.assertFalse(factory.call_args[1]["context"].check_hostname)
        connection.request.assert_called_once()
        response.read.assert_not_called()
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
