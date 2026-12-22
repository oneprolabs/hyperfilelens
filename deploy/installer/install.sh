#!/usr/bin/env bash
# HyperFileLens release package control (install / lifecycle / upgrade).
# Layout: <package-root>/install.sh  →  runtime install dir: /opt/hyperfilelens
set -euo pipefail

INSTALLER_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${HFL_COMPOSE_RUNTIME_FILE:-}" ]]; then
	COMPOSE_RUNTIME_FILE="${HFL_COMPOSE_RUNTIME_FILE}"
elif [[ -f "${INSTALLER_SCRIPT_DIR}/compose-runtime.sh" ]]; then
	# Source-tree layout.
	COMPOSE_RUNTIME_FILE="${INSTALLER_SCRIPT_DIR}/compose-runtime.sh"
else
	# Release layout. Keeping the helper in payload/ lets an older installer
	# carry it forward while applying the first compatibility upgrade.
	COMPOSE_RUNTIME_FILE="${INSTALLER_SCRIPT_DIR}/payload/runtime/compose-runtime.sh"
fi
[[ -f "${COMPOSE_RUNTIME_FILE}" ]] || { printf 'ERROR: missing Compose runtime helper: %s\n' "${COMPOSE_RUNTIME_FILE}" >&2; exit 1; }
# shellcheck disable=SC1090
source "${COMPOSE_RUNTIME_FILE}"

INSTALL_DIR="/opt/hyperfilelens"
INSTALL_COMPLETE_MARKER="${INSTALL_DIR}/.install-complete"
INSTALL_IN_PROGRESS_MARKER="${INSTALL_DIR}/.install-in-progress"
SOURCELENS_INSTALL_DIR="${SOURCELENS_INSTALL_DIR:-${INSTALL_DIR}/sourcelens}"
HFL_BRIDGE_NETWORK="hyperfilelens-bridge"
UPGRADE_TMP="${INSTALL_DIR}/upgrade_tmp"
UPGRADE_YES=0
LANG_PACK_COMPOSE_FILE="docker-compose.yml"
LOG_FILE="${HFL_LOG_FILE:-}"
VERBOSE="${HFL_LOG_VERBOSE:-0}"
PRINT_CONFIG=0
SESSION_STARTED=0
SESSION_ACTION="operation"
INTERACTIVE_SESSION=0
declare -a SESSION_WARNINGS=()
declare -a OWNED_INSTALLATION_CONTAINER_IDS=()
declare -a RETAINED_INSTALLATION_IMAGES=()
MANAGED_BRIDGE_NETWORK_REMOVED=0
INSTALLATION_IMAGES_REMOVED=0
INSTALLATION_IMAGES_RETAINED=0
PUBLIC_HOST="${HFL_PUBLIC_HOST:-}"
PUBLIC_URL="${HFL_PUBLIC_URL:-}"
ADMIN_PUBLIC_URL="${HFL_ADMIN_PUBLIC_URL:-}"
RUNTIME_ENV_FILE="${HFL_RUNTIME_ENV_FILE:-}"
SHOW_GENERATED_CREDENTIALS="${HFL_SHOW_GENERATED_CREDENTIALS:-auto}"
UPGRADE_RECOVERY_ARMED=0
UPGRADE_HFL_WAS_RUNNING=0
UPGRADE_SOURCELENS_WAS_RUNNING=0
UPGRADE_PREVIOUS_COLOR=""
UPGRADE_LEGACY_API_CID=""
UPGRADE_TARGET_COLOR=""
UPGRADE_TARGET_VERSION=""
UPGRADE_BACKUP_DIR=""
SOURCELENS_MAINTENANCE_ARMED=0
SOURCELENS_PROXY_GATE_ARMED=0
SOURCELENS_UPGRADE_STARTED=0
SOURCELENS_GATE_ADOPTION_SOURCE=""
UPGRADE_HFL_COMMITTED=0
UPGRADE_HFL_CUTOVER_ATTEMPTED=0
UPGRADE_SERIALIZE_BILLING_API=0
UPGRADE_EXCLUSIVE_REQUIRED=0
UPGRADE_EXCLUSIVE_MIGRATION_STARTED=0
UPGRADE_ARTIFACT_SHA256="${HFL_UPGRADE_ARTIFACT_SHA256:-}"
UPGRADE_TRANSACTION_DIR=""
UPGRADE_TRANSACTION_PHASE=""
UPGRADE_TRANSACTION_INITIALIZED=0
INSTALLER_LOCK_ACQUIRED=0
DRAINED_WS_INSTANCES=""
LOCAL_PLATFORM_AGENT_INSTALL_DIR="/opt/hyperfilelens-agent/bin"
LOCAL_PLATFORM_AGENT_DATA_DIR="/opt/hyperfilelens-agent"
LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR="/opt/hyperfilelens-agent"
LOCAL_PLATFORM_AGENT_LEGACY_DATA_DIR="/var/lib/hyperfilelens-agent"
LOCAL_PLATFORM_AGENT_SYSTEMD_UNIT_FILE="/etc/systemd/system/hyperfilelens-agent.service"
LOCAL_PLATFORM_LENSNODE_ENV_FILE="${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/lensnode.env"
LOCAL_PLATFORM_LEGACY_LENSNODE_ENV_FILE="/etc/hyperfilelens/lensnode.env"
LOCAL_PLATFORM_LENSNODE_COMPOSE_DIR="${LOCAL_PLATFORM_AGENT_DATA_DIR}/runtime/lensnode"
LOCAL_PLATFORM_LEGACY_LENSNODE_COMPOSE_DIR="/etc/hyperfilelens/lensnode"
LOCAL_PLATFORM_LENSNODE_IMAGE="hyperfilelens-sourcelens-lensnode:latest"
LOCAL_PLATFORM_GATEWAY_VERIFIED=0

usage() {
	cat <<'USAGE'
Usage: ./install.sh [command] [options]

When no command is specified, the install command is used.

Commands:
  install             Install HyperFileLens and start all configured services
  start               Start all configured services
  stop                Stop all configured services
  restart             Restart all configured services
  status              Show the installed version, paths, and service status
  backup              Create and verify a managed backup; retain the latest three
  upgrade             Upgrade from another release directory or .tar.gz archive
  uninstall           Completely remove the installer-managed deployment
  manage              Run a Django management command
  platform-gateway    Manage the installer-owned Platform Data Gateway
  lang-pack           Manage optional runtime language packs

Global options:
  --log-file FILE             Write the complete timestamped session log to FILE
                              Default: /opt/hyperfilelens/logs/<command>-<time>-<pid>.log
  --verbose                   Enable detailed logging
  --print-config              Print effective non-secret configuration and exit
  -h, --help                  Show this help and exit

Install options:
  --with-sourcelens           Install bundled SourceLens when available (default)
  --hfl-only                  Install HyperFileLens without bundled SourceLens
  --yes                       Non-interactive compatibility option
  --direct-host HOST          Hostname or IP address used in local access URLs
  --public-url URL            Canonical browser URL for the tenant console
  --admin-public-url URL      Canonical browser URL for the Admin Console
  --runtime-env-file FILE     Apply staged Turnstile settings from a root-only file

Upgrade options:
  --from PATH                 Release directory or .tar.gz archive (required)
  --with-sourcelens           Upgrade bundled SourceLens when available (default)
  --hfl-only                  Upgrade HyperFileLens without upgrading SourceLens
  --remove-sourcelens         Remove the installed bundled SourceLens runtime
  --purge-sourcelens-data     Also remove SourceLens data with --remove-sourcelens
  --yes                       Continue when the target and installed versions match
  --direct-host HOST          Hostname or IP address used in local access URLs
  --public-url URL            Canonical browser URL for the tenant console
  --admin-public-url URL      Canonical browser URL for the Admin Console
  --runtime-env-file FILE     Apply staged Turnstile settings from a root-only file

  Upgrade creates and verifies a managed backup before modifying the deployment.
  It retains the latest three valid backup sets and removes temporary upgrade
  files after a successful Blue/Green cutover.

Uninstall options:
  --keep-data                 Remove all managed runtime components while retaining
                              configuration, business data, backups, and logs
  --purge-all                 Compatibility alias for the default complete removal

  Selective compatibility options:
    --with-sourcelens         Remove HFL and bundled SourceLens runtime components
    --purge-sourcelens-data   Remove bundled SourceLens data
    --purge-media             Remove published Agent and Gateway artifacts
    --purge-config            Remove .env
    --purge-data              Remove business data

  Complete removal deletes HFL, bundled SourceLens, the installer-managed local
  Platform Data Gateway, configuration, data, backups, logs, and the installation
  directory.

  Host Docker CE, Docker Compose, and independently managed workloads are never
  removed. To retain an uninstall log, set --log-file to a path outside
  /opt/hyperfilelens.

  Selective compatibility options retain their previous limited cleanup behavior
  when used without --keep-data or --purge-all.

Platform Data Gateway actions:
  ensure                      Deploy or repair the local Platform Data Gateway
  verify [options]            Verify the local Platform Data Gateway without changes
    --timeout SECONDS         Wait up to 180 seconds by default (maximum 900)
    --required                Fail when automatic Gateway deployment is disabled

Management action:
  COMMAND [ARGS...]           Run a Django management command in the active API service

Language pack actions:
  install --id PACK_ID        Install a language pack bundled with this release
  install --file PATH         Validate and install a language-pack .tar.gz archive
  list                        List installed language packs
  uninstall PACK_ID           Uninstall a language pack and keep it disabled
  remove PACK_ID              Compatibility alias for uninstall

Examples:
  Install HyperFileLens:
    sudo ./install.sh

  Show deployment status:
    sudo ./install.sh status

  Restart all configured services:
    sudo ./install.sh restart

  Create a managed backup:
    sudo ./install.sh backup

  Upgrade from a release package:
    sudo ./install.sh upgrade --from /path/to/hyperfilelens-0.2.1-ee.tar.gz

  Completely remove the managed deployment:
    sudo ./install.sh uninstall

  Remove runtime components and retain persistent state:
    sudo ./install.sh uninstall --keep-data

  Compatibility form of complete removal:
    sudo ./install.sh uninstall --purge-all

  Install a bundled language pack:
    sudo ./install.sh lang-pack install --id zh-hans

  Install a language-pack archive:
    sudo ./install.sh lang-pack install --file /path/to/hyperfilelens-lang-fr-0.1.0.tar.gz

  List installed language packs:
    sudo ./install.sh lang-pack list

  Uninstall a language pack:
    sudo ./install.sh lang-pack uninstall zh-hans
USAGE
}

hfl_now() {
	date -u +%Y-%m-%dT%H:%M:%S.000Z 2>/dev/null || date -u +%Y-%m-%dT%H:%M:%SZ
}

hfl_finish_sentence() {
	local msg="$*"
	msg="${msg%"${msg##*[![:space:]]}"}"
	case "${msg}" in
	*.|*.?|*!) printf '%s' "${msg}" ;;
	*) printf '%s.' "${msg}" ;;
	esac
}

hfl_terminal_color_enabled() {
	local stream="${1:-stderr}" fd
	[[ "${HFL_COLOR:-auto}" != "0" && -z "${NO_COLOR:-}" ]] || return 1
	[[ "${TERM:-}" != "dumb" ]] || return 1
	case "${stream}" in
		stdout)
			if [[ -t 3 ]]; then fd=3; else fd=1; fi
			;;
		*)
			if [[ -t 4 ]]; then fd=4; else fd=2; fi
			;;
	esac
	[[ -t "${fd}" ]]
}

hfl_color_level() {
	local level="$1" stream="${2:-stderr}"
	if ! hfl_terminal_color_enabled "${stream}"; then
		printf '%s' "${level}"
		return 0
	fi
	case "${level}" in
		'....') printf '\033[38;5;141m%s\033[0m' "${level}" ;;
		'INFO ') printf '\033[38;5;214m%s\033[0m' "${level}" ;;
		' OK ') printf '\033[38;5;114m%s\033[0m' "${level}" ;;
		WARN) printf '\033[38;5;214m%s\033[0m' "${level}" ;;
		FAIL) printf '\033[38;5;203m%s\033[0m' "${level}" ;;
		SKIP) printf '\033[38;5;183m%s\033[0m' "${level}" ;;
		DEBUG) printf '\033[38;5;245m%s\033[0m' "${level}" ;;
		*) printf '%s' "${level}" ;;
	esac
}

log() { printf '[%s] %s\n' "$(hfl_color_level 'INFO ')" "$(hfl_finish_sentence "$*")" >&2; }
step() { printf '[%s] %s\n' "$(hfl_color_level '....')" "$(hfl_finish_sentence "$*")" >&2; }
ok() { printf '[%s] %s\n' "$(hfl_color_level ' OK ')" "$(hfl_finish_sentence "$*")" >&2; }
skip() { printf '[%s] %s\n' "$(hfl_color_level 'SKIP')" "$(hfl_finish_sentence "$*")" >&2; }
warn() {
	local message
	message="$(hfl_finish_sentence "$*")"
	SESSION_WARNINGS+=("${message}")
	printf '[%s] %s\n' "$(hfl_color_level WARN)" "${message}" >&2
}
debug() { [[ "${VERBOSE}" == "1" ]] && printf '[%s] %s\n' "$(hfl_color_level DEBUG)" "$(hfl_finish_sentence "$*")" >&2 || true; }
die() { local message=$1 code=${2:-1}; printf '[%s] %s\n' "$(hfl_color_level FAIL)" "$(hfl_finish_sentence "${message}")" >&2; exit "${code}"; }

timestamp_log_stream() {
	local log_file=$1 line timestamp
	local TZ=UTC
	export TZ
	# Strip all CSI terminal controls (colour, cursor movement, erase-line)
	# from durable logs while preserving the original stream on the terminal.
	sed $'s/\033\[[0-9;?]*[ -/]*[@-~]//g' | while IFS= read -r line || [[ -n "${line}" ]]; do
		printf -v timestamp '%(%Y-%m-%dT%H:%M:%S.000Z)T' -1
		printf '[%s] %s\n' "${timestamp}" "${line}"
	done >>"${log_file}"
}

capture_log_stream() {
	local log_file=$1 console_fd=$2
	# Preserve live curl/Docker carriage-return progress on the terminal while
	# writing stable, timestamped lines to the durable session log.
	tee "/dev/fd/${console_fd}" \
		| tr '\r' '\n' \
		| timestamp_log_stream "${log_file}"
}

configure_logging() {
	local action=${1:-operation} safe_action stamp
	case "${action}" in
	install | backup | start | stop | restart | status | manage | platform-gateway | uninstall | upgrade | lang-pack)
		safe_action="${action}"
		;;
	*) safe_action=operation ;;
	esac
	if [[ "${HFL_PARENT_LOGGING:-0}" == "1" ]]; then
		[[ "${HFL_ONLINE_CHILD:-0}" == "1" \
			&& -n "${LOG_FILE}" && -f "${LOG_FILE}" && ! -L "${LOG_FILE}" ]] \
			|| die "parent session did not provide a valid log file"
		return 0
	fi
	stamp="$(date -u +%Y%m%dT%H%M%SZ)"
	if [[ -z "${LOG_FILE}" ]]; then
		LOG_FILE="${INSTALL_DIR}/logs/${safe_action}-${stamp}-$$.log"
	fi
	if ! mkdir -p "$(dirname "${LOG_FILE}")" 2>/dev/null \
		|| [[ -L "${LOG_FILE}" ]] \
		|| ! touch "${LOG_FILE}" 2>/dev/null \
		|| ! chmod 600 "${LOG_FILE}" 2>/dev/null; then
		LOG_FILE="$(mktemp "${TMPDIR:-/tmp}/hyperfilelens-${safe_action}-${stamp}-XXXXXX.log")"
	fi
	chmod 600 "${LOG_FILE}"
	exec 3>&1
	exec 4>&2
	exec > >(capture_log_stream "${LOG_FILE}" 3) \
		2> >(capture_log_stream "${LOG_FILE}" 4)
}

print_banner() {
	local title=$1
	[[ "${HFL_NO_BANNER:-0}" != "1" ]] || return 0
	if hfl_terminal_color_enabled stdout; then
		printf '\033[1;35m'
	fi
	cat <<'BANNER'
 _   _                       _____ _ _      _
| | | |_   _ _ __   ___ _ __|  ___(_) | ___| |    ___ _ __  ___
| |_| | | | | '_ \ / _ \ '__| |_  | | |/ _ \ |   / _ \ '_ \/ __|
|  _  | |_| | |_) |  __/ |  |  _| | | |  __/ |__|  __/ | | \__ \
|_| |_|\__, | .__/ \___|_|  |_|   |_|_|\___|_____\___|_| |_|___/
       |___/|_|            INSTALLER
BANNER
	if hfl_terminal_color_enabled stdout; then
		printf '\033[0m'
	fi
	printf '\n%s\n%s\n' "${title}" '----------------------------------------------------------------'
}

print_section() { printf '\n%s\n' "$1"; }
print_value() {
	local label=$1 value=${2:-}
	[[ -n "${value}" ]] || return 0
	printf '  %-14s %s\n' "${label}" "${value}"
}

print_management_value() {
	local label=$1 value=${2:-}
	[[ -n "${value}" ]] || return 0
	printf '  %-15s %s\n' "${label}" "${value}"
}

print_status_value() {
	local label=$1 value=${2:-}
	[[ -n "${value}" ]] || return 0
	printf '  %-17s %s\n' "${label}" "${value}"
}

print_spaced_section() { printf '\n%s\n\n' "$1"; }

print_result() {
	printf '\n%s\n%s\n%s\n' \
		'================================================================' "$1" \
		'================================================================'
}

online_console_enabled() {
	[[ "${HFL_ONLINE_CHILD:-0}" == "1" \
		&& -n "${HFL_ONLINE_CONSOLE_MARKER:-}" ]]
}

online_console_line() {
	online_console_enabled || return 0
	printf '%s%s\n' "${HFL_ONLINE_CONSOLE_MARKER}" "${1:-}"
}

online_console_section() {
	online_console_line
	online_console_line "$1"
}

online_console_block() {
	local line
	while IFS= read -r line || [[ -n "${line}" ]]; do
		online_console_line "${line}"
	done
}

print_warning_summary() {
	[[ ${#SESSION_WARNINGS[@]} -gt 0 ]] || return 0
	local message
	print_section "Warnings"
	for message in "${SESSION_WARNINGS[@]}"; do
		printf '  - %s\n' "${message}"
	done
}

finish_session() {
	local rc=${1:-$?}
	trap - EXIT
	if [[ "${SESSION_STARTED}" -eq 1 ]]; then
		SESSION_STARTED=0
		if [[ "${rc}" -eq 0 ]]; then
			if [[ "${SESSION_ACTION}" != "status" ]]; then
				ok "HyperFileLens ${SESSION_ACTION} completed"
			fi
		else
			printf '[FAIL] HyperFileLens %s exited with status %s.\n' "${SESSION_ACTION}" "${rc}" >&2
			printf '       Full log: %s\n' "${LOG_FILE}" >&2
		fi
	fi
	exit "${rc}"
}

cleanup_upgrade_and_finish() {
	local rc=$?
	local recovery_rc=0
	if [[ "${rc}" -ne 0 && "${UPGRADE_TRANSACTION_INITIALIZED}" == "1" ]]; then
		mark_upgrade_transaction_status failed || true
	fi
	if [[ "${rc}" -ne 0 && "${UPGRADE_RECOVERY_ARMED}" == "1" ]]; then
		record_deployment_phase failed "${UPGRADE_PREVIOUS_COLOR:-unknown}" \
			"${UPGRADE_TARGET_COLOR:-unknown}" "${UPGRADE_TARGET_VERSION:-unknown}" || true
		recover_upgrade_services || recovery_rc=$?
	fi
	if [[ "${SOURCELENS_MAINTENANCE_ARMED}" == "1" ]]; then
		if [[ "${recovery_rc}" -eq 0 ]]; then
			clear_sourcelens_maintenance_gate || true
		else
			warn "SourceLens recovery did not become healthy; keeping the maintenance gate until its fail-safe lease expires"
		fi
	fi
	# The Nginx gate has no cache lease. Always disarm its persisted file and
	# reload/restart Nginx when possible, even when application recovery failed.
	if [[ "${SOURCELENS_PROXY_GATE_ARMED}" == "1" ]]; then
		clear_sourcelens_proxy_gate \
			|| warn "SourceLens direct Run gate is disabled on disk, but Nginx could not be refreshed"
	fi
	cleanup_upgrade_tmp
	finish_session "${rc}"
}

recover_upgrade_services() {
	local recovered=1
	warn "upgrade failed after the maintenance window began; attempting best-effort service recovery"
	if exclusive_migration_started && [[ "${UPGRADE_HFL_COMMITTED}" != "1" ]]; then
		# Even a failed migrate command may have committed earlier migrations.
		# Never restart old images against an indeterminate/new representation.
		stop_exclusive_application_writers || true
		warn "Exclusive database migration started; automatic old-image recovery is disabled."
		warn "Application traffic remains stopped. Retry the SAME target release, or restore the verified pre-upgrade database/configuration backup offline."
		warn "Recovery backup: ${UPGRADE_BACKUP_DIR:-$(read_exclusive_migration_state backup_dir)}"
		return 1
	fi
	if [[ "${UPGRADE_SERIALIZE_BILLING_API}" == "1" && "${UPGRADE_HFL_COMMITTED}" != "1" ]]; then
		stop_billing_api_pool "${UPGRADE_TARGET_COLOR}" \
			|| { warn "Candidate API did not stop; refusing to restart the previous billing API."; return 1; }
	fi
	set +e
	if [[ "${UPGRADE_SOURCELENS_WAS_RUNNING}" == "1" ]] && sourcelens_installed; then
		if [[ "${SOURCELENS_UPGRADE_STARTED}" == "1" ]]; then
			sourcelens_compose_with_lifecycle_recovery up -d --no-build --pull never
		else
			# Target SourceLens files may already be staged.  Starting existing
			# containers avoids converging an unchanged live runtime before its
			# independent maintenance/drain phase begins.
			sourcelens_compose start
		fi
		[[ $? -eq 0 ]] || recovered=0
		if [[ "${SOURCELENS_MAINTENANCE_ARMED}" == "1" && "${recovered}" == "1" ]]; then
			wait_for_sourcelens_health
			[[ $? -eq 0 ]] || recovered=0
		fi
	fi
	if [[ "${UPGRADE_HFL_WAS_RUNNING}" == "1" && -f "${ROOT}/.env" ]]; then
		configure_sl_queue_monitor
		local recovery_color
		if [[ ( "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" || "${UPGRADE_SERIALIZE_BILLING_API}" == "1" ) \
			&& "${UPGRADE_HFL_COMMITTED}" != "1" \
			&& "${UPGRADE_PREVIOUS_COLOR}" == legacy \
			&& -n "${UPGRADE_LEGACY_API_CID}" ]]; then
			docker start "${UPGRADE_LEGACY_API_CID}" >/dev/null || recovered=0
		fi
		if [[ "${UPGRADE_HFL_COMMITTED}" == "1" ]]; then
			recovery_color="${UPGRADE_TARGET_COLOR}"
		elif [[ "${UPGRADE_PREVIOUS_COLOR}" != "legacy" ]]; then
			recovery_color="${UPGRADE_PREVIOUS_COLOR}"
		fi
		if [[ "${UPGRADE_HFL_COMMITTED}" != "1" \
			&& "${UPGRADE_PREVIOUS_COLOR}" == "legacy" \
			&& -n "${UPGRADE_LEGACY_API_CID}" \
			&& "$(docker inspect --format '{{.State.Running}}' "${UPGRADE_LEGACY_API_CID}" 2>/dev/null || true)" == "true" ]]; then
			compose_in_root up -d --no-build --pull never --no-recreate postgres redis
			# The pre-upgrade singleton containers still carry the previous image.
			# Starting them preserves one coherent rollback release; `up` would
			# recreate them from the already-staged target image metadata.
			compose_in_root start worker scheduler
			[[ $? -eq 0 ]] || recovered=0
			restore_previous_hfl_color legacy "${UPGRADE_TARGET_COLOR}"
			[[ $? -eq 0 ]] || recovered=0
		elif [[ -n "${recovery_color:-}" ]]; then
			# Files and APP_VERSION already describe the target release.  `up`
			# would therefore recreate the still-valid previous-color containers
			# with the target image and destroy the rollback path.  Start only
			# existing stable/color containers. Before commit, worker and scheduler
			# must also remain on the previous release so API and background code do
			# not run different schema/application contracts.
			compose_in_root start postgres redis
			[[ $? -eq 0 ]] || recovered=0
			compose_color "${recovery_color}" start \
				"api-${recovery_color}" "web-${recovery_color}"
			[[ $? -eq 0 ]] || recovered=0
			ensure_stable_nginx_container
			[[ $? -eq 0 ]] || recovered=0
			if [[ "${UPGRADE_HFL_COMMITTED}" == "1" ]]; then
				if wait_for_services_health "${HFL_HEALTH_TIMEOUT_SECONDS:-600}" postgres redis; then
					start_committed_upgrade_background
					[[ $? -eq 0 ]] || recovered=0
				else
					recovered=0
				fi
			else
				compose_in_root start worker scheduler
				[[ $? -eq 0 ]] || recovered=0
			fi
			if [[ "${UPGRADE_HFL_COMMITTED}" == "1" ]]; then
				render_active_upstreams "${recovery_color}"
				reload_stable_nginx
				[[ $? -eq 0 ]] || recovered=0
				write_active_color "${recovery_color}"
			else
				restore_previous_hfl_color "${recovery_color}" "${UPGRADE_TARGET_COLOR}"
				[[ $? -eq 0 ]] || recovered=0
			fi
		elif [[ "${UPGRADE_PREVIOUS_COLOR}" != "legacy" ]]; then
			recovered=0
		fi
	fi
	set -e
	if [[ "${recovered}" == "1" ]]; then
		if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
			clear_exclusive_migration_state
		fi
		ok "best-effort service recovery command completed; database backups were not restored automatically"
		return 0
	else
		if [[ "${SOURCELENS_UPGRADE_STARTED}" == "1" && -n "${UPGRADE_BACKUP_DIR}" ]]; then
			warn "bundled SourceLens recovery may require restoring sourcelens-postgresql.dump and config-and-data.tar.gz from ${UPGRADE_BACKUP_DIR}"
		fi
		warn "best-effort service recovery was incomplete; inspect container status and the managed backup before manual recovery"
		return 1
	fi
}

print_config() {
	local source_dir
	source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	cat <<EOF
package_root=${source_dir}
install_dir=${INSTALL_DIR}
sourcelens_install_dir=${SOURCELENS_INSTALL_DIR}
upgrade_tmp=${UPGRADE_TMP}
bridge_network=${HFL_BRIDGE_NETWORK}
public_host=${PUBLIC_HOST:-<auto>}
public_url=${PUBLIC_URL:-<none>}
admin_public_url=${ADMIN_PUBLIC_URL:-<none>}
runtime_env_file=$([[ -n "${RUNTIME_ENV_FILE}" ]] && printf '<provided>' || printf '<none>')
show_generated_credentials=${SHOW_GENERATED_CREDENTIALS}
log_file=${LOG_FILE:-<none>}
verbose=${VERBOSE}
EOF
}

# --- Safe path guards ---

safe_normalize_dir() {
	local path=$1
	path="${path%/}"
	[[ -n "${path}" ]] || die "empty path"
	printf '%s' "${path}"
}

safe_assert_absolute() {
	local path=$1 label=${2:-path}
	[[ "${path}" == /* ]] || die "${label} must be an absolute path: ${path}"
	[[ "${path}" != *$'\n'* && "${path}" != *$'\r'* ]] || die "${label} contains invalid characters"
	[[ "${path}" != *".."* ]] || die "${label} must not contain '..': ${path}"
}

safe_assert_path_under_dir() {
	local path=$1 root=$2 label=$3
	safe_assert_absolute "${path}" "${label}"
	root="$(safe_normalize_dir "${root}")"
	path="$(safe_normalize_dir "${path}")"
	[[ "${path}" == "${root}" || "${path}" == "${root}/"* ]] \
		|| die "${label} must stay under ${root}: ${path}"
}

safe_assert_removable_data_dir() {
	local path=$1 root=$2
	safe_assert_path_under_dir "${path}" "${root}" "data path"
	[[ "$(safe_normalize_dir "${path}")" == "$(safe_normalize_dir "${root}")/data" ]] \
		|| die "refusing to remove unexpected data path: ${path}"
}

safe_assert_env_file() {
	local path=$1 root=$2
	root="$(safe_normalize_dir "${root}")"
	[[ "${path}" == "${root}/.env" ]] || die "refusing to remove unexpected env file: ${path}"
}

safe_assert_removable_install_root() {
	local root=$1
	root="$(safe_normalize_dir "${root}")"
	safe_assert_absolute "${root}" "installation root"
	[[ "${root}" == "$(safe_normalize_dir "${INSTALL_DIR}")" \
		&& "${root}" != "/" && "$(basename "${root}")" == "hyperfilelens" ]] \
		|| die "refusing to remove unexpected installation root: ${root}"
	[[ ! -L "${root}" ]] || die "refusing to remove a symbolic-link installation root: ${root}"
	safe_assert_package_root "${root}"
}

safe_assert_package_basename() {
	local name=$1
	[[ "${name}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$ ]] \
		|| die "unsafe release package basename: ${name}"
}

safe_assert_upgrade_package_file() {
	local path=$1
	safe_assert_absolute "${path}" "upgrade package file"
	safe_assert_package_basename "$(basename "${path}")"
	[[ -f "${path}" && ! -L "${path}" ]] \
		|| die "upgrade package is missing or is not a regular file: ${path}"
}

validate_upgrade_archive_layout() {
	local archive=$1
	python3 - "${archive}" <<'PY'
import pathlib
import posixpath
import sys
import tarfile

archive = pathlib.Path(sys.argv[1])
archive_size = archive.stat().st_size
with tarfile.open(archive, mode="r:gz") as package:
    members = package.getmembers()
    if not members or len(members) > 100_000:
        raise SystemExit("upgrade archive is empty or contains too many entries")
    roots = set()
    expanded_size = 0
    for member in members:
        raw = member.name
        path = pathlib.PurePosixPath(raw)
        if (
            not raw
            or path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise SystemExit(f"upgrade archive contains an unsafe path: {raw!r}")
        roots.add(path.parts[0])
        if not (member.isdir() or member.isreg() or member.issym() or member.islnk()):
            raise SystemExit(f"upgrade archive contains an unsupported entry: {raw!r}")
        if member.isreg():
            expanded_size += member.size
        if member.issym() or member.islnk():
            link = member.linkname
            if not link or pathlib.PurePosixPath(link).is_absolute():
                raise SystemExit(f"upgrade archive contains an unsafe link: {raw!r}")
            base = posixpath.dirname(raw) if member.issym() else ""
            resolved = pathlib.PurePosixPath(posixpath.normpath(posixpath.join(base, link)))
            if not resolved.parts or resolved.parts[0] != path.parts[0] or ".." in resolved.parts:
                raise SystemExit(f"upgrade archive link escapes its package root: {raw!r}")
    if len(roots) != 1:
        raise SystemExit("upgrade archive must contain exactly one package root")
    if expanded_size > archive_size * 4 + 4 * 1024**3:
        raise SystemExit("upgrade archive expands beyond the supported disk budget")
PY
}

safe_assert_package_root() {
	local root=$1
	safe_assert_absolute "${root}" "package root"
	[[ -f "${root}/docker-compose.yml" && -f "${root}/MANIFEST.json" ]] \
		|| die "path does not look like a HyperFileLens package root: ${root}"
}

safe_rm_file() {
	local file=$1
	[[ -n "${file}" && "${file}" != "/" ]] || die "refusing to remove unsafe file path"
	rm -f "${file}" || die "failed to remove file: ${file}"
	[[ ! -e "${file}" && ! -L "${file}" ]] || die "file remains after removal: ${file}"
}

safe_rm_dir() {
	local dir=$1
	[[ -n "${dir}" && "${dir}" != "/" ]] || die "refusing to remove unsafe directory path"
	rm -rf "${dir}" || die "failed to remove directory: ${dir}"
	[[ ! -e "${dir}" && ! -L "${dir}" ]] || die "directory remains after removal: ${dir}"
}

remove_installation_files_preserving_data() {
	local entry name
	safe_assert_removable_install_root "${ROOT}"
	step "Removing application files while preserving control-plane data ..."
	while IFS= read -r -d '' entry; do
		name="$(basename "${entry}")"
		case "${name}" in
		.env | .installer.lock | data | backup | logs) continue ;;
		esac
		safe_rm_dir "${entry}"
	done < <(find "${ROOT}" -mindepth 1 -maxdepth 1 -print0)
	ok "Application files removed; configuration, data, backups, and logs were preserved"
}

remove_complete_installation_root() {
	safe_assert_removable_install_root "${ROOT}"
	step "Removing the HyperFileLens installation root ..."
	safe_rm_dir "${ROOT}"
	ok "HyperFileLens installation root removed (${ROOT})"
}

# --- Host / Docker ---

require_root_or_sudo() {
	if [[ "${EUID}" -eq 0 ]]; then
		return 0
	fi
	if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
		return 0
	fi
	die "this operation requires root or passwordless sudo"
}

run_as_root() {
	if [[ "${EUID}" -eq 0 ]]; then
		"$@"
	else
		sudo "$@"
	fi
}

assert_host_os() {
	local id version_id arch
	[[ -f /etc/os-release ]] || die "missing /etc/os-release (Ubuntu 20.04/22.04/24.04 amd64 only)"
	# shellcheck disable=SC1091
	source /etc/os-release
	id="${ID:-}"
	version_id="${VERSION_ID:-}"
	arch="$(uname -m)"
	[[ "${id}" == "ubuntu" && ( "${version_id}" == "20.04" || "${version_id}" == "22.04" || "${version_id}" == "24.04" ) ]] \
		|| die "host must be Ubuntu 20.04, 22.04, or 24.04 (current: ${id:-unknown} ${version_id:-unknown})"
	[[ "${arch}" == "x86_64" ]] || die "host must be amd64/x86_64 (current: ${arch})"
}

docker_engine_version() {
	docker version --format '{{.Server.Version}}' 2>/dev/null || true
}

docker_compose_version() {
	hfl_compose_resolve 2.20.0 || return 1
	printf '%s' "${HFL_COMPOSE_VERSION}"
}

docker_version_ge() {
	python3 - "$1" "$2" <<'PY'
import sys

def parse(v):
    parts = []
    for chunk in v.lstrip("vV").replace("-", ".").split("."):
        num = ""
        for ch in chunk:
            if ch.isdigit():
                num += ch
            else:
                break
        parts.append(int(num or 0))
    return tuple(parts)

try:
    sys.exit(0 if parse(sys.argv[1]) >= parse(sys.argv[2]) else 1)
except Exception:
    sys.exit(1)
PY
}

docker_runtime_ready() {
	local min_version="${1:-24.0.0}"
	command -v docker >/dev/null 2>&1 || return 1
	docker info >/dev/null 2>&1 || return 1
	local engine compose
	engine="$(docker_engine_version)"
	[[ -n "${engine}" ]] || return 1
	docker_version_ge "${engine}" "${min_version}" || return 1
	compose="$(docker_compose_version)"
	[[ -n "${compose}" ]] || return 1
	docker_version_ge "${compose}" "2.20.0" || return 1
	return 0
}

manifest_min_engine_version() {
	python3 - "${ROOT}/MANIFEST.json" <<'PY'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
if not path.is_file():
    print("24.0.0")
    raise SystemExit(0)
data = json.loads(path.read_text(encoding="utf-8"))
host = data.get("host_runtime") or {}
docker = host.get("docker") or {}
print(docker.get("min_engine_version") or "24.0.0")
PY
}

ensure_host_docker() {
	local root=$1
	local min_version installer
	assert_host_os
	require_root_or_sudo
	min_version="$(manifest_min_engine_version)"
	installer="${root}/payload/media/gateway-bootstrap/gateway-install-docker-ubuntu-amd64.sh"
	[[ -x "${installer}" ]] || die "release package is missing the offline Docker installer"
	# The helper normally preserves a healthy sidecar. This installer owns the
	# local Gateway and must refresh its URL, credentials, and image together.
	run_as_root env \
		HFL_GATEWAY_BOOTSTRAP_BASE="file://${root}/payload/media/gateway-bootstrap" \
		HFL_INSECURE_TLS=0 HFL_DOCKER_MIN_ENGINE="${min_version}" \
		bash "${installer}"
	docker_runtime_ready "${min_version}" || die "Docker post-install self-check failed"
}

upgrade_host_docker_from_source() {
	local source_root=$2
	ensure_host_docker "${source_root}"
}

# --- Package layout ---

resolve_source_root() {
	local dir
	dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	[[ -f "${dir}/docker-compose.yml" ]] || die "release package root not found (missing docker-compose.yml)"
	printf '%s' "${dir}"
}

materialize_to_install_dir() {
	local source=$1
	local tls_state
	source="$(safe_normalize_dir "${source}")"
	INSTALL_DIR="$(safe_normalize_dir "${INSTALL_DIR}")"
	if [[ "${source}" == "${INSTALL_DIR}" ]]; then
		if [[ "${SESSION_ACTION}" != "status" ]]; then
			log "already in install directory ${INSTALL_DIR}"
		fi
		return 0
	fi
	step "Copying release package ${source} -> ${INSTALL_DIR} ..."
	require_root_or_sudo
	run_as_root mkdir -p "${INSTALL_DIR}"
	tls_state="$(tls_pair_state "${INSTALL_DIR}/deploy/nginx/certs")"
	[[ "${tls_state}" != "incomplete" ]] \
		|| die "existing TLS certificate pair is incomplete under ${INSTALL_DIR}/deploy/nginx/certs"
	if command -v rsync >/dev/null 2>&1; then
		local -a rsync_args=(
			-a
			-H
			--checksum
			--delete
			--exclude '.env'
			--exclude '.installer.lock'
			--exclude 'data/'
			--exclude 'backup/'
			--exclude 'logs/'
			--exclude 'upgrade_tmp/'
			--exclude 'deploy/upgrades/'
			--exclude 'deploy/blue-green/exclusive-migration.json'
			--exclude '.install-complete*'
			--exclude '.install-in-progress*'
		)
		if [[ "${tls_state}" == "complete" ]]; then
			rsync_args+=(--exclude 'deploy/nginx/certs/')
			log "Preserving existing TLS certificate directory"
		fi
		run_as_root rsync "${rsync_args[@]}" "${source}/" "${INSTALL_DIR}/"
	else
		die "rsync is required to copy the release package to ${INSTALL_DIR}"
	fi
	log "Copy complete"
}

acquire_installation_lock() {
	[[ "${INSTALLER_LOCK_ACQUIRED}" -eq 0 ]] || return 0
	command -v flock >/dev/null 2>&1 || die "flock is required for serialized installation operations"
	mkdir -p "${ROOT}"
	# shellcheck disable=SC3045
	exec {HFL_INSTALLER_LOCK_FD}>"${ROOT}/.installer.lock"
	flock -n "${HFL_INSTALLER_LOCK_FD}" \
		|| die "another HyperFileLens installer operation is already running"
	INSTALLER_LOCK_ACQUIRED=1
}

init_install_root() {
	local source
	case "${SESSION_ACTION}" in
	status | stop | manage | uninstall) ;;
	*)
		[[ ! -e "${INSTALL_DIR}/deploy/blue-green/exclusive-migration.json" \
			&& ! -L "${INSTALL_DIR}/deploy/blue-green/exclusive-migration.json" ]] \
			|| die "An exclusive migration is incomplete; use the same target release's upgrade command, not install/start/restart."
		;;
	esac
	source="$(resolve_source_root)"
	materialize_to_install_dir "${source}"
	ROOT="${INSTALL_DIR}"
	safe_assert_package_root "${ROOT}"
	acquire_installation_lock
}

init_existing_install_root() {
	INSTALL_DIR="$(safe_normalize_dir "${INSTALL_DIR}")"
	ROOT="${INSTALL_DIR}"
	safe_assert_package_root "${ROOT}"
	acquire_installation_lock
}

mark_install_in_progress() {
	local temporary
	temporary="$(mktemp "${INSTALL_DIR}/.install-in-progress.XXXXXX")"
	printf 'started_at=%s\n' "$(hfl_now)" >"${temporary}"
	chmod 600 "${temporary}"
	mv -f "${temporary}" "${INSTALL_IN_PROGRESS_MARKER}"
}

mark_install_complete() {
	local version=$1 temporary
	temporary="$(mktemp "${INSTALL_DIR}/.install-complete.XXXXXX")"
	{
		printf 'version=%s\n' "${version}"
		printf 'completed_at=%s\n' "$(hfl_now)"
	} >"${temporary}"
	chmod 600 "${temporary}"
	mv -f "${temporary}" "${INSTALL_COMPLETE_MARKER}"
	safe_rm_file "${INSTALL_IN_PROGRESS_MARKER}"
}

require_docker() {
	command -v docker >/dev/null 2>&1 || die "docker command not found"
	docker info >/dev/null 2>&1 || die "cannot connect to Docker daemon"
	hfl_compose_resolve 2.20.0 \
		|| die "supported Docker Compose command not found; $(hfl_compose_failure_detail 2.20.0)"
	COMPOSE=("${HFL_COMPOSE[@]}")
}

compose_in_root() {
	(
		cd "${ROOT}"
		"${COMPOSE[@]}" --env-file "${ROOT}/.env" -f "${ROOT}/docker-compose.yml" "$@"
	)
}

blue_green_state_dir() { printf '%s' "${ROOT}/deploy/blue-green"; }

active_color_file() { printf '%s' "$(blue_green_state_dir)/active-color"; }

record_deployment_phase() {
	local phase=$1 previous=$2 target=$3 version=$4
	local state_dir="$(blue_green_state_dir)" output temporary
	mkdir -p "${state_dir}"
	output="${state_dir}/deployment-state"
	temporary="${output}.tmp.$$"
	{
		printf 'phase=%s\n' "${phase}"
		printf 'previous_color=%s\n' "${previous}"
		printf 'target_color=%s\n' "${target}"
		printf 'target_version=%s\n' "${version}"
		printf 'updated_at=%s\n' "$(hfl_now)"
	} > "${temporary}"
	mv "${temporary}" "${output}"
}

upgrade_artifact_sha256() {
	local source=$1
	if [[ -f "${source}" ]]; then
		sha256sum "${source}" | awk '{print $1}'
		return
	fi
	[[ -d "${source}" ]] || die "upgrade source is missing: ${source}"
	# Directory upgrades are used by release verification. The canonical
	# manifest identifies the same immutable images, payload and source commits.
	sha256sum "${source}/MANIFEST.json" | awk '{print $1}'
}

initialize_upgrade_transaction() {
	local artifact_sha=$1 version=$2
	[[ "${artifact_sha}" =~ ^[0-9a-fA-F]{64}$ ]] \
		|| die "upgrade artifact has an invalid SHA-256"
	UPGRADE_ARTIFACT_SHA256="$(printf '%s' "${artifact_sha}" | tr 'A-F' 'a-f')"
	artifact_sha="${UPGRADE_ARTIFACT_SHA256}"
	UPGRADE_TRANSACTION_DIR="${ROOT}/deploy/upgrades/${artifact_sha}"
	mkdir -p "${UPGRADE_TRANSACTION_DIR}"
	chmod 700 "${ROOT}/deploy/upgrades" "${UPGRADE_TRANSACTION_DIR}"
	if [[ -f "${UPGRADE_TRANSACTION_DIR}/state" ]]; then
		local recorded_sha recorded_version
		validate_upgrade_transaction_state || return $?
		chmod 600 "${UPGRADE_TRANSACTION_DIR}/state"
		recorded_sha="$(read_upgrade_transaction_value artifact_sha256)"
		recorded_version="$(read_upgrade_transaction_value target_version)"
		[[ "${recorded_sha}" == "${artifact_sha}" && "${recorded_version}" == "${version}" ]] \
			|| die "upgrade transaction identity does not match the target package"
		UPGRADE_TRANSACTION_PHASE="$(read_upgrade_transaction_value phase)"
		log "Resuming upgrade transaction ${artifact_sha:0:12} from ${UPGRADE_TRANSACTION_PHASE:-validated}"
	else
		UPGRADE_TRANSACTION_PHASE=validated
		write_upgrade_transaction_state active validated ""
	fi
	UPGRADE_TRANSACTION_INITIALIZED=1
}

validate_upgrade_transaction_state() {
	local state="${UPGRADE_TRANSACTION_DIR}/state"
	[[ -f "${state}" && ! -L "${state}" ]] \
		|| die "upgrade transaction state is missing or unsafe"
	python3 - "${state}" "${ROOT}/backup" <<'PY'
import pathlib
import re
import sys

state = pathlib.Path(sys.argv[1])
backup_root = pathlib.Path(sys.argv[2])
expected = {
    "artifact_sha256",
    "target_version",
    "status",
    "phase",
    "backup_dir",
    "updated_at",
}
values = {}
for line in state.read_text(encoding="utf-8").splitlines():
    if "=" not in line:
        raise SystemExit("upgrade transaction state contains a malformed entry")
    key, value = line.split("=", 1)
    if key not in expected or key in values:
        raise SystemExit("upgrade transaction state has unexpected or duplicate fields")
    values[key] = value
if set(values) != expected:
    raise SystemExit("upgrade transaction state is incomplete")
if not re.fullmatch(r"[0-9a-f]{64}", values["artifact_sha256"]):
    raise SystemExit("upgrade transaction state has an invalid artifact identity")
if not re.fullmatch(
    r"(?:[0-9]+\.[0-9]+\.[0-9]+|main-[0-9a-f]{7})",
    values["target_version"],
):
    raise SystemExit("upgrade transaction state has an invalid target version")
if values["status"] not in {"active", "failed", "complete"}:
    raise SystemExit("upgrade transaction state has an invalid status")
phases = {
    "validated",
    "preflight_complete",
    "backup_complete",
    "images_loaded",
    "background_paused",
    "migrated",
    "candidate_ready",
    "hfl_switched",
    "sourcelens_complete",
    "gateway_verified",
    "complete",
}
if values["phase"] not in phases:
    raise SystemExit("upgrade transaction state has an invalid phase")
backup_dir = values["backup_dir"]
if backup_dir:
    path = pathlib.Path(backup_dir)
    if path.parent != backup_root or not re.fullmatch(
        r"upgrade-[0-9]{8}-[0-9]{6}", path.name
    ):
        raise SystemExit("upgrade transaction state has an invalid backup path")
if not re.fullmatch(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z",
    values["updated_at"],
):
    raise SystemExit("upgrade transaction state has an invalid update time")
PY
}

bind_upgrade_sourcelens_options() {
	local requested="$1 $2 $3" status=$4 recorded
	local options_file="${UPGRADE_TRANSACTION_DIR}/sourcelens-options"
	if [[ -e "${options_file}" || -L "${options_file}" ]]; then
		[[ -f "${options_file}" && ! -L "${options_file}" ]] || die "The SourceLens upgrade options record is invalid."
		recorded="$(cat -- "${options_file}")" || return 1
		[[ "${recorded}" == "${requested}" ]] \
			|| die "SourceLens options differ from the original upgrade. Retry with the original options; use a separate operation to change SourceLens."
	elif [[ "${status}" == "complete" ]]; then
		[[ "${requested}" == "-1 0 0" ]] \
			|| die "This completed upgrade did not record SourceLens options. Use a separate operation to change SourceLens."
	elif [[ -e "${UPGRADE_TRANSACTION_DIR}/hfl-committed" ]]; then
		die "The committed upgrade did not record SourceLens options. Verify the original SourceLens operation before continuing recovery."
	else
		(umask 077; printf '%s\n' "${requested}" >"${options_file}.tmp") && mv -f -- "${options_file}.tmp" "${options_file}"
	fi
}

preflight_and_bind_upgrade_sourcelens_options() {
	local mode=$1 remove=$2 purge=$3 status=$4
	if [[ "${remove}" -eq 1 ]]; then
		preflight_upgrade_sourcelens_removal "${purge}" || die "SourceLens removal preflight failed."
	fi
	bind_upgrade_sourcelens_options "${mode}" "${remove}" "${purge}" "${status}"
}

read_upgrade_transaction_value() {
	local key=$1 state="${UPGRADE_TRANSACTION_DIR}/state"
	[[ -f "${state}" ]] || return 0
	grep -E "^${key}=" "${state}" 2>/dev/null | head -1 | cut -d= -f2- || true
}

write_upgrade_transaction_state() {
	local status=$1 phase=$2 backup_dir=${3:-}
	local output="${UPGRADE_TRANSACTION_DIR}/state" temporary="${UPGRADE_TRANSACTION_DIR}/state.tmp.$$"
	case "${status}" in active | failed | complete) ;; *) die "invalid upgrade transaction status: ${status}" ;; esac
	case "${phase}" in
	validated | preflight_complete | backup_complete | images_loaded | background_paused | migrated | candidate_ready | hfl_switched | sourcelens_complete | gateway_verified | complete) ;;
	*) die "invalid upgrade transaction phase: ${phase}" ;;
	esac
	[[ -n "${backup_dir}" ]] || backup_dir="$(read_upgrade_transaction_value backup_dir)"
	if [[ -n "${backup_dir}" ]]; then
		[[ "$(dirname -- "${backup_dir}")" == "${ROOT}/backup" \
			&& "$(basename -- "${backup_dir}")" =~ ^upgrade-[0-9]{8}-[0-9]{6}$ ]] \
			|| die "invalid upgrade transaction backup path: ${backup_dir}"
	fi
	{
		printf 'artifact_sha256=%s\n' "${UPGRADE_ARTIFACT_SHA256}"
		printf 'target_version=%s\n' "${UPGRADE_TARGET_VERSION}"
		printf 'status=%s\n' "${status}"
		printf 'phase=%s\n' "${phase}"
		printf 'backup_dir=%s\n' "${backup_dir}"
		printf 'updated_at=%s\n' "$(hfl_now)"
	} >"${temporary}"
	chmod 600 "${temporary}"
	mv "${temporary}" "${output}"
	UPGRADE_TRANSACTION_PHASE="${phase}"
}

record_upgrade_transaction_phase() {
	write_upgrade_transaction_state active "$1" "${2:-}"
}

mark_upgrade_transaction_status() {
	write_upgrade_transaction_state "$1" "${UPGRADE_TRANSACTION_PHASE:-validated}" ""
}

reusable_upgrade_backup() {
	local backup_dir backup_name
	backup_dir="$(read_upgrade_transaction_value backup_dir)"
	backup_name="$(basename -- "${backup_dir:-.}")"
	[[ "$(dirname -- "${backup_dir:-.}")" == "${ROOT}/backup" \
		&& "${backup_name}" =~ ^upgrade-[0-9]{8}-[0-9]{6}$ \
		&& -d "${backup_dir}" && ! -L "${backup_dir}" \
		&& -s "${backup_dir}/backup-manifest.json" ]] || return 1
	python3 - "${backup_dir}" <<'PY' || return 1
import hashlib
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
manifest = json.loads(
    (root / "backup-manifest.json").read_text(encoding="utf-8")
)
if manifest.get("complete") is not True:
    raise SystemExit(1)
files = manifest.get("files") or []
if not files:
    raise SystemExit(1)
for item in files:
    name = str(item.get("name") or "")
    if not name or pathlib.PurePath(name).name != name:
        raise SystemExit(1)
    path = root / name
    if not path.is_file() or path.stat().st_size != int(item.get("size", -1)):
        raise SystemExit(1)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != item.get("sha256"):
        raise SystemExit(1)
PY
	printf '%s' "${backup_dir}"
}

exclusive_migration_state_file() {
	printf '%s/deploy/blue-green/exclusive-migration.json' "${ROOT}"
}

read_exclusive_migration_state() {
	python3 - "$(exclusive_migration_state_file)" "${ROOT}/backup" "$1" <<'PY'
import json
import pathlib
import re
import sys

path, backup_root = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
if path.is_symlink() or not path.is_file():
    raise SystemExit("Exclusive migration state is missing or unsafe.")
state = json.loads(path.read_text(encoding="utf-8"))
keys = {"schema", "artifact_sha256", "target_version", "previous_color", "target_color", "legacy_api_cid", "backup_dir", "stage"}
if set(state) != keys or state["schema"] != 1:
    raise SystemExit("Invalid exclusive migration state schema.")
if not re.fullmatch(r"[0-9a-f]{64}", str(state["artifact_sha256"])):
    raise SystemExit("Invalid exclusive migration artifact.")
if not re.fullmatch(r"(?:[0-9]+\.[0-9]+\.[0-9]+|main-[0-9a-f]{7})", str(state["target_version"])):
    raise SystemExit("Invalid exclusive migration version.")
if state["previous_color"] not in {"blue", "green", "legacy"} or state["target_color"] not in {"blue", "green"}:
    raise SystemExit("Invalid exclusive migration colors.")
if state["legacy_api_cid"] and not re.fullmatch(r"[0-9a-f]{12,64}", state["legacy_api_cid"]):
    raise SystemExit("Invalid legacy API identity.")
backup = pathlib.Path(state["backup_dir"])
if backup.parent != backup_root or not re.fullmatch(r"upgrade-[0-9]{8}-[0-9]{6}", backup.name):
    raise SystemExit("Invalid exclusive migration backup.")
if state["stage"] not in {"prepared", "migration_started"}:
    raise SystemExit("Invalid exclusive migration stage.")
print(state[sys.argv[3]])
PY
}

write_exclusive_migration_state() {
	local stage=$1
	if [[ -e "$(exclusive_migration_state_file)" || -L "$(exclusive_migration_state_file)" ]]; then
		[[ "$(read_exclusive_migration_state artifact_sha256)" == "${UPGRADE_ARTIFACT_SHA256}" \
			&& "$(read_exclusive_migration_state target_version)" == "${UPGRADE_TARGET_VERSION}" \
			&& "$(read_exclusive_migration_state backup_dir)" == "${UPGRADE_BACKUP_DIR}" ]] \
			|| die "Refusing to overwrite another exclusive migration's recovery state."
		if [[ "${stage}" == prepared ]] && exclusive_migration_started; then
			die "Refusing to downgrade the exclusive migration safety fence."
		fi
	fi
	mkdir -p "$(dirname "$(exclusive_migration_state_file)")"
	python3 - "$(exclusive_migration_state_file)" \
		"${UPGRADE_ARTIFACT_SHA256}" "${UPGRADE_TARGET_VERSION}" \
		"${UPGRADE_PREVIOUS_COLOR}" "${UPGRADE_TARGET_COLOR}" \
		"${UPGRADE_LEGACY_API_CID}" "${UPGRADE_BACKUP_DIR}" "${stage}" <<'PY'
import json
import os
import pathlib
import sys
import tempfile

path = pathlib.Path(sys.argv[1])
state = dict(zip(
    ("artifact_sha256", "target_version", "previous_color", "target_color", "legacy_api_cid", "backup_dir", "stage"),
    sys.argv[2:],
))
state["schema"] = 1
fd, temporary = tempfile.mkstemp(prefix=".exclusive-migration-", dir=path.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(state, output)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY
}

clear_exclusive_migration_state() {
	local state
	state="$(exclusive_migration_state_file)"
	[[ ! -e "${state}" && ! -L "${state}" ]] || safe_rm_file "${state}"
}

exclusive_migration_started() {
	[[ "${UPGRADE_EXCLUSIVE_MIGRATION_STARTED}" == "1" ]] && return 0
	local state stage
	state="$(exclusive_migration_state_file)"
	if [[ -e "${state}" || -L "${state}" ]]; then
		stage="$(read_exclusive_migration_state stage)" || return 0
		[[ "${stage}" == migration_started ]] && return 0
	fi
	return 1
}

assert_no_exclusive_migration_in_progress() {
	local state
	state="$(exclusive_migration_state_file)"
	[[ ! -e "${state}" && ! -L "${state}" ]] \
		|| die "An exclusive migration is incomplete. Retry the same target release installer or restore its verified backup offline; do not start old application services."
}

resume_exclusive_migration_state() {
	local state
	state="$(exclusive_migration_state_file)"
	[[ -e "${state}" || -L "${state}" ]] || return 0
	[[ "$(read_exclusive_migration_state artifact_sha256)" == "${UPGRADE_ARTIFACT_SHA256}" \
		&& "$(read_exclusive_migration_state target_version)" == "${UPGRADE_TARGET_VERSION}" ]] \
		|| die "An exclusive migration for a DIFFERENT target is incomplete. Finish that release or restore its pre-upgrade backup first."
	UPGRADE_EXCLUSIVE_REQUIRED=1
	UPGRADE_PREVIOUS_COLOR="$(read_exclusive_migration_state previous_color)"
	UPGRADE_TARGET_COLOR="$(read_exclusive_migration_state target_color)"
	UPGRADE_LEGACY_API_CID="$(read_exclusive_migration_state legacy_api_cid)"
	UPGRADE_BACKUP_DIR="$(read_exclusive_migration_state backup_dir)"
	if exclusive_migration_started; then
		UPGRADE_EXCLUSIVE_MIGRATION_STARTED=1
	fi
}

platform_ownership_migration_pending() {
	local policy
	policy="$(compose_in_root exec -T postgres sh -c \
		'export PGCONNECT_TIMEOUT=10 PGOPTIONS="-c statement_timeout=15000"; exec psql -X -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-hyperfilelens}" -Atc "SELECT CASE WHEN EXISTS (SELECT 1 FROM django_migrations WHERE app = '\''lens_bridge'\'' AND name = '\''0049_platform_gateway_owner_constraint'\'') THEN '\''compatible'\'' ELSE '\''exclusive'\'' END"')" \
		|| die "Could not determine database migration compatibility; refusing to stop services or migrate."
	case "${policy}" in
	exclusive) return 0 ;;
	compatible) return 1 ;;
	*) die "Unexpected database migration compatibility response." ;;
	esac
}

exclusive_application_services() {
	compose_in_root config --services | grep -E '^(nginx|api|api-blue|api-green|worker|scheduler)$'
}

find_legacy_api_container() {
	local containers cid service oneoff
	# A failed old installer may already have replaced docker-compose.yml.
	# Inspect all retained project containers, including stopped/orphaned APIs.
	containers="$(compose_in_root ps -a -q)" || return 1
	for cid in ${containers}; do
		service="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.service" }}' "${cid}")" || return 1
		[[ "${service}" == api ]] || continue
		oneoff="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.oneoff" }}' "${cid}")" || return 1
		case "${oneoff}" in true | True) continue ;; esac
		printf '%s' "${cid}"
		return 0
	done
}

verify_exclusive_project_writers() {
	local running cid service
	# No service filter: include orphaned singleton APIs and one-off migration
	# containers left by an interrupted client, not just the target Compose file.
	running="$(compose_in_root ps -a --status running -q)" || return 1
	for cid in ${running}; do
		service="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.service" }}' "${cid}")" || return 1
		case "${service}" in
		api | api-blue | api-green | worker | scheduler | nginx | migration) return 1 ;;
		esac
	done
}

verify_exclusive_application_stopped() {
	local services running existing
	local -a names=()
	services="$(exclusive_application_services)" || return 1
	mapfile -t names <<<"${services}"
	running="$(compose_in_root ps --status running -q "${names[@]}")" || return 1
	[[ -z "${running}" ]] || return 1
	if [[ -n "${UPGRADE_LEGACY_API_CID}" ]]; then
		existing="$(docker ps -a -q --filter "id=${UPGRADE_LEGACY_API_CID}")" || return 1
		if [[ -n "${existing}" ]]; then
			running="$(docker inspect --format '{{.State.Running}}' "${UPGRADE_LEGACY_API_CID}")" || return 1
			[[ "${running}" == false ]] || return 1
		fi
	fi
	verify_exclusive_project_writers
}

stop_exclusive_application_writers() {
	local services previous_cids cid hostname existing running service
	local -a names=()
	services="$(exclusive_application_services)" || return 1
	mapfile -t names <<<"${services}"
	# Retain previous-pool identities even when resuming after they were stopped.
	# Never exclude a stopped candidate which will reuse its identity on retry.
	if [[ "${UPGRADE_PREVIOUS_COLOR}" == legacy ]]; then
		previous_cids="${UPGRADE_LEGACY_API_CID}"
	else
		previous_cids="$(compose_in_root ps -a -q "api-${UPGRADE_PREVIOUS_COLOR}")" || return 1
	fi
	DRAINED_WS_INSTANCES=""
	for cid in ${previous_cids}; do
		existing="$(docker ps -a -q --filter "id=${cid}")" || return 1
		[[ -n "${existing}" ]] || continue
		hostname="$(docker inspect --format '{{.Config.Hostname}}' "${cid}")" || return 1
		DRAINED_WS_INSTANCES="${DRAINED_WS_INSTANCES:+${DRAINED_WS_INSTANCES},}${hostname}"
	done
	# Closing the edge also closes already accepted HTTP/SSE/WebSocket traffic.
	compose_in_root stop --timeout 90 "${names[@]}" || return 1
	if [[ -n "${UPGRADE_LEGACY_API_CID}" ]]; then
		existing="$(docker ps -a -q --filter "id=${UPGRADE_LEGACY_API_CID}")" || return 1
		if [[ -n "${existing}" ]]; then
			docker stop --time 90 "${UPGRADE_LEGACY_API_CID}" >/dev/null || return 1
		fi
	fi
	running="$(compose_in_root ps -a --status running -q)" || return 1
	for cid in ${running}; do
		service="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.service" }}' "${cid}")" || return 1
		case "${service}" in
		api | api-blue | api-green | worker | scheduler | nginx)
			docker stop --time 90 "${cid}" >/dev/null || return 1
			;;
		migration)
			warn "A previous migration container is still running; wait for it before retrying."
			return 1
			;;
		esac
	done
	verify_exclusive_application_stopped
}

run_upgrade_database_migration() {
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
		verify_exclusive_application_stopped \
			|| die "Old API/background writers are still running; refusing exclusive migration."
		write_exclusive_migration_state migration_started \
			|| die "Could not persist the migration safety fence; refusing database migration."
		UPGRADE_EXCLUSIVE_MIGRATION_STARTED=1
		compose_in_root --profile tools run --rm --no-deps \
			-e HFL_EXCLUSIVE_PLATFORM_MIGRATION=1 migration
	else
		compose_in_root --profile tools run --rm --no-deps migration
	fi
}

read_active_color() {
	local color=""
	[[ -f "$(active_color_file)" ]] && color="$(tr -d '[:space:]' < "$(active_color_file)")"
	case "${color}" in blue | green) printf '%s' "${color}" ;; *) return 1 ;; esac
}

opposite_color() {
	case "$1" in blue) printf 'green' ;; green) printf 'blue' ;; *) printf 'green' ;; esac
}

render_active_upstreams() {
	local api_color=$1 web_color=${2:-$1}
	case "${api_color}" in blue | green | legacy) ;; *) die "invalid API color: ${api_color}" ;; esac
	case "${web_color}" in blue | green) ;; *) die "invalid Web color: ${web_color}" ;; esac
	local runtime_dir="${ROOT}/deploy/nginx/snippets"
	local output="${runtime_dir}/hfl-active-upstreams.conf" temporary
	mkdir -p "${runtime_dir}"
	temporary="${output}.tmp.$$"
	local api_service="api-${api_color}"
	[[ "${api_color}" == "legacy" ]] && api_service="api"
	cat > "${temporary}" <<EOF
# Installer-managed execution cache. Do not edit while an upgrade is running.
# Shared zones and Docker DNS resolution let a continuously running gateway
# follow Compose container recreation without requiring a gateway restart.
upstream hfl_api_http {
    zone hfl_api_http 64k;
    server ${api_service}:8000 resolve;
    keepalive 32;
    # Expire idle sockets before Gunicorn/Uvicorn closes them (2s).
    keepalive_timeout 1s;
}
upstream hfl_api_ws {
    zone hfl_api_ws 64k;
    server ${api_service}:8001 resolve;
}
upstream hfl_web_tenant {
    zone hfl_web_tenant 64k;
    server web-${web_color}:8080 resolve;
    keepalive 16;
}
upstream hfl_web_ops {
    zone hfl_web_ops 64k;
    server web-${web_color}:8081 resolve;
    keepalive 16;
}
upstream hfl_website {
    zone hfl_website 64k;
    server web-${web_color}:8082 resolve;
    keepalive 8;
}
EOF
	mv "${temporary}" "${output}"
}

write_active_color() {
	local color=$1 state_dir="$(blue_green_state_dir)" temporary
	case "${color}" in blue | green) ;; *) die "invalid active color: ${color}" ;; esac
	mkdir -p "${state_dir}" || return 1
	temporary="${state_dir}/active-color.tmp.$$"
	printf '%s\n' "${color}" > "${temporary}" || return 1
	mv "${temporary}" "$(active_color_file)"
}

ensure_blue_green_state() {
	local color
	if ! color="$(read_active_color)"; then
		color=blue
		write_active_color "${color}"
	fi
	render_active_upstreams "${color}"
	if [[ ! -f "$(blue_green_state_dir)/deployment-state" ]]; then
		record_deployment_phase complete "${color}" "${color}" "$(read_version)"
	fi
}

compose_color() {
	local color=$1
	shift
	case "${color}" in blue | green) ;; *) die "invalid compose color: ${color}" ;; esac
	compose_in_root --profile "${color}" "$@"
}

compose_all_profiles() {
	compose_in_root --profile blue --profile green --profile tools "$@"
}

upgrade_shared_service_identity() {
	local service cid state
	for service in postgres redis; do
		cid="$(compose_in_root ps -q "${service}" 2>/dev/null | head -1)" || return 1
		[[ -n "${cid}" ]] || return 1
		state="$(docker inspect --format \
			'{{if .State.Running}}{{.Id}}|{{.State.StartedAt}}{{end}}' \
			"${cid}" 2>/dev/null)" || return 1
		[[ -n "${state}" ]] || return 1
		printf '%s=%s\n' "${service}" "${state}"
	done
}

assert_upgrade_shared_services_unchanged() {
	local expected=$1 actual
	actual="$(upgrade_shared_service_identity)" \
		|| die "could not verify PostgreSQL/Redis state during application cutover"
	[[ "${actual}" == "${expected}" ]] \
		|| die "PostgreSQL or Redis was unexpectedly restarted during application cutover; investigate shared-service configuration before retrying"
}

assert_upgrade_shared_images_compatible() {
	local desired_services service cid reference target_id running_id running_env
	desired_services="$(compose_in_root config --format json)" \
		|| die "could not inspect target Compose configuration for PostgreSQL/Redis"
	for service in postgres redis; do
		cid="$(compose_in_root ps -q "${service}" 2>/dev/null | head -1)" \
			|| die "could not inspect running ${service} during upgrade"
		[[ -n "${cid}" ]] || die "${service} must be running before the application upgrade"
		reference="$(python3 -c \
			'import json,sys; print(json.load(sys.stdin)["services"][sys.argv[1]]["image"])' \
			"${service}" <<<"${desired_services}")" \
			|| die "target ${service} image is missing from the release Compose configuration"
		target_id="$(docker image inspect --format '{{.Id}}' "${reference}" 2>/dev/null)" \
			|| die "target ${service} image is unavailable: ${reference}"
		running_id="$(docker inspect --format '{{.Image}}' "${cid}" 2>/dev/null)" \
			|| die "could not inspect running ${service} image"
		[[ "${running_id}" == "${target_id}" ]] \
			|| die "${service} image change requires a separate stateful-service maintenance window; application blue/green upgrade cannot apply it"
		if [[ "${service}" == "postgres" ]]; then
			running_env="$(docker inspect --format '{{json .Config.Env}}' "${cid}" 2>/dev/null)" \
				|| die "could not inspect running PostgreSQL environment"
			# Only compare database identity/credential settings. Its env_file
			# also contains unrelated application keys that legitimately change
			# on every app release without requiring a database restart.
			python3 -c '
import json
import os
import sys

desired = json.load(sys.stdin)["services"]["postgres"]["environment"]
running = dict(entry.split("=", 1) for entry in json.load(os.fdopen(3)))
keys = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
if any(str(desired.get(key, "")) != running.get(key, "") for key in keys):
    raise SystemExit("PostgreSQL identity/credentials changed")
' 3<<<"${running_env}" <<<"${desired_services}" \
				|| die "PostgreSQL identity or credentials changed; schedule a separate stateful-service maintenance window"
		fi
	done
}

assert_upgrade_gateway_runtime_compatible() {
	local cid desired_services reference target_id running_id running_env
	cid="$(compose_in_root ps -q nginx 2>/dev/null | head -1)" \
		|| die "could not inspect the stable Nginx gateway during upgrade"
	[[ -n "${cid}" ]] || return 0
	stable_nginx_mounts_match \
		|| die "stable Nginx mounts changed; a separate gateway maintenance window is required"
	desired_services="$(compose_in_root config --format json)" \
		|| die "could not inspect target Nginx Compose configuration"
	reference="$(python3 -c \
		'import json,sys; print(json.load(sys.stdin)["services"]["nginx"]["image"])' \
		<<<"${desired_services}")" \
		|| die "target gateway image is missing from the release Compose configuration"
	target_id="$(docker image inspect --format '{{.Id}}' "${reference}" 2>/dev/null)" \
		|| die "target gateway image is unavailable: ${reference}"
	running_id="$(docker inspect --format '{{.Image}}' "${cid}" 2>/dev/null)" \
		|| die "could not inspect the stable Nginx gateway image"
	[[ "${running_id}" == "${target_id}" ]] \
		|| die "stable Nginx image change requires a separate gateway maintenance window"
	running_env="$(docker inspect --format '{{json .Config.Env}}' "${cid}" 2>/dev/null)" \
		|| die "could not inspect the stable Nginx gateway environment"
	# SENTRY_RELEASE changes once when the gateway release identity is first
	# pinned; it does not require a restart. All other runtime env differences
	# would otherwise be silently deferred by preserving the live gateway.
	python3 -c '
import json
import os
import sys

desired = json.load(sys.stdin)["services"]["nginx"]["environment"]
running = dict(entry.split("=", 1) for entry in json.load(os.fdopen(3)))
keys = (
    "HFL_WEBSITE_APP_URL",
    "HFL_WEBSITE_GA_MEASUREMENT_ID",
    "HFL_TENANT_GA_MEASUREMENT_ID",
    "HFL_SENTRY_ENABLED",
    "HFL_SENTRY_DSN",
    "HFL_SENTRY_ENVIRONMENT",
    "HFL_SENTRY_TRACES_SAMPLE_RATE",
)
if any(str(desired.get(key, "")) != running.get(key, "") for key in keys):
    raise SystemExit("stable gateway runtime settings changed")
' 3<<<"${running_env}" <<<"${desired_services}" \
		|| die "stable Nginx runtime settings changed; schedule a separate gateway maintenance window"
}

active_api_service() {
	local color
	color="$(read_active_color)" || die "active blue/green color is unavailable"
	printf 'api-%s' "${color}"
}

container_health_status() {
	local cid=$1
	docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}" 2>/dev/null || true
}

service_group_ready_now() {
	local compose_function=$1 service cids cid status
	shift
	for service in "$@"; do
		cids="$("${compose_function}" ps -q "${service}" 2>/dev/null)" || return 1
		[[ -n "${cids}" ]] || return 1
		while IFS= read -r cid; do
			[[ -n "${cid}" ]] || continue
			status="$(container_health_status "${cid}")"
			[[ "${status}" == "healthy" || "${status}" == "running" ]] || return 1
		done <<<"${cids}"
	done
	return 0
}

wait_for_services_health() {
	local timeout_seconds=$1
	shift
	local deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		local ready=1 service cid status service_count
		for service in "$@"; do
			service_count=0
			while IFS= read -r cid; do
				[[ -n "${cid}" ]] || continue
				service_count=$((service_count + 1))
				status="$(container_health_status "${cid}")"
				if [[ "${status}" != "healthy" && "${status}" != "running" ]]; then
					ready=0
					break
				fi
			done < <(compose_in_root ps -q "${service}" 2>/dev/null)
			if [[ "${service_count}" -eq 0 ]]; then
				ready=0
			fi
			[[ "${ready}" -eq 1 ]] || break
		done
		[[ "${ready}" -eq 1 ]] && return 0
		sleep 3
	done
	return 1
}

wait_for_color_health() {
	local color=$1 timeout_seconds="${HFL_HEALTH_TIMEOUT_SECONDS:-600}"
	step "Waiting for ${color} API/Web pool health (timeout ${timeout_seconds}s) ..."
	wait_for_services_health "${timeout_seconds}" "api-${color}" "web-${color}"
}

stable_nginx_running_generation() {
	local cid
	cid="$(compose_in_root ps -q nginx 2>/dev/null | sed -n '1p')" || return 1
	[[ -n "${cid}" ]] || return 0
	docker inspect --format \
		'{{if .State.Running}}{{.Id}}|{{.State.StartedAt}}{{end}}' \
		"${cid}" 2>/dev/null
}

stable_nginx_mounts_match() {
	local cid media_source static_source expected_media expected_static
	cid="$(compose_in_root ps -q nginx 2>/dev/null | sed -n '1p')" || return 1
	[[ -n "${cid}" ]] || return 1
	expected_media="$(readlink -m "${ROOT}/data/media")"
	expected_static="$(readlink -m "${ROOT}/data/staticfiles")"
	media_source="$(docker inspect --format \
		'{{range .Mounts}}{{if eq .Destination "/opt/hyperfilelens/backend/media"}}{{.Source}}{{end}}{{end}}' \
		"${cid}" 2>/dev/null || true)"
	static_source="$(docker inspect --format \
		'{{range .Mounts}}{{if eq .Destination "/opt/hyperfilelens/backend/staticfiles"}}{{.Source}}{{end}}{{end}}' \
		"${cid}" 2>/dev/null || true)"
	[[ "$(readlink -m "${media_source}")" == "${expected_media}" \
		&& "$(readlink -m "${static_source}")" == "${expected_static}" ]]
}

ensure_stable_nginx_container() {
	local running_generation
	# The first migration from the legacy single-API topology may need to
	# recreate its gateway to adopt the stable blue/green mounts. Subsequent
	# blue/green application upgrades must preserve the running gateway.
	if [[ "${UPGRADE_RECOVERY_ARMED}" == "1" \
		&& "${UPGRADE_PREVIOUS_COLOR}" != "legacy" ]]; then
		running_generation="$(stable_nginx_running_generation)" || return 1
		if [[ -n "${running_generation}" ]]; then
			if ! stable_nginx_mounts_match; then
				warn "stable Nginx mounts changed; a separate gateway maintenance window is required"
				return 1
			fi
			# Keep the existing gateway (and its pinned runtime settings)
			# serving traffic. Blue/green changes upstreams with a reload.
			log "Keeping the stable Nginx gateway running during application cutover"
			return 0
		fi
	fi
	# Preserve ordinary start/restart dependency handling. Only the upgrade
	# path, which has already checked PostgreSQL/Redis and completed migrations,
	# must prevent Nginx from converging shared services.
	local -a args=(up -d --no-build --pull never)
	if [[ "${UPGRADE_RECOVERY_ARMED}" == "1" ]]; then
		args=(up -d --no-deps --no-build --pull never)
	fi
	if ! stable_nginx_mounts_match; then
		log "Stable Nginx mounts differ from the current release; recreating the gateway container"
		args+=(--force-recreate)
	fi
	args+=(nginx)
	compose_in_root "${args[@]}"
}

stable_nginx_master_ready() {
	compose_in_root exec -T nginx sh -c '
		pid="$(cat /run/nginx.pid 2>/dev/null || true)"
		case "${pid}" in
		"" | *[!0-9]*) exit 1 ;;
		esac
		[ "${pid}" -gt 0 ] && kill -0 "${pid}"
	' >/dev/null 2>&1
}

wait_for_stable_nginx_master() {
	local timeout_seconds="${HFL_NGINX_RELOAD_TIMEOUT_SECONDS:-30}" deadline
	if [[ ! "${timeout_seconds}" =~ ^[0-9]+$ ]] || ((timeout_seconds < 1)); then
		timeout_seconds=30
	fi
	deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		stable_nginx_master_ready && return 0
		sleep 1
	done
	warn "stable Nginx master did not become ready within ${timeout_seconds}s"
	return 1
}

reload_stable_nginx() {
	wait_for_stable_nginx_master || return 1
	compose_in_root exec -T nginx nginx -t || return 1
	compose_in_root exec -T nginx nginx -s reload || return 1
}

start_hfl_stack() {
	assert_no_exclusive_migration_in_progress
	local show_sections=${1:-0}
	local color nginx_generation_before nginx_generation_after
	ensure_blue_green_state || return 1
	color="$(read_active_color)" || return 1
	if ! nginx_generation_before="$(stable_nginx_running_generation)"; then
		warn "could not inspect the stable Nginx instance before service convergence"
		return 1
	fi
	if [[ "${show_sections}" -eq 1 ]]; then
		print_section "Core data services"
	fi
	compose_in_root up -d --no-build --pull never --no-recreate postgres redis || return 1
	# Compose v2.27 supports `up --pull` but not `run --pull`. The migration
	# service inherits `pull_policy: never` from the release Compose model, so
	# this remains offline without relying on a version-sensitive CLI flag.
	if [[ "${show_sections}" -eq 1 ]]; then
		print_section "Database initialization"
		step "Applying backend database migrations and initial data"
	fi
	compose_in_root --profile tools run --rm --no-deps migration || return 1
	if [[ "${show_sections}" -eq 1 ]]; then
		ok "Database migrations and initial data are ready"
		print_section "Application services"
	fi
	compose_in_root up -d --no-build --pull never worker scheduler || return 1
	compose_color "${color}" up -d --no-build --pull never "api-${color}" "web-${color}" || return 1
	if [[ "${show_sections}" -eq 1 ]]; then
		print_section "Health checks"
	fi
	wait_for_color_health "${color}" || return 1
	ensure_stable_nginx_container || return 1
	if ! nginx_generation_after="$(stable_nginx_running_generation)"; then
		warn "could not inspect the stable Nginx instance after service convergence"
		return 1
	fi
	if [[ -n "${nginx_generation_before}" \
		&& "${nginx_generation_before}" == "${nginx_generation_after}" ]]; then
		# The stable gateway stayed continuously online while an active-color
		# container may have acquired a new address. Reload only this case so
		# Nginx resolves the current upstream without racing a new master process.
		reload_stable_nginx || return 1
	else
		log "Stable Nginx started with the current configuration; reload is not required"
	fi
	wait_for_services_health "${HFL_HEALTH_TIMEOUT_SECONDS:-600}" nginx || return 1
}

drain_api_color() {
	local color=$1
	local service="api-${color}"
	local cid ws_instance
	DRAINED_WS_INSTANCES=""
	if [[ "${color}" == "legacy" ]]; then
		[[ -n "${UPGRADE_LEGACY_API_CID}" ]] || return 0
		ws_instance="$(docker inspect --format '{{.Config.Hostname}}' "${UPGRADE_LEGACY_API_CID}" 2>/dev/null || true)"
		DRAINED_WS_INSTANCES="${ws_instance}"
		docker exec "${UPGRADE_LEGACY_API_CID}" \
			python manage.py ws_recovery_gate drain --grace 3 || true
		return 0
	else
		while IFS= read -r cid; do
			[[ -n "${cid}" ]] || continue
			ws_instance="$(docker inspect --format '{{.Config.Hostname}}' "${cid}" 2>/dev/null || true)"
			if [[ -n "${ws_instance}" ]]; then
				DRAINED_WS_INSTANCES="${DRAINED_WS_INSTANCES:+${DRAINED_WS_INSTANCES},}${ws_instance}"
			fi
			docker exec "${cid}" \
				python manage.py ws_recovery_gate drain --grace 3 || true
		done < <(compose_in_root ps -q "${service}" 2>/dev/null)
	fi
}

billing_api_pool_ids() {
	if [[ "$1" == legacy ]]; then
		printf '%s\n' "${UPGRADE_LEGACY_API_CID}"
	else
		compose_in_root ps -a -q "api-$1"
	fi
}

stripe_host_billing_enabled() {
	local config_path=${1:-}
	if [[ -z "${config_path}" ]]; then
		case "$(read_env_value HFL_DEPLOY_TARGET)" in
		test) config_path=/etc/hyperfilelens/stripe-test/stripe-test.env ;;
		prod) config_path=/etc/hyperfilelens/stripe-live/stripe-live.env ;;
		*) return 1 ;;
		esac
	fi
	[[ -f "${config_path}" && ! -L "${config_path}" ]] \
		&& grep -Fxq 'HFL_PERSONAL_BILLING_ENABLED=1' "${config_path}"
}

billing_api_configured() {
	[[ "$(read_env_value HFL_PERSONAL_BILLING_ENABLED)" == 1 \
		|| "$(read_env_value HFL_PERSONAL_BILLING_ORDER_ONLY)" == 1 ]] \
		|| stripe_host_billing_enabled "${1:-}"
}

record_previous_billing_api_mode() {
	local ids cid flags
	if billing_api_configured; then
		UPGRADE_SERIALIZE_BILLING_API=1
		return 0
	fi
	ids="$(billing_api_pool_ids "$1")" || return 1
	for cid in ${ids}; do
		flags="$(docker inspect --format '{{range .Config.Env}}{{if or (eq . "HFL_PERSONAL_BILLING_ENABLED=1") (eq . "HFL_PERSONAL_BILLING_ORDER_ONLY=1")}}1{{end}}{{end}}' "${cid}")" || return 1
		if [[ -n "${flags}" ]]; then
			UPGRADE_SERIALIZE_BILLING_API=1
			return 0
		fi
	done
}

stop_billing_api_pool() {
	local color=$1 ids cid state
	ids="$(billing_api_pool_ids "${color}")" || return 1
	drain_api_color "${color}"
	for cid in ${ids}; do
		state="$(docker inspect --format '{{.State.Status}}' "${cid}")" || return 1
		case "${state}" in
		created | exited) continue ;;
		esac
		docker stop --time 100 "${cid}" >/dev/null || return 1
		state="$(docker inspect --format '{{.State.Status}}' "${cid}")" || return 1
		[[ "${state}" == exited ]] || return 1
	done
}

start_upgrade_candidate_api_web() {
	local previous=$1 target=$2
	if [[ "${UPGRADE_SERIALIZE_BILLING_API}" == "1" && "${UPGRADE_EXCLUSIVE_REQUIRED}" != "1" ]]; then
		log "Pausing API traffic to switch payment handling between releases"
		stop_billing_api_pool "${previous}" || return 1
	fi
	compose_color "${target}" up -d --no-deps --no-build --pull never "api-${target}" "web-${target}"
}

remove_retired_color() {
	local color=$1
	if [[ "${color}" == "legacy" ]]; then
		if [[ -n "${UPGRADE_LEGACY_API_CID}" ]] \
			&& container_owned_by_installation "${UPGRADE_LEGACY_API_CID}"; then
			docker stop --time 90 "${UPGRADE_LEGACY_API_CID}" >/dev/null 2>&1 || true
			docker rm "${UPGRADE_LEGACY_API_CID}" >/dev/null 2>&1 || true
		fi
		return 0
	fi
	compose_in_root stop "api-${color}" "web-${color}" || true
	compose_in_root rm -f "api-${color}" "web-${color}" || true
}

wait_for_public_endpoints() {
	local timeout_seconds="${HFL_HEALTH_TIMEOUT_SECONDS:-600}"
	local website_port tenant_port deadline
	website_port="$(read_env_value HFL_WEBSITE_PORT)"
	[[ -n "${website_port}" ]] || website_port=11442
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port=11443
	deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		if curl -kfsS "https://127.0.0.1:${website_port}/" >/dev/null 2>&1 \
			&& curl -kfsS "https://127.0.0.1:${tenant_port}/health/ready" >/dev/null 2>&1; then
			return 0
		fi
		sleep 3
	done
	return 1
}

cutover_hfl_color() {
	local previous=$1 target=$2
	UPGRADE_HFL_CUTOVER_ATTEMPTED=1
	ensure_stable_nginx_container || return 1
	render_active_upstreams "${target}" || return 1
	if ! reload_stable_nginx || ! wait_for_public_endpoints; then
		if exclusive_migration_started; then
			warn "${target} cutover health failed after exclusive migration; old API traffic cannot be restored."
		elif [[ "${UPGRADE_SERIALIZE_BILLING_API}" == "1" ]]; then
			warn "${target} cutover health failed; recovery must stop the candidate before restarting the previous billing API."
		else
			warn "${target} cutover health failed; restoring the previous API route"
			restore_previous_hfl_color "${previous}" "${target}" || true
		fi
		return 1
	fi
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" != "1" && "${UPGRADE_SERIALIZE_BILLING_API}" != "1" ]]; then
		drain_api_color "${previous}"
	fi
	if ! wait_for_active_task_reattach "${target}"; then
		if exclusive_migration_started; then
			warn "Active task Agents did not reattach after exclusive migration; retained-state recovery is required."
		elif [[ "${UPGRADE_SERIALIZE_BILLING_API}" == "1" ]]; then
			warn "Active task Agents did not reattach; recovery must stop the candidate before restarting the previous billing API."
		else
			warn "Active task Agents did not reattach; rolling traffic back"
			restore_previous_hfl_color "${previous}" "${target}" || true
		fi
		return 1
	fi
	# Nginx reload is graceful: old workers retain already accepted HTTP/SSE
	# connections. Keep the retired upstream alive briefly before removal.
	local http_drain_seconds="${HFL_HTTP_DRAIN_SECONDS:-30}"
	[[ "${http_drain_seconds}" =~ ^[0-9]+$ ]] \
		|| die "HFL_HTTP_DRAIN_SECONDS must be a non-negative integer"
	if [[ "${UPGRADE_SERIALIZE_BILLING_API}" != "1" && "${http_drain_seconds}" -gt 0 ]]; then
		log "Draining existing HTTP/SSE connections for ${http_drain_seconds}s"
		sleep "${http_drain_seconds}"
	fi
	ok "Stable entry switched to ${target}; previous background services are still retained"
}

commit_upgrade_hfl_cutover() {
	local previous=$1 target=$2 version=$3
	if [[ "${UPGRADE_TRANSACTION_INITIALIZED}" == "1" ]]; then
		local checkpoint="${UPGRADE_TRANSACTION_DIR}/hfl-committed"
		(umask 077; printf '%s %s\n' "${previous}" "${target}" >"${checkpoint}.tmp") || return 1
		mv -f -- "${checkpoint}.tmp" "${checkpoint}" || return 1
	fi
	UPGRADE_HFL_COMMITTED=1
	write_active_color "${target}" || return 1
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
		clear_exclusive_migration_state || return 1
	fi
	record_deployment_phase committed "${previous}" "${target}" "${version}" || return 1
	remove_retired_color "${previous}"
}

load_committed_upgrade_cutover() {
	local checkpoint="${UPGRADE_TRANSACTION_DIR}/hfl-committed" previous target extra
	[[ -e "${checkpoint}" || -L "${checkpoint}" ]] || return 1
	[[ -f "${checkpoint}" && ! -L "${checkpoint}" ]] \
		&& read -r previous target extra <"${checkpoint}" \
		&& [[ "${previous}" =~ ^(legacy|blue|green)$ && "${target}" =~ ^(blue|green)$ \
			&& "${previous}" != "${target}" && -z "${extra}" ]] \
		|| die "The committed API cutover checkpoint is invalid."
	UPGRADE_PREVIOUS_COLOR="${previous}"
	UPGRADE_TARGET_COLOR="${target}"
	UPGRADE_HFL_COMMITTED=1
}

start_committed_upgrade_background() {
	[[ "${UPGRADE_HFL_COMMITTED}" == "1" ]] || return 1
	compose_in_root up -d --no-deps --no-build --pull never worker scheduler
}

wait_for_active_task_reattach() {
	local color=$1 timeout_seconds="${HFL_AGENT_REATTACH_TIMEOUT_SECONDS:-180}"
	local -a args=(reattach --timeout "${timeout_seconds}") drained_instances=()
	local ws_instance
	IFS=',' read -ra drained_instances <<<"${DRAINED_WS_INSTANCES}"
	for ws_instance in "${drained_instances[@]}"; do
		[[ -n "${ws_instance}" ]] && args+=(--exclude-instance "${ws_instance}")
	done
	if [[ "${color}" == "legacy" ]]; then
		[[ -n "${UPGRADE_LEGACY_API_CID}" ]] || return 1
		docker exec "${UPGRADE_LEGACY_API_CID}" \
			python manage.py ws_recovery_gate "${args[@]}"
	else
		compose_in_root exec -T "api-${color}" \
			python manage.py ws_recovery_gate "${args[@]}"
	fi
}

restore_previous_hfl_color() {
	if exclusive_migration_started; then
		warn "Old-image rollback is unsafe after exclusive migration started."
		return 1
	fi
	local previous=$1 target=$2 rollback_web=$1
	[[ "${previous}" == "legacy" ]] && rollback_web="${target}"
	ensure_stable_nginx_container || return 1
	render_active_upstreams "${previous}" "${rollback_web}"
	reload_stable_nginx || return 1
	wait_for_public_endpoints || return 1
	if [[ "${UPGRADE_HFL_CUTOVER_ATTEMPTED}" == "1" ]]; then
		# Some Agents may already own long-running work through the candidate
		# Daphne pool. Close those sessions only after the previous route is live,
		# then prove they reattached away from every candidate instance.
		if [[ "${UPGRADE_SERIALIZE_BILLING_API}" != "1" ]]; then
			drain_api_color "${target}"
		fi
		wait_for_active_task_reattach "${previous}" || return 1
	fi
	if [[ "${previous}" == "legacy" ]]; then
		# The first topology migration has no separately addressable legacy Web
		# pool. Keep the healthy target Web serving the SPA/Website while rolling
		# only API and Agent traffic back to the legacy API container.
		compose_in_root stop "api-${target}" || true
		compose_in_root rm -f "api-${target}" || true
	else
		remove_retired_color "${target}"
		write_active_color "${previous}"
	fi
	return 0
}

begin_sourcelens_maintenance_gate() {
	local timeout_seconds="${SOURCELENS_DRAIN_TIMEOUT_SECONDS:-600}"
	arm_sourcelens_proxy_gate \
		|| die "could not arm the SourceLens direct Run creation gate"
	SOURCELENS_MAINTENANCE_ARMED=1
	compose_in_root exec -T "$(active_api_service)" \
		python manage.py sourcelens_upgrade_gate begin --timeout "${timeout_seconds}"
}

clear_sourcelens_maintenance_gate() {
	compose_in_root exec -T "$(active_api_service)" \
		python manage.py sourcelens_upgrade_gate end
	SOURCELENS_MAINTENANCE_ARMED=0
}

sourcelens_proxy_gate_path() {
	printf '%s/deploy/nginx/hfl-maintenance/run-creation-gate.conf' \
		"${SOURCELENS_INSTALL_DIR}"
}

write_sourcelens_proxy_gate() {
	local state=$1 path directory temporary rule=""
	path="$(sourcelens_proxy_gate_path)"
	directory="$(dirname "${path}")"
	case "${state}" in
	on)
		rule='    "~^POST:/api/lens/sessions/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/runs/$" 1;'
		;;
	off) ;;
	*) return 2 ;;
	esac
	mkdir -p "${directory}"
	temporary="$(mktemp "${directory}/.run-creation-gate.XXXXXX")"
	{
		printf '%s\n' \
			'# HFL-owned SourceLens maintenance gate; updated atomically by install.sh.' \
			'map "$request_method:$uri" $hfl_sourcelens_run_creation_blocked {' \
			'    default 0;'
		[[ -n "${rule}" ]] && printf '%s\n' "${rule}"
		printf '%s\n' '}'
	} >"${temporary}"
	chmod 644 "${temporary}"
	mv -f "${temporary}" "${path}"
}

sourcelens_nginx_running() {
	local container_id
	container_id="$(sourcelens_compose ps -q nginx 2>/dev/null || true)"
	[[ -n "${container_id}" ]] \
		&& [[ "$(docker inspect --format '{{.State.Running}}' "${container_id}" 2>/dev/null || true)" == "true" ]]
}

sourcelens_nginx_has_proxy_gate() {
	sourcelens_compose exec -T nginx nginx -T 2>&1 \
		| grep -F 'if ($hfl_sourcelens_run_creation_blocked)' >/dev/null
}

recreate_sourcelens_nginx_with_proxy_gate() {
	local timeout_seconds="${SOURCELENS_PROXY_GATE_BOOTSTRAP_TIMEOUT_SECONDS:-120}"
	local adoption_dir adoption_config adoption_override
	[[ "${timeout_seconds}" =~ ^[1-9][0-9]*$ ]] || return 2
	warn "Legacy SourceLens Nginx has no direct Run gate; recreating only its proxy with the gate armed"
	# Compose stops the old proxy before starting the replacement. During that
	# short first-adoption window no direct client can create a Run, while the
	# API, workers, scheduler, and LensNodes remain online to drain existing work.
	if [[ -n "${SOURCELENS_GATE_ADOPTION_SOURCE}" \
		&& -f "${SOURCELENS_GATE_ADOPTION_SOURCE}/deploy/nginx/default.conf" ]]; then
		adoption_dir="${SOURCELENS_INSTALL_DIR}/deploy/nginx/hfl-maintenance"
		adoption_config="${adoption_dir}/adoption-default.conf"
		adoption_override="${adoption_dir}/adoption-compose.yml"
		cp "${SOURCELENS_GATE_ADOPTION_SOURCE}/deploy/nginx/default.conf" "${adoption_config}"
		cat >"${adoption_override}" <<'YAML'
services:
  nginx:
    volumes:
      - ./deploy/nginx/hfl-maintenance/adoption-default.conf:/etc/nginx/conf.d/default.conf:ro
      - ./deploy/nginx/hfl-maintenance:/etc/nginx/hfl-maintenance:ro
YAML
		sourcelens_compose_with_lifecycle_recovery \
			-f docker-compose.yml -f "${adoption_override}" \
			up -d --no-deps --no-build --pull never --force-recreate nginx || return 1
	else
		sourcelens_compose_with_lifecycle_recovery \
			up -d --no-deps --no-build --pull never --force-recreate nginx || return 1
	fi
	local deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		if sourcelens_nginx_running && sourcelens_nginx_has_proxy_gate; then
			log "Legacy SourceLens Nginx adopted the HFL direct Run gate"
			return 0
		fi
		sleep 2
	done
	return 1
}

reload_sourcelens_proxy_gate() {
	sourcelens_compose exec -T nginx nginx -t >/dev/null \
		&& sourcelens_compose exec -T nginx nginx -s reload >/dev/null
}

arm_sourcelens_proxy_gate() {
	SOURCELENS_PROXY_GATE_ARMED=1
	write_sourcelens_proxy_gate on || return 1
	sourcelens_nginx_running || return 1
	if ! sourcelens_nginx_has_proxy_gate; then
		recreate_sourcelens_nginx_with_proxy_gate || return 1
	fi
	if ! reload_sourcelens_proxy_gate; then
		write_sourcelens_proxy_gate off || true
		reload_sourcelens_proxy_gate || true
		return 1
	fi
	log "SourceLens direct Run creation gate armed"
}

clear_sourcelens_proxy_gate() {
	# Writing the off state is authoritative for every future container start.
	# Refresh the live process as well so an in-memory on state cannot linger.
	write_sourcelens_proxy_gate off || return 1
	if sourcelens_nginx_running; then
		if ! reload_sourcelens_proxy_gate; then
			warn "SourceLens Nginx reload failed while clearing the direct Run gate; restarting Nginx"
			# Preserve SOURCELENS_PROXY_GATE_ARMED on failure so the upgrade
			# exit trap retries instead of leaving old workers blocking Runs.
			sourcelens_compose_with_lifecycle_recovery restart nginx >/dev/null || return 1
		fi
	fi
	SOURCELENS_PROXY_GATE_ARMED=0
	log "SourceLens direct Run creation gate cleared"
}

container_owned_by_installation() {
	local container_id=$1 project working_dir config_files expected_dir
	project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "${container_id}" 2>/dev/null || true)"
	working_dir="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "${container_id}" 2>/dev/null || true)"
	config_files="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "${container_id}" 2>/dev/null || true)"
	case "${project}" in
	hyperfilelens) expected_dir="${ROOT}" ;;
	hyperfilelens-sourcelens | sourcelens) expected_dir="${ROOT}/sourcelens" ;;
	*) return 1 ;;
	esac
	[[ "${working_dir}" == "${expected_dir}" \
		|| ",${config_files}," == *",${expected_dir}/docker-compose.yml,"* ]]
}

collect_owned_installation_containers() {
	local project container_id output
	OWNED_INSTALLATION_CONTAINER_IDS=()
	for project in "$@"; do
		output="$(docker ps -aq --no-trunc \
			--filter "label=com.docker.compose.project=${project}")" \
			|| die "failed to enumerate ${project} containers"
		while IFS= read -r container_id; do
			[[ -n "${container_id}" ]] || continue
			docker inspect "${container_id}" >/dev/null 2>&1 \
				|| die "failed to inspect candidate ${project} container ${container_id}"
			if container_owned_by_installation "${container_id}"; then
				OWNED_INSTALLATION_CONTAINER_IDS+=("${container_id}")
			fi
		done <<<"${output}"
	done
}

remove_owned_installation_containers() {
	local description=$1
	shift
	collect_owned_installation_containers "$@"
	if ((${#OWNED_INSTALLATION_CONTAINER_IDS[@]})); then
		step "Removing remaining ${description} containers ..."
		if ! docker rm -f "${OWNED_INSTALLATION_CONTAINER_IDS[@]}"; then
			warn "A ${description} container removal command reported an error; verifying final state"
		fi
	fi
	collect_owned_installation_containers "$@"
	((${#OWNED_INSTALLATION_CONTAINER_IDS[@]} == 0)) \
		|| die "installer-owned ${description} containers remain after uninstall"
}

remove_empty_owned_compose_networks() {
	local project network_id output attached
	for project in "$@"; do
		output="$(docker network ls -q --no-trunc \
			--filter "label=com.docker.compose.project=${project}")" \
			|| die "failed to enumerate ${project} networks"
		while IFS= read -r network_id; do
			[[ -n "${network_id}" ]] || continue
			attached="$(docker network inspect --format \
				'{{range $id, $_ := .Containers}}{{println $id}}{{end}}' \
				"${network_id}")" \
				|| die "failed to inspect ${project} network ${network_id}"
			if [[ -n "${attached//[[:space:]]/}" ]]; then
				warn "Retaining ${project} network ${network_id}; unrelated containers are still attached"
				continue
			fi
			if ! docker network rm "${network_id}" >/dev/null; then
				warn "The ${project} network removal command reported an error; verifying final state"
			fi
			docker info >/dev/null 2>&1 \
				|| die "Docker became unavailable while verifying ${project} network cleanup"
			docker network inspect "${network_id}" >/dev/null 2>&1 \
				&& die "failed to remove empty ${project} network ${network_id}"
		done <<<"${output}"
	done
}

remove_managed_bridge_network() {
	local managed attached
	MANAGED_BRIDGE_NETWORK_REMOVED=0
	if ! docker network inspect "${HFL_BRIDGE_NETWORK}" >/dev/null 2>&1; then
		docker info >/dev/null 2>&1 \
			|| die "Docker became unavailable while checking shared network ${HFL_BRIDGE_NETWORK}"
		return 0
	fi
	managed="$(docker network inspect --format \
		'{{index .Labels "com.hyperfilelens.managed"}}' \
		"${HFL_BRIDGE_NETWORK}")" \
		|| die "failed to inspect shared network ${HFL_BRIDGE_NETWORK}"
	if [[ "${managed}" != "true" ]]; then
		warn "Retaining shared network ${HFL_BRIDGE_NETWORK}; it was not created by HyperFileLens"
		return 0
	fi
	attached="$(docker network inspect --format \
		'{{range $id, $_ := .Containers}}{{println $id}}{{end}}' \
		"${HFL_BRIDGE_NETWORK}")" \
		|| die "failed to inspect shared network attachments for ${HFL_BRIDGE_NETWORK}"
	if [[ -n "${attached//[[:space:]]/}" ]]; then
		warn "Retaining shared network ${HFL_BRIDGE_NETWORK}; other containers are still attached"
		return 0
	fi
	step "Removing installer-managed shared network ${HFL_BRIDGE_NETWORK} ..."
	if ! docker network rm "${HFL_BRIDGE_NETWORK}" >/dev/null; then
		warn "The shared network removal command reported an error; verifying final state"
	fi
	docker info >/dev/null 2>&1 \
		|| die "Docker became unavailable while verifying shared network cleanup"
	docker network inspect "${HFL_BRIDGE_NETWORK}" >/dev/null 2>&1 \
		&& die "failed to remove installer-managed shared network ${HFL_BRIDGE_NETWORK}"
	MANAGED_BRIDGE_NETWORK_REMOVED=1
	ok "Installer-managed shared network ${HFL_BRIDGE_NETWORK} removed"
}

ensure_bridge_network() {
	if docker network inspect "${HFL_BRIDGE_NETWORK}" >/dev/null 2>&1; then
		local container_id project
		while IFS= read -r container_id; do
			[[ -n "${container_id}" ]] || continue
			project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "${container_id}" 2>/dev/null || true)"
			container_owned_by_installation "${container_id}" \
				|| die "network ${HFL_BRIDGE_NETWORK} is attached to non-HFL container ${container_id} (project ${project:-unknown})"
		done < <(docker network inspect --format '{{range $id, $_ := .Containers}}{{println $id}}{{end}}' "${HFL_BRIDGE_NETWORK}")
		return 0
	fi
	log "Creating shared bridge network ${HFL_BRIDGE_NETWORK}"
	docker network create --label com.hyperfilelens.managed=true "${HFL_BRIDGE_NETWORK}" >/dev/null
}

warn_host_resources() {
	local cpu_count mem_total_kib mem_available_kib
	cpu_count="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 0)"
	if [[ ! "${cpu_count}" =~ ^[0-9]+$ || "${cpu_count}" -lt 4 ]]; then
		warn "fewer than the minimum 4 CPU cores detected (${cpu_count:-unknown}); installation will continue but may be unstable under concurrent load"
	elif [[ "${cpu_count}" -lt 8 ]]; then
		warn "fewer than the recommended 8 CPU cores detected (${cpu_count}); installation will continue"
	fi
	mem_total_kib="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null)"
	mem_available_kib="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null)"
	if [[ "${mem_total_kib:-0}" -lt $((8 * 1024 * 1024)) ]]; then
		warn "less than the minimum 8 GiB physical memory detected; installation will continue but may be unstable under concurrent load"
	elif [[ "${mem_total_kib:-0}" -lt $((16 * 1024 * 1024)) ]]; then
		warn "less than the recommended 16 GiB physical memory detected; installation will continue"
	fi
	if [[ "${mem_available_kib:-0}" -lt $((2500 * 1024)) ]]; then
		warn "less than 2.5 GiB memory is currently available; installation will continue"
	fi
}

preflight_install_capacity() {
	local disk_available_bytes
	local website_bind website_port tenant_bind tenant_port admin_bind admin_port sourcelens_bind sourcelens_port
	warn_host_resources
	disk_available_bytes="$(df -PB1 "$(dirname "${INSTALL_DIR}")" | awk 'NR == 2 {print $4}')"
	[[ "${disk_available_bytes:-0}" -ge $((20 * 1024 * 1024 * 1024)) ]] \
		|| die "at least 20 GiB free disk space is required under $(dirname "${INSTALL_DIR}")"
	website_bind="$(read_env_value HFL_WEBSITE_BIND_ADDRESS)"
	website_port="$(read_env_value HFL_WEBSITE_PORT)"
	tenant_bind="$(read_env_value HFL_TENANT_BIND_ADDRESS)"
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	admin_bind="$(read_env_value HFL_ADMIN_BIND_ADDRESS)"
	admin_port="$(read_env_value HFL_ADMIN_PORT)"
	sourcelens_bind="$(read_env_value SOURCELENS_CONSOLE_BIND_ADDRESS)"
	sourcelens_port="$(read_env_value SOURCELENS_CONSOLE_PORT)"
	python3 - \
		"${website_bind:-0.0.0.0}" "${website_port:-11442}" \
		"${tenant_bind:-0.0.0.0}" "${tenant_port:-11443}" \
		"${admin_bind:-0.0.0.0}" "${admin_port:-11444}" \
		"${sourcelens_bind:-0.0.0.0}" "${sourcelens_port:-11445}" <<'PY'
import socket
import sys

arguments = iter(sys.argv[1:])
for bind_address, raw_port in zip(arguments, arguments):
    port = int(raw_port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        sock.bind((bind_address, port))
    except OSError as exc:
        raise SystemExit(f"host endpoint {bind_address}:{port} is unavailable: {exc}") from exc
    finally:
        sock.close()
PY
	ok "Host capacity checks completed; CPU, memory, and swap recommendations are advisory"
}

read_version_from_dir() {
	local dir=$1
	if [[ -f "${dir}/VERSION" ]]; then
		tr -d ' \t\r\n' < "${dir}/VERSION"
	elif [[ -f "${dir}/MANIFEST.json" ]]; then
		python3 -c "import json; m=json.load(open('${dir}/MANIFEST.json')); print(m.get('artifact_id') if m.get('channel') == 'main' else m['version'])"
	else
		die "cannot read version from ${dir} (missing VERSION and MANIFEST.json)"
	fi
}

read_channel_from_dir() {
	local dir=$1
	if [[ ! -f "${dir}/MANIFEST.json" ]]; then
		printf 'release'
		return
	fi
	python3 - "${dir}/MANIFEST.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(str(manifest.get("channel") or "release").strip())
PY
}

read_image_version_from_dir() {
	local dir=$1
	python3 - "${dir}" <<'PY'
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
manifest_path = root / "MANIFEST.json"
if manifest_path.is_file():
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    value = str(manifest.get("image_version") or "").strip()
    if value:
        print(value)
        raise SystemExit(0)
print((root / "VERSION").read_text(encoding="utf-8").strip())
PY
}

read_runtime_image_from_dir() {
	local dir=$1 role=$2
	python3 - "${dir}/MANIFEST.json" "${role}" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
role = sys.argv[2]
runtime_images = manifest.get("runtime_images") or {}
value = str(runtime_images.get(role) or "").strip()
if not value:
    image_version = str(manifest.get("image_version") or "").strip()
    value = f"hyperfilelens-{role}:{image_version}"
print(value)
PY
}

read_edition_from_dir() {
	local dir=$1
	python3 - "${dir}/MANIFEST.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(str(manifest.get("edition") or "community").strip())
PY
}

read_delivery_mode_from_dir() {
	local dir=$1
	python3 - "${dir}/MANIFEST.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(str((manifest.get("delivery") or {}).get("mode") or "offline").strip())
PY
}

display_edition_from_dir() {
	local edition
	edition="$(read_edition_from_dir "$1" | tr '[:upper:]' '[:lower:]')"
	case "${edition}" in
	community) printf 'Community' ;;
	enterprise) printf 'Enterprise' ;;
	*) printf '%s' "${edition}" ;;
	esac
}

read_minimum_upgrade_version_from_dir() {
	local dir=$1
	python3 - "${dir}/MANIFEST.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(str(manifest.get("minimum_upgrade_version") or "").strip())
PY
}

validate_package_identity() {
	local dir=$1
	python3 - "${dir}" <<'PY'
import json
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
channel = str(manifest.get("channel") or "release").strip()
commit = str(manifest.get("git_commit") or "").strip().lower()
artifact_id = str(manifest.get("artifact_id") or "").strip().lower()
version_file = (root / "VERSION").read_text(encoding="utf-8").strip()
edition = str(manifest.get("edition") or "community").strip()
image_version = str(manifest.get("image_version") or version_file).strip()
extension_commit = str(manifest.get("extension_commit") or "").strip().lower()
runtime_images = manifest.get("runtime_images") or {}
minimum_upgrade_version = str(manifest.get("minimum_upgrade_version") or "").strip()
delivery = manifest.get("delivery") or {"mode": "offline"}
delivery_mode = str(delivery.get("mode") or "offline").strip()

if not re.fullmatch(r"[0-9a-f]{40}", commit):
    raise SystemExit("release manifest has an invalid git_commit")
if channel == "main":
    if not re.fullmatch(r"main-[0-9a-f]{7}", artifact_id):
        raise SystemExit("main package has an invalid artifact_id")
    if artifact_id != f"main-{commit[:7]}":
        raise SystemExit("main package artifact_id does not match git_commit")
    if "version" in manifest:
        raise SystemExit("main package must not declare a release version")
    expected = artifact_id
elif channel == "release":
    version = str(manifest.get("version") or "").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("release package has an invalid version")
    if artifact_id and artifact_id != f"v{version}":
        raise SystemExit("release package artifact_id does not match version")
    expected = version
else:
    raise SystemExit(f"unsupported release channel: {channel}")
if version_file != expected:
    raise SystemExit("VERSION does not match the release manifest identity")
if edition not in {"community", "enterprise"}:
    raise SystemExit("release package has an invalid edition")
if minimum_upgrade_version and not re.fullmatch(
    r"[0-9]+\.[0-9]+\.[0-9]+", minimum_upgrade_version
):
    raise SystemExit("release package has an invalid minimum_upgrade_version")
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", image_version):
    raise SystemExit("release package has an invalid image_version")
if delivery_mode not in {"offline", "registry"}:
    raise SystemExit("release package has an invalid delivery mode")
if not runtime_images:
    runtime_images = {
        "backend": f"hyperfilelens-backend:{image_version}",
        "frontend": f"hyperfilelens-frontend:{image_version}",
    }
if set(runtime_images) != {"backend", "frontend"}:
    raise SystemExit("release package runtime_images must identify backend and frontend")
for role, ref in runtime_images.items():
    if not re.fullmatch(
        rf"hyperfilelens-{role}:[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}",
        str(ref),
    ):
        raise SystemExit(f"release package has an invalid {role} runtime image")
runtime_refs = {
    str(ref)
    for entry in manifest.get("images", [])
    if entry.get("role") == "hyperfilelens"
    for ref in (entry.get("refs") or [])
}
for role, ref in runtime_images.items():
    if ref not in runtime_refs:
        raise SystemExit(
            f"release package runtime image is absent from the HFL archive: {role}"
        )
if delivery_mode == "registry":
    registry_images = delivery.get("registry_images") or []
    if not registry_images:
        raise SystemExit("registry delivery has no runtime images")
    declared_digests = {}
    for entry in manifest.get("images", []):
        refs = [str(ref) for ref in (entry.get("refs") or [])]
        digests = [str(digest) for digest in (entry.get("digests") or [])]
        if len(refs) != len(digests):
            raise SystemExit("registry delivery image refs and digests are incomplete")
        for ref, digest in zip(refs, digests):
            if ref in declared_digests:
                raise SystemExit(f"registry delivery has a duplicate declared image ref: {ref}")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise SystemExit(f"registry delivery has an invalid declared digest for {ref}")
            declared_digests[ref] = digest
    declared_refs = set(declared_digests)
    seen_refs = set()
    for image in registry_images:
        role = str(image.get("role") or "")
        local_ref = str(image.get("local_ref") or "")
        digest = str(image.get("digest") or "")
        sources = image.get("sources") or []
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", role):
            raise SystemExit("registry delivery has an invalid image role")
        valid_local_ref = False
        if role == "hyperfilelens":
            valid_local_ref = bool(
                re.fullmatch(
                    r"hyperfilelens-(?:backend|frontend):"
                    r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}",
                    local_ref,
                )
            )
        elif role in {"sourcelens-backend", "sourcelens-frontend"}:
            component = role[len("sourcelens-") :]
            valid_local_ref = bool(
                re.fullmatch(
                    rf"oneprolabs/sourcelens-{component}:"
                    r"[0-9]+\.[0-9]+\.[0-9]+",
                    local_ref,
                )
            )
        elif role == "sourcelens-nginx":
            valid_local_ref = local_ref == "nginx:stable-alpine"
        elif role == "shared":
            valid_local_ref = local_ref in {"postgres:17", "redis:alpine"}
        if not valid_local_ref:
            raise SystemExit(f"registry delivery has an invalid local image ref: {local_ref}")
        if local_ref not in declared_refs or local_ref in seen_refs:
            raise SystemExit(f"registry delivery has an undeclared or duplicate image ref: {local_ref}")
        seen_refs.add(local_ref)
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise SystemExit(f"registry delivery has an invalid digest for {local_ref}")
        if declared_digests[local_ref] != digest:
            raise SystemExit(f"registry delivery digest differs for {local_ref}")
        if not sources:
            raise SystemExit(f"registry delivery has no source for {local_ref}")
        for source in sources:
            ref = str(source.get("ref") or "")
            if not re.fullmatch(
                r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/[a-z0-9._/-]+:[A-Za-z0-9][A-Za-z0-9._-]{0,127}",
                ref,
            ):
                raise SystemExit(f"registry delivery has an invalid source ref: {ref}")
    if seen_refs != declared_refs:
        missing = sorted(declared_refs - seen_refs)
        raise SystemExit(
            "registry delivery has no source metadata for: " + ", ".join(missing)
        )
    asset_images = delivery.get("asset_images") or []
    if len(asset_images) != 3:
        raise SystemExit("registry delivery must declare three asset images")
    asset_kinds = set()
    for image in asset_images:
        kind = str(image.get("asset_kind") or "")
        local_ref = str(image.get("local_ref") or "")
        digest = str(image.get("digest") or "")
        sources = image.get("sources") or []
        if kind not in {"agent", "gateway", "language"} or kind in asset_kinds:
            raise SystemExit("registry delivery has an invalid asset kind")
        asset_kinds.add(kind)
        if not re.fullmatch(
            rf"hyperfilelens-{kind}-assets:[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}",
            local_ref,
        ):
            raise SystemExit("registry delivery has an invalid asset image ref")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise SystemExit("registry delivery has an invalid asset image digest")
        if len(sources) != 2 or any(
            not re.fullmatch(
                r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/[a-z0-9._/-]+:[A-Za-z0-9][A-Za-z0-9._-]{0,127}",
                str(source.get("ref") or ""),
            )
            for source in sources
        ):
            raise SystemExit("registry delivery has invalid asset image sources")
if edition == "enterprise":
    if not re.fullmatch(r"[0-9a-f]{40}", extension_commit):
        raise SystemExit("Enterprise release package has an invalid extension_commit")
elif extension_commit:
    raise SystemExit("Community release package must not declare extension_commit")
PY
}

read_version() {
	read_version_from_dir "${ROOT}"
}

language_pack_data_root() {
	printf '%s\n' "${ROOT}/data/lang-packs"
}

language_pack_version_root() {
	local version=$1
	[[ "${version}" =~ ^([0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9][A-Za-z0-9.-]*)?|main-[0-9a-f]{7})$ ]] \
		|| die "invalid language-pack application version: ${version}"
	printf '%s/versions/%s\n' "$(language_pack_data_root)" "${version}"
}

random_hex() {
	if command -v openssl >/dev/null 2>&1; then
		openssl rand -hex 32
	else
		python3 -c "import secrets; print(secrets.token_hex(32))"
	fi
}

ensure_data_dirs() {
	local language_base language_root app_version
	language_base="$(language_pack_data_root)"
	app_version="$(read_language_pack_app_version)"
	language_root="$(language_pack_version_root "${app_version}")"
	# Validate and normalize language-pack state before touching catalogs. A
	# damaged state file must never be mistaken for an enabled package.
	update_language_pack_state initialize "" "${language_base}" \
		|| die "cannot prepare data directories while language-pack state is invalid"
	mkdir -p \
		"${ROOT}/data/postgresql" \
		"${ROOT}/data/redis" \
		"${ROOT}/data/logs" \
		"${ROOT}/data/runtime" \
		"${language_root}" \
		"${ROOT}/data/media/agent-releases" \
		"${ROOT}/data/media/enroll-bootstrap" \
		"${ROOT}/data/media/gateway-bootstrap" \
		"${ROOT}/data/media/snapshot-downloads" \
		"${ROOT}/data/staticfiles" \
		"${ROOT}/data/sourcelens/config"
	chmod 0755 "${language_base}" "${language_base}/versions" "${language_root}"
	chmod 0700 "${ROOT}/data/runtime"
	refresh_language_pack_index "${language_root}"
	migrate_legacy_flat_language_packs "${app_version}" "${language_base}" "${language_root}"
}

sync_runtime_media() {
	local packaged_media="${ROOT}/payload/media"
	[[ -d "${packaged_media}" ]] || return 0
	mkdir -p "${ROOT}/data/media"
	rsync -aH "${packaged_media}/" "${ROOT}/data/media/"
	local dir
	for dir in agent-releases enroll-bootstrap gateway-bootstrap; do
		[[ -d "${ROOT}/data/media/${dir}" ]] || continue
		find "${ROOT}/data/media/${dir}" -type d -exec chmod 755 {} +
		find "${ROOT}/data/media/${dir}" -type f -exec chmod 644 {} +
	done
	find "${ROOT}/data/media/agent-releases" -type f -name '*.sh' \
		-exec chmod 755 {} + 2>/dev/null || true
	if [[ -d "${ROOT}/data/media/enroll-bootstrap" ]]; then
		find "${ROOT}/data/media/enroll-bootstrap" -type f -name 'hfl-enroll-*' \
			-exec chmod 755 {} +
	fi
	find "${ROOT}/data/media/gateway-bootstrap" -type f -name '*.sh' \
		-exec chmod 755 {} + 2>/dev/null || true
	prune_minimal_installer_media
}

prune_minimal_installer_media() {
	local media_root="${ROOT}/data/media/enroll-bootstrap"
	local current_version="" candidate="" name=""
	[[ -d "${media_root}" ]] || return 0
	current_version="$(read_version 2>/dev/null || true)"
	if [[ -n "${current_version}" && -d "${media_root}/${current_version}" ]]; then
		touch "${media_root}/${current_version}"
	fi
	while IFS= read -r -d '' candidate; do
		name="$(basename "${candidate}")"
		[[ "${name}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || continue
		[[ "${name}" != "${current_version}" ]] || continue
		if [[ -n "$(find "${candidate}" -maxdepth 0 -mtime +2 -print -quit)" ]]; then
			safe_assert_path_under_dir "${candidate}" "${media_root}" "minimal installer version"
			safe_rm_dir "${candidate}"
			log "Pruned expired minimal installer version ${name}"
		fi
	done < <(find "${media_root}" -mindepth 1 -maxdepth 1 -type d -print0)
	while IFS= read -r -d '' candidate; do
		safe_assert_path_under_dir "${candidate}" "${media_root}" "legacy minimal installer"
		safe_rm_file "${candidate}"
		log "Pruned expired legacy minimal installer $(basename "${candidate}")"
	done < <(find "${media_root}" -maxdepth 1 -type f -name 'hfl-installer-*' -mtime +2 -print0)
}

prune_agent_release_media() {
	local releases="${ROOT}/data/media/agent-releases"
	local desired="" installed="" marker="${ROOT}/data/.platform-gateway-agent-upgrade"
	local action name target
	[[ -d "${releases}" ]] || return 0
	desired="$(read_version 2>/dev/null || true)"
	if [[ -f "${LOCAL_PLATFORM_AGENT_DATA_DIR}/INSTALLED_VERSION" ]]; then
		installed="$(tr -d ' \t\r\n' <"${LOCAL_PLATFORM_AGENT_DATA_DIR}/INSTALLED_VERSION")"
	fi

	while IFS=$'\t' read -r action name; do
		[[ -n "${action}" ]] || continue
		case "${action}" in
		REMOVE)
			target="${releases}/${name}"
			if [[ ! -d "${target}" || -L "${target}" ]]; then
				warn "Skipping unsafe Agent release retention candidate ${target}"
				continue
			fi
			safe_assert_path_under_dir "${target}" "${releases}" "Agent release path"
			safe_rm_dir "${target}"
			log "Removed expired Agent release media ${name}"
			;;
		RETAIN_INVALID)
			warn "Retaining unrecognized or unsafe Agent release media entry ${name}"
			;;
		esac
	done < <(python3 - "${releases}" "${desired}" "${installed}" "${marker}" <<'PY'
from __future__ import annotations

import os
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
desired = sys.argv[2].strip()
installed = sys.argv[3].strip()
marker_path = pathlib.Path(sys.argv[4])
main_pattern = re.compile(r"^main-[0-9a-f]{7}$")
semver_pattern = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

protected = {value for value in (desired, installed) if value}
try:
    marker_version = marker_path.read_text(encoding="utf-8").strip()
except OSError:
    marker_version = ""
if marker_version:
    protected.add(marker_version)

main_entries = []
semver_entries = []
invalid_entries = []
with os.scandir(root) as entries:
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                invalid_entries.append(entry.name)
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            invalid_entries.append(entry.name)
            continue
        if main_pattern.fullmatch(entry.name):
            main_entries.append((stat.st_mtime_ns, entry.name))
            continue
        match = semver_pattern.fullmatch(entry.name)
        if match:
            semver_entries.append((tuple(map(int, match.groups())), entry.name))
            continue
        invalid_entries.append(entry.name)

keep = set(protected)
semver_entries.sort(reverse=True)
keep.update(name for _, name in semver_entries[:3])

main_entries.sort(reverse=True)
ordered_main = [name for _, name in main_entries]
if desired in ordered_main:
    ordered_main.remove(desired)
    ordered_main.insert(0, desired)
keep.update(ordered_main[:3])

for _, name in [*main_entries, *semver_entries]:
    if name not in keep:
        print(f"REMOVE\t{name}")
for name in sorted(invalid_entries):
    print(f"RETAIN_INVALID\t{name}")
PY
	)
}

ensure_tls_certs() {
	validate_tls_pair "${ROOT}/deploy/nginx/certs"
	secure_tls_permissions "${ROOT}/deploy/nginx/certs"
	log "Using existing TLS certificate pair"
}

tls_pair_state() {
	local cert_dir=$1
	local cert="${cert_dir}/tls.crt"
	local key="${cert_dir}/tls.key"
	if [[ -s "${cert}" && -s "${key}" ]]; then
		printf 'complete'
	elif [[ ! -e "${cert}" && ! -e "${key}" ]]; then
		printf 'missing'
	else
		printf 'incomplete'
	fi
}

validate_tls_pair() {
	local cert_dir=$1
	local cert="${cert_dir}/tls.crt"
	local key="${cert_dir}/tls.key"
	local cert_pub key_pub
	[[ "$(tls_pair_state "${cert_dir}")" == "complete" ]] \
		|| die "TLS certificate and key must both exist under ${cert_dir}"
	command -v openssl >/dev/null 2>&1 \
		|| die "openssl is required to validate TLS certificates"
	openssl x509 -in "${cert}" -noout >/dev/null 2>&1 \
		|| die "invalid TLS certificate: ${cert}"
	openssl pkey -in "${key}" -check -noout >/dev/null 2>&1 \
		|| die "invalid TLS private key: ${key}"
	cert_pub="$(openssl x509 -in "${cert}" -pubkey -noout | sha256sum | cut -d' ' -f1)"
	key_pub="$(openssl pkey -in "${key}" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)"
	[[ "${cert_pub}" == "${key_pub}" ]] \
		|| die "TLS certificate and private key do not match under ${cert_dir}"
	openssl x509 -in "${cert}" -checkend 0 -noout >/dev/null 2>&1 \
		|| die "TLS certificate is expired or not yet valid: ${cert}"
	if ! openssl x509 -in "${cert}" -checkend 2592000 -noout >/dev/null 2>&1; then
		warn "TLS certificate expires within 30 days: ${cert}"
	fi
}

secure_tls_permissions() {
	local cert_dir=$1
	chmod 644 "${cert_dir}/tls.crt"
	chmod 600 "${cert_dir}/tls.key"
	[[ ! -f "${cert_dir}/root-ca.crt" ]] || chmod 644 "${cert_dir}/root-ca.crt"
}

validate_default_tls_bundle() {
	local cert_dir=$1
	for required in tls.crt tls.key root-ca.crt SHA256SUMS README.md; do
		[[ -s "${cert_dir}/${required}" ]] \
			|| die "default TLS bundle is missing ${cert_dir}/${required}"
	done
	(
		cd "${cert_dir}"
		sha256sum --strict --check SHA256SUMS >/dev/null
	) || die "default TLS bundle checksum validation failed under ${cert_dir}"
	validate_tls_pair "${cert_dir}"
	openssl verify -CAfile "${cert_dir}/root-ca.crt" "${cert_dir}/tls.crt" >/dev/null 2>&1 \
		|| die "default TLS certificate is not signed by root-ca.crt"
}

sync_default_tls_bundle() {
	local source_dir=$1
	local target_dir="${ROOT}/deploy/nginx/certs"
	case "$(tls_pair_state "${target_dir}")" in
	complete)
		log "Preserving existing TLS certificate directory"
		validate_tls_pair "${target_dir}"
		secure_tls_permissions "${target_dir}"
		;;
	missing)
		step "Installing repository-pinned default TLS certificates ..."
		mkdir -p "${target_dir}"
		rsync -aH "${source_dir}/" "${target_dir}/"
		validate_tls_pair "${target_dir}"
		secure_tls_permissions "${target_dir}"
		;;
	incomplete)
		die "existing TLS certificate pair is incomplete under ${target_dir}"
		;;
	esac
}

ensure_env_file() {
	local env_file="${ROOT}/.env"
	local example="${ROOT}/.env.example"
	[[ -f "${example}" ]] || die "missing .env.example"

	if [[ -f "${env_file}" ]]; then
		chmod 600 "${env_file}"
		log ".env already exists; synchronizing missing keys"
		sync_env_from_example "${example}"
		return 0
	fi

	local version image_version edition backend_image frontend_image channel secret db_pass host
	version="$(read_version)"
	image_version="$(read_image_version_from_dir "${ROOT}")"
	edition="$(read_edition_from_dir "${ROOT}")"
	backend_image="$(read_runtime_image_from_dir "${ROOT}" backend)"
	frontend_image="$(read_runtime_image_from_dir "${ROOT}" frontend)"
	channel="$(read_channel_from_dir "${ROOT}")"
	secret="$(random_hex)"
	db_pass="$(random_hex | cut -c1-32)"
	host="${PUBLIC_HOST}"
	if [[ -z "${host}" ]]; then
		host="$(hostname -I 2>/dev/null | awk '{ for (i = 1; i <= NF; i++) if (!found && $i ~ /^[0-9]+\./) { print $i; found = 1 } }' || true)"
	fi
	[[ -n "${host}" ]] || host="127.0.0.1"

	step "Creating .env from .env.example ..."
	cp "${example}" "${env_file}"
	chmod 600 "${env_file}"
	python3 - "${env_file}" "${version}" "${image_version}" "${edition}" \
		"${backend_image}" "${frontend_image}" "${channel}" "${secret}" "${db_pass}" "${host}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
(
    version,
    image_version,
    edition,
    backend_image,
    frontend_image,
    channel,
    secret,
    db_pass,
    host,
) = sys.argv[2:11]
text = path.read_text(encoding="utf-8")

def sub_key(name, value):
    global text
    pattern = rf"^({re.escape(name)}=).*$"
    if re.search(pattern, text, flags=re.M):
        text = re.sub(pattern, lambda m, v=value: f"{m.group(1)}{v}", text, count=1, flags=re.M)
    else:
        text = text.rstrip() + f"\n{name}={value}\n"

sub_key("AGENT_VERSION", version)
sub_key("APP_VERSION", image_version)
sub_key("HFL_PRODUCT_VERSION", version)
sub_key("HFL_EDITION", edition)
sub_key("HFL_BACKEND_IMAGE", backend_image)
sub_key("HFL_FRONTEND_IMAGE", frontend_image)
sub_key("HFL_GATEWAY_VERSION", image_version)
sub_key("HFL_RELEASE_CHANNEL", channel)
sub_key("SECRET_KEY", secret)
sub_key("POSTGRES_PASSWORD", db_pass)
sub_key("DJANGO_DEBUG", "false")
sub_key("SENTRY_ENVIRONMENT", "")
sub_key("HFL_EMAIL_SIGNUP_ENABLED", "false")
sub_key("HFL_EMAIL_CODE_LOGIN_ENABLED", "true")
sub_key("HFL_GOOGLE_OAUTH_ENABLED", "false")
sub_key("HFL_PLATFORM_OPS_ENABLED", "true")
sub_key("TURNSTILE_ENABLED", "false")
tenant_port = "11443"
frontend_url = f"https://{host}:{tenant_port}"
sub_key("FRONTEND_URL", frontend_url)
sub_key(
    "DJANGO_ALLOWED_HOSTS",
    "*" if edition == "community" else f"localhost,127.0.0.1,{host}",
)
sub_key(
    "CSRF_TRUSTED_ORIGINS",
    f"https://localhost:{tenant_port},https://127.0.0.1:{tenant_port},{frontend_url}",
)
sub_key(
    "CORS_ALLOWED_ORIGINS",
    f"https://localhost:{tenant_port},https://127.0.0.1:{tenant_port},{frontend_url}",
)
path.write_text(text, encoding="utf-8")
PY
	chmod 600 "${env_file}"
	reconcile_hfl_extensions_env "${env_file}" "${example}"
	log ".env created (fixed login credentials, generated internal secrets, DJANGO_DEBUG=false)"
	sync_env_from_example "${example}"
}

apply_runtime_configuration() {
	local helper="${ROOT}/apply-runtime-config.py"
	local -a args=(--env-file "${ROOT}/.env" --direct-host "${PUBLIC_HOST}" --public-url "${PUBLIC_URL}" --admin-public-url "${ADMIN_PUBLIC_URL}")
	[[ -f "${helper}" ]] || die "missing runtime configuration helper: ${helper}"
	if [[ -n "${RUNTIME_ENV_FILE}" ]]; then
		args+=(--runtime-env-file "${RUNTIME_ENV_FILE}")
	fi
	step "Applying final runtime configuration before service startup ..."
	python3 "${helper}" "${args[@]}"
	chmod 600 "${ROOT}/.env"
}

validate_runtime_configuration() {
	local helper="$1"
	local -a args=(--env-file "${ROOT}/.env" --direct-host "${PUBLIC_HOST}" --public-url "${PUBLIC_URL}" --admin-public-url "${ADMIN_PUBLIC_URL}" --validate-only)
	[[ -f "${helper}" ]] || die "missing runtime configuration helper: ${helper}"
	if [[ -n "${RUNTIME_ENV_FILE}" ]]; then
		args+=(--runtime-env-file "${RUNTIME_ENV_FILE}")
	fi
	step "Validating staged runtime configuration before pausing services ..."
	python3 "${helper}" "${args[@]}"
}

runtime_configuration_helper_from_source() {
	local source_root=$1
	if [[ -f "${source_root}/apply-runtime-config.py" ]]; then
		printf '%s' "${source_root}/apply-runtime-config.py"
		return 0
	fi
	if [[ -f "${source_root}/deploy/installer/apply-runtime-config.py" ]]; then
		printf '%s' "${source_root}/deploy/installer/apply-runtime-config.py"
		return 0
	fi
	return 1
}

preflight_package_layout() {
	local require_blue_green=${1:-1}
	local delivery_mode
	step "Checking release package layout..."
	[[ -f "${ROOT}/MANIFEST.json" ]] || die "missing MANIFEST.json"
	[[ -f "${ROOT}/docker-compose.yml" ]] || die "missing docker-compose.yml"
	if [[ "${require_blue_green}" -eq 1 ]]; then
		[[ -f "${ROOT}/deploy/nginx/web.conf" ]] || die "missing internal Web pool configuration"
		[[ -f "${ROOT}/deploy/nginx/snippets/hfl-active-upstreams.conf" ]] \
			|| die "missing blue/green upstream configuration"
		[[ -f "${ROOT}/deploy/blue-green/active-color" ]] \
			|| die "missing blue/green initial state"
	fi
	delivery_mode="$(read_delivery_mode_from_dir "${ROOT}")"
	if [[ "${delivery_mode}" == "offline" ]]; then
		[[ -f "${ROOT}/images/00-hyperfilelens.tar.gz" ]] || die "missing HFL image archive"
		[[ -f "${ROOT}/images/01-postgres-17.tar.gz" ]] || die "missing PostgreSQL image archive"
		[[ -f "${ROOT}/images/02-redis-alpine.tar.gz" ]] || die "missing Redis image archive"
	elif [[ "${delivery_mode}" != "registry" ]]; then
		die "unsupported release delivery mode: ${delivery_mode}"
	fi
	validate_package_identity "${ROOT}"
	log "Release package check passed"
}

preflight_blue_green_source() {
	local source_root=$1
	[[ -f "${source_root}/deploy/nginx/web.conf" ]] \
		|| die "upgrade package is missing internal Web pool configuration"
	[[ -f "${source_root}/deploy/nginx/snippets/hfl-active-upstreams.conf" ]] \
		|| die "upgrade package is missing blue/green upstream configuration"
	[[ -f "${source_root}/deploy/blue-green/active-color" ]] \
		|| die "upgrade package is missing blue/green initial state"
}

stack_containers_present() {
	require_docker
	local count
	count="$(compose_all_profiles ps -q 2>/dev/null | wc -l | tr -d ' ')"
	[[ "${count}" -gt 0 ]]
}

wait_for_hfl_health() {
	local timeout_seconds="${HFL_HEALTH_TIMEOUT_SECONDS:-600}"
	[[ "${timeout_seconds}" =~ ^[1-9][0-9]*$ ]] || die "HFL_HEALTH_TIMEOUT_SECONDS must be positive"
	local color
	color="$(read_active_color)" || { warn "active blue/green color is unavailable"; return 1; }
	local -a services=(postgres redis worker scheduler "api-${color}" "web-${color}" nginx)
	step "Waiting for HyperFileLens health checks (timeout ${timeout_seconds}s) ..."
	if wait_for_services_health "${timeout_seconds}" "${services[@]}" \
		&& wait_for_public_endpoints; then
		ok "HyperFileLens health gate passed"
		return 0
	fi
	warn "HyperFileLens health gate timed out"
	compose_all_profiles ps || true
	return 1
}

sourcelens_web_service() {
	local services
	services="$(sourcelens_compose config --services 2>/dev/null || true)"
	if grep -Fxq web <<<"${services}"; then
		printf 'web\n'
	elif grep -Fxq ui <<<"${services}"; then
		# HFL-only upgrades may intentionally retain an older SourceLens runtime.
		printf 'ui\n'
	else
		# New bundles use Web; keep that as the safe default for partial fixtures
		# and for failures that are reported by the normal health loop below.
		printf 'web\n'
	fi
}

wait_for_sourcelens_health() {
	[[ "$(configured_sourcelens_mode)" == "bundled" ]] || return 0
	if ! sourcelens_installed; then
		warn "Bundled SourceLens is configured but its runtime is not installed"
		return 1
	fi
	local timeout_seconds="${SOURCELENS_HEALTH_TIMEOUT_SECONDS:-600}"
	[[ "${timeout_seconds}" =~ ^[1-9][0-9]*$ ]] \
		|| die "SOURCELENS_HEALTH_TIMEOUT_SECONDS must be positive"
	local port
	port="$(read_env_value SOURCELENS_CONSOLE_PORT)"
	[[ -n "${port}" ]] || port=11445
	local web_service
	web_service="$(sourcelens_web_service)"
	local -a services=(api "${web_service}" worker scheduler postgres redis nginx)
	step "Waiting for bundled SourceLens service and HTTPS health (timeout ${timeout_seconds}s) ..."
	local deadline=$((SECONDS + timeout_seconds))
	while ((SECONDS < deadline)); do
		local ready=1 service cid status service_count
		for service in "${services[@]}"; do
			service_count=0
			while IFS= read -r cid; do
				[[ -n "${cid}" ]] || continue
				service_count=$((service_count + 1))
				status="$(container_health_status "${cid}")"
				if [[ "${status}" != "healthy" && "${status}" != "running" ]]; then
					ready=0
					break
				fi
			done < <(sourcelens_compose ps -q "${service}" 2>/dev/null)
			if [[ "${service_count}" -eq 0 ]]; then
				ready=0
			fi
			[[ "${ready}" -eq 1 ]] || break
		done
		if [[ "${ready}" -eq 1 ]] \
			&& curl -kfsS "https://127.0.0.1:${port}/" >/dev/null 2>&1; then
			ok "Bundled SourceLens health gate passed"
			return 0
		fi
		sleep 5
	done
	warn "Bundled SourceLens service or HTTPS health gate timed out"
	sourcelens_compose ps || true
	return 1
}

load_images_from_manifest() {
	local skip_sourcelens=${1:-0}
	local package_root=${2:-${ROOT}}
	local sourcelens_mode
	sourcelens_mode="$(configured_sourcelens_mode)"
	if [[ "${sourcelens_mode}" == "external" ]]; then
		skip_sourcelens=1
	fi
	python3 - "${package_root}" "${skip_sourcelens}" <<'PY'
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time

root = pathlib.Path(sys.argv[1])
skip_sourcelens = sys.argv[2] == "1"
with (root / "MANIFEST.json").open(encoding="utf-8") as fh:
    manifest = json.load(fh)
delivery = manifest.get("delivery") or {"mode": "offline"}
delivery_mode = str(delivery.get("mode") or "offline")
online_child = os.environ.get("HFL_ONLINE_CHILD") == "1"
registry_retry_delay = os.environ.get("HFL_REGISTRY_PULL_RETRY_DELAY_SECONDS", "15")
registry_retry_delay_seconds = (
    min(int(registry_retry_delay), 60) if registry_retry_delay.isdecimal() else 15
)
registry_pull_attempts = 5
registry_retry_max_delay_seconds = 60
transient_registry_error = re.compile(
    r"network is unreachable|no route to host|connection (?:refused|reset|timed out)"
    r"|i/o timeout|context deadline exceeded|tls handshake timeout|client\.timeout"
    r"|request canceled|unexpected eof|short read|unexpected commit digest"
    r"|too many requests"
    r"|(?:http (?:response )?status|status(?: code)?(?: from [^:\n]+)?)"
    r"[^0-9\n]{0,16}(?:429|5[0-9]{2})",
    re.IGNORECASE,
)


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_image(ref: str) -> dict:
    tag = ref.split("@", 1)[0]
    completed = subprocess.run(
        ["docker", "image", "inspect", tag],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return {}
    try:
        inspected = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {}
    if not isinstance(inspected, list) or len(inspected) != 1:
        return {}
    return inspected[0] if isinstance(inspected[0], dict) else {}


def verify_revision(ref: str, role: str) -> None:
    if not role.startswith("hyperfilelens"):
        return
    expected_revision = str(manifest.get("git_commit", "")).strip()
    if not expected_revision:
        raise SystemExit("release manifest has no git_commit")
    config = inspect_image(ref).get("Config") or {}
    labels = config.get("Labels") or {}
    actual_revision = str(labels.get("org.opencontainers.image.revision", ""))
    if actual_revision != expected_revision:
        raise SystemExit(
            f"image {ref} revision {actual_revision or '<missing>'} "
            f"does not match release {expected_revision}"
        )


def has_expected_digest(ref: str, digest: str) -> bool:
    inspected = inspect_image(ref)
    repo_digests = inspected.get("RepoDigests") or []
    return any(
        isinstance(value, str) and value.rsplit("@", 1)[-1] == digest
        for value in repo_digests
    )


def registry_retry_delay_for_attempt(completed_attempt: int) -> int:
    return min(
        registry_retry_delay_seconds * (2 ** (completed_attempt - 1)),
        registry_retry_max_delay_seconds,
    )


def registry_display_name(region: str) -> str:
    return "Alibaba Cloud" if region == "cn" else "Docker Hub"


if delivery_mode == "registry":
    selected_region = os.environ.get("HFL_REGISTRY_REGION", "").strip()
    if selected_region not in {"cn", "global"}:
        raise SystemExit("registry delivery requires HFL_REGISTRY_REGION=cn or global")
    registry_name = registry_display_name(selected_region)
    registry_images = [
        image
        for image in (delivery.get("registry_images") or [])
        if not (
            skip_sourcelens
            and str(image.get("role", "")).startswith("sourcelens")
        )
    ]
    for index, image in enumerate(registry_images, start=1):
        local_ref = str(image.get("local_ref") or "")
        digest = str(image.get("digest") or "")
        declared_sources = image.get("sources") or []
        sources_by_region = {
            str(source.get("region") or ""): source for source in declared_sources
        }
        if len(declared_sources) != 2 or set(sources_by_region) != {"cn", "global"}:
            raise SystemExit(
                f"registry image sources must contain cn and global regions: {local_ref}"
            )
        source = sources_by_region[selected_region]
        pulled = ""
        errors = []
        if online_child:
            print(
                f"[....] Verifying prepared runtime image "
                f"({index}/{len(registry_images)}): {local_ref}@{digest}"
            )
        else:
            print(
                f"[....] Resolving registry image ({index}/{len(registry_images)}): "
                f"{local_ref}@{digest}"
            )
        if has_expected_digest(local_ref, digest):
            verify_revision(local_ref, str(image.get("role") or ""))
            if online_child:
                print(
                    f"[ OK ] Runtime image {index}/{len(registry_images)} "
                    f"verified · {local_ref}@{digest}"
                )
            else:
                print(f"[ OK ] Reusing registry image: {local_ref}@{digest}")
            continue
        source_ref = str(source.get("ref") or "")
        repository = source_ref.rsplit(":", 1)[0]
        immutable_ref = f"{repository}@{digest}"
        for attempt in range(1, registry_pull_attempts + 1):
            completed = subprocess.run(
                ["docker", "pull", "--platform", "linux/amd64", immutable_ref],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if completed.returncode == 0:
                pulled = immutable_ref
                break
            output = completed.stdout.strip()
            errors.append(f"{immutable_ref}: {output[-500:]}")
            if (
                attempt < registry_pull_attempts
                and transient_registry_error.search(output)
            ):
                delay = registry_retry_delay_for_attempt(attempt)
                print(
                    f"[WARN] Temporary {registry_name} image download error; "
                    f"retrying in {delay} seconds "
                    f"({attempt + 1}/{registry_pull_attempts})"
                )
                time.sleep(delay)
                continue
            break
        if not pulled:
            print(
                f"[install.sh] ERROR: selected {registry_name} registry "
                f"could not provide {local_ref}",
                file=sys.stderr,
            )
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            raise SystemExit(1)
        subprocess.run(["docker", "tag", pulled, local_ref], check=True)
        if not has_expected_digest(local_ref, digest):
            raise SystemExit(f"registry image digest was not retained locally: {local_ref}")
        verify_revision(local_ref, str(image.get("role") or ""))
        if online_child:
            print(
                f"[ OK ] Runtime image {index}/{len(registry_images)} "
                f"verified · {local_ref}@{digest}"
            )
        else:
            print(f"[ OK ] Verified registry image: {local_ref}@{digest}")
    if online_child:
        print(f"[ OK ] All {len(registry_images)} prepared runtime images are verified")
    else:
        print(f"[ OK ] Processed {len(registry_images)} registry image(s)")
    raise SystemExit(0)
if delivery_mode != "offline":
    raise SystemExit(f"unsupported release delivery mode: {delivery_mode}")

entries = [
    entry
    for entry in manifest.get("images", [])
    if not (
        skip_sourcelens
        and str(entry.get("role", "")).startswith("sourcelens")
    )
]
for index, entry in enumerate(entries, start=1):
    rel = entry.get("file", "")
    path = root / rel
    refs = entry.get("refs", [])
    if not path.is_file():
        print(f"[install.sh] ERROR: missing image archive {path}", file=sys.stderr)
        sys.exit(1)
    expected = str(entry.get("sha256", ""))
    if expected and sha256_file(path) != expected:
        print(f"[install.sh] ERROR: sha256 mismatch for {rel}", file=sys.stderr)
        sys.exit(1)
    print(f"[....] Loading container image archive ({index}/{len(entries)}): {rel}")
    subprocess.run(["docker", "load", "-i", str(path)], check=True)
    missing = [ref for ref in refs if not inspect_image(ref)]
    if missing:
        print(
            f"[install.sh] ERROR: archive {rel} did not load expected refs: "
            + ", ".join(missing),
            file=sys.stderr,
        )
        sys.exit(1)
    if entry.get("role") == "hyperfilelens":
        for ref in refs:
            verify_revision(ref, "hyperfilelens")
    print(f"[ OK ] Verified image references: {', '.join(refs)}")
print(f"[ OK ] Processed {len(entries)} container image archive(s)")
PY
}

sync_env_from_example() {
	local example=$1
	local env_file="${ROOT}/.env"
	local sync_script="$(dirname "${example}")/sync-env.py"
	[[ -f "${example}" ]] || return 0
	[[ -f "${sync_script}" ]] || die "missing environment sync script: ${sync_script}"
	[[ -f "${env_file}" ]] && chmod 600 "${env_file}"
	step "Merging missing keys from .env.example into .env ..."
	python3 "${sync_script}" --env-file "${env_file}" --example "${example}" --maintenance-defaults
	chmod 600 "${env_file}"
	reconcile_hfl_extensions_env "${env_file}" "${example}"
}

reconcile_hfl_extensions_env() {
	# Empty HFL_EXTENSIONS= in .env overrides Dockerfile ENV and disables baked plugins.
	# - Example has a non-empty value → fill missing/empty .env from example (Enterprise).
	# - Example omits the key (Community) → remove any previous extension setting.
	# Known legacy container paths are migrated; other non-empty Enterprise
	# operator overrides are preserved.
	local env_file=$1
	local example=$2
	[[ -f "${env_file}" ]] || return 0
	python3 - "${env_file}" "${example}" <<'PY'
import pathlib
import re
import sys

env_path = pathlib.Path(sys.argv[1])
example_path = pathlib.Path(sys.argv[2])
env_text = env_path.read_text(encoding="utf-8")
example_text = example_path.read_text(encoding="utf-8") if example_path.is_file() else ""

def read_key(text, key):
    m = re.search(rf"(?m)^[ \t]*{re.escape(key)}=(.*)$", text)
    if not m:
        return None
    return m.group(1).strip().strip("'\"")

def split_paths(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]

def migrate_legacy_extension_paths(env_value, example_value):
    old_prefix = "/opt/hfl/extensions/"
    new_prefix = "/opt/hyperfilelens/extensions/"
    old_paths = split_paths(env_value)
    new_paths = split_paths(example_value)
    if not old_paths or len(old_paths) != len(new_paths):
        return None
    if any(not path.startswith(old_prefix) for path in old_paths):
        return None
    migrated = [
        f"{new_prefix}{path[len(old_prefix):]}"
        for path in old_paths
    ]
    return ",".join(migrated) if migrated == new_paths else None

example_val = read_key(example_text, "HFL_EXTENSIONS")
env_val = read_key(env_text, "HFL_EXTENSIONS")

if example_val:
    if env_val is None:
        env_text = env_text.rstrip() + f"\nHFL_EXTENSIONS={example_val}\n"
    elif env_val == "":
        env_text = re.sub(
            r"(?m)^[ \t]*HFL_EXTENSIONS=.*$",
            f"HFL_EXTENSIONS={example_val}",
            env_text,
            count=1,
        )
    else:
        migrated = migrate_legacy_extension_paths(env_val, example_val)
        if migrated is None:
            raise SystemExit(0)
        env_text = re.sub(
            r"(?m)^[ \t]*HFL_EXTENSIONS=.*$",
            f"HFL_EXTENSIONS={migrated}",
            env_text,
            count=1,
        )
elif env_val is not None:
    env_text = re.sub(r"(?m)^[ \t]*HFL_EXTENSIONS=.*\n?", "", env_text)
else:
    raise SystemExit(0)

env_path.write_text(env_text, encoding="utf-8")
PY
}

pin_gateway_version_if_missing() {
	local fallback_version=$1 env_file="${ROOT}/.env"
	[[ -f "${env_file}" ]] || return 0
	python3 - "${env_file}" "${fallback_version}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
fallback = sys.argv[2]
text = path.read_text(encoding="utf-8")
match = re.search(r"^HFL_GATEWAY_VERSION=(.*)$", text, flags=re.M)
if match and match.group(1).strip():
    raise SystemExit(0)
if match:
    text = re.sub(
        r"^HFL_GATEWAY_VERSION=.*$",
        f"HFL_GATEWAY_VERSION={fallback}",
        text,
        count=1,
        flags=re.M,
    )
else:
    text = text.rstrip() + f"\nHFL_GATEWAY_VERSION={fallback}\n"
path.write_text(text, encoding="utf-8")
PY
}

update_env_versions() {
	local version=$1
	local channel=$2
	local image_version=${3:-$1}
	local edition=${4:-community}
	local backend_image=${5:-hyperfilelens-backend:${image_version}}
	local frontend_image=${6:-hyperfilelens-frontend:${image_version}}
	python3 - "${ROOT}" "${version}" "${channel}" "${image_version}" \
		"${edition}" "${backend_image}" "${frontend_image}" <<'PY'
import pathlib, re, sys
root = pathlib.Path(sys.argv[1])
version = sys.argv[2]
channel = sys.argv[3]
image_version = sys.argv[4]
edition, backend_image, frontend_image = sys.argv[5:8]
env = root / ".env"
if not env.exists():
    raise SystemExit(0)
text = env.read_text(encoding="utf-8")
for key, value in (
    ("AGENT_VERSION", version),
    ("APP_VERSION", image_version),
    ("HFL_PRODUCT_VERSION", version),
    ("HFL_EDITION", edition),
    ("HFL_BACKEND_IMAGE", backend_image),
    ("HFL_FRONTEND_IMAGE", frontend_image),
):
    pattern = rf"^({re.escape(key)}=).*$"
    if re.search(pattern, text, flags=re.M):
        text = re.sub(pattern, lambda m, v=value: f"{m.group(1)}{v}", text, count=1, flags=re.M)
    else:
        text = text.rstrip() + f"\n{key}={value}\n"
pattern = r"^(HFL_RELEASE_CHANNEL=).*$"
if re.search(pattern, text, flags=re.M):
    text = re.sub(pattern, rf"\g<1>{channel}", text, count=1, flags=re.M)
else:
    text = text.rstrip() + f"\nHFL_RELEASE_CHANNEL={channel}\n"
env.write_text(text, encoding="utf-8")
PY
}

backup_env_and_data() {
	local target_dir=$1 archive rc
	archive="${target_dir}/config-and-data.tar.gz"
	step "Backing up config and non-database data -> ${archive} ..."
	local -a items=()
	[[ -f "${ROOT}/.env" ]] && items+=(".env")
	[[ -d "${ROOT}/deploy/nginx/certs" ]] && items+=("deploy/nginx/certs")
	[[ -d "${ROOT}/data" ]] && items+=("data")
	if ((${#items[@]} == 0)); then
		warn "nothing to back up (.env, TLS certificates, and data/ missing); skipping"
		return 0
	fi
	set +e
	tar -czf "${archive}.part" \
		--exclude='data/postgresql' \
		--exclude='data/sourcelens/postgresql' \
		--exclude='data/redis' \
		--exclude='data/sourcelens/redis' \
		--exclude='data/logs' \
		--exclude='data/sourcelens/logs' \
		-C "${ROOT}" "${items[@]}"
	rc=$?
	set -e
	if [[ "${rc}" -gt 1 ]]; then
		return "${rc}"
	fi
	if [[ "${rc}" -eq 1 ]]; then
		warn "backup completed with warnings (live files such as nginx logs changed during archive)"
	fi
	mv "${archive}.part" "${archive}" || return 1
	chmod 600 "${archive}" || return 1
	log "Backup complete: ${archive}"
}

backup_postgresql_dump() {
	local target_dir=$1
	[[ -f "${ROOT}/.env" ]] || return 0
	if ! command -v docker >/dev/null 2>&1 \
		|| ! docker info >/dev/null 2>&1 \
		|| ! hfl_compose_resolve 2.20.0; then
		warn "Docker Compose is unavailable; a complete managed backup cannot be created"
		BACKUP_DATABASES_COMPLETE=0
		return 0
	fi
	COMPOSE=("${HFL_COMPOSE[@]}")
	local cid
	if ! cid="$(compose_in_root ps -q postgres 2>/dev/null | head -1)"; then
		warn "Unable to inspect PostgreSQL; a complete managed backup cannot be created"
		BACKUP_DATABASES_COMPLETE=0
		return 0
	fi
	if [[ -z "${cid}" ]]; then
		warn "PostgreSQL is not running; no new managed backup will replace existing valid backups"
		BACKUP_DATABASES_COMPLETE=0
		return 0
	fi
	local dump globals
	dump="${target_dir}/hyperfilelens-postgresql.dump"
	globals="${target_dir}/hyperfilelens-postgresql-globals.sql"
	step "Creating consistent PostgreSQL logical backup ..."
	compose_in_root exec -T postgres sh -ec \
		'exec pg_dump -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-hyperfilelens}" -Fc' \
		>"${dump}.part" || return 1
	compose_in_root exec -T postgres sh -ec \
		'exec pg_dumpall -U "${POSTGRES_USER:-postgres}" --globals-only' \
		>"${globals}.part" || return 1
	[[ -s "${dump}.part" && -s "${globals}.part" ]] || return 1
	mv "${dump}.part" "${dump}" || return 1
	mv "${globals}.part" "${globals}" || return 1
	chmod 600 "${dump}" "${globals}" || return 1
	ok "PostgreSQL logical backup created"

	if sourcelens_installed; then
		local sl_cid sl_dump sl_globals
		if ! sl_cid="$(sourcelens_compose ps -q postgres 2>/dev/null | head -1)"; then
			warn "Unable to inspect bundled SourceLens PostgreSQL; no new managed backup will replace existing valid backups"
			BACKUP_DATABASES_COMPLETE=0
			return 0
		fi
		if [[ -n "${sl_cid}" ]]; then
			sl_dump="${target_dir}/sourcelens-postgresql.dump"
			sl_globals="${target_dir}/sourcelens-postgresql-globals.sql"
			step "Creating consistent bundled SourceLens PostgreSQL backup ..."
			sourcelens_compose exec -T postgres sh -ec \
				'exec pg_dump -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-backend}" -Fc' \
				>"${sl_dump}.part" || return 1
			sourcelens_compose exec -T postgres sh -ec \
				'exec pg_dumpall -U "${POSTGRES_USER:-postgres}" --globals-only' \
				>"${sl_globals}.part" || return 1
			[[ -s "${sl_dump}.part" && -s "${sl_globals}.part" ]] || return 1
			mv "${sl_dump}.part" "${sl_dump}" || return 1
			mv "${sl_globals}.part" "${sl_globals}" || return 1
			chmod 600 "${sl_dump}" "${sl_globals}" || return 1
			ok "Bundled SourceLens PostgreSQL logical backup created"
		else
			warn "Bundled SourceLens PostgreSQL is not running; no new managed backup will replace existing valid backups"
			BACKUP_DATABASES_COMPLETE=0
		fi
	fi
}

backup_redis_data() {
	local target_dir=$1
	if [[ -f "${ROOT}/data/redis/dump.rdb" ]]; then
		install -m 0600 "${ROOT}/data/redis/dump.rdb" "${target_dir}/hyperfilelens-redis.rdb" || return 1
	fi
	if [[ -f "${ROOT}/data/sourcelens/redis/dump.rdb" ]]; then
		install -m 0600 "${ROOT}/data/sourcelens/redis/dump.rdb" "${target_dir}/sourcelens-redis.rdb" || return 1
	fi
}

backup_running_image_metadata() {
	local target_dir=$1 id name ref image_id
	local -a ids=()
	if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
		mapfile -t ids < <(
			{
				compose_in_root ps -aq 2>/dev/null || true
				sourcelens_installed && sourcelens_compose ps -aq 2>/dev/null || true
				docker ps -aq --no-trunc \
					--filter 'label=com.hyperfilelens.managed=true' \
					--filter 'label=com.hyperfilelens.component=gateway-lensnode' 2>/dev/null || true
			} | awk 'NF && !seen[$0]++'
		)
	fi
	((${#ids[@]})) || return 0
	: >"${target_dir}/running-images.tsv.part" || return 1
	for id in "${ids[@]}"; do
		name="$(docker inspect --format '{{.Name}}' "${id}" 2>/dev/null | sed 's#^/##' || true)"
		ref="$(docker inspect --format '{{.Config.Image}}' "${id}" 2>/dev/null || true)"
		image_id="$(docker inspect --format '{{.Image}}' "${id}" 2>/dev/null || true)"
		[[ -n "${name}" && -n "${ref}" && -n "${image_id}" ]] || continue
		printf '%s\t%s\t%s\n' "${name}" "${ref}" "${image_id}" >>"${target_dir}/running-images.tsv.part"
	done
	if [[ -s "${target_dir}/running-images.tsv.part" ]]; then
		mv "${target_dir}/running-images.tsv.part" "${target_dir}/running-images.tsv" || return 1
		chmod 600 "${target_dir}/running-images.tsv" || return 1
	else
		rm -f "${target_dir}/running-images.tsv.part"
	fi
}

write_backup_manifest() {
	local target_dir=$1 stamp=$2
	python3 - "${target_dir}" "${stamp}" "$(read_version 2>/dev/null || true)" <<'PY' || return 1
import hashlib
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
files = []
for path in sorted(root.iterdir()):
    if not path.is_file() or path.name == "backup-manifest.json" or path.name.endswith(".part"):
        continue
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    files.append({"name": path.name, "size": path.stat().st_size, "sha256": digest.hexdigest()})
manifest = {
    "format": 1,
    "created_at": sys.argv[2],
    "version": sys.argv[3],
    "complete": True,
    "files": files,
}
(root / "backup-manifest.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
PY
	chmod 600 "${target_dir}/backup-manifest.json" || return 1
}

prune_upgrade_backups() {
	python3 - "${ROOT}/backup" "${ROOT}/deploy/upgrades" <<'PY' || return 1
import datetime
import json
import pathlib
import re
import shutil
import sys
import time

root = pathlib.Path(sys.argv[1])
transactions = pathlib.Path(sys.argv[2])
if not root.is_dir():
    raise SystemExit(0)

protected = set()
now = time.time()
if transactions.is_dir():
    for state in transactions.glob("*/state"):
        values = {}
        for line in state.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        # Only an active transaction may still need its backup for recovery.
        # Failed transactions are recorded for diagnostics but must not pin
        # multi-gigabyte backup sets forever after a later upgrade succeeds.
        if values.get("status") != "active":
            continue
        try:
            updated_at = datetime.datetime.fromisoformat(
                values.get("updated_at", "").replace("Z", "+00:00")
            ).timestamp()
        except (TypeError, ValueError):
            continue
        if now - updated_at > 24 * 60 * 60:
            continue
        backup_dir = values.get("backup_dir", "")
        backup_path = pathlib.Path(backup_dir)
        try:
            managed = backup_path.parent.resolve() == root.resolve()
        except OSError:
            managed = False
        if managed and re.fullmatch(r"upgrade-\d{8}-\d{6}", backup_path.name):
            protected.add(backup_path.name)

for path in root.glob(".partial-*"):
    if now - path.stat().st_mtime <= 24 * 60 * 60:
        continue
    print(f"[install.sh] pruning incomplete backup {path.name}")
    shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)

directory_pattern = re.compile(r"^upgrade-(?P<stamp>\d{8}-\d{6})$")
legacy_pattern = re.compile(
    r"^(?:hyperfilelens-backup|hyperfilelens-postgresql(?:-globals)?|"
    r"sourcelens-postgresql(?:-globals)?)-"
    r"(?P<stamp>\d{8}-\d{6})\.(?:tar\.gz|dump|sql)$"
)
groups = {}
for path in root.iterdir():
    match = directory_pattern.fullmatch(path.name) if path.is_dir() else legacy_pattern.fullmatch(path.name)
    if match:
        groups.setdefault(match.group("stamp"), []).append(path)

for stamp in sorted(groups, reverse=True)[3:]:
    for path in groups[stamp]:
        if path.name in protected:
            print(f"[install.sh] retaining transaction backup {path.name}")
            continue
        print(f"[install.sh] pruning expired managed backup {path.name}")
        shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
PY
}

create_managed_backup() {
	local stamp=${1:-$(date +%Y%m%d-%H%M%S)} strict=${2:-0}
	local backup_root="${ROOT}/backup" partial final
	backup_root="$(safe_normalize_dir "${backup_root}")"
	partial="${backup_root}/.partial-${stamp}-$$"
	final="${backup_root}/upgrade-${stamp}"
	mkdir -p "${partial}"
	chmod 700 "${backup_root}" "${partial}"
	BACKUP_DATABASES_COMPLETE=1
	if ! backup_postgresql_dump "${partial}"; then
		warn "database backup command failed; existing valid backups were not changed"
		rm -rf "${partial}"
		return 1
	fi
	if ! backup_env_and_data "${partial}"; then
		warn "configuration backup command failed; existing valid backups were not changed"
		rm -rf "${partial}"
		return 1
	fi
	if ! backup_redis_data "${partial}" || ! backup_running_image_metadata "${partial}"; then
		warn "runtime backup command failed; existing valid backups were not changed"
		rm -rf "${partial}"
		return 1
	fi
	for metadata in VERSION MANIFEST.json docker-compose.yml; do
		if [[ -f "${ROOT}/${metadata}" ]] && ! install -m 0600 "${ROOT}/${metadata}" "${partial}/${metadata}"; then
			rm -rf "${partial}"
			return 1
		fi
	done
	mkdir -p "${partial}/blue-green"
	for runtime_state in \
		"deploy/blue-green/active-color" \
		"deploy/blue-green/deployment-state" \
		"deploy/nginx/snippets/hfl-active-upstreams.conf"; do
		if [[ -f "${ROOT}/${runtime_state}" ]]; then
			install -m 0600 "${ROOT}/${runtime_state}" \
				"${partial}/blue-green/$(basename "${runtime_state}")" \
				|| { rm -rf "${partial}"; return 1; }
		fi
	done
	if [[ -f "${ROOT}/sourcelens/docker-compose.yml" ]]; then
		install -m 0600 "${ROOT}/sourcelens/docker-compose.yml" "${partial}/sourcelens-docker-compose.yml" \
			|| { rm -rf "${partial}"; return 1; }
	fi
	if [[ -f "${ROOT}/sourcelens/BUILD_INFO.json" ]]; then
		install -m 0600 "${ROOT}/sourcelens/BUILD_INFO.json" "${partial}/sourcelens-BUILD_INFO.json" \
			|| { rm -rf "${partial}"; return 1; }
	fi
	if [[ "${BACKUP_DATABASES_COMPLETE}" != "1" ]]; then
		warn "managed backup is incomplete because a required PostgreSQL service was unavailable"
		rm -rf "${partial}"
		if [[ "${strict}" == "1" ]]; then
			return 1
		fi
		return 0
	fi
	if ! write_backup_manifest "${partial}" "${stamp}"; then
		rm -rf "${partial}"
		return 1
	fi
	if [[ -e "${final}" ]] || ! mv "${partial}" "${final}"; then
		rm -rf "${partial}"
		return 1
	fi
	prune_upgrade_backups || return 1
	ok "Managed backup created and verified: ${final}"
}

preflight_redis_recovery() {
	local rdb="${ROOT}/data/redis/dump.rdb" cid output creation_bytes safe_bytes
	local configured_limit limit_bytes limit_mib warn_bytes
	[[ -s "${rdb}" ]] || { skip "Redis has no persisted RDB to validate"; return 0; }
	configured_limit="$(grep -E '^HFL_REDIS_MEMORY_LIMIT=' "${ROOT}/.env" 2>/dev/null \
		| head -1 | cut -d= -f2- | tr -d ' "' || true)"
	configured_limit="${configured_limit:-1g}"
	limit_bytes="$(python3 - "${configured_limit}" <<'PY'
import re
import sys

raw = sys.argv[1].strip().lower()
match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([kmgt]i?b?|bytes?)", raw)
if not match:
    raise SystemExit(1)
units = {
    "k": 1024, "kb": 1024, "kib": 1024,
    "m": 1024**2, "mb": 1024**2, "mib": 1024**2,
    "g": 1024**3, "gb": 1024**3, "gib": 1024**3,
    "t": 1024**4, "tb": 1024**4, "tib": 1024**4,
    "byte": 1, "bytes": 1,
}
print(int(float(match.group(1)) * units[match.group(2)]))
PY
	)" || {
		die "HFL_REDIS_MEMORY_LIMIT=${configured_limit} is invalid; use a size such as 1g or 3072m"
		return 1
	}
	if [[ ! "${limit_bytes}" =~ ^[0-9]+$ ]]; then
		die "HFL_REDIS_MEMORY_LIMIT=${configured_limit} did not resolve to a byte limit"
		return 1
	fi
	limit_mib=$((limit_bytes / 1024 / 1024))
	if ((limit_mib < 256)); then
		die "HFL_REDIS_MEMORY_LIMIT=${configured_limit} is below the supported 256 MiB minimum"
		return 1
	fi
	warn_bytes=$((limit_bytes * 3 / 4))
	if ! cid="$(compose_in_root ps -q redis 2>/dev/null | head -1)" || [[ -z "${cid}" ]]; then
		warn "Redis is not running; persisted RDB recovery memory could not be measured"
		return 0
	fi
	step "Checking Redis RDB integrity and recovery memory requirement ..."
	local checker_status=0
	if output="$(compose_in_root exec -T redis redis-check-rdb /data/dump.rdb 2>&1)"; then
		:
	else
		checker_status=$?
		printf '%s\n' "${output}" >&2
		if [[ "${checker_status}" -eq 137 ]]; then
			die "Redis RDB checker was killed by the container memory limit; RDB corruption was not confirmed. Increase HFL_REDIS_MEMORY_LIMIT or run the checker with a separate memory budget after confirming host capacity; current services were not stopped"
		fi
		die "Redis RDB integrity check failed before the maintenance window"
	fi
	creation_bytes="$(printf '%s\n' "${output}" | python3 -c '
import re, sys
units = {"k": 1024, "kb": 1024, "kib": 1024, "m": 1024**2, "mb": 1024**2, "mib": 1024**2, "g": 1024**3, "gb": 1024**3, "gib": 1024**3}
for line in sys.stdin:
    lowered = line.lower()
    if "memory" not in lowered or ("creation" not in lowered and "created" not in lowered):
        continue
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([kmgt]i?b?|bytes?)", lowered)
    if match:
        unit = match.group(2)
        multiplier = 1 if unit.startswith("byte") else units.get(unit, 0)
        if multiplier:
            print(int(float(match.group(1)) * multiplier))
            break
')"
	if [[ ! "${creation_bytes}" =~ ^[0-9]+$ ]]; then
		creation_bytes="$(compose_in_root exec -T redis redis-cli --raw INFO memory 2>/dev/null \
			| tr -d '\r' | awk -F: '$1 == "used_memory" {print $2; exit}' || true)"
	fi
	if [[ ! "${creation_bytes}" =~ ^[0-9]+$ ]]; then
		warn "Redis RDB is valid, but its creation memory could not be measured; deployment will continue"
		return 0
	fi
	safe_bytes=$((creation_bytes * 2))
	if ((safe_bytes > limit_bytes)); then
		die "Redis RDB needs approximately $((safe_bytes / 1024 / 1024)) MiB to recover, exceeding the configured ${limit_mib} MiB container limit; increase HFL_REDIS_MEMORY_LIMIT after confirming host capacity; current services were not stopped"
	elif ((safe_bytes >= warn_bytes)); then
		warn "Redis RDB recovery may need approximately $((safe_bytes / 1024 / 1024)) MiB of the configured ${limit_mib} MiB limit"
	else
		ok "Redis RDB recovery estimate is $((safe_bytes / 1024 / 1024)) MiB within the configured ${limit_mib} MiB limit"
	fi
}

managed_image_ref_is_in_use() {
	local ref=$1 image_id container_id container_image_id
	local -a containers=()
	image_id="$(docker image inspect "${ref}" --format '{{.Id}}' 2>/dev/null || true)"
	[[ -n "${image_id}" ]] || return 1
	mapfile -t containers < <(docker ps -aq --no-trunc 2>/dev/null || true)
	for container_id in "${containers[@]}"; do
		[[ -n "${container_id}" ]] || continue
		container_image_id="$(docker inspect --format '{{.Image}}' "${container_id}" 2>/dev/null || true)"
		if [[ "${container_image_id}" == "${image_id}" ]]; then
			return 0
		fi
	done
	return 1
}

prune_old_managed_image_refs() {
	local backup_manifest="" gateway_version image_id output
	local -a removable=()
	command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 || return 0
	gateway_version="$(grep -E '^HFL_GATEWAY_VERSION=' "${ROOT}/.env" 2>/dev/null \
		| head -1 | cut -d= -f2- | tr -d ' "' || true)"
	backup_manifest="$(find "${ROOT}/backup" -mindepth 2 -maxdepth 2 -type f \
		-path '*/upgrade-*/MANIFEST.json' -print 2>/dev/null | sort -r | head -1)"
	if ! output="$(python3 - "${ROOT}/MANIFEST.json" "${backup_manifest}" \
		"${gateway_version}" <<'PY'
import json
import pathlib
import re
import subprocess
import sys

def inspect(ref):
    completed = subprocess.run(
        ["docker", "image", "inspect", ref],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if completed.returncode != 0:
        return None
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    return value[0] if isinstance(value, list) and value else value

def image_id(value):
    raw = str(value or "")
    return raw[7:] if raw.startswith("sha256:") else raw

managed_repositories = {
    "hyperfilelens-agent-assets",
    "hyperfilelens-backend",
    "hyperfilelens-frontend",
    "hyperfilelens-gateway-assets",
    "hyperfilelens-language-assets",
    "hyperfilelens-postgres",
    "hyperfilelens-redis",
    "hyperfilelens-sourcelens-backend",
    "hyperfilelens-sourcelens-frontend",
    "hyperfilelens-sourcelens-lensnode",
    "hyperfilelens-sourcelens-nginx",
}
managed_namespaces = {"oneprocloud", "oneprolabs"}


def managed_ref(value):
    raw = str(value or "")
    repository = raw.split("@", 1)[0].rsplit(":", 1)[0]
    parts = repository.split("/")
    if parts[-1] not in managed_repositories:
        return False
    return len(parts) == 1 or (len(parts) >= 2 and parts[-2] in managed_namespaces)

protected_ids = set()
protected_refs = set()
required_local_refs = set()
for index, raw in enumerate(sys.argv[1:3]):
    path = pathlib.Path(raw) if raw else None
    if not path:
        if index == 0:
            raise SystemExit("current release manifest is missing")
        continue
    if not path.is_file():
        raise SystemExit(f"protected release manifest is missing: {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"protected release manifest is invalid: {path}: {error}")
    images = manifest.get("images")
    if not isinstance(images, list) or not images:
        raise SystemExit(f"protected release manifest has no images: {path}")
    for image in images:
        for ref in image.get("refs", []):
            protected_refs.add(str(ref))
            required_local_refs.add(str(ref))
        for digest in image.get("digests", []):
            protected_refs.add(str(digest))
    delivery = manifest.get("delivery") or {}
    for group in ("registry_images", "asset_images"):
        for image in delivery.get(group) or []:
            for key in ("local_ref", "digest"):
                if image.get(key):
                    protected_refs.add(str(image[key]))
                    if key == "local_ref":
                        required_local_refs.add(str(image[key]))
            for source in image.get("sources") or []:
                if source.get("ref"):
                    protected_refs.add(str(source["ref"]))

for ref in sorted(required_local_refs):
    inspected = inspect(ref)
    if not inspected:
        raise SystemExit(f"protected release image is unavailable: {ref}")
    protected_ids.add(image_id(inspected.get("Id")))

gateway_version = sys.argv[3]
if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", gateway_version):
    protected_refs.add(f"hyperfilelens-frontend:{gateway_version}")

containers = subprocess.run(
    ["docker", "ps", "-aq", "--no-trunc"],
    check=False,
    text=True,
    stdout=subprocess.PIPE,
).stdout.split()
if containers:
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{.Image}}", *containers],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
    )
    protected_ids.update(image_id(line.strip()) for line in inspected.stdout.splitlines() if line.strip())

listed = subprocess.run(
    ["docker", "image", "ls", "-q", "--no-trunc"],
    check=True,
    text=True,
    stdout=subprocess.PIPE,
)
for raw_id in sorted(set(line.strip() for line in listed.stdout.splitlines() if line.strip())):
    inspected = inspect(raw_id)
    if not inspected:
        continue
    current_id = image_id(inspected.get("Id") or raw_id)
    tags = inspected.get("RepoTags") or []
    digests = inspected.get("RepoDigests") or []
    refs = [str(value) for value in [*tags, *digests] if value]
    if not refs or not any(managed_ref(value) for value in refs):
        continue
    if current_id in protected_ids:
        continue
    if any(value in protected_refs for value in refs):
        continue
    if any(not managed_ref(value) for value in refs):
        continue
    print(current_id)
PY
	)"; then
		warn "unable to resolve old HFL image references; skipping image cleanup"
		return 0
	fi
	if [[ -n "${output}" ]]; then
		mapfile -t removable <<<"${output}"
	fi
	for image_id in "${removable[@]}"; do
		[[ -n "${image_id}" ]] || continue
		if managed_image_ref_is_in_use "${image_id}"; then
			log "Retained in-use old HFL image ${image_id}"
		# Every remaining reference was verified as installer-managed and the
		# image is not used by a container. Force is required when the same image
		# still has both a local tag and an immutable registry digest reference.
		elif docker image rm -f "${image_id}" >/dev/null 2>&1; then
			log "Removed unreferenced old HFL image ${image_id}"
		else
			warn "Unable to remove old HFL image ${image_id}; deployment remains healthy"
		fi
	done
}

repair_sourcelens_runtime_bindings() {
	local runtime_env="${SOURCELENS_INSTALL_DIR}/.env"
	local runtime_data="${SOURCELENS_INSTALL_DIR}/data"
	local persisted_env="${ROOT}/data/sourcelens/config/.env"
	local persisted_data="${ROOT}/data/sourcelens"
	local repaired=0

	[[ -f "${SOURCELENS_INSTALL_DIR}/docker-compose.yml" ]] || return 0
	# A staged bundle is not an installed SourceLens runtime.  Only repair the
	# bindings when the persistent configuration proves that this host already
	# owns (or previously owned) a bundled installation.
	[[ -f "${persisted_env}" ]] || return 0

	if [[ -L "${runtime_env}" ]]; then
		if [[ "$(readlink "${runtime_env}")" != "${persisted_env}" ]]; then
			ln -sfn "${persisted_env}" "${runtime_env}"
			repaired=1
		fi
	elif [[ ! -e "${runtime_env}" ]]; then
		ln -s "${persisted_env}" "${runtime_env}"
		repaired=1
	fi

	if [[ -L "${runtime_data}" ]]; then
		if [[ "$(readlink "${runtime_data}")" != "${persisted_data}" ]]; then
			ln -sfn "${persisted_data}" "${runtime_data}"
			repaired=1
		fi
	elif [[ ! -e "${runtime_data}" ]]; then
		ln -s "${persisted_data}" "${runtime_data}"
		repaired=1
	fi

	if [[ "${repaired}" -eq 1 ]]; then
		log "Repaired bundled SourceLens runtime bindings before its maintenance gate"
	fi
}

apply_upgrade_files() {
	local from_root=$1
	local remove_sourcelens=${2:-0}
	local sync_sourcelens=${3:-0}
	step "Overwriting application files and release payload ..."
	mkdir -p "${ROOT}/deploy/nginx" "${ROOT}/images" "${ROOT}/host" "${ROOT}/payload"
	sync_default_tls_bundle "${from_root}/deploy/nginx/certs"
	rsync -aH --delete "${from_root}/payload/" "${ROOT}/payload/"
	rsync -aH --delete "${from_root}/images/" "${ROOT}/images/"
	if [[ -d "${ROOT}/src" ]]; then
		safe_assert_path_under_dir "${ROOT}/src" "${ROOT}" "legacy runtime source path"
		safe_rm_dir "${ROOT}/src"
		log "Removed legacy host source tree; application code now ships only in images"
	fi
	if [[ "${remove_sourcelens}" -eq 0 && "${sync_sourcelens}" -eq 1 && -d "${from_root}/sourcelens" ]]; then
		# SourceLens application files are replaceable, while these two root
		# bindings point at installation-owned persistent configuration/data.
		# Protect them from --delete so the still-running legacy proxy remains
		# addressable until its independent maintenance gate has been armed.
		rsync -aH --delete --exclude '/.env' --exclude '/data' \
			"${from_root}/sourcelens/" "${ROOT}/sourcelens/"
		repair_sourcelens_runtime_bindings
	fi
	cp "${from_root}/docker-compose.yml" "${ROOT}/docker-compose.yml"
	mkdir -p "${ROOT}/deploy/nginx/snippets"
	if [[ -d "${from_root}/deploy/nginx/snippets" ]]; then
		rsync -aH --exclude 'hfl-active-upstreams.conf' \
			"${from_root}/deploy/nginx/snippets/" "${ROOT}/deploy/nginx/snippets/"
		if [[ ! -f "${ROOT}/deploy/nginx/snippets/hfl-active-upstreams.conf" ]]; then
			cp "${from_root}/deploy/nginx/snippets/hfl-active-upstreams.conf" \
				"${ROOT}/deploy/nginx/snippets/hfl-active-upstreams.conf"
		fi
	fi
	cp "${from_root}/deploy/nginx/default.conf" "${ROOT}/deploy/nginx/default.conf"
	cp "${from_root}/deploy/nginx/web.conf" "${ROOT}/deploy/nginx/web.conf"
	mkdir -p "${ROOT}/deploy/blue-green"
	# active-color and the active upstream snippet are runtime execution cache.
	# Preserve an existing cutover state; seed blue only on first install.
	if [[ ! -f "${ROOT}/deploy/blue-green/active-color" ]]; then
		cp "${from_root}/deploy/blue-green/active-color" \
			"${ROOT}/deploy/blue-green/active-color"
	fi
	if [[ -f "${from_root}/deploy/logrotate/hyperfilelens.conf" ]]; then
		mkdir -p "${ROOT}/deploy/logrotate"
		cp "${from_root}/deploy/logrotate/hyperfilelens.conf" "${ROOT}/deploy/logrotate/hyperfilelens.conf"
	fi
	read_version_from_dir "${from_root}" > "${ROOT}/VERSION"
	cp "${from_root}/MANIFEST.json" "${ROOT}/MANIFEST.json"
	[[ -f "${from_root}/.env.example" ]] && cp "${from_root}/.env.example" "${ROOT}/.env.example"
	[[ -f "${from_root}/sync-env.py" ]] && cp "${from_root}/sync-env.py" "${ROOT}/sync-env.py" && chmod +x "${ROOT}/sync-env.py"
	if runtime_helper="$(runtime_configuration_helper_from_source "${from_root}")"; then
		cp "${runtime_helper}" "${ROOT}/apply-runtime-config.py"
		chmod +x "${ROOT}/apply-runtime-config.py"
	fi
	[[ -f "${from_root}/configure-sl-queue-monitor.py" ]] && cp "${from_root}/configure-sl-queue-monitor.py" "${ROOT}/configure-sl-queue-monitor.py"
	[[ -f "${from_root}/LICENSE" ]] && cp "${from_root}/LICENSE" "${ROOT}/LICENSE"
	[[ -f "${from_root}/install.sh" ]] && cp "${from_root}/install.sh" "${ROOT}/install.sh" && chmod +x "${ROOT}/install.sh"
	if [[ -d "${from_root}/host" ]]; then
		rsync -aH "${from_root}/host/" "${ROOT}/host/"
	fi
	log "File overwrite complete"
}

prepare_upgrade_source() {
	local from=$1
	if [[ -d "${from}" ]]; then
		local resolved
		resolved="$(cd "${from}" && pwd)"
		safe_assert_package_root "${resolved}"
		printf '%s' "${resolved}"
		return 0
	fi
	if [[ -f "${from}" && "${from}" == *.tar.gz ]]; then
		safe_assert_upgrade_package_file "${from}"
		validate_upgrade_archive_layout "${from}"
		safe_rm_dir "${UPGRADE_TMP}"
		mkdir -p "${UPGRADE_TMP}"
		step "Extracting ${from} -> ${UPGRADE_TMP} ..."
		tar -xzf "${from}" -C "${UPGRADE_TMP}"
		local inner
		inner="$(find "${UPGRADE_TMP}" -mindepth 1 -maxdepth 1 -type d | head -1)"
		[[ -n "${inner}" && -f "${inner}/MANIFEST.json" ]] || die "invalid tar.gz package layout"
		printf '%s' "${inner}"
		return 0
	fi
	die "upgrade --from must be a release directory or .tar.gz package: ${from}"
}

cleanup_upgrade_tmp() {
	if [[ -d "${UPGRADE_TMP}" ]]; then
		step "Cleaning up ${UPGRADE_TMP} ..."
		safe_rm_dir "${UPGRADE_TMP}"
	fi
}

remove_installation_images() {
	local include_hfl=${1:-1} include_sourcelens=${2:-1} output="" status label detail
	INSTALLATION_IMAGES_REMOVED=0
	INSTALLATION_IMAGES_RETAINED=0
	RETAINED_INSTALLATION_IMAGES=()
	[[ -f "${ROOT}/MANIFEST.json" ]] || return 0
	step "Removing installation Docker images ..."
	if ! output="$(python3 - "${ROOT}/MANIFEST.json" \
		"${include_hfl}" "${include_sourcelens}" <<'PY'
import json
import subprocess
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    manifest = json.load(fh)
include_hfl = sys.argv[2] == "1"
include_sourcelens = sys.argv[3] == "1"


def selected(role):
    normalized = str(role or "")
    if normalized == "shared":
        return include_hfl and include_sourcelens
    is_sourcelens = normalized.startswith("sourcelens")
    return include_sourcelens if is_sourcelens else include_hfl


def repository(ref):
    value = str(ref or "").split("@", 1)[0]
    slash = value.rfind("/")
    colon = value.rfind(":")
    return value[:colon] if colon > slash else value


def inspect(ref):
    completed = subprocess.run(
        ["docker", "image", "inspect", ref],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()
        missing = detail.lower()
        if "no such image" in missing or "no such object" in missing:
            return None
        raise SystemExit(
            f"could not inspect Docker image {ref}: "
            f"{detail or 'unknown Docker error'}"
        )
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise SystemExit(f"Docker returned invalid image metadata for {ref}: {error}")
    if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
        raise SystemExit(f"Docker returned incomplete image metadata for {ref}")
    return value[0]


def image_id(value):
    raw = str(value or "")
    return raw[7:] if raw.startswith("sha256:") else raw


def has_digest(image, digest):
    return any(
        str(item).rsplit("@", 1)[-1] == digest
        for item in image.get("RepoDigests") or []
    )


docker_ready = subprocess.run(
    ["docker", "info"],
    check=False,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
if docker_ready.returncode != 0:
    raise SystemExit("Docker is unavailable while resolving installation images")


records = []
delivery_refs = set()
delivery = manifest.get("delivery") or {}
for group in ("registry_images", "asset_images"):
    for entry in delivery.get(group) or []:
        local_ref = str(entry.get("local_ref") or "")
        if not local_ref or not selected(entry.get("role")):
            continue
        records.append(
            {
                "label": local_ref,
                "local_ref": local_ref,
                "digest": str(entry.get("digest") or ""),
                "sources": [
                    str(source.get("ref") or "")
                    for source in entry.get("sources") or []
                    if source.get("ref")
                ],
            }
        )
        delivery_refs.add(local_ref)

for entry in manifest.get("images") or []:
    if not selected(entry.get("role")):
        continue
    for ref in entry.get("refs") or []:
        value = str(ref or "")
        if value and value not in delivery_refs:
            records.append(
                {"label": value, "local_ref": value, "digest": "", "sources": []}
            )

groups = {}
for record in records:
    immutable_refs = []
    digest = record["digest"]
    if digest.startswith("sha256:"):
        immutable_refs = [
            f"{repository(source)}@{digest}" for source in record["sources"]
        ]
    anchor_refs = [record["local_ref"], *immutable_refs]
    anchors = {}
    for ref in anchor_refs:
        value = inspect(ref)
        if value and (
            ref != record["local_ref"]
            or not digest.startswith("sha256:")
            or has_digest(value, digest)
        ):
            anchors[ref] = image_id(value.get("Id"))

    # A mutable source tag is eligible only when it still identifies the same
    # immutable image as the installed local tag or declared digest.
    for source in record["sources"]:
        value = inspect(source)
        if not value:
            continue
        current_id = image_id(value.get("Id"))
        digest_matches = has_digest(value, digest)
        if digest_matches or (
            not digest.startswith("sha256:") and current_id in anchors.values()
        ):
            anchors[source] = current_id

    for ref, current_id in anchors.items():
        if not current_id:
            continue
        group = groups.setdefault(current_id, {"labels": set(), "refs": set()})
        group["labels"].add(record["label"])
        group["refs"].add(ref)

containers = subprocess.run(
    ["docker", "ps", "-aq", "--no-trunc"],
    check=False,
    text=True,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
)
if containers.returncode != 0:
    raise SystemExit("Docker containers could not be enumerated safely")
users = {}
for container_id in containers.stdout.split():
    completed = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.Image}}\t{{.Name}}",
            container_id,
        ],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if completed.returncode != 0:
        raise SystemExit(
            f"Docker container {container_id[:12]} could not be inspected safely"
        )
    raw_id, _, raw_name = completed.stdout.strip().partition("\t")
    current_id = image_id(raw_id)
    name = raw_name.lstrip("/") or container_id[:12]
    users.setdefault(current_id, []).append(f"{name} ({container_id[:12]})")

for current_id, group in sorted(groups.items(), key=lambda item: sorted(item[1]["labels"])):
    label = ", ".join(sorted(group["labels"]))
    if users.get(current_id):
        print(
            f"RETAINED\t{label}\tused by container(s): "
            + ", ".join(sorted(users[current_id]))
        )
        continue

    for ref in sorted(group["refs"]):
        if not inspect(ref):
            continue
        removed = subprocess.run(
            ["docker", "image", "rm", ref],
            check=False,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if removed.returncode != 0 and inspect(ref):
            detail = (removed.stderr or "").strip().splitlines()
            reason = detail[-1] if detail else "unknown Docker error"
            raise SystemExit(f"could not remove Docker image reference {ref}: {reason}")

    remaining = inspect(f"sha256:{current_id}") or inspect(current_id)
    if remaining:
        remaining_refs = sorted(
            str(ref)
            for ref in [
                *(remaining.get("RepoTags") or []),
                *(remaining.get("RepoDigests") or []),
            ]
            if ref
        )
        if remaining_refs:
            print(
                f"RETAINED\t{label}\tshared by other image reference(s): "
                + ", ".join(remaining_refs)
            )
            continue
        removed = subprocess.run(
            ["docker", "image", "rm", f"sha256:{current_id}"],
            check=False,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if removed.returncode != 0 and (inspect(f"sha256:{current_id}") or inspect(current_id)):
            detail = (removed.stderr or "").strip().splitlines()
            reason = detail[-1] if detail else "unknown Docker error"
            raise SystemExit(
                f"could not remove untagged Docker image sha256:{current_id}: {reason}"
            )
    print(f"REMOVED\t{label}\tinstallation image references removed")
PY
	)"; then
		warn "Installation Docker image cleanup could not be completed; remaining images were retained"
		return 1
	fi
	while IFS=$'\t' read -r status label detail; do
		[[ -n "${status}" ]] || continue
		case "${status}" in
		REMOVED)
			INSTALLATION_IMAGES_REMOVED=$((INSTALLATION_IMAGES_REMOVED + 1))
			debug "Removed installation Docker image ${label}"
			;;
		RETAINED)
			INSTALLATION_IMAGES_RETAINED=$((INSTALLATION_IMAGES_RETAINED + 1))
			RETAINED_INSTALLATION_IMAGES+=("${label}: ${detail}")
			warn "Retained Docker image ${label}; ${detail}"
			;;
		esac
	done <<<"${output}"
	if [[ "${INSTALLATION_IMAGES_RETAINED}" -eq 0 ]]; then
		if [[ "${INSTALLATION_IMAGES_REMOVED}" -eq 0 ]]; then
			ok "No installation Docker images were present"
		else
			ok "All ${INSTALLATION_IMAGES_REMOVED} installation Docker images were removed"
		fi
	else
		log "Docker image cleanup: ${INSTALLATION_IMAGES_REMOVED} removed; ${INSTALLATION_IMAGES_RETAINED} retained"
	fi
}

uninstall_hfl_runtime() {
	local configured=0 runtime_present=0
	[[ -f "${ROOT}/.env" && -f "${ROOT}/docker-compose.yml" ]] && configured=1
	collect_owned_installation_containers hyperfilelens
	((${#OWNED_INSTALLATION_CONTAINER_IDS[@]} == 0)) || runtime_present=1

	if [[ "${configured}" -eq 1 ]]; then
		step "Stopping and removing HyperFileLens containers ..."
		if ! compose_all_profiles down --remove-orphans; then
			warn "HyperFileLens Compose cleanup failed; removing only containers verified as installer-owned"
		fi
	elif [[ "${runtime_present}" -eq 1 ]]; then
		warn "HyperFileLens runtime configuration is missing; removing containers by verified installation ownership"
	fi
	remove_owned_installation_containers "HyperFileLens" hyperfilelens
	remove_empty_owned_compose_networks hyperfilelens
}

version_lt() {
	python3 - "$1" "$2" <<'PY'
import sys
def parse(v):
    return tuple(int(x) for x in v.split("."))
try:
    sys.exit(0 if parse(sys.argv[1]) < parse(sys.argv[2]) else 1)
except Exception:
    sys.exit(1)
PY
}

confirm_same_version_upgrade() {
	local version=$1
	if [[ "${UPGRADE_YES}" -eq 1 ]]; then
		warn "new package version matches current (${version}); continuing upgrade (--yes)"
		return 0
	fi
	if [[ -t 0 ]]; then
		local ans
		printf 'Package version is already %s. Continue upgrade? [y/N] ' "${version}" >&2
		read -r ans
		case "${ans}" in
		y | Y | yes | YES) return 0 ;;
		esac
		die "upgrade aborted (same version)"
	fi
	die "same version upgrade requires a TTY or --yes"
}

read_env_value() {
	local key=$1
	local env_file="${ROOT}/.env"
	[[ -f "${env_file}" ]] || return 0
	grep -E "^${key}=" "${env_file}" 2>/dev/null \
		| head -1 | cut -d= -f2- | tr -d ' "' || true
}

read_env_boolean() {
	local key=$1 default_value=${2:-false} raw
	raw="$(read_env_value "${key}" | tr '[:upper:]' '[:lower:]')"
	[[ -n "${raw}" ]] || raw="${default_value}"
	case "${raw}" in
	1 | true | yes | on) printf 'true' ;;
	0 | false | no | off) printf 'false' ;;
	*) return 2 ;;
	esac
}

resolve_console_host() {
	local frontend_url host
	frontend_url="$(read_env_value FRONTEND_URL)"
	if [[ -n "${frontend_url}" ]]; then
		host="$(python3 - "${frontend_url}" <<'PY'
import sys
from urllib.parse import urlsplit

print(urlsplit(sys.argv[1]).hostname or "")
PY
)"
		if [[ -n "${host}" ]]; then
			printf '%s' "${host}"
			return 0
		fi
	fi
	host="$(hostname -I 2>/dev/null | awk '{print $1}')"
	if [[ -n "${host}" ]]; then
		printf '%s' "${host}"
		return 0
	fi
	printf '%s' "<host>"
}

print_nested_value() {
	local label=$1 value=${2:-}
	[[ -n "${value}" ]] || return 0
	printf '    %-14s %s\n' "${label}" "${value}"
}

installation_platform_display() {
	local platform_name="Linux" machine
	if [[ -r /etc/os-release ]]; then
		platform_name="$(
			awk -F= '$1 == "PRETTY_NAME" {value=substr($0, index($0, "=") + 1); gsub(/^"|"$/, "", value); print value; exit}' \
				/etc/os-release
		)"
		[[ -n "${platform_name}" ]] || platform_name="Linux"
	fi
	machine="$(uname -m)"
	case "${machine}" in
	x86_64) machine=amd64 ;;
	aarch64) machine=arm64 ;;
	esac
	printf '%s · linux/%s' "${platform_name}" "${machine}"
}

print_console_access_summary() {
	local summary_title=${1:-"Installation summary"}
	local show_deployment=${2:-1}
	local env_file="${ROOT}/.env"
	[[ -f "${env_file}" ]] || return 0
	local host seed seed_email seed_pass seed_org sourcelens_mode sourcelens_console_port
	local website_bind website_port tenant_bind tenant_port admin_bind admin_port sourcelens_console_bind
	local sl_env sl_email sl_pass show_credentials=0 credentials_note
	local management_printer=print_value
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		management_printer=print_management_value
	fi
	host="$(resolve_console_host)"
	seed="$(read_env_value SEED_INITIAL_DATA)"
	seed_email="$(read_env_value SEED_ADMIN_EMAIL)"
	seed_pass="$(read_env_value SEED_ADMIN_PASSWORD)"
	seed_org="$(read_env_value SEED_ORG_NAME)"
	sourcelens_mode="$(read_env_value SOURCELENS_MODE | tr 'A-Z' 'a-z')"
	[[ -n "${sourcelens_mode}" ]] || sourcelens_mode="bundled"
	website_bind="$(read_env_value HFL_WEBSITE_BIND_ADDRESS)"
	[[ -n "${website_bind}" ]] || website_bind="0.0.0.0"
	website_port="$(read_env_value HFL_WEBSITE_PORT)"
	[[ -n "${website_port}" ]] || website_port="11442"
	tenant_bind="$(read_env_value HFL_TENANT_BIND_ADDRESS)"
	[[ -n "${tenant_bind}" ]] || tenant_bind="0.0.0.0"
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port="11443"
	admin_bind="$(read_env_value HFL_ADMIN_BIND_ADDRESS)"
	[[ -n "${admin_bind}" ]] || admin_bind="0.0.0.0"
	admin_port="$(read_env_value HFL_ADMIN_PORT)"
	[[ -n "${admin_port}" ]] || admin_port="11444"
	sourcelens_console_bind="$(read_env_value SOURCELENS_CONSOLE_BIND_ADDRESS)"
	[[ -n "${sourcelens_console_bind}" ]] || sourcelens_console_bind="0.0.0.0"
	sourcelens_console_port="$(read_env_value SOURCELENS_CONSOLE_PORT)"
	[[ -n "${sourcelens_console_port}" ]] || sourcelens_console_port="11445"

	if [[ "${seed}" == "1" ]]; then
		[[ -n "${seed_email}" ]] || seed_email="admin@hyperfilelens.com"
		[[ -n "${seed_pass}" ]] || seed_pass="Admin@123"
		[[ -n "${seed_org}" ]] || seed_org="HyperFileLens"
		case "${SHOW_GENERATED_CREDENTIALS}" in
		1 | true | yes | on) show_credentials=1 ;;
		0 | false | no | off) show_credentials=0 ;;
		auto) [[ "${INTERACTIVE_SESSION}" -eq 1 ]] && show_credentials=1 || true ;;
		*) die "invalid HFL_SHOW_GENERATED_CREDENTIALS=${SHOW_GENERATED_CREDENTIALS}" ;;
		esac
		credentials_note="stored in ${env_file}; values are hidden in non-interactive logs"
	fi
	if [[ "${sourcelens_mode}" == "bundled" ]] && sourcelens_installed; then
		sl_env="${ROOT}/data/sourcelens/config/.env"
		sl_email="$(grep -E '^DJANGO_SUPERUSER_EMAIL=' "${sl_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d ' "' || true)"
		sl_pass="$(grep -E '^DJANGO_SUPERUSER_PASSWORD=' "${sl_env}" 2>/dev/null | head -1 | cut -d= -f2- | tr -d ' "' || true)"
		[[ -n "${sl_email}" ]] || sl_email="admin@example.com"
		[[ -n "${sl_pass}" ]] || sl_pass="adminpassword"
	fi

	if [[ "${show_deployment}" -eq 1 ]]; then
		print_section "${summary_title}"
		print_value "Version" "$(read_version)"
		print_value "Edition" "$(display_edition_from_dir "${ROOT}")"
		if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
			print_value "Platform" "$(installation_platform_display)"
		fi
		print_value "Install path" "${ROOT}"
		print_value "Config file" "${env_file}"
		print_value "Log file" "${LOG_FILE}"
		print_section "Access"
	else
		print_section "${summary_title}"
	fi
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		printf '  Website · %s\n' "${website_port}"
		print_nested_value "URL" "https://${host}:${website_port}/"
		print_nested_value "Bind" "${website_bind}"

		printf '\n  Tenant · %s\n' "${tenant_port}"
		print_nested_value "URL" "https://${host}:${tenant_port}/"
		if [[ "${seed}" == "1" ]]; then
			if [[ "${show_credentials}" -eq 1 ]]; then
				print_nested_value "Email" "${seed_email}"
				print_nested_value "Password" "${seed_pass}"
			else
				print_nested_value "Credentials" "${credentials_note}"
			fi
			print_nested_value "Organization" "${seed_org}"
		fi

		printf '\n  Platform Ops · %s\n' "${admin_port}"
		print_nested_value "URL" "https://${host}:${admin_port}/"
		if [[ "${seed}" == "1" ]]; then
			if [[ "${show_credentials}" -eq 1 ]]; then
				print_nested_value "Email" "${seed_email}"
				print_nested_value "Password" "${seed_pass}"
			else
				print_nested_value "Credentials" "${credentials_note}"
			fi
		fi

		printf '\n  Django Admin · %s\n' "${admin_port}"
		print_nested_value "URL" "https://${host}:${admin_port}/admin/"
		if [[ "${seed}" == "1" ]]; then
			if [[ "${show_credentials}" -eq 1 ]]; then
				print_nested_value "Email" "${seed_email}"
				print_nested_value "Password" "${seed_pass}"
			else
				print_nested_value "Credentials" "${credentials_note}"
			fi
		fi

		if [[ "${sourcelens_mode}" == "bundled" ]] && sourcelens_installed; then
			printf '\n  Insight Console · %s\n' "${sourcelens_console_port}"
			print_nested_value "URL" "https://${host}:${sourcelens_console_port}/"
			print_nested_value "Bind" "${sourcelens_console_bind}"
			if [[ "${seed}" == "1" ]]; then
				if [[ "${show_credentials}" -eq 1 ]]; then
					print_nested_value "Email" "${sl_email}"
					print_nested_value "Password" "${sl_pass}"
				else
					print_nested_value "Credentials" "stored in ${sl_env}; values are hidden in non-interactive logs"
				fi
			fi
			print_nested_value "API" "https://${host}:${tenant_port}/sourcelens/api/"
			print_nested_value "WebSocket" "wss://${host}:${tenant_port}/sourcelens/ws/lens/lensnodes/"
			print_nested_value "Network" "${HFL_BRIDGE_NETWORK} (private)"
		elif [[ "${sourcelens_mode}" == "external" ]]; then
			printf '\n  Insight Console\n'
			print_nested_value "URL" "$(read_env_value LENS_BASE_URL)"
			print_nested_value "Mode" "external"
		fi

		printf '\n  API / Swagger · %s\n' "${tenant_port}"
		print_nested_value "URL" "https://${host}:${tenant_port}/swagger"
		print_nested_value "Authentication" "HyperFileLens account"
	else
		print_value "Website" "https://${host}:${website_port}/  (${website_bind})"
		print_value "Tenant" "https://${host}:${tenant_port}/  (${tenant_bind})"
		print_value "Platform Ops" "https://${host}:${admin_port}/  (${admin_bind})"
		print_value "Django Admin" "https://${host}:${admin_port}/admin/"
		print_value "API / Swagger" "https://${host}:${tenant_port}/swagger"
		if [[ "${sourcelens_mode}" == "bundled" ]] && sourcelens_installed; then
			print_value "Insight Console" "https://${host}:${sourcelens_console_port}/  (${sourcelens_console_bind})"
		elif [[ "${sourcelens_mode}" == "external" ]]; then
			print_value "Insight Console" "$(read_env_value LENS_BASE_URL) (external)"
		fi
	fi

	if [[ "${seed}" == "1" ]]; then
		if [[ "${HFL_ONLINE_CHILD:-0}" != "1" ]]; then
			print_section "Login credentials"
			printf '  HyperFileLens\n'
			if [[ "${show_credentials}" -eq 1 ]]; then
				print_value "  Email" "${seed_email}"
				print_value "  Password" "${seed_pass}"
				print_value "  Applies to" "Tenant, Platform Ops and Django Admin"
			else
				print_value "  Credentials" "${credentials_note}"
			fi
			print_value "  Organization" "${seed_org}"

			if [[ "${sourcelens_mode}" == "bundled" ]] && sourcelens_installed; then
				printf '\n  Insight Console\n'
				if [[ "${show_credentials}" -eq 1 ]]; then
					print_value "  Email" "${sl_email}"
					print_value "  Password" "${sl_pass}"
				else
					print_value "  Credentials" "stored in ${sl_env}; values are hidden in non-interactive logs"
				fi
			fi
		fi
	else
		warn "Initial seeding is disabled (SEED_INITIAL_DATA=${seed:-0}); no default admin account will be created automatically."
	fi

	if [[ "${HFL_ONLINE_CHILD:-0}" != "1" \
		&& "${sourcelens_mode}" == "bundled" ]] && sourcelens_installed; then
		print_section "Service endpoints"
		print_value "Insight API" "https://${host}:${tenant_port}/sourcelens/api/"
		print_value "Insight WSS" "wss://${host}:${tenant_port}/sourcelens/ws/lens/lensnodes/"
		print_value "Insight network" "${HFL_BRIDGE_NETWORK} (private)"
	fi

	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_platform_gateway_summary "${host}" "${tenant_port}"
	fi

	print_section "Published resources"
	print_value "Agent packages" "https://${host}:${tenant_port}/media/agent-releases/"
	print_value "AI engine" "https://${host}:${tenant_port}/media/gateway-bootstrap/lensnode-image-linux-amd64.tar.gz"
	if [[ -d "${ROOT}/data/language-packs" ]]; then
		print_value "Language packs" "${ROOT}/data/language-packs"
	fi

	if [[ "${seed}" == "1" ]]; then
		SESSION_WARNINGS+=("Change all default passwords after the first login.")
	fi
	print_warning_summary

	print_section "Management commands"
	"${management_printer}" "Status" "sudo ${ROOT}/install.sh status"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		"${management_printer}" "Logs" \
			"sudo docker compose -f ${ROOT}/docker-compose.yml logs -f"
	fi
	"${management_printer}" "Start" "sudo ${ROOT}/install.sh start"
	"${management_printer}" "Stop" "sudo ${ROOT}/install.sh stop"
	"${management_printer}" "Restart" "sudo ${ROOT}/install.sh restart"
	"${management_printer}" "Backup" "sudo ${ROOT}/install.sh backup"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		"${management_printer}" "Online upgrade" "$(online_community_upgrade_command)"
		"${management_printer}" "Offline upgrade" \
			"sudo ${ROOT}/install.sh upgrade --from /path/to/new-release.tar.gz"
	else
		"${management_printer}" "Upgrade" \
			"sudo ${ROOT}/install.sh upgrade --from /path/to/new-release.tar.gz"
	fi
	"${management_printer}" "Uninstall" "sudo ${ROOT}/install.sh uninstall"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]] \
		&& local_platform_gateway_agent_is_managed; then
		"${management_printer}" "Gateway status" \
			"sudo ${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh status"
	fi
}

online_community_upgrade_command() {
	case "${HFL_REGISTRY_REGION:-}" in
	cn)
		printf '%s' \
			'curl -fsSL https://gitee.com/oneprolabs/hyperfilelens/raw/main/deploy/online/install.sh | sudo bash -s -- --mirror cn'
		;;
	global)
		printf '%s' \
			'curl -fsSL https://raw.githubusercontent.com/oneprolabs/hyperfilelens/main/deploy/online/install.sh | sudo bash -s -- --mirror global'
		;;
	*) die "online Community summary requires HFL_REGISTRY_REGION=cn or global" ;;
	esac
}

print_online_community_summary() {
	local env_file="${ROOT}/.env"
	local host seed seed_email seed_pass seed_org tenant_port admin_port
	local show_credentials=0 credentials_note
	[[ -f "${env_file}" ]] || return 0
	host="$(resolve_console_host)"
	seed="$(read_env_value SEED_INITIAL_DATA)"
	seed_email="$(read_env_value SEED_ADMIN_EMAIL)"
	seed_pass="$(read_env_value SEED_ADMIN_PASSWORD)"
	seed_org="$(read_env_value SEED_ORG_NAME)"
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port=11443
	admin_port="$(read_env_value HFL_ADMIN_PORT)"
	[[ -n "${admin_port}" ]] || admin_port=11444

	if [[ "${seed}" == "1" ]]; then
		[[ -n "${seed_email}" ]] || seed_email="admin@hyperfilelens.com"
		[[ -n "${seed_pass}" ]] || seed_pass="Admin@123"
		[[ -n "${seed_org}" ]] || seed_org="HyperFileLens"
		case "${SHOW_GENERATED_CREDENTIALS}" in
		1 | true | yes | on) show_credentials=1 ;;
		0 | false | no | off) show_credentials=0 ;;
		auto) [[ "${INTERACTIVE_SESSION}" -eq 1 ]] && show_credentials=1 || true ;;
		*) die "invalid HFL_SHOW_GENERATED_CREDENTIALS=${SHOW_GENERATED_CREDENTIALS}" ;;
		esac
		credentials_note="stored in ${env_file}; values are hidden in non-interactive logs"
	fi

	print_result "Installation completed successfully"
	print_section "Installation summary"
	print_value "Version" "$(read_version)"
	print_value "Edition" "$(display_edition_from_dir "${ROOT}")"
	print_value "Platform" "$(installation_platform_display)"
	print_value "Install path" "${ROOT}"
	print_value "Config file" "${env_file}"
	print_value "Log file" "${LOG_FILE}"

	print_spaced_section "Access"
	printf '  HyperFileLens\n'
	print_nested_value "URL" "https://${host}:${tenant_port}/"
	if [[ "${seed}" == "1" ]]; then
		if [[ "${show_credentials}" -eq 1 ]]; then
			print_nested_value "Email" "${seed_email}"
			print_nested_value "Password" "${seed_pass}"
		else
			print_nested_value "Credentials" "${credentials_note}"
		fi
		print_nested_value "Organization" "${seed_org}"
	fi

	printf '\n  Platform Ops\n'
	print_nested_value "URL" "https://${host}:${admin_port}/"
	if [[ "${seed}" == "1" ]]; then
		if [[ "${show_credentials}" -eq 1 ]]; then
			print_nested_value "Email" "${seed_email}"
			print_nested_value "Password" "${seed_pass}"
		else
			print_nested_value "Credentials" "${credentials_note}"
		fi
	else
		warn "Initial seeding is disabled (SEED_INITIAL_DATA=${seed:-0}); no default admin account will be created automatically."
	fi

	if [[ "${seed}" == "1" ]]; then
		SESSION_WARNINGS+=("Change all default passwords after the first login.")
	fi
	print_warning_summary

	print_section "Next steps"
	print_management_value "AI model" \
		"Open Platform Ops → AI Engine → AI Models, add and test a model,"
	print_management_value "" "then set it as Default Agent."
	print_management_value "External access" \
		"If users connect through a public IP or domain, open Platform Ops"
	print_management_value "" \
		"→ Platform → External Access and set the public HyperFileLens URL."

	print_section "Management commands"
	print_management_value "Status" "sudo ${ROOT}/install.sh status"
	print_management_value "Logs" "sudo docker compose -f ${ROOT}/docker-compose.yml logs -f"
	print_management_value "Restart" "sudo ${ROOT}/install.sh restart"
	print_management_value "Backup" "sudo ${ROOT}/install.sh backup"
	print_management_value "Online upgrade" "$(online_community_upgrade_command)"
	print_management_value "Offline upgrade" \
		"sudo ${ROOT}/install.sh upgrade --from /path/to/new-release.tar.gz"
	print_management_value "Uninstall" "sudo ${ROOT}/install.sh uninstall"
}

print_platform_gateway_summary() {
	local host=$1 tenant_port=$2
	local node_id organization version service container_id ai_engine console_state
	local_platform_gateway_agent_is_managed || return 0
	node_id="$(read_agent_env_value HFL_NODE_ID)"
	organization="$(read_agent_env_value HFL_ORG_KEY)"
	organization="${organization#__}"
	organization="${organization%__}"
	version="$(local_platform_gateway_installed_agent_version)"
	service="$(systemctl is-active hyperfilelens-agent.service 2>/dev/null || true)"
	[[ -n "${service}" ]] || service="unknown"
	container_id="$(docker ps -aq --no-trunc \
		--filter 'label=com.hyperfilelens.managed=true' \
		--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
		--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
		--filter 'label=com.docker.compose.service=lensnode' 2>/dev/null | head -1)" \
		|| container_id=""
	ai_engine="unknown"
	if [[ -n "${container_id}" ]]; then
		ai_engine="$(docker inspect --format '{{.State.Status}}' "${container_id}" 2>/dev/null || true)"
		[[ -n "${ai_engine}" ]] || ai_engine="unknown"
	fi
	console_state="not verified by this command"
	[[ "${LOCAL_PLATFORM_GATEWAY_VERIFIED}" -eq 0 ]] || console_state="online"

	print_section "Platform Data Gateway"
	print_value "Role" "Platform Data Gateway"
	print_value "Organization" "${organization:-platform:hfl}"
	print_value "Node ID" "${node_id:-unknown}"
	print_value "Agent version" "${version:-unknown}"
	print_value "Agent service" "${service}"
	print_value "AI engine" "${ai_engine}"
	print_value "Console state" "${console_state}"
	print_value "Console" "https://${host}:${tenant_port}/"
	print_value "Agent root" "${LOCAL_PLATFORM_AGENT_DATA_DIR}"
	print_value "Binaries" "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}"
	print_value "Config" "${LOCAL_PLATFORM_AGENT_DATA_DIR}/config"
	print_value "Data" "${LOCAL_PLATFORM_AGENT_DATA_DIR}/data"
	print_value "Logs" "${LOCAL_PLATFORM_AGENT_DATA_DIR}/logs"
	print_value "Install log" "${LOCAL_PLATFORM_AGENT_DATA_DIR}/logs/install.log"
}

print_online_installation_verification() {
	local sourcelens_mode=$1
	local service container_id ai_engine
	print_section "HyperFileLens services"
	compose_all_profiles ps
	ok "HyperFileLens services are healthy"

	if [[ "${sourcelens_mode}" -ne 0 \
		&& "$(configured_sourcelens_mode)" == "bundled" ]] \
		&& sourcelens_installed; then
		print_section "Insight services"
		sourcelens_compose ps \
			|| warn "Could not display the current Insight service status table"
		ok "Insight services are healthy"
	fi

	local_platform_gateway_agent_is_managed || return 0
	service="$(systemctl is-active hyperfilelens-agent.service 2>/dev/null || true)"
	[[ -n "${service}" ]] || service="unknown"
	container_id="$(docker ps -aq --no-trunc \
		--filter 'label=com.hyperfilelens.managed=true' \
		--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
		--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
		--filter 'label=com.docker.compose.service=lensnode' 2>/dev/null | head -1)" \
		|| container_id=""
	ai_engine="unknown"
	if [[ -n "${container_id}" ]]; then
		ai_engine="$(docker inspect --format '{{.State.Status}}' "${container_id}" 2>/dev/null || true)"
		[[ -n "${ai_engine}" ]] || ai_engine="unknown"
	fi
	print_section "Platform Data Gateway"
	print_value "Agent service" "${service}"
	print_value "AI engine" "${ai_engine}"
	if [[ "${LOCAL_PLATFORM_GATEWAY_VERIFIED}" -eq 1 ]]; then
		print_value "Console" "online"
		ok "Platform Data Gateway is ready"
	else
		print_value "Console" "not verified by this installation"
		skip "Platform Data Gateway readiness was not verified"
	fi
}

package_has_sourcelens() {
	[[ -f "${ROOT}/sourcelens/install.sh" && -f "${ROOT}/sourcelens/docker-compose.yml" ]]
}

package_has_sourcelens_dir() {
	local dir=$1
	[[ -f "${dir}/sourcelens/install.sh" && -f "${dir}/sourcelens/docker-compose.yml" ]]
}

sourcelens_installed() {
	# Release packages stage the SourceLens Compose file before the bundled
	# installer has created its runtime configuration.  Treat that bundle as an
	# installation only after the Compose env symlink (or legacy regular file)
	# exists; otherwise first install would try to stop a stack that has never
	# been configured.
	[[ -f "${SOURCELENS_INSTALL_DIR}/docker-compose.yml" \
		&& -f "${SOURCELENS_INSTALL_DIR}/.env" ]]
}

sourcelens_runtime_present() {
	collect_owned_installation_containers hyperfilelens-sourcelens sourcelens
	((${#OWNED_INSTALLATION_CONTAINER_IDS[@]} > 0))
}

sourcelens_compose() {
	if ! sourcelens_installed; then
		return 0
	fi
	require_docker
	(
		cd "${SOURCELENS_INSTALL_DIR}"
		"${COMPOSE[@]}" "$@"
	)
}

load_sourcelens_compose_lifecycle() {
	local helper="${SOURCELENS_INSTALL_DIR}/compose-lifecycle.sh"
	[[ -f "${helper}" ]] || die "missing bundled SourceLens lifecycle helper: ${helper}"
	# shellcheck disable=SC1090
	source "${helper}"
}

sourcelens_compose_with_lifecycle_recovery() {
	load_sourcelens_compose_lifecycle
	hfl_compose_command_with_exit_event_recovery sourcelens_compose "$@"
}

stop_bundled_sourcelens() {
	if ! sourcelens_installed; then
		return 0
	fi
	step "Stopping SourceLens stack ..."
	sourcelens_compose_with_lifecycle_recovery down
}

remove_sourcelens_images() {
	remove_installation_images 0 1 \
		|| die "SourceLens Docker image cleanup could not be verified"
}

purge_sourcelens_data_dir() {
	local data_dir="${ROOT}/data/sourcelens"
	[[ -d "${data_dir}" ]] || return 0
	safe_assert_path_under_dir "${data_dir}" "${ROOT}/data" "SourceLens data path"
	step "Removing SourceLens data/ ..."
	safe_rm_dir "${data_dir}"
	log "Removed SourceLens data/"
}

uninstall_bundled_sourcelens() {
	local purge_data=${1:-0} configured=0 runtime_present=0
	sourcelens_installed && configured=1
	sourcelens_runtime_present && runtime_present=1
	if [[ "${configured}" -eq 0 && "${runtime_present}" -eq 0 ]]; then
		log "SourceLens not installed at ${SOURCELENS_INSTALL_DIR}; skipping"
		if [[ "${purge_data}" -eq 1 ]]; then
			purge_sourcelens_data_dir
		fi
		return 0
	fi
	step "Uninstalling SourceLens ..."
	if [[ "${configured}" -eq 1 ]]; then
		if ! sourcelens_compose_with_lifecycle_recovery down --remove-orphans; then
			warn "SourceLens Compose cleanup failed; removing only containers verified as installer-owned"
		fi
	else
		warn "SourceLens runtime configuration is missing; removing containers by verified installation ownership"
	fi
	remove_owned_installation_containers "SourceLens" hyperfilelens-sourcelens sourcelens || return 1
	remove_empty_owned_compose_networks hyperfilelens-sourcelens sourcelens || return 1
	if [[ "${purge_data}" -eq 1 ]]; then
		purge_sourcelens_data_dir || return 1
	fi
	log "SourceLens uninstall complete (install dir kept: ${SOURCELENS_INSTALL_DIR})"
}

tree_sha256() {
	local dir=$1
	(
		export LC_ALL=C
		cd "${dir}"
		find . -type f ! -path './__pycache__/*' ! -name '*.pyc' -print0 \
			| sort -z \
			| xargs -0 sha256sum \
			| sha256sum \
			| awk '{print $1}'
	)
}

validate_publish_artifacts() {
	local src_root=$1
	local releases="${src_root}/payload/media/agent-releases"
	local gb="${src_root}/payload/media/gateway-bootstrap"
	local enroll="${src_root}/payload/media/enroll-bootstrap"
	local expected_payload_sha actual_payload_sha
	step "Checking publish artifacts in release package ..."
	[[ -d "${releases}" && -n "$(ls -A "${releases}" 2>/dev/null)" ]] \
		|| die "release package missing agent-releases artifacts"
	[[ -d "${enroll}" && -n "$(ls -A "${enroll}" 2>/dev/null)" ]] \
		|| die "release package missing enroll-bootstrap artifacts"
	expected_payload_sha="$(python3 - "${src_root}/MANIFEST.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print((manifest.get("artifacts") or {}).get("payload_tree_sha256", ""))
PY
)"
	if [[ -n "${expected_payload_sha}" ]]; then
		actual_payload_sha="$(tree_sha256 "${src_root}/payload")"
		[[ "${actual_payload_sha}" == "${expected_payload_sha}" ]] \
			|| die "release package payload sha256 mismatch"
	fi
	if package_has_sourcelens_dir "${src_root}"; then
		local -a required=(
			gateway-bootstrap-linux.sh
			gateway-install-lensnode-sidecar.sh
			gateway-lifecycle.sh
			gateway-install-docker-ubuntu-amd64.sh
			hfl-sentry-sitecustomize.py
			docker-debs-ubuntu2004-amd64.tar.gz
			docker-debs-ubuntu2204-amd64.tar.gz
			docker-debs-ubuntu2404-amd64.tar.gz
			lensnode-image-linux-amd64.tar.gz
		)
		local name
		for name in "${required[@]}"; do
			[[ -f "${gb}/${name}" ]] || die "release package missing gateway-bootstrap/${name}"
		done
	fi
	log "Publish artifact check passed"
}

preflight_sourcelens_bundle() {
	local src_root=$1
	local delivery_mode
	step "Checking SourceLens bundle in upgrade package ..."
	local -a runtime_files=(
		sourcelens/BUILD_INFO.json
		sourcelens/.env.example
		sourcelens/compose-lifecycle.sh
		sourcelens/docker-compose.yml
		sourcelens/install.sh
		sourcelens/patch-env-runtime.py
		sourcelens/sync-sentry-runtime.py
		sourcelens/deploy/nginx/default.conf
		sourcelens/deploy/nginx/hfl-sentry-loader.js
		sourcelens/deploy/nginx/hfl-maintenance/run-creation-gate.conf
		sourcelens/deploy/sentry/hfl-sentry-sitecustomize.py
	)
	local rel
	for rel in "${runtime_files[@]}"; do
		[[ -f "${src_root}/${rel}" ]] || die "missing ${rel}"
	done
	delivery_mode="$(read_delivery_mode_from_dir "${src_root}")"
	if [[ "${delivery_mode}" == "offline" ]]; then
		local -a images=(
			images/10-sourcelens-app.tar.gz
			images/11-sourcelens-lensnode.tar.gz
			images/12-nginx-stable-alpine.tar.gz
		)
		for rel in "${images[@]}"; do
			[[ -f "${src_root}/${rel}" ]] || die "missing SourceLens image archive ${rel}"
		done
	elif [[ "${delivery_mode}" != "registry" ]]; then
		die "unsupported SourceLens delivery mode: ${delivery_mode}"
	fi
	log "SourceLens bundle check passed"
}

should_upgrade_sourcelens() {
	local mode=$1 src_root=$2
	case "${mode}" in
	0) return 1 ;;
	1)
		if package_has_sourcelens_dir "${src_root}"; then
			return 0
		fi
		warn "SourceLens upgrade requested but upgrade package has no sourcelens/; skipping"
		return 1
		;;
	esac
	[[ "$(configured_sourcelens_mode)" == "bundled" ]] \
		&& package_has_sourcelens_dir "${src_root}" \
		&& sourcelens_bundle_changed "${src_root}"
}

sourcelens_bundle_fingerprint() {
	local root=$1
	python3 - "${root}" <<'PY'
import hashlib
import json
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
paths = [
    "docker-compose.yml",
    ".env.example",
    "compose-lifecycle.sh",
    "install.sh",
    "patch-env-runtime.py",
    "sync-sentry-runtime.py",
]
deploy = root / "deploy"
if deploy.is_dir():
    paths.extend(
        path.relative_to(root).as_posix()
        for path in sorted(deploy.rglob("*"))
        if path.is_file()
        and "certs" not in path.parts
        and path.name != "hfl-sentry-config.js"
    )
digest = hashlib.sha256()

# Registry transit references and legacy rebuilt image IDs can change for every
# HFL tag even while the bundled SourceLens release remains pinned. Preserve
# their upstream identity, while digest-pinned upstream/public runtime images
# participate directly in the fingerprint.
build_info_path = root / "BUILD_INFO.json"
if build_info_path.is_file():
    info = json.loads(build_info_path.read_text(encoding="utf-8"))
    semantic_images = {}
    embedded_lensnode = bool(info.get("embed_local_lensnode", False))
    for name, image in sorted((info.get("images") or {}).items()):
        if name == "lensnode" and not embedded_lensnode:
            continue
        if name not in {"backend", "frontend", "lensnode", "nginx", "postgres", "redis"}:
            continue
        ref = str((image or {}).get("ref") or "")
        repository = ref.split("@", 1)[0].rsplit(":", 1)[0].rsplit("/", 1)[-1]
        if repository.startswith("hyperfilelens-sourcelens-"):
            semantic_images[name] = {}
        else:
            semantic_images[name] = {
                "ref": ref,
                "digest": str((image or {}).get("digest") or ""),
            }
    identity = {
        "git_url": info.get("git_url", ""),
        "git_ref": info.get("git_ref", ""),
        "git_commit": info.get("git_commit", ""),
        "version": info.get("version", ""),
        "patchset_sha256": info.get(
            "patchset_sha256", info.get("patch_sha256", "")
        ),
        "patches": info.get("patches", []),
        "build_adapter_sha256": info.get("build_adapter_sha256", ""),
        "build_compose_file": info.get("build_compose_file", ""),
        "embed_local_lensnode": info.get("embed_local_lensnode", False),
        "images": semantic_images,
    }
    digest.update(b"BUILD_INFO.identity\0")
    digest.update(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    )
else:
    digest.update(b"missing:BUILD_INFO.json\0")

for rel in sorted(set(paths)):
    path = root / rel
    if not path.is_file():
        digest.update(f"missing:{rel}\0".encode())
        continue
    digest.update(rel.encode() + b"\0")
    if rel == "docker-compose.yml":
        text = path.read_text(encoding="utf-8")
        text = re.sub(
            r"(?m)^(\s*image:\s*)((?:[^\s\"']*/)?"
            r"hyperfilelens-sourcelens-(?:backend|frontend|lensnode))"
            r"(?::|@)[^\s\"']+\s*$",
            r"\1\2:<distribution-tag>",
            text,
        )
        digest.update(text.encode("utf-8"))
        continue
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
print(digest.hexdigest())
PY
}

sourcelens_bundle_version() {
	local root=$1
	python3 - "${root}/BUILD_INFO.json" <<'PY'
import json
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(1)
version = str(json.loads(path.read_text(encoding="utf-8")).get("version") or "")
if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is None:
    raise SystemExit(1)
print(version)
PY
}

sourcelens_installed_fingerprint_path() {
	printf '%s/data/sourcelens/config/installed-bundle-fingerprint' "${ROOT}"
}

sourcelens_installed_runtime_path() {
	printf '%s/data/sourcelens/config/installed-runtime-images.tsv' "${ROOT}"
}

read_sourcelens_installed_fingerprint() {
	local path
	path="$(sourcelens_installed_fingerprint_path)"
	[[ -f "${path}" ]] || return 0
	tr -d ' \t\r\n' <"${path}"
}

sourcelens_runtime_matches_bundle() {
	local bundle_root=$1 service container_id image expected_backend expected_frontend expected
	read -r expected_backend expected_frontend < <(python3 - "${bundle_root}/BUILD_INFO.json" <<'PY'
import json
import pathlib
import sys

try:
    build = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    raise SystemExit(1)
images = build.get("images") or {}
backend = str((images.get("backend") or {}).get("ref") or "")
frontend = str((images.get("frontend") or {}).get("ref") or "")
if not backend or not frontend or any(character.isspace() for character in backend + frontend):
    raise SystemExit(1)
print(backend, frontend)
PY
	) || return 1
	for service in api worker scheduler web; do
		# Inspect stopped/restarting containers too. A transient process state is
		# handled by health/recovery gates and is not itself an identity drift.
		container_id="$(sourcelens_compose ps --all -q "${service}" 2>/dev/null | head -1)"
		[[ -n "${container_id}" ]] || return 1
		image="$(docker inspect --format '{{.Config.Image}}' "${container_id}" 2>/dev/null || true)"
		case "${service}" in
		api | worker | scheduler) expected="${expected_backend}" ;;
		web) expected="${expected_frontend}" ;;
		esac
		[[ "${image}" == "${expected}" || "${image}" == "${expected}"@* ]] || return 1
	done
	return 0
}

sourcelens_runtime_matches_recorded() {
	local path service expected_image container_id actual_image count=0 seen=' '
	path="$(sourcelens_installed_runtime_path)"
	[[ -f "${path}" ]] || return 1
	while IFS=$'\t' read -r service expected_image; do
		case "${service}" in api | worker | scheduler | web) ;; *) return 1 ;; esac
		[[ -n "${expected_image}" && "${seen}" != *" ${service} "* ]] || return 1
		seen+="${service} "
		count=$((count + 1))
		container_id="$(sourcelens_compose ps --all -q "${service}" 2>/dev/null | head -1)"
		[[ -n "${container_id}" ]] || return 1
		actual_image="$(docker inspect --format '{{.Image}}' "${container_id}" 2>/dev/null || true)"
		[[ "${actual_image}" == "${expected_image}" ]] || return 1
	done <"${path}"
	[[ "${count}" -eq 4 ]]
}

record_sourcelens_installed_bundle() {
	local bundle_root=$1 fingerprint fingerprint_path runtime_path directory
	local fingerprint_tmp runtime_tmp service container_id image_id
	sourcelens_runtime_matches_bundle "${bundle_root}" || return 1
	fingerprint="$(sourcelens_bundle_fingerprint "${bundle_root}")"
	[[ "${fingerprint}" =~ ^[0-9a-f]{64}$ ]] || return 1
	fingerprint_path="$(sourcelens_installed_fingerprint_path)"
	runtime_path="$(sourcelens_installed_runtime_path)"
	directory="$(dirname "${fingerprint_path}")"
	mkdir -p "${directory}"
	fingerprint_tmp="$(mktemp "${directory}/.installed-bundle-fingerprint.XXXXXX")"
	runtime_tmp="$(mktemp "${directory}/.installed-runtime-images.XXXXXX")"
	for service in api worker scheduler web; do
		container_id="$(sourcelens_compose ps --all -q "${service}" 2>/dev/null | head -1)"
		image_id="$(docker inspect --format '{{.Image}}' "${container_id}" 2>/dev/null || true)"
		if [[ -z "${container_id}" || ! "${image_id}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
			rm -f "${fingerprint_tmp}" "${runtime_tmp}"
			return 1
		fi
		printf '%s\t%s\n' "${service}" "${image_id}" >>"${runtime_tmp}"
	done
	printf '%s\n' "${fingerprint}" >"${fingerprint_tmp}"
	chmod 600 "${fingerprint_tmp}" "${runtime_tmp}"
	# The fingerprint is the commit marker: publish exact runtime identities
	# first, then atomically make the semantic bundle record authoritative.
	mv -f "${runtime_tmp}" "${runtime_path}"
	mv -f "${fingerprint_tmp}" "${fingerprint_path}"
	log "Recorded installed SourceLens bundle ${fingerprint:0:12}"
}

sourcelens_bundle_changed() {
	local src_root=$1
	if ! sourcelens_installed || [[ ! -f "${ROOT}/sourcelens/BUILD_INFO.json" ]]; then
		return 0
	fi
	local current target installed previous
	current="$(sourcelens_bundle_fingerprint "${ROOT}/sourcelens")"
	target="$(sourcelens_bundle_fingerprint "${src_root}/sourcelens")"
	installed="$(read_sourcelens_installed_fingerprint)"
	if [[ "${installed}" == "${target}" ]] \
		&& sourcelens_runtime_matches_recorded; then
		log "Bundled SourceLens is unchanged (${target:0:12}); keeping 11445 online"
		return 1
	fi
	if [[ "${installed}" == "${target}" ]]; then
		warn "Bundled SourceLens files match ${target:0:12}, but running containers drifted; reconciling the stack"
	elif [[ -z "${installed}" && "${current}" == "${target}" ]]; then
		warn "Bundled SourceLens target files have no successful runtime record; reconciling the stack"
	else
		previous="${installed:-${current}}"
		log "Bundled SourceLens changed (${previous:0:12} -> ${target:0:12})"
	fi
	return 0
}

preflight_upgrade_sourcelens_removal() {
	local purge_data=$1 runtime_dir="${ROOT}/sourcelens"
	safe_assert_path_under_dir "${runtime_dir}" "${ROOT}" "SourceLens runtime path" || return 1
	if [[ "${purge_data}" -eq 0 && -d "${runtime_dir}/data" && ! -L "${runtime_dir}/data" ]]; then
		warn "SourceLens data is inside the runtime directory. Move it to a safe location before retrying removal: ${runtime_dir}/data"
		return 1
	fi
}

remove_upgrade_sourcelens_runtime() {
	local purge_data=$1 runtime_dir="${ROOT}/sourcelens"
	preflight_upgrade_sourcelens_removal "${purge_data}" || return 1
	uninstall_bundled_sourcelens 0 || return 1
	remove_sourcelens_images || return 1
	if [[ "${purge_data}" -eq 1 ]]; then
		purge_sourcelens_data_dir || return 1
	fi
	if [[ -d "${runtime_dir}" ]]; then
		safe_rm_dir "${runtime_dir}"
	fi
	log "SourceLens application runtime removed from this host"
}

configure_sl_queue_monitor() {
	local helper="${ROOT}/configure-sl-queue-monitor.py"
	[[ -f "${helper}" ]] || helper="${INSTALLER_SCRIPT_DIR}/configure-sl-queue-monitor.py"
	if [[ ! -f "${helper}" ]]; then
		warn "Bundled queue-monitor helper is unavailable; core services are unaffected"
		return 0
	fi
	python3 "${helper}" --root "${ROOT}" "$@" \
		|| warn "Bundled queue-monitor setup failed; core services are unaffected"
	return 0
}

verify_sl_queue_config() {
	local helper="${ROOT}/configure-sl-queue-monitor.py"
	[[ -f "${helper}" ]] || helper="${INSTALLER_SCRIPT_DIR}/configure-sl-queue-monitor.py"
	python3 "${helper}" --root "${ROOT}" --verify-queues --timeout 60 \
		|| die "SourceLens default queue is not verified against worker subscriptions"
}

configure_lens_bridge_env() {
	local host tenant_port build_info
	host="$(resolve_console_host)"
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port="11443"
	build_info="${ROOT}/sourcelens/BUILD_INFO.json"
	python3 - "${ROOT}/.env" "${host}" "${tenant_port}" "${build_info}" <<'PY'
import json
import pathlib
import re
import sys

env_path = pathlib.Path(sys.argv[1])
host = sys.argv[2]
tenant_port = sys.argv[3]
build_info_path = pathlib.Path(sys.argv[4])
if not env_path.exists():
    raise SystemExit(0)
text = env_path.read_text(encoding="utf-8")

def read_key(name: str, default: str = "") -> str:
    match = re.search(rf"^{re.escape(name)}=(.*)$", text, flags=re.M)
    if not match:
        return default
    return match.group(1).strip().strip('"').strip("'")

frontend = read_key("FRONTEND_URL", "").rstrip("/")
if not frontend:
    frontend = f"https://{host}:{tenant_port}"
no_proxy = [item.strip() for item in read_key("NO_PROXY").split(",") if item.strip()]
if "sourcelens-nginx" not in no_proxy:
    no_proxy.append("sourcelens-nginx")

updates = {
    "LENS_BASE_URL": "http://sourcelens-nginx",
    "LENS_GATEWAY_BASE_URL": f"{frontend}/sourcelens",
    "NO_PROXY": ",".join(no_proxy),
}
if build_info_path.is_file():
    build_info = json.loads(build_info_path.read_text(encoding="utf-8"))
    git_ref = str(build_info.get("git_ref") or "").strip()
    if re.fullmatch(r"v\d+\.\d+\.\d+", git_ref):
        updates["SOURCELENS_GIT_REF"] = git_ref

def set_key(name: str, value: str) -> None:
    global text
    pattern = rf"^{re.escape(name)}=.*$"
    replacement = f"{name}={value}"
    if re.search(pattern, text, flags=re.M):
        text = re.sub(pattern, replacement, text, count=1, flags=re.M)
    else:
        text = text.rstrip() + f"\n{replacement}\n"

for key, value in updates.items():
    set_key(key, value)
env_path.write_text(text, encoding="utf-8")
print(f"[install.sh] configured {', '.join(updates.keys())} for bundled SourceLens")
PY
}

install_bundled_sourcelens() {
	local script="${ROOT}/sourcelens/install.sh"
	local console_bind console_port
	[[ -f "${script}" ]] || die "missing bundled SourceLens installer: ${script}"
	console_bind="$(read_env_value SOURCELENS_CONSOLE_BIND_ADDRESS)"
	[[ -n "${console_bind}" ]] || console_bind="0.0.0.0"
	console_port="$(read_env_value SOURCELENS_CONSOLE_PORT)"
	[[ -n "${console_port}" ]] || console_port="11445"
	stop_bundled_sourcelens
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		step "Preparing bundled Insight services"
	else
		step "Installing bundled SourceLens ..."
	fi
	SOURCELENS_INSTALL_DIR="${ROOT}/sourcelens" \
		SOURCELENS_DATA_DIR="${ROOT}/data/sourcelens" \
		SOURCELENS_CONFIG_DIR="${ROOT}/data/sourcelens/config" \
		HFL_PARENT_ENV_FILE="${ROOT}/.env" \
		SOURCELENS_TLS_CERT_DIR="${ROOT}/deploy/nginx/certs" \
		SOURCELENS_CONSOLE_BIND_ADDRESS="${console_bind}" \
		SOURCELENS_CONSOLE_PORT="${console_port}" \
		SOURCELENS_NGINX_HTTPS_PORT="${console_port}" \
		HFL_PARENT_SESSION=1 \
		HFL_NO_BANNER=1 \
		HFL_LOG_FILE= \
		bash "${script}" install --skip-image-load
}

should_install_sourcelens() {
	local mode=$1
	case "${mode}" in
	0) return 1 ;;
	1) return 0 ;;
	esac
	[[ "$(configured_sourcelens_mode)" == "bundled" ]] && package_has_sourcelens
}

configured_sourcelens_mode() {
	local mode
	mode="$(read_env_value SOURCELENS_MODE | tr 'A-Z' 'a-z')"
	[[ -n "${mode}" ]] || mode="bundled"
	case "${mode}" in
	bundled | external) printf '%s' "${mode}" ;;
	*) die "invalid SOURCELENS_MODE=${mode} (use bundled or external)" ;;
	esac
}

platform_gateway_auto_deploy_enabled() {
	local enabled
	enabled="$(read_env_boolean HFL_PLATFORM_GATEWAY_AUTO_DEPLOY true)" \
		|| die "invalid HFL_PLATFORM_GATEWAY_AUTO_DEPLOY value (use true or false)"
	[[ "${enabled}" == "true" ]]
}

check_local_platform_gateway_continuity() {
	if ! platform_gateway_auto_deploy_enabled; then
		return 0
	fi
	if [[ ! -f "$(local_platform_gateway_agent_env_file)" ]]; then
		skip "Installer-managed platform Gateway is not installed; bootstrap follows the control-plane upgrade"
		return 0
	fi
	# A control-plane release must not mutate independently running Gateway,
	# Agent, or LensNode workloads. Wait only for their existing control channels
	# to recover; their upgrade remains a separate lifecycle operation.
	if wait_for_local_platform_gateway_readiness 180; then
		ok "Installer-managed platform Gateway recovered after the control-plane upgrade"
	else
		warn "Installer-managed platform Gateway is not ready after the control-plane upgrade: ${LOCAL_PLATFORM_GATEWAY_READINESS_REASON:-unknown reason}"
	fi
}

read_agent_env_value() {
	local key=$1 env_file
	env_file="$(local_platform_gateway_agent_env_file)"
	[[ -f "${env_file}" ]] || return 0
	grep -E "^${key}=" "${env_file}" 2>/dev/null \
		| head -1 | cut -d= -f2- | tr -d '\r' || true
}

local_platform_gateway_agent_env_file() {
	local canonical="${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/agent.env"
	local legacy="${LOCAL_PLATFORM_AGENT_LEGACY_DATA_DIR}/agent.env"
	if [[ -f "${canonical}" && ( -f "${LOCAL_PLATFORM_AGENT_DATA_DIR}/data/agent.db" || ! -f "${legacy}" ) ]]; then
		printf '%s' "${canonical}"
		return 0
	fi
	if [[ -f "${legacy}" ]]; then
		printf '%s' "${legacy}"
		return 0
	fi
	printf '%s' "${canonical}"
}

local_platform_gateway_agent_installer() {
	local canonical="${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh"
	if [[ -f "${canonical}" && ! -L "${canonical}" ]]; then
		printf '%s' "${canonical}"
		return 0
	fi
	local legacy="${LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR}/install.sh"
	if [[ -f "${legacy}" && ! -L "${legacy}" ]]; then
		printf '%s' "${legacy}"
		return 0
	fi
	printf '%s' "${canonical}"
}

local_platform_gateway_agent_has_unified_layout() {
	[[ -f "${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/agent.env" \
		&& -f "${LOCAL_PLATFORM_AGENT_DATA_DIR}/data/agent.db" \
		&& -f "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh" ]]
}

local_platform_gateway_agent_is_managed() {
	local env_file
	env_file="$(local_platform_gateway_agent_env_file)"
	[[ ! -L "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}" \
		&& ! -L "${LOCAL_PLATFORM_AGENT_DATA_DIR}" \
		&& -f "${env_file}" && ! -L "${env_file}" ]] || return 1
	[[ ( "$(read_agent_env_value HFL_ORG_KEY)" == "platform:hfl" \
		|| "$(read_agent_env_value HFL_ORG_KEY)" == "__platform_lens__" ) \
		&& "$(read_agent_env_value HFL_NODE_ROLE)" == "gateway" ]]
}

local_agent_canonical_artifacts_detected() {
	local canonical_env="${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/agent.env"
	[[ -e "${canonical_env}" || -L "${canonical_env}" \
		|| -e "${LOCAL_PLATFORM_AGENT_DATA_DIR}/data/agent.db" \
		|| -L "${LOCAL_PLATFORM_AGENT_DATA_DIR}/data/agent.db" \
		|| -e "${LOCAL_PLATFORM_AGENT_DATA_DIR}/INSTALLED_VERSION" \
		|| -L "${LOCAL_PLATFORM_AGENT_DATA_DIR}/INSTALLED_VERSION" \
		|| -e "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh" \
		|| -L "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh" \
		|| -e "${LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR}/install.sh" \
		|| -L "${LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR}/install.sh" ]]
}

local_agent_legacy_data_detected() {
	local legacy_env="${LOCAL_PLATFORM_AGENT_LEGACY_DATA_DIR}/agent.env"
	[[ -e "${legacy_env}" || -L "${legacy_env}" ]]
}

local_agent_service_detected() {
	[[ -e "${LOCAL_PLATFORM_AGENT_SYSTEMD_UNIT_FILE}" \
		|| -L "${LOCAL_PLATFORM_AGENT_SYSTEMD_UNIT_FILE}" ]]
}

local_agent_installation_detected() {
	local_agent_canonical_artifacts_detected \
		|| local_agent_legacy_data_detected \
		|| local_agent_service_detected
}

local_agent_trusted_uninstaller() {
	local canonical="${LOCAL_PLATFORM_AGENT_INSTALL_DIR}/install.sh"
	local legacy="${LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR}/install.sh"
	if [[ -f "${canonical}" && ! -L "${canonical}" ]]; then
		printf '%s' "${canonical}"
		return 0
	fi
	if [[ -f "${legacy}" && ! -L "${legacy}" ]]; then
		printf '%s' "${legacy}"
		return 0
	fi
	return 1
}

fail_local_agent_installation_conflict() {
	local uninstaller=""
	uninstaller="$(local_agent_trusted_uninstaller || true)"
	printf '[%s] %s\n\n' \
		"$(hfl_color_level FAIL)" \
		"$(hfl_finish_sentence 'A conflicting HyperFileLens Agent installation was detected')" >&2
	if local_agent_canonical_artifacts_detected; then
		printf '       %-17s %s\n' 'Agent root' "${LOCAL_PLATFORM_AGENT_DATA_DIR}" >&2
	fi
	if local_agent_legacy_data_detected; then
		printf '       %-17s %s\n' 'Legacy data' "${LOCAL_PLATFORM_AGENT_LEGACY_DATA_DIR}" >&2
	fi
	if local_agent_service_detected; then
		printf '       %-17s %s\n' 'Service' "${LOCAL_PLATFORM_AGENT_SYSTEMD_UNIT_FILE}" >&2
	fi
	if [[ -n "${uninstaller}" ]]; then
		printf '\n       Uninstall the existing Agent, then run this installer again:\n\n' >&2
		printf '         sudo %s uninstall\n' "${uninstaller}" >&2
	else
		printf '       %-17s %s\n' 'Agent installer' 'not found' >&2
		printf '\n       The Agent was not completely uninstalled. Remove the listed residual\n' >&2
		printf '       resources, then run this installer again.\n' >&2
	fi
	printf '\n       Alternatively, install HyperFileLens on another host.\n' >&2
	printf '       No Agent, Docker service, or configuration was changed.\n' >&2
	exit 1
}

preflight_local_platform_gateway_agent_conflict() {
	platform_gateway_auto_deploy_enabled || return 0
	local_agent_installation_detected || return 0
	local_platform_gateway_agent_is_managed && return 0
	fail_local_agent_installation_conflict
}

uninstall_managed_local_platform_gateway() {
	local installer
	installer="$(local_platform_gateway_agent_installer)"
	local container_id=""
	local_platform_gateway_agent_is_managed || return 1
	[[ -f "${installer}" && ! -L "${installer}" ]] \
		|| die "installer-managed local Platform Data Gateway has no trusted Agent uninstaller: ${installer}"

	step "Uninstalling installer-managed local Platform Data Gateway ..."
	if ! run_as_root env \
		HFL_PARENT_SESSION=1 \
		HFL_NO_BANNER=1 \
		HFL_LOG_FILE= \
		/bin/bash "${installer}" uninstall --purge-all; then
		die "installer-managed local Platform Data Gateway uninstall failed; HFL runtime was preserved for retry"
	fi
	[[ ! -e "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}" && ! -L "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}" ]] \
		|| die "local Platform Data Gateway Agent install path remains after uninstall: ${LOCAL_PLATFORM_AGENT_INSTALL_DIR}"
	[[ ! -e "${LOCAL_PLATFORM_AGENT_DATA_DIR}" && ! -L "${LOCAL_PLATFORM_AGENT_DATA_DIR}" ]] \
		|| die "local Platform Data Gateway Agent data remains after uninstall: ${LOCAL_PLATFORM_AGENT_DATA_DIR}"
	command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 \
		|| die "Docker is unavailable while verifying local Platform Data Gateway cleanup"
	container_id="$(docker ps -aq --no-trunc \
		--filter 'label=com.hyperfilelens.managed=true' \
		--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
		--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
		--filter 'label=com.docker.compose.service=lensnode' | head -1)" \
		|| die "failed to verify local Platform Data Gateway AI engine cleanup"
	[[ -z "${container_id}" ]] \
		|| die "local Platform Data Gateway AI engine remains after uninstall: ${container_id}"
	ok "Installer-managed local Platform Data Gateway removed"
}

local_platform_gateway_readiness_once() {
	LOCAL_PLATFORM_GATEWAY_READINESS_REASON=""
	if ! run_as_root systemctl is-active --quiet hyperfilelens-agent.service; then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="Agent service is not active"
		return 1
	fi

	local node_id container_id running api_service query
	node_id="$(read_agent_env_value HFL_NODE_ID)"
	if [[ ! "${node_id}" =~ ^[0-9]+$ ]]; then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="managed Agent node ID is missing or invalid"
		return 1
	fi
	container_id="$(docker ps -aq --no-trunc \
		--filter 'label=com.hyperfilelens.managed=true' \
		--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
		--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
		--filter 'label=com.docker.compose.service=lensnode' | head -1)"
	if [[ -z "${container_id}" ]]; then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="managed AI engine container is missing"
		return 1
	fi
	running="$(docker inspect --format '{{.State.Running}}' "${container_id}" 2>/dev/null || true)"
	if [[ "${running}" != "true" ]]; then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="managed AI engine container is not running"
		return 1
	fi
	api_service="$(active_api_service 2>/dev/null)" || {
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="active HFL API color is unavailable"
		return 1
	}
	query="from apps.lens_bridge.models import LensGatewayLink; from apps.lens_bridge.services.gateway_readiness import gateway_runtime_state; from apps.lens_bridge.services.provisioning import sync_gateway_lensnode_status; link = LensGatewayLink.objects.select_related('gateway').filter(gateway_id=${node_id}, scope='platform').first(); link = sync_gateway_lensnode_status(link) if link is not None else None; state = gateway_runtime_state(link); raise SystemExit(0 if link is not None and state['hfl_usable'] and state['copilot_eligible'] else 1)"
	if ! compose_in_root exec -T "${api_service}" python manage.py shell -c "${query}" \
		>/dev/null 2>&1; then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="managed Platform Data Gateway link, Agent WebSocket, or AI engine is not online and usable"
		return 1
	fi
	return 0
}

wait_for_local_platform_gateway_readiness() {
	local timeout_seconds=${1:-180} deadline
	if [[ ! "${timeout_seconds}" =~ ^(0|[1-9][0-9]*)$ ]] \
		|| ((timeout_seconds > 900)); then
		LOCAL_PLATFORM_GATEWAY_READINESS_REASON="readiness timeout must be between 0 and 900 seconds"
		return 2
	fi
	deadline=$((SECONDS + timeout_seconds))
	while true; do
		if local_platform_gateway_readiness_once; then
			LOCAL_PLATFORM_GATEWAY_VERIFIED=1
			ok "Platform Data Gateway is online and usable"
			return 0
		fi
		if ((SECONDS >= deadline)); then
			return 1
		fi
		sleep 2
	done
}

local_platform_gateway_installed_agent_version() {
	local version_file="${LOCAL_PLATFORM_AGENT_DATA_DIR}/INSTALLED_VERSION"
	if [[ ! -f "${version_file}" ]]; then
		version_file="${LOCAL_PLATFORM_AGENT_LEGACY_INSTALL_DIR}/INSTALLED_VERSION"
	fi
	[[ -f "${version_file}" ]] || return 0
	tr -d ' \t\r\n' <"${version_file}"
}

local_platform_gateway_agent_archive() {
	local version=$1 release_dir="${ROOT}/data/media/agent-releases/${1}"
	local ubuntu_release="" candidate
	local -a candidates=()
	if [[ -f /etc/os-release ]]; then
		ubuntu_release="$(awk -F= '$1 == "VERSION_ID" {gsub(/"/, "", $2); print $2; exit}' /etc/os-release)"
	fi
	case "${ubuntu_release}" in
	20.04) ubuntu_release=ubuntu2004 ;;
	22.04) ubuntu_release=ubuntu2204 ;;
	24.04) ubuntu_release=ubuntu2404 ;;
	*) ubuntu_release="" ;;
	esac
	if [[ -n "${ubuntu_release}" ]]; then
		candidates+=("${release_dir}/hfl-agent-${version}-linux-amd64-${ubuntu_release}.tar.gz")
	fi
	candidates+=("${release_dir}/hfl-agent-${version}-linux-amd64.tar.gz")
	for candidate in "${candidates[@]}"; do
		if [[ -f "${candidate}" && ! -L "${candidate}" ]]; then
			printf '%s' "${candidate}"
			return 0
		fi
	done
	return 1
}

upgrade_local_platform_gateway_agent() {
	local desired=$1 archive install_script marker
	archive="$(local_platform_gateway_agent_archive "${desired}")" \
		|| die "no exact local platform Gateway Agent archive exists for ${desired}"
	install_script="$(local_platform_gateway_agent_installer)"
	marker="${ROOT}/data/.platform-gateway-agent-upgrade"
	[[ -f "${install_script}" && ! -L "${install_script}" ]] \
		|| die "installer-managed local platform Gateway has no trusted Agent installer"

	step "Upgrading installer-managed local platform Gateway Agent to ${desired}"
	printf '%s\n' "${desired}" | run_as_root tee "${marker}" >/dev/null
	if ! run_as_root /bin/bash "${install_script}" upgrade \
		--from "${archive}" --yes --quiet-footer; then
		die "installer-managed local platform Gateway Agent upgrade failed; its rollback was requested"
	fi
	if [[ "$(local_platform_gateway_installed_agent_version)" != "${desired}" ]]; then
		die "installer-managed local platform Gateway Agent did not converge to ${desired}"
	fi
	run_as_root rm -f "${marker}"
	ok "Installer-managed local platform Gateway Agent upgraded to ${desired}"
}

verify_local_platform_gateway_agent() {
	local desired=$1 installed
	installed="$(local_platform_gateway_installed_agent_version)"
	[[ "${installed}" == "${desired}" ]] \
		|| die "installer-managed local platform Gateway Agent is ${installed:-unknown}, expected ${desired}"
	run_as_root systemctl is-active --quiet hyperfilelens-agent.service \
		|| die "installer-managed local platform Gateway Agent service is not active"
}

converge_local_platform_gateway_lensnode() {
	local desired_id current_id container_id running script image_ref archive
	local loaded_id versioned_ref versioned_id
	local layout_migration=0 legacy_layout_adopted=0
	image_ref="${LOCAL_PLATFORM_LENSNODE_IMAGE}"
	archive="${ROOT}/data/media/gateway-bootstrap/lensnode-image-linux-amd64.tar.gz"
	# Load the archive shipped with this release before comparing. A pre-existing
	# local :latest tag is not this release. The versioned upstream tag in the
	# same archive is the desired name; :latest stays only as a compatibility alias.
	if [[ -f "${archive}" && ! -L "${archive}" ]]; then
		log "Loading the release Platform Data Gateway AI engine image"
		docker load -i "${archive}" \
			|| die "failed to load Platform Data Gateway AI engine image"
		loaded_id="$(docker image inspect --format '{{.Id}}' \
			"${LOCAL_PLATFORM_LENSNODE_IMAGE}" 2>/dev/null || true)"
		if [[ -n "${loaded_id}" ]]; then
			while IFS= read -r versioned_ref; do
				[[ -n "${versioned_ref}" ]] || continue
				versioned_id="$(docker image inspect --format '{{.Id}}' \
					"${versioned_ref}" 2>/dev/null || true)"
				if [[ "${versioned_id}" == "${loaded_id}" ]]; then
					image_ref="${versioned_ref}"
					break
				fi
			done < <(
				docker image ls oneprolabs/sourcelens-lensnode \
					--format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
					| grep -E '^oneprolabs/sourcelens-lensnode:[0-9]+\.[0-9]+\.[0-9]+$' \
					| sort -Vr || true
			)
		fi
	fi
	desired_id="$(docker image inspect --format '{{.Id}}' \
		"${image_ref}" 2>/dev/null || true)"
	[[ -n "${desired_id}" ]] \
		|| die "Platform Data Gateway AI engine image is unavailable: ${image_ref}"
	container_id="$(docker ps -aq --no-trunc \
		--filter 'label=com.hyperfilelens.managed=true' \
		--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
		--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
		--filter 'label=com.docker.compose.service=lensnode' | head -1)"
	# Pre-unification Gateway containers used the SourceLens Compose project
	# name. Find only containers tied to the known legacy LensNode directory;
	# unrelated SourceLens LensNode projects must remain untouched.
	if [[ -z "${container_id}" ]]; then
		local candidate working_dir config_files
		while IFS= read -r candidate; do
			[[ -n "${candidate}" ]] || continue
			working_dir="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "${candidate}" 2>/dev/null || true)"
			config_files="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "${candidate}" 2>/dev/null || true)"
			if [[ "${working_dir}" == "${LOCAL_PLATFORM_LEGACY_LENSNODE_COMPOSE_DIR}" \
				|| ",${config_files}," == *",${LOCAL_PLATFORM_LEGACY_LENSNODE_COMPOSE_DIR}/docker-compose.yml,"* ]]; then
				container_id="${candidate}"
				break
			fi
		done < <(docker ps -aq --no-trunc \
			--filter 'label=com.docker.compose.project=sourcelens' \
			--filter 'label=com.docker.compose.service=lensnode')
	fi
	[[ -n "${container_id}" ]] \
		|| die "installer-managed Platform Data Gateway AI engine container is missing"
	current_id="$(docker inspect --format '{{.Image}}' "${container_id}" 2>/dev/null || true)"
	if [[ -e "${LOCAL_PLATFORM_LEGACY_LENSNODE_ENV_FILE}" ]] \
		|| [[ -d "${LOCAL_PLATFORM_LEGACY_LENSNODE_COMPOSE_DIR}" ]]; then
		layout_migration=1
		# Only authorize the sidecar's legacy adoption shortcut when the
		# canonical env file is absent. If both layouts already exist, the
		# sidecar must compare them and reject conflicting credentials.
		if [[ ! -e "${LOCAL_PLATFORM_LENSNODE_ENV_FILE}" \
			&& ! -e "${LOCAL_PLATFORM_LENSNODE_COMPOSE_DIR}/docker-compose.yml" ]]; then
			legacy_layout_adopted=1
		fi
	fi
	if [[ "${current_id}" == "${desired_id}" && "${layout_migration}" -eq 0 ]]; then
		if [[ "${HFL_ONLINE_CHILD:-0}" != "1" ]]; then
			skip "Platform Data Gateway AI engine already uses the desired image"
		fi
	else
		script="${ROOT}/data/media/gateway-bootstrap/gateway-install-lensnode-sidecar.sh"
		[[ -f "${script}" && ! -L "${script}" ]] \
			|| die "Platform Data Gateway AI engine installer is missing: ${script}"
		if [[ "${layout_migration}" -eq 1 && "${current_id}" == "${desired_id}" ]]; then
			step "Migrating the Platform Data Gateway AI engine into the unified Agent Root"
		else
			step "Recreating the Platform Data Gateway AI engine for a changed image"
		fi
		run_as_root env \
			HFL_LENS_ENV_FILE="${LOCAL_PLATFORM_LENSNODE_ENV_FILE}" \
			HFL_GATEWAY_COMPOSE_DIR="${LOCAL_PLATFORM_LENSNODE_COMPOSE_DIR}" \
			HFL_AGENT_ROOT="${LOCAL_PLATFORM_AGENT_DATA_DIR}" \
			HFL_LEGACY_LAYOUT_ADOPTED="${legacy_layout_adopted}" \
			HFL_INSECURE_TLS=1 \
			LENSNODE_IMAGE="${image_ref}" \
			/bin/bash "${script}"
		container_id="$(docker ps -aq --no-trunc \
			--filter 'label=com.hyperfilelens.managed=true' \
			--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
			--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
			--filter 'label=com.docker.compose.service=lensnode' | head -1)"
		current_id="$(docker inspect --format '{{.Image}}' "${container_id}" 2>/dev/null || true)"
		[[ "${current_id}" == "${desired_id}" ]] \
			|| die "Platform Data Gateway AI engine did not converge to the desired image"
	fi
	running="$(docker inspect --format '{{.State.Running}}' "${container_id}" 2>/dev/null || true)"
	[[ "${running}" == "true" ]] \
		|| die "installer-managed Platform Data Gateway AI engine is not running"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		ok "Platform Data Gateway AI engine is running with the desired image"
	fi
}

ensure_local_platform_gateway() {
	if ! platform_gateway_auto_deploy_enabled; then
		skip "Local platform Gateway auto-deploy is disabled"
		return 0
	fi

	require_root_or_sudo
	require_docker
	[[ "$(uname -s)" == "Linux" && "$(uname -m)" == "x86_64" ]] \
		|| die "local platform Gateway auto-deploy requires Linux amd64/x86_64"
	local helper="${ROOT}/data/media/enroll-bootstrap/hfl-enroll-linux-amd64"
	[[ -x "${helper}" ]] \
		|| die "local platform Gateway enrollment helper is missing: ${helper}"

	step "Ensuring installer-managed local platform Gateway"
	local command_output parsed org_key token api_base wss_url managed_node_ids
	command_output="$(
		compose_in_root exec -T "$(active_api_service)" \
			python manage.py ensure_local_platform_gateway_enrollment
	)" || die "failed to issue local platform Gateway enrollment credentials"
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
	)" || die "failed to parse local platform Gateway enrollment credentials"
	IFS=$'\t' read -r org_key token api_base wss_url managed_node_ids <<<"${parsed}"
	[[ "${org_key}" == "platform:hfl" || "${org_key}" == "__platform_lens__" ]] \
		|| die "local platform Gateway enrollment returned an unexpected transport namespace"

	local tenant_port
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port=11443
	[[ "${tenant_port}" =~ ^[0-9]+$ ]] && ((tenant_port >= 1 && tenant_port <= 65535)) \
		|| die "invalid HFL_TENANT_PORT for local platform Gateway: ${tenant_port}"
	# This installer owns both endpoints on the same host. Keep its Agent off
	# public/NAT paths and scope the TLS exception to this local managed Gateway.
	api_base="https://127.0.0.1:${tenant_port}"
	wss_url="wss://127.0.0.1:${tenant_port}/ws/node/agent/"

	local existing_org existing_role existing_node_id existing_token desired_version installed_version
	existing_org="$(read_agent_env_value HFL_ORG_KEY)"
	existing_role="$(read_agent_env_value HFL_NODE_ROLE)"
	existing_node_id="$(read_agent_env_value HFL_NODE_ID)"
	existing_token="$(read_agent_env_value HFL_NODE_TOKEN)"
	if [[ -n "${existing_org}${existing_role}${existing_node_id}${existing_token}" ]]; then
		[[ "${existing_org}" == "${org_key}" && "${existing_role}" == "gateway" ]] \
			|| die "an existing HFL Agent on this host conflicts with local platform Gateway auto-deploy"
		if [[ -n "${existing_node_id}" ]]; then
			case ",${managed_node_ids}," in
			*",${existing_node_id},"*) ;;
			*) die "the existing platform Gateway Agent is not managed by the HFL installer" ;;
			esac
		elif [[ "${existing_token}" != "${token}" ]]; then
			die "the partially enrolled platform Gateway Agent was not created by the HFL installer"
		fi
		desired_version="$(read_version)"
		installed_version="$(local_platform_gateway_installed_agent_version)"
		if [[ "${installed_version}" == "${desired_version}" ]]; then
			skip "Local platform Gateway Agent already uses ${desired_version}"
		elif ! local_platform_gateway_agent_has_unified_layout; then
			# The current enrollment helper must perform the first old-layout
			# migration. Running the legacy installer here would upgrade files in
			# place and bypass identity/state migration.
			skip "Legacy platform Gateway layout will be migrated by the Agent installer"
		else
			upgrade_local_platform_gateway_agent "${desired_version}"
		fi
	fi

	run_as_root env \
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
		HFL_PARENT_SESSION="${HFL_ONLINE_CHILD:-0}" \
		HFL_NO_BANNER=1 \
		"${helper}" gateway-install --yes --no-banner
	desired_version="$(read_version)"
	verify_local_platform_gateway_agent "${desired_version}"
	converge_local_platform_gateway_lensnode
	if ! wait_for_local_platform_gateway_readiness 180; then
		die "installer-managed local platform Gateway readiness failed: ${LOCAL_PLATFORM_GATEWAY_READINESS_REASON:-unknown reason}"
	fi
}

persist_captured_command_output() {
	local output=$1
	[[ -n "${output}" && -n "${LOG_FILE:-}" && -f "${LOG_FILE}" \
		&& ! -L "${LOG_FILE}" ]] || return 0
	printf '%s\n' "${output}" | timestamp_log_stream "${LOG_FILE}"
}

render_deployment_command_output() {
	local output=$1 line value
	RENDERED_DEPLOYMENT_WARNINGS=0
	persist_captured_command_output "${output}"
	while IFS= read -r line || [[ -n "${line}" ]]; do
		line="${line#"${line%%[![:space:]]*}"}"
		[[ -n "${line}" ]] || continue
		if [[ "${line}" =~ ^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[^]]+Z\][[:space:]]+\[[A-Z]+\].*\][[:space:]]+-[[:space:]]+(.*)$ ]]; then
			line="${BASH_REMATCH[1]}"
		fi
		case "${line}" in
		*Django\ Admin:\ auto-registered\ *|*QuotaProvider\ registered\ *|*AuthzProvider\ registered\ *)
			# Framework/plugin startup records remain in the durable log. They are
			# not results of the deployment operation itself.
			continue
			;;
		Email\ sign-up:*|Enterprise\ registration:*|Personal\ registration:*|Google\ OAuth:*|Turnstile:*|SMTP:*)
			log "${line/:/}"
			;;
		Deployment-managed\ SMTP\ is\ unavailable\;*)
			skip "SMTP synchronization skipped because SMTP is not configured"
			;;
		HFL_IDENTITY_STATUS=*|HFL_GOOGLE_OAUTH_STATUS=*)
			# Internal machine-readable result markers are represented by the
			# surrounding structured status lines.
			;;
		*WARNING*|*Warning*|*warning*|*preserved*|*failed*|*Failed*)
			RENDERED_DEPLOYMENT_WARNINGS=$((RENDERED_DEPLOYMENT_WARNINGS + 1))
			warn "${line}"
			;;
		*)
			printf '%s\n' "${line}"
			;;
		esac
	done <<<"${output}"
}

sync_optional_identity_settings() {
	step "Checking effective identity and email settings"
	local output command_status
	set +e
	output="$(
		compose_in_root exec -T "$(active_api_service)" \
			python manage.py ensure_deployment_identity_settings 2>&1
	)"
	command_status=$?
	set -e
	if [[ -n "${output}" ]]; then
		if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
			render_deployment_command_output "${output}"
		else
			printf '%s\n' "${output}"
		fi
	fi
	if [[ "${command_status}" -ne 0 ]]; then
		warn "Optional identity or email checks could not be completed; core services remain available"
		return 0
	fi
	if grep -F 'HFL_IDENTITY_STATUS=warning' <<<"${output}" >/dev/null; then
		if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
			if [[ "${RENDERED_DEPLOYMENT_WARNINGS:-0}" -eq 0 ]]; then
				ok "Effective identity and email settings checked"
			else
				log "Effective identity and email checks completed with warnings"
			fi
		else
			warn "Effective identity or email configuration needs attention; runtime overrides were not changed"
		fi
	else
		ok "Effective identity and email settings checked"
	fi

	set +e
	output="$(
		compose_in_root exec -T "$(active_api_service)" \
			python manage.py check_google_oauth_readiness 2>&1
	)"
	command_status=$?
	set -e
	if [[ -n "${output}" ]]; then
		if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
			render_deployment_command_output "${output}"
		else
			printf '%s\n' "${output}"
		fi
	fi
	if [[ "${command_status}" -ne 0 ]]; then
		warn "Google OAuth local route or generated callback is not ready; core services remain available"
	fi
}

# --- Commands ---

cmd_install() {
	local sourcelens_mode=-1 allow_main_build=0 concise_online=0 summary_output=""
	local had_install_in_progress=0
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--with-sourcelens) sourcelens_mode=1 ;;
		--hfl-only) sourcelens_mode=0 ;;
		--yes) ;; # Fresh installation has no confirmation prompt; accept automation parity with upgrade.
		--direct-host) [[ $# -ge 2 && -n "${2:-}" ]] || die "--direct-host requires a value" 2; PUBLIC_HOST="$2"; shift ;;
		--public-url) [[ $# -ge 2 ]] || die "--public-url requires a value" 2; PUBLIC_URL="$2"; shift ;;
		--admin-public-url) [[ $# -ge 2 ]] || die "--admin-public-url requires a value" 2; ADMIN_PUBLIC_URL="$2"; shift ;;
		--runtime-env-file) [[ $# -ge 2 && -n "${2:-}" ]] || die "--runtime-env-file requires a path" 2; RUNTIME_ENV_FILE="$2"; shift ;;
		--allow-main-build) allow_main_build=1 ;;
		*) die "unknown install option: $1" 2 ;;
		esac
		shift
	done

	local source_root version
	source_root="$(resolve_source_root)"
	version="$(read_version_from_dir "${source_root}")"
	if [[ "$(read_channel_from_dir "${source_root}")" == "main" && "${allow_main_build}" -ne 1 ]]; then
		die "main channel packages require --allow-main-build"
	fi
	# Reject a conflicting host Agent before copying or validating the release
	# package and before any Docker runtime or container operation. An existing
	# destination .env remains authoritative when auto-deploy was disabled.
	ROOT="${INSTALL_DIR}"
	preflight_local_platform_gateway_agent_conflict
	if online_console_enabled; then
		concise_online=1
		online_console_section "[3/4] Starting HyperFileLens"
		online_console_line
		online_console_line "  [....] Preparing configuration and runtime assets"
	fi
	if [[ "${HFL_ONLINE_CHILD:-0}" != "1" ]]; then
		print_section "Target"
		print_value "Version" "${version}"
		print_value "Edition" "$(display_edition_from_dir "${source_root}")"
		print_value "Package" "${source_root}"
		print_value "Install path" "${INSTALL_DIR}"
		print_value "Platform" "$(uname -s | tr '[:upper:]' '[:lower:]')/$(uname -m)"
		case "${sourcelens_mode}" in
		0) print_value "Insight" "skipped by command option" ;;
		1) print_value "Insight" "bundled installation requested" ;;
		*) print_value "Insight" "selected by runtime configuration" ;;
		esac
		print_value "Data Gateway" "auto-deploy when enabled"
		print_value "Log file" "${LOG_FILE}"
	fi

	print_section "[1/8] Staging and validating release package"
	init_install_root
	if [[ -f "${INSTALL_IN_PROGRESS_MARKER}" ]]; then
		had_install_in_progress=1
	fi
	mark_install_in_progress
	preflight_package_layout
	validate_publish_artifacts "${ROOT}"
	if package_has_sourcelens; then
		preflight_sourcelens_bundle "${ROOT}"
	fi
	ok "Release package structure, manifest, and publish artifacts are valid"

	if [[ "${HFL_INSTALL_RECOVERY:-0}" != "1" ]] \
		&& [[ "${had_install_in_progress}" -eq 0 ]] \
		&& [[ -f "${ROOT}/.env" ]] && stack_containers_present; then
		safe_rm_file "${INSTALL_IN_PROGRESS_MARKER}"
		log "app containers already running under ${ROOT}; skipping duplicate install"
		log "To upgrade run: sudo ${ROOT}/install.sh upgrade --from <package.tar.gz>"
		print_console_access_summary "Existing installation"
		return 0
	fi

	print_section "[2/8] Checking host environment"
	preflight_install_capacity
	ensure_host_docker "${ROOT}"
	log "Docker runtime: engine $(docker_engine_version), Compose $(docker_compose_version)"
	ok "Host environment and Docker runtime are ready"

	print_section "[3/8] Preparing installation"
	require_docker
	ensure_bridge_network
	ensure_env_file
	apply_runtime_configuration
	ensure_tls_certs
	ensure_data_dirs
	sync_bundled_language_packs
	sync_runtime_media
	ok "Configuration, TLS, runtime directories, and published media are ready"

	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_section "[4/8] Verifying prepared container images"
	else
		print_section "[4/8] Loading container images"
	fi
	load_images_from_manifest "$([[ "${sourcelens_mode}" -eq 0 ]] && echo 1 || echo 0)"
	if [[ "${HFL_ONLINE_CHILD:-0}" != "1" ]]; then
		ok "Required container images are available"
	fi
	if [[ "${concise_online}" -eq 1 ]]; then
		online_console_line "  [ OK ] Configuration and runtime assets are ready"
		online_console_line
		online_console_line "  [....] Starting HyperFileLens and Insight services"
	fi

	print_section "[5/8] Installing insight services"
	if should_install_sourcelens "${sourcelens_mode}"; then
		install_bundled_sourcelens
		if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
			ok "Insight services are ready"
		else
			ok "Insight services are installed"
		fi
	else
		skip "Bundled insight service installation was not requested"
	fi

	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
		configure_lens_bridge_env
		verify_sl_queue_config
	fi
	configure_sl_queue_monitor

	print_section "[6/8] Installing and starting HyperFileLens"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_section "Runtime policy"
	fi
	log "Log rotation: built into nginx container (hourly; daily or 500M; keep 30)"
	start_hfl_stack "$([[ "${HFL_ONLINE_CHILD:-0}" == "1" ]] && echo 1 || echo 0)" \
		|| die "HyperFileLens active color failed to start"
	wait_for_hfl_health || die "HyperFileLens failed its post-install health gate"
	ok "HyperFileLens data, application, worker, scheduler, and web services are healthy"
	if [[ "${sourcelens_mode}" -eq 0 ]]; then
		skip "Bundled SourceLens health gate skipped by --hfl-only"
	else
		wait_for_sourcelens_health || die "bundled SourceLens failed its post-install health gate"
		if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
			record_sourcelens_installed_bundle "${ROOT}/sourcelens" \
				|| die "could not record the installed SourceLens bundle identity"
		fi
	fi
	if [[ "${concise_online}" -eq 1 ]]; then
		online_console_line "  [ OK ] Application services are ready"
		online_console_line
		online_console_line "  [....] Preparing the local Platform Data Gateway"
	fi
	print_section "[7/8] Preparing platform services"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_section "Identity and email"
	fi
	sync_optional_identity_settings
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_section "Multimodal model"
	fi
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_section "Platform Data Gateway"
	fi
	ensure_local_platform_gateway
	prune_agent_release_media
	ok "Platform configuration and managed services are ready"
	if [[ "${concise_online}" -eq 1 ]]; then
		if local_platform_gateway_agent_is_managed \
			&& [[ "${LOCAL_PLATFORM_GATEWAY_VERIFIED}" -eq 1 ]]; then
			online_console_line "  [ OK ] Platform Data Gateway is online"
		else
			online_console_line "  [ OK ] Platform services are ready"
		fi
		online_console_section "[4/4] Verifying installation"
	fi

	print_section "[8/8] Verifying installation"
	if [[ "${HFL_ONLINE_CHILD:-0}" == "1" ]]; then
		print_online_installation_verification "${sourcelens_mode}"
	else
		compose_all_profiles ps
	fi
	mark_install_complete "${version}" \
		|| die "could not record the completed installation state"
	if [[ "${concise_online}" -eq 1 ]]; then
		online_console_line
		online_console_line "  HyperFileLens       Ready"
		online_console_line "  Platform Ops        Ready"
		if [[ "${sourcelens_mode}" -ne 0 \
			&& "$(configured_sourcelens_mode)" == "bundled" ]] \
			&& sourcelens_installed; then
			online_console_line "  Insight services    Ready"
		fi
		if local_platform_gateway_agent_is_managed \
			&& [[ "${LOCAL_PLATFORM_GATEWAY_VERIFIED}" -eq 1 ]]; then
			online_console_line "  Platform Gateway    Online"
		fi
		online_console_line
		online_console_line "  [ OK ] Installation verification passed"
		summary_output="$(print_online_community_summary)"
		online_console_block <<<"${summary_output}"
	else
		print_result "Installation completed successfully"
		print_console_access_summary
	fi
}

cmd_platform_gateway() {
	local action=${1:-} timeout_seconds=180 required=0
	[[ -n "${action}" ]] || die "usage: install.sh platform-gateway {ensure|verify}" 2
	shift
	init_install_root
	require_docker
	[[ -f "${ROOT}/.env" ]] || die "missing .env; run install first"
	case "${action}" in
	ensure)
		[[ $# -eq 0 ]] || die "usage: install.sh platform-gateway ensure" 2
		wait_for_hfl_health || die "HyperFileLens failed its platform Gateway health gate"
		wait_for_sourcelens_health || die "bundled SourceLens failed its platform Gateway health gate"
		ensure_local_platform_gateway
		;;
	verify)
		require_root_or_sudo
		while [[ $# -gt 0 ]]; do
			case "$1" in
			--timeout)
				shift
				timeout_seconds=${1:-}
				[[ -n "${timeout_seconds}" && "${timeout_seconds:0:1}" != "-" ]] \
					|| die "--timeout requires seconds" 2
				;;
			--required) required=1 ;;
			*) die "unknown platform-gateway verify option: $1" 2 ;;
			esac
			shift
		done
		if ! platform_gateway_auto_deploy_enabled; then
			if [[ "${required}" -eq 1 ]]; then
				die "local platform Gateway is required but auto-deploy is disabled"
			fi
			skip "Local platform Gateway auto-deploy is disabled"
			return 0
		fi
		if ! wait_for_local_platform_gateway_readiness "${timeout_seconds}"; then
			die "installer-managed local platform Gateway readiness failed: ${LOCAL_PLATFORM_GATEWAY_READINESS_REASON:-unknown reason}"
		fi
		;;
	*) die "usage: install.sh platform-gateway {ensure|verify}" 2 ;;
	esac
}

cmd_start() {
	init_install_root
	require_docker
	[[ -f "${ROOT}/.env" ]] || die "missing .env; run install first"
	ensure_bridge_network
	ensure_data_dirs
	sync_bundled_language_packs
	sync_runtime_media
	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
		step "Starting bundled SourceLens ..."
		sourcelens_compose_with_lifecycle_recovery \
			up -d --no-build --pull never --remove-orphans
	fi
	configure_sl_queue_monitor
	step "Starting services (docker compose up -d --no-build) ..."
	start_hfl_stack || die "HyperFileLens active color failed to start"
	wait_for_hfl_health || die "HyperFileLens failed its startup health gate"
	wait_for_sourcelens_health || die "bundled SourceLens failed its startup health gate"
	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
		verify_sl_queue_config
	fi
	sync_optional_identity_settings
	log "Services started"
	compose_all_profiles ps
}

cmd_stop() {
	init_install_root
	require_docker
	compose_in_root stop scheduler worker || true
	step "Stopping services (docker compose down) ..."
	compose_all_profiles down
	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
		stop_bundled_sourcelens
	fi
	log "Services stopped"
}

cmd_restart() {
	cmd_stop
	cmd_start
}

cmd_status() {
	printf '%s\n\n' "HyperFileLens Status"
	init_install_root
	if [[ ! -f "${ROOT}/.env" ]]; then
		warn "missing .env; install has not been run"
		return 0
	fi
	require_docker
	local version active_color host tenant_port admin_port
	local hfl_status="Degraded" insight_status="Not installed" gateway_status="Not installed"
	local container_id=""
	version="$(read_version)"
	host="$(resolve_console_host)"
	tenant_port="$(read_env_value HFL_TENANT_PORT)"
	[[ -n "${tenant_port}" ]] || tenant_port=11443
	admin_port="$(read_env_value HFL_ADMIN_PORT)"
	[[ -n "${admin_port}" ]] || admin_port=11444

	if active_color="$(read_active_color)" \
		&& service_group_ready_now compose_all_profiles \
			postgres redis worker scheduler "api-${active_color}" "web-${active_color}" nginx; then
		hfl_status="Healthy"
	fi
	if [[ "$(configured_sourcelens_mode)" == "external" ]]; then
		insight_status="External"
	elif sourcelens_installed; then
		insight_status="Degraded"
		if service_group_ready_now sourcelens_compose \
			api "$(sourcelens_web_service)" worker scheduler postgres redis nginx; then
			insight_status="Healthy"
		fi
	fi
	if local_platform_gateway_agent_is_managed; then
		gateway_status="Degraded"
		container_id="$(docker ps -q \
			--filter 'label=com.hyperfilelens.managed=true' \
			--filter 'label=com.hyperfilelens.component=gateway-lensnode' \
			--filter 'label=com.docker.compose.project=hyperfilelens-gateway' \
			--filter 'label=com.docker.compose.service=lensnode' 2>/dev/null | head -1)"
		if systemctl is-active --quiet hyperfilelens-agent.service \
			&& [[ -n "${container_id}" ]]; then
			gateway_status="Running"
		fi
	fi

	print_status_value "Version" "${version}"
	print_status_value "Edition" "$(display_edition_from_dir "${ROOT}")"
	print_status_value "Status" "${hfl_status}"
	print_status_value "Install path" "${ROOT}"
	if [[ -e "$(exclusive_migration_state_file)" || -L "$(exclusive_migration_state_file)" ]]; then
		print_spaced_section "Upgrade recovery"
		print_status_value "Migration" "Exclusive maintenance is incomplete"
		local recovery_target recovery_backup
		if recovery_target="$(read_exclusive_migration_state target_version)" \
			&& recovery_backup="$(read_exclusive_migration_state backup_dir)"; then
			print_status_value "Target" "${recovery_target}"
			print_status_value "Backup" "${recovery_backup}"
		else
			warn "Exclusive migration state is unsafe; inspect it before any service restart."
		fi
	fi

	print_spaced_section "Access"
	print_status_value "HyperFileLens" "https://${host}:${tenant_port}/"
	print_status_value "Platform Ops" "https://${host}:${admin_port}/"

	print_spaced_section "Services"
	print_status_value "Insight" "${insight_status}"
	print_status_value "Platform Gateway" "${gateway_status}"

	print_spaced_section "Management"
	print_status_value "Logs" "sudo docker compose -f ${ROOT}/docker-compose.yml logs -f"
	print_status_value "Restart" "sudo ${ROOT}/install.sh restart"
}

cmd_manage() {
	[[ $# -ge 1 ]] || die "manage requires a Django management command" 2
	init_existing_install_root
	require_docker
	[[ -f "${ROOT}/.env" ]] || die "missing .env; run install first"
	local color api_service
	if color="$(read_active_color)"; then
		api_service="api-${color}"
		compose_in_root --profile "${color}" exec -T "${api_service}" \
			python manage.py "$@"
		return
	fi
	# Compatibility for installations created before the blue/green topology.
	compose_in_root exec -T api python manage.py "$@"
}

init_language_pack_root() {
	local script_dir repository_root
	script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	repository_root="$(cd "${script_dir}/../.." 2>/dev/null && pwd || true)"

	if [[ -f "${script_dir}/docker-compose.yml" ]]; then
		ROOT="${script_dir}"
		LANG_PACK_COMPOSE_FILE="docker-compose.yml"
	elif [[ -n "${repository_root}" && -f "${repository_root}/docker-compose.yml" ]]; then
		ROOT="${repository_root}"
		LANG_PACK_COMPOSE_FILE="docker-compose.yml"
	elif [[ -f "${INSTALL_DIR}/docker-compose.yml" ]]; then
		ROOT="${INSTALL_DIR}"
		LANG_PACK_COMPOSE_FILE="docker-compose.yml"
	else
		die "cannot find a HyperFileLens root for language-pack management"
	fi
	acquire_installation_lock
}

read_language_pack_app_version() {
	python3 - "${ROOT}" <<'PY'
from __future__ import annotations

import json
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
version_path = root / "VERSION"
manifest_path = root / "MANIFEST.json"
pyproject_path = root / "pyproject.toml"

if version_path.is_file():
    print(version_path.read_text(encoding="utf-8").strip())
elif manifest_path.is_file():
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("channel") == "main":
        print(str(manifest["artifact_id"]).strip())
    else:
        print(str(manifest["version"]).strip())
elif pyproject_path.is_file():
    text = pyproject_path.read_text(encoding="utf-8")
    project_match = re.search(r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)", text)
    if project_match is None:
        raise SystemExit("pyproject.toml has no [project] table")
    version_match = re.search(
        r'(?m)^\s*version\s*=\s*["\']([^"\']+)["\']\s*$',
        project_match.group(1),
    )
    if version_match is None:
        raise SystemExit("pyproject.toml [project] has no static version")
    print(version_match.group(1).strip())
else:
    raise SystemExit("cannot determine the HyperFileLens application version")
PY
}

update_language_pack_state() {
	local action=$1 pack_id=${2:-} language_base=${3:-$(language_pack_data_root)}
	python3 - "${language_base}/.state.json" "${action}" "${pack_id}" <<'PY'
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import tempfile


def invalid(message: str) -> None:
    print(f"invalid language-pack state: {message}", file=sys.stderr)
    raise SystemExit(2)

state_path = pathlib.Path(sys.argv[1])
action = sys.argv[2]
pack_id = sys.argv[3]
if pack_id and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", pack_id) is None:
    raise SystemExit(f"invalid language-pack id: {pack_id}")
if action in {"is-disabled", "disable", "enable"} and not pack_id:
    invalid(f"action {action!r} requires a package id")

try:
    state = json.loads(state_path.read_text(encoding="utf-8"))
except FileNotFoundError:
    state = {}
except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
    invalid(str(exc))

if not isinstance(state, dict):
    invalid("top-level value must be an object")
schema = state.get("schema")
if schema is not None and schema not in {1, 2}:
    invalid("schema must be 1 or 2")
disabled = state.get("disabled_packs", [])
legacy_disabled = state.get("disabled_bundled", [])
for field, value in (
    ("disabled_packs", disabled),
    ("disabled_bundled", legacy_disabled),
):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        invalid(f"{field} must be an array of package ids")
disabled_set = {*disabled, *legacy_disabled}
if any(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", item) is None for item in disabled_set):
    invalid("disabled package ids must use lowercase language-pack id syntax")

if action == "is-disabled":
    raise SystemExit(0 if pack_id in disabled_set else 1)
if action == "disable":
    disabled_set.add(pack_id)
elif action == "enable":
    disabled_set.discard(pack_id)
elif action != "initialize":
    invalid(f"unknown action: {action}")

payload = {
    "schema": 2,
    "disabled_packs": sorted(disabled_set),
}
state_path.parent.mkdir(parents=True, exist_ok=True)
with tempfile.NamedTemporaryFile(
    mode="w",
    encoding="utf-8",
    dir=state_path.parent,
    prefix=".state-",
    suffix=".json",
    delete=False,
) as stream:
    json.dump(payload, stream, ensure_ascii=True, indent=2)
    stream.write("\n")
    stream.flush()
    os.fsync(stream.fileno())
    temporary_path = pathlib.Path(stream.name)
temporary_path.chmod(0o644)
os.replace(temporary_path, state_path)
directory_fd = os.open(state_path.parent, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)
PY
}

validate_and_extract_language_pack() {
	local archive=$1 destination=$2 app_version=$3
	python3 - "${archive}" "${destination}" "${app_version}" <<'PY'
from __future__ import annotations

import inspect
import json
import pathlib
import re
import sys
import tarfile
from typing import Any

archive = pathlib.Path(sys.argv[1]).resolve()
destination = pathlib.Path(sys.argv[2]).resolve()
app_version = sys.argv[3]
pack_id_pattern = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
language_code_pattern = re.compile(
    r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$",
    re.IGNORECASE,
)
semver_pattern = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
main_version_pattern = re.compile(r"^main-[0-9a-f]{7}$")


def fail(message: str) -> None:
    """Stop validation with a concise package error."""
    raise SystemExit(f"invalid language pack: {message}")


def required_string(manifest: dict[str, Any], field: str) -> str:
    """Read a required, non-empty manifest string."""
    value = manifest.get(field)
    if not isinstance(value, str) or not value.strip():
        fail(f"{field!r} must be a non-empty string")
    return value.strip()


def parse_version(value: str) -> tuple[int, int, int]:
    """Parse the supported semantic-version core."""
    match = semver_pattern.fullmatch(value)
    if match is None:
        fail(f"unsupported semantic version {value!r}")
    return tuple(int(part) for part in match.groups())


def check_compatibility(specifier: str, current_version: str) -> None:
    """Check a comma-separated set of simple semantic-version constraints."""
    if specifier == f"=={current_version}":
        return
    current = parse_version(current_version)
    operators = {
        ">=": lambda left, right: left >= right,
        "<=": lambda left, right: left <= right,
        ">": lambda left, right: left > right,
        "<": lambda left, right: left < right,
        "==": lambda left, right: left == right,
    }
    clauses = [clause.strip() for clause in specifier.split(",") if clause.strip()]
    if not clauses:
        fail("'compatible_app' must contain at least one version constraint")
    for clause in clauses:
        match = re.fullmatch(r"(>=|<=|==|>|<)\s*(.+)", clause)
        if match is None:
            fail(f"unsupported compatible_app constraint {clause!r}")
        operator, expected_text = match.groups()
        expected = parse_version(expected_text)
        if not operators[operator](current, expected):
            fail(
                f"application {current_version} does not satisfy "
                f"compatible_app {specifier!r}"
            )


def django_locale_name(language_code: str) -> str:
    """Convert a Django language code to its gettext locale directory name."""
    language, separator, territory = language_code.lower().partition("-")
    if not separator:
        return language
    normalized_territory = territory.title() if len(territory) > 2 else territory.upper()
    return f"{language}_{normalized_territory}"


if not archive.is_file():
    fail(f"archive not found: {archive}")
destination.mkdir(parents=True, exist_ok=True)

with tarfile.open(archive, mode="r:*") as package:
    members = package.getmembers()
    if not members:
        fail("archive is empty")
    if len(members) > 10_000:
        fail("archive contains too many entries")
    total_size = 0
    for member in members:
        member_path = pathlib.PurePosixPath(member.name)
        if member_path.is_absolute() or ".." in member_path.parts:
            fail(f"unsafe archive path: {member.name!r}")
        if member.issym() or member.islnk() or member.isdev() or member.isfifo():
            fail(f"unsupported archive entry: {member.name!r}")
        total_size += member.size
    if total_size > 100 * 1024 * 1024:
        fail("archive expands beyond the 100 MiB limit")
    extract_options = (
        {"filter": "data"}
        if "filter" in inspect.signature(package.extract).parameters
        else {}
    )
    for member in members:
        package.extract(member, destination, **extract_options)

manifest_candidates = sorted(destination.glob("manifest.json"))
manifest_candidates.extend(sorted(destination.glob("*/manifest.json")))
if len(manifest_candidates) != 1:
    fail("archive must contain exactly one manifest.json at its root or first level")

manifest_path = manifest_candidates[0]
pack_root = manifest_path.parent.resolve()
if destination not in pack_root.parents and pack_root != destination:
    fail("manifest escaped the extraction directory")

try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    fail(f"cannot read manifest.json: {exc}")
if not isinstance(manifest, dict):
    fail("manifest.json must contain an object")
manifest_schema = manifest.get("schema")
if manifest_schema not in {1, 2}:
    fail("'schema' must be 1 or 2")

pack_id = required_string(manifest, "id")
if pack_id_pattern.fullmatch(pack_id) is None:
    fail("'id' must use lowercase letters, digits, and hyphens")
required_string(manifest, "display_name")
pack_version = required_string(manifest, "version")
if main_version_pattern.fullmatch(pack_version) is None:
    parse_version(pack_version)
compatible_app = required_string(manifest, "compatible_app")
frontend_code = required_string(manifest, "frontend_code")
backend_code = required_string(manifest, "backend_code")
if language_code_pattern.fullmatch(frontend_code) is None:
    fail("'frontend_code' is invalid")
if language_code_pattern.fullmatch(backend_code) is None:
    fail("'backend_code' is invalid")
if frontend_code != frontend_code.lower() or backend_code != backend_code.lower():
    fail("'frontend_code' and 'backend_code' must use lowercase language codes")
if frontend_code == "en" or backend_code == "en":
    fail("optional packs cannot replace the built-in English locale")

aliases = manifest.get("aliases", [])
if not isinstance(aliases, list) or not all(
    isinstance(alias, str)
    and alias == alias.lower()
    and language_code_pattern.fullmatch(alias)
    for alias in aliases
):
    fail("'aliases' must be an array of valid language codes")
if "en" in aliases:
    fail("optional packs cannot claim the built-in English locale as an alias")
if len(set(aliases)) != len(aliases):
    fail("'aliases' must not contain duplicates")

element_plus_locale = manifest.get("element_plus_locale")
if element_plus_locale is not None and (
    not isinstance(element_plus_locale, str)
    or re.fullmatch(r"[A-Za-z0-9_-]+", element_plus_locale) is None
):
    fail("'element_plus_locale' is invalid")

component_locale = manifest.get("component_locale")
if component_locale is not None and (
    not isinstance(component_locale, str)
    or re.fullmatch(r"[A-Za-z0-9_-]+", component_locale) is None
):
    fail("'component_locale' is invalid")
if manifest_schema == 2 and component_locale is None:
    fail("'component_locale' is required for schema 2")

frontend_messages = pack_root / "frontend" / "messages.json"
component_messages = pack_root / "frontend" / "element-plus.json"
backend_messages = (
    pack_root
    / "backend"
    / "locale"
    / django_locale_name(backend_code)
    / "LC_MESSAGES"
    / "django.mo"
)
if not frontend_messages.is_file():
    fail("frontend/messages.json is required")
try:
    message_catalog = json.loads(frontend_messages.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    fail(f"cannot read frontend/messages.json: {exc}")
if not isinstance(message_catalog, dict):
    fail("frontend/messages.json must contain an object")
if manifest_schema == 2:
    if not component_messages.is_file():
        fail("frontend/element-plus.json is required for schema 2")
    try:
        component_catalog = json.loads(component_messages.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read frontend/element-plus.json: {exc}")
    if not isinstance(component_catalog, dict):
        fail("frontend/element-plus.json must contain an object")
if not backend_messages.is_file() or backend_messages.stat().st_size == 0:
    fail(f"compiled backend catalog is required: {backend_messages.relative_to(pack_root)}")

allowed_files = {
    pathlib.Path("manifest.json"),
    pathlib.Path("frontend/messages.json"),
    backend_messages.relative_to(pack_root),
}
if manifest_schema == 2:
    allowed_files.add(pathlib.Path("frontend/element-plus.json"))
installed_files = {
    path.relative_to(pack_root) for path in pack_root.rglob("*") if path.is_file()
}
unexpected_files = sorted(installed_files - allowed_files)
if unexpected_files:
    fail(
        "unsupported files in runtime package: "
        + ", ".join(str(path) for path in unexpected_files)
    )

if manifest_schema == 2 and (
    pack_version != app_version or compatible_app != f"=={app_version}"
):
    fail(
        "schema 2 requires 'version' and 'compatible_app' to exactly match "
        f"application {app_version}"
    )
check_compatibility(compatible_app, app_version)
print(pack_id)
print(pack_root)
PY
}

validate_language_pack_collection() {
	local language_root=$1 candidate_root=$2 candidate_id=$3
	python3 - "${language_root}" "${candidate_root}" "${candidate_id}" <<'PY'
from __future__ import annotations

import json
import pathlib
import re
import sys
from typing import Any

language_root = pathlib.Path(sys.argv[1]).resolve()
candidate_root = pathlib.Path(sys.argv[2]).resolve()
candidate_id = sys.argv[3]
pack_id_pattern = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
language_code_pattern = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")


def fail(message: str) -> None:
    raise SystemExit(f"invalid language-pack collection: {message}")


def required_string(manifest: dict[str, Any], field: str, pack_id: str) -> str:
    value = manifest.get(field)
    if not isinstance(value, str) or not value.strip():
        fail(f"pack {pack_id!r} field {field!r} must be a non-empty string")
    return value.strip()


def read_identity(pack_root: pathlib.Path, expected_id: str) -> tuple[str, str, list[str]]:
    manifest_path = pack_root / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"cannot read {manifest_path}: {exc}")
    if not isinstance(manifest, dict):
        fail(f"{manifest_path} must contain an object")
    pack_id = required_string(manifest, "id", expected_id)
    if pack_id != expected_id or pack_id_pattern.fullmatch(pack_id) is None:
        fail(f"pack id {pack_id!r} does not match directory {expected_id!r}")
    frontend_code = required_string(manifest, "frontend_code", pack_id)
    backend_code = required_string(manifest, "backend_code", pack_id)
    for field, code in (("frontend_code", frontend_code), ("backend_code", backend_code)):
        if code != code.lower() or language_code_pattern.fullmatch(code) is None:
            fail(f"pack {pack_id!r} has invalid {field} {code!r}")
    if frontend_code == "en" or backend_code == "en":
        fail(f"pack {pack_id!r} cannot replace the built-in English locale")
    aliases = manifest.get("aliases", [])
    if not isinstance(aliases, list) or not all(
        isinstance(alias, str)
        and alias == alias.lower()
        and language_code_pattern.fullmatch(alias)
        for alias in aliases
    ):
        fail(f"pack {pack_id!r} has invalid aliases")
    if "en" in aliases:
        fail(f"pack {pack_id!r} cannot claim the built-in English locale as an alias")
    return frontend_code, backend_code, aliases


pack_roots: list[tuple[str, pathlib.Path]] = []
if language_root.is_dir():
    for path in sorted(language_root.iterdir()):
        if not path.is_dir() or path.name.startswith(".") or path.name == candidate_id:
            continue
        pack_roots.append((path.name, path))
pack_roots.append((candidate_id, candidate_root))

frontend_owners: dict[str, str] = {}
backend_owners: dict[str, str] = {}
language_owners: dict[str, tuple[str, str]] = {}
for pack_id, pack_root in pack_roots:
    frontend_code, backend_code, aliases = read_identity(pack_root, pack_id)
    previous = frontend_owners.get(frontend_code)
    if previous is not None:
        fail(
            f"packs {previous!r} and {pack_id!r} share frontend code "
            f"{frontend_code!r}"
        )
    frontend_owners[frontend_code] = pack_id
    previous = backend_owners.get(backend_code)
    if previous is not None:
        fail(
            f"packs {previous!r} and {pack_id!r} share backend code "
            f"{backend_code!r}"
        )
    backend_owners[backend_code] = pack_id
    for language_code in {frontend_code, backend_code, *aliases}:
        previous_identity = language_owners.get(language_code)
        if previous_identity is not None and previous_identity[1] != backend_code:
            fail(
                f"language code {language_code!r} maps to both "
                f"{previous_identity[0]!r} and {pack_id!r}"
            )
        language_owners[language_code] = (pack_id, backend_code)
PY
}

refresh_language_pack_index() {
	local language_root=$1
	python3 - "${language_root}" <<'PY'
from __future__ import annotations

import json
import os
import pathlib
import tempfile
import sys
from typing import Any

root = pathlib.Path(sys.argv[1])
packs: list[dict[str, Any]] = []
for pack_dir in sorted(root.iterdir()):
    if not pack_dir.is_dir() or pack_dir.name.startswith("."):
        continue
    manifest_path = pack_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = {
        "schema": manifest["schema"],
        "id": manifest["id"],
        "display_name": manifest["display_name"],
        "version": manifest["version"],
        "frontend_code": manifest["frontend_code"],
        "backend_code": manifest["backend_code"],
    }
    if manifest.get("component_locale"):
        entry["component_locale"] = manifest["component_locale"]
    if manifest.get("element_plus_locale"):
        entry["element_plus_locale"] = manifest["element_plus_locale"]
    if manifest.get("aliases"):
        entry["aliases"] = manifest["aliases"]
    packs.append(entry)

payload = {"schema": 1, "app_version": root.name, "packs": packs}
payload_text = json.dumps(payload, ensure_ascii=True, indent=2) + "\n"
index_path = root / "installed.json"
try:
    if index_path.read_text(encoding="utf-8") == payload_text:
        index_path.chmod(0o644)
        raise SystemExit(0)
except (FileNotFoundError, OSError, UnicodeDecodeError):
    pass

with tempfile.NamedTemporaryFile(
    mode="w",
    encoding="utf-8",
    dir=root,
    prefix=".installed-",
    suffix=".json",
    delete=False,
) as index_file:
    index_file.write(payload_text)
    index_file.flush()
    os.fsync(index_file.fileno())
    temporary_path = pathlib.Path(index_file.name)
temporary_path.chmod(0o644)
os.replace(temporary_path, index_path)
PY
}

restart_language_pack_services() {
	assert_no_exclusive_migration_in_progress
	if [[ ! -f "${ROOT}/.env" ]] || ! command -v docker >/dev/null 2>&1 \
		|| ! docker info >/dev/null 2>&1; then
		warn "language pack updated; restart HyperFileLens services before using it"
		return 0
	fi
	require_docker
	step "Restarting services to load language-pack changes ..."
	local api_service color
	if color="$(read_active_color)"; then
		api_service="api-${color}"
		drain_api_color "${color}"
	else
		api_service="api"
	fi
	if ! (
		cd "${ROOT}"
		"${COMPOSE[@]}" --env-file "${ROOT}/.env" \
			-f "${ROOT}/${LANG_PACK_COMPOSE_FILE}" \
			restart "${api_service}" worker scheduler nginx
	); then
		warn "language pack updated, but automatic service restart failed"
	fi
}

recover_language_pack_activation() {
	local language_root=$1 pack_id=$2 target candidate
	local -a backups=() incoming=()
	target="${language_root}/${pack_id}"
	mapfile -t backups < <(
		find "${language_root}" -mindepth 1 -maxdepth 1 -type d \
			-name ".backup-${pack_id}-*" -print | sort
	)
	mapfile -t incoming < <(
		find "${language_root}" -mindepth 1 -maxdepth 1 -type d \
			-name ".incoming-${pack_id}-*" -print | sort
	)
	if [[ ! -e "${target}" && "${#backups[@]}" -gt 0 ]]; then
		candidate="${backups[0]}"
		safe_assert_path_under_dir "${candidate}" "${language_root}" "language-pack backup"
		mv "${candidate}" "${target}"
		backups=("${backups[@]:1}")
		log "Recovered interrupted language-pack activation for ${pack_id}"
	fi
	for candidate in "${backups[@]}" "${incoming[@]}"; do
		[[ -n "${candidate}" && -e "${candidate}" ]] || continue
		safe_assert_path_under_dir "${candidate}" "${language_root}" "language-pack staging path"
		safe_rm_dir "${candidate}"
	done
}

recover_interrupted_language_pack_activations() {
	local language_root=$1 residue name pack_id
	local -A pack_ids=()
	local -a residues=()
	mapfile -t residues < <(
		find "${language_root}" -mindepth 1 -maxdepth 1 \
			\( -name '.backup-*' -o -name '.incoming-*' \) -print | sort
	)
	for residue in "${residues[@]}"; do
		name="$(basename "${residue}")"
		if [[ -d "${residue}" && ! -L "${residue}" \
			&& "${name}" =~ ^\.(backup|incoming)-([a-z0-9]+(-[a-z0-9]+)*)-[0-9]+$ ]]; then
			pack_ids["${BASH_REMATCH[2]}"]=1
		else
			die "invalid interrupted language-pack activation path: ${residue}"
		fi
	done
	for pack_id in "${!pack_ids[@]}"; do
		recover_language_pack_activation "${language_root}" "${pack_id}"
	done
}

normalize_language_pack_runtime_permissions() {
	local pack_root=$1
	[[ -d "${pack_root}" && ! -L "${pack_root}" ]] || return 1
	# Language packs are immutable runtime catalogs mounted read-only into the
	# API and Nginx containers. Do not inherit the invoking user's umask: Nginx
	# workers must be able to traverse directories and read every catalog.
	find "${pack_root}" -type d -exec chmod 0755 {} + || return 1
	find "${pack_root}" -type f -exec chmod 0644 {} + || return 1
}

activate_language_pack_archive() {
	local archive=$1 app_version=$2 language_root=${3:-$(language_pack_version_root "$2")}
	local temp_dir validation_output pack_id pack_source incoming target backup
	local -a validation_result=()
	archive="$(realpath "${archive}")"
	[[ -f "${archive}" ]] || die "language-pack archive not found: ${archive}"
	mkdir -p "${language_root}"
	temp_dir="$(mktemp -d "${language_root}/.extract-XXXXXX")"
	if ! validation_output="$(
		validate_and_extract_language_pack "${archive}" "${temp_dir}" "${app_version}"
	)"; then
		safe_rm_dir "${temp_dir}"
		die "language-pack validation failed"
	fi
	mapfile -t validation_result <<< "${validation_output}"
	[[ "${#validation_result[@]}" -eq 2 ]] \
		|| die "language-pack validator returned an unexpected result"
	pack_id="${validation_result[0]}"
	pack_source="${validation_result[1]}"
	recover_language_pack_activation "${language_root}" "${pack_id}"
	if ! validate_language_pack_collection \
		"${language_root}" "${pack_source}" "${pack_id}"; then
		safe_rm_dir "${temp_dir}"
		die "language pack conflicts with the installed language collection"
	fi
	incoming="${language_root}/.incoming-${pack_id}-$$"
	target="${language_root}/${pack_id}"
	backup="${language_root}/.backup-${pack_id}-$$"

	safe_rm_dir "${incoming}"
	if ! mkdir -p "${incoming}" || ! cp -a "${pack_source}/." "${incoming}/"; then
		safe_rm_dir "${incoming}"
		safe_rm_dir "${temp_dir}"
		die "failed to stage language pack ${pack_id}"
	fi
	if ! normalize_language_pack_runtime_permissions "${incoming}"; then
		safe_rm_dir "${incoming}"
		safe_rm_dir "${temp_dir}"
		die "failed to normalize runtime permissions for language pack ${pack_id}"
	fi
	if [[ -e "${target}" ]]; then
		mv "${target}" "${backup}"
	fi
	if ! mv "${incoming}" "${target}"; then
		[[ -e "${backup}" ]] && mv "${backup}" "${target}"
		safe_rm_dir "${temp_dir}"
		die "failed to activate language pack ${pack_id}"
	fi
	safe_rm_dir "${backup}"
	safe_rm_dir "${temp_dir}"
	ACTIVATED_LANGUAGE_PACK_ID="${pack_id}"
}

migrate_legacy_flat_language_packs() {
	local app_version=$1 language_base=$2 language_root=$3
	local marker="${language_root}/.legacy-flat-layout-reviewed"
	local legacy_dir pack_id archive target state_status
	local -a legacy_dirs=()
	[[ -f "${marker}" ]] && return 0
	mapfile -t legacy_dirs < <(
		find "${language_base}" -mindepth 1 -maxdepth 1 -type d \
			! -name 'versions' ! -name '.*' -print | sort
	)
	for legacy_dir in "${legacy_dirs[@]}"; do
		pack_id="$(basename "${legacy_dir}")"
		if [[ ! "${pack_id}" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ \
			|| ! -f "${legacy_dir}/manifest.json" ]]; then
			warn "Ignoring unrecognized legacy language-pack directory ${legacy_dir}"
			continue
		fi
		state_status=0
		update_language_pack_state is-disabled "${pack_id}" "${language_base}" \
			|| state_status=$?
		if ((state_status == 0)); then
			log "Legacy language pack ${pack_id} remains disabled"
			continue
		fi
		((state_status == 1)) \
			|| die "cannot migrate language packs while language-pack state is invalid"
		target="${language_root}/${pack_id}"
		[[ ! -d "${target}" ]] || continue
		archive="$(mktemp "${language_root}/.legacy-${pack_id}-XXXXXX.tar.gz")"
		if ! tar -C "${legacy_dir}" -czf "${archive}" .; then
			safe_rm_file "${archive}"
			warn "Could not stage legacy language pack ${pack_id}; reinstall a version-matched package"
			continue
		fi
		if (
			activate_language_pack_archive \
				"${archive}" "${app_version}" "${language_root}"
		); then
			log "Migrated legacy language pack ${pack_id} to HyperFileLens ${app_version}"
		else
			warn "Legacy language pack ${pack_id} is not compatible with HyperFileLens ${app_version}; reinstall a version-matched package"
		fi
		safe_rm_file "${archive}"
	done
	refresh_language_pack_index "${language_root}"
	local temporary_marker="${marker}.tmp.$$"
	printf 'Legacy flat language-pack layout reviewed for HyperFileLens %s.\n' \
		"${app_version}" >"${temporary_marker}"
	chmod 0644 "${temporary_marker}"
	mv -f "${temporary_marker}" "${marker}"
}

recover_bundled_language_pack_collection() {
	local language_root=$1 language_base=$2
	python3 - "${language_root}" "${language_base}/.state.json" <<'PY'
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import sys

root = pathlib.Path(sys.argv[1]).resolve()
state_path = pathlib.Path(sys.argv[2])
pack_id_pattern = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
state = json.loads(state_path.read_text(encoding="utf-8"))
disabled_packs = set(state.get("disabled_packs", []))

# A process can be terminated between moving the installed package to the
# backup collection and promoting its staged replacement. Restore the previous
# known-good package first; the normal sync below will then replace it from the
# current Release archive.
backup_roots = sorted(
    path
    for path in root.glob(".collection-backup-*")
    if path.is_dir() and not path.is_symlink()
)
for backup_root in backup_roots:
    for backup in sorted(backup_root.iterdir()):
        if (
            not backup.is_dir()
            or backup.is_symlink()
            or pack_id_pattern.fullmatch(backup.name) is None
        ):
            raise SystemExit(
                f"invalid interrupted language-pack backup entry: {backup}"
            )
        target = root / backup.name
        if not target.exists() and backup.name not in disabled_packs:
            os.replace(backup, target)
            print(
                f"Recovered interrupted language-pack collection entry {backup.name}",
                file=sys.stderr,
            )

transaction_roots = sorted({*backup_roots, *root.glob(".collection-*")})
for path in transaction_roots:
    if not path.exists():
        continue
    if not path.is_dir() or path.is_symlink():
        raise SystemExit(f"invalid language-pack transaction path: {path}")
    shutil.rmtree(path)
PY
}

commit_bundled_language_pack_collection() {
	local language_root=$1 candidate_root=$2
	shift 2
	python3 - "${language_root}" "${candidate_root}" "$@" <<'PY'
from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile

language_root = pathlib.Path(sys.argv[1]).resolve()
candidate_root = pathlib.Path(sys.argv[2]).resolve()
pack_ids = sys.argv[3:]
backup_root = pathlib.Path(
    tempfile.mkdtemp(prefix=".collection-backup-", dir=language_root)
)
moved_candidates: list[str] = []
moved_backups: list[str] = []

try:
    for pack_id in pack_ids:
        target = language_root / pack_id
        candidate = candidate_root / pack_id
        backup = backup_root / pack_id
        if target.exists():
            os.replace(target, backup)
            moved_backups.append(pack_id)
        if candidate.exists():
            os.replace(candidate, target)
            moved_candidates.append(pack_id)
except BaseException as commit_error:
    try:
        for pack_id in reversed(moved_candidates):
            target = language_root / pack_id
            if target.exists():
                shutil.rmtree(target)
        for pack_id in reversed(moved_backups):
            backup = backup_root / pack_id
            if backup.exists():
                os.replace(backup, language_root / pack_id)
    except BaseException as rollback_error:
        raise RuntimeError(
            f"language-pack collection rollback failed; recovery data remains at {backup_root}"
        ) from rollback_error
    shutil.rmtree(backup_root, ignore_errors=True)
    raise commit_error
else:
    shutil.rmtree(backup_root)
PY
}

bundled_language_pack_archive() {
	local pack_id=$1 app_version=$2
	local archive="${ROOT}/payload/language-packs/hyperfilelens-lang-${pack_id}-${app_version}.tar.gz"
	[[ -f "${archive}" ]] || return 1
	printf '%s\n' "${archive}"
}

sync_bundled_language_packs() {
	local bundle_root="${HFL_BUNDLED_LANGUAGE_PACKS_DIR:-${ROOT}/payload/language-packs}"
	local language_base language_root candidate_root
	local app_version archive name pack_id source_dir activated_id state_status
	local -a archives=() pack_ids=()
	[[ -d "${bundle_root}" ]] || return 0
	app_version="$(read_language_pack_app_version)"
	language_base="$(language_pack_data_root)"
	language_root="$(language_pack_version_root "${app_version}")"
	update_language_pack_state initialize "" "${language_base}" \
		|| die "cannot synchronize language packs while language-pack state is invalid"
	mkdir -p "${language_root}"
	recover_bundled_language_pack_collection "${language_root}" "${language_base}"
	recover_interrupted_language_pack_activations "${language_root}"
	mapfile -t archives < <(find "${bundle_root}" -maxdepth 1 -type f \
		-name 'hyperfilelens-lang-*.tar.gz' -print | sort)
	((${#archives[@]} > 0)) || die "release contains no bundled language packs"
	candidate_root="$(mktemp -d "${language_root}/.collection-XXXXXX")"
	while IFS= read -r source_dir; do
		if ! cp -a "${source_dir}" "${candidate_root}/$(basename "${source_dir}")"; then
			safe_rm_dir "${candidate_root}"
			die "failed to stage the installed language-pack collection"
		fi
	done < <(
		find "${language_root}" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -print | sort
	)
	for archive in "${archives[@]}"; do
		name="$(basename "${archive}")"
		pack_id="${name#hyperfilelens-lang-}"
		pack_id="${pack_id%-${app_version}.tar.gz}"
		[[ "${name}" == "hyperfilelens-lang-${pack_id}-${app_version}.tar.gz" \
			&& "${pack_id}" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] \
			|| {
				safe_rm_dir "${candidate_root}"
				die "invalid bundled language-pack filename: ${name}"
			}
		pack_ids+=("${pack_id}")
		state_status=0
		update_language_pack_state is-disabled "${pack_id}" "${language_base}" \
			|| state_status=$?
		if ((state_status == 0)); then
			if [[ -d "${candidate_root}/${pack_id}" ]]; then
				safe_rm_dir "${candidate_root}/${pack_id}"
			fi
			log "Bundled language pack ${pack_id} remains disabled"
			continue
		fi
		if ((state_status != 1)); then
			safe_rm_dir "${candidate_root}"
			die "cannot synchronize language packs while language-pack state is invalid"
		fi
		if ! activated_id="$(
			activate_language_pack_archive "${archive}" "${app_version}" "${candidate_root}"
			printf '%s\n' "${ACTIVATED_LANGUAGE_PACK_ID}"
		)"; then
			safe_rm_dir "${candidate_root}"
			die "bundled language-pack collection validation failed"
		fi
		if [[ "${activated_id}" != "${pack_id}" ]]; then
			safe_rm_dir "${candidate_root}"
			die "bundled language-pack identity does not match its filename"
		fi
	done
	if ! commit_bundled_language_pack_collection \
		"${language_root}" "${candidate_root}" "${pack_ids[@]}"; then
		safe_rm_dir "${candidate_root}"
		die "failed to commit bundled language-pack collection"
	fi
	safe_rm_dir "${candidate_root}"
	refresh_language_pack_index "${language_root}"
	for pack_id in "${pack_ids[@]}"; do
		if [[ -d "${language_root}/${pack_id}" ]]; then
			log "Installed bundled language pack ${pack_id} for HyperFileLens ${app_version}"
		fi
	done
}

cmd_language_pack_install() {
	local archive="" requested_id="" language_base language_root app_version pack_id
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--file)
			shift
			archive="${1:-}"
			[[ -n "${archive}" ]] || die "--file requires a package path"
			;;
		--id)
			shift
			requested_id="${1:-}"
			[[ "${requested_id}" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] \
				|| die "--id requires a valid language-pack id"
			;;
		*) die "unknown lang-pack install option: $1" 2 ;;
		esac
		shift
	done
	[[ -z "${archive}" || -z "${requested_id}" ]] \
		|| die "lang-pack install accepts either --id or --file, not both"
	[[ -n "${archive}" || -n "${requested_id}" ]] \
		|| die "lang-pack install requires --id <pack-id> or --file <package.tar.gz>"

	init_language_pack_root
	app_version="$(read_language_pack_app_version)"
	language_base="$(language_pack_data_root)"
	language_root="$(language_pack_version_root "${app_version}")"
	update_language_pack_state initialize "" "${language_base}" \
		|| die "cannot install a language pack while language-pack state is invalid"
	mkdir -p "${language_root}"
	recover_bundled_language_pack_collection "${language_root}" "${language_base}"
	recover_interrupted_language_pack_activations "${language_root}"
	if [[ -n "${requested_id}" ]]; then
		archive="$(bundled_language_pack_archive "${requested_id}" "${app_version}")" \
			|| die "language pack is not bundled with this release: ${requested_id}"
	fi
	activate_language_pack_archive "${archive}" "${app_version}" "${language_root}"
	pack_id="${ACTIVATED_LANGUAGE_PACK_ID}"
	update_language_pack_state enable "${pack_id}" "${language_base}"
	refresh_language_pack_index "${language_root}"
	log "Installed language pack ${pack_id} for HyperFileLens ${app_version}"
	restart_language_pack_services
}

cmd_language_pack_list() {
	local language_base language_root app_version
	init_language_pack_root
	app_version="$(read_language_pack_app_version)"
	language_base="$(language_pack_data_root)"
	language_root="$(language_pack_version_root "${app_version}")"
	update_language_pack_state initialize "" "${language_base}" \
		|| die "cannot list language packs while language-pack state is invalid"
	mkdir -p "${language_root}"
	recover_bundled_language_pack_collection "${language_root}" "${language_base}"
	recover_interrupted_language_pack_activations "${language_root}"
	refresh_language_pack_index "${language_root}"
	python3 - "${language_root}/installed.json" <<'PY'
from __future__ import annotations

import json
import pathlib
import sys

index = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
packs = index.get("packs", [])
if not packs:
    print("No optional language packs installed.")
else:
    for pack in packs:
        print(
            f"{pack['id']}\t{pack['version']}\t{pack['display_name']}\t"
            f"frontend={pack['frontend_code']}\tbackend={pack['backend_code']}"
        )
PY
}

reset_removed_language_preferences() {
	local backend_code=$1
	if [[ ! -f "${ROOT}/.env" ]] || ! command -v docker >/dev/null 2>&1 \
		|| ! docker info >/dev/null 2>&1; then
		warn "user preferences for ${backend_code} will fall back to English when profiles are next updated"
		return 0
	fi
	local api_service color
	if color="$(read_active_color)"; then
		api_service="api-${color}"
	else
		api_service="api"
	fi
	if ! compose_in_root exec -T \
		-e "HFL_REMOVED_LANGUAGE=${backend_code}" "${api_service}" \
		python manage.py shell -c \
		'import os; from apps.iam.profile_models import Profile; Profile.objects.filter(language=os.environ["HFL_REMOVED_LANGUAGE"]).update(language="en")'; then
		warn "could not reset stored ${backend_code} user preferences; clients still fall back to English"
	fi
}

cmd_language_pack_remove() {
	local pack_id=${1:-} language_base language_root target backend_code app_version
	[[ $# -eq 1 ]] || die "usage: install.sh lang-pack uninstall <pack-id>"
	[[ "${pack_id}" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] \
		|| die "invalid language-pack id: ${pack_id}"
	init_language_pack_root
	app_version="$(read_language_pack_app_version)"
	language_base="$(language_pack_data_root)"
	language_root="$(language_pack_version_root "${app_version}")"
	update_language_pack_state initialize "" "${language_base}" \
		|| die "cannot uninstall a language pack while language-pack state is invalid"
	mkdir -p "${language_root}"
	recover_bundled_language_pack_collection "${language_root}" "${language_base}"
	recover_interrupted_language_pack_activations "${language_root}"
	target="${language_root}/${pack_id}"
	[[ -d "${target}" ]] || die "language pack is not installed: ${pack_id}"
	backend_code="$(python3 - "${target}/manifest.json" <<'PY'
import json
import pathlib
import sys

manifest = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(manifest["backend_code"])
PY
)"
	update_language_pack_state disable "${pack_id}" "${language_base}"
	reset_removed_language_preferences "${backend_code}"
	safe_assert_path_under_dir "${target}" "${language_root}" "language-pack path"
	safe_rm_dir "${target}"
	refresh_language_pack_index "${language_root}"
	log "Uninstalled language pack ${pack_id}"
	restart_language_pack_services
}

cmd_language_pack() {
	local action=${1:-}
	case "${action}" in
	install)
		shift
		cmd_language_pack_install "$@"
		;;
	list)
		shift
		[[ $# -eq 0 ]] || die "usage: install.sh lang-pack list"
		cmd_language_pack_list
		;;
	uninstall | remove)
		shift
		cmd_language_pack_remove "$@"
		;;
	*) die "usage: install.sh lang-pack {install (--id ID|--file PATH)|list|uninstall PACK_ID}" ;;
	esac
}

cmd_uninstall() {
	local purge_config=0 purge_data=0 purge_all=0 keep_data=0
	local with_sourcelens=0 purge_sourcelens_data=0 purge_media=0
	local option_count=0 full_runtime=0 application_files_removed=0 install_root_removed=0
	local session_log_removed=0
	local runtime_removed=0 sourcelens_present=0 bridge_network_removed=0
	local sourcelens_removed=0 sourcelens_data_present=0 sourcelens_data_removed=0
	local agent_media_present=0 agent_media_removed=0
	local local_agent_present=0 platform_gateway_managed=0 platform_gateway_removed=0
	while [[ $# -gt 0 ]]; do
		option_count=$((option_count + 1))
		case "$1" in
		--keep-data) keep_data=1 ;;
		--purge-config) purge_config=1 ;;
		--purge-data) purge_data=1 ;;
		--purge-all) purge_all=1 ;;
		--with-sourcelens) with_sourcelens=1 ;;
		--purge-sourcelens-data) purge_sourcelens_data=1 ;;
		--purge-media) purge_media=1 ;;
		*) die "unknown uninstall option: $1" 2 ;;
		esac
		shift
	done
	# A command without uninstall options now means complete removal. Existing
	# selective option combinations retain their historical scope so older
	# automation cannot unexpectedly delete more state after an upgrade.
	if [[ "${option_count}" -eq 0 ]]; then
		purge_all=1
	fi
	if [[ "${keep_data}" -eq 1 \
		&& ( "${purge_all}" -eq 1 || "${purge_config}" -eq 1 \
			|| "${purge_data}" -eq 1 || "${purge_sourcelens_data}" -eq 1 \
			|| "${purge_media}" -eq 1 ) ]]; then
		die "--keep-data cannot be combined with data purge options" 2
	fi
	if [[ "${purge_all}" -eq 1 ]]; then
		purge_config=1
		purge_data=1
		with_sourcelens=1
		purge_sourcelens_data=1
		full_runtime=1
	elif [[ "${keep_data}" -eq 1 ]]; then
		with_sourcelens=1
		full_runtime=1
	fi
	if [[ "${purge_sourcelens_data}" -eq 1 && "${with_sourcelens}" -eq 0 ]]; then
		die "--purge-sourcelens-data requires --with-sourcelens or --purge-all"
	fi

	init_install_root
	command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 \
		|| die "uninstall requires an available Docker daemon; no runtime state was removed"
	require_docker
	if sourcelens_installed || sourcelens_runtime_present; then
		sourcelens_present=1
	fi
	[[ -d "${ROOT}/data/sourcelens" ]] && sourcelens_data_present=1
	[[ -d "${ROOT}/data/media" ]] && agent_media_present=1
	if [[ "${purge_data}" -eq 1 \
		&& ( "${sourcelens_present}" -eq 1 || "${sourcelens_data_present}" -eq 1 ) \
		&& "${with_sourcelens}" -eq 0 ]]; then
		die "--purge-data includes bundled SourceLens data; add --with-sourcelens or use --purge-all"
	fi
	if [[ -e "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}" || -L "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}" \
		|| -e "${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/agent.env" \
		|| -L "${LOCAL_PLATFORM_AGENT_DATA_DIR}/config/agent.env" \
		|| -e "${LOCAL_PLATFORM_AGENT_LEGACY_DATA_DIR}/agent.env" ]]; then
		local_agent_present=1
	fi
	if local_platform_gateway_agent_is_managed; then
		platform_gateway_managed=1
	fi
	print_section "Removal plan"
	print_value "Containers" "remove"
	print_value "Docker images" "remove when not used by other containers"
	if [[ "${full_runtime}" -eq 1 ]]; then
		print_value "Shared network" "remove when installer-managed and unused"
	else
		print_value "Shared network" "retain"
	fi
	if [[ "${platform_gateway_managed}" -eq 1 ]]; then
		print_value "Platform Data Gateway" "$([[ "${full_runtime}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	elif [[ "${local_agent_present}" -eq 1 ]]; then
		print_value "Local Agent" "retain (not installer-managed)"
	else
		print_value "Platform Data Gateway" "not installed"
	fi
	if [[ "${sourcelens_present}" -eq 0 ]]; then
		print_value "Insight" "not installed"
	else
		print_value "Insight" "$([[ "${with_sourcelens}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	fi
	if [[ "${sourcelens_data_present}" -eq 0 ]]; then
		print_value "Insight data" "not present"
	else
		print_value "Insight data" "$([[ "${purge_data}" -eq 1 || ( "${purge_sourcelens_data}" -eq 1 && "${with_sourcelens}" -eq 1 ) ]] && printf 'remove' || printf 'retain')"
	fi
	print_value "Configuration" "$([[ "${purge_config}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	print_value "Business data" "$([[ "${purge_data}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	if [[ "${agent_media_present}" -eq 0 ]]; then
		print_value "Agent media" "not present"
	else
		print_value "Agent media" "$([[ "${purge_media}" -eq 1 || "${purge_data}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	fi
	print_value "Backup sets" "$([[ "${purge_all}" -eq 1 ]] && printf 'remove' || printf 'retain')"
	if [[ "${purge_all}" -eq 1 ]]; then
		print_value "Install path" "remove"
	elif [[ "${keep_data}" -eq 1 ]]; then
		print_value "Install path" "retain preserved state only"
	else
		print_value "Install path" "retain"
	fi
	if [[ "${purge_all}" -eq 1 && "${LOG_FILE}" == "${ROOT}/"* ]]; then
		print_value "Log file" "remove with installation path"
	else
		print_value "Log file" "${LOG_FILE}"
	fi

	if [[ "${full_runtime}" -eq 1 && "${platform_gateway_managed}" -eq 1 ]]; then
		uninstall_managed_local_platform_gateway
		platform_gateway_removed=1
	fi

	configure_sl_queue_monitor --remove
	if ! uninstall_hfl_runtime; then
		die "HyperFileLens runtime uninstall did not complete; application data was preserved"
	fi
	runtime_removed=1
	if [[ "${with_sourcelens}" -eq 1 ]]; then
		if ! uninstall_bundled_sourcelens 0; then
			die "SourceLens uninstall did not complete; HyperFileLens data was preserved"
		fi
		if [[ "${sourcelens_present}" -eq 1 ]]; then
			sourcelens_removed=1
		fi
	fi
	if [[ "${full_runtime}" -eq 1 ]]; then
		remove_managed_bridge_network
		bridge_network_removed="${MANAGED_BRIDGE_NETWORK_REMOVED}"
	fi
	remove_installation_images 1 "${with_sourcelens}" \
		|| die "Docker image cleanup could not be verified; configuration and data were preserved"
	if [[ "${purge_sourcelens_data}" -eq 1 && "${purge_data}" -eq 0 ]]; then
		purge_sourcelens_data_dir
		[[ "${sourcelens_data_present}" -eq 0 ]] || sourcelens_data_removed=1
	fi

	if [[ "${purge_media}" -eq 1 ]]; then
		step "Removing media publish artifacts ..."
		safe_rm_dir "${ROOT}/data/media/agent-releases"
		safe_rm_dir "${ROOT}/data/media/enroll-bootstrap"
		safe_rm_dir "${ROOT}/data/media/gateway-bootstrap"
		log "Removed agent-releases, enroll-bootstrap, and gateway-bootstrap"
		[[ "${agent_media_present}" -eq 0 ]] || agent_media_removed=1
	fi

	if [[ "${purge_data}" -eq 1 ]]; then
		step "Removing data/ ..."
		safe_assert_removable_data_dir "${ROOT}/data" "${ROOT}"
		safe_rm_dir "${ROOT}/data"
		log "Removed data/"
		[[ "${sourcelens_data_present}" -eq 0 ]] || sourcelens_data_removed=1
		[[ "${agent_media_present}" -eq 0 ]] || agent_media_removed=1
	fi

	if [[ "${purge_config}" -eq 1 ]]; then
		step "Removing .env ..."
		safe_assert_env_file "${ROOT}/.env" "${ROOT}"
		safe_rm_file "${ROOT}/.env"
		log "Removed .env"
	fi

	if [[ "${purge_all}" -eq 1 ]]; then
		[[ "${LOG_FILE}" != "${ROOT}/"* ]] || session_log_removed=1
		remove_complete_installation_root
		install_root_removed=1
	elif [[ "${keep_data}" -eq 1 ]]; then
		remove_installation_files_preserving_data
		application_files_removed=1
	fi

	if ((${#SESSION_WARNINGS[@]})); then
		print_result "Uninstall completed with warnings"
	else
		print_result "Uninstall completed successfully"
	fi
	if [[ "${runtime_removed}" -eq 1 || "${sourcelens_removed}" -eq 1 \
		|| "${sourcelens_data_removed}" -eq 1 || "${purge_data}" -eq 1 \
		|| "${purge_config}" -eq 1 || "${agent_media_removed}" -eq 1 \
		|| "${platform_gateway_removed}" -eq 1 || "${bridge_network_removed}" -eq 1 \
		|| "${application_files_removed}" -eq 1 || "${install_root_removed}" -eq 1 ]]; then
		print_section "Removed"
		[[ "${platform_gateway_removed}" -eq 0 ]] || print_value "Platform Data Gateway" "local Agent, AI engine, and data"
		[[ "${runtime_removed}" -eq 0 ]] || print_value "Runtime" "HyperFileLens containers and Compose networks"
		[[ "${bridge_network_removed}" -eq 0 ]] || print_value "Shared network" "${HFL_BRIDGE_NETWORK}"
		[[ "${sourcelens_removed}" -eq 0 ]] || print_value "Insight" "application containers"
		[[ "${INSTALLATION_IMAGES_REMOVED}" -eq 0 ]] \
			|| print_value "Docker images" "${INSTALLATION_IMAGES_REMOVED} installation image(s)"
		if [[ "${install_root_removed}" -eq 1 ]]; then
			print_value "Installation root" "${ROOT} (including configuration, data, backups, and logs)"
		else
			[[ "${sourcelens_data_removed}" -eq 0 || "${purge_data}" -eq 1 ]] || print_value "Insight data" "${ROOT}/data/sourcelens"
			[[ "${purge_data}" -eq 0 ]] || print_value "Business data" "${ROOT}/data (including Insight data and Agent media)"
			[[ "${purge_config}" -eq 0 ]] || print_value "Configuration" "${ROOT}/.env"
			[[ "${agent_media_removed}" -eq 0 || "${purge_data}" -eq 1 ]] || print_value "Agent media" "published Agent and Gateway artifacts"
			[[ "${application_files_removed}" -eq 0 ]] || print_value "Application files" "removed from ${ROOT}"
		fi
	fi
	print_section "Retained"
	print_value "Host Docker CE" "not managed by HyperFileLens uninstall"
	if [[ "${install_root_removed}" -eq 0 ]]; then
		print_value "Install path" "${ROOT}"
		print_value "Backup sets" "${ROOT}/backup"
	fi
	if [[ "${sourcelens_present}" -eq 1 && "${sourcelens_removed}" -eq 0 ]]; then
		print_value "Insight" "${SOURCELENS_INSTALL_DIR}"
	fi
	if [[ "${platform_gateway_managed}" -eq 1 && "${platform_gateway_removed}" -eq 0 ]]; then
		print_value "Platform Data Gateway" "${LOCAL_PLATFORM_AGENT_INSTALL_DIR}"
	elif [[ "${platform_gateway_managed}" -eq 0 && "${local_agent_present}" -eq 1 ]]; then
		print_value "Local Agent" "${LOCAL_PLATFORM_AGENT_INSTALL_DIR} (not installer-managed)"
	fi
	if [[ "${full_runtime}" -eq 1 ]] \
		&& docker network inspect "${HFL_BRIDGE_NETWORK}" >/dev/null 2>&1; then
		print_value "Shared network" "${HFL_BRIDGE_NETWORK}"
	fi
	if [[ "${sourcelens_data_present}" -eq 1 && "${sourcelens_data_removed}" -eq 0 ]]; then
		print_value "Insight data" "${ROOT}/data/sourcelens"
	fi
	if [[ "${purge_data}" -eq 0 ]]; then
		print_value "Business data" "${ROOT}/data"
	fi
	if [[ "${purge_config}" -eq 0 ]]; then
		print_value "Configuration" "${ROOT}/.env"
	fi
	if [[ "${agent_media_present}" -eq 1 && "${agent_media_removed}" -eq 0 ]]; then
		print_value "Agent media" "${ROOT}/data/media"
	fi
	if [[ "${install_root_removed}" -eq 0 && "${application_files_removed}" -eq 0 ]]; then
		print_value "Installer" "${ROOT}/install.sh"
	fi
	if [[ "${session_log_removed}" -eq 0 ]]; then
		print_value "Log file" "${LOG_FILE}"
	fi
	for retained_image in "${RETAINED_INSTALLATION_IMAGES[@]}"; do
		print_value "Docker image" "${retained_image}"
	done

	print_section "Notes"
	printf '  - Host Docker CE is not removed by HyperFileLens uninstall.\n'
	if [[ "${keep_data}" -eq 1 ]]; then
		printf '  - Re-run the release or online installer to restore the application from the retained state.\n'
	elif [[ "${install_root_removed}" -eq 0 ]]; then
		printf '  - The installation directory is retained for recovery and inspection.\n'
	fi
	if [[ "${session_log_removed}" -eq 1 ]]; then
		printf '  - The session log was removed with the installation root; use --log-file outside %s to retain it.\n' "${ROOT}"
	fi
	print_warning_summary
}

cmd_backup() {
	[[ $# -eq 0 ]] || die "backup does not accept options" 2
	init_existing_install_root
	assert_no_exclusive_migration_in_progress
	log "======== HyperFileLens managed backup ========"
	if ! create_managed_backup "$(date +%Y%m%d-%H%M%S)" 1; then
		die "managed backup was not created; existing valid backups were preserved"
	fi
}

cmd_upgrade() {
	local from="" allow_main_build=0
	local sourcelens_mode=-1 remove_sourcelens=0 purge_sourcelens_data=0
	local src_root new_version cur_version new_channel cur_channel minimum_upgrade_version
	local upgrade_sourcelens=0 backup_stamp
	local artifact_sha transaction_status reusable_backup
	local target_color running_worker_ids
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--from)
			shift
			from="${1:-}"
			[[ -n "${from}" ]] || die "--from requires a path"
			;;
		--with-sourcelens) sourcelens_mode=1 ;;
		--hfl-only) sourcelens_mode=0 ;;
		--remove-sourcelens) remove_sourcelens=1 ;;
		--purge-sourcelens-data) purge_sourcelens_data=1 ;;
		--yes) UPGRADE_YES=1 ;;
		--direct-host) [[ $# -ge 2 && -n "${2:-}" ]] || die "--direct-host requires a value" 2; PUBLIC_HOST="$2"; shift ;;
		--public-url) [[ $# -ge 2 ]] || die "--public-url requires a value" 2; PUBLIC_URL="$2"; shift ;;
		--admin-public-url) [[ $# -ge 2 ]] || die "--admin-public-url requires a value" 2; ADMIN_PUBLIC_URL="$2"; shift ;;
		--runtime-env-file) [[ $# -ge 2 && -n "${2:-}" ]] || die "--runtime-env-file requires a path" 2; RUNTIME_ENV_FILE="$2"; shift ;;
		--allow-main-build) allow_main_build=1 ;;
		*) die "unknown upgrade option: $1" 2 ;;
		esac
		shift
	done
	[[ -n "${from}" ]] || die "upgrade requires --from <directory-or.tar.gz>"

	init_existing_install_root
	preflight_package_layout 0
	warn_host_resources
	cur_version="$(read_version)"
	if [[ "${HFL_ONLINE_CHILD:-0}" != "1" ]]; then
		print_section "Target"
		print_value "Current" "${cur_version} ($(display_edition_from_dir "${ROOT}"))"
		print_value "Package" "${from}"
		print_value "Install path" "${ROOT}"
		print_value "Log file" "${LOG_FILE}"
	fi

	trap cleanup_upgrade_and_finish EXIT
	artifact_sha="${UPGRADE_ARTIFACT_SHA256:-}"
	[[ -n "${artifact_sha}" ]] || artifact_sha="$(upgrade_artifact_sha256 "${from}")"
	src_root="$(prepare_upgrade_source "${from}")"
	validate_package_identity "${src_root}"
	new_version="$(read_version_from_dir "${src_root}")"
	minimum_upgrade_version="$(read_minimum_upgrade_version_from_dir "${src_root}")"
	UPGRADE_TARGET_VERSION="${new_version}"
	cur_channel="$(read_channel_from_dir "${ROOT}")"
	new_channel="$(read_channel_from_dir "${src_root}")"
	if [[ "${new_channel}" == "main" && "${allow_main_build}" -ne 1 ]]; then
		die "main channel packages require --allow-main-build"
	fi
	if [[ -n "${minimum_upgrade_version}" && "${cur_channel}" == "release" ]] \
		&& version_lt "${cur_version}" "${minimum_upgrade_version}"; then
		die "installed version ${cur_version} is below this package's supported upgrade baseline ${minimum_upgrade_version}"
	fi
	initialize_upgrade_transaction "${artifact_sha}" "${new_version}"
	resume_exclusive_migration_state
	transaction_status="$(read_upgrade_transaction_value status)"
	UPGRADE_TRANSACTION_INITIALIZED=0
	if [[ "${transaction_status}" == "complete" && "${new_version}" == "${cur_version}" ]] \
		&& cmp -s "${src_root}/MANIFEST.json" "${ROOT}/MANIFEST.json" \
		&& [[ ! -e "$(exclusive_migration_state_file)" ]]; then
		bind_upgrade_sourcelens_options "${sourcelens_mode}" "${remove_sourcelens}" "${purge_sourcelens_data}" "${transaction_status}" \
			|| die "Could not validate SourceLens upgrade options."
		ok "Upgrade transaction ${artifact_sha:0:12} is already complete"
		cleanup_upgrade_tmp
		trap finish_session EXIT
		return 0
	fi
	if [[ "${transaction_status}" != "complete" ]]; then
		UPGRADE_TRANSACTION_INITIALIZED=1
	fi
	if load_committed_upgrade_cutover; then
		bind_upgrade_sourcelens_options "${sourcelens_mode}" "${remove_sourcelens}" "${purge_sourcelens_data}" "${transaction_status}" \
			|| die "Could not validate SourceLens upgrade options."
		cmp -s "${src_root}/MANIFEST.json" "${ROOT}/MANIFEST.json" \
			|| die "The committed API checkpoint does not match the installed package."
		UPGRADE_BACKUP_DIR="$(reusable_upgrade_backup)" \
			|| die "The committed upgrade backup could not be verified."
	else
		preflight_and_bind_upgrade_sourcelens_options "${sourcelens_mode}" "${remove_sourcelens}" "${purge_sourcelens_data}" "${transaction_status}" \
			|| die "Could not record SourceLens upgrade options."
	fi
	UPGRADE_TRANSACTION_INITIALIZED=1

	if [[ "${new_version}" == "${cur_version}" && "${UPGRADE_HFL_COMMITTED}" != "1" ]]; then
		confirm_same_version_upgrade "${cur_version}"
	elif [[ "${new_channel}" == "release" && "${cur_channel}" == "release" ]] \
		&& version_lt "${new_version}" "${cur_version}"; then
		die "downgrade not supported (${new_version} < ${cur_version})"
	fi
	if should_upgrade_sourcelens "${sourcelens_mode}" "${src_root}"; then
		upgrade_sourcelens=1
	fi
	if [[ "${remove_sourcelens}" -eq 1 ]]; then
		upgrade_sourcelens=0
	fi

	print_section "Upgrade plan"
	print_value "Previous" "${cur_version}"
	print_value "Target" "${new_version} ($(display_edition_from_dir "${src_root}"))"
	print_value "Insight" "$([[ "${remove_sourcelens}" -eq 1 ]] && printf 'remove' || [[ "${upgrade_sourcelens}" -eq 1 ]] && printf 'upgrade' || printf 'retain')"
	log "Upgrade transaction is ready: ${cur_version} -> ${new_version}"
	if online_console_enabled; then
		online_console_line "  [....] Validating the existing installation and target release"
	fi

	print_section "[1/8] Validating Redis recovery requirements"
	require_docker
	# Heal runtime links before backup/running-state discovery. This also makes a
	# host recoverable when an older failed upgrade already removed the links.
	repair_sourcelens_runtime_bindings
	preflight_redis_recovery
	if [[ "${UPGRADE_HFL_COMMITTED}" == "1" ]]; then
		target_color="${UPGRADE_TARGET_COLOR}"
		UPGRADE_HFL_WAS_RUNNING=1
		UPGRADE_RECOVERY_ARMED=1
		if sourcelens_installed && sourcelens_compose ps -q 2>/dev/null | grep -q .; then
			UPGRADE_SOURCELENS_WAS_RUNNING=1
		fi
		if [[ "${upgrade_sourcelens}" -eq 1 ]]; then
			preflight_sourcelens_bundle "${src_root}"
			SOURCELENS_GATE_ADOPTION_SOURCE="${src_root}/sourcelens"
		fi
		log "Resuming committed API pool ${target_color} without switching colors or rerunning migrations"
		compose_in_root start postgres redis
		wait_for_services_health "${HFL_HEALTH_TIMEOUT_SECONDS:-600}" postgres redis \
			|| die "Shared services are not ready to resume the committed upgrade."
		compose_color "${target_color}" start "api-${target_color}" "web-${target_color}"
		wait_for_color_health "${target_color}" || die "The committed API pool did not become ready."
		render_active_upstreams "${target_color}"
		ensure_stable_nginx_container && reload_stable_nginx && wait_for_public_endpoints \
			|| die "Could not restore the committed API route."
		commit_upgrade_hfl_cutover "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}" \
			|| die "Could not restore the committed API cutover state."
	else
	record_upgrade_transaction_phase preflight_complete

	print_section "[2/8] Backing up current configuration and data"
	if reusable_backup="$(reusable_upgrade_backup)"; then
		if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
			[[ "${reusable_backup}" == "${UPGRADE_BACKUP_DIR}" ]] \
				|| die "Exclusive migration backup does not match its retained recovery state."
		fi
		UPGRADE_BACKUP_DIR="${reusable_backup}"
		log "Reusing verified managed backup ${UPGRADE_BACKUP_DIR}"
	else
		[[ "${UPGRADE_EXCLUSIVE_REQUIRED}" != "1" ]] \
			|| die "The retained exclusive-migration backup failed validation; refusing to replace it with a post-migration backup."
		backup_stamp="$(date +%Y%m%d-%H%M%S)"
		create_managed_backup "${backup_stamp}" 1 \
			|| die "managed upgrade backup failed; existing services were not stopped"
		UPGRADE_BACKUP_DIR="${ROOT}/backup/upgrade-${backup_stamp}"
	fi
	record_upgrade_transaction_phase backup_complete "${UPGRADE_BACKUP_DIR}"
	if online_console_enabled; then
		online_console_line "  [ OK ] Upgrade backup is ready"
	fi

	print_section "[3/8] Validating the upgrade package"
	preflight_blue_green_source "${src_root}"
	validate_publish_artifacts "${src_root}"
	validate_default_tls_bundle "${src_root}/deploy/nginx/certs"
	case "$(tls_pair_state "${ROOT}/deploy/nginx/certs")" in
	complete)
		validate_tls_pair "${ROOT}/deploy/nginx/certs"
		secure_tls_permissions "${ROOT}/deploy/nginx/certs"
		;;
	missing) log "No installed TLS pair exists; package defaults will be installed" ;;
	incomplete) die "existing TLS certificate pair is incomplete under ${ROOT}/deploy/nginx/certs" ;;
	esac
	if [[ "$(configured_sourcelens_mode)" == "bundled" || "${sourcelens_mode}" -eq 1 ]] \
		&& package_has_sourcelens_dir "${src_root}"; then
		preflight_sourcelens_bundle "${src_root}"
	fi
	if [[ "${upgrade_sourcelens}" -eq 1 ]]; then
		SOURCELENS_GATE_ADOPTION_SOURCE="${src_root}/sourcelens"
	fi

	print_section "[4/8] Preparing the Docker runtime"
	upgrade_host_docker_from_source "${ROOT}" "${src_root}"
	require_docker
	ensure_bridge_network

	step "Preloading verified target images before the maintenance window ..."
	load_images_from_manifest "$([[ "${upgrade_sourcelens}" -eq 0 ]] && echo 1 || echo 0)" "${src_root}"
	record_upgrade_transaction_phase images_loaded
	runtime_helper="$(runtime_configuration_helper_from_source "${src_root}")" \
		|| die "missing runtime configuration helper in release package; expected apply-runtime-config.py at the package root or under deploy/installer"
	validate_runtime_configuration "${runtime_helper}"
	if online_console_enabled; then
		online_console_line "  [ OK ] Upgrade package and prepared images are ready"
	fi

	print_section "[5/8] Preparing the Blue/Green cutover"
	if compose_in_root ps -q 2>/dev/null | grep -q .; then
		UPGRADE_HFL_WAS_RUNNING=1
	fi
	if sourcelens_installed && sourcelens_compose ps -q 2>/dev/null | grep -q .; then
		UPGRADE_SOURCELENS_WAS_RUNNING=1
	fi
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
		# The durable state, not a partially switched route, selects the retry.
		target_color="${UPGRADE_TARGET_COLOR}"
	elif ! UPGRADE_PREVIOUS_COLOR="$(read_active_color)"; then
		UPGRADE_LEGACY_API_CID="$(find_legacy_api_container)" \
			|| die "Could not identify the previous API pool; refusing database migration."
		if [[ -n "${UPGRADE_LEGACY_API_CID}" ]]; then
			UPGRADE_PREVIOUS_COLOR="legacy"
		else
			UPGRADE_PREVIOUS_COLOR="blue"
		fi
	fi
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" != "1" ]]; then
		target_color="$(opposite_color "${UPGRADE_PREVIOUS_COLOR}")"
	fi
	UPGRADE_TARGET_COLOR="${target_color}"
	UPGRADE_TARGET_VERSION="${new_version}"
	record_previous_billing_api_mode "${UPGRADE_PREVIOUS_COLOR}" \
		|| die "Could not determine the previous API billing mode."
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" != "1" ]] && platform_ownership_migration_pending; then
		UPGRADE_EXCLUSIVE_REQUIRED=1
	fi
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
		if [[ ! -e "$(exclusive_migration_state_file)" ]]; then
			write_exclusive_migration_state prepared \
				|| die "Could not persist exclusive upgrade preparation; existing services were not stopped."
		fi
		warn "This upgrade crosses the platform-ownership boundary and requires application downtime. PostgreSQL/Redis remain online."
	fi
	log "Blue/green plan: ${UPGRADE_PREVIOUS_COLOR} -> ${target_color}"
	record_deployment_phase prepared "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}"
	UPGRADE_RECOVERY_ARMED=1
	compose_in_root stop scheduler \
		|| die "old scheduler did not stop; refusing to apply task-state migrations"
	# Let the old worker finish or return late-acknowledged work before migrations
	# change task state contracts. This prevents old code from advancing a
	# deferred source deregistration while the new release ends that behavior.
	compose_in_root stop --timeout 600 worker \
		|| die "old worker did not stop; refusing to apply task-state migrations"
	if ! running_worker_ids="$(compose_in_root ps --status running -q worker scheduler 2>/dev/null)"; then
		die "could not verify old background service state; refusing to apply task-state migrations"
	fi
	[[ -z "${running_worker_ids}" ]] \
		|| die "old worker or scheduler is still running; refusing to apply task-state migrations"
	if [[ "${UPGRADE_EXCLUSIVE_REQUIRED}" == "1" ]]; then
		stop_exclusive_application_writers \
			|| die "Application writers did not stop; refusing the exclusive migration."
	fi
	record_upgrade_transaction_phase background_paused

	print_section "[6/8] Applying target files, configuration, and database migration"
	if online_console_enabled; then
		online_console_line "  [....] Applying configuration, application files, and database migrations"
	fi
	# Existing releases used APP_VERSION for stable Nginx. Pin that currently
	# running image before the new environment template is merged.
	pin_gateway_version_if_missing "${cur_version}"
	sync_env_from_example "${src_root}/.env.example"
	apply_upgrade_files "${src_root}" "${remove_sourcelens}" "${upgrade_sourcelens}"
	if [[ "${UPGRADE_PREVIOUS_COLOR}" == "legacy" ]]; then
		# Do not claim a blue active pool while the legacy API still owns traffic.
		safe_rm_file "$(active_color_file)"
	fi
	update_env_versions \
		"${new_version}" \
		"${new_channel}" \
		"$(read_image_version_from_dir "${src_root}")" \
		"$(read_edition_from_dir "${src_root}")" \
		"$(read_runtime_image_from_dir "${src_root}" backend)" \
		"$(read_runtime_image_from_dir "${src_root}" frontend)"
	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] \
		&& sourcelens_installed \
		&& [[ "${remove_sourcelens}" -eq 0 ]]; then
		configure_lens_bridge_env
	fi
	apply_runtime_configuration
	if billing_api_configured; then
		UPGRADE_SERIALIZE_BILLING_API=1
	fi
	validate_tls_pair "${ROOT}/deploy/nginx/certs"
	if [[ "${remove_sourcelens}" -eq 1 ]]; then
		configure_sl_queue_monitor --remove
	else
		configure_sl_queue_monitor
	fi
	if [[ "${UPGRADE_HFL_WAS_RUNNING}" == "1" ]]; then
		assert_upgrade_shared_images_compatible
		if [[ "${UPGRADE_PREVIOUS_COLOR}" != "legacy" ]]; then
			assert_upgrade_gateway_runtime_compatible
		fi
	fi

	ensure_data_dirs
	sync_bundled_language_packs
	sync_runtime_media
	compose_in_root up -d --no-build --pull never --no-recreate postgres redis
	wait_for_services_health "${HFL_HEALTH_TIMEOUT_SECONDS:-600}" postgres redis \
		|| die "PostgreSQL/Redis must be healthy before database migration and candidate startup"
	run_upgrade_database_migration
	local shared_services_before_cutover
	shared_services_before_cutover="$(upgrade_shared_service_identity)" \
		|| die "PostgreSQL/Redis must be running before the application cutover"
	record_deployment_phase migrated "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}"
	record_upgrade_transaction_phase migrated
	if online_console_enabled; then
		online_console_line "  [ OK ] Configuration and database migration are ready"
	fi

	print_section "[7/8] Starting ${target_color} and switching application traffic"
	if online_console_enabled; then
		online_console_line "  [....] Starting application services and switching traffic"
	fi
	start_upgrade_candidate_api_web "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" \
		|| die "Could not start the candidate safely; check API shutdown and candidate startup logs."
	assert_upgrade_shared_services_unchanged "${shared_services_before_cutover}"
	wait_for_color_health "${target_color}" \
		|| die "inactive ${target_color} API/Web pool failed its readiness gate"
	record_deployment_phase candidate_ready "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}"
	record_upgrade_transaction_phase candidate_ready
	cutover_hfl_color "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" \
		|| die "application cutover failed; inspect the migration/recovery log before retrying"
	assert_upgrade_shared_services_unchanged "${shared_services_before_cutover}"
	record_deployment_phase switched "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}"
	record_upgrade_transaction_phase hfl_switched
	commit_upgrade_hfl_cutover "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}" \
		|| die "Could not finalize the API cutover; inspect the upgrade recovery log."
	fi
	start_committed_upgrade_background \
		|| die "API cutover is committed, but target background startup failed; recovery will retry the target release."
	if [[ -n "${shared_services_before_cutover:-}" ]]; then
		assert_upgrade_shared_services_unchanged "${shared_services_before_cutover}"
	fi
	wait_for_services_health "${HFL_HEALTH_TIMEOUT_SECONDS:-600}" \
		postgres redis worker scheduler "api-${target_color}" "web-${target_color}" nginx \
		&& wait_for_public_endpoints \
		|| die "HyperFileLens failed its post-upgrade health gate; recovery will keep the committed API and retry target services."
	if online_console_enabled; then
		online_console_line "  [ OK ] Application services are ready"
	fi

	# SourceLens is a separate lifecycle. An unchanged bundle is never touched;
	# when it changes, upgrade it only after HFL traffic has safely switched.
	if [[ "${remove_sourcelens}" -eq 1 ]]; then
		remove_upgrade_sourcelens_runtime "${purge_sourcelens_data}" \
			|| die "Could not remove the bundled SourceLens runtime. Retry the same upgrade to finish cleanup."
	elif [[ "${upgrade_sourcelens}" -eq 1 ]]; then
		begin_sourcelens_maintenance_gate
		stop_bundled_sourcelens
		SOURCELENS_UPGRADE_STARTED=1
		install_bundled_sourcelens
	fi
	if [[ "$(configured_sourcelens_mode)" == "bundled" ]] \
		&& sourcelens_installed \
		&& [[ "${remove_sourcelens}" -eq 0 ]]; then
		configure_lens_bridge_env
		wait_for_sourcelens_health || die "bundled SourceLens failed its independent post-upgrade health gate"
		if [[ "${upgrade_sourcelens}" -eq 1 ]]; then
			verify_sl_queue_config
			record_sourcelens_installed_bundle "${ROOT}/sourcelens" \
				|| die "could not record the installed SourceLens bundle identity"
		else
			log "Bundled SourceLens retained; queue configuration verification skipped"
		fi
	fi
	if [[ "${SOURCELENS_MAINTENANCE_ARMED}" == "1" ]]; then
		clear_sourcelens_maintenance_gate
	fi
	if [[ "${remove_sourcelens}" -eq 0 ]]; then
		configure_sl_queue_monitor
	fi
	if [[ "${SOURCELENS_PROXY_GATE_ARMED}" == "1" ]]; then
		clear_sourcelens_proxy_gate
	fi
	record_upgrade_transaction_phase sourcelens_complete
	sync_optional_identity_settings
	check_local_platform_gateway_continuity
	ensure_local_platform_gateway
	record_upgrade_transaction_phase gateway_verified
	prune_agent_release_media
	if online_console_enabled; then
		online_console_line "  [ OK ] Platform services are ready"
	fi
	prune_old_managed_image_refs
	record_deployment_phase complete "${UPGRADE_PREVIOUS_COLOR}" "${target_color}" "${new_version}"
	write_upgrade_transaction_state complete complete "${UPGRADE_BACKUP_DIR}"
	UPGRADE_RECOVERY_ARMED=0
	mark_install_complete "${new_version}" \
		|| warn "could not record the completed installation state"

	print_section "[8/8] Finalizing the upgrade"
	cleanup_upgrade_tmp
	trap finish_session EXIT

	print_result "Upgrade completed successfully"
	print_section "Upgrade summary"
	print_value "Previous" "${cur_version}"
	print_value "Current" "${new_version}"
	print_value "Active pool" "${target_color}"
	print_value "Backup" "${UPGRADE_BACKUP_DIR}"
	print_value "Rollback data" "verified"
	print_value "Log file" "${LOG_FILE}"
	compose_all_profiles ps
	print_console_access_summary "Access and management" 0
	if online_console_enabled; then
		online_console_section "[4/4] Verifying upgrade"
		online_console_line
		online_console_line "  HyperFileLens       Ready"
		online_console_line "  Platform Ops        Ready"
		if [[ "$(configured_sourcelens_mode)" == "bundled" ]] && sourcelens_installed; then
			online_console_line "  Insight services    Ready"
		fi
		if local_platform_gateway_agent_is_managed \
			&& [[ "${LOCAL_PLATFORM_GATEWAY_VERIFIED}" -eq 1 ]]; then
			online_console_line "  Platform Gateway    Online"
		fi
		online_console_line
		online_console_line "  [ OK ] Upgrade verification passed"
		online_console_line
		online_console_line "================================================================"
		online_console_line "Upgrade completed successfully"
		online_console_line "================================================================"
		online_console_line
		online_console_line "Upgrade summary"
		online_console_line "  Previous       ${cur_version}"
		online_console_line "  Current        ${new_version}"
		online_console_line "  Active pool    ${target_color}"
		online_console_line "  Backup         ${UPGRADE_BACKUP_DIR}"
		online_console_line "  Rollback data  verified"
		online_console_line "  Log file       ${LOG_FILE}"
	fi
}

main() {
	local -a args=()
	while [[ $# -gt 0 ]]; do
		case "$1" in
		--log-file)
			[[ $# -ge 2 && -n "${2:-}" && "${2:0:1}" != "-" ]] || die "--log-file requires a value" 2
			LOG_FILE="$2"
			shift 2
			;;
		--verbose)
			VERBOSE=1
			shift
			;;
		--print-config)
			PRINT_CONFIG=1
			shift
			;;
		*)
			args+=("$1")
			shift
			;;
		esac
	done
	set -- "${args[@]}"

	case "${VERBOSE}" in
	0 | 1) ;;
	*) die "--verbose/HFL_LOG_VERBOSE must resolve to 0 or 1" 2 ;;
	esac
	if [[ "${PRINT_CONFIG}" -eq 1 ]]; then
		print_config
		return 0
	fi
	if [[ $# -gt 0 && ( "$1" == "-h" || "$1" == "--help" || "$1" == "help" ) ]]; then
		usage
		return 0
	fi
	local requested_cmd="install" banner_title="HyperFileLens Installer"
	if [[ $# -gt 0 && "$1" != -* ]]; then
		requested_cmd="$1"
	fi
	case "${requested_cmd}" in
	upgrade) banner_title="HyperFileLens Upgrade" ;;
	uninstall) banner_title="HyperFileLens Uninstaller" ;;
	backup) banner_title="HyperFileLens Managed Backup" ;;
	start) banner_title="HyperFileLens Service Startup" ;;
	stop) banner_title="HyperFileLens Service Shutdown" ;;
	restart) banner_title="HyperFileLens Service Restart" ;;
	status) banner_title="HyperFileLens Status" ;;
	manage) banner_title="HyperFileLens Management Command" ;;
	platform-gateway) banner_title="HyperFileLens Platform Data Gateway" ;;
	lang-pack) banner_title="HyperFileLens Language Pack Manager" ;;
	esac
	[[ -t 2 || "${HFL_PARENT_INTERACTIVE:-0}" == "1" ]] \
		&& INTERACTIVE_SESSION=1 || true
	SESSION_ACTION="${requested_cmd}"
	configure_logging "${requested_cmd}"
	SESSION_STARTED=1
	trap finish_session EXIT
	trap 'exit 130' INT TERM
	if [[ "${requested_cmd}" != "status" ]]; then
		print_banner "${banner_title}"
	fi

	if [[ $# -eq 0 ]]; then
		cmd_install
		return 0
	fi

	local cmd=$1
	case "${cmd}" in
	install | backup | start | stop | restart | status | manage | platform-gateway | uninstall | upgrade | lang-pack)
		shift
		;;
	-*)
		cmd_install "$@"
		return 0
		;;
	*)
		die "unknown command: ${cmd} (use --help)" 2
		;;
	esac

	case "${cmd}" in
	install) cmd_install "$@" ;;
	backup) cmd_backup "$@" ;;
	start) cmd_start "$@" ;;
	stop) cmd_stop "$@" ;;
	restart) cmd_restart "$@" ;;
	status) cmd_status "$@" ;;
	manage) cmd_manage "$@" ;;
	platform-gateway) cmd_platform_gateway "$@" ;;
	uninstall) cmd_uninstall "$@" ;;
	upgrade) cmd_upgrade "$@" ;;
	lang-pack) cmd_language_pack "$@" ;;
	esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
	main "$@"
fi
