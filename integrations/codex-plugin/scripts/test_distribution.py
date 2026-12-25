"""Verify the source archive and bootstrap without touching a user Codex profile."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from stage_release import FILES, SKILL_FILES, stage
from verify_hosted_release import verify

MODULE = Path(__file__).resolve().parents[1]
INSTALLER = MODULE.parents[1] / "src/backend/apps/agent_integration/assets/install.sh"
VERSION = json.loads((MODULE / "package/plugin.json").read_text(encoding="utf-8"))["version"]
FILENAME = "hfl-codex-marketplace-{}-source.tar.gz".format(VERSION)
SKILL = "plugins/hyperfilelens/skills/hfl-backup-ops"
ID = "11000000-0000-4000-8000-000000000001"
CODE = "hfl_connect_" + "b" * 64


def archive(path, files, *, mtime=0):
    with tarfile.open(path, "w:gz") as bundle:
        for name, payload in files.items():
            member = tarfile.TarInfo(name)
            member.mtime = mtime
            if isinstance(payload, str):
                member.type = tarfile.SYMTYPE
                member.linkname = payload
                bundle.addfile(member)
            else:
                member.size = len(payload)
                bundle.addfile(member, io.BytesIO(payload))


class SourceArchiveTests(unittest.TestCase):
    def test_onboarding_guidance_and_cli_ship_inside_the_verified_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.tar.gz"
            files = {name: (MODULE / "package" / name).read_bytes() for name in FILES}
            archive(path, files)
            dest = stage(path, root / "release")
            with tarfile.open(dest, "r:gz") as bundle:
                guide = bundle.extractfile(SKILL + "/SKILL.md").read().decode()
                cli = bundle.extractfile(SKILL + "/scripts/hflctl.py").read().decode()
                plugin = json.load(bundle.extractfile("plugins/hyperfilelens/plugin.json"))
                logo = plugin["extensions"]["com.openai"]["interface"]["logo"]
                self.assertEqual(logo, "./assets/hyperfilelens-mark-512.png")
                self.assertIsNotNone(bundle.extractfile("plugins/hyperfilelens/" + logo.removeprefix("./")))
            skill_dest = dest.parent / "hfl-skill-cli-{}.tar.gz".format(VERSION)
            with tarfile.open(skill_dest, "r:gz") as bundle:
                self.assertEqual({member.name for member in bundle}, SKILL_FILES)
                self.assertNotIn("plugin.json", bundle.getnames())
            for value in ("Add a backup source", "Add a proxy host", "--return-draft-id", "--proxy-draft-id", "--nas-credentials-file",
                          "Add a backup target repository", "wizard repository-options", "--repository-credentials-file"):
                self.assertIn(value, guide)
            self.assertNotIn("](references/source-onboarding.md)", guide)
            self.assertIn("prepare_proxy_enrollment", cli)
            self.assertIn("create_source_nas", cli)
            self.assertIn("create_repository", cli)
            self.assertIn("repository-options", cli)

    def test_only_skill_source_can_be_staged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.tar.gz"
            files = {name: (MODULE / "package" / name).read_bytes() for name in FILES}
            archive(path, files)
            dest = stage(path, root / "release")
            self.assertEqual(dest.name, FILENAME)
            self.assertEqual(stage(path, root / "release"), dest)
            for name, content in (("mcp.json", b"{}"), ("../outside", b"x"), ("plugin.json", "/outside")):
                archive(path, dict(files, **{name: content}))
                with self.subTest(name=name), self.assertRaises(ValueError):
                    stage(path, root / "rejected")


    def test_reproducible_archive_and_immutable_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.tar.gz"
            files = {name: (MODULE / "package" / name).read_bytes() for name in sorted(FILES)}
            archive(path, files)
            first = stage(path, root / "release-one")
            archive(path, dict(reversed(list(files.items()))), mtime=123456)
            second = stage(path, root / "release-two")
            self.assertEqual(first.read_bytes(), second.read_bytes())
            files["skills/hfl-backup-ops/SKILL.md"] += b"\nChanged.\n"
            archive(path, files)
            with self.assertRaisesRegex(ValueError, "bump the version"):
                stage(path, root / "release-one")
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_formal_install_verifier_checks_hosted_manifest_installer_and_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.tar.gz"
            archive(path, {name: (MODULE / "package" / name).read_bytes() for name in FILES})
            result = stage(path, root)
            release = json.loads((root / "manifest.json").read_bytes())
            release.update(installer="python-v1", installer_enrollment="stdin-v1", platforms=["macos", "windows"])
            manifest = json.dumps(release).encode()
            skill_name = result.parent / "hfl-skill-cli-{}.tar.gz".format(VERSION)
            with patch("verify_hosted_release.download", side_effect=[
                manifest, INSTALLER.read_bytes(), INSTALLER.with_suffix(".py").read_bytes(), result.read_bytes(), skill_name.read_bytes(),
            ]):
                verify(11443)
            with patch("verify_hosted_release.download", side_effect=[
                manifest, INSTALLER.read_bytes(), INSTALLER.with_suffix(".py").read_bytes(), result.read_bytes(), b"corrupt",
            ]):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    verify(11443)


@unittest.skipUnless(sys.platform == "darwin", "Requires Apple installer tools")
class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tools = self.root / "bin"
        self.tools.mkdir()
        self.env = {**os.environ, "PATH": "{}:{}".format(self.tools, os.environ["PATH"]),
                    "TEST_ROOT": temp.name, "TEST_VERSION": VERSION, "CODEX_HOME": str(self.root / "codex")}
        for key in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY"):
            self.env.pop(key, None)
        self.script("sysctl", "printf '1\\n'")
        self.script("codex", '''
case "$1 $2" in
  'plugin marketplace') exit 0;;
  'plugin add')
    printf 'add\\n' >> "$TEST_ROOT/actions"
    source="$CODEX_HOME/hfl-marketplace/releases/$TEST_VERSION/source/plugins/hyperfilelens"
    installed="$CODEX_HOME/plugins/cache/hfl-instance/hyperfilelens/$TEST_VERSION"
    mkdir -p "$installed"
    cp -R "$source/." "$installed/";;
  'plugin list')
    source="$CODEX_HOME/hfl-marketplace/releases/$TEST_VERSION/source/plugins/hyperfilelens"
    printf '{"installed":[{"pluginId":"hyperfilelens@hfl-instance","installed":true,"enabled":true,"version":"%s","source":{"source":"local","path":"%s"}}]}\\n' "$TEST_VERSION" "$source";;
  *) exit 4;;
esac''')
        self.script("curl", '''
printf '%s\\n' "$@" >> "$TEST_ROOT/curl-args"
while [ "$#" -gt 0 ]; do
  case "$1" in --output) output=$2; shift;; https://*) url=$1;; esac
  shift
done
case "$url" in
  *plugin-release//*) exit 5;;
  */artifacts/*) printf 'artifact\\n' >> "$TEST_ROOT/actions"; cp "$TEST_ROOT/${url##*/}" "$output";;
  *) cp "$TEST_ROOT/manifest.json" "$output";;
esac
printf 200''')

    def script(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def make_release(self, tamper=None, unsafe=False):
        release = self.root / FILENAME
        files = {"plugins/hyperfilelens/" + name: (MODULE / "package" / name).read_bytes() for name in FILES}
        files[".agents/plugins/marketplace.json"] = b"{}"
        files[SKILL + "/scripts/hflctl"] = b'''#!/bin/sh
set -eu
if [ "$1" = self-test ]; then
  printf '{"format":"skill-cli-v1"}\\n'
elif [ "$1" = context ]; then
  cat "$TEST_ROOT/saved-context.json"
else
  [ "$#" = 6 ] && [ "$1 $2 $4 $5" = 'connect --url --enrollment-stdin --key-id' ] || exit 2
  IFS= read -r code
  case "$code" in hfl_connect_*) [ "${#code}" = 76 ] || exit 3;; *) exit 4;; esac
  printf '%s\\n' "$6" > "$TEST_ROOT/connected"
fi
'''
        if unsafe:
            files[SKILL + "/scripts/hflctl.py"] = "/outside"
        archive(release, files)
        digest = hashlib.sha256(release.read_bytes()).hexdigest()
        release_manifest = {"version": VERSION, "format": "skill-cli-v1", "enrollment": "stdin-v1", "artifacts": {
            "source": {"filename": FILENAME, "sha256": digest}}}
        if tamper == "checksum":
            release.write_bytes(b"corrupt")
        if tamper == "legacy":
            release_manifest.pop("format")
        (self.root / "manifest.json").write_text(json.dumps(release_manifest), encoding="utf-8")

    def run_installer(self, *options, **kwargs):
        return subprocess.run(["/bin/bash", str(INSTALLER), kwargs.get("origin", "https://hfl.example.test"), VERSION, *options],
                              env=self.env, input=kwargs.get("code", ""), capture_output=True, text=True, timeout=20)

    def test_install_and_reinstall_pass_code_only_on_stdin(self):
        self.make_release()
        first = self.run_installer("--connect-stdin", ID, code=CODE + "\n")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertNotIn(CODE, first.stdout + first.stderr)
        self.assertEqual((self.root / "connected").read_text().strip(), ID)
        second = self.run_installer()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("already installed", second.stdout)
        self.assertIn("complete installation and connection prompt", second.stdout)
        self.assertNotIn("hidden key input", second.stdout)
        self.assertEqual((self.root / "actions").read_text().splitlines(), ["artifact", "add"])

    def test_a_new_prompt_refreshes_the_connection_even_if_the_plugin_is_current(self):
        self.make_release()
        saved = self.root / "saved-context.json"
        saved.write_text(json.dumps({"instance": "https://hfl.example.test", "key_id": ID}))
        for _ in range(2):
            result = self.run_installer("--connect-stdin", ID, code=CODE + "\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.root / "connected").read_text().strip(), ID)
            self.assertNotIn(CODE, result.stdout + result.stderr)
            (self.root / "connected").unlink()
        self.assertEqual((self.root / "actions").read_text().splitlines(), ["artifact", "add"])

    def test_rejects_bad_checksum_legacy_archive_and_links(self):
        for tamper, unsafe, diagnostic in (("checksum", False, "checksum"), ("legacy", False, "not a Skill"),
                                            (None, True, "unsafe")):
            with self.subTest(tamper=tamper, unsafe=unsafe):
                self.make_release(tamper=tamper, unsafe=unsafe)
                result = self.run_installer()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn("add", (self.root / "actions").read_text().splitlines())

    def test_standalone_does_not_bypass_verification_remotely(self):
        result = self.run_installer("--standalone")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "curl-args").exists())
        self.make_release()
        result = self.run_installer("--standalone", origin="https://localhost:9443")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("localhost:9443:127.0.0.1", (self.root / "curl-args").read_text())
        self.assertIn("No connection was requested", result.stdout)

    def test_unsupported_platform_stops_before_network(self):
        self.script("uname", "echo Linux")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Apple Silicon", result.stderr)
        self.assertFalse((self.root / "curl-args").exists())


if __name__ == "__main__":
    unittest.main()
