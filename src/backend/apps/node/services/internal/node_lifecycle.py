"""Node lifecycle operations: async upgrade/remove with derived console state."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.audit.constants import AuditResult
from apps.audit.services.interface import write_audit_log
from apps.iam.models import Organization
from apps.node import conf as node_conf
from apps.node.exceptions import AgentUpgradeError, NodeLifecycleError
from apps.node.models import Node, NodeTask
from apps.node.models.base import NodeRole
from apps.node.selectors.interface import get_node_task_runtime_info
from apps.node.selectors.internal.node_task_query import node_tasks_queryset
from apps.node.services.internal.agent_release import (
    agent_release_commit,
    agent_version_compare,
    is_agent_artifact_id,
)
from apps.node.services.internal.agent_task import run_agent_task_async
from apps.node.services.internal.agent_uninstall import (
    _purge_agent_server_records,
)
from apps.node.services.internal.agent_upgrade import (
    node_os_version,
    node_platform_arch,
    validate_agent_upgrade,
)
from apps.node.services.internal.cache_management import (
    CAPABILITY as CACHE_MANAGEMENT_CAPABILITY,
    GIB_POLICY_CAPABILITY,
)
from apps.node.services.capabilities import INSIGHT_SAFE_RESTORE_CAPABILITY
from apps.node.services.internal import redis_store
from apps.node.services.internal.node_registry import agent_ws_routable
from apps.node.services.internal.uninstall_readiness import (
    REQUIRED_UNINSTALL_CAPABILITY,
    require_uninstall_capability,
    uninstall_readiness_error,
)
from apps.node.services.internal.node_workload import (
    assert_node_available_for_lifecycle,
    assert_node_available_for_removal,
    get_node_remove_blockers,
    get_node_workload_blockers,
    node_workload_payload,
)

from apps.node.services.internal.ownership import owner_id

logger = logging.getLogger(__name__)

LIFECYCLE_KIND_UPGRADE = "upgrade"
LIFECYCLE_KIND_REMOVE = "remove"
_LIFECYCLE_TASK_KINDS = {
    LIFECYCLE_KIND_UPGRADE: "agent.upgrade",
    LIFECYCLE_KIND_REMOVE: "agent.uninstall",
}
_ACTIVE_TASK_STATUSES = frozenset(
    {NodeTask.Status.PENDING, NodeTask.Status.RUNNING},
)
_TERMINAL_TASK_STATUSES = frozenset(
    {
        NodeTask.Status.SUCCESS,
        NodeTask.Status.FAILED,
        NodeTask.Status.TIMEOUT,
        NodeTask.Status.CANCELED,
    },
)
_PACKAGE_DOWNLOAD_FAILURE_CODES = frozenset(
    {
        "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED",
        "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT",
        "AGENT_PACKAGE_DOWNLOAD_RETRY_EXHAUSTED",
        "AGENT_PACKAGE_DOWNLOAD_NO_PROGRESS",
        "AGENT_PACKAGE_DOWNLOAD_STREAM_FAILED",
    }
)
_PACKAGE_DOWNLOAD_ERROR_MARKERS = (
    "download stream failed",
    "unexpected eof",
    "download size mismatch",
    "download interrupted",
)


def _correlation_id(*, node_id: int, kind: str) -> str:
    return f"{kind}:{node_id}"


def _latest_lifecycle_task(*, org: Organization | None, node: Node, kind: str) -> NodeTask | None:
    return (
        node_tasks_queryset(
            organization_id=owner_id(org),
            node_id=node.id,
            kind=_LIFECYCLE_TASK_KINDS[kind],
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            correlation_id=_correlation_id(node_id=node.id, kind=kind),
        )
        .filter(organization_id=owner_id(org))
        .select_related("parent_task")
        .first()
    )


def _active_lifecycle_task(*, org: Organization | None, node: Node) -> NodeTask | None:
    for kind in (LIFECYCLE_KIND_UPGRADE, LIFECYCLE_KIND_REMOVE):
        task = _latest_lifecycle_task(org=org, node=node, kind=kind)
        if task is not None and task.status in _ACTIVE_TASK_STATUSES:
            return task
    return None


def _task_progress_phase(task: NodeTask) -> str | None:
    runtime = get_node_task_runtime_info(task_id=str(task.id)) or {}
    runtime_result = runtime.get("result")
    progress = (
        runtime_result.get("last_progress")
        if isinstance(runtime_result, dict)
        else None
    )
    if isinstance(progress, dict):
        phase = progress.get("phase")
        if phase:
            return str(phase)
    result = task.result if isinstance(task.result, dict) else {}
    progress = result.get("last_progress")
    if isinstance(progress, dict):
        phase = progress.get("phase")
        if phase:
            return str(phase)
    mode = result.get("mode")
    if mode:
        return str(mode)
    return None


def _task_download_progress(task: NodeTask) -> dict[str, Any] | None:
    """Return a URL-free, bounded download snapshot for lifecycle display."""
    runtime = get_node_task_runtime_info(task_id=str(task.id)) or {}
    runtime_result = runtime.get("result")
    progress = (
        runtime_result.get("last_progress")
        if isinstance(runtime_result, dict)
        else None
    )
    if not isinstance(progress, dict) or progress.get("phase") != "download":
        result = task.result if isinstance(task.result, dict) else {}
        progress = result.get("last_progress")
    if not isinstance(progress, dict) or progress.get("phase") != "download":
        return None
    download = progress.get("download")
    if not isinstance(download, dict):
        return None
    allowed = {
        "state",
        "downloaded_bytes",
        "total_bytes",
        "bytes_per_second",
        "elapsed_seconds",
        "idle_seconds",
        "attempt",
        "next_attempt",
        "max_attempts",
        "retry_after_seconds",
        "reason",
    }
    return {key: download[key] for key in allowed if key in download}


def _target_version_from_task(task: NodeTask) -> str:
    payload = task.payload if isinstance(task.payload, dict) else {}
    target = str(payload.get("target_version") or "").strip()
    if target:
        return target
    # Older lifecycle rows may not have retained the original payload. Keep
    # result as a compatibility fallback, never as the preferred authority.
    result = task.result if isinstance(task.result, dict) else {}
    return str(result.get("target_version") or "").strip()


def _source_version_from_task(task: NodeTask) -> str:
    """Return the immutable Agent version recorded when an upgrade started."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    return str(payload.get("source_version") or "").strip()


def _target_commit_from_task(task: NodeTask) -> str:
    payload = task.payload if isinstance(task.payload, dict) else {}
    target = str(payload.get("target_commit") or "").strip().lower()
    if target:
        return target
    result = task.result if isinstance(task.result, dict) else {}
    return str(result.get("target_commit") or "").strip().lower()


def _node_installed_version(node: Node) -> str:
    version = str(node.version or "").strip()
    if version:
        return version
    meta = node.metadata if isinstance(node.metadata, dict) else {}
    inv = meta.get("inventory")
    if isinstance(inv, dict):
        return str(inv.get("agent_version") or "").strip()
    return str(meta.get("agent_version") or "").strip()


def _node_installed_commit(node: Node) -> str:
    meta = node.metadata if isinstance(node.metadata, dict) else {}
    inv = meta.get("inventory")
    if isinstance(inv, dict):
        return str(inv.get("agent_commit") or "").strip().lower()
    return str(meta.get("agent_commit") or "").strip().lower()


def _stale_failed_upgrade_is_current(*, node: Node, task: NodeTask) -> bool:
    """Return whether a failed projection is superseded by the installed build."""
    if task.status not in {
        NodeTask.Status.FAILED,
        NodeTask.Status.TIMEOUT,
    } or node.status != Node.Status.ACTIVE:
        return False
    from .node_upgrade_recovery import upgrade_recovery_verified

    if upgrade_recovery_verified(task):
        return True
    target_version = _target_version_from_task(task)
    target_commit = _target_commit_from_task(task)
    if not target_version or not target_commit:
        return False
    return (
        _node_installed_version(node) == target_version
        and _node_installed_commit(node) == target_commit
        and _required_upgrade_capabilities(node=node).issubset(
            _node_capabilities(node)
        )
    )


def _node_capabilities(node: Node) -> set[str]:
    meta = node.metadata if isinstance(node.metadata, dict) else {}
    inv = meta.get("inventory") if isinstance(meta.get("inventory"), dict) else meta
    raw = inv.get("capabilities") if isinstance(inv, dict) else []
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(item).strip() for item in raw if str(item).strip()}


