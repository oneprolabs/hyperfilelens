"""Cross-platform installer validation without modifying the real Codex home."""

import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from stage_release import FILES, stage
from test_distribution import archive, ID, MODULE, INSTALLER

SPEC = importlib.util.spec_from_file_location("hfl_native_install", str(INSTALLER.with_suffix(".py")))
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


class NativeBootstrapTests(unittest.TestCase):
    def test_current_version_is_read_from_the_active_marketplace_entry(self):
        response = {"installed": [
            {"pluginId": "hyperfilelens@other-market", "version": "9.0.0"},
            {"pluginId": "hyperfilelens@hfl-instance", "version": "0.7.0", "installed": True, "enabled": True},
        ]}
        with patch.object(bootstrap, "call", return_value=json.dumps(response).encode()) as call:
            self.assertEqual(bootstrap.installed_entry(["codex"], Path("."), {})["version"], "0.7.0")
            call.assert_called_once_with(["codex", "plugin", "list", "--json"], Path("."), {})

    def test_package_selection_and_shell_output(self):
        self.assertEqual(bootstrap.shell_command("windows", ["C:/Users/O'Brien/python.exe", "-I"]),
                         "& 'C:/Users/O''Brien/python.exe' '-I'")
        self.assertEqual(bootstrap.shell_command("linux", ["/path with spaces/python3", "-I"]),
                         "'/path with spaces/python3' -I")
        with self.assertRaises(bootstrap.Failure):
            bootstrap.parse_origin("https://hfl.lan", True)
        self.assertEqual(bootstrap.parse_origin("https://localhost:9443", True)[2], 9443)

    def test_wsl_rejected_before_installation(self):
        with patch.object(sys, "platform", "linux"), patch.object(bootstrap.platform, "release", return_value="WSL2-microsoft"):
            with self.assertRaisesRegex(bootstrap.Failure, "WSL"):
                bootstrap.native_target()

    def test_automatic_platform_and_apple_silicon_check(self):
        with patch.dict(bootstrap.os.environ, {}, clear=True):
            for platform_id, expected in (("linux", "linux"), ("win32", "windows"), ("darwin", "macos")):
                with self.subTest(platform=platform_id), patch.object(sys, "platform", platform_id), \
                     patch.object(bootstrap.platform, "release", return_value="fixture"), \
                     patch.object(bootstrap.subprocess, "run", return_value=bootstrap.subprocess.CompletedProcess([], 0, b"1\n")):
                    self.assertEqual(bootstrap.native_target(), expected)
            with patch.object(sys, "platform", "darwin"), \
                 patch.object(bootstrap.subprocess, "run", return_value=bootstrap.subprocess.CompletedProcess([], 1, b"")):
                with self.assertRaisesRegex(bootstrap.Failure, "Intel Macs"):
                    bootstrap.native_target()

    def test_platform_not_advertised_stops_before_archive_or_codex(self):
        manifest = {"format": "skill-cli-v1", "installer": "python-v1", "version": "0.3.0", "platforms": ["macos"]}
        with patch.object(sys, "argv", ["install.py", "https://example.test", "0.3.0"]), \
             patch.object(bootstrap, "native_target", return_value="windows"), \
             patch.object(bootstrap, "download", return_value=json.dumps(manifest).encode()) as download, \
             patch.object(bootstrap, "codex_command") as codex:
            self.assertEqual(bootstrap.main(), 1)
            download.assert_called_once_with("https://example.test", False, "", 16384)
            codex.assert_not_called()

    def test_piped_enrollment_inherits_stdin_and_never_prompts(self):
        origin = "https://hfl.example.test"
        args = SimpleNamespace(origin=origin, key_id=ID, standalone=False)
        command = [sys.executable, "-I", "-S", "verified-hflctl.py"]
        with patch.object(sys, "stdin", io.StringIO()), \
             patch.object(bootstrap.subprocess, "run", return_value=Mock(returncode=0)) as run:
            self.assertEqual(bootstrap.connect_device(args, command, Path("."), {}), "connected")
        run.assert_called_once()
        connect = run.call_args
        self.assertEqual(connect[0][0], command + ["connect", "--url", origin, "--enrollment-stdin", "--key-id", ID])
        self.assertNotIn("stdin", connect[1])
        self.assertNotIn("input", connect[1])

    def test_upgrade_with_a_token_requests_a_new_credential_without_probing_the_old_connection(self):
        args = SimpleNamespace(connect_stdin=True, origin="https://hfl.example.test", key_id=ID, standalone=False)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), \
             patch.object(bootstrap.subprocess, "run", return_value=Mock(returncode=0)) as run:
            bootstrap.report_installation(args, ["verified-cli"], Path("."), {}, "0.7.7", "0.7.6", False)
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0][1], "connect")
        receipt = json.loads(buffer.getvalue().split("HFL_INSTALL_RESULT=", 1)[1])
        self.assertEqual((receipt["installation"], receipt["connection"]), ("upgraded", "connected"))

    def test_installation_without_a_token_does_not_touch_the_connection(self):
        args = SimpleNamespace(connect_stdin=False)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), patch.object(bootstrap, "connect_device") as connect:
            bootstrap.report_installation(args, ["verified-cli"], Path("."), {}, "0.7.7", "0.7.6", False)
        connect.assert_not_called()
        receipt = json.loads(buffer.getvalue().split("HFL_INSTALL_RESULT=", 1)[1])
        self.assertEqual((receipt["installation"], receipt["connection"]), ("upgraded", "not_requested"))

    def test_terminal_enrollment_checks_the_manifest_before_requesting_the_token(self):
        origin = "https://hfl.example.test"
        manifest = {"format": "skill-cli-v1", "installer": "python-v1", "version": "0.3.0", "platforms": ["macos"]}
        with patch.object(sys, "argv", ["install.py", "--connect-stdin", "--key-id", ID, origin, "0.3.0"]), \
             patch.object(sys, "stdin", Mock(isatty=lambda: True)), \
             patch.object(bootstrap, "native_target", return_value="macos"), \
             patch.object(bootstrap, "download", return_value=json.dumps(manifest).encode()) as download, \
             patch.object(bootstrap.getpass, "getpass") as read, contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(bootstrap.main(), 1)
        download.assert_called_once_with(origin, False, "", 16384)
        read.assert_not_called()
        self.assertIn("does not advertise automatic enrollment", error.getvalue())

    def test_archive_allowlist_rejects_symlink(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as package:
            entry = tarfile.TarInfo(bootstrap.PLUGIN + bootstrap.CLI)
            entry.type = tarfile.SYMTYPE
            entry.linkname = "outside"
            package.addfile(entry)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(bootstrap.Failure, "unsafe"):
            bootstrap.extract(data.getvalue(), Path(directory), "0.3.0")

    def test_store_check_precedes_registration_and_bad_checksum_precedes_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.tar.gz"
            archive(source, {name: (MODULE / "package" / name).read_bytes() for name in FILES})
            bundled = stage(source, root)
            version = json.loads((MODULE / "package/plugin.json").read_text(encoding="utf-8"))["version"]
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            manifest.update(installer="python-v1", installer_enrollment="stdin-v1", platforms=["windows"])
            self.assertEqual(manifest["artifacts"]["source"]["sha256"], hashlib.sha256(bundled.read_bytes()).hexdigest())
            with patch.object(sys, "argv", ["install.py", "--connect-stdin", "--key-id", ID,
                                           "https://example.test", version]), \
                 patch.object(sys, "stdin", io.StringIO()), patch.dict(bootstrap.os.environ, {"CODEX_HOME": str(root / "codex")}), \
                 patch.object(bootstrap, "native_target", return_value="windows"), patch.object(bootstrap, "codex_command", return_value=["codex"]):
                for payload, will_check in ((b"corrupt", False), (bundled.read_bytes(), True)):
                    with self.subTest(will_check=will_check), \
                         patch.object(bootstrap, "download", side_effect=[json.dumps(manifest).encode(), payload]), \
                         patch.object(bootstrap, "call", side_effect=bootstrap.Failure("Store unavailable")) as call, \
                         patch.object(bootstrap, "connect_device") as connect:
                        self.assertEqual(bootstrap.main(), 1)
                        connect.assert_not_called()
                        if will_check:
                            call.assert_called_once()
                            self.assertEqual(call.call_args[0][0][-1], "check-store")
                        else:
                            call.assert_not_called()
                        self.assertFalse((root / "codex/hfl-marketplace/.install-lock").exists())
                        self.assertFalse((root / "codex/hfl-marketplace" / bootstrap.MARKET).exists())


if __name__ == "__main__":
    unittest.main()
