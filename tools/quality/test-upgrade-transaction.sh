#!/usr/bin/env bash
set -euo pipefail

ROOT_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck disable=SC1090
source "${ROOT_REPO}/deploy/installer/install.sh"

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT
ROOT="${tmp}/install"
(
	ROOT="${tmp}/preflight-install"
	mkdir -p "${ROOT}/sourcelens/data"
	initialize_upgrade_transaction "$(printf a%.0s {1..64})" 1.2.3
	if (preflight_and_bind_upgrade_sourcelens_options -1 1 0 active) >"${tmp}/preflight-error" 2>&1; then
		printf 'ERROR: unsafe first removal passed preflight\n' >&2
		exit 1
	fi
	[[ ! -e "${UPGRADE_TRANSACTION_DIR}/sourcelens-options" ]]
	mark_upgrade_transaction_status failed
	preflight_and_bind_upgrade_sourcelens_options -1 0 0 failed
	[[ "$(cat "${UPGRADE_TRANSACTION_DIR}/sourcelens-options")" == '-1 0 0' ]]
	if (preflight_and_bind_upgrade_sourcelens_options -1 1 1 failed) >/dev/null 2>&1; then
		printf 'ERROR: a recorded transaction accepted changed options\n' >&2
		exit 1
	fi
)
mkdir -p "${ROOT}/deploy" "${ROOT}/backup/upgrade-20260813-010000"
printf 'verified backup\n' >"${ROOT}/backup/upgrade-20260813-010000/data.dump"
backup_sha="$(sha256sum "${ROOT}/backup/upgrade-20260813-010000/data.dump" | awk '{print $1}')"
cat >"${ROOT}/backup/upgrade-20260813-010000/backup-manifest.json" <<EOF
{"complete":true,"files":[{"name":"data.dump","size":16,"sha256":"${backup_sha}"}]}
EOF

artifact_sha="$(printf b%.0s {1..64})"
UPGRADE_TARGET_VERSION=1.2.3
initialize_upgrade_transaction "${artifact_sha}" "${UPGRADE_TARGET_VERSION}"
[[ "${UPGRADE_TRANSACTION_INITIALIZED}" == 1 ]]
[[ "$(stat -c '%a' "${UPGRADE_TRANSACTION_DIR}/state")" == 600 ]]
[[ "$(read_upgrade_transaction_value status)" == active ]]
[[ "$(read_upgrade_transaction_value phase)" == validated ]]
bind_upgrade_sourcelens_options 0 0 0 active
[[ "$(stat -c '%a' "${UPGRADE_TRANSACTION_DIR}/sourcelens-options")" == 600 ]]
bind_upgrade_sourcelens_options 0 0 0 failed
bind_upgrade_sourcelens_options 0 0 0 complete
for status in failed complete; do
	if (bind_upgrade_sourcelens_options 1 0 0 "${status}") >"${tmp}/options-error" 2>&1; then
		printf 'ERROR: mismatched SourceLens options were accepted\n' >&2
		exit 1
	fi
	grep -q 'SourceLens options differ' "${tmp}/options-error"
done
if (bind_upgrade_sourcelens_options 0 1 1 failed) >/dev/null 2>&1; then
	printf 'ERROR: new destructive SourceLens options were accepted\n' >&2
	exit 1
fi

record_upgrade_transaction_phase backup_complete \
	"${ROOT}/backup/upgrade-20260813-010000"
[[ "$(reusable_upgrade_backup)" == \
	"${ROOT}/backup/upgrade-20260813-010000" ]]
printf 'corrupt\n' >"${ROOT}/backup/upgrade-20260813-010000/data.dump"
if reusable_upgrade_backup >/dev/null 2>&1; then
	printf 'ERROR: corrupted transaction backup was reused\n' >&2
	exit 1
fi
printf 'verified backup\n' >"${ROOT}/backup/upgrade-20260813-010000/data.dump"

mkdir -p "${tmp}/outside-backup"
cp "${ROOT}/backup/upgrade-20260813-010000/backup-manifest.json" \
	"${tmp}/outside-backup/backup-manifest.json"
cp "${ROOT}/backup/upgrade-20260813-010000/data.dump" \
	"${tmp}/outside-backup/data.dump"
if (write_upgrade_transaction_state failed backup_complete \
	"${tmp}/outside-backup") >/dev/null 2>&1; then
	printf 'ERROR: transaction state accepted a backup outside the managed root\n' >&2
	exit 1
fi
record_upgrade_transaction_phase backup_complete \
	"${ROOT}/backup/upgrade-20260813-010000"

mark_upgrade_transaction_status failed
chmod 644 "${UPGRADE_TRANSACTION_DIR}/state"
initialize_upgrade_transaction "${artifact_sha}" "${UPGRADE_TARGET_VERSION}"
[[ "${UPGRADE_TRANSACTION_PHASE}" == backup_complete ]]
[[ "$(read_upgrade_transaction_value status)" == failed ]]
[[ "$(stat -c '%a' "${UPGRADE_TRANSACTION_DIR}/state")" == 600 ]]

