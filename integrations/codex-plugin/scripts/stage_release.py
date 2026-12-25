#!/usr/bin/env python3
"""Turn a verified Skill source archive into a deployable marketplace release."""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
from pathlib import Path
import tempfile

SKILL = "skills/hfl-backup-ops"
LAUNCHER = SKILL + "/scripts/hflctl"
LOGO = "assets/hyperfilelens-mark-512.png"
FILES = {"plugin.json", LOGO, SKILL + "/SKILL.md", SKILL + "/USAGE.md", LAUNCHER, LAUNCHER + ".py"}
SKILL_FILES = {SKILL + "/SKILL.md", SKILL + "/USAGE.md", LAUNCHER, LAUNCHER + ".py"}
PACKAGE = "source"
SKILL_PACKAGE = "skill_cli"
FORMAT = "skill-cli-v1"
MAX_PAYLOAD = 1024 * 1024


def marketplace():
    return {
        "name": "hfl-instance",
        "interface": {"displayName": "HyperFileLens"},
        "plugins": [{
            "name": "hyperfilelens",
            "source": {"source": "local", "path": "./plugins/hyperfilelens"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        }],
    }


def stage(plugin_archive, output):
    with tarfile.open(plugin_archive, "r:gz") as source:
        members = {}
        allowed_directories = {"assets", "skills", SKILL, SKILL + "/scripts"}
        seen = set()
        for member in source:
            if member.name in seen:
                raise ValueError("Duplicate entry in plugin archive")
            seen.add(member.name)
            if member.isdir() and member.name in allowed_directories:
                continue
            if not member.isfile() or member.name not in FILES or member.name in members:
                raise ValueError("Unexpected file in plugin archive")
            members[member.name] = member
        if set(members) != FILES or any(not 0 < member.size <= MAX_PAYLOAD // len(FILES) for member in members.values()):
            raise ValueError("Incomplete or oversized plugin archive")
        plugin = json.load(source.extractfile(members["plugin.json"]))
        required_fields = {"$schema", "name", "version", "description"}
        allowed_fields = required_fields | {"author", "extensions"}
        if not isinstance(plugin, dict) or not required_fields <= set(plugin) or set(plugin) - allowed_fields:
            raise ValueError("Invalid plugin metadata")
        version = plugin["version"]
        if (plugin["name"] != "hyperfilelens"
                or not isinstance(version, str)
                or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version)):
            raise ValueError("Invalid plugin name or version")
        if tuple(map(int, version.split("."))) < (0, 2, 0):
            raise ValueError("Expected a Skill and CLI release")
        extensions = plugin.get("extensions", {})
        if extensions:
            try:
                logo = extensions["com.openai"]["interface"]["logo"]
            except (KeyError, TypeError):
                raise ValueError("Invalid OpenAI plugin metadata") from None
            if logo != "./" + LOGO or LOGO not in members:
                raise ValueError("OpenAI plugin logo is missing from the source package")
        filename = f"hfl-codex-marketplace-{version}-{PACKAGE}.tar.gz"
        skill_filename = f"hfl-skill-cli-{version}.tar.gz"
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as temp_dir:
            temp = Path(temp_dir)
            artifact = temp / filename
            skill_artifact = temp / skill_filename
            # Do not let the temp filename, wall clock or source file metadata
            # affect a package that Codex caches by plugin version.
            with (artifact.open("wb") as stream,
                  gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as compressed,
                  tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as bundle):
                index = (json.dumps(marketplace(), indent=2) + "\n").encode()
                member = tarfile.TarInfo(".agents/plugins/marketplace.json")
                member.size = len(index)
                member.mode = 0o644
                bundle.addfile(member, io.BytesIO(index))
                for name in sorted(FILES):
                    file = members[name]
                    member = tarfile.TarInfo(f"plugins/hyperfilelens/{name}")
                    member.size = file.size
                    member.mode = 0o755 if name == LAUNCHER else 0o644
                    bundle.addfile(member, source.extractfile(file))
            with (skill_artifact.open("wb") as stream,
                  gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as compressed,
                  tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as bundle):
                for name in sorted(SKILL_FILES):
                    file = members[name]
                    member = tarfile.TarInfo(name)
                    member.size = file.size
                    member.mode = 0o755 if name == LAUNCHER else 0o644
                    bundle.addfile(member, source.extractfile(file))
            with artifact.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            with skill_artifact.open("rb") as stream:
                skill_digest = hashlib.file_digest(stream, "sha256").hexdigest()
            manifest = {
                "version": version,
                "format": FORMAT,
                "enrollment": "stdin-v1",
                "artifacts": {
                    PACKAGE: {"filename": filename, "sha256": digest},
                    SKILL_PACKAGE: {"filename": skill_filename, "sha256": skill_digest},
                },
            }
            (temp / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            for staged, destination in ((artifact, output / filename), (skill_artifact, output / skill_filename)):
                try:
                    # Link atomically; never overwrite an existing version.
                    os.link(staged, destination)
                except FileExistsError:
                    if (destination.is_symlink() or not destination.is_file()
                            or destination.stat().st_size != staged.stat().st_size
                            or destination.read_bytes() != staged.read_bytes()):
                        raise ValueError("This version is already staged with different bytes; bump the version") from None
            (temp / "manifest.json").replace(output / "manifest.json")
    return output / filename


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(stage(args.archive, args.output))


if __name__ == "__main__":
    main()
