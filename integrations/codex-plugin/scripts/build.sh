#!/usr/bin/env bash
set -euo pipefail
module_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
repo_dir=$(cd -- "$module_dir/../.." && pwd)
version=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$module_dir/package/plugin.json")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 2
out="$repo_dir/build/codex-plugin/$version/source"
skill=skills/hfl-backup-ops
mkdir -p "$out"
COPYFILE_DISABLE=1 tar -C "$module_dir/package" -czf "$out/hyperfilelens-$version-source.tar.gz" \
  plugin.json assets/hyperfilelens-mark-512.png "$skill/SKILL.md" "$skill/USAGE.md" "$skill/scripts/hflctl" "$skill/scripts/hflctl.py"
python3 "$module_dir/scripts/smoke.py" "$out/hyperfilelens-$version-source.tar.gz"
printf '[hflctl] Source package built and verified: %s\n' "$out/hyperfilelens-$version-source.tar.gz"
