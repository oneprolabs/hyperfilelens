#!/usr/bin/env bash
# One-shot local development stack: prepare host artifacts + agent publish + Docker Compose.
#
# Usage:
#   ./dev/stack.sh up
#   ./dev/stack.sh down
#   ./dev/stack.sh restart
#   ./dev/stack.sh restart --force
#
# up      — full prepare + build dependency images + start bind-mounted HFL source
# down    — docker compose down
# restart — full prepare with cache + recreate services when configuration changed
# restart --force — clean build caches, rebuild dependency images, force-recreate containers
set -euo pipefail

configure_macos_dev_shell() {
	[[ "$(uname -s)" == "Darwin" ]] || return 0
	if ((BASH_VERSINFO[0] < 5)); then
		command -v brew >/dev/null 2>&1 || {
			printf 'ERROR: macOS development requires Homebrew Bash 5 or newer; install Homebrew and run: brew install bash\n' >&2
			exit 2
		}
		local brew_bash
		brew_bash="$(brew --prefix bash 2>/dev/null)/bin/bash"
		[[ -x "${brew_bash}" ]] || {
			printf 'ERROR: macOS development requires Homebrew Bash 5 or newer; run: brew install bash\n' >&2
			exit 2
		}
		exec "${brew_bash}" "$0" "$@"
	fi
	# Make `#!/usr/bin/env bash` child scripts resolve to Homebrew Bash as well.
	# Without this, macOS falls back to its Bash 3.2 after this script re-execs.
	local brew_bash_dir
	brew_bash_dir="$(brew --prefix bash 2>/dev/null)/bin"
	[[ -x "${brew_bash_dir}/bash" ]] && PATH="${brew_bash_dir}:${PATH}"
	local prefix candidate
	for prefix in coreutils findutils gnu-sed gnu-tar grep; do
		candidate="$(brew --prefix "${prefix}" 2>/dev/null || true)/libexec/gnubin"
		[[ -d "${candidate}" ]] && PATH="${candidate}:${PATH}"
	done
	export PATH
	export DOCKER_DEFAULT_PLATFORM="${DOCKER_DEFAULT_PLATFORM:-linux/amd64}"
}
configure_macos_dev_shell "$@"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
INVOCATION_DIR="$(pwd -P)"
# shellcheck source=../tools/lib/logging.sh
source "${ROOT}/tools/lib/logging.sh"
# shellcheck source=../tools/lib/env-file.sh
source "${ROOT}/tools/lib/env-file.sh"
# shellcheck source=../tools/lib/docker-images.sh
source "${ROOT}/tools/lib/docker-images.sh"
# shellcheck source=../tools/kopia/common.sh
source "${ROOT}/tools/kopia/common.sh"

COMPOSE=()
EXTENSION_COMPOSE_MATERIALIZED=0
OSS_WORKTREE_DIR="${ROOT}"
WORKTREE_DIR="${ROOT}"
WORKTREE_DIR_EXPLICIT=0
export WORKTREE_DIR

MIRROR_GITHUB_DOWNLOAD=""
MIRROR_GITHUB_TOKEN=""
MIRROR_DOCKER_DOWNLOAD=""
MIRROR_APT=""
OPT_GO_PROXY=""
OPT_GO_SUMDB=""
OPT_PIP_INDEX_URL=""
OPT_PIP_TRUSTED_HOST=""
OPT_NPM_REGISTRY=""
OPT_AGENT_VERSION=""
AGENT_VERSION_READY=0
AGENT_COMPOSE_OVERLAY=""
WITH_SOURCELENS=""
SOURCELENS_GIT_REF="${SOURCELENS_GIT_REF:-}"
SOURCELENS_GIT_URL="${SOURCELENS_GIT_URL:-}"
HFL_ONLY_DOWN=0
LOG_FILE="${HFL_LOG_FILE:-}"
VERBOSE="${HFL_LOG_VERBOSE:-0}"
PRINT_CONFIG=0
FORCE_PULL=0
DEV_OFFLINE="${DEV_OFFLINE:-}"
DOCKER_PULL_TIMEOUT="${DOCKER_PULL_TIMEOUT_SECONDS:-}"
DOCKER_PULL_RETRIES="${DOCKER_PULL_RETRIES:-}"
CLEAN_SCOPE=""
CLEAN_YES=0
STATE_FILE="${ROOT}/build/state/dev-stack.json"
WEBSITE_OUTPUT="${ROOT}/build/website"
WEBSITE_BUILDER_IMAGE="hyperfilelens-website-builder:dev"
WEBSITE_BASE_IMAGE="node:22-alpine"
WEBSITE_ARTIFACT_REBUILT=0
LANGUAGE_PACK_BUILDER_IMAGE="hyperfilelens-language-pack-builder:dev"
LANGUAGE_PACK_BUILD_OUTPUT="${ROOT}/build/language-packs"
# Open Core extensions: CLI --extension-source only (not a .env setting).
EXTENSION_SOURCES=()
EXTENSION_SOURCES_CSV=""
DEV_PUBLIC_URL=""
DEV_ADMIN_PUBLIC_URL=""

usage() {
	cat <<'USAGE'
Usage:
  ./dev/stack.sh <command> [options]
  ./dev/stack.sh --print-config
  ./dev/stack.sh --help

Commands:
  up         Prepare dependencies and start the development stack
  restart    Refresh dependencies and recreate changed services
  down       Stop HyperFileLens and bundled SourceLens
  status     Show HFL and SourceLens service state and published ports
  doctor     Check host tools, configuration, images, permissions, and ports
  smoke      Run pinned Playwright login and HMR smoke tests
  clean      Remove selected development resources

Command-specific options:
  restart:
    --force       Rebuild development dependency images without cache

  down:
    --hfl-only    Stop HyperFileLens and leave SourceLens running

  clean:
    --runtime     Remove containers, Compose networks, and the frontend
                  modules volume
    --cache       Remove generated build caches and local development images
    --data        Remove runtime databases, logs, and generated media
                  (requires --yes)
    --all         Remove runtime, cache, and data (requires --yes)
    --yes         Confirm removal of runtime data

Default up/restart workflow:
  .env                Create from .env.example if missing
  TLS certificates    Validate repository-pinned default certificates
  Kopia               Prepare the unified Backend and Agent binary matrix
  Backend             Bind-mount source with automatic API, worker, and
                      scheduler restart
  Frontend            Bind-mount source with Vite HMR and persistent
                      node_modules
  Website             Serve the static artifact through the shared Nginx
                      gateway; no Website container
  Agent               Publish the full bundle to data/media/agent-releases/
  Platform Gateway    Install or refresh the local Agent and LensNode on
                      Linux amd64 when HFL_PLATFORM_GATEWAY_AUTO_DEPLOY=true
  SourceLens          Use bundled mode by default; clone or update the source
                      as a build input, then run the images. External mode
                      prepares the Gateway LensNode bundle without touching
                      the external stack

SourceLens options (enabled by default for up/restart):
  --no-sourcelens             Skip SourceLens clone, build, and start
  --sourcelens-ref REF        SourceLens release tag in vX.Y.Z form
  --sourcelens-git-url URL    Override the SourceLens repository URL
                              (env: SOURCELENS_GIT_URL)

Agent upgrade testing (up/restart only):
  --agent-version VERSION     Build and select an explicit X.Y.Z Agent test
                              version, independently of the HEAD release tag.
                              Overrides RELEASE_VERSION for Agent publishing
                              only. Without this option, existing version
                              resolution and runtime settings are unchanged.
                              The runtime override lasts for this invocation;
                              .env and the Host product version are unchanged.

Extensions (optional overlay; Community default: no extensions):
  --extension-source SRC      Local path or Git/HTTPS URL[@REF]. Repeatable.
                              Not read from .env (prepare/packaging input only).
                              Private HTTPS uses --github-token or
                              HFL_EXTENSION_GIT_TOKEN; SSH uses your agent.
                              Materializes sources to
                              build/docker-compose.extensions.yml.
                              Runtime containers receive only materialized
                              HFL_EXTENSIONS paths; API and Web never clone
                              extension repositories at runtime.

Community worktree (optional):
  --worktree-dir PATH         Bind-mount an OSS worktree's src/backend and
                              src/frontend into the running containers.
                              Relative paths are resolved from the directory
                              where stack.sh is invoked. Compose files, data,
                              build output, and extensions remain in this repo.
                              up/restart recreate containers automatically.

Deployment identity (optional for source deployments reached from another host):
  --public-url URL            Canonical tenant origin used by remote Agents
                              and generated links
  --admin-public-url URL      Canonical Admin Console origin

Mirror and dependency options (environment variables are used as fallbacks):
  --github-download-mirror URL    GitHub Git and release mirror
                                  (env: GITHUB_DOWNLOAD_MIRROR)
  --github-token TOKEN            GitHub API or release token, private
                                  SourceLens clone token, and private extension
                                  source token
                                  (env: GITHUB_TOKEN or HFL_EXTENSION_GIT_TOKEN)
  --docker-download-mirror URL    Docker Hub mirror for builds and runtime
                                  images
                                  (env: DOCKER_DOWNLOAD_MIRROR)
  --apt-mirror URL                Ubuntu apt mirror for NAS dependencies
                                  (env: APT_MIRROR)
  --ubuntu2404-arch ARCH          Ubuntu 24.04 NAS package architecture:
                                  amd64, arm64, or all (default: amd64)
  --kopia-mode MODE               Kopia artifact mode: build or download
  --kopia-git-url URL             Kopia source repository URL
  --kopia-ref REF                 Kopia release ref in vX.Y.Z form
  --go-proxy URL                  Go module proxy (env: GOPROXY)
  --go-sumdb VALUE                Go checksum database (env: GOSUMDB)
  --pip-index-url URL             Python package index (env: PIP_INDEX_URL)
  --pip-trusted-host HOST         Trusted pip host (env: PIP_TRUSTED_HOST)
  --npm-registry URL              npm registry (env: NPM_REGISTRY)
  --pull                          Refresh runtime images with a valid local
                                  fallback
  --offline                       Forbid registry, Git, and dependency network
                                  access
  --pull-timeout SECONDS          Docker pull timeout per attempt (default: 180)
  --pull-retries COUNT            Docker pull attempts (default: 2)

Output options:
  --log-file FILE             Write complete stdout and stderr to FILE with
                              timestamps
                              (default path:
                              build/logs/dev-<command>-<time>-<pid>.log)
  --verbose                   Enable debug logs
  --print-config              Print effective non-secret configuration and exit
  -h, --help                  Show this help

Examples:
  ./dev/stack.sh up

  ./dev/stack.sh up --worktree-dir ../hyperfilelens-feature

  ./dev/stack.sh up \
    --worktree-dir ../hyperfilelens-feature \
    --extension-source ../hyperfilelens-ee-feature

  ./dev/stack.sh up --public-url https://192.168.8.66:11443 \
    --admin-public-url https://192.168.8.66:11444

  ./dev/stack.sh up --ubuntu2404-arch amd64

  ./dev/stack.sh up --agent-version 0.3.6

  ./dev/stack.sh down

  ./dev/stack.sh down --hfl-only

  ./dev/stack.sh restart

  ./dev/stack.sh restart --force

  ./dev/stack.sh clean --runtime

  ./dev/stack.sh clean --cache

  ./dev/stack.sh clean --data --yes

  ./dev/stack.sh clean --all --yes

  # Community Edition
  ./dev/stack.sh up \
    --github-download-mirror https://ghfast.top \
    --docker-download-mirror docker.m.daocloud.io \
    --apt-mirror https://mirrors.tuna.tsinghua.edu.cn \
    --go-proxy https://goproxy.cn,direct \
    --go-sumdb sum.golang.google.cn \
    --pip-index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    --npm-registry https://registry.npmmirror.com

  # Enterprise Edition
  ./dev/stack.sh up \
    --extension-source ../hyperfilelens-ee \
    --github-download-mirror https://ghfast.top \
    --docker-download-mirror docker.m.daocloud.io \
    --apt-mirror https://mirrors.tuna.tsinghua.edu.cn \
    --go-proxy https://goproxy.cn,direct \
    --go-sumdb sum.golang.google.cn \
    --pip-index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    --npm-registry https://registry.npmmirror.com
USAGE
}

log() { hfl_log_info "$@"; }
warn() { hfl_log_warn "$@"; }
die() { hfl_die "$1" "${2:-1}"; }

