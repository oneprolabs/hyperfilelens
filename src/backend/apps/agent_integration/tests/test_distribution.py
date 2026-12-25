import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase, override_settings
from django.urls import reverse


class CodexDistributionTests(SimpleTestCase):
    filename = "hfl-codex-marketplace-0.3.0-source.tar.gz"
    skill_filename = "hfl-skill-cli-0.3.0.tar.gz"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        settings = override_settings(HFL_CODEX_RELEASE_DIR=temp.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.archive = b"approved installer fixture"
        self.digest = hashlib.sha256(self.archive).hexdigest()
        self.release = {"version": "0.3.0", "format": "skill-cli-v1", "enrollment": "stdin-v1",
                        "artifacts": {"source": {"filename": self.filename, "sha256": self.digest}}}

    def write_manifest(self):
        (self.root / "manifest.json").write_text(json.dumps(self.release), encoding="utf-8")

    def test_release_only_exposes_approved_public_package_and_installer(self):
        (self.root / self.filename).write_bytes(self.archive)
        skill_archive = b"shared Skill and CLI fixture"
        skill_digest = hashlib.sha256(skill_archive).hexdigest()
        (self.root / self.skill_filename).write_bytes(skill_archive)
        self.release["artifacts"]["skill_cli"] = {"filename": self.skill_filename, "sha256": skill_digest}
        self.release["not_public"] = "administrative metadata"
        self.write_manifest()
        response = self.client.get(reverse("integration-plugin-release"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(set(response.json()), {"version", "format", "enrollment", "platforms", "installer", "installer_enrollment", "artifacts"})
        self.assertEqual(response.json()["platforms"], ["macos", "windows"])
        self.assertEqual(response.json()["installer"], "python-v1")
        self.assertEqual(response.json()["installer_enrollment"], "stdin-v1")
        self.assertEqual(response.json()["artifacts"]["source"]["sha256"], self.digest)
        self.assertEqual(response.json()["artifacts"]["skill_cli"]["sha256"], skill_digest)
        artifact = self.client.get(reverse("integration-plugin-artifact", args=[self.filename]))
        self.assertEqual(artifact.status_code, 200)
        self.assertEqual(b"".join(artifact.streaming_content), self.archive)
        self.assertIn("attachment", artifact.headers["Content-Disposition"])
        skill_artifact = self.client.get(reverse("integration-plugin-artifact", args=[self.skill_filename]))
        self.assertEqual(skill_artifact.status_code, 200)
        self.assertEqual(b"".join(skill_artifact.streaming_content), skill_archive)
        setup = self.client.get(reverse("integration-plugin-installer"))
        self.assertEqual(setup.status_code, 200)
        self.assertTrue(b"".join(setup.streaming_content).startswith(b"#!/usr/bin/env bash\n"))
        python_setup = self.client.get(reverse("integration-plugin-python-installer"))
        self.assertEqual(python_setup.status_code, 200)
        self.assertIn("hfl-codex-install.py", python_setup.headers["Content-Disposition"])
        self.assertIn(b"Python bootstrap for native Codex sessions", b"".join(python_setup.streaming_content))
        (self.root / "other.tar.gz").write_bytes(b"not in release")
        self.assertEqual(self.client.get(reverse("integration-plugin-artifact", args=["other.tar.gz"])).status_code, 404)
        self.assertEqual(self.client.post(reverse("integration-plugin-release")).status_code, 405)

    def test_skill_cli_artifact_name_must_match_the_release_version(self):
        (self.root / self.filename).write_bytes(self.archive)
        (self.root / self.skill_filename).write_bytes(self.archive)
        self.release["artifacts"]["skill_cli"] = {"filename": "../hfl-skill-cli.tar.gz", "sha256": self.digest}
        self.write_manifest()
        self.assertEqual(self.client.get(reverse("integration-plugin-release")).status_code, 404)

    def test_legacy_mcp_manifest_is_not_advertised(self):
        filename = "hfl-codex-marketplace-0.1.1-darwin-arm64.tar.gz"
        (self.root / filename).write_bytes(self.archive)
        self.release = {
            "version": "0.1.1", "enrollment": "stdin-v1",
            "artifacts": {"darwin-arm64": {"filename": filename, "sha256": self.digest}},
        }
        self.write_manifest()
        self.assertEqual(self.client.get(reverse("integration-plugin-release")).status_code, 404)
        self.assertEqual(self.client.get(reverse("integration-plugin-installer")).status_code, 404)

    def test_unavailable_release_and_missing_artifact_fail_closed(self):
        self.assertEqual(self.client.get(reverse("integration-plugin-release")).status_code, 404)
        self.write_manifest()
        self.assertEqual(self.client.get(reverse("integration-plugin-release")).status_code, 404)
        self.assertEqual(self.client.get(reverse("integration-plugin-installer")).status_code, 404)
        (self.root / "private.tar.gz").write_bytes(b"private")
        (self.root / self.filename).symlink_to(self.root / "private.tar.gz")
        self.assertEqual(self.client.get(reverse("integration-plugin-artifact", args=[self.filename])).status_code, 404)

    def test_manifest_rejects_traversal_and_invalid_checksums(self):
        entry = self.release["artifacts"]["source"]
        (self.root / self.filename).write_bytes(self.archive)
        for filename, digest in (("../private.tar.gz", self.digest), (self.filename, "invalid")):
            with self.subTest(filename=filename, digest=digest):
                entry.update(filename=filename, sha256=digest)
                self.write_manifest()
                self.assertEqual(self.client.get(reverse("integration-plugin-release")).status_code, 404)


    @override_settings(HFL_AGENT_UNVERIFIED_TLS_ORIGIN="https://192.0.2.10:11443", ALLOWED_HOSTS=["*"])
    def test_tls_exception_is_exact_origin_https_and_supported_release_only(self):
        for version, secure, host, expected in (
            ("0.7.9", True, "192.0.2.10:11443", True),
            ("0.7.9", True, "other.example.test", False),
            ("0.7.9", False, "192.0.2.10:11443", False),
            ("0.7.8", True, "192.0.2.10:11443", False),
        ):
            with self.subTest(version=version, secure=secure, host=host):
                filename = f"hfl-codex-marketplace-{version}-source.tar.gz"
                (self.root / filename).write_bytes(self.archive)
                self.release["version"] = version
                self.release["artifacts"]["source"]["filename"] = filename
                self.write_manifest()
                response = self.client.get(reverse("integration-plugin-release"), secure=secure, HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json().get("unverified_tls_origin"), "https://192.0.2.10:11443" if expected else None)

    @override_settings(HFL_AGENT_UNVERIFIED_TLS_ORIGIN="https://192.0.2.10:11443/path", ALLOWED_HOSTS=["*"])
    def test_malformed_tls_exception_is_never_advertised(self):
        filename = "hfl-codex-marketplace-0.7.9-source.tar.gz"
        (self.root / filename).write_bytes(self.archive)
        self.release["version"] = "0.7.9"
        self.release["artifacts"]["source"]["filename"] = filename
        self.write_manifest()
        response = self.client.get(reverse("integration-plugin-release"), secure=True, HTTP_HOST="192.0.2.10:11443")
        self.assertNotIn("unverified_tls_origin", response.json())


    @override_settings(HFL_AGENT_UNVERIFIED_TLS_ORIGIN="", HFL_AGENT_VERIFY_TLS=False, ALLOWED_HOSTS=["*"])
    def test_single_node_compatibility_defaults_to_the_current_https_console_origin(self):
        filename = "hfl-codex-marketplace-0.7.9-source.tar.gz"
        (self.root / filename).write_bytes(self.archive)
        self.release["version"] = "0.7.9"
        self.release["artifacts"]["source"]["filename"] = filename
        self.write_manifest()
        for host in ("192.168.31.90:11443", "hfl.example.test", "localhost:11443"):
            with self.subTest(host=host):
                response = self.client.get(reverse("integration-plugin-release"), secure=True, HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["unverified_tls_origin"], "https://" + host)
        response = self.client.get(reverse("integration-plugin-release"), HTTP_HOST="192.168.31.90:11443")
        self.assertNotIn("unverified_tls_origin", response.json())

    @override_settings(HFL_AGENT_UNVERIFIED_TLS_ORIGIN="", HFL_AGENT_VERIFY_TLS=True, ALLOWED_HOSTS=["*"])
    def test_explicit_strict_deployment_omits_the_certificate_compatibility_option(self):
        filename = "hfl-codex-marketplace-0.7.9-source.tar.gz"
        (self.root / filename).write_bytes(self.archive)
        self.release["version"] = "0.7.9"
        self.release["artifacts"]["source"]["filename"] = filename
        self.write_manifest()
        response = self.client.get(reverse("integration-plugin-release"), secure=True, HTTP_HOST="192.168.31.90:11443")
        self.assertNotIn("unverified_tls_origin", response.json())
