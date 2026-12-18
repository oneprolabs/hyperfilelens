#!/usr/bin/env bash
# Validate how managed SaaS deploys persist the separate desktop integration flag.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
helper="${ROOT}/deploy/installer/apply-runtime-config.py"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

python3 - "$ROOT" "$tmp" <<'INNER'
from pathlib import Path
import os, re, subprocess, sys, textwrap

root, temp = map(Path, sys.argv[1:])

def render(relative_path, target, package_source, key, override):
    source = (root / relative_path).read_text()
    script, = (x for x in re.findall(r"<<'PY'\n(.*?)^ +PY$", source, re.M | re.S)
               if "HFL_INTEGRATION_OAUTH_ENABLED must be true or false" in x or "{key} must be true or false" in x)
    output = temp / "rendered.env"
    env = dict(os.environ, DEPLOY_TARGET=target, PACKAGE_SOURCE=package_source)
    env.pop(key, None)
    if override is not None:
        env[key] = override
    result = subprocess.run([sys.executable, "-c", textwrap.dedent(script), str(output)],
                            env=env, capture_output=True, text=True)
    if override == "invalid":
        assert result.returncode != 0 and "must be true or false" in result.stderr
        return None
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())

for target in ("test", "prod"):
    for path, key in ((".github/actions/deploy-saas/action.yml", "HFL_INTEGRATION_OAUTH_ENABLED"),
                      (".github/workflows/deploy_target.yml", f"{target.upper()}_INTEGRATION_OAUTH_ENABLED")):
        for value, expected in ((None, "true"), ("false", "false"), ("invalid", None)):
            result = render(path, target, "host-store", key, value)
            if expected is not None:
                assert result["HFL_INTEGRATION_OAUTH_ENABLED"] == expected
result = render(".github/workflows/deploy_target.yml", "community", "github", "COMMUNITY_INTEGRATION_OAUTH_ENABLED", None)
assert "HFL_INTEGRATION_OAUTH_ENABLED" not in result
INNER

# The OAuth flag is deployment-owned, independent of Google sign-in, and only
# accepted by staging and production. Standalone upgrades preserve local choices.
for target in test prod community; do
	oauth_env="${tmp}/oauth-${target}.env"
	printf 'HFL_INTEGRATION_OAUTH_ENABLED=false\n' >"${oauth_env}"
	printf 'HFL_DEPLOY_TARGET=%s\nHFL_INTEGRATION_OAUTH_ENABLED=true\n' "${target}" >"${tmp}/oauth-runtime.env"
	python3 "${helper}" --env-file "${oauth_env}" --runtime-env-file "${tmp}/oauth-runtime.env" >/dev/null
	case "${target}" in
		community) grep -Fx 'HFL_INTEGRATION_OAUTH_ENABLED=false' "${oauth_env}" >/dev/null ;;
		*) grep -Fx 'HFL_INTEGRATION_OAUTH_ENABLED=true' "${oauth_env}" >/dev/null ;;
	esac
done
printf 'HFL_DEPLOY_TARGET=prod\nHFL_INTEGRATION_OAUTH_ENABLED=false\n' >"${tmp}/oauth-runtime.env"
python3 "${helper}" --env-file "${tmp}/oauth-prod.env" --runtime-env-file "${tmp}/oauth-runtime.env" >/dev/null
grep -Fx 'HFL_INTEGRATION_OAUTH_ENABLED=false' "${tmp}/oauth-prod.env" >/dev/null
printf 'HFL_DEPLOY_TARGET=prod\nHFL_INTEGRATION_OAUTH_ENABLED=typo\n' >"${tmp}/oauth-runtime.env"
if python3 "${helper}" --env-file "${tmp}/oauth-prod.env" --runtime-env-file "${tmp}/oauth-runtime.env" >/dev/null 2>&1; then
	printf 'ERROR: invalid OAuth toggle was accepted\n' >&2
	exit 1
fi
grep -Fx 'HFL_INTEGRATION_OAUTH_ENABLED=false' "${tmp}/oauth-prod.env" >/dev/null

printf 'SaaS integration OAuth deployment contracts passed.\n'