require_value() {
	if [[ $# -lt 2 || -z "${2:-}" || "${2:0:1}" == "-" ]]; then
		die "${1} requires a value" 2
	fi
}

resolve_worktree_dir() {
	local requested="${1:-}" resolved
	[[ -n "${requested}" ]] || die "--worktree-dir requires a path" 2
	if [[ "${requested}" == /* ]]; then
		resolved="${requested}"
	else
		resolved="${INVOCATION_DIR}/${requested}"
	fi
	[[ -d "${resolved}" ]] \
		|| die "--worktree-dir does not exist: ${requested}" 2
	resolved="$(cd "${resolved}" && pwd -P)" \
		|| die "could not resolve --worktree-dir: ${requested}" 2
	[[ -d "${resolved}/src/backend" && -d "${resolved}/src/frontend" ]] \
		|| die "--worktree-dir must contain src/backend and src/frontend: ${resolved}" 2
	OSS_WORKTREE_DIR="${resolved}"
	WORKTREE_DIR="${resolved}"
	WORKTREE_DIR_EXPLICIT=1
	export WORKTREE_DIR
}

load_repo_env_defaults() {
	hfl_env_select_repo_file "${ROOT}"
	local key
	for key in \
		GITHUB_DOWNLOAD_MIRROR GITHUB_TOKEN DOCKER_DOWNLOAD_MIRROR \
		APT_MIRROR GOPROXY GOSUMDB PIP_INDEX_URL PIP_TRUSTED_HOST \
		NPM_REGISTRY BUILD_SOURCELENS SOURCELENS_GIT_URL \
		DOCKER_PULL_TIMEOUT_SECONDS DOCKER_PULL_RETRIES DEV_OFFLINE \
		HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS \
		DEV_SMOKE_PLAYWRIGHT_VERSION SOURCELENS_GIT_TIMEOUT_SECONDS \
		SOURCELENS_GIT_RETRIES SOURCELENS_GIT_FALLBACK_TIMEOUT_SECONDS \
		KOPIA_ARTIFACT_MODE KOPIA_GIT_URL KOPIA_GIT_REF; do
		hfl_env_load_default "${key}"
	done
	DOCKER_PULL_TIMEOUT="${DOCKER_PULL_TIMEOUT:-${DOCKER_PULL_TIMEOUT_SECONDS:-180}}"
	DOCKER_PULL_RETRIES="${DOCKER_PULL_RETRIES:-2}"
	DEV_OFFLINE="${DEV_OFFLINE:-0}"
	HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS="${HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS:-300}"
}

apply_mirror_env_defaults() {
	MIRROR_GITHUB_DOWNLOAD="${MIRROR_GITHUB_DOWNLOAD:-${GITHUB_DOWNLOAD_MIRROR:-}}"
	MIRROR_GITHUB_TOKEN="${MIRROR_GITHUB_TOKEN:-${GITHUB_TOKEN:-}}"
	MIRROR_DOCKER_DOWNLOAD="${MIRROR_DOCKER_DOWNLOAD:-${DOCKER_DOWNLOAD_MIRROR:-}}"
	MIRROR_APT="${MIRROR_APT:-${APT_MIRROR:-}}"
	OPT_GO_PROXY="${OPT_GO_PROXY:-${GOPROXY:-}}"
	OPT_GO_SUMDB="${OPT_GO_SUMDB:-${GOSUMDB:-}}"
	OPT_PIP_INDEX_URL="${OPT_PIP_INDEX_URL:-${PIP_INDEX_URL:-}}"
	OPT_PIP_TRUSTED_HOST="${OPT_PIP_TRUSTED_HOST:-${PIP_TRUSTED_HOST:-}}"
	OPT_NPM_REGISTRY="${OPT_NPM_REGISTRY:-${NPM_REGISTRY:-}}"
	export GITHUB_DOWNLOAD_MIRROR="${MIRROR_GITHUB_DOWNLOAD}"
	export GITHUB_TOKEN="${MIRROR_GITHUB_TOKEN}"
	export DOCKER_DOWNLOAD_MIRROR="${MIRROR_DOCKER_DOWNLOAD}"
	export APT_MIRROR="${MIRROR_APT}"
	export PIP_INDEX_URL="${OPT_PIP_INDEX_URL}"
	export PIP_TRUSTED_HOST="${OPT_PIP_TRUSTED_HOST}"
	export NPM_REGISTRY="${OPT_NPM_REGISTRY}"
	hfl_docker_export_build_base_images "${MIRROR_DOCKER_DOWNLOAD}"
	[[ -z "${OPT_GO_PROXY}" ]] || export GOPROXY="${OPT_GO_PROXY}"
	[[ -z "${OPT_GO_SUMDB}" ]] || export GOSUMDB="${OPT_GO_SUMDB}"
}

print_config() {
	local sourcelens_version
	apply_mirror_env_defaults
	apply_ubuntu2404_arch_default
	[[ "${SOURCELENS_GIT_REF}" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]] \
		|| die "invalid SourceLens release ref: ${SOURCELENS_GIT_REF} (expected vX.Y.Z)" 2
	sourcelens_version="${BASH_REMATCH[1]}"
	cat <<EOF
command=${CMD:-<none>}
host_platform=$(uname -s)/$(uname -m)
docker_platform=${DOCKER_DEFAULT_PLATFORM:-linux/amd64}
compose_file=${ROOT}/docker-compose.yml
data_dir=${ROOT}/data
source_check=${ROOT}/tools/quality/check-english-source.py
oss_source=${ROOT}
oss_worktree=${OSS_WORKTREE_DIR}
backend_source_mount=${WORKTREE_DIR}/src/backend:/opt/hyperfilelens/backend
frontend_source_mount=${WORKTREE_DIR}/src/frontend:/opt/hyperfilelens/frontend
frontend_modules_volume=frontend-node-modules
website_source=${ROOT}/website
website_artifact=${WEBSITE_OUTPUT}
website_builder_image=${WEBSITE_BUILDER_IMAGE}
website_runtime=static-nginx
with_sourcelens=${WITH_SOURCELENS}
sourcelens_runtime=image-only
sourcelens_ref=${SOURCELENS_GIT_REF}
sourcelens_version=${sourcelens_version}
sourcelens_git_url=${SOURCELENS_GIT_URL:-<default>}
sourcelens_git_timeout=${SOURCELENS_GIT_TIMEOUT_SECONDS}
sourcelens_git_retries=${SOURCELENS_GIT_RETRIES}
sourcelens_git_fallback_timeout=${SOURCELENS_GIT_FALLBACK_TIMEOUT_SECONDS}
sourcelens_upstream_image_prefix=${SOURCELENS_UPSTREAM_IMAGE_PREFIX}
sourcelens_image_registry=${SOURCELENS_IMAGE_REGISTRY:-<local>}
ubuntu2404_arch=${UBUNTU2404_ARCH}
agent_version=${OPT_AGENT_VERSION:-<default>}
kopia_mode=${KOPIA_ARTIFACT_MODE}
kopia_git_url=${KOPIA_GIT_URL}
kopia_ref=${KOPIA_GIT_REF}
kopia_version=${KOPIA_VERSION}
github_download_mirror=${MIRROR_GITHUB_DOWNLOAD:-<official>}
github_token=$(hfl_redact "${MIRROR_GITHUB_TOKEN}")
docker_download_mirror=${MIRROR_DOCKER_DOWNLOAD:-<official>}
apt_mirror=${MIRROR_APT:-<official>}
go_proxy=${GOPROXY:-<official>}
go_sumdb=${GOSUMDB:-<official>}
pip_index_url=${OPT_PIP_INDEX_URL:-<official>}
pip_trusted_host=${OPT_PIP_TRUSTED_HOST:-<unset>}
npm_registry=${OPT_NPM_REGISTRY:-<official>}
extension_sources=${EXTENSION_SOURCES_CSV:-<none>}
public_url=${DEV_PUBLIC_URL:-<preserve>}
admin_public_url=${DEV_ADMIN_PUBLIC_URL:-<preserve>}
docker_pull_timeout=${DOCKER_PULL_TIMEOUT}
docker_pull_retries=${DOCKER_PULL_RETRIES}
offline=${DEV_OFFLINE}
force_pull=${FORCE_PULL}
state_file=${STATE_FILE#${ROOT}/}
log_file=${LOG_FILE:-<none>}
verbose=${VERBOSE}
EOF
}

mirror_args() {
	local args=()
	[[ -n "${MIRROR_GITHUB_DOWNLOAD}" ]] && args+=(--github-download-mirror "${MIRROR_GITHUB_DOWNLOAD}")
	[[ -n "${MIRROR_GITHUB_TOKEN}" ]] && args+=(--github-token "${MIRROR_GITHUB_TOKEN}")
	[[ -n "${MIRROR_DOCKER_DOWNLOAD}" ]] && args+=(--docker-download-mirror "${MIRROR_DOCKER_DOWNLOAD}")
	[[ -n "${MIRROR_APT}" ]] && args+=(--apt-mirror "${MIRROR_APT}")
	((${#args[@]})) && printf '%s\0' "${args[@]}"
}

validate_ubuntu2404_arch() {
	case "${UBUNTU2404_ARCH}" in
	amd64 | arm64 | all) ;;
	*)
		die "invalid --ubuntu2404-arch ${UBUNTU2404_ARCH} (use amd64, arm64, or all)" 2
		;;
	esac
}

apply_ubuntu2404_arch_default() {
	UBUNTU2404_ARCH="${UBUNTU2404_ARCH:-amd64}"
	validate_ubuntu2404_arch
}

version_ge() {
	python3 - "$1" "$2" <<'PY'
import re
import sys

def parts(value):
    return tuple(int(item) for item in re.findall(r"\d+", value))

raise SystemExit(0 if parts(sys.argv[1]) >= parts(sys.argv[2]) else 1)
PY
}

require_dev_build_tools() {
	command -v python3 >/dev/null 2>&1 || die "python3 not found in PATH" 2
	command -v go >/dev/null 2>&1 || die "go not found in PATH (required for Kopia and Agent builds)" 2
}

require_docker() {
	command -v python3 >/dev/null 2>&1 || die "python3 not found in PATH" 2
	command -v docker >/dev/null 2>&1 || die "docker not found in PATH" 2
	docker info >/dev/null 2>&1 || die "docker daemon is not reachable"
	docker compose version >/dev/null 2>&1 \
		|| die "Docker Compose v2.20 or newer is required" 2
	local engine compose
	engine="$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
	compose="$(docker compose version --short 2>/dev/null || true)"
	[[ -n "${engine}" ]] && version_ge "${engine}" 24.0.0 \
		|| die "Docker Engine 24.0 or newer is required (current: ${engine:-unknown})" 2
	[[ -n "${compose}" ]] && version_ge "${compose#v}" 2.20.0 \
		|| die "Docker Compose v2.20 or newer is required (current: ${compose:-unknown})" 2
	COMPOSE=(docker compose)
}

prepare_compose_files() {
	COMPOSE_FILES=(-f docker-compose.yml)
	local compose_overlay ext_token
	# CLI --extension-source only; never read prepare sources from .env.
	compose_overlay="${ROOT}/build/docker-compose.extensions.yml"
	if [[ -n "${EXTENSION_SOURCES_CSV:-}" ]]; then
		ext_token="${HFL_EXTENSION_GIT_TOKEN:-${MIRROR_GITHUB_TOKEN:-${GITHUB_TOKEN:-}}}"
		if [[ "${EXTENSION_COMPOSE_MATERIALIZED}" -eq 0 ]]; then
			local materialize_status=0
			HFL_EXTENSION_GIT_TOKEN="${ext_token}" \
				python3 "${ROOT}/tools/extensions/materialize_extensions.py" \
				--repo-root "${ROOT}" \
				--sources "${EXTENSION_SOURCES_CSV}" \
				--compose-out "${compose_overlay}" 2>&1 \
				| hfl_normalize_native_stream \
				| hfl_log_output_block extensions \
				|| materialize_status="${PIPESTATUS[0]}"
			[[ "${materialize_status}" -eq 0 ]] \
				|| die "failed to materialize --extension-source" "${materialize_status}"
			EXTENSION_COMPOSE_MATERIALIZED=1
		fi
		[[ -f "${compose_overlay}" ]] \
			|| die "extension compose overlay missing after materialize: ${compose_overlay}"
		COMPOSE_FILES+=(-f "${compose_overlay}")
	elif [[ -f "${compose_overlay}" ]]; then
		rm -f "${compose_overlay}"
	fi
	if [[ -n "${OPT_AGENT_VERSION}" && "${AGENT_VERSION_READY}" -eq 1 ]]; then
		[[ -n "${AGENT_COMPOSE_OVERLAY}" && -f "${AGENT_COMPOSE_OVERLAY}" ]] \
			|| die "Agent Compose override was not prepared after publication"
		COMPOSE_FILES+=(-f "${AGENT_COMPOSE_OVERLAY}")
	fi
}

prepare_agent_compose_overlay() {
	[[ -n "${OPT_AGENT_VERSION}" ]] || return 0
	[[ "${AGENT_VERSION_READY}" -eq 1 ]] \
		|| die "Cannot prepare Agent Compose override before successful publication"
	[[ -z "${AGENT_COMPOSE_OVERLAY}" ]] || return 0
	# Create once in the main preparation flow, not in Compose subprocesses.
	AGENT_COMPOSE_OVERLAY="$(mktemp "${TMPDIR:-/tmp}/hfl-agent-compose.XXXXXX")" \
		|| return 1
	cat >"${AGENT_COMPOSE_OVERLAY}" <<EOF
services:
  migration:
    environment:
      AGENT_VERSION: "${OPT_AGENT_VERSION}"
  api:
    environment:
      AGENT_VERSION: "${OPT_AGENT_VERSION}"
  worker:
    environment:
      AGENT_VERSION: "${OPT_AGENT_VERSION}"
  scheduler:
    environment:
      AGENT_VERSION: "${OPT_AGENT_VERSION}"
EOF
}

cleanup_agent_compose_overlay() {
	[[ -z "${AGENT_COMPOSE_OVERLAY}" ]] || rm -f -- "${AGENT_COMPOSE_OVERLAY}"
	AGENT_COMPOSE_OVERLAY=""
}

compose() {
	prepare_compose_files
	(
		cd "${ROOT}"
		local -a command=("${COMPOSE[@]}" --env-file "${ROOT}/.env" "${COMPOSE_FILES[@]}")
		if [[ -n "${HFL_COMPOSE_TIMEOUT_SECONDS:-}" ]]; then
			command=(timeout --foreground --kill-after=10s "${HFL_COMPOSE_TIMEOUT_SECONDS}s" "${command[@]}")
		fi
		"${command[@]}" "$@"
	)
}

# Stream human-facing Docker/Compose output through the same status envelope as
# the Agent installer. Command substitutions continue to use compose() so
# machine-readable values are never prefixed or altered.
compose_logged() {
	local status=0 output_file
	if hfl_native_terminal_available; then
		prepare_compose_files
		(
			cd "${ROOT}"
			local -a command=(env \
				DOCKER_BUILDKIT=1 \
				BUILDKIT_PROGRESS="${BUILDKIT_PROGRESS:-auto}" \
				"${COMPOSE[@]}" --env-file "${ROOT}/.env" \
				"${COMPOSE_FILES[@]}")
			if [[ -n "${HFL_COMPOSE_TIMEOUT_SECONDS:-}" ]]; then
				command=(timeout --foreground --kill-after=10s "${HFL_COMPOSE_TIMEOUT_SECONDS}s" "${command[@]}")
			fi
			hfl_run_native_command "${command[@]}" "$@"
		)
		return $?
	fi
	output_file="$(mktemp "${TMPDIR:-/tmp}/hfl-compose-output.XXXXXX")" \
		|| return 1
	compose "$@" >"${output_file}" 2>&1 || status=$?
	hfl_normalize_native_stream <"${output_file}" | hfl_log_output_block docker
	rm -f -- "${output_file}"
	return "${status}"
}

compose_logged_section() {
	local status=0 output_file
	output_file="$(mktemp "${TMPDIR:-/tmp}/hfl-compose-output.XXXXXX")" \
		|| return 1
	compose "$@" >"${output_file}" 2>&1 || status=$?
	hfl_normalize_native_stream <"${output_file}" | hfl_log_output_section docker
	rm -f -- "${output_file}"
	return "${status}"
}

# Render the migration job's compact event stream. The migration container
# still writes its complete transcript to data/logs/migration.log; the terminal
# receives only stage results and genuinely unstructured Docker/error output.
render_migration_stream() {
	local line marker level message
	while IFS= read -r line || [[ -n "${line}" ]]; do
		[[ -n "${line}" ]] || continue
		if [[ "${line}" == HFL_MIGRATION_EVENT$'\t'* ]]; then
			marker="${line%%$'\t'*}"
			line="${line#*$'\t'}"
			level="${line%%$'\t'*}"
			message="${line#*$'\t'}"
			message="${message#"${message%%[![:space:]]*}"}"
			[[ "${marker}" == HFL_MIGRATION_EVENT ]] || continue
			hfl_log_emit_with_component "${level}" migration "${message}"
			continue
		fi
		case "${line}" in
		Container\ *\ Creating|Container\ *\ Created)
			[[ "${line}" == *Creating ]] && hfl_log_emit_with_component 'OUT ' docker "Migration container created"
			;;
		Network\ *\ Creating|Network\ *\ Created|Volume\ *\ Creating|Volume\ *\ Created)
			;;
		"Operations to perform:"|"Apply all migrations:"*)
			# The complete migration plan is preserved in migration.log. Do not
			# print the long Django heading/list to the terminal: its wrapped
			# continuation lines obscure the following structured events.
			;;
		"Running migrations:")
			hfl_log_emit_with_component INFO migration "Running migrations"
			;;
		'[entrypoint]'*)
			# Compact entrypoint events replace these routine labels.
			;;
		*)
			# Failed/non-blocking Django commands may surface their native records.
			# Keep one HFL envelope and remove the nested timestamp/INFO prefix.
			if [[ "${line}" =~ ^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]+Z\][[:space:]]+(.*)$ ]]; then
				line="${BASH_REMATCH[1]}"
			fi
			case "${line}" in
				'[INFO] '*) line="${line#'[INFO] '}" ;;
				'[INFO ] '*) line="${line#'[INFO ] '}" ;;
			esac
			# Django's management commands indent ordinary summaries for their
			# own console. The HFL envelope already provides the hierarchy, so
			# normalize that presentation padding in the compact stream. The
			# complete, indented transcript remains in migration.log.
			line="${line#"${line%%[![:space:]]*}"}"
			case "${line}" in
				*Django\ Admin:\ auto-registered\ *|*QuotaProvider\ registered\ *|*AuthzProvider\ registered\ *)
					continue
					;;
				'[WARN]'*|'[WARNING]'*)
					hfl_log_emit_with_component WARN migration "${line#*] }"
					;;
				'[ERROR]'*|Traceback*)
					hfl_log_emit_with_component FAIL migration "${line#*] }"
					;;
				*)
					hfl_log_emit_with_component 'OUT ' migration "${line}"
					;;
			esac
			;;
		esac
	done
}

ensure_bridge_network() {
	local network="hyperfilelens-bridge"
	if docker network inspect "${network}" >/dev/null 2>&1; then
		return 0
	fi
	log "Creating shared bridge network ${network}"
	docker network create "${network}" >/dev/null
}

ensure_env_file() {
	local env_file="${ROOT}/.env"
	local example="${ROOT}/.env.example"
	local sync_script="${ROOT}/tools/config/sync_env.py"
	[[ -f "${example}" ]] || die ".env.example not found"
	if [[ -f "${env_file}" ]]; then
		chmod 600 "${env_file}"
		[[ -f "${sync_script}" ]] || die "environment sync script not found"
		python3 "${sync_script}" --env-file "${env_file}" --example "${example}"
		chmod 600 "${env_file}"
		log ".env exists; missing keys synchronized"
	else
		cp "${example}" "${env_file}"
		chmod 600 "${env_file}"
		log "Created .env from .env.example"
	fi
	python3 "${sync_script}" --env-file "${env_file}" --example "${example}" --maintenance-defaults
}

apply_dev_public_urls() {
	[[ -n "${DEV_PUBLIC_URL}" || -n "${DEV_ADMIN_PUBLIC_URL}" ]] || return 0
	local -a args=(--env-file "${ROOT}/.env")
	[[ -z "${DEV_PUBLIC_URL}" ]] || args+=(--public-url "${DEV_PUBLIC_URL}")
	[[ -z "${DEV_ADMIN_PUBLIC_URL}" ]] || args+=(--admin-public-url "${DEV_ADMIN_PUBLIC_URL}")
	python3 "${ROOT}/deploy/installer/apply-runtime-config.py" "${args[@]}"
	log "Source deployment public origins synchronized"
}

ensure_tls_certs() {
	local cert="${ROOT}/deploy/nginx/certs/tls.crt"
	local key="${ROOT}/deploy/nginx/certs/tls.key"
	[[ -s "${cert}" && -s "${key}" ]] \
		|| die "repository-pinned TLS certificate and key are required under deploy/nginx/certs"
	command -v openssl >/dev/null 2>&1 || die "openssl required to validate dev TLS certificates"
	local cert_pub key_pub
	cert_pub="$(openssl x509 -in "${cert}" -pubkey -noout 2>/dev/null | sha256sum | cut -d' ' -f1)"
	key_pub="$(openssl pkey -in "${key}" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)"
	[[ -n "${cert_pub}" && "${cert_pub}" == "${key_pub}" ]] \
		|| die "repository-pinned TLS certificate and key do not match"
	chmod 644 "${cert}"
	chmod 600 "${key}"
	log "Repository-pinned TLS certificates validated"
}

read_project_version() {
	python3 - "${ROOT}/pyproject.toml" <<'PY'
import pathlib
import re
import sys

text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
project = re.search(r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)", text)
version = re.search(r'(?m)^\s*version\s*=\s*["\']([^"\']+)["\']', project.group(1)) if project else None
if version is None:
    raise SystemExit("pyproject.toml has no static project version")
print(version.group(1))
PY
}

sync_dev_product_version() {
	local version
	version="$(read_project_version)"
	python3 - "${ROOT}/.env" "${version}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
version = sys.argv[2]
text = path.read_text(encoding="utf-8")
pattern = r"^(HFL_PRODUCT_VERSION=).*$"
if re.search(pattern, text, flags=re.M):
    text = re.sub(pattern, lambda match: f"{match.group(1)}{version}", text, count=1, flags=re.M)
else:
    text = text.rstrip() + f"\nHFL_PRODUCT_VERSION={version}\n"
path.write_text(text, encoding="utf-8")
PY
}

ensure_data_dirs() {
	local language_root
	language_root="${ROOT}/data/lang-packs/versions/$(read_project_version)"
	mkdir -p "${ROOT}/data/postgresql" "${ROOT}/data/redis"
	# Nested bind under src/backend:/opt/hyperfilelens/backend needs a host mountpoint or
	# Docker records the volume but the path stays invisible in the container.
	install -d -m 0755 "${ROOT}/src/backend/lang-packs"
	install -d -m 0755 \
		"${ROOT}/data/logs" \
		"${language_root}" \
		"${ROOT}/data/media/agent-releases" \
		"${ROOT}/data/media/enroll-bootstrap" \
		"${ROOT}/data/media/gateway-bootstrap" \
		"${ROOT}/data/media/snapshot-downloads" \
		"${ROOT}/data/staticfiles"
	chmod 0755 \
		"${ROOT}/data/lang-packs" \
		"${ROOT}/data/lang-packs/versions" \
		"${language_root}" \
		"${ROOT}/data/media" \
		"${ROOT}/data/media/agent-releases" \
		"${ROOT}/data/media/enroll-bootstrap" \
		"${ROOT}/data/media/gateway-bootstrap" \
		"${ROOT}/data/media/snapshot-downloads" \
		"${ROOT}/data/staticfiles"
	local manifest="${language_root}/installed.json"
	local legacy_empty_manifest=0
	if [[ -f "${manifest}" ]] \
		&& [[ "$(tr -d '[:space:]' <"${manifest}")" == '{"packs":[]}' ]]; then
		legacy_empty_manifest=1
	fi
	if [[ ! -f "${manifest}" || "${legacy_empty_manifest}" -eq 1 ]]; then
		local temporary="${manifest}.tmp.$$"
		printf '{"schema":1,"app_version":"%s","packs":[]}\n' \
			"$(read_project_version)" >"${temporary}"
		chmod 0644 "${temporary}"
		mv -f "${temporary}" "${manifest}"
		log "Initialized empty runtime language-pack manifest schema"
	fi
}

validate_network_policy() {
	[[ "${DEV_OFFLINE}" =~ ^[01]$ ]] || die "DEV_OFFLINE must be 0 or 1" 2
	hfl_docker_validate_pull_settings "${DOCKER_PULL_TIMEOUT}" "${DOCKER_PULL_RETRIES}" \
		|| die "Docker pull timeout/retries must be positive integers and timeout must be installed" 2
}

ensure_runtime_images() {
	local image
	validate_network_policy
	for image in nginx:stable-alpine postgres:17 redis:alpine; do
		log "Resolving runtime image ${image} (offline=${DEV_OFFLINE}, force_pull=${FORCE_PULL})"
		if ! hfl_docker_ensure_image "${image}" "${MIRROR_DOCKER_DOWNLOAD}" \
			"${FORCE_PULL}" "${DEV_OFFLINE}" "linux/amd64" \
			"${DOCKER_PULL_TIMEOUT}" "${DOCKER_PULL_RETRIES}"; then
			die "unable to prepare ${image}: ${HFL_DOCKER_LAST_ERROR}"
		fi
		log "Runtime image ${image} ready (source=${HFL_DOCKER_IMAGE_SOURCE})"
	done
}

verify_amd64_runtime() {
	log "Verifying linux/amd64 container execution"
	docker run --rm --pull=never --platform linux/amd64 nginx:stable-alpine /bin/true \
		>/dev/null 2>&1 \
		|| die "linux/amd64 containers cannot run; enable amd64 emulation in Docker Desktop or Colima" 2
}

cache_fingerprint() {
	local args=(fingerprint --root "${ROOT}") item
	while [[ $# -gt 0 && "$1" != "--" ]]; do
		args+=(--path "$1")
		shift
	done
	[[ $# -eq 0 ]] || shift
	for item in "$@"; do
		args+=(--value "${item}")
	done
	python3 "${ROOT}/tools/dev/cache_state.py" "${args[@]}"
}

cache_matches() {
	python3 "${ROOT}/tools/dev/cache_state.py" check \
		--state "${STATE_FILE}" --key "$1" --fingerprint "$2"
}

cache_update() {
	python3 "${ROOT}/tools/dev/cache_state.py" update \
		--state "${STATE_FILE}" --key "$1" --fingerprint "$2"
}

prepare_website_static() {
	local force=$1 fingerprint app_url website_ga_measurement_id
	WEBSITE_ARTIFACT_REBUILT=0
	fingerprint="$(cache_fingerprint website -- "npm=${OPT_NPM_REGISTRY}" \
		"platform=linux/amd64" "base=${HFL_WEBSITE_BASE_IMAGE}")"
	if [[ "${force}" -eq 1 ]] || [[ ! -f "${WEBSITE_OUTPUT}/public/index.html" ]] \
		|| ! cache_matches website-static "${fingerprint}"; then
		[[ "${DEV_OFFLINE}" -eq 0 ]] \
			|| die "Website static artifact is missing or stale in offline mode"
		log "Resolving Website build image ${WEBSITE_BASE_IMAGE}"
		if ! hfl_docker_ensure_image "${WEBSITE_BASE_IMAGE}" "${MIRROR_DOCKER_DOWNLOAD}" \
			"${FORCE_PULL}" "${DEV_OFFLINE}" "linux/amd64" \
			"${DOCKER_PULL_TIMEOUT}" "${DOCKER_PULL_RETRIES}"; then
			die "unable to prepare ${WEBSITE_BASE_IMAGE}: ${HFL_DOCKER_LAST_ERROR}"
		fi
		log "Building standalone Website static artifact"
		local -a args=(
			--output "${WEBSITE_OUTPUT}"
			--image-tag "${WEBSITE_BUILDER_IMAGE}"
			--platform linux/amd64
			--base-image "${HFL_WEBSITE_BASE_IMAGE}"
		)
		[[ -z "${OPT_NPM_REGISTRY}" ]] || args+=(--npm-registry "${OPT_NPM_REGISTRY}")
		[[ "${force}" -eq 0 ]] || args+=(--no-cache)
		[[ "${FORCE_PULL}" -eq 0 ]] || args+=(--pull)
		hfl_run_native_command "${ROOT}/website/build.sh" "${args[@]}"
		WEBSITE_ARTIFACT_REBUILT=1
		cache_update website-static "${fingerprint}"
	else
		log "Website static fingerprint unchanged; reusing build/website"
	fi

	app_url="$(read_env_value FRONTEND_URL)"
	website_ga_measurement_id="$(read_env_value HFL_WEBSITE_GA_MEASUREMENT_ID)"
	HFL_WEBSITE_CONFIG_OUTPUT="${WEBSITE_OUTPUT}/public/website-runtime-config.js" \
		HFL_WEBSITE_APP_URL="${app_url}" \
		HFL_WEBSITE_GA_MEASUREMENT_ID="${website_ga_measurement_id}" \
		sh "${WEBSITE_OUTPUT}/runtime-config.sh"
}

refresh_website_web_mount() {
	[[ "${WEBSITE_ARTIFACT_REBUILT}" -eq 1 ]] || return 0
	log "Website artifact directory replaced; recreating Web to refresh its bind mount"
	compose_logged up -d --no-deps --no-build --pull never --force-recreate web
}

# Retain the raw backend build transcript, but use the dev log envelope to
# surface just the bundled CLI milestones or a short diagnostic on failure.
report_backend_image_build() {
	local output_file=$1 status=$2 line
	if [[ -n "${HFL_LOG_FILE:-}" ]]; then
		hfl_normalize_native_stream <"${output_file}" | hfl_log_timestamp_stream "${HFL_LOG_FILE}"
	fi
	while IFS= read -r line; do
		hfl_log_emit_with_component INFO hflctl "${line}"
	done < <(sed -nE 's/^(#[0-9]+ [0-9.]+ )?\[hflctl\] (.*)$/\2/p' "${output_file}")
	if [[ "${status}" -eq 0 ]]; then
		hfl_log_ok "Backend development image is ready"
	else
		hfl_log_fail "Backend development image build failed (exit ${status})"
		tail -n 16 "${output_file}" | hfl_normalize_native_stream | hfl_log_output_section docker
		if [[ -n "${HFL_LOG_FILE:-}" ]]; then
			hfl_log_info "Full build output: ${HFL_LOG_FILE}"
		fi
	fi
}

# Keep Compose as the default; retry only its explicit host-network consent error.
build_dev_image() (
	local output_file status=0 log_start=1 bake_file="" compact=0
	output_file="$(mktemp "${TMPDIR:-/tmp}/hfl-dev-build.XXXXXX")" || return 1
	trap 'rm -f -- "${output_file}"; [[ -z "${bake_file}" ]] || rm -f -- "${bake_file}"' EXIT
	if [[ "${*: -1}" == worker && "${VERBOSE}" != 1 ]]; then
		compact=1
		compose --progress=plain build "$@" >"${output_file}" 2>&1 || status=$?
		if [[ "${status}" -eq 0 ]]; then
			report_backend_image_build "${output_file}" "${status}"
			return 0
		fi
	else
		if [[ -f "${HFL_LOG_FILE:-}" ]]; then
			log_start=$(( $(wc -c <"${HFL_LOG_FILE}") + 1 ))
		fi
		if compose_logged build "$@" 2>&1 | tee "${output_file}"; then
			return 0
		else
			status="${PIPESTATUS[0]}"
		fi
		# Native PTY output goes directly to the console/session log, not stdout.
		if [[ -f "${HFL_LOG_FILE:-}" ]]; then
			tail -c "+${log_start}" "${HFL_LOG_FILE}" >>"${output_file}"
		fi
	fi
	if [[ "${status}" -ne 1 ]] \
		|| ! grep -Fq 'additional privileges requested: pass "--allow=network.host" to grant requested privileges' "${output_file}" \
		|| ! docker compose build --help | grep -q -- '--print'; then
		if [[ "${compact}" -eq 1 ]]; then
			report_backend_image_build "${output_file}" "${status}"
		fi
		[[ "${status}" -ne 0 ]] && return "${status}"
		return 1
	fi
	if [[ "${compact}" -eq 1 && -n "${HFL_LOG_FILE:-}" ]]; then
		hfl_normalize_native_stream <"${output_file}" | hfl_log_timestamp_stream "${HFL_LOG_FILE}"
	fi
	log "Retrying development image build with explicit network.host consent"
	bake_file="$(mktemp "${TMPDIR:-/tmp}/hfl-dev-bake.XXXXXX")" || return 1
	# Keep build arguments off terminal stdin and remove them after the build.
	prepare_compose_files >&2 || return $?
	compose --progress=plain build --print "$@" >"${bake_file}" || return $?
	local -a command=(docker buildx bake --allow=network.host --file "${bake_file}" --progress=plain)
	if [[ -n "${HFL_COMPOSE_TIMEOUT_SECONDS:-}" ]]; then
		command=(timeout --foreground --kill-after=10s "${HFL_COMPOSE_TIMEOUT_SECONDS}s" "${command[@]}")
	fi
	if [[ "${compact}" -eq 1 ]]; then
		status=0
		"${command[@]}" >"${output_file}" 2>&1 || status=$?
		report_backend_image_build "${output_file}" "${status}"
		return "${status}"
	fi
	hfl_run_native_command "${command[@]}"
)

build_dev_images() {
	local force=$1 backend_fingerprint frontend_fingerprint
	backend_fingerprint="$(cache_fingerprint \
		.dockerignore deploy/docker/backend.Dockerfile deploy/docker/backend-entrypoint.sh \
		deploy/docker/dev-process-supervisor.py deploy/bootstrap \
		integrations/codex-plugin/package integrations/codex-plugin/scripts \
		pyproject.toml uv.lock build/kopia/KOPIA_INFO.json build/kopia/dist/linux/amd64/kopia -- \
		"apt=${MIRROR_APT}" "pip=${OPT_PIP_INDEX_URL}" \
		"pip_host=${OPT_PIP_TRUSTED_HOST}" "kopia=${KOPIA_GIT_REF}" \
		"kopia_mode=${KOPIA_ARTIFACT_MODE}" "base=${HFL_BACKEND_BASE_IMAGE}")"
	frontend_fingerprint="$(cache_fingerprint \
		.dockerignore deploy/docker/frontend.Dockerfile deploy/docker/frontend-dev-entrypoint.sh \
		deploy/nginx/development-web.conf \
		src/frontend/package.json \
		src/frontend/package-lock.json -- "npm=${OPT_NPM_REGISTRY}" \
		"node_base=${HFL_FRONTEND_NODE_BASE_IMAGE}" \
		"nginx_base=${HFL_FRONTEND_NGINX_BASE_IMAGE}")"

	if [[ "${force}" -eq 1 ]] || ! docker image inspect hyperfilelens-backend:dev >/dev/null 2>&1 \
		|| ! cache_matches backend-image "${backend_fingerprint}"; then
		[[ "${DEV_OFFLINE}" -eq 0 ]] \
			|| die "backend development image is missing or stale in offline mode"
		log "Building backend development dependency image"
		if [[ "${force}" -eq 1 ]]; then
			build_dev_image --no-cache worker
		else
			build_dev_image worker
		fi
		cache_update backend-image "${backend_fingerprint}"
	else
		log "Backend development image fingerprint unchanged; reusing local image"
	fi

	if [[ "${force}" -eq 1 ]] || ! docker image inspect hyperfilelens-frontend:dev >/dev/null 2>&1 \
		|| ! cache_matches frontend-image "${frontend_fingerprint}"; then
		[[ "${DEV_OFFLINE}" -eq 0 ]] \
			|| die "frontend development image is missing or stale in offline mode"
		log "Building frontend development dependency image"
		if [[ "${force}" -eq 1 ]]; then
			build_dev_image --no-cache web
		else
			build_dev_image web
		fi
		cache_update frontend-image "${frontend_fingerprint}"
	else
		log "Frontend development image fingerprint unchanged; reusing local image"
	fi
}

prepare_dev_language_packs() {
	local force=$1 fingerprint version
	fingerprint="$(cache_fingerprint \
		language-packs src/backend src/frontend/src/locales \
		src/frontend/package.json src/frontend/package-lock.json -- \
		"npm=${OPT_NPM_REGISTRY}" \
		"node_base=${HFL_FRONTEND_NODE_BASE_IMAGE}")"
	if [[ "${force}" -eq 1 ]] \
		|| ! docker image inspect "${LANGUAGE_PACK_BUILDER_IMAGE}" >/dev/null 2>&1 \
		|| ! cache_matches language-pack-builder "${fingerprint}"; then
		[[ "${DEV_OFFLINE}" -eq 0 ]] \
			|| die "language-pack builder is missing or stale in offline mode"
		local -a build_args=(
			--network host
			--file "${ROOT}/language-packs/tooling/Dockerfile"
			--tag "${LANGUAGE_PACK_BUILDER_IMAGE}"
			--build-arg "NODE_BASE_IMAGE=${HFL_FRONTEND_NODE_BASE_IMAGE}"
			--build-arg "NPM_REGISTRY=${OPT_NPM_REGISTRY}"
		)
		[[ "${force}" -eq 0 ]] || build_args+=(--no-cache)
		build_args+=("${ROOT}")
		log "Building language-pack toolchain"
		hfl_run_native_command docker build "${build_args[@]}"
		cache_update language-pack-builder "${fingerprint}"
	fi

	version="$(read_project_version)"
	(
		source "${ROOT}/deploy/installer/install.sh"
		# The installer is sourced only for its language-pack lifecycle helpers.
		# It also defines its own short log()/step()/ok() functions, which would
		# otherwise leak unstructured installer output into the dev session. Keep
		# the shared dev envelope for this nested operation.
		log() { hfl_log_info "$@"; }
		step() { hfl_log_step "$@"; }
		ok() { hfl_log_ok "$@"; }
		skip() { hfl_log_skip "$@"; }
		warn() { hfl_log_warn "$@"; }
		debug() { hfl_log_debug "$@"; }
		die() { hfl_die "$@"; }
		ROOT="${ROOT}"
		HFL_BUNDLED_LANGUAGE_PACKS_DIR="${LANGUAGE_PACK_BUILD_OUTPUT}/dist"
		acquire_installation_lock
		mkdir -p "${LANGUAGE_PACK_BUILD_OUTPUT}"
		log "Building development language packs for application ${version}"
		local run_status=0
		docker run --rm --platform linux/amd64 \
			--user "$(id -u):$(id -g)" \
			--mount "type=bind,src=${ROOT}/language-packs,dst=/workspace/language-packs,readonly" \
			--mount "type=bind,src=${ROOT}/src/backend,dst=/workspace/src/backend,readonly" \
			--mount "type=bind,src=${ROOT}/src/frontend/src/locales,dst=/workspace/src/frontend/src/locales,readonly" \
			--mount "type=bind,src=${LANGUAGE_PACK_BUILD_OUTPUT},dst=/workspace/build/language-packs" \
			"${LANGUAGE_PACK_BUILDER_IMAGE}" --version "${version}" 2>&1 \
			| hfl_normalize_native_stream \
			| sed -E 's/^\[language-packs\] //' \
			| hfl_log_output_block language-packs \
			|| run_status="${PIPESTATUS[0]}"
		[[ "${run_status}" -eq 0 ]] || die "development language-pack build failed" "${run_status}"
		sync_bundled_language_packs
	)
}

prepare_kopia_artifacts() {
	local force=$1
	local args=(
		--kopia-mode "${KOPIA_ARTIFACT_MODE}"
		--kopia-git-url "${KOPIA_GIT_URL}"
		--kopia-ref "${KOPIA_GIT_REF}"
	)
	[[ "${force}" -eq 1 ]] && args+=(--force)
	[[ "${DEV_OFFLINE}" -eq 0 ]] || args+=(--offline)
	if [[ -n "${MIRROR_GITHUB_DOWNLOAD}" ]]; then
		args+=(--github-download-mirror "${MIRROR_GITHUB_DOWNLOAD}")
	fi
	[[ -z "${MIRROR_GITHUB_TOKEN}" ]] || args+=(--github-token "${MIRROR_GITHUB_TOKEN}")
	log "Preparing unified Kopia artifacts (mode=${KOPIA_ARTIFACT_MODE}, force=${force})"
	"${ROOT}/tools/kopia/prepare.sh" "${args[@]}"
}

# Remove artifacts left by older multilingual development builds.
strip_bundled_lang_packs() {
	local frontend=$1
	local removed=0
	local path
	for path in \
		"${frontend}/public/locales/installed.json" \
		"${frontend}/dist/locales/installed.json"; do
		if [[ -f "${path}" ]]; then
			rm -f "${path}"
			removed=1
		fi
	done
	shopt -s nullglob
	local -a message_bundles=(
		"${frontend}/public/locales/"*.messages.js
		"${frontend}/dist/locales/"*.messages.js
	)
	shopt -u nullglob
	if ((${#message_bundles[@]})); then
		rm -f "${message_bundles[@]}"
		removed=1
	fi
	if [[ "${removed}" -eq 1 ]]; then
		log "Removed generated language pack files from frontend public/dist"
	fi
}

prepare_sourcelens_dev() {
	local force=$1
	[[ "${WITH_SOURCELENS}" -eq 1 ]] || return 0
	local mode
	mode="$(read_env_value_or SOURCELENS_MODE bundled "${ROOT}/.env" | tr 'A-Z' 'a-z')"
	case "${mode}" in
	bundled | external) ;;
	*) die "invalid SOURCELENS_MODE=${mode} (use bundled or external)" ;;
	esac
	local args
	if [[ "${mode}" == "bundled" ]]; then
		args=(up)
	else
		args=(gateway)
	fi
	[[ "${force}" -eq 1 ]] && args+=(--force-build)
	[[ "${FORCE_PULL}" -eq 1 ]] && args+=(--pull)
	[[ "${DEV_OFFLINE}" -eq 1 ]] && args+=(--offline)
	args+=(--pull-timeout "${DOCKER_PULL_TIMEOUT}" --pull-retries "${DOCKER_PULL_RETRIES}")
	[[ -n "${SOURCELENS_GIT_REF}" ]] && args+=(--sourcelens-ref "${SOURCELENS_GIT_REF}")
	[[ -n "${SOURCELENS_GIT_URL}" ]] && args+=(--sourcelens-git-url "${SOURCELENS_GIT_URL}")
	[[ -n "${MIRROR_GITHUB_DOWNLOAD}" ]] && args+=(--github-download-mirror "${MIRROR_GITHUB_DOWNLOAD}")
	export DEV_OFFLINE="${DEV_OFFLINE}"
	export DOCKER_PULL_TIMEOUT_SECONDS="${DOCKER_PULL_TIMEOUT}"
	export DOCKER_PULL_RETRIES
	export SOURCELENS_GIT_TIMEOUT_SECONDS SOURCELENS_GIT_RETRIES SOURCELENS_GIT_FALLBACK_TIMEOUT_SECONDS
	export SOURCELENS_CONSOLE_BIND_ADDRESS SOURCELENS_CONSOLE_PORT SOURCELENS_NGINX_HTTPS_PORT
	SOURCELENS_CONSOLE_BIND_ADDRESS="$(read_env_value_or SOURCELENS_CONSOLE_BIND_ADDRESS 0.0.0.0 "${ROOT}/.env")"
	SOURCELENS_CONSOLE_PORT="$(read_env_value_or SOURCELENS_CONSOLE_PORT 11445 "${ROOT}/.env")"
	SOURCELENS_NGINX_HTTPS_PORT="${SOURCELENS_CONSOLE_PORT}"
	log "Preparing SourceLens ${mode} integration (force_build=${force})"
	HFL_PARENT_SESSION=1 "${ROOT}/dev/sourcelens.sh" "${args[@]}"
}

stop_sourcelens_dev() {
	[[ "${WITH_SOURCELENS}" -eq 1 ]] || return 0
	[[ "${HFL_ONLY_DOWN}" -eq 1 ]] && return 0
	[[ "$(read_env_value_or SOURCELENS_MODE bundled "${ROOT}/.env" | tr 'A-Z' 'a-z')" == "bundled" ]] || return 0
	if [[ -x "${ROOT}/dev/sourcelens.sh" ]]; then
		log "Stopping SourceLens dev stack"
		"${ROOT}/dev/sourcelens.sh" down || true
	fi
}

render_sl_queue_setup_stream() {
	local line component level
	while IFS= read -r line || [[ -n "${line}" ]]; do
		[[ -n "${line}" ]] || continue
		component=sourcelens
		level='OUT '
		case "${line}" in
		'[queue-config] '*)
			component=queue-config
			line="${line#'[queue-config] '}"
			;;
		'[queue-monitor] '*)
			component=queue-monitor
			line="${line#'[queue-monitor] '}"
			;;
		esac
		case "${line}" in
		'SL defaults and worker subscriptions are consistent'|'bundled monitoring configuration reconciled')
			level=' OK '
			;;
		'ERROR: '*) level=FAIL; line="${line#'ERROR: '}" ;;
		'WARNING: '*) level=WARN; line="${line#'WARNING: '}" ;;
		'external SourceLens skipped') level=SKIP ;;
		esac
		hfl_log_emit_with_component "${level}" "${component}" "${line}"
	done
}

configure_sl_queue_monitor_dev() {
	[[ "${WITH_SOURCELENS}" -eq 1 ]] || return 0
	local helper="${ROOT}/deploy/installer/configure-sl-queue-monitor.py"
	if [[ ! -f "${helper}" ]]; then
		warn "Bundled queue-monitor helper is unavailable; core services are unaffected"
		return 0
	fi
	# SourceLens is running and the shared network exists at this stage. Publish
	# the hot config before HFL startup; existing API mounts also see it directly.
	python3 "${helper}" --root "${ROOT}" --dev 2>&1 \
		| hfl_normalize_native_stream | render_sl_queue_setup_stream \
		|| warn "Bundled queue-monitor setup failed; core services are unaffected"
	return 0
}

verify_sl_queue_config_dev() {
	[[ "${WITH_SOURCELENS}" -eq 1 ]] || return 0
	python3 "${ROOT}/deploy/installer/configure-sl-queue-monitor.py" \
		--root "${ROOT}" --dev --verify-queues --timeout 60 2>&1 \
		| hfl_normalize_native_stream | render_sl_queue_setup_stream \
		|| die "SourceLens default queue is not verified against worker subscriptions"
}

agent_test_artifacts_present() {
	local releases="${ROOT}/data/media/agent-releases/${OPT_AGENT_VERSION}"
	local item goos goarch ext flavor
	# The matrix is whitespace-separated, regardless of caller shell settings.
	local IFS=$' \t\n'
	[[ -f "${releases}/RELEASE_MANIFEST.json" ]] || return 1
	for item in ${AGENT_MATRIX:-linux:amd64 linux:arm64 darwin:amd64 darwin:arm64 windows:amd64}; do
		IFS=: read -r goos goarch <<<"${item}"
		ext=tar.gz
		[[ "${goos}" != "windows" ]] || ext=zip
		[[ -s "${releases}/hfl-agent-${OPT_AGENT_VERSION}-${goos}-${goarch}.${ext}" ]] \
			|| return 1
		if [[ "${goos}" == "linux" \
			&& ( "${UBUNTU2404_ARCH}" == "all" || "${UBUNTU2404_ARCH}" == "${goarch}" ) ]]; then
			for flavor in ubuntu2004 ubuntu2204 ubuntu2404; do
				[[ -s "${releases}/hfl-agent-${OPT_AGENT_VERSION}-linux-${goarch}-${flavor}.tar.gz" ]] \
					|| return 1
			done
		fi
	done
}

agent_publish_cache_present() {
	if [[ -n "${OPT_AGENT_VERSION}" ]]; then
		agent_test_artifacts_present
	else
		find "${ROOT}/data/media/agent-releases" -type f \
			\( -name '*.tar.gz' -o -name '*.zip' \) -print -quit 2>/dev/null | grep -q .
	fi
}

publish_agent() {
	local force=$1
	local fingerprint cache_key=agent-publish
	local -a version_inputs=()
	if [[ -n "${OPT_AGENT_VERSION}" ]]; then
		cache_key="agent-publish-version-${OPT_AGENT_VERSION}"
		version_inputs+=("agent_version=${OPT_AGENT_VERSION}" \
			"agent_matrix=${AGENT_MATRIX:-linux:amd64 linux:arm64 darwin:amd64 darwin:arm64 windows:amd64}")
	fi
	fingerprint="$(cache_fingerprint src/agent tools/agent tools/kopia deploy/bootstrap \
		tools/lib/version.sh tools/lib/logging.sh -- \
		"arch=${UBUNTU2404_ARCH}" "kopia=${KOPIA_GIT_REF}" "kopia_mode=${KOPIA_ARTIFACT_MODE}" \
		"commit=$(git -C "${ROOT}" rev-parse HEAD)" \
		"github_mirror=${MIRROR_GITHUB_DOWNLOAD}" \
		"docker_mirror=${MIRROR_DOCKER_DOWNLOAD}" "apt=${MIRROR_APT}" \
		"goproxy=${OPT_GO_PROXY}" "gosumdb=${OPT_GO_SUMDB}" "${version_inputs[@]}")"
	if [[ "${force}" -eq 0 ]] \
		&& cache_matches "${cache_key}" "${fingerprint}" \
		&& agent_publish_cache_present; then
		log "Agent publish fingerprint unchanged; reusing published packages"
		AGENT_VERSION_READY=1
		return 0
	fi
	if [[ "${DEV_OFFLINE}" -eq 1 ]]; then
		die "Agent packages are missing or stale and offline mode forbids rebuilding network dependencies"
	fi
	if [[ "${force}" -eq 1 ]]; then
		log "Cleaning Agent build output"
		"${ROOT}/src/agent/scripts/build.sh" --clean
	fi
	local args=(--bundle all --ubuntu2404-arch "${UBUNTU2404_ARCH}")
	[[ -z "${OPT_AGENT_VERSION}" ]] || args+=(--version "${OPT_AGENT_VERSION}")
	args+=(--kopia-mode "${KOPIA_ARTIFACT_MODE}")
	args+=(--kopia-git-url "${KOPIA_GIT_URL}")
	args+=(--kopia-ref "${KOPIA_GIT_REF}")
	[[ "${force}" -eq 1 ]] && args+=(--force-fetch)
	local mirror
	while IFS= read -r -d '' mirror; do
		args+=("${mirror}")
	done < <(mirror_args || true)
	[[ -n "${OPT_GO_PROXY}" ]] && args+=(--go-proxy "${OPT_GO_PROXY}")
	[[ -n "${OPT_GO_SUMDB}" ]] && args+=(--go-sumdb "${OPT_GO_SUMDB}")
	log "Publishing Agent packages (bundle=all, ubuntu2404-arch=${UBUNTU2404_ARCH}, force_fetch=${force})"
	HFL_PARENT_SESSION=1 "${ROOT}/tools/agent/publish.sh" "${args[@]}" || return $?
	if [[ -n "${OPT_AGENT_VERSION}" ]]; then
		agent_test_artifacts_present \
			|| die "Agent publication is incomplete for requested version ${OPT_AGENT_VERSION}"
	fi
	cache_update "${cache_key}" "${fingerprint}" || return $?
	AGENT_VERSION_READY=1
}

prepare_dev() {
	local force=$1
	apply_mirror_env_defaults
	apply_ubuntu2404_arch_default
	log "Checking the English source boundary"
	local check_output check_status
	check_output="$(mktemp "${TMPDIR:-/tmp}/hfl-english-source-check.XXXXXX")"
	if python3 "${ROOT}/tools/quality/check-english-source.py" >"${check_output}" 2>&1; then
		check_status=0
	else
		check_status=$?
	fi
	if [[ "${check_status}" -ne 0 ]]; then
		hfl_log_output_block quality <"${check_output}"
		rm -f -- "${check_output}"
		die "English source boundary check failed" "${check_status}"
	fi
	rm -f -- "${check_output}"
	hfl_log_ok "English source boundary check passed"
	require_docker
	ensure_env_file
	sync_dev_product_version
	ensure_tls_certs
	ensure_data_dirs
	prepare_kopia_artifacts "${force}"
	strip_bundled_lang_packs "${ROOT}/src/frontend"
	publish_agent "${force}"
	prepare_agent_compose_overlay
	prepare_website_static "${force}"
	build_dev_images "${force}"
	prepare_dev_language_packs "${force}"
}

read_env_value() {
	local key=$1
	local env_file="${2:-${ROOT}/.env}"
	[[ -f "${env_file}" ]] || return 0
	grep -E "^${key}=" "${env_file}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d ' "'
}

read_env_value_or() {
	local key=$1
	local default=$2
	local env_file="${3:-${ROOT}/.env}"
	local val
	val="$(read_env_value "${key}" "${env_file}")"
	if [[ -n "${val}" ]]; then
		printf '%s' "${val}"
	else
		printf '%s' "${default}"
	fi
}

extension_revision() {
	local source=${1:-} ref location branch commit
	if [[ "${source}" == git@* ]]; then
		case "${source}" in
		*@*@*) ref="${source##*@}" ;;
		esac
		printf '%s' "${ref:-default}"
		return 0
	fi
	if [[ "${source}" == http://* || "${source}" == https://* ]]; then
		if [[ "${source}" == *@* ]]; then
			ref="${source##*@}"
		else
			ref="default"
		fi
		printf '%s' "${ref}"
		return 0
	fi

	location="${source}"
	if [[ -d "${location}" ]]; then
		branch="$(git -C "${location}" branch --show-current 2>/dev/null || true)"
		commit="$(git -C "${location}" rev-parse --short=12 HEAD 2>/dev/null || true)"
		if [[ -n "${commit}" ]]; then
			printf '%s' "${branch:-detached} (${commit})"
		else
			printf '%s' "unversioned"
		fi
	else
		printf '%s' "unknown"
	fi
}

print_dev_target() {
	local edition="Community" branch commit worktree_revision source ext_id source_name
	local command="${CMD:-unknown}" sourcelens_mode sourcelens_ref
	local host_platform runtime_platform
	[[ ${#EXTENSION_SOURCES[@]} -eq 0 ]] || edition="Enterprise"
	branch="$(git -C "${ROOT}" branch --show-current 2>/dev/null || true)"
	commit="$(git -C "${ROOT}" rev-parse --short=12 HEAD 2>/dev/null || true)"
	worktree_revision="$(extension_revision "${OSS_WORKTREE_DIR}")"
	if [[ "${command}" == "restart" && "${restart_force:-0}" == "1" ]]; then
		command="restart --force"
	fi
	host_platform="$(uname -s | tr '[:upper:]' '[:lower:]')/$(uname -m)"
	runtime_platform="${DOCKER_DEFAULT_PLATFORM:-linux/amd64}"
	target_value() {
		printf '  %-20s %s\n' "$1" "${2:-}"
	}
	printf '\n'
	target_value "Command" "${command}"
	target_value "Edition" "${edition}"
	if [[ "${OSS_WORKTREE_DIR}" == "${ROOT}" ]]; then
		target_value "Repository" "${ROOT}"
	else
		target_value "Repository" "${ROOT}"
		target_value "Worktree" "${OSS_WORKTREE_DIR}"
	fi
	if [[ "${OSS_WORKTREE_DIR}" == "${ROOT}" ]]; then
		target_value "Revision" "${branch:-detached} (${commit:-unknown})"
	else
		target_value "Revision" "${worktree_revision}"
	fi
	target_value "Backend mount" \
		"${WORKTREE_DIR}/src/backend -> /opt/hyperfilelens/backend"
	target_value "Frontend mount" \
		"${WORKTREE_DIR}/src/frontend -> /opt/hyperfilelens/frontend"
	if [[ ${#EXTENSION_SOURCES[@]} -eq 0 ]]; then
		target_value "Extensions" "none"
	else
		ext_id=""
		for source in "${EXTENSION_SOURCES[@]}"; do
			if [[ -f "${source}/extension.toml" ]]; then
				ext_id="$(sed -n 's/^[[:space:]]*id[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "${source}/extension.toml" | head -1)"
			fi
			if [[ -z "${ext_id}" ]]; then
				source_name="${source##*/}"
				ext_id="${source_name%%@*}"
				ext_id="${ext_id#hyperfilelens-}"
			fi
			target_value "Extensions" "${ext_id}"
			target_value "Extension source" "${source}"
			target_value "Extension revision" "$(extension_revision "${source}")"
		done
	fi
	if [[ "${WITH_SOURCELENS}" -eq 1 ]]; then
		sourcelens_mode="$(read_env_value_or SOURCELENS_MODE bundled "${ROOT}/.env" | tr 'A-Z' 'a-z')"
		sourcelens_ref="${SOURCELENS_GIT_REF:-v0.63.8}"
		target_value "SourceLens" "${sourcelens_mode} / ${sourcelens_ref}"
	else
		target_value "SourceLens" "disabled"
	fi
	target_value "Host platform" "${host_platform}"
	target_value "Container platform" "${runtime_platform}"
	target_value "Session log" "${LOG_FILE#${ROOT}/}"
	printf '\n'
}

print_urls() {
	local env_file="${ROOT}/.env"
	local sl_env="${ROOT}/data/sourcelens/config/.env"
	local seed seed_email seed_pass seed_org sourcelens_mode sourcelens_console_port
	local website_port tenant_port admin_port
	local frontend_url admin_public_url website_url tenant_url admin_url sourcelens_console_url
	local lens_base source_lens_display gateway_status
	local sl_email sl_pass
	local gateway_env gateway_node_id gateway_org gateway_version gateway_service gateway_lensnode
	local edition extensions source ext_id source_name

	replace_url_port() {
		local url="${1%/}" port="$2" scheme authority host
		scheme="${url%%://*}://"
		authority="${url#*://}"
		authority="${authority%%/*}"
		if [[ "${authority}" == *:* ]]; then
			host="${authority%:*}"
		else
			host="${authority}"
		fi
		printf '%s%s:%s/' "${scheme}" "${host}" "${port}"
	}

	seed="$(read_env_value_or SEED_INITIAL_DATA 1 "${env_file}")"
	seed_email="$(read_env_value_or SEED_ADMIN_EMAIL admin@hyperfilelens.com "${env_file}")"
	seed_pass="$(read_env_value_or SEED_ADMIN_PASSWORD 'Admin@123' "${env_file}")"
	seed_org="$(read_env_value_or SEED_ORG_NAME HyperFileLens "${env_file}")"
	sourcelens_mode="$(read_env_value_or SOURCELENS_MODE bundled "${env_file}" | tr 'A-Z' 'a-z')"
	website_port="$(read_env_value_or HFL_WEBSITE_PORT 11442 "${env_file}")"
	tenant_port="$(read_env_value_or HFL_TENANT_PORT 11443 "${env_file}")"
	admin_port="$(read_env_value_or HFL_ADMIN_PORT 11444 "${env_file}")"
	sourcelens_console_port="$(read_env_value_or SOURCELENS_CONSOLE_PORT 11445 "${env_file}")"
	frontend_url="$(read_env_value_or FRONTEND_URL "https://127.0.0.1:${tenant_port}" "${env_file}")"
	admin_public_url="$(read_env_value_or HFL_ADMIN_PUBLIC_URL "" "${env_file}")"
	lens_base="$(read_env_value_or LENS_BASE_URL http://sourcelens-nginx "${env_file}")"
	tenant_url="${frontend_url%/}/"
	website_url="$(replace_url_port "${frontend_url}" "${website_port}")"
	sourcelens_console_url="$(replace_url_port "${frontend_url}" "${sourcelens_console_port}")"
	if [[ -n "${admin_public_url}" ]]; then
		admin_url="${admin_public_url%/}/"
	else
		admin_url="$(replace_url_port "${frontend_url}" "${admin_port}")"
	fi

	edition="Community"
	extensions="none"
	if [[ ${#EXTENSION_SOURCES[@]} -gt 0 ]]; then
		edition="Enterprise"
		extensions=""
		for source in "${EXTENSION_SOURCES[@]}"; do
			ext_id=""
			if [[ -f "${source}/extension.toml" ]]; then
				ext_id="$(sed -n 's/^[[:space:]]*id[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "${source}/extension.toml" | head -1)"
			fi
			if [[ -z "${ext_id}" ]]; then
				source_name="${source##*/}"
				ext_id="${source_name%%@*}"
				ext_id="${ext_id#hyperfilelens-}"
			fi
			if [[ -n "${extensions}" ]]; then
				extensions+=","
			fi
			extensions+="${ext_id}"
		done
	fi

	if [[ "${WITH_SOURCELENS}" -eq 1 && "${sourcelens_mode}" == "bundled" ]]; then
		source_lens_display="${sourcelens_mode} / ${SOURCELENS_GIT_REF:-v0.63.8}"
		if [[ -f "${sl_env}" ]]; then
			sl_email="$(read_env_value_or DJANGO_SUPERUSER_EMAIL admin@example.com "${sl_env}")"
			sl_pass="$(read_env_value_or DJANGO_SUPERUSER_PASSWORD adminpassword "${sl_env}")"
		else
			sl_email=admin@example.com
			sl_pass=adminpassword
		fi
	elif [[ "${WITH_SOURCELENS}" -eq 1 ]]; then
		source_lens_display="${sourcelens_mode}"
	else
		source_lens_display="disabled"
	fi
	gateway_env="/opt/hyperfilelens-agent/config/agent.env"
	gateway_node_id=""
	gateway_org="platform:hfl"
	gateway_version="unknown"
	gateway_service="not installed"
	gateway_lensnode="not installed"
	if [[ -r "${gateway_env}" ]]; then
		gateway_node_id="$(grep -E '^HFL_NODE_ID=' "${gateway_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
		gateway_org="$(grep -E '^HFL_ORG_KEY=' "${gateway_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
		[[ -n "${gateway_org}" ]] || gateway_org=platform:hfl
		if [[ -r "/opt/hyperfilelens-agent/INSTALLED_VERSION" ]]; then
			gateway_version="$(head -1 /opt/hyperfilelens-agent/INSTALLED_VERSION | tr -d '\r' || true)"
		fi
		if command -v systemctl >/dev/null 2>&1; then
			gateway_service="$(systemctl is-active hyperfilelens-agent 2>/dev/null || true)"
		else
			gateway_service="unknown"
		fi
		[[ -n "${gateway_service}" ]] || gateway_service=inactive
		if command -v docker >/dev/null 2>&1; then
			gateway_lensnode="$(docker inspect --format '{{.State.Status}}' hyperfilelens-gateway-lensnode-1 2>/dev/null || true)"
		fi
		[[ -n "${gateway_lensnode}" ]] || gateway_lensnode=unknown
	fi
	if [[ -n "${gateway_node_id}" && "${gateway_service}" == "active" ]]; then
		gateway_status=online
	elif [[ -n "${gateway_node_id}" ]]; then
		gateway_status=registered
	else
		gateway_status="${gateway_service}"
	fi
	gateway_org="${gateway_org#__}"
	gateway_org="${gateway_org%__}"
	cat <<EOF

================================================================
Development stack is ready
================================================================

Edition          ${edition}
Extensions       ${extensions}
SourceLens       ${source_lens_display}

Port ${website_port}/TCP - Website
  URL              ${website_url}
  Purpose          HyperFileLens website and documentation
  Login            Not required
EOF

	cat <<EOF

Port ${tenant_port}/TCP - Tenant Console / API
  URL              ${tenant_url}
  Purpose          Backup, restore, and tenant operations
EOF

	if [[ "${seed}" == "1" ]]; then
		cat <<EOF
  Email            ${seed_email}
  Password         ${seed_pass}
  Organization     ${seed_org}
EOF
	else
		cat <<EOF
  Login            Not configured (SEED_INITIAL_DATA=${seed})
EOF
	fi

	cat <<EOF
  API / Swagger    ${tenant_url}swagger
EOF
	if [[ "${WITH_SOURCELENS}" -eq 1 ]]; then
		printf '  %-16s %s\n' 'Insights API' "${tenant_url}sourcelens/api/"
	fi

	cat <<EOF

Port ${admin_port}/TCP - Platform Operations / Django Admin
  URL              ${admin_url}
  Purpose          Platform administration
EOF

	if [[ "${seed}" == "1" ]]; then
		cat <<EOF
  Email            ${seed_email}
  Password         ${seed_pass}
  Organization     ${seed_org}
EOF
	else
		cat <<EOF
  Login            Not configured (SEED_INITIAL_DATA=${seed})
EOF
	fi

	cat <<EOF
  Django Admin     ${admin_url}admin/
EOF

	if [[ "${WITH_SOURCELENS}" -eq 1 && "${sourcelens_mode}" == "bundled" ]]; then
		cat <<EOF

Port ${sourcelens_console_port}/TCP - Insight Console
  URL              ${sourcelens_console_url}
  Purpose          SourceLens administration and insight configuration
  Email            ${sl_email}
  Password         ${sl_pass}
EOF
	elif [[ "${WITH_SOURCELENS}" -eq 1 && "${sourcelens_mode}" == "external" ]]; then
		cat <<EOF

Port ${sourcelens_console_port}/TCP - Insight Console
  Status           External SourceLens (not managed by stack.sh)
  URL              ${lens_base}
EOF
	else
		cat <<EOF

Port ${sourcelens_console_port}/TCP - Insight Console
  Status           Disabled (SourceLens not started)
EOF
	fi

	cat <<EOF

Public Data Gateway
  Deployment       Auto-deployed local Gateway
  Status           ${gateway_status}
  Control plane    ${tenant_url}
  Gateway route    ${tenant_url}sourcelens
  Organization     ${gateway_org#__}
  Node ID          ${gateway_node_id:-not registered}
  Agent version    ${gateway_version}
  Agent service    ${gateway_service}
  AI engine        ${gateway_lensnode}
EOF
}

wait_for_api_healthy() {
	local api_container="" health="" attempt
	for ((attempt = 1; attempt <= 90; attempt++)); do
		api_container="$(compose ps -q api 2>/dev/null || true)"
		health=""
		if [[ -n "${api_container}" ]]; then
			health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${api_container}" 2>/dev/null || true)"
		fi
		[[ "${health}" == "healthy" ]] && return 0
		sleep 1
	done
	return 1
}

wait_for_data_services_healthy() {
	local timeout_seconds="${HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS:-300}"
	local deadline service cid health ready now last_report=0
	[[ "${timeout_seconds}" =~ ^[1-9][0-9]*$ ]] \
		|| die "HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS must be a positive integer" 2
	hfl_log_info "Waiting for PostgreSQL and Redis health (timeout ${timeout_seconds}s)"
	deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		ready=1
		for service in postgres redis; do
			cid="$(compose ps -q "${service}" 2>/dev/null | head -n 1 || true)"
			health=""
			if [[ -n "${cid}" ]]; then
				health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}" 2>/dev/null || true)"
			fi
			if [[ "${health}" != "healthy" ]]; then
				ready=0
			fi
		done
		if [[ "${ready}" -eq 1 ]]; then
			hfl_log_ok "PostgreSQL and Redis are healthy"
			return 0
		fi
		now=${SECONDS}
		if ((now - last_report >= 15)); then
			hfl_log_info "Still waiting for PostgreSQL and Redis health"
			last_report=${now}
		fi
		sleep 2
	done

	hfl_log_fail "PostgreSQL and Redis did not become healthy within ${timeout_seconds}s"
	for service in postgres redis; do
		cid="$(compose ps -q "${service}" 2>/dev/null | head -n 1 || true)"
		if [[ -n "${cid}" ]]; then
			health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}" 2>/dev/null || true)"
			hfl_log_emit_with_component 'OUT ' docker "${service}: container=${cid} health=${health:-unknown}"
			docker inspect --format '{{json .State.Health}}' "${cid}" 2>/dev/null \
				| hfl_log_output_block docker || true
		else
			hfl_log_emit_with_component 'OUT ' docker "${service}: container not found"
		fi
	done
	return 1
}

platform_gateway_auto_deploy_enabled() {
	local raw
	raw="$(read_env_value_or HFL_PLATFORM_GATEWAY_AUTO_DEPLOY true "${ROOT}/.env" | tr '[:upper:]' '[:lower:]')"
	case "${raw}" in
	1 | true | yes | on) return 0 ;;
	0 | false | no | off) return 1 ;;
	*)
		warn "invalid HFL_PLATFORM_GATEWAY_AUTO_DEPLOY=${raw}; treating as enabled"
		return 0
		;;
	esac
}

refresh_local_platform_lensnode_image_dev() {
	# Do not select the highest cached image: --sourcelens-ref may intentionally
	# run an older release while a newer LensNode tag remains on this host.
	local versioned_ref="hyperfilelens-sourcelens-lensnode:${SOURCELENS_GIT_REF#v}"
	local versioned_id latest_id
	versioned_id="$(docker image inspect --format '{{.Id}}' "${versioned_ref}" 2>/dev/null || true)"
	if [[ -z "${versioned_id}" ]]; then
		warn "Skipping local platform Gateway auto-deploy; LensNode image missing: ${versioned_ref}"
		return 1
	fi
	latest_id="$(docker image inspect --format '{{.Id}}' hyperfilelens-sourcelens-lensnode:latest 2>/dev/null || true)"
	if [[ "${latest_id}" != "${versioned_id}" ]]; then
		docker tag "${versioned_ref}" hyperfilelens-sourcelens-lensnode:latest
		log "Refreshed hyperfilelens-sourcelens-lensnode:latest from ${versioned_ref} for Gateway sidecar"
	fi
}

# Ensure the installer-managed local public Data Gateway (host Agent + LensNode).
# Mirrors deploy/installer/install.sh ensure_local_platform_gateway for the dev stack.
# Failures warn instead of aborting stack up so Darwin/non-root hosts stay usable.
ensure_local_platform_gateway_dev() {
	if ! platform_gateway_auto_deploy_enabled; then
		log "Local platform Gateway auto-deploy is disabled (HFL_PLATFORM_GATEWAY_AUTO_DEPLOY=false)"
		return 0
	fi
	if [[ "$(uname -s)" != "Linux" || "$(uname -m)" != "x86_64" ]]; then
		warn "Skipping local platform Gateway auto-deploy (requires Linux amd64/x86_64)"
		return 0
	fi
	if ! wait_for_api_healthy; then
		warn "Skipping local platform Gateway auto-deploy because the API is not healthy yet"
		return 0
	fi

	local helper="${ROOT}/data/media/enroll-bootstrap/hfl-enroll-linux-amd64"
	if [[ ! -x "${helper}" ]]; then
		warn "Skipping local platform Gateway auto-deploy; enrollment helper missing: ${helper}"
		return 0
	fi

	log "Ensuring local public Data Gateway (platform Gateway auto-deploy)"
	# The sidecar install expects :latest; never populate it from a different
	# SourceLens version when the configured image is not available.
	refresh_local_platform_lensnode_image_dev || return 0

	local command_output parsed org_key token api_base wss_url managed_node_ids
	local agent_env="/opt/hyperfilelens-agent/config/agent.env"
	# During the first upgrade from the pre-unified Linux layout, the durable
	# identity is still under /var/lib. Read it for local-install ownership
	# checks; the Agent installer performs the actual state migration.
	if [[ -f "/var/lib/hyperfilelens-agent/agent.env" \
		&& ( ! -f "${agent_env}" || ! -f "/opt/hyperfilelens-agent/data/agent.db" ) ]]; then
		agent_env="/var/lib/hyperfilelens-agent/agent.env"
	fi
	set +e
	command_output="$(compose exec -T api python manage.py ensure_local_platform_gateway_enrollment 2>&1)"
	local command_status=$?
	set -e
	if [[ "${command_status}" -ne 0 ]]; then
		warn "Local platform Gateway enrollment failed; the dev stack remains available"
		[[ -n "${command_output}" ]] && printf '%s\n' "${command_output}"
		return 0
	fi
	parsed="$(
		printf '%s\n' "${command_output}" | python3 -c '
import json
import sys

prefix = "HFL_LOCAL_PLATFORM_GATEWAY_ENROLLMENT="
matches = [line[len(prefix):] for line in sys.stdin.read().splitlines() if line.startswith(prefix)]
if len(matches) != 1:
    raise SystemExit("expected one local platform Gateway enrollment payload")
payload = json.loads(matches[0])
required = ("org_key", "token", "api_base", "wss_url")
if any(not str(payload.get(key, "")).strip() for key in required):
    raise SystemExit("local platform Gateway enrollment payload is incomplete")
node_ids = ",".join(str(value) for value in payload.get("managed_node_ids", []))
print("\t".join([*(str(payload[key]).strip() for key in required), node_ids]))
'
	)" || {
		warn "Local platform Gateway enrollment payload could not be parsed; the dev stack remains available"
		return 0
	}
	IFS=$'\t' read -r org_key token api_base wss_url managed_node_ids <<<"${parsed}"
	if [[ "${org_key}" != "platform:hfl" && "${org_key}" != "__platform_lens__" ]]; then
		warn "Local platform Gateway enrollment returned an unexpected transport namespace ${org_key}; skipping install"
		return 0
	fi

	local tenant_port existing_org existing_role existing_node_id existing_token
	tenant_port="$(read_env_value_or HFL_TENANT_PORT 11443 "${ROOT}/.env")"
	api_base="https://127.0.0.1:${tenant_port}"
	wss_url="wss://127.0.0.1:${tenant_port}/ws/node/agent/"

	existing_org=""
	existing_role=""
	existing_node_id=""
	existing_token=""
	if [[ -f "${agent_env}" ]]; then
		existing_org="$(grep -E '^HFL_ORG_KEY=' "${agent_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
		existing_role="$(grep -E '^HFL_NODE_ROLE=' "${agent_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
		existing_node_id="$(grep -E '^HFL_NODE_ID=' "${agent_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
		existing_token="$(grep -E '^HFL_NODE_TOKEN=' "${agent_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r' || true)"
	fi
	if [[ -n "${existing_org}${existing_role}${existing_node_id}${existing_token}" ]]; then
		if [[ "${existing_org}" != "${org_key}" || "${existing_role}" != "gateway" ]]; then
			warn "Skipping local platform Gateway auto-deploy: existing host Agent conflicts (org=${existing_org:-unset} role=${existing_role:-unset})"
			return 0
		fi
		if [[ -n "${existing_node_id}" ]]; then
			case ",${managed_node_ids}," in
			*",${existing_node_id},"*) ;;
			*)
				warn "Skipping local platform Gateway auto-deploy: host Agent node ${existing_node_id} is not installer-managed"
				return 0
				;;
			esac
		elif [[ -n "${existing_token}" && "${existing_token}" != "${token}" ]]; then
			warn "Skipping local platform Gateway auto-deploy: partially enrolled Agent token is not installer-managed"
			return 0
		fi
	fi

	local gateway_args=(--yes --no-banner)
	# --reinstall mirrors helper InstallState.Installed, which stat()s the agent
	# binary (not agent.env), so gate on the same path (-e) to avoid a misleading error.
	local agent_bin="/opt/hyperfilelens-agent/bin/hfl-agent"
	if [[ -e "${agent_bin}" ]]; then
		gateway_args+=(--reinstall)
		hfl_log_info "Refreshing local Platform Data Gateway host Agent from the current development bundle"
	fi

	hfl_log_info "Running local Platform Data Gateway installer"
	local -a gateway_pipeline_status
	set +e
	env \
		-u SENTRY_ENABLED \
		-u SENTRY_BACKEND_DSN \
		-u SENTRY_ENVIRONMENT \
		-u SENTRY_RELEASE \
		-u SENTRY_TRACES_SAMPLE_RATE \
		-u HFL_SENTRY_LENSNODE_RELEASE \
		-u HFL_SENTRY_POLICY_MANAGED \
		HFL_ORG_KEY="${org_key}" \
		HFL_NODE_ROLE="gateway" \
		HFL_NODE_TOKEN="${token}" \
		HFL_API_BASE="${api_base}" \
		HFL_WSS_URL="${wss_url}" \
		HFL_INSECURE_TLS=1 \
		HFL_FORCE_SIDECAR_INSTALL=1 \
		HFL_FORCE_SIDECAR_RECREATE=1 \
		HFL_OUTPUT=json \
		HFL_ENROLL_NO_COLOR=1 \
		HFL_NO_BANNER=1 \
		"${helper}" gateway-install "${gateway_args[@]}" 2>&1 \
		| hfl_normalize_native_stream \
		| if hfl_native_terminal_available; then
			HFL_RENDER_COLOR=1 python3 "${ROOT}/tools/dev/render-enrollment-json.py"
		else
			python3 "${ROOT}/tools/dev/render-enrollment-json.py"
		fi
	gateway_pipeline_status=("${PIPESTATUS[@]}")
	command_status="${gateway_pipeline_status[0]:-1}"
	set -e
	if [[ "${command_status}" -ne 0 ]]; then
		warn "Local platform Gateway host install failed (exit ${command_status}); the dev stack remains available"
		return 0
	fi
	if ! wait_for_local_platform_gateway_ready_dev 180; then
		warn "Local public Data Gateway installed but is not Copilot-ready yet; the dev stack remains available"
		return 0
	fi
	hfl_log_ok "Local Platform Data Gateway is online and usable"
}

wait_for_local_platform_gateway_ready_dev() {
	local timeout_seconds=${1:-180} deadline node_id
	deadline=$((SECONDS + timeout_seconds))
	node_id="$(grep -E '^HFL_NODE_ID=' /opt/hyperfilelens-agent/config/agent.env 2>/dev/null \
		| head -1 | cut -d= -f2- | tr -d '\r' || true)"
	if [[ ! "${node_id}" =~ ^[0-9]+$ ]]; then
		return 1
	fi
	local query
	query="from apps.lens_bridge.models import LensGatewayLink; from apps.lens_bridge.services.gateway_readiness import gateway_runtime_state; from apps.lens_bridge.services.provisioning import sync_gateway_lensnode_status; link = LensGatewayLink.objects.select_related('gateway').filter(gateway_id=${node_id}, scope='platform').first(); link = sync_gateway_lensnode_status(link) if link is not None else None; state = gateway_runtime_state(link); raise SystemExit(0 if link is not None and state['hfl_usable'] and state['copilot_eligible'] else 1)"
	while true; do
		if compose exec -T api python manage.py shell -c "${query}" >/dev/null 2>&1; then
			return 0
		fi
		if ((SECONDS >= deadline)); then
			return 1
		fi
		sleep 2
	done
}

persist_dev_command_output() {
	local output="$1"
	[[ -n "${output}" && -n "${LOG_FILE:-}" ]] || return 0
	printf '%s\n' "${output}" \
		| hfl_normalize_native_stream \
		| hfl_log_timestamp_stream "${LOG_FILE}"
}

render_backend_result() {
	local operation="$1" output="$2" line value status
	persist_dev_command_output "${output}"
	if [[ "${VERBOSE}" -eq 1 ]]; then
		printf '%s\n' "${output}" | hfl_log_output_section backend
		return 0
	fi
	while IFS= read -r line || [[ -n "${line}" ]]; do
		line="${line#"${line%%[![:space:]]*}"}"
		[[ -n "${line}" ]] || continue
		# These are framework/plugin startup records emitted by every manage.py
		# process. They remain in the session log but are not user-facing results.
		case "${line}" in
			*Django\ Admin:\ auto-registered\ *|*QuotaProvider\ registered\ *|*AuthzProvider\ registered\ *)
				continue
				;;
		esac
		case "${line}" in
			Email\ sign-up:*|Enterprise\ registration:*|Personal\ registration:*|Google\ OAuth:*|Turnstile:*|SMTP:*)
				hfl_log_emit_with_component ' OK ' identity "${line/:/}"
				;;
			HFL_IDENTITY_STATUS=applied)
				;;
			HFL_IDENTITY_STATUS=warning)
				hfl_log_emit_with_component WARN identity "Deployment identity has warnings"
				;;
			HFL_GOOGLE_OAUTH_STATUS=disabled|HFL_GOOGLE_OAUTH_STATUS=ready)
				# The human-readable Google OAuth line above is sufficient.
				;;
			HFL_GOOGLE_OAUTH_STATUS=*)
				value="${line#HFL_GOOGLE_OAUTH_STATUS=}"
				hfl_log_emit_with_component WARN identity "Google OAuth status: ${value}"
				;;
			'[WARN]'*|WARN\ *|*'WARNING'*)
				hfl_log_emit_with_component WARN "${operation}" "${line#\[WARN\] }"
				;;
			'[ERROR]'*|ERROR\ *|*'Traceback (most recent call last)'*)
				hfl_log_emit_with_component FAIL "${operation}" "${line#\[ERROR\] }"
				;;
			esac
	done <<<"${output}"
}