def _force_purge_without_remote_uninstall(
    *,
    org: Organization | None,
    node: Node,
    user=None,
    reason_code: str,
    reason_detail: str,
    defer_control_plane_purge: bool = False,
) -> dict[str, Any]:
    retained_resources = ["agent_installation"]
    if node.role == NodeRole.GATEWAY:
        retained_resources.append("lensnode_sidecar")
    summary = (
        {}
        if defer_control_plane_purge
        else _purge_agent_server_records(org=org, node=node, user=user)
    )
    result = {
        "operation_id": f"force-remove:{node.id}",
        "task_id": None,
        "node_id": node.id,
        "kind": LIFECYCLE_KIND_REMOVE,
        "state": "completed",
        "phase": (
            "awaiting_parent_finalize"
            if defer_control_plane_purge
            else "control_plane_purged"
        ),
        "purged": not defer_control_plane_purge,
        "control_plane_purge_deferred": defer_control_plane_purge,
        "force": True,
        "outcome": "force_cleanup_success",
        "cleanup_complete": False,
        "cleanup_failures": [{"code": reason_code, "detail": reason_detail}],
        "retained_resources": retained_resources,
        "summary": summary,
    }
    if not defer_control_plane_purge and node.role in {NodeRole.PROXY, NodeRole.GATEWAY}:
        from apps.node.services.internal.node_lifecycle_task import (
            record_immediate_node_remove_task,
        )

        try:
            record_immediate_node_remove_task(
                node=node,
                force=True,
                result=result,
            )
        except Exception:
            logger.exception(
                "failed to record immediate node removal node_id=%s",
                node.id,
            )
    return result


def _version_matches_target(
    *,
    node: Node,
    target_version: str,
    target_commit: str = "",
) -> bool:
    current = _node_installed_version(node)
    if not is_agent_artifact_id(target_version) or not is_agent_artifact_id(current):
        return False
    if agent_version_compare(current, target_version) < 0:
        return False
    expected_commit = str(target_commit or "").strip().lower()
    return not expected_commit or _node_installed_commit(node) == expected_commit


def _task_observed_build_identity(task: NodeTask) -> tuple[str, str]:
    """Return the build identity captured from this task's new inventory session."""
    result = task.result if isinstance(task.result, dict) else {}
    version = str(result.get("observed_agent_version") or "").strip()
    commit = str(result.get("observed_agent_commit") or "").strip().lower()
    return version, commit


def _task_build_matches_target(
    *,
    task: NodeTask,
    target_version: str,
    target_commit: str = "",
) -> bool:
    current_version, current_commit = _task_observed_build_identity(task)
    if not target_version or current_version != target_version:
        return False
    expected_commit = str(target_commit or "").strip().lower()
    return not expected_commit or current_commit == expected_commit


def _task_observed_capabilities(task: NodeTask) -> set[str]:
    """Return capabilities observed in the post-upgrade inventory session."""
    result = task.result if isinstance(task.result, dict) else {}
    raw = result.get("observed_capabilities", [])
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {
        value
        for raw_value in raw
        if (value := str(raw_value or "").strip())
    }


# Connect inventory may add cache_management_v1 after a runtime probe.
# Older Agents also omitted cache_policy_gib_v1 from periodic heartbeats.
# A same-session heartbeat missing these flags must not look like a new
# Agent identity.
_INVENTORY_ONLY_CAPABILITIES = frozenset(
    {CACHE_MANAGEMENT_CAPABILITY, GIB_POLICY_CAPABILITY}
)


def _normalize_capability_set(raw: object) -> set[str] | None:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return None
    return {
        value
        for raw_value in raw
        if (value := str(raw_value or "").strip())
    }


def _merge_same_session_capabilities(
    *,
    previous: set[str],
    incoming: object,
) -> set[str]:
    """Keep inventory-only capabilities already proven in this session."""
    incoming_capabilities = _normalize_capability_set(incoming)
    if incoming_capabilities is None:
        return set(previous)
    merged = set(incoming_capabilities)
    for capability in _INVENTORY_ONLY_CAPABILITIES:
        if capability in previous:
            merged.add(capability)
    return merged


def _material_upgrade_capabilities(capabilities: set[str]) -> set[str]:
    return set(capabilities) - _INVENTORY_ONLY_CAPABILITIES


def _required_upgrade_capabilities(*, node: Node) -> frozenset[str]:
    """Return capabilities required before a Data Gateway upgrade is complete."""
    if node.role == NodeRole.GATEWAY:
        return frozenset({INSIGHT_SAFE_RESTORE_CAPABILITY})
    return frozenset()


def _current_agent_session(*, node_id: int) -> str | None:
    return redis_store.get_agent_session(agent_id=node_id)


@transaction.atomic
def record_upgrade_session_observation(
    *,
    node_id: int,
    session_id: str,
    inventory: dict | None = None,
) -> bool:
    """Persist post-detach session evidence without changing task status.

    The task row is the durable serialization boundary. Redis route state is
    read separately by verification and is never treated as durable evidence
    on its own.
    """
    session_id = str(session_id or "").strip()
    if not session_id:
        return False
    node = Node.objects.filter(pk=node_id, is_deleted=False).first()
    if node is None:
        return False
    candidate = _running_lifecycle_task(
        org=node.organization,
        node=node,
        kind=LIFECYCLE_KIND_UPGRADE,
    )
    if candidate is None:
        from .node_upgrade_recovery import record_failed_upgrade_observation

        return record_failed_upgrade_observation(
            node=node, session_id=session_id, inventory=inventory,
        )
    task = NodeTask.objects.select_for_update().get(pk=candidate.pk)
    if task.status not in _ACTIVE_TASK_STATUSES or not _is_detached_lifecycle_task(task):
        return False
    result = dict(task.result or {})
    detached_session = str(result.get("detached_session_id") or "").strip()
    payload = task.payload if isinstance(task.payload, dict) else {}
    pre_upgrade_session = str(payload.get("pre_upgrade_session_id") or "").strip()
    now = timezone.now().isoformat()
    changed = False
    if not detached_session:
        # The session that was connected when the command was dispatched is
        # the only reliable baseline. Do not infer it from the first event
        # observed after the Agent has already detached: that event may be the
        # upgraded session when the old socket's final frame was lost.
        if not pre_upgrade_session:
            return False
        result["detached_session_id"] = pre_upgrade_session
        result["detached_session_observed_at"] = now
        detached_session = pre_upgrade_session
        changed = True
    if detached_session != session_id:
        if result.get("reconnect_session_id") != session_id:
            result["reconnect_session_id"] = session_id
            result["reconnect_observed_at"] = now
            result.pop("verify_started_at", None)
            changed = True
        if inventory is not None:
            incoming_version = str(inventory.get("agent_version") or "").strip()
            incoming_commit = str(inventory.get("agent_commit") or "").strip().lower()
            observed_version = incoming_version
            observed_commit = incoming_commit
            if result.get("inventory_session_id") == session_id:
                previous_version = str(
                    result.get("observed_agent_version") or ""
                ).strip()
                previous_commit = str(
                    result.get("observed_agent_commit") or ""
                ).strip().lower()
                if not incoming_version:
                    observed_version = previous_version
                    observed_commit = previous_commit
                elif incoming_version == previous_version and not incoming_commit:
                    # Repeated inventory from one process may omit unchanged
                    # fields. It must not erase complete evidence already
                    # captured for this exact session and build version.
                    observed_commit = previous_commit
            same_session = result.get("inventory_session_id") == session_id
            previous_capabilities = (
                _task_observed_capabilities(task) if same_session else set()
            )
            if same_session:
                observed_capabilities = _merge_same_session_capabilities(
                    previous=previous_capabilities,
                    incoming=inventory.get("capabilities"),
                )
            else:
                observed_capabilities = (
                    _normalize_capability_set(inventory.get("capabilities")) or set()
                )
            identity_changed = (
                not same_session
                or str(result.get("observed_agent_version") or "").strip()
                != observed_version
                or str(result.get("observed_agent_commit") or "").strip().lower()
                != observed_commit
                or _material_upgrade_capabilities(observed_capabilities)
                != _material_upgrade_capabilities(previous_capabilities)
            )
            capabilities_changed = observed_capabilities != previous_capabilities
            if identity_changed or (same_session and capabilities_changed):
                result["inventory_session_id"] = session_id
                result["inventory_observed_at"] = now
                result["observed_agent_version"] = observed_version
                result["observed_agent_commit"] = observed_commit
                result["observed_capabilities"] = sorted(observed_capabilities)
                if identity_changed:
                    result.pop("verify_started_at", None)
                changed = True
    if changed:
        task.result = result
        task.save(update_fields=["result", "updated_at"])
    # Re-project even when this session was already observed. Repeated
    # inventory/heartbeat events are the repair path for a stale Node or
    # Backup Wizard status left by an interrupted deployment or worker.
    from apps.node.services.internal.task import project_node_lifecycle_task

    project_node_lifecycle_task(node_task=task)
    return changed


def _is_detached_lifecycle_task(task: NodeTask) -> bool:
    if task.kind not in _LIFECYCLE_TASK_KINDS.values():
        return False
    result = task.result if isinstance(task.result, dict) else {}
    if str(result.get("mode") or "").strip() == "local_detached":
        return True
    progress = result.get("last_progress")
    if isinstance(progress, dict) and str(progress.get("mode") or "").strip() == "local_detached":
        return True
    return False


def _detached_at_from_task(task: NodeTask) -> timezone.datetime | None:
    result = task.result if isinstance(task.result, dict) else {}
    raw = result.get("detached_at")
    if raw:
        from django.utils.dateparse import parse_datetime

        parsed = parse_datetime(str(raw))
        if parsed is not None:
            if timezone.is_naive(parsed):
                return timezone.make_aware(parsed)
            return parsed
    if _is_detached_lifecycle_task(task):
        return task.updated_at or task.created_at
    return None


