import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import call, patch

from test_hflctl import ID, KEY, ORIGIN, hflctl


@unittest.skipUnless(os.name == "posix", "Private Linux SSH onboarding is POSIX-only")
class LinuxOnboardingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        home_patch = patch.object(hflctl.Path, "home", return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        environment_patch = patch.object(hflctl, "local_host_environment", return_value=("macos", True))
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        self.client = hflctl.Client(ORIGIN)
        request_patch = patch.object(self.client, "request")
        self.request = request_patch.start()
        self.addCleanup(request_patch.stop)
        self.expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        self.endpoint = f"wizard/drafts/{ID}/"
        self.receipt = {"operation": "prepare_linux_onboarding", "platform": "linux", "deployment": {"method": "manual"},
                        "expires_at": self.expires, "enrollment_status": "awaiting_installation"}
        self.ready = {"kind": "host", "execution": self.receipt}
        self.installer = {"platform": "linux", "sensitive": True, "script": "# test bootstrap"}

    def prepare(self):
        self.request.return_value = dict(self.receipt, draft_id=ID, command="fixture install command", sensitive=True,
                                         state="enrollment_prepared", installation_executed=False, starts_backup=False)
        args = hflctl.arguments(["wizard", "linux-onboarding", "--request-id", ID, "--show-sensitive-command",
                                 "--remote-host", "linux.example.test", "--remote-user", "tester"])
        return self.client.wizard(KEY, args)

    def fill(self, **changes):
        path = Path(self.prepare()["ssh"]["path"])
        values = dict(host_ip="linux.example.test", username="tester", password="", private_key_path="", port=22)
        values.update(changes)
        path.write_text(json.dumps(values))
        self.request.reset_mock()
        return path

    def identity_file(self):
        path = self.home / "local key"
        path.touch(mode=0o600)
        return str(path)

    def start(self):
        return self.client.wizard(KEY, hflctl.arguments(["wizard", "linux-ssh-install", ID, "--start-installation"]))

    def test_prepare_offers_both_paths_without_connecting_and_does_not_overwrite_input(self):
        with patch.object(hflctl.subprocess, "Popen") as ssh:
            result = self.prepare()
            self.assertEqual(result["command"], "fixture install command")
            path = Path(result["ssh"]["path"])
            self.assertEqual(result["ssh"]["absolute_path"], str(path))
            self.assertEqual(result["ssh"]["open_command"], "open -t " + hflctl.shlex.quote(str(path)))
            self.assertTrue(path.is_file())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.suffix, ".jsonc")
            self.assertIn("// SSH login username.", path.read_text())
            values = json.loads("\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("//")))
            self.assertEqual(list(values), ["host_ip", "username", "password", "private_key_path", "port"])
            self.assertEqual((values["host_ip"], values["username"], values["port"]), ("linux.example.test", "tester", 22))
            self.assertEqual((values["password"], values["private_key_path"]), ("", ""))
            path.write_text("already edited locally")
            self.prepare()
            self.assertEqual(path.read_text(), "already edited locally")
            ssh.assert_not_called()
        self.assertEqual(self.request.call_args_list, [call("wizard/linux-onboarding/", KEY, payload={"request_id": ID})] * 2)

    def test_local_open_commands_are_platform_specific_and_shell_quoted(self):
        path = self.home / "folder with spaces" / "ssh input.jsonc"
        store = hflctl.EnvStore(path)
        self.assertEqual(hflctl.linux_ssh_open_command(store, "macos"), "open -t " + hflctl.shlex.quote(str(path)))
        self.assertEqual(hflctl.linux_ssh_open_command(store, "linux"), "xdg-open " + hflctl.shlex.quote(str(path)))

    def test_missing_private_input_is_not_reported_as_ready(self):
        write = hflctl._write_linux_ssh_config

        def write_then_remove(store, values, **kwargs):
            write(store, values, **kwargs)
            store.path.unlink()

        with patch.object(hflctl, "_write_linux_ssh_config", side_effect=write_then_remove):
            result = self.prepare()
        self.assertEqual(result["ssh"], {"state": "local_config_unavailable"})

    def test_manual_only_does_not_create_local_credential_file(self):
        self.prepare()
        hflctl.discard_linux_ssh_config(ID)
        args = hflctl.arguments(["wizard", "linux-onboarding", "--request-id", ID, "--show-sensitive-command", "--manual-only"])
        result = self.client.wizard(KEY, args)
        self.assertEqual(result["ssh"], {"state": "manual_only_requested"})
        self.assertFalse(hflctl.linux_ssh_store(ID).path.exists())

    def test_ssh_requires_explicit_action_and_other_profiles_cannot_enter_fast_path(self):
        for auth, flags in ((KEY, []), ("hfl_oauth_at_" + "1" * 64, ["--start-installation"])):
            with self.assertRaises(hflctl.Failure):
                self.client.wizard(auth, hflctl.arguments(["wizard", "linux-ssh-install", ID, *flags]))
        self.request.assert_not_called()

    def test_password_passes_only_via_private_askpass_and_script_only_via_one_ssh_stdin(self):
        password = "test-fixture-credential!"
        path = self.fill(password=password)
        registered = {"kind": "host", "execution": dict(self.receipt, enrollment_status="registered")}
        self.request.side_effect = [self.ready, self.installer, registered]
        popen = subprocess.Popen
        # Exercise the real stream handshake locally without starting SSH or fetching an installer.
        fake_uname = self.home / "uname"
        fake_uname.write_text("#!/bin/sh\nprintf 'Linux\\n'\n")
        fake_uname.chmod(0o700)
        fixture_output = self.home / "bootstrap-ran"
        self.installer["script"] = "printf '%s' fixture > \"$HFL_SSH_TEST_OUTPUT\""

        def ssh(command, **kwargs):
            self.assertNotIn(password, str(command))
            self.assertNotIn(password, str(kwargs))
            self.assertIn("StrictHostKeyChecking=yes", command)
            self.assertIn("PreferredAuthentications=password", command)
            self.assertIn("NumberOfPasswordPrompts=1", command)
            self.assertIn("KbdInteractiveAuthentication=no", command)
            self.assertNotIn(self.installer["script"], str(command))
            env = kwargs["env"]
            helper = Path(env["SSH_ASKPASS"])
            self.assertEqual(stat.S_IMODE(helper.parent.stat().st_mode), 0o700)
            self.assertNotIn(password, path.read_text())
            with popen([helper, "Enter passphrase for key:"], stdout=subprocess.PIPE) as child:
                self.assertEqual(child.communicate(timeout=5)[0], b"")
                self.assertNotEqual(child.returncode, 0)
            with popen([helper, "tester@linux.example.test's password: "], stdout=subprocess.PIPE) as child:
                self.assertEqual(child.communicate(timeout=5)[0], password.encode() + b"\n")
            env.update(PATH=str(self.home) + os.pathsep + os.environ["PATH"], HFL_SSH_TEST_OUTPUT=str(fixture_output))
            return popen(["/bin/sh", "-c", command[-1]], **kwargs)

        with patch.object(hflctl, "_installation_binary", return_value="/usr/bin/ssh"), patch.object(hflctl.subprocess, "Popen", side_effect=ssh) as process:
            result = self.start()
        process.assert_called_once()
        self.assertEqual(result["state"], "registered")
        self.assertFalse(path.exists())
        self.assertEqual(fixture_output.read_text(), "fixture")
        self.assertNotIn(password, str(result))
        self.assertEqual(self.request.call_args_list, [call(self.endpoint, KEY), call(self.endpoint + "host-installer/", KEY), call(self.endpoint, KEY)])

    def test_explicit_key_path_uses_only_disclosed_key_and_probe_failure_never_installs(self):
        identity = self.identity_file()
        path = self.fill(private_key_path=identity)
        self.request.return_value = self.ready
        with patch.object(hflctl, "_installation_binary", return_value="/usr/bin/ssh"), patch.object(
            hflctl.subprocess, "Popen"
        ) as process, patch.object(hflctl, "_ssh_readiness", return_value="ssh_authentication_host_key_or_connection_failed"):
            process.return_value.poll.return_value = 255
            self.assertEqual(self.start()["state"], "ssh_installation_not_started")
        command = process.call_args[0][0]
        self.assertIn("IdentitiesOnly=yes", command)
        self.assertIn("PasswordAuthentication=no", command)
        self.assertIn(identity, command)
        self.request.assert_called_once_with(self.endpoint, KEY)
        self.assertTrue(path.exists())

    def test_combined_credentials_request_key_then_password_on_one_verified_session(self):
        identity = self.identity_file()
        for reason in (None, "ssh_authentication_host_key_or_connection_failed", "remote_platform_mismatch"):
            with self.subTest(reason=reason):
                path = self.fill(password="test-fixture-credential", private_key_path=identity)
                registered = {"kind": "host", "execution": dict(self.receipt, enrollment_status="registered")}
                self.request.side_effect = [self.ready, self.installer, registered]
                with patch.object(hflctl, "_installation_binary", return_value="/usr/bin/ssh"), patch.object(
                    hflctl.subprocess, "Popen"
                ) as process, patch.object(hflctl, "_ssh_readiness", return_value=reason):
                    session = process.return_value
                    session.poll.return_value = 0
                    session.returncode = 0
                    result = self.start()
                process.assert_called_once()
                command = process.call_args[0][0]
                for option in ("PreferredAuthentications=publickey,password", "IdentitiesOnly=yes",
                               "NumberOfPasswordPrompts=1", "StrictHostKeyChecking=yes", identity):
                    self.assertIn(option, command)
                if reason:
                    self.request.assert_called_once_with(self.endpoint, KEY)
                    session.communicate.assert_not_called()
                    self.assertEqual(result["reason"], reason)
                    settings, *_ = hflctl._read_linux_ssh_config(hflctl.linux_ssh_store(ID))
                    self.assertEqual(settings["password"], "")
                    self.assertEqual(settings["private_key_path"], identity)
                else:
                    session.communicate.assert_called_once_with(input=self.installer["script"].encode(), timeout=600)
                    self.assertEqual(result["state"], "registered")
                    self.assertFalse(path.exists())
                    hflctl._installation_attempt_path(ID).unlink()
                self.request.side_effect = None

    def test_combined_options_with_installed_openssh_without_connecting(self):
        binary = shutil.which("ssh")
        if not binary:
            self.skipTest("OpenSSH not installed")
        target = dict(remote_host="linux.example.test", remote_user="tester", remote_port=22)
        with patch.object(hflctl, "_installation_binary", return_value=binary):
            command = hflctl._ssh_connection(target, authentication="key_then_password", identity_file=self.identity_file())
        result = subprocess.run(command[:1] + ["-G"] + command[1:], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=5)
        config = dict(line.split(" ", 1) for line in result.stdout.decode().splitlines() if " " in line)
        self.assertEqual(config["preferredauthentications"], "publickey,password")
        self.assertEqual(config["numberofpasswordprompts"], "1")
        self.assertIn(config["stricthostkeychecking"], ("true", "yes"))
        self.assertEqual(config["identityfile"], str(self.home / "local key"))

    def test_readiness_handles_closed_stdout_wrong_platform_and_timeout(self):
        for data, reason in ((b"", "ssh_authentication_host_key_or_connection_failed"),
                             (b"tag-0\n", "remote_platform_mismatch"), (b"unexpected", "ssh_authentication_host_key_or_connection_failed")):
            reader, writer = os.pipe()
            with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb") as sender:
                sender.write(data)
                sender.close()
                self.assertEqual(hflctl._ssh_readiness(stream, b"tag-1\n", b"tag-0\n"), reason)
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb"):
            with self.assertRaises(subprocess.TimeoutExpired):
                hflctl._ssh_readiness(stream, b"tag-1\n", b"tag-0\n", timeout=0.01)

    def test_unknown_installation_outcome_has_durable_no_retry_guard(self):
        path = self.fill(private_key_path=self.identity_file())
        self.request.side_effect = [self.ready, self.installer, hflctl.Failure("API timeout"), self.ready]
        with patch.object(hflctl, "_installation_binary", return_value="/usr/bin/ssh"), patch.object(
            hflctl.subprocess, "Popen"
        ) as process, patch.object(hflctl, "_ssh_readiness", return_value=None):
            session = process.return_value
            session.poll.return_value = None
            session.communicate.side_effect = subprocess.TimeoutExpired("ssh", 600)
            self.assertEqual(self.start()["state"], "installation_outcome_unknown")
            self.assertEqual(self.start()["state"], "installation_outcome_unknown")
        process.assert_called_once()
        session.kill.assert_called_once()
        self.assertFalse(path.exists())

    def test_expired_and_registered_receipts_clear_private_input_without_installing(self):
        for status in ("expired", "registered"):
            path = self.fill(password="fixture")
            self.request.return_value = {"kind": "host", "execution": dict(self.receipt, enrollment_status=status)}
            with patch.object(hflctl.subprocess, "Popen") as process:
                self.assertEqual(self.start()["state"], status)
                process.assert_not_called()
            self.assertFalse(path.exists())

    def test_jsonc_defaults_and_comments_do_not_modify_a_value_containing_slashes(self):
        path = self.fill()
        path.write_text('{\n  // Full-line comment\n  "host_ip": "::1",\n'
                        '  "username": "tester",\n  "password": "fixture//value"\n}')
        settings, target, auth, identity = hflctl._read_linux_ssh_config(hflctl.linux_ssh_store(ID))
        self.assertEqual(settings["password"], "fixture//value")
        self.assertEqual((target["remote_host"], target["remote_port"]), ("::1", 22))
        self.assertEqual((auth, identity), ("password", None))

    def test_legacy_ssh_input_is_kept_and_read_in_place(self):
        path = Path(self.prepare()["ssh"]["path"])
        legacy = path.with_suffix(".json")
        path.rename(legacy)
        raw = json.dumps(dict(host="linux.example.test", username="tester", port=22,
                              authentication="existing_key", password="", private_key_path=""))
        legacy.write_text(raw)
        self.assertEqual(self.prepare()["ssh"]["path"], str(legacy))
        self.assertFalse(path.exists())
        self.assertEqual(legacy.read_text(), raw)
        _, target, auth, identity = hflctl._read_linux_ssh_config(hflctl.linux_ssh_store(ID))
        self.assertEqual(target["remote_host"], "linux.example.test")
        self.assertEqual((auth, identity), ("existing_key", None))
        shutil.copyfile(legacy, path)
        self.assertEqual(self.prepare()["ssh"]["state"], "local_config_unavailable")
        self.assertTrue(legacy.exists() and path.exists())

    def test_field_and_permission_errors_do_not_connect_or_rewrite_file(self):
        cases = (({}, 0o644, "0600"), ({"host_ip": "-option"}, 0o600, "host_ip"),
                 ({"host_ip": "linux.example.test:22"}, 0o600, "host_ip"),
                 ({"username": ""}, 0o600, "username"), ({"port": "22"}, 0o600, "port"),
                 ({"port": True}, 0o600, "port"), ({"password": "line\nbreak"}, 0o600, "password"),
                 ({"private_key_path": "./key", "password": "fixture"}, 0o600, "private_key_path"),
                 ({}, 0o600, "at least one"))
        for settings, mode, reason in cases:
            with self.subTest(reason=reason):
                path = self.fill(**settings)
                raw = path.read_bytes()
                path.chmod(mode)
                self.request.return_value = self.ready
                with patch.object(hflctl.subprocess, "Popen") as process, self.assertRaisesRegex(hflctl.Failure, reason):
                    self.start()
                process.assert_not_called()
                self.request.assert_called_once_with(self.endpoint, KEY)
                self.assertEqual(path.read_bytes(), raw)
                path.unlink()

    def test_jsonc_rejects_duplicate_fields_and_reports_location_for_bad_syntax(self):
        path = self.fill()
        for text, reason in (('{"password": "one", "password": "two"}', "duplicate fields"),
                             ('{\n  // comment\n  "host_ip": }', "line 3, column")):
            path.write_text(text)
            with self.assertRaisesRegex(hflctl.Failure, reason):
                hflctl._read_linux_ssh_config(hflctl.linux_ssh_store(ID))

    def test_local_discard_does_not_require_connection_or_touch_enrollment(self):
        path = self.fill(password="fixture")
        result = hflctl.run(hflctl.arguments(["wizard", "linux-ssh-discard", ID]))
        self.assertEqual(result, {"state": "local_ssh_config_discarded", "enrollment_changed": False})
        self.request.assert_not_called()
        self.assertFalse(path.exists())
