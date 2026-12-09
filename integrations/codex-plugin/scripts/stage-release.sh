#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 ]] || { printf 'Usage: %s <deployment-candidate-output-directory>\n' "$0" >&2; exit 2; }
dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
repo=$(cd -- "$dir/../.." && pwd)
"$dir/scripts/build.sh"
version=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$dir/package/plugin.json")
artifact=$(python3 "$dir/scripts/stage_release.py" \
  --archive "$repo/build/codex-plugin/$version/source/hyperfilelens-$version-source.tar.gz" \
  --output "$1")
python3 "$dir/scripts/smoke.py" --marketplace "$artifact"
printf '[hflctl] Marketplace package staged and verified: %s\n' "$artifact"