def _elapsed_since_detached(task: NodeTask) -> timedelta | None:
    detached_at = _detached_at_from_task(task)
    if detached_at is None:
        return None
    return timezone.now() - detached_at


def _running_lifecycle_task(
    *,
    org: Organization | None,
    node: Node,
    kind: str,
) -> NodeTask | None:
    task = _latest_lifecycle_task(org=org, node=node, kind=kind)
    if task is not None and task.status in _ACTIVE_TASK_STATUSES:
        return task
    return None


def _gateway_sidecar_needs_repair(*, node: Node) -> bool:
    """Return whether a Gateway still needs an AI engine repair upgrade."""

    if node.role != NodeRole.GATEWAY:
        return False
    from apps.lens_bridge.models import LensGatewayLink

    link = (
        LensGatewayLink.objects.filter(gateway=node, is_deleted=False)
        .only("sidecar_status")
        .first()
    )
    if link is None:
        return True
    if link.sidecar_status == LensGatewayLink.SidecarStatus.ONLINE:
        return False
    if link.sidecar_status in {
        LensGatewayLink.SidecarStatus.UPGRADING,
        LensGatewayLink.SidecarStatus.REMOVING,
    }:
        # Transient while a lifecycle op is active. If the marker is stuck with
        # no active task, allow another upgrade to repair the AI engine.
        if _active_lifecycle_task(org=node.organization, node=node) is not None:
            return False
        return True
    return True


def _sidecar_progress_reported_at(task: NodeTask):
    result = task.result if isinstance(task.result, dict) else {}
    progress = result.get("sidecar_progress")
    if not isinstance(progress, dict):
        return None
    raw = str(progress.get("reported_at") or "").strip()
    if not raw:
        return None
    from django.utils.dateparse import parse_datetime

    parsed = parse_datetime(raw)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed)
    return parsed


