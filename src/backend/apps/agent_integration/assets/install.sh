#!/usr/bin/env bash
# HFL publishes this bootstrap without runtime credentials.
set -euo pipefail
umask 077

fail() { printf 'HyperFileLens Codex: %s\n' "$*" >&2; exit 1; }
[[ $# -ge 2 ]] || fail 'Pass the HFL HTTPS origin and approved version; never pass a credential as an argument.'
origin=$1
expected_version=$2
shift 2
standalone=()
local_tls=()
if [[ ${1:-} == --standalone ]]; then
  standalone=(--standalone)
  local_tls=(--insecure --noproxy '*')
  shift
fi
connect_key_id=
if [[ $# != 0 ]]; then
  key_id_pattern='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
  [[ $# == 2 && $1 == --connect-stdin && $2 =~ $key_id_pattern && ! -t 0 ]] || fail 'Expected a public key ID and a connection code on standard input.'
  connect_key_id=$2
fi
origin_pattern='^https://([A-Za-z0-9][A-Za-z0-9.-]*|\[[A-Fa-f0-9:]+\])(:[0-9]{1,5})?$'
[[ $origin =~ $origin_pattern ]] || fail 'Expected an HTTPS origin without a path, query or credentials.'
if [[ ${standalone[@]+yes} ]]; then
  loopback_pattern='^https://(localhost|127\.0\.0\.1|\[::1\])(:([0-9]{1,5}))?$'
  [[ $origin =~ $loopback_pattern ]] || fail 'Standalone mode is only for this computer’s loopback HFL instance.'
  if [[ ${BASH_REMATCH[1]} == localhost ]]; then
    local_tls+=(--resolve "localhost:${BASH_REMATCH[3]:-443}:127.0.0.1")
  fi
fi
[[ $expected_version =~ ^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$ ]] || fail 'Invalid approved version.'
[[ -z ${SSH_CONNECTION:-}${SSH_CLIENT:-}${SSH_TTY:-} ]] || fail 'Run this installer on the computer running Codex, not over SSH.'
[[ $(uname -s) == Darwin && $(sysctl -in hw.optional.arm64 2>/dev/null || true) == 1 ]] || fail 'This release is supported on Apple Silicon Macs; no package was downloaded.'
if command -v codex >/dev/null 2>&1; then
  codex_cli=$(command -v codex)
elif [[ -x /Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex ]]; then
  codex_cli=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
elif [[ -x /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex ]]; then
  codex_cli=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
else
  fail 'Codex CLI was not found. Install Codex on this Mac first.'
fi
python_bin=
for candidate in /opt/homebrew/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [[ -x $candidate ]] && { "$candidate" -I -S -c 'import sys; sys.exit(sys.version_info < (3, 6))'; } >/dev/null 2>&1; then
    python_bin=$candidate
    break
  fi
done
[[ -n $python_bin ]] || fail 'Install a maintained Python 3 (minimum 3.6) on this Mac; no pip packages are needed.'
codex_run() { "$codex_cli" "$@" </dev/null; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
base="$origin/api/v1/agent-integration/plugin-release/"
fetch() {
  local code
  code=$(curl --disable --silent --fail --proto '=https' --max-redirs 0 --connect-timeout 10 --max-time 180 --max-filesize "$3" \
    ${local_tls[@]+"${local_tls[@]}"} --output "$2" --write-out '%{http_code}' "$1" 2>/dev/null) || fail 'Download failed. Check the approved HFL address and its connection settings.'
  [[ $code == 200 ]] || fail 'Download did not return HTTP 200. Redirects are not permitted.'
  [[ $(wc -c < "$2") -le $3 ]] || fail 'Download exceeded the release size limit.'
}
fetch "$base" "$work/manifest.json" 16384
extract_field() { /usr/bin/plutil -extract "$1" raw -o - "$2" 2>/dev/null; }
[[ $(extract_field format "$work/manifest.json") == skill-cli-v1 ]] || fail 'This release is not a Skill and CLI package.'
version=$(extract_field version "$work/manifest.json") || fail 'Invalid release manifest.'
[[ $version == "$expected_version" ]] || fail 'The HFL release changed. Generate a fresh installation prompt.'
[[ $(extract_field enrollment "$work/manifest.json") == stdin-v1 ]] || fail 'This release cannot redeem a connection code.'
filename=$(extract_field artifacts.source.filename "$work/manifest.json") || fail 'This instance has no approved source package.'
digest=$(extract_field artifacts.source.sha256 "$work/manifest.json") || fail 'Release checksum is missing.'
[[ $digest =~ ^[a-f0-9]{64}$ ]] || fail 'Invalid release checksum.'
[[ $filename == "hfl-codex-marketplace-$version-source.tar.gz" ]] || fail 'Package filename does not match the approved format and version.'

market_name=hfl-instance
plugin_selector="hyperfilelens@$market_name"
codex_home="${CODEX_HOME:-$HOME/.codex}"
mkdir -p "$codex_home"
CODEX_HOME=$(cd "$codex_home" && pwd -P)
export CODEX_HOME
root="$CODEX_HOME/hfl-marketplace"
cache="$CODEX_HOME/plugins/cache/$market_name/hyperfilelens"
release="$root/releases/$version/source"
plugin=plugins/hyperfilelens
skill=skills/hfl-backup-ops
mkdir -p "$root/.agents/plugins" "$(dirname "$release")"
lock="$root/.install-lock"
mkdir "$lock" 2>/dev/null || fail 'Another HFL installation is using this Codex profile.'
staging=
trap 'rm -rf -- "$work"; if [[ -n $staging ]]; then rm -rf -- "$staging"; fi; rmdir -- "$lock"' EXIT
if [[ -f $release/.verified-sha256 ]]; then
  [[ $(cat "$release/.verified-sha256") == "$digest" ]] || fail 'This version has different bytes from the installed release. Publish a new version.'
else
  [[ ! -e $release && ! -L $release ]] || fail 'A release directory exists without a verification record.'
  archive="$work/$filename"
  fetch "${base}artifacts/$filename" "$archive" 1048576
  [[ $(/usr/bin/shasum -a 256 "$archive" | awk '{print $1}') == "$digest" ]] || fail 'Package checksum differs from the approved release.'
  staging=$(mktemp -d "$(dirname "$release")/.stage.XXXXXX")
  if ! "$python_bin" -I -S - "$archive" "$staging" "$version" <<'PY'
import json
from pathlib import Path
import sys
import tarfile

package = 'plugins/hyperfilelens/'
skill = package + 'skills/hfl-backup-ops/'
logo = package + 'assets/hyperfilelens-mark-512.png'
files = {'.agents/plugins/marketplace.json', package + 'plugin.json', skill + 'SKILL.md',
         skill + 'scripts/hflctl', skill + 'scripts/hflctl.py'}
if tuple(map(int, sys.argv[3].split("."))) >= (0, 7, 9):
    files.add(skill + "USAGE.md")
root = Path(sys.argv[2])
try:
    with tarfile.open(sys.argv[1], 'r:gz') as archive:
        seen = set()
        for entry in archive:
            if entry.name not in files | {logo} or entry.name in seen or not entry.isfile() or not 0 < entry.size <= 262144:
                raise ValueError
            seen.add(entry.name)
            path = root / entry.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.extractfile(entry).read())
            path.chmod(0o700 if entry.name == skill + 'scripts/hflctl' else 0o600)
        if seen not in (files, files | {logo}):
            raise ValueError
    metadata = json.loads((root / (package + 'plugin.json')).read_text(encoding='utf-8'))
    required = {'$schema', 'name', 'version', 'description'}
    allowed = required | {'author', 'extensions'}
    if not isinstance(metadata, dict) or not required <= set(metadata) or set(metadata) - allowed or metadata['name'] != 'hyperfilelens' or metadata['version'] != sys.argv[3]:
        raise ValueError
    extensions = metadata.get('extensions', {})
    if extensions:
        if extensions['com.openai']['interface']['logo'] != './assets/hyperfilelens-mark-512.png' or logo not in seen:
            raise ValueError
    elif logo in seen:
        raise ValueError
except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, EOFError):
    sys.exit(1)
PY
  then
    fail 'Unexpected, incomplete or unsafe content in the plugin archive.'
  fi
  printf '%s\n' "$digest" > "$staging/.verified-sha256"
  mv -- "$staging" "$release"
  staging=
fi

manifest_next=$(mktemp "$root/.agents/plugins/.marketplace.XXXXXX")
printf '{"name":"%s","interface":{"displayName":"HyperFileLens"},"plugins":[{"name":"hyperfilelens","source":{"source":"local","path":"./releases/%s/source/plugins/hyperfilelens"},"policy":{"installation":"AVAILABLE","authentication":"ON_INSTALL"}}]}\n' "$market_name" "$version" > "$manifest_next"
mv -f -- "$manifest_next" "$root/.agents/plugins/marketplace.json"
codex_run plugin marketplace add "$root"
installed="$cache/$version/$skill/scripts/hflctl"
matching_active_release() {
  local item
  local files=(plugin.json "$skill/SKILL.md" "$skill/scripts/hflctl" "$skill/scripts/hflctl.py")
  if [[ -f $release/$plugin/$skill/USAGE.md ]]; then files+=("$skill/USAGE.md"); fi
  if [[ -f $release/$plugin/assets/hyperfilelens-mark-512.png ]]; then files+=(assets/hyperfilelens-mark-512.png); fi
  for item in "${files[@]}"; do
    [[ ! -L $cache/$version/$item ]] && cmp -s "$cache/$version/$item" "$release/$plugin/$item" || return 1
  done
  [[ -x $installed ]] || return 1
  codex_run plugin list --marketplace "$market_name" --json > "$work/plugins.json" || return 1
  "$python_bin" -I -S - "$work/plugins.json" "$version" "$release/$plugin" <<'PY'
import json
import os
import sys
try:
    with open(sys.argv[1], encoding='utf-8') as stream:
        entries = json.load(stream)['installed']
    matches = [item for item in entries if item.get('pluginId') == 'hyperfilelens@hfl-instance']
    sys.exit(not (len(matches) == 1 and matches[0]['version'] == sys.argv[2]
                  and matches[0]['installed'] is True and matches[0]['enabled'] is True
                  and matches[0]['source']['source'] == 'local'
                  and os.path.realpath(matches[0]['source']['path']) == sys.argv[3]))
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    sys.exit(1)
PY
}
if matching_active_release; then
  printf 'HyperFileLens %s is already installed and enabled.\n' "$version"
else
  codex_run plugin add "$plugin_selector"
  matching_active_release || fail 'Codex did not activate the expected Skill and CLI release in this profile.'
  printf 'HyperFileLens %s installed. Open a new Codex conversation if needed.\n' "$version"
fi
"$installed" self-test > "$work/runtime.json" </dev/null || fail 'The installed hflctl could not run in this environment.'
[[ $(extract_field format "$work/runtime.json") == skill-cli-v1 ]] || fail 'The installed CLI returned an unexpected runtime format.'
printf 'Installed HFL CLI: %s\n' "$installed"
# A supplied installation token requests verifying and saving the selected key.
if [[ -n $connect_key_id ]]; then
  "$installed" connect --url "$origin" ${standalone[@]+"${standalone[@]}"} --enrollment-stdin --key-id "$connect_key_id"
else
  printf 'No connection was requested. Generate a complete installation and connection prompt in HFL to connect.\n'
fi
