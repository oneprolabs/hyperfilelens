#!/usr/bin/env python3
"""Store the actual Docker image ID in the gateway archive's gzip header."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tarfile
import tempfile


COMPAT_TAG = "hyperfilelens-sourcelens-lensnode:latest"
VERSION_TAG = re.compile(r"oneprolabs/sourcelens-lensnode:[0-9]+\.[0-9]+\.[0-9]+")
CONFIG_PATH = re.compile(r"(?:blobs/sha256/)?[0-9a-f]{64}(?:\.json)?")


def oci_identities(index, blobs, ref, config_digest):
    """Validate the tagged OCI descriptor and its linux/amd64 manifest."""
    if not isinstance(index, dict) or not isinstance(index.get("manifests"), list):
        return []
    normalized_ref = "docker.io/" + (ref if "/" in ref else "library/" + ref)
    roots = {
        desc.get("digest") for desc in index.get("manifests", [])
        if isinstance(desc, dict) and isinstance(desc.get("annotations"), dict)
        and isinstance(desc.get("digest"), str)
        and desc["annotations"].get("io.containerd.image.name") in (ref, normalized_ref)
    }
    if len(roots) != 1:
        return []
    root_id = next(iter(roots))
    root = blobs.get(root_id, {})
    if isinstance(root.get("manifests"), list):
        candidates = [
            entry.get("digest") for entry in root["manifests"]
            if isinstance(entry, dict) and isinstance(entry.get("platform"), dict)
            and isinstance(entry.get("digest"), str)
            and entry["platform"].get("os") == "linux"
            and entry["platform"].get("architecture") == "amd64"
        ]
        if len(candidates) != 1:
            return []
        manifest_id = candidates[0]
    else:
        manifest_id = root_id
    manifest = blobs.get(manifest_id, {})
    if not isinstance(manifest.get("config"), dict) or manifest["config"].get("digest") != config_digest:
        return []
    return list(dict.fromkeys((root_id, manifest_id)))


def bundle_identity(archive):
    """Select the same image as the legacy load path for both Docker stores."""
    configs = {}
    blobs = {}
    manifest = index = None
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            if not member.isfile() or member.size > 1024 * 1024:
                continue
            name = member.name[2:] if member.name.startswith("./") else member.name
            if name == "manifest.json":
                manifest = json.load(stream.extractfile(member))
            elif name == "index.json":
                index = json.load(stream.extractfile(member))
            elif CONFIG_PATH.fullmatch(name):
                content = stream.extractfile(member).read()
                try:
                    data = json.loads(content)
                except (UnicodeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                digest = hashlib.sha256(content).hexdigest()
                if name.rsplit("/", 1)[-1].split(".", 1)[0] != digest:
                    continue
                if name.startswith("blobs/sha256/"):
                    blobs["sha256:" + digest] = data
                if data.get("os") == "linux" and data.get("architecture") == "amd64":
                    configs[name] = "sha256:" + digest
    if not isinstance(manifest, list):
        return None
    selected = [
        entry for entry in manifest
        if isinstance(entry, dict) and COMPAT_TAG in (entry.get("RepoTags") or [])
    ]
    if len(selected) != 1:
        return None
    entry = selected[0]
    tags = sorted({tag for tag in (entry.get("RepoTags") or []) if VERSION_TAG.fullmatch(tag)})
    config = entry.get("Config", "")
    config = config[2:] if config.startswith("./") else config
    digest = configs.get(config)
    if len(tags) <= 1 and digest:
        ref = tags[0] if tags else COMPAT_TAG
        # Classic Docker reports the config digest; containerd can report the
        # platform manifest or the tagged index descriptor instead.
        ids = [digest, *oci_identities(index, blobs, ref, digest)]
        return f"linux/amd64 {','.join(ids)} {ref}".encode("ascii")
    return None


def stamp(archive, strict=False):
    """Add a bounded optional gzip extra field without changing the tar stream."""
    identity = bundle_identity(archive)
    if identity is None:
        if strict:
            raise ValueError("archive does not identify one supported LensNode image")
        return
    with archive.open("rb") as original:
        head = original.read(10)
        # All current exporters use gzip -n. Unknown header layouts stay legacy.
        if len(head) != 10 or head[:4] != b"\x1f\x8b\x08\x00":
            if strict:
                raise ValueError("expected a plain gzip header for the LensNode archive")
            return
        extra = b"HL" + struct.pack("<H", len(identity)) + identity
        with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(head[:3] + b"\x04" + head[4:])
                out.write(struct.pack("<H", len(extra)) + extra)
                shutil.copyfileobj(original, out, length=1024 * 1024)
                out.close()
                temporary.chmod(archive.stat().st_mode & 0o777)
                os.replace(temporary, archive)
            finally:
                temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    stamp(Path(sys.argv[1]), strict="--required" in sys.argv[2:])