def _sidecar_progress_advanced(
    *,
    previous: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> bool:
    if not isinstance(incoming, dict) or not incoming:
        return False
    if not isinstance(previous, dict) or not previous:
        return True
    prev_phase = str(previous.get("phase") or "")
    next_phase = str(incoming.get("phase") or "")
    if next_phase and next_phase != prev_phase:
        return True
    try:
        prev_bytes = int(previous.get("bytes_done") or 0)
    except (TypeError, ValueError):
        prev_bytes = 0
    try:
        next_bytes = int(incoming.get("bytes_done") or 0)
    except (TypeError, ValueError):
        next_bytes = 0
    if next_bytes > prev_bytes:
        return True
    try:
        prev_pct = float(previous.get("percent") or -1)
    except (TypeError, ValueError):
        prev_pct = -1.0
    try:
        next_pct = float(incoming.get("percent") or -1)
    except (TypeError, ValueError):
        next_pct = -1.0
    return next_pct > prev_pct


def _detached_upgrade_timed_out(
    *,
    node: Node,
    task: NodeTask,
    detached_at,
) -> bool:
    """Return whether a detached upgrade may be sealed as timed out.

    Non-Gateway nodes keep the short detached window. Gateways get a longer
    hard ceiling so a slow AI engine image download is not sealed early when
    progress keepalives are missing (older host scripts / soft report failures).
    Once sidecar progress has been observed, a shorter stall window still fails
    upgrades that stop advancing before the hard ceiling.
    """

    now = timezone.now()
    elapsed = now - detached_at
    base_timeout = timedelta(seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS)
    if elapsed < base_timeout:
        return False
    if node.role != NodeRole.GATEWAY:
        return True
    hard_timeout = timedelta(
        seconds=node_conf.GATEWAY_LIFECYCLE_DETACHED_TIMEOUT_SECONDS
    )
    if elapsed >= hard_timeout:
        return True
    if (task.result or {}).get("host_upgrade_status") == "success":
        # The atomic host action (including the AI engine) already completed.
        # A stale installer progress sample says nothing about verification.
        return False
    reported_at = _sidecar_progress_reported_at(task)
    if reported_at is None:
        # No keepalive yet: keep waiting until the Gateway hard ceiling.
        return False
    stall = timedelta(seconds=node_conf.GATEWAY_SIDECAR_PROGRESS_STALL_SECONDS)
    return now - reported_at >= stall


@transaction.atomic
def record_gateway_sidecar_upgrade_progress(
    *,
    gateway: Node,
    progress: dict[str, Any] | None,
) -> NodeTask | None:
    """Persist Gateway AI engine progress onto the active upgrade task."""

    if gateway.role != NodeRole.GATEWAY or not isinstance(progress, dict) or not progress:
        return None
    task = _running_lifecycle_task(
        org=gateway.organization,
        node=gateway,
        kind=LIFECYCLE_KIND_UPGRADE,
    )
    if task is None or not _is_detached_lifecycle_task(task):
        return None
    locked = (
        NodeTask.objects.select_for_update()
        .filter(pk=task.pk, status__in=_ACTIVE_TASK_STATUSES)
        .first()
    )
    if locked is None:
        return None
    merged = dict(locked.result or {})
    previous = merged.get("sidecar_progress")
    previous = previous if isinstance(previous, dict) else None
    if not _sidecar_progress_advanced(previous=previous, incoming=progress):
        return locked
    now = timezone.now()
    snapshot = {
        key: progress[key]
        for key in ("phase", "bytes_done", "bytes_total", "percent", "label")
        if key in progress
    }
    if snapshot.get("phase") == "download":
        artifact = progress.get("artifact")
        if artifact in ("image", "installer"):
            snapshot["artifact"] = artifact
        rate = progress.get("bytes_per_second")
        if type(rate) is int and rate > 0:
            snapshot["bytes_per_second"] = rate
    snapshot["reported_at"] = now.isoformat()
    merged["sidecar_progress"] = snapshot
    if snapshot.get("phase") == "reuse_image":
        merged["sidecar_image_reused"] = True
    merged["last_progress"] = {
        "phase": "sidecar_upgrade",
        "mode": "local_detached",
        "sidecar": dict(snapshot),
    }
    locked.result = merged
    locked.last_progress_at = now
    locked.save(update_fields=["result", "last_progress_at", "updated_at"])
    return locked


def _upgrade_verify_timestamp(task: NodeTask, field: str) -> timezone.datetime | None:
    raw = (task.result or {}).get(field)
    if not raw:
        return None
    parsed = parse_datetime(str(raw))
    if parsed and timezone.is_naive(parsed):
        return timezone.make_aware(parsed)
    return parsed


def _persist_upgrade_task_result(
    *,
    node: Node,
    task: NodeTask,
    result_patch: dict[str, Any],
) -> NodeTask:
    from apps.node.services.internal.task import complete_task

    merged = dict(task.result or {})
    for key, value in result_patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return complete_task(
        task_id=task.id,
        node_id=node.id,
        status=NodeTask.Status.RUNNING,
        result=merged,
        replace_result=True,
    )


def _clear_upgrade_verify_clock(*, node: Node, task: NodeTask) -> NodeTask:
    result = task.result if isinstance(task.result, dict) else {}
    if not result.get("verify_started_at"):
        return task
    return _persist_upgrade_task_result(
        node=node,
        task=task,
        result_patch={"verify_started_at": None},
    )


def _upgrade_verify_ready(*, node: Node, task: NodeTask) -> bool:
    if not _is_detached_lifecycle_task(task):
        return False
    result = task.result if isinstance(task.result, dict) else {}
    if str(result.get("host_upgrade_status") or "").strip().lower() != "success":
        return False
    current_session = _current_agent_session(node_id=node.id)
    if not current_session or not agent_ws_routable(agent_id=node.id):
        return False
    if node.availability != Node.Availability.ONLINE:
        return False
    detached_session = str(result.get("detached_session_id") or "").strip()
    reconnect_session = str(result.get("reconnect_session_id") or "").strip()
    inventory_session = str(result.get("inventory_session_id") or "").strip()
    if not detached_session or not reconnect_session or not inventory_session:
        return False
    if (
        current_session != reconnect_session
        or reconnect_session == detached_session
        or inventory_session != reconnect_session
    ):
        return False
    target_version = _target_version_from_task(task)
    if not target_version:
        return False
    if not _task_build_matches_target(
        task=task,
        target_version=target_version,
        target_commit=_target_commit_from_task(task),
    ):
        return False
    required_capabilities = _required_upgrade_capabilities(node=node)
    return required_capabilities.issubset(_task_observed_capabilities(task))


def record_upgrade_disconnect(*, node_id: int) -> bool:
    """Durably record the effective WS break required by detached upgrade."""

    with transaction.atomic():
        node = Node.objects.select_related("organization").filter(pk=node_id).first()
        if node is None:
            return False
        candidate = _running_lifecycle_task(
            org=node.organization,
            node=node,
            kind=LIFECYCLE_KIND_UPGRADE,
        )
        if candidate is None:
            from .node_upgrade_recovery import record_failed_upgrade_observation

            return record_failed_upgrade_observation(node=node, disconnected=True)
        task = NodeTask.objects.select_for_update().get(pk=candidate.pk)
        if task.status not in _ACTIVE_TASK_STATUSES or not _is_detached_lifecycle_task(
            task
        ):
            return False
        result = dict(task.result or {})
        result["disconnect_observed_at"] = timezone.now().isoformat()
        result.pop("verify_started_at", None)
        task.result = result
        task.save(update_fields=["result", "updated_at"])
        from apps.node.services.internal.task import project_node_lifecycle_task

        project_node_lifecycle_task(
            node_task=task,
            status_override=Node.Status.RESTARTING,
        )
        return True


@transaction.atomic
def _advance_upgrade_verify(*, node: Node, task: NodeTask) -> bool:
    """
    Finalize detached upgrade only after WS + version stayed stable long enough.

    Returns True when the task was marked SUCCESS.
    """
    locked_task = NodeTask.objects.select_for_update().filter(pk=task.pk).first()
    if locked_task is None:
        return False
    task = locked_task
    node.refresh_from_db()
    if task.kind != _LIFECYCLE_TASK_KINDS[LIFECYCLE_KIND_UPGRADE]:
        return False
    if task.status not in _ACTIVE_TASK_STATUSES:
        return False

    if not _upgrade_verify_ready(node=node, task=task):
        _clear_upgrade_verify_clock(node=node, task=task)
        return False

    verify_started = _upgrade_verify_timestamp(task, "verify_started_at")
    now = timezone.now()
    if verify_started is None:
        task = _persist_upgrade_task_result(
            node=node,
            task=task,
            result_patch={"verify_started_at": now.isoformat()},
        )
        verify_started = now

    grace_started = _upgrade_verify_timestamp(task, "verify_grace_started_at")
    if grace_started and verify_started > grace_started:
        # A newly reset stability clock cannot complete within the original
        # allowance, even when the next sweep runs late.
        return False
    stable_for = now - verify_started
    if stable_for < timedelta(seconds=node_conf.UPGRADE_STABLE_SECONDS):
        return False

    from apps.node.services.internal.task import complete_task

    merged = dict(task.result or {})
    merged["verified"] = True
    merged.pop("verify_started_at", None)
    complete_task(
        task_id=task.id,
        node_id=node.id,
        status=NodeTask.Status.SUCCESS,
        result=merged,
    )
    logger.info(
        "node lifecycle upgrade verified after stable reconnect node_id=%s task_id=%s stable_seconds=%s",
        node.id,
        task.id,
        int(stable_for.total_seconds()),
    )
    write_audit_log(
        organization=node.organization,
        action="node.lifecycle.upgrade.complete",
        target_type="node",
        target_id=str(node.id),
        resource_type="node",
        resource_id=str(node.id),
        resource_name=node.name,
        result=AuditResult.SUCCESS,
        metadata={
            "kind": LIFECYCLE_KIND_UPGRADE,
            "role": node.role,
            "task_id": str(task.id),
            "node_task_id": str(task.id),
            "task_uuid": (
                str(task.parent_task.task_uuid) if task.parent_task_id else None
            ),
            "target_version": _target_version_from_task(task),
            "current_version": _node_installed_version(node),
            "stable_seconds": int(stable_for.total_seconds()),
        },
    )
    return True


def _finalize_upgrade_on_reconnect(*, node: Node, task: NodeTask) -> bool:
    return _advance_upgrade_verify(node=node, task=task)


def _upgrade_timeout_failure(*, node: Node, task: NodeTask) -> tuple[str, str]:
    """Classify a detached upgrade timeout from the final durable evidence."""
    result = task.result if isinstance(task.result, dict) else {}
    host_status = str(result.get("host_upgrade_status") or "").strip().lower()
    if host_status == "failed":
        return "HOST_UPGRADE_FAILED", str(
            result.get("host_error") or "Agent failed to upgrade on the host."
        )
    if node.role == NodeRole.GATEWAY and host_status != "success":
        reported_at = _sidecar_progress_reported_at(task)
        if reported_at and timezone.now() - reported_at >= timedelta(
            seconds=node_conf.GATEWAY_SIDECAR_PROGRESS_STALL_SECONDS
        ):
            return (
                "GATEWAY_SIDECAR_PROGRESS_STALLED",
                "The AI engine installer stopped reporting progress during the upgrade.",
            )
    if not result.get("reconnect_session_id"):
        # Gateways remain offline longer while the AI engine image downloads.
        # Classify that seal as verification timeout so a later host success can
        # late-heal, instead of treating the normal sidecar gap as a permanent
        # reconnect failure.
        if node.role == NodeRole.GATEWAY:
            return "UPGRADE_VERIFICATION_TIMEOUT", "Upgrade verification timed out."
        return "AGENT_RECONNECT_TIMEOUT", "Agent did not reconnect after the upgrade."
    if not result.get("inventory_session_id"):
        return (
            "POST_UPGRADE_INVENTORY_TIMEOUT",
            "Agent reconnected but did not report post-upgrade host information.",
        )
    detached_session = str(result.get("detached_session_id") or "").strip()
    reconnect_session = str(result.get("reconnect_session_id") or "").strip()
    inventory_session = str(result.get("inventory_session_id") or "").strip()
    if not detached_session or reconnect_session == detached_session:
        return (
            "AGENT_CONNECTION_UNSTABLE",
            "Agent did not establish a new connection after the upgrade.",
        )
    if inventory_session != reconnect_session:
        return (
            "POST_UPGRADE_INVENTORY_TIMEOUT",
            "Agent reconnected, but host information belongs to an older session.",
        )
    current_session = _current_agent_session(node_id=node.id)
    if not current_session or not agent_ws_routable(agent_id=node.id):
        return "AGENT_NOT_ROUTABLE", "Agent is online in the console but cannot be reached."
    if current_session != reconnect_session:
        return "AGENT_CONNECTION_UNSTABLE", "Agent connection remained unstable during verification."
    target_version = _target_version_from_task(task)
    target_commit = _target_commit_from_task(task)
    observed_version, observed_commit = _task_observed_build_identity(task)
    if not observed_version:
        return (
            "POST_UPGRADE_BUILD_IDENTITY_MISSING",
            "Agent reconnected but did not report its post-upgrade build identity.",
        )
    if observed_version != target_version:
        return "TARGET_BUILD_MISMATCH", "Agent version does not match the upgrade target."
    if target_commit and not observed_commit:
        return (
            "POST_UPGRADE_BUILD_IDENTITY_MISSING",
            "Agent reconnected but did not report its post-upgrade build commit.",
        )
    if not _task_build_matches_target(
        task=task,
        target_version=target_version,
        target_commit=target_commit,
    ):
        return "TARGET_BUILD_MISMATCH", "Agent version or build does not match the upgrade target."
    required_capabilities = _required_upgrade_capabilities(node=node)
    missing_capabilities = required_capabilities - _task_observed_capabilities(task)
    if missing_capabilities:
        capability_list = ", ".join(sorted(missing_capabilities))
        return (
            "POST_UPGRADE_CAPABILITY_TIMEOUT",
            f"Agent reconnected, but required capabilities were not reported: {capability_list}.",
        )
    return "UPGRADE_VERIFICATION_TIMEOUT", "Upgrade verification timed out."


@transaction.atomic
def _fail_stale_upgrade_task(*, node: Node, task: NodeTask) -> bool:
    locked_task = NodeTask.objects.select_for_update().filter(pk=task.pk).first()
    if locked_task is None:
        return False
    task = locked_task
    node.refresh_from_db()
    if task.kind != _LIFECYCLE_TASK_KINDS[LIFECYCLE_KIND_UPGRADE]:
        return False
    if task.status not in _ACTIVE_TASK_STATUSES:
        return False
    if not _is_detached_lifecycle_task(task):
        return False
    detached_at = _detached_at_from_task(task)
    if detached_at is None:
        return False
    if not _detached_upgrade_timed_out(node=node, task=task, detached_at=detached_at):
        return False
    target_version = _target_version_from_task(task)
    if _upgrade_verify_ready(node=node, task=task):
        if _advance_upgrade_verify(node=node, task=task):
            return True
        task.refresh_from_db()
        if _upgrade_verify_ready(node=node, task=task):
            # Allow one stable observation window even if a delayed sweep or
            # late inventory only made verification possible at the deadline.
            # A disconnect or fresh session may reset the stability clock,
            # but must never reset this one-time overrun allowance.
            grace_started = _upgrade_verify_timestamp(task, "verify_grace_started_at")
            if not grace_started:
                task.result = {
                    **(task.result or {}),
                    "verify_grace_started_at": timezone.now().isoformat(),
                }
                task.save(update_fields=["result", "updated_at"])
                return False
            if timezone.now() < grace_started + timedelta(
                seconds=node_conf.UPGRADE_STABLE_SECONDS
            ):
                return False
    from apps.node.services.internal.task import complete_task

    failure_code, failure_message = _upgrade_timeout_failure(node=node, task=task)
    result = dict(task.result or {})
    result["failure_code"] = failure_code
    result["failed_at"] = timezone.now().isoformat()
    complete_task(
        task_id=task.id,
        node_id=node.id,
        status=NodeTask.Status.FAILED,
        error=failure_message,
        result=result,
        replace_result=True,
    )
    logger.warning(
        "node lifecycle upgrade timed out node_id=%s task_id=%s code=%s",
        node.id,
        task.id,
        failure_code,
    )
    write_audit_log(
        organization=node.organization,
        action="node.lifecycle.upgrade.failed",
        target_type="node",
        target_id=str(node.id),
        resource_type="node",
        resource_id=str(node.id),
        resource_name=node.name,
        result=AuditResult.FAILURE,
        error_message=failure_message,
        metadata={
            "kind": LIFECYCLE_KIND_UPGRADE,
            "role": node.role,
            "task_id": str(task.id),
            "node_task_id": str(task.id),
            "task_uuid": (
                str(task.parent_task.task_uuid) if task.parent_task_id else None
            ),
            "target_version": target_version,
            "current_version": _node_installed_version(node),
            "failure_code": failure_code,
        },
    )
    return True


def _build_upgrade_timeline(*, node: Node, task: NodeTask) -> list[dict[str, Any]]:
    """Build a timeline of upgrade phases with timestamps."""

    def _ts(dt) -> str | None:
        if dt is None:
            return None
        return dt.isoformat() if hasattr(dt, "isoformat") else str(dt)

    def _phase_status(at) -> str:
        if at is None:
            return "pending"
        return "completed"

    is_failed = task.status in {
        NodeTask.Status.FAILED,
        NodeTask.Status.TIMEOUT,
        NodeTask.Status.CANCELED,
    }
    is_success = task.status == NodeTask.Status.SUCCESS
    is_active = task.status in _ACTIVE_TASK_STATUSES

    verify_started_at = None
    result = task.result if isinstance(task.result, dict) else {}
    if result.get("verify_started_at"):
        from django.utils.dateparse import parse_datetime

        parsed = parse_datetime(str(result["verify_started_at"]))
        if parsed is not None:
            verify_started_at = parsed
    detached = _detached_at_from_task(task)

    # Determine the active phase for in-progress tasks
    active_phase = None
    if is_active:
        if is_failed:
            active_phase = None
        elif verify_started_at is not None:
            active_phase = "verifying"
        elif detached is not None:
            result = task.result if isinstance(task.result, dict) else {}
            active_phase = (
                "verification_pending"
                if result.get("reconnect_session_id")
                or result.get("inventory_session_id")
                or result.get("host_upgrade_status") == "success"
                else "restarting"
            )
        elif task.dispatched_at is not None:
            active_phase = "upgrading"
        else:
            active_phase = "dispatching"

    phases = [
        {
            "phase": "dispatching",
            "label": "Dispatching",
            "at": _ts(task.created_at) if task.created_at else None,
            "status": (
                "active"
                if active_phase == "dispatching"
                else ("completed" if task.created_at else "pending")
            ),
        },
        {
            "phase": "upgrading",
            "label": "Upgrading",
            "at": _ts(task.dispatched_at) if task.dispatched_at else None,
            "status": (
                "active"
                if active_phase == "upgrading"
                else (
                    "completed"
                    if task.dispatched_at or active_phase in ("restarting", "verification_pending", "verifying")
                    or is_success
                    else "pending"
                )
            ),
        },
        {
            "phase": "restarting",
            "label": "Restarting",
            "at": _ts(detached) if detached else None,
            "status": (
                "active"
                if active_phase == "restarting"
                else (
                    "completed"
                    if detached
                    and (active_phase in ("verification_pending", "verifying") or is_success)
                    else "pending"
                )
            ),
        },
        {
            "phase": "verification_pending",
            "label": "Verification pending",
            "at": _ts(
                result.get("reconnect_observed_at")
                if isinstance(result, dict)
                else None
            ),
            "status": (
                "active"
                if active_phase == "verification_pending"
                else (
                    "completed"
                    if active_phase == "verifying" or is_success
                    else "pending"
                )
            ),
        },
        {
            "phase": "verifying",
            "label": "Verifying",
            "at": _ts(verify_started_at) if verify_started_at else None,
            "status": (
                "active"
                if active_phase == "verifying"
                else ("completed" if is_success else "pending")
            ),
        },
        {
            "phase": "success" if not is_failed else "failed",
            "label": "Success" if not is_failed else "Failed",
            "at": (
                _ts(result.get("failed_at") or task.updated_at)
                if is_failed else _ts(task.updated_at) if is_success else None
            ),
            "status": (
                "completed"
                if is_success
                else ("failed" if is_failed else "pending")
            ),
            "error": task.last_error if is_failed else None,
        },
    ]

    return phases


def upgrade_stage_results(task: NodeTask) -> dict[str, Any]:
    """Project installation and control-plane verification independently."""
    from .node_upgrade_recovery import upgrade_recovery_verified, upgrade_host_succeeded

    result = task.result if isinstance(task.result, dict) else {}
    host_status = result.get("host_upgrade_status")
    if upgrade_host_succeeded(task):
        host_status = "success"
    elif host_status != "failed":
        host_status = "unknown" if task.status in _TERMINAL_TASK_STATUSES else "pending"
    verification_status = "not_started"
    if upgrade_recovery_verified(task):
        verification_status = "recovered"
    elif result.get("verified") is True and task.status == NodeTask.Status.SUCCESS:
        verification_status = "verified"
    elif host_status == "success" and _is_detached_lifecycle_task(task):
        if task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT}:
            verification_status = "failed"
        elif task.status in _ACTIVE_TASK_STATUSES:
            verification_status = "verifying" if result.get("verify_started_at") else "pending"
    stages = {
        "host_upgrade_status": host_status,
        "verification_status": verification_status,
    }
    if result.get("sidecar_image_reused") is True:
        stages["sidecar_image_reused"] = True
    progress = result.get("sidecar_progress")
    if isinstance(progress, dict):
        stages["sidecar_progress"] = {
            key: progress[key]
            for key in ("phase", "bytes_done", "bytes_total", "percent", "reported_at", "artifact", "bytes_per_second")
            if key in progress
        }
    return stages