sync_optional_identity_settings() {
	local output command_status
	if ! wait_for_api_healthy; then
		warn "Skipping optional identity settings sync because the API is not healthy yet"
		return 0
	fi

	hfl_log_step "Checking effective identity and email settings"
	set +e
	output="$(compose exec -T api python manage.py ensure_deployment_identity_settings 2>&1)"
	command_status=$?
	set -e
	render_backend_result identity "${output}"
	if [[ "${command_status}" -ne 0 ]]; then
		hfl_log_emit_with_component FAIL identity "Effective identity configuration check failed"
		[[ "${VERBOSE}" -eq 1 ]] || printf '%s\n' "${output}" | hfl_log_output_section backend
		warn "Optional identity or email checks could not be completed; the dev stack remains available"
		return 0
	elif grep -F 'HFL_IDENTITY_STATUS=warning' <<<"${output}" >/dev/null; then
		warn "Effective identity or email configuration needs attention; runtime overrides were not changed"
	else
		hfl_log_ok "Effective identity and email settings checked"
	fi

	set +e
	output="$(compose exec -T api python manage.py check_google_oauth_readiness 2>&1)"
	command_status=$?
	set -e
	render_backend_result identity "${output}"
	if [[ "${command_status}" -ne 0 ]]; then
		hfl_log_emit_with_component FAIL identity "Google OAuth readiness check failed"
		[[ "${VERBOSE}" -eq 1 ]] || printf '%s\n' "${output}" | hfl_log_output_section backend
		warn "Google OAuth local route or generated callback is not ready; the dev stack remains available"
	fi
}