write_upgrade_transaction_state complete complete \
	"${ROOT}/backup/upgrade-20260813-010000"
[[ "$(read_upgrade_transaction_value status)" == complete ]]
[[ "$(read_upgrade_transaction_value phase)" == complete ]]

printf 'status=unknown\n' >>"${UPGRADE_TRANSACTION_DIR}/state"
UPGRADE_TRANSACTION_INITIALIZED=0
if (initialize_upgrade_transaction "${artifact_sha}" \
	"${UPGRADE_TARGET_VERSION}") >/dev/null 2>&1; then
	printf 'ERROR: malformed upgrade transaction state passed validation\n' >&2
	exit 1
fi
[[ "${UPGRADE_TRANSACTION_INITIALIZED}" == 0 ]]

main_sha="$(printf c%.0s {1..64})"
UPGRADE_TARGET_VERSION=main-abcdef0
initialize_upgrade_transaction "${main_sha}" "${UPGRADE_TARGET_VERSION}"
initialize_upgrade_transaction "${main_sha}" "${UPGRADE_TARGET_VERSION}"
[[ "$(read_upgrade_transaction_value target_version)" == main-abcdef0 ]]

identity_root="${tmp}/identity-package"
mkdir -p "${identity_root}"
printf '1.2.3\n' >"${identity_root}/VERSION"
cat >"${identity_root}/MANIFEST.json" <<'JSON'
{"schema_version":2,"product":"hyperfilelens","edition":"community","image_version":"build-1","runtime_images":{"backend":"hyperfilelens-backend:build-1","frontend":"hyperfilelens-frontend:build-1"},"channel":"release","artifact_id":"v1.2.3","version":"1.2.3","git_commit":"0123456789abcdef0123456789abcdef01234567","images":[{"role":"sourcelens-app","refs":["hyperfilelens-backend:build-1","hyperfilelens-frontend:build-1"]}]}
JSON
if (validate_package_identity "${identity_root}") >/dev/null 2>&1; then
	printf 'ERROR: HFL runtime images were accepted from a non-HFL archive\n' >&2
	exit 1
fi
sed -i 's/"role":"sourcelens-app"/"role":"hyperfilelens"/' \
	"${identity_root}/MANIFEST.json"
validate_package_identity "${identity_root}"

package_root="${tmp}/package"
mkdir -p "${package_root}"
printf '%s\n' '{"minimum_upgrade_version":"0.1.34"}' \
	>"${package_root}/MANIFEST.json"
[[ "$(read_minimum_upgrade_version_from_dir "${package_root}")" == 0.1.34 ]]
version_lt 0.1.33 0.1.34
if version_lt 0.1.34 0.1.34; then
	printf 'ERROR: supported upgrade baseline was rejected\n' >&2
	exit 1
fi
upgrade_body="$(declare -f cmd_upgrade)"
grep -F 'create_managed_backup "${backup_stamp}" 1' <<<"${upgrade_body}" >/dev/null
channel_gate_line="$(grep -n -F 'main channel packages require --allow-main-build' \
	<<<"${upgrade_body}" | head -1 | cut -d: -f1)"
complete_shortcut_line="$(grep -n -F 'is already complete' \
	<<<"${upgrade_body}" | head -1 | cut -d: -f1)"
[[ -n "${channel_gate_line}" && -n "${complete_shortcut_line}" \
	&& "${channel_gate_line}" -lt "${complete_shortcut_line}" ]]