def _upgrade_lifecycle_payload(
    *,
    org: Organization | None,
    node: Node,
    task: NodeTask | None,
) -> dict[str, Any] | None:
    if task is None:
        return None

    # A detached upgrade can finish on the Agent after its final result frame
    # is lost.  If the node is now Active and reports the exact requested
    # build, do not keep projecting the obsolete timeout/failure banner.  The
    # original task and audit record remain unchanged for troubleshooting.
    if _stale_failed_upgrade_is_current(node=node, task=task):
        logger.info(
            "suppressing stale upgrade failure projection node_id=%s task_id=%s",
            node.id,
            task.id,
        )
        return None

    target_version = _target_version_from_task(task)
    if not target_version and task.status in _ACTIVE_TASK_STATUSES:
        try:
            target_version = validate_agent_upgrade(node=node)
        except Exception:
            target_version = ""

    current_version = _node_installed_version(node)

    base: dict[str, Any] = {
        **upgrade_stage_results(task),
        "kind": LIFECYCLE_KIND_UPGRADE,
        "task_id": str(task.id),
        "node_task_id": str(task.id),
        "task_uuid": (
            str(task.parent_task.task_uuid) if task.parent_task_id else None
        ),
        "source_version": _source_version_from_task(task) or current_version,
        "target_version": target_version,
        "target_commit": _target_commit_from_task(task) or None,
        "current_version": current_version,
        "started_at": task.created_at.isoformat() if task.created_at else None,
        "timeline": _build_upgrade_timeline(node=node, task=task),
    }
    download = _task_download_progress(task)
    if download:
        base["download"] = download

    if task.status in _ACTIVE_TASK_STATUSES:
        phase = _task_progress_phase(task) or "dispatching"
        if _is_detached_lifecycle_task(task):
            if node.role == NodeRole.GATEWAY and base.get("sidecar_progress") and base["host_upgrade_status"] == "pending":
                return {**base, "state": "upgrading", "phase": "sidecar_upgrade"}
            if agent_ws_routable(agent_id=node.id):
                if _upgrade_verify_ready(node=node, task=task):
                    return {**base, "state": "verifying", "phase": "waiting_for_version"}
                return {**base, "state": "verification_pending", "phase": "verification_pending"}
            return {
                **base,
                "state": "restarting",
                "phase": phase or "waiting_for_agent",
            }
        return {
            **base,
            "state": "upgrading",
            "phase": phase,
        }

    if task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT, NodeTask.Status.CANCELED}:
        result = task.result if isinstance(task.result, dict) else {}
        return {
            **base,
            "state": "failed",
            "phase": "failed",
            "error": task.last_error or task.status,
            "failure_code": _upgrade_failure_code(task=task, result=result),
        }

    if task.status != NodeTask.Status.SUCCESS:
        return None

    # Upgrade completed successfully — no lifecycle to report.
    # The version was already verified by _advance_upgrade_verify before
    # marking the task SUCCESS; a redundant check here risks false
    # negatives that leave the lifecycle stuck at "verifying" (#639).
    return None