run_dev_migration_gate() {
	local output_file running status=0
	log "Stopping backend services before database migration"
	compose_logged stop api worker scheduler || return 1
	running="$(compose ps --status running -q api worker scheduler)" || return 1
	if [[ -n "${running}" ]]; then
		warn "Backend writers are still running; refusing database migration"
		return 1
	fi
	log "Starting development data services"
	HFL_COMPOSE_TIMEOUT_SECONDS="${HFL_DATA_SERVICES_HEALTH_TIMEOUT_SECONDS}" \
		compose_logged up -d --no-build --pull never postgres redis || return 1
	wait_for_data_services_healthy || return 1
	hfl_log_step "Applying database migrations"
	HFL_MIGRATION_OUTPUT=compact
	export HFL_MIGRATION_OUTPUT
	output_file="$(mktemp "${TMPDIR:-/tmp}/hfl-migration-output.XXXXXX")" \
		|| { unset HFL_MIGRATION_OUTPUT; return 1; }
	compose --profile tools run --rm --no-deps -e HFL_EXCLUSIVE_PLATFORM_MIGRATION=1 migration >"${output_file}" 2>&1 || status=$?
	hfl_normalize_native_stream <"${output_file}" | render_migration_stream
	rm -f -- "${output_file}"
	unset HFL_MIGRATION_OUTPUT
	return "${status}"
}

