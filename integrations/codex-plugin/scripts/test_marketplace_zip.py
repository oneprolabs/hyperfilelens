import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from build_marketplace import build, entries, local_catalog, ONBOARDING, PACKAGE, SKILL


class MarketplaceTests(unittest.TestCase):
    def test_deterministic_zip_has_only_expected_files_and_enforces_saas(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = build(root / "bundle")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.assertTrue(archive.with_suffix(".zip.sha256").read_text().startswith(digest + "  "))
            duplicate = build(root / "second")
            self.assertEqual(archive.read_bytes(), duplicate.read_bytes())
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual(set(bundle.namelist()), set(entries()))
                manifest = json.loads(bundle.read("plugin.json"))
                self.assertEqual(manifest["author"]["name"], "OneProLabs")
                self.assertEqual(manifest["author"]["email"], "oneprolabs@oneprocloud.com")
                openai = manifest["extensions"]["com.openai"]
                self.assertIs(openai["requires_local_executor"], True)
                self.assertEqual(openai["onboardingSkill"], "./" + ONBOARDING)
                self.assertIn("Connect HyperFileLens", openai["interface"]["defaultPrompt"])
                listing = openai["interface"]
                self.assertEqual(listing["displayName"], "HyperFileLens")
                self.assertEqual(listing["shortDescription"], "Manage HyperFileLens backups")
                self.assertIn("Organization permissions", listing["longDescription"])
                self.assertLessEqual(len(listing["longDescription"]), 300)
                self.assertEqual(listing["category"], "Productivity")
                self.assertEqual(listing["websiteURL"], "https://hyperfilelens.com/")
                self.assertEqual(listing["supportURL"], "https://github.com/oneprolabs/hyperfilelens/issues")
                self.assertEqual(listing["logo"], "./assets/hyperfilelens-mark-512.png")
                self.assertEqual(bundle.read("assets/hyperfilelens-mark-512.png"),
                                 (PACKAGE / "assets/hyperfilelens-mark-512.png").read_bytes())
                onboarding = bundle.read(ONBOARDING)
                self.assertIn(b"Run `auth status` (no browser)", onboarding)
                self.assertIn(b"explicitly requests sign-in", onboarding)
                self.assertIn(b"present both choices immediately", onboarding)
                self.assertIn(b"installed launcher's shell-quoted absolute path", onboarding)
                self.assertIn(b"do not launch a second login from chat", onboarding)
                self.assertIn(b"present both choices immediately", bundle.read(SKILL + "SKILL.md"))
                self.assertIn(b"A pending write must not resume automatically", onboarding)
                cli_source = bundle.read(SKILL + "scripts/hflctl.py")
                self.assertIn(b"PREVIEW_CA = None", cli_source)
                self.assertIn(b"MARKET_BUILD = True", cli_source)
                self.assertNotIn(b"staging.example.test", cli_source)
                self.assertNotIn(b"https://localhost", cli_source)
                self.assertNotIn("mcp", manifest)
                self.assertIn(b"# HyperFileLens backup operations", bundle.read(SKILL + "SKILL.md"))
                self.assertNotIn(b"`wizard linux-onboarding", bundle.read(SKILL + "SKILL.md"))
                self.assertNotIn(b"`wizard linux-ssh-install", bundle.read(SKILL + "SKILL.md"))
                self.assertIn(b'SAAS_ORIGIN = "https://app.hyperfilelens.com"', cli_source)
                bundle.extractall(root)
            cli = root / SKILL / "scripts/hflctl.py"
            result = subprocess.run([sys.executable, "-I", "-S", str(cli), "--profile", "standalone", "context"],
                                    capture_output=True)
            self.assertEqual(result.returncode, 1)
            catalog = root / "catalog"
            local_catalog(archive, catalog, "hfl-saas-prod-qa", "HyperFileLens SaaS Production QA")
            description = json.loads((catalog / ".agents/plugins/marketplace.json").read_text())
            self.assertEqual(description["name"], "hfl-saas-prod-qa")
            self.assertEqual(description["interface"]["displayName"], "HyperFileLens SaaS Production QA")
            launcher = catalog / "plugins/hyperfilelens" / SKILL / "scripts/hflctl"
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
            self.assertEqual((catalog / "plugins/hyperfilelens/plugin.json").read_bytes(), entries()["plugin.json"])

    def test_non_production_bundle_is_separately_named_and_pinned(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = build(Path(temp), "https://staging.example.test")
            self.assertIn("-preview-", archive.name)
            with zipfile.ZipFile(archive) as bundle:
                self.assertIn(b'SAAS_ORIGIN = "https://staging.example.test"', bundle.read(SKILL + "scripts/hflctl.py"))
            for bad in ("http://staging.example.test", "https://admin@staging.example.test", "https://app.hyperfilelens.com/a"):
                with self.assertRaises(ValueError):
                    entries(bad)

    def test_preview_ca_is_restricted_to_loopback_and_embeds_no_private_key(self):
        ca = Path(__file__).resolve().parents[3] / "deploy/nginx/certs/root-ca.crt"
        cli = SKILL + "scripts/hflctl.py"
        preview = entries("https://localhost:11443", ca)[cli]
        self.assertIn(b"-----BEGIN CERTIFICATE-----", preview)
        self.assertNotIn(b"PRIVATE KEY-----", preview)
        for origin in (None, "https://staging.example.test"):
            with self.assertRaisesRegex(ValueError, "loopback previews"):
                entries(origin, ca)
        with tempfile.TemporaryDirectory() as temp:
            invalid = Path(temp) / "not-ca.pem"
            invalid.write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
            with self.assertRaisesRegex(ValueError, "public PEM certificate"):
                entries("https://localhost:11443", invalid)