def _upgrade_failure_code(
    *,
    task: NodeTask,
    result: dict[str, Any],
) -> str | None:
    """Return a stable user-facing category for an upgrade failure.

    Older Agents reported interrupted package downloads only as a free-form
    error string. Keep that original error for audit/debugging, but expose a
    stable code to the lifecycle UI so it can provide actionable guidance.
    Specific structured failure diagnostics take precedence; a generic host
    failure envelope is refined when it carries download-failure evidence.
    """
    code = result.get("failure_code") or result.get("diagnostic_error_code")
    agent_error_code = result.get("error_code")
    # An Agent failure may be wrapped in a generic HOST_UPGRADE_FAILED
    # envelope while retaining the package-download error in
    # host_error/error_code. Prefer the actionable download category in that
    # case, but preserve every other structured failure code as the primary
    # diagnostic.
    if code and str(code) != "HOST_UPGRADE_FAILED":
        return str(code)
    if (
        isinstance(agent_error_code, str)
        and agent_error_code in _PACKAGE_DOWNLOAD_FAILURE_CODES
    ):
        if agent_error_code == "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT":
            return agent_error_code
        return "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED"
    error_sources = (
        result.get("host_error"),
        task.last_error,
    )
    if any(
        any(marker in str(error or "").lower() for marker in _PACKAGE_DOWNLOAD_ERROR_MARKERS)
        for error in error_sources
    ):
        return "AGENT_PACKAGE_DOWNLOAD_INTERRUPTED"
    if isinstance(agent_error_code, str) and agent_error_code in node_conf.UPGRADE_INSTALLER_ERRORS:
        return agent_error_code
    if (
        isinstance(agent_error_code, str)
        and agent_error_code in {
            "AGENT_UPGRADE_DISK_SPACE_INSUFFICIENT",
            "AGENT_UPGRADE_DISK_SPACE_UNAVAILABLE",
        }
    ):
        return agent_error_code
    return str(code) if code else None


def _remove_lifecycle_payload(
    *,
    node: Node,
    task: NodeTask | None,
) -> dict[str, Any] | None:
    if task is None:
        return None

    base: dict[str, Any] = {
        "kind": LIFECYCLE_KIND_REMOVE,
        "task_id": str(task.id),
        "started_at": task.created_at.isoformat() if task.created_at else None,
    }

    if task.status in _ACTIVE_TASK_STATUSES:
        phase = _task_progress_phase(task) or "dispatching"
        if _is_detached_lifecycle_task(task):
            return {
                **base,
                "state": "removing",
                "phase": "waiting_for_completion",
            }
        return {
            **base,
            "state": "removing",
            "phase": phase,
        }

    if task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT, NodeTask.Status.CANCELED}:
        return {
            **base,
            "state": "failed",
            "phase": "failed",
            "error": task.last_error or task.status,
        }

    if task.status != NodeTask.Status.SUCCESS:
        return None

    result = task.result if isinstance(task.result, dict) else {}
    if result.get("completion_received_at") or result.get(
        "completion_timed_out_at"
    ):
        return {**base, "state": "cleaning_up", "phase": "completion_received"}

    return {**base, "state": "removing", "phase": "waiting_for_completion"}


def _fail_stale_remove_task(*, node: Node, task: NodeTask) -> bool:
    """Finalize a detached uninstall that never delivered its signed callback."""
    if task.kind != _LIFECYCLE_TASK_KINDS[LIFECYCLE_KIND_REMOVE]:
        return False
    if task.status != NodeTask.Status.RUNNING:
        return False
    if not _is_detached_lifecycle_task(task):
        return False
    elapsed = _elapsed_since_detached(task)
    if elapsed is None or elapsed < timedelta(
        seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS,
    ):
        return False
    from apps.node.services.internal.task import complete_task

    payload = task.payload if isinstance(task.payload, dict) else {}
    force_cleanup = bool(payload.get("force_cleanup"))
    result = dict(task.result or {})
    retained_resources = ["unverified_agent_installation"]
    if node.role == NodeRole.GATEWAY:
        retained_resources.append("unverified_lensnode_sidecar")
    result.update(
        {
            "mode": "local_detached",
            "completion_timed_out_at": timezone.now().isoformat(),
            "cleanup_complete": False,
            "cleanup_failures": [
                {
                    "code": "completion_callback_timeout",
                    "detail": "Detached uninstall did not report a terminal cleanup result.",
                }
            ],
            "retained_resources": retained_resources,
            "force": force_cleanup,
            "outcome": (
                "force_cleanup_success" if force_cleanup else "cleanup_failed"
            ),
        }
    )
    complete_task(
        task_id=task.id,
        node_id=node.id,
        status=(
            NodeTask.Status.SUCCESS if force_cleanup else NodeTask.Status.FAILED
        ),
        error="Uninstall timed out waiting for its completion callback.",
        result=result,
        replace_result=True,
    )
    logger.warning(
        "node lifecycle remove callback timed out node_id=%s task_id=%s force=%s",
        node.id,
        task.id,
        force_cleanup,
    )
    return True


def queue_detached_remove_verification(*, node_task: NodeTask) -> bool:
    """Queue the next remove step without relying exclusively on Celery Beat."""
    if node_task.kind != _LIFECYCLE_TASK_KINDS[LIFECYCLE_KIND_REMOVE]:
        return False
    if node_task.correlation_type != node_conf.LIFECYCLE_CORRELATION_TYPE:
        return False

    task_payload = node_task.payload if isinstance(node_task.payload, dict) else {}
    try:
        source_unregister_task_id = int(
            task_payload.get("source_unregister_task_id") or 0
        )
    except (TypeError, ValueError):
        source_unregister_task_id = 0

    if source_unregister_task_id > 0 and node_task.status in {
        NodeTask.Status.FAILED,
        NodeTask.Status.TIMEOUT,
        NodeTask.Status.CANCELED,
    }:
        from apps.source.tasks.source_unregister import queue_source_unregister_task

        queue_source_unregister_task(task_id=source_unregister_task_id)
        logger.info(
            "source unregister parent queued after Agent uninstall terminal failure "
            "node_id=%s node_task_id=%s source_unregister_task_id=%s status=%s",
            node_task.node_id,
            node_task.id,
            source_unregister_task_id,
            node_task.status,
        )
        return True

    if node_task.status != NodeTask.Status.RUNNING:
        return False
    if not _is_detached_lifecycle_task(node_task):
        return False

    elapsed = _elapsed_since_detached(node_task) or timedelta(0)
    elapsed_seconds = max(0, int(elapsed.total_seconds()))
    timeout_delay = max(
        1,
        int(node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS) - elapsed_seconds + 1,
    )

    from apps.node.tasks.lifecycle import advance_node_lifecycle_for_node

    advance_node_lifecycle_for_node.apply_async(
        kwargs={"node_id": int(node_task.node_id)},
        countdown=timeout_delay,
    )
    return True


def compute_node_lifecycle(*, org: Organization | None, node: Node) -> dict[str, Any] | None:
    remove_task = _latest_lifecycle_task(org=org, node=node, kind=LIFECYCLE_KIND_REMOVE)
    upgrade_task = _latest_lifecycle_task(org=org, node=node, kind=LIFECYCLE_KIND_UPGRADE)
    candidates = [task for task in (remove_task, upgrade_task) if task is not None]
    return _lifecycle_from_tasks(org=org, node=node, candidates=candidates)


def _lifecycle_from_tasks(*, org: Organization | None, node: Node, candidates: list[NodeTask]) -> dict[str, Any] | None:
    if not candidates:
        return None

    # Present the most recently started lifecycle operation. A terminal remove
    # failure must not mask a later upgrade, and a successful later upgrade
    # must not fall back to that stale failure when its payload is intentionally
    # empty. Use created_at rather than updated_at so a delayed callback for an
    # older operation cannot take precedence over a newer operation.
    latest = max(candidates, key=lambda task: (task.created_at, str(task.pk)))
    if latest.kind == _LIFECYCLE_TASK_KINDS[LIFECYCLE_KIND_REMOVE]:
        return _remove_lifecycle_payload(node=node, task=latest)
    return _upgrade_lifecycle_payload(org=org, node=node, task=latest)


def agent_lifecycles_for_list(*, org: Organization, node_ids: list[int]) -> dict[int, dict[str, Any] | None]:
    nodes = NodeTask.objects.filter(
        organization_id=owner_id(org), node_id__in=node_ids,
        correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
    ).select_related("parent_task", "node")
    matching = Q()
    for kind, task_kind in _LIFECYCLE_TASK_KINDS.items():
        matching |= Q(kind=task_kind, correlation_id=Concat(Value(f"{kind}:"), Cast("node_id", CharField())))
    latest = nodes.filter(matching).order_by("node_id", "kind", "-created_at", "-id").distinct("node_id", "kind")
    by_node: dict[int, list[NodeTask]] = {}
    for task in latest:
        by_node.setdefault(task.node_id, []).append(task)
    return {
        node_id: _lifecycle_from_tasks(org=org, node=tasks[0].node, candidates=tasks)
        for node_id, tasks in by_node.items()
    }