cmd_up() {
	local -a worktree_recreate_args=()
	if [[ "${WORKTREE_DIR_EXPLICIT}" -eq 1 ]]; then
		worktree_recreate_args+=(--force-recreate)
	fi
	hfl_log_step "[1/8] Checking development environment"
	apply_mirror_env_defaults
	require_dev_build_tools
	ensure_env_file
	apply_dev_public_urls
	require_docker
	ensure_runtime_images
	verify_amd64_runtime
	ensure_bridge_network
	hfl_log_ok "Development tools, runtime images, and shared network are ready"
	hfl_log_step "[2/8] Preparing insight services"
	prepare_sourcelens_dev 0
	verify_sl_queue_config_dev
	configure_sl_queue_monitor_dev
	if [[ "${WITH_SOURCELENS}" -eq 1 ]]; then
		hfl_log_ok "Insight services are prepared"
	else
		hfl_log_skip "Insight services are disabled for this run"
	fi
	hfl_log_step "[3/8] Preparing HyperFileLens artifacts and images"
	prepare_dev 0
	hfl_log_ok "HyperFileLens development artifacts and images are ready"
	hfl_log_step "[4/8] Applying database migrations"
	run_dev_migration_gate
	hfl_log_ok "Database migrations and singleton initialization completed"
	hfl_log_step "[5/8] Starting development services"
	log "Starting hot-reload HFL stack from explicitly prepared images"
	compose_logged up -d --no-build --pull never "${worktree_recreate_args[@]}" --remove-orphans
	refresh_website_web_mount
	hfl_log_ok "Hot-reload HyperFileLens services started"
	hfl_log_step "[6/8] Checking effective identity and email settings"
	sync_optional_identity_settings
	hfl_log_step "[7/8] Preparing Platform Data Gateway"
	ensure_local_platform_gateway_dev
	hfl_log_step "[8/8] Development environment summary"
	print_urls
}