(
	UPGRADE_PREVIOUS_COLOR=blue
	UPGRADE_TARGET_COLOR=green
	UPGRADE_HFL_WAS_RUNNING=1
	UPGRADE_EXCLUSIVE_REQUIRED=0
	UPGRADE_SERIALIZE_BILLING_API=0
	state_dir="${tmp}/billing-cutover"
	mkdir -p "${state_dir}"
	touch "${ROOT}/.env"
	printf 'running\n' >"${state_dir}/api-blue"
	printf 'created\n' >"${state_dir}/api-green"
	compose_in_root() {
		case "$*" in
		'ps -a -q api-blue') printf 'api-blue\n' ;;
		'ps -a -q api-green') printf 'api-green\n' ;;
		'start postgres redis') return 0 ;;
		'start worker scheduler') printf 'previous-background-started\n' >>"${state_dir}/events" ;;
		'up -d --no-deps --no-build --pull never worker scheduler')
			printf 'candidate-background-started\n' >>"${state_dir}/events"
			[[ "${background_fails:-0}" != 1 ]] ;;
		*) return 1 ;;
		esac
	}
	compose_color() {
		case "$1 $2" in
		'green up') printf 'candidate-started\n' >>"${state_dir}/events" ;;
		'blue start') printf 'previous-started\n' >>"${state_dir}/events" ;;
		'green start') printf 'candidate-recovered\n' >>"${state_dir}/events" ;;
		*) return 1 ;;
		esac
	}
	docker() {
		case "$1" in
		inspect)
			case "$3" in
			*State.Status*) cat "${state_dir}/$4" ;;
			*Config.Env*) printf '%s' "${installed_billing_flag:-}" ;;
			*) return 1 ;;
			esac ;;
		stop)
			printf 'stop-%s\n' "$4" >>"${state_dir}/events"
			if [[ "${stop_does_not_exit:-0}" != 1 ]]; then
				printf 'exited\n' >"${state_dir}/$4"
			fi ;;
		*) return 1 ;;
		esac
	}
	drain_api_color() { :; }
	configure_sl_queue_monitor() { :; }
	ensure_stable_nginx_container() { :; }
	render_active_upstreams() { :; }
	reload_stable_nginx() { :; }
	wait_for_public_endpoints() { [[ "${public_health_fails:-0}" != 1 ]]; }
	wait_for_active_task_reattach() { :; }
	wait_for_services_health() { :; }
	remove_retired_color() { :; }
	record_deployment_phase() { :; }
	write_active_color() { printf 'active-%s\n' "$1" >>"${state_dir}/events"; }
	log() { :; }
	warn() { :; }
	ok() { :; }

	record_previous_billing_api_mode blue
	[[ "${UPGRADE_SERIALIZE_BILLING_API}" == 0 ]]
	start_upgrade_candidate_api_web blue green
	[[ "$(cat "${state_dir}/events")" == candidate-started ]]

	printf 'HFL_PERSONAL_BILLING_ORDER_ONLY=1\n' >"${ROOT}/.env"
	billing_api_configured
	printf 'HFL_DEPLOY_TARGET=prod\n' >"${ROOT}/.env"
	printf 'HFL_PERSONAL_BILLING_ENABLED=1\nHFL_PERSONAL_BILLING_NEW_PURCHASES=0\n' \
		>"${state_dir}/stripe-live.env"
	billing_api_configured "${state_dir}/stripe-live.env"
	printf 'HFL_PERSONAL_BILLING_ENABLED=0\nHFL_PERSONAL_BILLING_NEW_PURCHASES=1\n' \
		>"${state_dir}/stripe-live.env"
	if billing_api_configured "${state_dir}/stripe-live.env"; then
		printf 'ERROR: disabled host billing was treated as active\n' >&2
		exit 1
	fi
	printf 'HFL_PERSONAL_BILLING_ENABLED=0\n' >"${ROOT}/.env"
	installed_billing_flag=1
	record_previous_billing_api_mode blue
	[[ "${UPGRADE_SERIALIZE_BILLING_API}" == 1 ]]
	: >"${state_dir}/events"
	stop_does_not_exit=1
	if start_upgrade_candidate_api_web blue green; then
		printf 'ERROR: candidate started before previous API exited\n' >&2
		exit 1
	fi
	[[ "$(cat "${state_dir}/events")" == stop-api-blue ]]
	: >"${state_dir}/events"
	stop_does_not_exit=0
	start_upgrade_candidate_api_web blue green
	[[ "$(cat "${state_dir}/events")" == $'stop-api-blue\ncandidate-started' ]]

	printf 'running\n' >"${state_dir}/api-green"
	HFL_HTTP_DRAIN_SECONDS=0 cutover_hfl_color blue green
	: >"${state_dir}/events"
	public_health_fails=1
	if cutover_hfl_color blue green; then
		printf 'ERROR: unhealthy cutover was accepted\n' >&2
		exit 1
	fi
	[[ ! -s "${state_dir}/events" ]]
	public_health_fails=0
	stop_does_not_exit=1
	if recover_upgrade_services; then
		printf 'ERROR: previous API restarted before candidate exited\n' >&2
		exit 1
	fi
	[[ "$(cat "${state_dir}/events")" == stop-api-green ]]
	: >"${state_dir}/events"
	stop_does_not_exit=0
	recover_upgrade_services
	[[ "$(cat "${state_dir}/events")" == $'stop-api-green\nprevious-started\nprevious-background-started\nactive-blue' ]]

	: >"${state_dir}/events"
	if start_committed_upgrade_background; then
		printf 'ERROR: background services replaced before cutover commit\n' >&2
		exit 1
	fi
	[[ ! -s "${state_dir}/events" ]]
	commit_upgrade_hfl_cutover blue green 1.2.3
	[[ "$(stat -c '%a' "${UPGRADE_TRANSACTION_DIR}/hfl-committed")" == 600 ]]
	background_fails=1
	if start_committed_upgrade_background; then
		printf 'ERROR: failed background startup was accepted\n' >&2
		exit 1
	fi
	[[ "$(cat "${state_dir}/events")" == $'active-green\ncandidate-background-started' ]]
	background_fails=0
	: >"${state_dir}/events"
	UPGRADE_HFL_COMMITTED=0
	UPGRADE_PREVIOUS_COLOR=""
	UPGRADE_TARGET_COLOR=""
	load_committed_upgrade_cutover
	[[ "${UPGRADE_PREVIOUS_COLOR}:${UPGRADE_TARGET_COLOR}:${UPGRADE_HFL_COMMITTED}" == blue:green:1 ]]
	recover_upgrade_services
	[[ "$(cat "${state_dir}/events")" == $'candidate-recovered\ncandidate-background-started\nactive-green' ]]
)

printf 'Upgrade transaction checks passed.\n'