def advance_node_lifecycle(
    *,
    org: Organization | None,
    node: Node,
    user=None,
) -> dict[str, Any] | None:
    """
    Advance lifecycle when agent WS drops during detached upgrade/remove.
    Returns purge summary when remove records were removed.
    """
    upgrade_task = _running_lifecycle_task(org=org, node=node, kind=LIFECYCLE_KIND_UPGRADE)
    if upgrade_task is not None:
        if _finalize_upgrade_on_reconnect(node=node, task=upgrade_task):
            upgrade_task.refresh_from_db()
        else:
            _fail_stale_upgrade_task(node=node, task=upgrade_task)
    else:
        from .node_upgrade_recovery import advance_failed_upgrade_recovery

        advance_failed_upgrade_recovery(
            node_id=node.id, organization_id=owner_id(org),
        )

    remove_task = _latest_lifecycle_task(org=org, node=node, kind=LIFECYCLE_KIND_REMOVE)
    if remove_task is None:
        return None

    if _fail_stale_remove_task(node=node, task=remove_task):
        remove_task.refresh_from_db()

    payload = _remove_lifecycle_payload(node=node, task=remove_task)
    if payload is None or payload.get("state") != "cleaning_up":
        return None

    task_payload = remove_task.payload if isinstance(remove_task.payload, dict) else {}
    source_unregister_task_id = int(
        task_payload.get("source_unregister_task_id") or 0
    )
    if source_unregister_task_id > 0:
        from apps.source.tasks.source_unregister import queue_source_unregister_task

        transaction.on_commit(
            lambda: queue_source_unregister_task(
                task_id=source_unregister_task_id,
                countdown_seconds=1,
            )
        )
        return {
            "node_id": node.id,
            "source_unregister_task_id": source_unregister_task_id,
            "waiting_for_parent_finalize": True,
        }

    if node.is_deleted:
        return {"node_id": node.id, "already_removed": True}

    summary = _purge_agent_server_records(org=org, node=node, user=user)
    summary.update({"node_id": node.id, "purged": True})
    logger.info("node lifecycle remove purged node_id=%s", node.id)
    return summary


@transaction.atomic
def start_node_upgrade(
    *,
    org: Organization | None,
    node: Node,
    user=None,
) -> dict[str, Any]:
    node = Node.objects.select_for_update().get(
        pk=node.id,
        organization_id=owner_id(org),
        is_deleted=False,
    )
    if node.role not in (NodeRole.AGENT, NodeRole.PROXY, NodeRole.GATEWAY):
        raise NodeLifecycleError("Only enrolled agents support remote upgrade.", code="role_not_managed")

    if node.role == NodeRole.AGENT:
        from apps.source.services.internal.source_operation_fence import (
            assert_source_product_operation_allowed,
        )

        try:
            assert_source_product_operation_allowed(
                organization_id=owner_id(org),
                source_type="agent",
                source_ref_id=node.id,
            )
        except ValidationError as exc:
            raise NodeLifecycleError(
                "Backup source has an active Reset or Deregistration operation.",
                code="source_operation_in_progress",
            ) from exc

    active = _active_lifecycle_task(org=org, node=node)
    if active is not None:
        raise NodeLifecycleError(
            "Node already has an active lifecycle operation.",
            code="lifecycle_in_progress",
        )

    assert_node_available_for_lifecycle(node=node)

    try:
        target_version = validate_agent_upgrade(node=node)
    except AgentUpgradeError as exc:
        raise NodeLifecycleError(str(exc), code=exc.code) from exc
    platform, arch = node_platform_arch(node)
    target_commit = agent_release_commit(
        target_version,
        platform,
        arch,
        role=node.role,
        os_version=node_os_version(node),
    )
    current_version = _node_installed_version(node)
    current_commit = _node_installed_commit(node)
    if (
        target_commit
        and current_version
        and current_commit
        and current_version == target_version
        and current_commit == target_commit.lower()
        and not _gateway_sidecar_needs_repair(node=node)
    ):
        logger.info(
            "node lifecycle upgrade skipped; requested build is already installed "
            "node_id=%s version=%s commit=%s",
            node.id,
            target_version,
            target_commit,
        )
        from apps.node.services.internal.task import _update_node_lifecycle_status

        _update_node_lifecycle_status(node_id=node.id, status=Node.Status.ACTIVE)
        write_audit_log(
            organization=node.organization,
            user=user,
            action="node.lifecycle.upgrade.already_current",
            target_type="node",
            target_id=str(node.id),
            resource_type="node",
            resource_id=str(node.id),
            resource_name=node.name,
            result=AuditResult.SUCCESS,
            metadata={
                "kind": LIFECYCLE_KIND_UPGRADE,
                "role": node.role,
                "outcome": "no_op",
                "target_version": target_version,
                "target_commit": target_commit,
                "current_version": current_version,
            },
        )
        return {
            "operation_id": None,
            "task_id": None,
            "node_task_id": None,
            "task_uuid": None,
            "node_id": node.id,
            "kind": LIFECYCLE_KIND_UPGRADE,
            "state": "completed",
            "phase": "already_current",
            "outcome": "no_op",
            "target_version": target_version,
            "target_commit": target_commit,
            "current_version": current_version,
        }
    if (
        target_commit
        and current_version
        and current_commit
        and current_version == target_version
        and current_commit == target_commit.lower()
        and _gateway_sidecar_needs_repair(node=node)
    ):
        logger.info(
            "node lifecycle upgrade continuing for Gateway AI engine repair "
            "node_id=%s version=%s commit=%s",
            node.id,
            target_version,
            target_commit,
        )
    payload = {
        "target_version": target_version,
        "min_free_bytes": max(512 * 1024 * 1024, node_conf.UPGRADE_MIN_FREE_BYTES),
    }
    if target_commit:
        payload["target_commit"] = target_commit
    # Keep the authenticated route that existed before the detached command
    # in the durable task payload, but never send this internal session ID to
    # the Agent. It must survive a lost final frame from the old WebSocket and
    # must never be inferred from a later reconnect event.
    persisted_payload = {
        **payload,
        "source_version": current_version,
        "pre_upgrade_session_id": redis_store.get_agent_session(agent_id=node.id)
        or "",
    }
    if current_commit:
        persisted_payload["source_commit"] = current_commit
    handle = run_agent_task_async(
        org=org,
        **({"platform": True} if org is None else {}),
        node_id=node.id,
        kind="agent.upgrade",
        payload=payload,
        persisted_payload=persisted_payload,
        correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
        correlation_id=_correlation_id(node_id=node.id, kind=LIFECYCLE_KIND_UPGRADE),
    )
    task = handle.task
    from apps.node.services.internal.node_lifecycle_task import (
        create_node_upgrade_operation_task,
    )

    operation_task = create_node_upgrade_operation_task(
        node_task=task,
        target_version=target_version,
        target_commit=target_commit,
    )
    logger.info(
        "node lifecycle dispatch kind=%s node_id=%s task_id=%s target_version=%s",
        LIFECYCLE_KIND_UPGRADE,
        node.id,
        task.id,
        target_version,
    )
    return {
        "operation_id": str(task.id),
        "task_id": str(task.id),
        "node_task_id": str(task.id),
        "task_uuid": str(operation_task.task_uuid),
        "node_id": node.id,
        "kind": LIFECYCLE_KIND_UPGRADE,
        "state": "upgrading",
        "phase": "dispatching",
        "target_version": target_version,
        "target_commit": target_commit,
    }


def start_node_remove(
    *,
    org: Organization | None,
    node: Node,
    user=None,
    force: bool = False,
    keep_data: bool = False,
    triggered_by_task_id: int | None = None,
    triggered_by_task_attempt: int = 0,
) -> dict[str, Any]:
    with transaction.atomic():
        locked_node = Node.objects.select_for_update().get(
            pk=node.id,
            organization_id=owner_id(org),
            is_deleted=False,
        )
        return _start_node_remove_locked(
            org=org,
            node=locked_node,
            user=user,
            force=force,
            keep_data=keep_data,
            triggered_by_task_id=triggered_by_task_id,
            triggered_by_task_attempt=triggered_by_task_attempt,
        )