cmd_down() {
	require_docker
	[[ -f "${ROOT}/.env" ]] || warn ".env missing; using compose defaults where applicable"
	log "Stopping stack: docker compose down"
	compose_logged down
	stop_sourcelens_dev
	log "Stopped"
}

cmd_restart() {
	local force=$1
	local -a worktree_recreate_args=()
	if [[ "${WORKTREE_DIR_EXPLICIT}" -eq 1 ]]; then
		worktree_recreate_args+=(--force-recreate)
	fi

	hfl_log_step "[1/8] Checking development environment"
	apply_mirror_env_defaults
	require_dev_build_tools
	ensure_env_file
	apply_dev_public_urls
	require_docker
	ensure_runtime_images
	verify_amd64_runtime
	ensure_bridge_network
	hfl_log_ok "Development tools, runtime images, and shared network are ready"
	hfl_log_step "[2/8] Preparing insight services"
	prepare_sourcelens_dev "${force}"
	verify_sl_queue_config_dev
	configure_sl_queue_monitor_dev
	if [[ "${WITH_SOURCELENS}" -eq 1 ]]; then
		hfl_log_ok "Insight services are prepared"
	else
		hfl_log_skip "Insight services are disabled for this run"
	fi
	hfl_log_step "[3/8] Preparing HyperFileLens artifacts and images"
	prepare_dev "${force}"
	hfl_log_ok "HyperFileLens development artifacts and images are ready"
	hfl_log_step "[4/8] Applying database migrations"
	run_dev_migration_gate
	hfl_log_ok "Database migrations and singleton initialization completed"
	hfl_log_step "[5/8] Restarting development services"

	if [[ "${force}" -eq 1 ]]; then
		log "Force restart: recreating services from freshly rebuilt images"
		compose_logged up -d --no-build --pull never --force-recreate --remove-orphans
	else
		if [[ "${WORKTREE_DIR_EXPLICIT}" -eq 1 ]]; then
			log "Recreating services to apply the selected OSS worktree mounts"
		else
			log "Restarting only services whose image or configuration changed"
		fi
		compose_logged up -d --no-build --pull never "${worktree_recreate_args[@]}" --remove-orphans
		refresh_website_web_mount
	fi
	hfl_log_ok "HyperFileLens development services restarted"
	hfl_log_step "[6/8] Checking effective identity and email settings"
	sync_optional_identity_settings
	hfl_log_step "[7/8] Preparing Platform Data Gateway"
	ensure_local_platform_gateway_dev
	hfl_log_step "[8/8] Development environment summary"
	print_urls
}

