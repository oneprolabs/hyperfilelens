"""Authorized local/SSH deployment and manual fallback. All processes are mocked."""
import base64
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/scripts/hflctl.py"
SPEC = importlib.util.spec_from_file_location("deploy_hflctl", str(MODULE))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
ID = "11000000-0000-4000-8000-000000000001"
ENDPOINT = "wizard/drafts/" + ID + "/"
CAPABILITY = "isolated-sensitive-enrollment-fixture"


class HostDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.deployment = {"method": "ssh", "remote_host": "windows.example.test", "remote_user": "backup", "remote_port": 22}
        self.info = {"platform": "windows", "deployment": self.deployment, "command": "manual command " + CAPABILITY,
                     "sensitive": True}
        self.execution = {"state": "enrollment_prepared", "enrollment_status": "awaiting_installation", "deployment": self.deployment}
        self.current = {"kind": "host", "execution": self.execution}
        self.script = {"platform": "windows", "sensitive": True, "script": "private bootstrap " + CAPABILITY}
        self.registered = {"kind": "host", "execution": {**self.execution, "enrollment_status": "registered",
                             "sources": [{"id": 3, "availability": "offline"}]}}
        self.client.request.side_effect = [self.current, self.info, self.script, self.registered]
        self.binary = patch.object(hflctl, "_installation_binary", side_effect=lambda name: "/usr/bin/" + name)
        self.binary.start()
        self.addCleanup(self.binary.stop)
        self.real_reserve_installation = hflctl._reserve_installation
        self.reserve = patch.object(hflctl, "_reserve_installation", return_value=True)
        self.reserve_mock = self.reserve.start()
        self.addCleanup(self.reserve.stop)
        self.process = patch.object(hflctl.subprocess, "run")
        self.run = self.process.start()
        self.addCleanup(self.process.stop)
        self.run.side_effect = [Mock(returncode=0, stdout=b"Win32NT"), Mock(returncode=0)]

    def install(self):
        return hflctl.install_host(self.client, "api-key-fixture", ENDPOINT, ID)

    def test_windows_ssh_installs_with_strict_keys_and_sensitive_stdin_only(self):
        result = self.install()
        self.assertEqual(result["state"], "registered")
        self.assertEqual(result["execution"]["sources"][0]["availability"], "offline")
        self.assertEqual(self.run.call_count, 2)
        args, kwargs = self.run.call_args
        command = args[0]
        for flag in ("BatchMode=yes", "PasswordAuthentication=no", "StrictHostKeyChecking=yes", "ForwardAgent=no"):
            self.assertIn(flag, command)
        self.assertIn("windows.example.test", command)
        self.assertNotIn(CAPABILITY, str(command))
        self.assertNotIn("api-key-fixture", str(command))
        self.assertNotIn("shell", kwargs)
        self.assertNotIn("env", kwargs)
        self.assertIn(CAPABILITY.encode(), kwargs["input"])
        self.assertIs(kwargs["stdout"], hflctl.subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], hflctl.subprocess.DEVNULL)
        wrapper = base64.b64decode(command[-1].split()[-1]).decode("utf-16-le")
        self.assertIn("[Console]::In.ReadToEnd()", wrapper)
        self.assertNotIn(CAPABILITY, wrapper)
        self.assertNotIn(CAPABILITY, json.dumps(result))

    def test_windows_ssh_does_not_require_powershell_on_the_callers_mac(self):
        with patch.object(hflctl, "_installation_binary", side_effect=lambda name: "/usr/bin/ssh" if name == "ssh" else None):
            self.assertEqual(self.install()["state"], "registered")

    def test_ssh_failure_returns_manual_instructions_without_exporting_or_executing(self):
        self.run.side_effect = [Mock(returncode=255, stdout=b"untrusted output " + CAPABILITY.encode())]
        result = self.install()
        self.assertEqual(result["state"], "manual_installation_required")
        self.assertFalse(result["installation_executed"])
        self.assertEqual(result["manual_installation"], self.info)
        self.assertEqual(self.client.request.call_count, 2)
        self.reserve_mock.assert_not_called()

    def test_platform_mismatch_never_runs_the_bootstrap(self):
        self.run.side_effect = [Mock(returncode=0, stdout=b"Linux")]
        self.assertEqual(self.install()["reason"], "remote_platform_mismatch")
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.client.request.call_count, 2)

    def test_manual_selection_never_connects(self):
        self.deployment.clear()
        self.deployment["method"] = "manual"
        self.assertEqual(self.install()["reason"], "manual_selected")
        self.run.assert_not_called()
        self.reserve_mock.assert_not_called()

    def test_registered_host_is_not_reinstalled(self):
        self.client.request.side_effect = [self.registered]
        self.assertEqual(self.install()["state"], "registered")
        self.run.assert_not_called()
        self.reserve_mock.assert_not_called()

    def test_changed_remote_target_is_rejected(self):
        self.info = {**self.info, "deployment": {**self.deployment, "remote_host": "other.example.test"}}
        self.client.request.side_effect = [self.current, self.info]
        with self.assertRaises(hflctl.Failure):
            self.install()
        self.run.assert_not_called()

    def test_local_platform_and_remote_session_mismatch_falls_back(self):
        self.deployment.clear()
        self.deployment["method"] = "local"
        with patch.object(hflctl.sys, "platform", "darwin"):
            self.assertEqual(self.install()["reason"], "local_target_platform_or_environment_mismatch")
        self.run.assert_not_called()

    def test_local_install_has_no_remote_connection_and_no_silent_elevation(self):
        self.deployment.clear()
        self.deployment["method"] = "local"
        self.info["platform"] = self.script["platform"] = "linux"
        self.run.side_effect = [Mock(returncode=0)]
        with patch.object(hflctl.sys, "platform", "linux"), patch.dict(hflctl.os.environ, {}, clear=True):
            self.assertEqual(self.install()["state"], "registered")
        self.assertEqual(self.run.call_args[0][0], ["/bin/bash", "-s"])
        self.assertEqual(self.run.call_count, 1)

    def test_timeout_checks_durable_registration_before_any_retry(self):
        self.run.side_effect = [Mock(returncode=0, stdout=b"Win32NT"), hflctl.subprocess.TimeoutExpired("ssh", 600)]
        self.assertEqual(self.install()["state"], "registered")
        self.assertEqual(self.client.request.call_args[0][0], ENDPOINT)
        self.assertEqual(self.run.call_count, 2)

    def test_previous_attempt_prevents_duplicate_execution(self):
        self.reserve_mock.return_value = False
        self.assertEqual(self.install()["state"], "installation_outcome_unknown")
        self.assertEqual(self.run.call_count, 1)  # read-only OS probe only

    def test_nonsecret_attempt_marker_is_exclusive(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(hflctl.Path, "home", return_value=Path(directory)), \
                patch.object(hflctl, "_reserve_installation", self.real_reserve_installation):
            self.assertTrue(hflctl._reserve_installation(ID))
            self.assertFalse(hflctl._reserve_installation(ID))
            marker = Path(directory) / ".config/hyperfilelens" / ("installation-" + ID + ".attempt")
            self.assertNotIn(CAPABILITY, marker.read_text())
            if hflctl.os.name != "nt":
                self.assertEqual(marker.stat().st_mode & 0o777, 0o600)

    def test_ssh_target_cannot_inject_options_or_commands(self):
        for host, user in (("-oProxyCommand=bad", "backup"), ("good.example.test", "root;bad")):
            with self.subTest(host=host), self.assertRaises(hflctl.Failure):
                hflctl._ssh_connection({"remote_host": host, "remote_user": user, "remote_port": 22})

    def test_cli_requires_explicit_sensitive_reveal_and_installation_approval(self):
        client = hflctl.Client("https://hfl.example.test")
        for action in ("install-command", "install-host"):
            with self.subTest(action=action), patch.object(client, "request") as request:
                with self.assertRaises(hflctl.Failure):
                    client.wizard("api-key-fixture", hflctl.arguments(["wizard", action, ID]))
                request.assert_not_called()
        args = hflctl.arguments(["wizard", "create", "host", "--request-id", ID, "--platform", "windows",
                                  "--deployment-method", "ssh", "--remote-host", "windows.example.test",
                                  "--remote-user", "backup", "--remote-port", "2222"])
        self.assertEqual(hflctl.wizard_selection(args)["remote_port"], 2222)
