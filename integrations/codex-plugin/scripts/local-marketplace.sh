#!/usr/bin/env bash
set -euo pipefail

module_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
repo_dir=$(cd -- "$module_dir/../.." && pwd)
root="$repo_dir/build/codex-plugin/local-skill-marketplace"
# The generator emits a shell-ready command. Restrict local catalog coordinates.
[[ $root =~ ^(/[A-Za-z0-9_-][A-Za-z0-9._-]*)+$ ]] || {
  printf '%s\n' 'Use an absolute checkout path with no spaces or shell metacharacters.' >&2
  exit 2
}
"$module_dir/scripts/build.sh"
version=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$module_dir/package/plugin.json")
archive="$repo_dir/build/codex-plugin/$version/source/hyperfilelens-$version-source.tar.gz"
frontend_tmp="$repo_dir/src/frontend/.tmp"
mkdir -p "$root/.agents/plugins" "$root/plugins/hyperfilelens" "$frontend_tmp"
# This directory is generated exclusively by this script; the archive has a fixed allowlist.
tar -xzf "$archive" -C "$root/plugins/hyperfilelens"
python3 - "$root" "$frontend_tmp" "$version" <<'PY'
import json
import sys
from pathlib import Path

root, frontend_tmp = map(Path, sys.argv[1:3])
name = "hfl-local-dev"
manifest = {
    "name": name,
    "interface": {"displayName": "HyperFileLens Local Development"},
    "plugins": [{
        "name": "hyperfilelens",
        "source": {"source": "local", "path": "./plugins/hyperfilelens"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
    }],
}
for path, content in [
    (root / ".agents/plugins/marketplace.json", manifest),
    (frontend_tmp / "codex-local-catalog.json", {"source": str(root), "name": name, "version": sys.argv[3]}),
]:
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps(content, indent=2) + "\n")
    temp.replace(path)
PY
printf 'Local development catalog: %s\n' "$root"
printf 'Use the same Mac as the HFL checkout. This does not publish a plugin.\n'