def _start_node_remove_locked(
    *,
    org: Organization | None,
    node: Node,
    user=None,
    force: bool,
    keep_data: bool,
    triggered_by_task_id: int | None,
    triggered_by_task_attempt: int,
) -> dict[str, Any]:
    """Run authoritative node-remove preflight while holding the node fence."""
    if node.role not in (NodeRole.AGENT, NodeRole.PROXY, NodeRole.GATEWAY):
        raise NodeLifecycleError("Only enrolled agents support remote removal.", code="role_not_managed")

    if node.installation_mode == Node.InstallationMode.ACCOUNT:
        raise NodeLifecycleError(
            "specified-user continuous protection requires a local administrator command for uninstall",
            code="local_admin_required",
        )

    if node.role == NodeRole.AGENT:
        from apps.source.services.internal.source_operation_fence import (
            assert_source_product_operation_allowed,
        )

        try:
            assert_source_product_operation_allowed(
                organization_id=owner_id(org),
                source_type="agent",
                source_ref_id=node.id,
                allowed_task_id=triggered_by_task_id,
            )
        except ValidationError as exc:
            raise NodeLifecycleError(
                "Backup source has an active Reset or Deregistration operation.",
                code="source_operation_in_progress",
            ) from exc

        from apps.protection.models import SnapshotUsageLease

        snapshot_usage_active = SnapshotUsageLease.objects.filter(
            organization_id=owner_id(org),
            snapshot__organization_id=owner_id(org),
            snapshot__source_type__in={"agent", "host"},
            snapshot__source_ref_id=node.id,
        ).exists()
        if snapshot_usage_active:
            raise NodeLifecycleError(
                "A backup snapshot is currently in use by a Restore or Chat preparation.",
                code="snapshot_in_use",
            )

    active = _active_lifecycle_task(org=org, node=node)
    if active is not None:
        raise NodeLifecycleError(
            "Node already has an active lifecycle operation.",
            code="lifecycle_in_progress",
        )

    assert_node_available_for_removal(node=node)

    if node.role == NodeRole.PROXY:
        from apps.node.services.internal.bindings import collect_proxy_bindings

        bindings = collect_proxy_bindings(
            organization_id=owner_id(org),
            proxy_id=node.id,
        )
        if not bindings.is_empty():
            raise NodeLifecycleError(
                "Proxy has bound resources. Replace or remove them before deleting the Proxy.",
                code="proxy_has_bindings",
                blockers=[
                    {
                        "code": "proxy_has_bindings",
                        "detail": "Proxy bindings cannot be bypassed by Force Cleanup.",
                        "bound": bindings.to_payload(),
                    }
                ],
            )

    if not force:
        require_uninstall_capability(node)
        capability_error = None
    else:
        capability_error = uninstall_readiness_error(node)
    if capability_error is not None and capability_error.code == "node_offline":
        result = _force_purge_without_remote_uninstall(
            org=org,
            node=node,
            user=user,
            reason_code="agent_offline",
            reason_detail="Remote uninstall was not executed because the Agent was offline.",
            defer_control_plane_purge=triggered_by_task_id is not None,
        )
        result.update(
            {
                "operation_id": f"offline-remove:{node.id}",
                "phase": (
                    "awaiting_parent_finalize"
                    if result.get("control_plane_purge_deferred")
                    else "offline_purged"
                ),
                "offline": True,
            }
        )
        return result

    if capability_error is not None:
        return _force_purge_without_remote_uninstall(
            org=org,
            node=node,
            user=user,
            reason_code=capability_error.code,
            reason_detail=f"{capability_error} Remote uninstall was not attempted.",
            defer_control_plane_purge=triggered_by_task_id is not None,
        )

    uninstall_payload: dict[str, Any] = {
        "keep_data": bool(keep_data),
        "force_cleanup": bool(force),
    }
    if triggered_by_task_id:
        uninstall_payload["source_unregister_task_id"] = int(
            triggered_by_task_id
        )
        uninstall_payload["source_unregister_attempt"] = max(
            0,
            int(triggered_by_task_attempt),
        )
    handle = run_agent_task_async(
        org=org,
        **({"platform": True} if org is None else {}),
        node_id=node.id,
        kind="agent.uninstall",
        payload=uninstall_payload,
        correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
        correlation_id=_correlation_id(node_id=node.id, kind=LIFECYCLE_KIND_REMOVE),
    )
    from apps.node.services.internal.uninstall_completion import (
        attach_uninstall_completion,
    )

    task = attach_uninstall_completion(task=handle.task)
    logger.info(
        "node lifecycle dispatch kind=%s node_id=%s task_id=%s offline=%s",
        LIFECYCLE_KIND_REMOVE,
        node.id,
        task.id,
        False,
    )
    return {
        "operation_id": str(task.id),
        "task_id": str(task.id),
        "node_id": node.id,
        "kind": LIFECYCLE_KIND_REMOVE,
        "state": "removing",
        "phase": "dispatching",
        "offline": False,
        "force": bool(force),
    }


def preview_batch_operations(
    *,
    org: Organization | None,
    node_ids: list[int],
    kind: str,
) -> dict[str, Any]:
    if kind not in {LIFECYCLE_KIND_UPGRADE, LIFECYCLE_KIND_REMOVE}:
        raise NodeLifecycleError("Unsupported lifecycle kind.", code="invalid_kind")

    nodes = list(
        Node.objects.filter(
            organization_id=owner_id(org),
            pk__in=node_ids,
            is_deleted=False,
        ).order_by("name", "id")
    )
    found_ids = {node.id for node in nodes}
    missing = [node_id for node_id in node_ids if node_id not in found_ids]

    eligible: list[dict[str, Any]] = []
    skipped_offline: list[dict[str, Any]] = []
    skipped_workload: list[dict[str, Any]] = []
    skipped_in_progress: list[dict[str, Any]] = []
    skipped_not_upgradeable: list[dict[str, Any]] = []
    skipped_proxy_bound: list[dict[str, Any]] = []
    skipped_disk_full: list[dict[str, Any]] = []

    for node in nodes:
        item = {"node_id": node.id, "name": node.name}
        if _active_lifecycle_task(org=org, node=node):
            skipped_in_progress.append({**item, "reason": "lifecycle_in_progress"})
            continue

        if node.installation_mode == Node.InstallationMode.ACCOUNT:
            skipped_not_upgradeable.append(
                {
                    **item,
                    "reason": "local_admin_required",
                    "message": (
                        "specified-user continuous protection requires a local "
                        "administrator command for uninstall or upgrade"
                    ),
                }
            )
            continue

        blockers = (
            get_node_remove_blockers(node=node)
            if kind == LIFECYCLE_KIND_REMOVE
            else get_node_workload_blockers(node=node)
        )
        if blockers:
            skipped_workload.append(
                {
                    **item,
                    "reason": "node_workload_active",
                    "blockers": [b.to_payload() for b in blockers],
                }
            )
            continue

        if kind == LIFECYCLE_KIND_UPGRADE:
            if node.availability != Node.Availability.ONLINE or not agent_ws_routable(agent_id=node.id):
                skipped_offline.append({**item, "reason": "offline"})
                continue
            # Host-wide inventory is stale and may describe unrelated volumes.
            # The Agent checks its actual upgrade paths before stopping service.
            try:
                target_version = validate_agent_upgrade(node=node)
            except Exception as exc:
                code = getattr(exc, "code", "not_upgradeable")
                if code == "node_offline":
                    skipped_offline.append({**item, "reason": "offline"})
                else:
                    skipped_not_upgradeable.append(
                        {**item, "reason": code, "message": str(exc)}
                    )
                continue
            eligible.append({**item, "target_version": target_version})
            continue

        if kind == LIFECYCLE_KIND_REMOVE:
            capability_error = uninstall_readiness_error(node)
            unsupported = (
                capability_error is not None
                and capability_error.code == "agent_upgrade_required"
            )
            item.update(
                {
                    "agent_version": _node_installed_version(node),
                    "required_capabilities": [REQUIRED_UNINSTALL_CAPABILITY],
                    "missing_capabilities": (
                        []
                        if not unsupported
                        else [REQUIRED_UNINSTALL_CAPABILITY]
                    ),
                    "upgrade_required": unsupported,
                    "capabilities_ready": capability_error is None or unsupported,
                    "capability_error": capability_error.code if capability_error else "",
                }
            )
            if node.role == NodeRole.PROXY:
                from apps.node.services.internal.bindings import collect_proxy_bindings

                bindings = collect_proxy_bindings(
                    organization_id=owner_id(org),
                    proxy_id=node.id,
                )
                if not bindings.is_empty():
                    skipped_proxy_bound.append({**item, "reason": "proxy_has_bindings"})
                    continue
            if not agent_ws_routable(agent_id=node.id):
                eligible.append({**item, "offline": True})
            else:
                eligible.append({**item, "offline": False})
            continue

    return {
        "kind": kind,
        "requested": len(node_ids),
        "eligible": eligible,
        "skipped_offline": skipped_offline,
        "skipped_workload": skipped_workload,
        "skipped_in_progress": skipped_in_progress,
        "skipped_not_upgradeable": skipped_not_upgradeable,
        "skipped_proxy_bound": skipped_proxy_bound,
        "skipped_disk_full": skipped_disk_full,
        "missing_node_ids": missing,
        "max_concurrent": node_conf.LIFECYCLE_MAX_CONCURRENT,
    }


def enrich_node_row(*, org: Organization | None, node: Node, user=None) -> dict[str, Any]:
    """Read-only lifecycle/workload enrichment for console list (no side effects)."""
    lifecycle = None if node.is_deleted else compute_node_lifecycle(org=org, node=node)
    workload = None if node.is_deleted else node_workload_payload(node=node)
    return {
        "lifecycle": lifecycle,
        "workload": workload,
    }
