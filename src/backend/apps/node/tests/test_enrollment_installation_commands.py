"""Pure command rendering contracts; no installer/network execution."""
import base64

from datetime import timedelta
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.node.services.internal.enrollment_installation import installation


class EnrollmentInstallationCommandTests(SimpleTestCase):
    def setUp(self):
        self.token = SimpleNamespace(target_platform="", role="agent", transport_key="example-org",
            token="short-lived-enrollment", is_active=True, used_at=None,
            expires_at=timezone.now() + timedelta(hours=1), installation_mode_policy="auto", installation_mode="system")

    @override_settings(HFL_INSECURE_TLS=False)
    def test_posix_is_private_checks_http_and_never_follows_redirects_or_implicitly_elevates(self):
        import shlex
        for platform in ("linux", "macos"):
            data = installation(self.token, platform, "https://hfl.example.test:11443")
            command = shlex.split(data["command"])[2]
            self.assertIn("umask 077", command)
            self.assertIn("mktemp -d", command)
            self.assertIn('[ "$status" = 200 ]', command)
            self.assertIn("--proto '=https'", command)
            self.assertNotIn("--location", command)
            self.assertNotIn("--insecure", command)
            self.assertNotIn("sudo", command)
            self.assertFalse(data["starts_backup"])

    @override_settings(HFL_INSECURE_TLS=True)
    def test_windows_tls_is_request_scoped_and_execution_policy_is_process_only(self):
        data = installation(self.token, "windows", "https://192.0.2.10:11443")
        self.assertIn("-EncodedCommand ", data["command"])
        command = base64.b64decode(data["command"].split()[-1]).decode("utf-16-le")
        self.assertIn("r.ServerCertificateValidationCallback=", command)
        self.assertIn("RequestUri.GetLeftPart(UriPartial.Authority)==origin", command)
        self.assertIn("$acl.SetAccessRuleProtection($true,$false)", command)
        self.assertNotIn("ServicePointManager]::ServerCertificateValidationCallback", command)
        self.assertIn("$r.AllowAutoRedirect=$false", command)
        self.assertIn("StatusCode -ne 200", command)
        self.assertIn("CreateNew", command)
        self.assertIn("finally {Remove-Item", command)
        self.assertNotIn("Set-ExecutionPolicy", command)
        self.assertEqual(data["execution_policy"], "child_process_bypass")
        self.assertTrue(any("child PowerShell" in row for row in data["instructions"]))

    @override_settings(HFL_INSECURE_TLS=False)
    def test_posix_command_executes_only_http_200_and_cleans_private_staging(self):
        import os
        from pathlib import Path
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            curl = root / "curl"
            # An isolated fake downloader; this test cannot make network calls.
            curl.write_text(r"""#!/bin/bash
while [[ $# -gt 0 ]]; do
  if [[ $1 == --output ]]; then out=$2; shift; fi
  shift
done
printf '%s\n' 'printf installed > "$HFL_TEST_MARKER"' > "$out"
printf '%s' "$HFL_TEST_HTTP"
""")
            curl.chmod(0o700)
            marker = root / "installed"
            environment = {**os.environ, "PATH": str(root) + ":" + os.environ.get("PATH", ""),
                           "TMPDIR": str(root), "HFL_TEST_MARKER": str(marker)}
            command = installation(self.token, "linux", "https://hfl.example.test")["command"]
            for status in ("302", "204", "500", "200"):
                environment["HFL_TEST_HTTP"] = status
                result = subprocess.run(["/bin/bash", "-c", command], env=environment,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
                self.assertEqual(result.returncode == 0, status == "200", result.stderr)
                self.assertEqual(marker.exists(), status == "200")
                self.assertFalse(any(path.is_dir() for path in root.iterdir()))

    def test_bad_origin_platform_and_inactive_tokens_are_rejected(self):
        for origin in ("http://hfl.example.test", "https://user@hfl.example.test", "https://hfl.example.test/api",
                       'https://hfl.example.test/\";bad', "https://hfl.example.test/?token=bad"):
            with self.subTest(origin=origin), self.assertRaises(ValidationError):
                installation(self.token, "linux", origin)
        self.token.target_platform = "windows"
        with self.assertRaises(ValidationError):
            installation(self.token, "linux", "https://hfl.example.test")
        self.token.is_active = False
        with self.assertRaises(ValidationError):
            installation(self.token, "windows", "https://hfl.example.test")
