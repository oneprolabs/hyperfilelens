#!/usr/bin/env python3
"""Verify the Codex bundle through an isolated formal-install tenant gateway."""

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import ssl
import tempfile
import tarfile

from smoke import smoke
from stage_release import SKILL_FILES

BASE = "/api/v1/agent-integration/plugin-release/"
MODULE = Path(__file__).resolve().parents[1]
INSTALLER = MODULE.parents[1] / "src/backend/apps/agent_integration/assets/install.sh"


def download(port, path, limit):
    # The isolated release fixture uses a self-signed certificate. This verifier
    # cannot connect off-machine and never follows redirects or sends credentials.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=15)
    try:
        conn.request("GET", BASE + path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("HFL returned HTTP {} for {}".format(response.status, BASE + path))
        contents = response.read(limit + 1)
        if not contents or len(contents) > limit:
            raise ValueError("Unexpected download size for " + BASE + path)
        return contents
    finally:
        conn.close()


def verify(port):
    version = json.loads((MODULE / "package/plugin.json").read_text(encoding="utf-8"))["version"]
    name = "hfl-codex-marketplace-{}-source.tar.gz".format(version)
    skill_name = "hfl-skill-cli-{}.tar.gz".format(version)
    manifest = json.loads(download(port, "", 16384))
    if (manifest.get("format") != "skill-cli-v1" or manifest.get("enrollment") != "stdin-v1"
            or manifest.get("version") != version or set(manifest.get("artifacts", {})) != {"source", "skill_cli"}
            or manifest["artifacts"]["source"]["filename"] != name
            or manifest["artifacts"]["skill_cli"]["filename"] != skill_name):
        raise ValueError("HFL is not serving the expected bundled Skill release")
    if download(port, "install.sh", 131072) != INSTALLER.read_bytes():
        raise ValueError("The HFL-hosted installer does not match the release source")
    if tuple(map(int, version.split("."))) >= (0, 3, 0):
        if (manifest.get("installer") != "python-v1" or manifest.get("installer_enrollment") != "stdin-v1"
                or not {"macos", "windows"}.issubset(manifest.get("platforms", []))):
            raise ValueError("HFL is not advertising the universal Python installer and required platforms")
        if download(port, "install.py", 131072) != INSTALLER.with_suffix(".py").read_bytes():
            raise ValueError("The HFL-hosted Python installer does not match the release source")
    contents = download(port, "artifacts/" + name, 1024 * 1024)
    digest = hashlib.sha256(contents).hexdigest()
    if digest != manifest["artifacts"]["source"]["sha256"]:
        raise ValueError("The HFL-hosted package checksum does not match the manifest")
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / name
        archive.write_bytes(contents)
        smoke(archive, marketplace=True, expected_source=MODULE / "package")
    skill_contents = download(port, "artifacts/" + skill_name, 1024 * 1024)
    skill_digest = hashlib.sha256(skill_contents).hexdigest()
    if skill_digest != manifest["artifacts"]["skill_cli"]["sha256"]:
        raise ValueError("The HFL-hosted shared Skill checksum does not match the manifest")
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / skill_name
        archive.write_bytes(skill_contents)
        with tarfile.open(archive, "r:gz") as bundle:
            names = set()
            for member in bundle:
                if not member.isfile() or member.name in names:
                    raise ValueError("Unexpected shared Skill package content")
                names.add(member.name)
                source = MODULE / "package" / member.name
                if (not source.is_file() or bundle.extractfile(member).read() != source.read_bytes()
                        or member.mode != (0o755 if member.name == "skills/hfl-backup-ops/scripts/hflctl" else 0o644)):
                    raise ValueError("Shared Skill package content differs from the approved source")
            if names != SKILL_FILES:
                raise ValueError("Shared Skill package contents do not match the approved layout")
    print("HFL-hosted Codex and shared Skill {} verified: {}, {}".format(version, digest, skill_digest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="Loopback HTTPS tenant gateway port")
    args = parser.parse_args()
    try:
        verify(args.port)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as error:
        parser.exit(1, "Codex release verification failed: {}\n".format(error))


if __name__ == "__main__":
    main()