cmd_status() {
	ensure_env_file
	require_docker
	log "HyperFileLens services"
	compose ps
	print_runtime_source_mounts
	if [[ -f "${ROOT}/build/sourcelens/dev/docker-compose.yml" ]]; then
		log "SourceLens services"
		# SourceLens helper resolves the generated Compose project without changing it.
		(
			cd "${ROOT}/build/sourcelens/dev"
			docker compose --env-file "${ROOT}/data/sourcelens/config/.env" \
				-p "${SOURCELENS_COMPOSE_PROJECT:-sourcelens}" -f docker-compose.yml ps
		)
	else
		log "SourceLens runtime has not been prepared"
	fi
	if [[ -f "${WEBSITE_OUTPUT}/public/index.html" ]]; then
		printf 'ok      Website static artifact %s\n' "${WEBSITE_OUTPUT}"
	else
		printf 'pending Website static artifact (created by up)\n'
	fi
}

print_runtime_source_mounts() {
	local api_id web_id backend_mount frontend_mount backend_revision
	api_id="$(compose ps -q api 2>/dev/null || true)"
	web_id="$(compose ps -q web 2>/dev/null || true)"
	backend_mount=""
	frontend_mount=""
	if [[ -n "${api_id}" ]]; then
		backend_mount="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination \"/opt/hyperfilelens/backend\"}}{{.Source}}{{end}}{{end}}' "${api_id}" 2>/dev/null || true)"
	fi
	if [[ -n "${web_id}" ]]; then
		frontend_mount="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination \"/opt/hyperfilelens/frontend\"}}{{.Source}}{{end}}{{end}}' "${web_id}" 2>/dev/null || true)"
	fi
	hfl_print_section "Source mounts"
	hfl_print_value "OSS source" "${ROOT}"
	if [[ -n "${backend_mount}" ]]; then
		hfl_print_value "OSS worktree" "${backend_mount%/src/backend}"
		hfl_print_value "Backend mount" "${backend_mount}:/opt/hyperfilelens/backend"
		backend_revision="$(extension_revision "${backend_mount%/src/backend}")"
		hfl_print_value "OSS revision" "${backend_revision}"
	else
		hfl_print_value "OSS worktree" "not running"
		hfl_print_value "Backend mount" "not running"
	fi
	if [[ -n "${frontend_mount}" ]]; then
		hfl_print_value "Frontend mount" "${frontend_mount}:/opt/hyperfilelens/frontend"
	else
		hfl_print_value "Frontend mount" "not running"
	fi
}

cmd_doctor() {
	local failures=0 command image mode invalid_language_path
	ensure_env_file
	apply_mirror_env_defaults
	for command in docker go python3 openssl timeout flock gzip sha256sum realpath; do
		if command -v "${command}" >/dev/null 2>&1; then
			printf 'ok      command %s\n' "${command}"
		else
			printf 'missing command %s\n' "${command}"
			failures=$((failures + 1))
		fi
	done
	validate_network_policy || failures=$((failures + 1))
	if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
		printf 'ok      Docker daemon reachable\n'
		for image in nginx:stable-alpine postgres:17 redis:alpine \
			hyperfilelens-backend:dev hyperfilelens-frontend:dev \
			"${LANGUAGE_PACK_BUILDER_IMAGE}"; do
			if docker image inspect "${image}" >/dev/null 2>&1; then
				printf 'ok      image %s\n' "${image}"
			else
				printf 'pending image %s (prepared by up)\n' "${image}"
			fi
		done
	else
		printf 'missing Docker daemon is not reachable\n'
		failures=$((failures + 1))
	fi
	if [[ -d "${ROOT}/data/lang-packs" ]]; then
		local language_root="${ROOT}/data/lang-packs/versions/$(read_project_version)"
		mode="$(stat -c '%a' "${ROOT}/data/lang-packs")"
		invalid_language_path="$(
			find "${ROOT}/data/lang-packs" "${ROOT}/data/lang-packs/versions" \
				"${language_root}" -maxdepth 0 -type d ! -perm 0755 \
				-print -quit 2>/dev/null || true
		)"
		if [[ -z "${invalid_language_path}" ]]; then
			invalid_language_path="$(
				find "${language_root}" -mindepth 1 \
				\( \( -type d ! -perm 0755 \) -o \( -type f ! -perm 0644 \) \) \
					-print -quit 2>/dev/null || true
			)"
		fi
		if [[ "${mode}" == "755" \
			&& -r "${language_root}/installed.json" \
			&& -z "${invalid_language_path}" ]]; then
			printf 'ok      language packs mode=%s manifest=readable\n' "${mode}"
		else
			printf 'invalid language packs mode=%s, manifest, or catalog permissions (run up)\n' \
				"${mode}"
			[[ -z "${invalid_language_path}" ]] \
				|| printf 'invalid language pack path %s\n' "${invalid_language_path}"
			failures=$((failures + 1))
		fi
	else
		printf 'pending data directories (created by up)\n'
	fi
	if [[ "${failures}" -ne 0 ]]; then
		die "doctor found ${failures} blocking issue(s)"
	fi
	printf 'doctor: no blocking issues found\n'
}

remove_compose_volume() {
	local volume_name
	# Resolve the actual project-scoped name rather than guessing a prefix.
	volume_name="$(compose config --format json | python3 -c '
import json, sys
print(json.load(sys.stdin)["volumes"][sys.argv[1]]["name"])
' "$1")" || die "Cannot resolve Compose volume $1"
	docker volume rm "${volume_name}" >/dev/null 2>&1 || true
}

clean_runtime() {
	require_docker
	ensure_env_file
	# The database bind mount survives runtime cleanup, so its execution
	# journals must survive too. Remove only the disposable modules volume.
	compose_logged down --remove-orphans || true
	remove_compose_volume frontend-node-modules
	if [[ -x "${ROOT}/dev/sourcelens.sh" ]]; then
		"${ROOT}/dev/sourcelens.sh" down || true
	fi
	docker network rm hyperfilelens-bridge >/dev/null 2>&1 || true
	log "Removed development containers, Compose networks, and modules volume"
}

clean_cache() {
	require_docker
	local image
	for image in hyperfilelens-backend:dev hyperfilelens-frontend:dev \
		"${WEBSITE_BUILDER_IMAGE}" "${LANGUAGE_PACK_BUILDER_IMAGE}"; do
		docker image rm "${image}" >/dev/null 2>&1 || true
	done
	rm -rf "${ROOT}/build/agent" "${ROOT}/build/state" \
		"${ROOT}/build/sourcelens" "${WEBSITE_OUTPUT}" "${LANGUAGE_PACK_BUILD_OUTPUT}"
	log "Removed generated build caches and local HFL development images"
}

clean_data() {
	[[ "${CLEAN_YES}" -eq 1 ]] \
		|| die "clean --data and clean --all require --yes because databases and runtime data are deleted" 2
	rm -rf "${ROOT}/data"
	remove_compose_volume orphan-executions
	log "Removed runtime data"
}

cmd_clean() {
	if [[ "${CLEAN_SCOPE}" == "data" || "${CLEAN_SCOPE}" == "all" ]]; then
		[[ "${CLEAN_YES}" -eq 1 ]] \
			|| die "clean --data and clean --all require --yes because databases and runtime data are deleted" 2
	fi
	case "${CLEAN_SCOPE}" in
	runtime) clean_runtime ;;
	cache) clean_cache ;;
	data) clean_runtime; clean_data ;;
	all) clean_runtime; clean_cache; clean_data ;;
	*) die "clean requires exactly one of --runtime, --cache, --data, or --all" 2 ;;
	esac
}

cmd_smoke() {
	ensure_env_file
	require_docker
	"${ROOT}/tools/dev/browser-smoke.sh"
}

parse_common_option() {
	case "$1" in
	--github-download-mirror)
		require_value "$1" "${2:-}"
		MIRROR_GITHUB_DOWNLOAD="$2"
		return 0
		;;
	--github-token)
		require_value "$1" "${2:-}"
		MIRROR_GITHUB_TOKEN="$2"
		return 0
		;;
	--docker-download-mirror)
		require_value "$1" "${2:-}"
		MIRROR_DOCKER_DOWNLOAD="$2"
		return 0
		;;
	--apt-mirror)
		require_value "$1" "${2:-}"
		MIRROR_APT="$2"
		return 0
		;;
	--ubuntu2404-arch)
		require_value "$1" "${2:-}"
		UBUNTU2404_ARCH="$2"
		return 0
		;;
	--kopia-mode)
		require_value "$1" "${2:-}"
		KOPIA_ARTIFACT_MODE="$2"
		case "${KOPIA_ARTIFACT_MODE}" in build | download) ;; *) die "invalid Kopia mode: ${KOPIA_ARTIFACT_MODE}" 2 ;; esac
		return 0
		;;
	--kopia-git-url)
		require_value "$1" "${2:-}"
		KOPIA_GIT_URL="$2"
		return 0
		;;
	--kopia-ref)
		require_value "$1" "${2:-}"
		KOPIA_GIT_REF="$2"
		[[ "${KOPIA_GIT_REF}" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)$ ]] || die "invalid Kopia ref: ${KOPIA_GIT_REF}" 2
		KOPIA_VERSION="${BASH_REMATCH[1]}"
		return 0
		;;
	--no-sourcelens)
		WITH_SOURCELENS=0
		return 0
		;;
	--sourcelens-ref)
		require_value "$1" "${2:-}"
		SOURCELENS_GIT_REF="$2"
		return 0
		;;
	--sourcelens-git-url)
		require_value "$1" "${2:-}"
		SOURCELENS_GIT_URL="$2"
		return 0
		;;
	--go-proxy)
		require_value "$1" "${2:-}"
		OPT_GO_PROXY="$2"
		return 0
		;;
	--go-sumdb)
		require_value "$1" "${2:-}"
		OPT_GO_SUMDB="$2"
		return 0
		;;
	--pip-index-url)
		require_value "$1" "${2:-}"
		OPT_PIP_INDEX_URL="$2"
		return 0
		;;
	--pip-trusted-host)
		require_value "$1" "${2:-}"
		OPT_PIP_TRUSTED_HOST="$2"
		return 0
		;;
	--npm-registry)
		require_value "$1" "${2:-}"
		OPT_NPM_REGISTRY="$2"
		return 0
		;;
	--hfl-only)
		HFL_ONLY_DOWN=1
		return 0
		;;
	--pull)
		FORCE_PULL=1
		return 0
		;;
	--offline)
		DEV_OFFLINE=1
		return 0
		;;
	--pull-timeout)
		require_value "$1" "${2:-}"
		DOCKER_PULL_TIMEOUT="$2"
		return 0
		;;
	--pull-retries)
		require_value "$1" "${2:-}"
		DOCKER_PULL_RETRIES="$2"
		return 0
		;;
	esac
	return 1
}

main() {
	[[ $# -ge 1 ]] || {
		usage
		exit 2
	}
	load_repo_env_defaults
	kopia_load_config
	# shellcheck source=../tools/sourcelens/defaults.env
	source "${ROOT}/tools/sourcelens/defaults.env"
	WITH_SOURCELENS="${BUILD_SOURCELENS:-1}"

	local cmd=""
	local restart_force=0

	while [[ $# -gt 0 ]]; do
		case "$1" in
		up | down | restart | status | doctor | smoke | clean)
			[[ -z "${cmd}" ]] || die "multiple commands specified"
			cmd="$1"
			shift
			;;
		--force)
			restart_force=1
			shift
			;;
		--runtime | --cache | --data | --all)
			[[ -z "${CLEAN_SCOPE}" ]] || die "multiple clean scopes specified" 2
			CLEAN_SCOPE="${1#--}"
			shift
			;;
		--yes)
			CLEAN_YES=1
			shift
			;;
		-h | --help | help)
			usage
			exit 0
			;;
		--print-config)
			PRINT_CONFIG=1
			shift
			;;
		--verbose)
			VERBOSE=1
			shift
			;;
		--log-file)
			require_value "$1" "${2:-}"
			LOG_FILE="$2"
			shift 2
			;;
		--extension-source)
			require_value "$1" "${2:-}"
			EXTENSION_SOURCES+=("$2")
			shift 2
			;;
		--worktree-dir)
			require_value "$1" "${2:-}"
			resolve_worktree_dir "$2"
			shift 2
			;;
		--agent-version)
			require_value "$1" "${2:-}"
			# Reuse the release format without resolving or checking HEAD.
			source "${ROOT}/tools/lib/version.sh"
			OPT_AGENT_VERSION="$(normalize_release_version "$2")" || return $?
			shift 2
			;;
		--public-url)
			require_value "$1" "${2:-}"
			DEV_PUBLIC_URL="$2"
			shift 2
			;;
		--admin-public-url)
			require_value "$1" "${2:-}"
			DEV_ADMIN_PUBLIC_URL="$2"
			shift 2
			;;
		--github-download-mirror | --github-token | --docker-download-mirror | --apt-mirror | --ubuntu2404-arch | --kopia-mode | --kopia-git-url | --kopia-ref | --sourcelens-ref | --sourcelens-git-url | --go-proxy | --go-sumdb | --pip-index-url | --pip-trusted-host | --npm-registry | --pull-timeout | --pull-retries | --no-sourcelens | --hfl-only | --pull | --offline)
			parse_common_option "$@" || die "failed to parse option: $1"
			if [[ "$1" == "--no-sourcelens" || "$1" == "--hfl-only" \
				|| "$1" == "--pull" || "$1" == "--offline" ]]; then
				shift
			else
				shift 2
			fi
			;;
		*)
			die "unknown argument: $1 (try --help)" 2
			;;
		esac
	done
	if [[ ${#EXTENSION_SOURCES[@]} -gt 0 ]]; then
		EXTENSION_SOURCES_CSV="$(IFS=','; printf '%s' "${EXTENSION_SOURCES[*]}")"
	else
		EXTENSION_SOURCES_CSV=""
	fi
	CMD="${cmd}"
	if [[ -n "${OPT_AGENT_VERSION}" && -n "${cmd}" \
		&& "${cmd}" != "up" && "${cmd}" != "restart" ]]; then
		die "--agent-version is only valid with up or restart" 2
	fi
	if [[ -z "${LOG_FILE}" ]]; then
		LOG_FILE="${ROOT}/build/logs/dev-${cmd:-command}-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
	fi
	if [[ "${PRINT_CONFIG}" -eq 1 ]]; then
		print_config
		return 0
	fi
	HFL_LOG_TERMINAL_TIMESTAMPS=1
	HFL_LOG_SESSION_MESSAGES=0
	HFL_LOG_CAPTURE_STDOUT=1
	export HFL_LOG_TERMINAL_TIMESTAMPS HFL_LOG_SESSION_MESSAGES \
		HFL_LOG_CAPTURE_STDOUT HFL_LOG_FILE="${LOG_FILE}"
	hfl_logging_configure dev "${LOG_FILE}" "${VERBOSE}"
	LOG_FILE="${HFL_LOG_FILE}"
	hfl_logging_start

	[[ -n "${cmd}" ]] || {
		usage
		exit 2
	}

	if [[ "${restart_force}" -eq 1 && "${cmd}" != "restart" ]]; then
		die "--force is only valid with restart" 2
	fi
	if [[ "${HFL_ONLY_DOWN}" -eq 1 && "${cmd}" != "down" ]]; then
		die "--hfl-only is only valid with down" 2
	fi
	if [[ -n "${DEV_PUBLIC_URL}${DEV_ADMIN_PUBLIC_URL}" \
		&& "${cmd}" != "up" && "${cmd}" != "restart" ]]; then
		die "--public-url and --admin-public-url are only valid with up or restart" 2
	fi
	if [[ -n "${CLEAN_SCOPE}" && "${cmd}" != "clean" ]]; then
		die "clean scope options are only valid with clean" 2
	fi
	if [[ "${CLEAN_YES}" -eq 1 && "${cmd}" != "clean" ]]; then
		die "--yes is only valid with clean" 2
	fi

	local title="HyperFileLens Development Stack"
	case "${cmd}" in
	down) title="HyperFileLens Development Stack Shutdown" ;;
	status) title="HyperFileLens Development Stack Status" ;;
	doctor) title="HyperFileLens Development Environment Doctor" ;;
	smoke) title="HyperFileLens Development Smoke Test" ;;
	clean) title="HyperFileLens Development Cleanup" ;;
	esac
	hfl_print_banner "${title}"
	if [[ "${cmd}" == "up" || "${cmd}" == "restart" ]]; then
		print_dev_target
	fi

	case "${cmd}" in
	up) cmd_up ;;
	down) cmd_down ;;
	restart) cmd_restart "${restart_force}" ;;
	status) cmd_status ;;
	doctor) cmd_doctor ;;
	smoke) cmd_smoke ;;
	clean) cmd_clean ;;
	esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
	trap 'rc=$?; cleanup_agent_compose_overlay; hfl_logging_finish "${rc}"' EXIT
	trap 'exit 130' INT TERM
	main "$@"
fi
