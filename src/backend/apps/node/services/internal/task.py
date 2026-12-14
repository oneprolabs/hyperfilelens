"""
NodeTask write path: create, deliver, progress, complete, and watchdog sweep.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import redis
from channels.exceptions import ChannelFull, InvalidChannelLayerError, MessageTooLarge
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from common.errors import AppError

from apps.iam.models import Organization
from apps.node import conf as node_conf
from apps.node.models import Node, NodeTask
from apps.node.models.base import NodeRole
from apps.node.services.internal import redis_store
from apps.node.services.internal.agent_log import task_log_context
from apps.node.services.internal.executor_evidence import has_executor_exit_result, restart_exit_unconfirmed
from apps.node.services.internal.repository_cache_policy import (
    attach_node_kopia_cache_policy,
)
from apps.storage.crypto import decrypt_text, encrypt_text
from apps.storage.services.internal.repository_provider import (
    RepositoryAgentUpgradeRequired,
)

if TYPE_CHECKING:
    from apps.task.models import Task

logger = logging.getLogger(__name__)

_ACTIVE_STATUSES = (NodeTask.Status.PENDING, NodeTask.Status.RUNNING)
_TERMINAL_STATUSES = frozenset(
    {
        NodeTask.Status.SUCCESS,
        NodeTask.Status.FAILED,
        NodeTask.Status.TIMEOUT,
        NodeTask.Status.CANCELED,
    },
)
_TASK_COMMAND_ACK_CAPABILITY = "task_command_ack_v1"
_DELIVERY_SECRET_KEY = "_delivery_secret"
_DELIVERY_PROTOCOL_KEY = "_delivery_protocol"
_DELIVERY_PROTOCOL_ACK = "command_ack_v1"
_DELIVERY_PROTOCOL_LEGACY = "legacy"
REPOSITORY_WRITE_BUDGET_GATE = "_repository_write_budget_gate"
_DOWNLINK_ERRORS = (
    AppError,
    RuntimeError,
    OSError,
    PermissionDenied,
    ValidationError,
    redis.RedisError,
    ChannelFull,
    InvalidChannelLayerError,
    MessageTooLarge,
)
_DURABLE_REPOSITORY_STOP_CORRELATIONS = (
    "protection.backup", "restore.repository_server", "protection.target_validation",
)
_ACK_DURABLE_TASKS = frozenset(
    {
        ("protection.backup", "backup.run"),
        ("protection.backup", "backup.snapshot.create"),
        *((correlation, "repository.server.stop") for correlation in _DURABLE_REPOSITORY_STOP_CORRELATIONS),
        ("protection.backup.policy_prepare", "repository.policy.apply"),
        ("protection.snapshot_delete", "snapshot.delete"),
        ("protection.backup_config_reset", "snapshot.delete"),
        ("source.connection_probe", "nas.test"),
        ("storage.repository_health", "repo.status"),
        ("repository_create", "repo.initialize"),
        ("protection.backup_config", "repo.initialize"),
    }
)
_LIFECYCLE_PRE_DISPATCH_KINDS = frozenset({"agent.upgrade", "agent.uninstall"})


@dataclass(frozen=True)
class DispatchResult:
    task: NodeTask


class _RouteState(StrEnum):
    ONLINE = "online"
    RECONNECTING = "reconnecting"
    OFFLINE = "offline"


def protect_task_delivery_payload(
    *,
    delivery_payload: dict[str, Any],
    persisted_payload: dict[str, Any],
) -> dict[str, Any]:
    """Persist a redeliverable payload without storing its plaintext form."""

    encoded = json.dumps(
        delivery_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    protected = dict(persisted_payload)
    protected[_DELIVERY_SECRET_KEY] = {
        "alg": "fernet-json-v1",
        "ciphertext": encrypt_text(encoded),
    }
    return protected


def _resolve_task_delivery_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    envelope = payload.get(_DELIVERY_SECRET_KEY)
    if envelope is None:
        return None
    if not isinstance(envelope, dict) or envelope.get("alg") != "fernet-json-v1":
        raise RuntimeError("agent task delivery envelope is invalid")
    try:
        decoded = json.loads(decrypt_text(str(envelope.get("ciphertext") or "")))
    except Exception as exc:
        raise RuntimeError("agent task delivery envelope cannot be decrypted") from exc
    if not isinstance(decoded, dict):
        raise RuntimeError("agent task delivery envelope is invalid")
    return decoded


def _watchdog_deadline(*, from_time: datetime | None = None) -> datetime:
    base = from_time or timezone.now()
    return base + timezone.timedelta(seconds=node_conf.TASK_WATCHDOG_SECONDS)


def _protection_backup_watchdog_deadline(
    *, from_time: datetime | None = None
) -> datetime:
    from apps.protection import conf as protection_conf

    base = from_time or timezone.now()
    return base + timezone.timedelta(
        seconds=protection_conf.PROTECTION_BACKUP_ACTIVITY_LEASE_SECONDS
    )


def _lifecycle_detached_watchdog_deadline(
    *, from_time: datetime | None = None
) -> datetime:
    base = from_time or timezone.now()
    return base + timezone.timedelta(
        seconds=node_conf.LIFECYCLE_DETACHED_TIMEOUT_SECONDS
    )


def _is_protection_backup_task(task: NodeTask) -> bool:
    from apps.protection import conf as protection_conf

    return (
        task.correlation_type == protection_conf.PROTECTION_BACKUP_CORRELATION_TYPE
        and task.kind in protection_conf.PROTECTION_BACKUP_NODE_TASK_KINDS
    )


def _is_restore_task(*, correlation_type: str, kind: str) -> bool:
    return correlation_type == "restore.record" and kind in {
        "restore.run",
        "kopia.restore",
    }


def _restore_watchdog_deadline(*, from_time: datetime | None = None) -> datetime:
    from apps.restore import conf as restore_conf

    base = from_time or timezone.now()
    return base + timezone.timedelta(seconds=restore_conf.ACTIVITY_LEASE_SECONDS)


def _is_insight_snapshot_operation(*, correlation_type: str, kind: str) -> bool:
    return (
        (
            correlation_type == "lens_bridge.snapshot_browse"
            and kind == "lens.snapshot.browse"
        )
        or (
            correlation_type == "lens_bridge.scope_resolve"
            and kind == "lens.snapshot.scope.resolve"
        )
    )


def _insight_snapshot_operation_watchdog_deadline(
    *, from_time: datetime | None = None
) -> datetime:
    base = from_time or timezone.now()
    return base + timezone.timedelta(
        seconds=max(1, node_conf.INSIGHT_SNAPSHOT_OPERATION_WATCHDOG_SECONDS)
    )


def _is_source_nas_probe(*, correlation_type: str, kind: str) -> bool:
    return correlation_type == "source.connection_probe" and kind == "nas.test"


def _is_repository_initialize_task(*, correlation_type: str, kind: str) -> bool:
    return kind == "repo.initialize" and correlation_type in {
        "repository_create",
        "protection.backup_config",
        "storage_repository",
    }


def _source_nas_probe_deadline(*, accepted_at: datetime) -> datetime:
    return accepted_at + timezone.timedelta(
        seconds=max(1, node_conf.SOURCE_NAS_PROBE_EXECUTION_TIMEOUT_SECONDS)
    )


def _source_nas_probe_started_at(*, task: NodeTask, fallback: datetime) -> datetime:
    """Return the probe's immutable execution start for old and new Agents."""
    return (
        task.accepted_at
        or task.dispatched_at
        or task.last_progress_at
        or task.created_at
        or fallback
    )


def _node_capabilities(node: Node) -> set[str]:
    metadata = node.metadata if isinstance(node.metadata, dict) else {}
    inventory = metadata.get("inventory")
    inventory = inventory if isinstance(inventory, dict) else {}
    values = inventory.get("capabilities", metadata.get("capabilities", []))
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {str(value or "").strip() for value in values if str(value or "").strip()}


def task_uses_command_ack(task: NodeTask) -> bool:
    """Return the immutable delivery protocol selected for this task.

    Agent capabilities may disappear temporarily during reconnects or change
    after an upgrade.  Once a command has been sent with durable ACK semantics,
    its PostgreSQL record must retain those semantics for reconciliation.
    """
    if (task.correlation_type, task.kind) not in _ACK_DURABLE_TASKS:
        return False
    result = task.result if isinstance(task.result, dict) else {}
    selected = str(result.get(_DELIVERY_PROTOCOL_KEY) or "")
    if selected == _DELIVERY_PROTOCOL_ACK:
        return True
    if selected == _DELIVERY_PROTOCOL_LEGACY:
        return False
    # Backward compatibility for ACK commands dispatched before protocol
    # selection was persisted. Legacy commands transition to RUNNING in the
    # same write as their first delivery, so a dispatched PENDING task is ACK.
    if (
        task.status == NodeTask.Status.PENDING
        and task.accepted_at is None
        and task.delivery_attempt_count > 0
    ):
        return True
    return _TASK_COMMAND_ACK_CAPABILITY in _node_capabilities(task.node)


def _persist_delivery_protocol(*, task: NodeTask) -> bool:
    """Select the delivery protocol once and persist it without a migration."""
    if (task.correlation_type, task.kind) not in _ACK_DURABLE_TASKS:
        return False
    with transaction.atomic():
        locked = (
            NodeTask.objects.select_for_update().select_related("node").get(pk=task.pk)
        )
        task.status = locked.status
        task.accepted_at = locked.accepted_at
        task.cancel_requested_at = locked.cancel_requested_at
        if (
            locked.status != NodeTask.Status.PENDING
            or locked.accepted_at is not None
            or locked.cancel_requested_at is not None
        ):
            task.result = locked.result
            return False
        result = dict(locked.result or {})
        selected = str(result.get(_DELIVERY_PROTOCOL_KEY) or "")
        if selected not in {_DELIVERY_PROTOCOL_ACK, _DELIVERY_PROTOCOL_LEGACY}:
            uses_ack = (
                locked.delivery_attempt_count > 0
                or _TASK_COMMAND_ACK_CAPABILITY in _node_capabilities(locked.node)
            )
            selected = _DELIVERY_PROTOCOL_ACK if uses_ack else _DELIVERY_PROTOCOL_LEGACY
            result[_DELIVERY_PROTOCOL_KEY] = selected
            locked.result = result
            if uses_ack or _is_durable_repository_stop(locked):
                locked.watchdog_deadline_at = timezone.now() + timezone.timedelta(
                    seconds=max(1, node_conf.TASK_COMMAND_ACK_MAX_AGE_SECONDS)
                )
                update_fields = ["result", "watchdog_deadline_at", "updated_at"]
            else:
                update_fields = ["result", "updated_at"]
            locked.save(update_fields=update_fields)
        task.result = locked.result
        task.watchdog_deadline_at = locked.watchdog_deadline_at
        task.delivery_attempt_count = locked.delivery_attempt_count
        return selected == _DELIVERY_PROTOCOL_ACK


def _substantive_backup_progress(progress: dict[str, Any] | None) -> bool:
    if not isinstance(progress, dict) or not progress:
        return False
    for key in ("hashed_bytes", "uploaded_bytes", "kopia_percent", "percent"):
        if progress.get(key) not in (None, ""):
            return True
    phase = (
        str(progress.get("kopia_phase") or progress.get("phase") or "").strip().lower()
    )
    return phase in {
        "hashing",
        "uploading",
        "restoring",
        "snapshot_created",
        "restore_completed",
        "repository_ready",
        "snapshot_start",
        "kopia_snapshot",
        "kopia_transfer",
    }


def _initial_watchdog_deadline(
    *,
    correlation_type: str,
    from_time: datetime | None = None,
    kind: str = "",
    payload: dict | None = None,
) -> datetime:
    health_budget = (payload or {}).get("health_timeout_seconds")
    if (
        correlation_type in {"storage.repository_health", "storage_repository"}
        and kind == "repo.status"
        and isinstance(health_budget, int)
        and health_budget > 0
    ):
        return (from_time or timezone.now()) + timezone.timedelta(
            seconds=max(node_conf.TASK_WATCHDOG_SECONDS, health_budget + 60),
        )
    if _is_insight_snapshot_operation(
        correlation_type=correlation_type,
        kind=kind,
    ):
        return _insight_snapshot_operation_watchdog_deadline(from_time=from_time)
    if _is_restore_task(correlation_type=correlation_type, kind=kind):
        return _restore_watchdog_deadline(from_time=from_time)
    if _is_repository_initialize_task(
        correlation_type=correlation_type,
        kind=kind,
    ):
        base = from_time or timezone.now()
        return base + timezone.timedelta(
            seconds=max(1, node_conf.REPOSITORY_INITIALIZE_WATCHDOG_SECONDS)
        )
    if correlation_type == node_conf.PATH_SIZE_CORRELATION_TYPE and kind == "path.size":
        base = from_time or timezone.now()
        return base + timezone.timedelta(
            seconds=max(1, node_conf.PATH_SIZE_WATCHDOG_SECONDS)
        )
    if _is_source_nas_probe(correlation_type=correlation_type, kind=kind):
        return _source_nas_probe_deadline(accepted_at=from_time or timezone.now())
    if correlation_type in {
        "source.connection_probe",
        "storage.repository_health",
    }:
        base = from_time or timezone.now()
        return base + timezone.timedelta(
            seconds=max(1, node_conf.AUTOMATIC_PROBE_WATCHDOG_SECONDS)
        )
    if (
        correlation_type
        in {
            "protection.snapshot_delete",
            "protection.backup_config_reset",
        }
        and kind == "snapshot.delete"
    ):
        base = from_time or timezone.now()
        return base + timezone.timedelta(
            seconds=max(1, node_conf.SNAPSHOT_DELETE_WATCHDOG_SECONDS)
        )
    if correlation_type == node_conf.LIFECYCLE_CORRELATION_TYPE:
        return _lifecycle_detached_watchdog_deadline(from_time=from_time)
    from apps.protection import conf as protection_conf

    if (
        correlation_type == protection_conf.PROTECTION_BACKUP_CORRELATION_TYPE
        and kind in protection_conf.PROTECTION_BACKUP_NODE_TASK_KINDS
    ):
        return _protection_backup_watchdog_deadline(from_time=from_time)
    if (
        correlation_type
        == protection_conf.PROTECTION_BACKUP_POLICY_PREPARE_CORRELATION_TYPE
        and kind == "repository.policy.apply"
    ):
        return _protection_backup_watchdog_deadline(from_time=from_time)
    return _watchdog_deadline(from_time=from_time)


def _is_lifecycle_correlated_task(task: NodeTask) -> bool:
    return task.correlation_type == node_conf.LIFECYCLE_CORRELATION_TYPE


def _task_has_detached_marker(task: NodeTask) -> bool:
    if not _is_lifecycle_correlated_task(task):
        return False
    result = task.result if isinstance(task.result, dict) else {}
    if str(result.get("mode") or "").strip() == "local_detached":
        return True
    progress = result.get("last_progress")
    if isinstance(progress, dict):
        return str(progress.get("mode") or "").strip() == "local_detached"
    return False


_UPGRADE_DOWNLOAD_PROGRESS_CAPABILITY = "agent_upgrade_download_progress_v1"


def _uses_upgrade_download_progress(task: NodeTask) -> bool:
    if (
        task.correlation_type != node_conf.LIFECYCLE_CORRELATION_TYPE
        or task.kind != "agent.upgrade"
    ):
        return False
    result = task.result if isinstance(task.result, dict) else {}
    progress = result.get("last_progress")
    if _download_snapshot(progress if isinstance(progress, dict) else None) is not None:
        # Once this task has emitted the new schema, keep its bounded watchdog
        # semantics even if inventory is temporarily incomplete during upgrade.
        return True
    return _UPGRADE_DOWNLOAD_PROGRESS_CAPABILITY in _node_capabilities(task.node)


def _download_snapshot(progress: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(progress, dict) or str(progress.get("phase") or "") != "download":
        return None
    download = progress.get("download")
    return download if isinstance(download, dict) else None


def _download_progress_advanced(
    *, incoming: dict[str, Any] | None, existing: dict[str, Any] | None
) -> bool:
    current = _download_snapshot(incoming)
    if current is None:
        return False
    previous = _download_snapshot(existing)
    if previous is None:
        return True
    try:
        current_bytes = int(current.get("downloaded_bytes") or 0)
        previous_bytes = int(previous.get("downloaded_bytes") or 0)
        current_attempt = int(current.get("attempt") or 0)
        previous_attempt = int(previous.get("attempt") or 0)
    except (TypeError, ValueError):
        return False
    return (
        current_bytes > previous_bytes
        or current_attempt > previous_attempt
        or str(current.get("state") or "") != str(previous.get("state") or "")
    )


def _should_apply_progress_update(
    *,
    task: NodeTask,
    incoming: dict[str, Any],
    existing: dict[str, Any] | None,
) -> bool:
    """Ignore generic agent heartbeats once substantive Kopia progress exists."""
    if not _is_protection_backup_task(task):
        return True
    if isinstance(existing, dict):
        incoming_seq = incoming.get("progress_sequence")
        existing_seq = existing.get("progress_sequence")
        if (isinstance(incoming_seq, int) and isinstance(existing_seq, int)
                and incoming_seq > 0 and existing_seq > 0 and incoming_seq <= existing_seq):
            return False
    if _substantive_backup_progress(incoming):
        return True
    if not isinstance(existing, dict) or not _substantive_backup_progress(existing):
        return True
    return False


def _merge_progress_into_result(
    *,
    task: NodeTask,
    progress: dict[str, Any],
    merged: dict[str, Any],
    now: datetime,
) -> None:
    existing = merged.get("last_progress")
    if not _should_apply_progress_update(
        task=task,
        incoming=progress,
        existing=existing if isinstance(existing, dict) else None,
    ):
        return
    merged["last_progress"] = progress
    task._progress_update_applied = True
    mode = str(progress.get("mode") or "").strip()
    if mode != "local_detached":
        return
    merged["mode"] = mode
    target = str(progress.get("target_version") or "").strip()
    if target:
        merged["target_version"] = target
    if not merged.get("detached_at"):
        merged["detached_at"] = now.isoformat()


def _apply_detached_running_state(
    *, task: NodeTask, merged: dict[str, Any], now: datetime
) -> list[str]:
    extra_fields: list[str] = []
    if str(merged.get("mode") or "").strip() != "local_detached":
        return extra_fields
    if not merged.get("detached_at"):
        merged["detached_at"] = now.isoformat()
        extra_fields.append("result")
    task.watchdog_deadline_at = _lifecycle_detached_watchdog_deadline(from_time=now)
    task.last_progress_at = now
    extra_fields.extend(["watchdog_deadline_at", "last_progress_at"])
    return extra_fields


def _send_task_command(*, task: NodeTask) -> None:
    from apps.node.ws.downlink import send_task_command

    send_task_command(task=task)


def _node_ws_routable(*, node_id: int) -> bool:
    ws_instance = redis_store.get_agent_location(agent_id=node_id)
    if not ws_instance:
        return False
    client = redis_store.get_redis()
    if client is None:
        return True
    try:
        return bool(client.exists(redis_store.ws_alive_key(ws_instance)))
    except redis.RedisError as exc:
        logger.warning(
            "failed to read Agent WebSocket lease node_id=%s: %s", node_id, exc
        )
        return False


def _last_seen_within_task_route_grace(node: Node) -> bool:
    if not node.last_seen_at:
        return False
    grace = timezone.timedelta(
        seconds=max(0, int(node_conf.NODE_RECONNECT_GRACE_SECONDS))
    )
    return timezone.now() - node.last_seen_at < grace


def _task_within_route_grace(task: NodeTask) -> bool:
    grace = timezone.timedelta(
        seconds=max(0, int(node_conf.TASK_ROUTE_RECONNECT_GRACE_SECONDS))
    )
    return timezone.now() - task.created_at < grace


def _is_pre_dispatch_lifecycle_task(task: NodeTask) -> bool:
    """Return whether a lifecycle command is still safe to retry.

    Before the command is sent, retrying after a short WebSocket flap cannot
    duplicate an Agent operation.  Once delivery starts, detached upgrade and
    uninstall commands must retain their existing fail-closed semantics.
    """
    return (
        task.correlation_type == node_conf.LIFECYCLE_CORRELATION_TYPE
        and task.kind in _LIFECYCLE_PRE_DISPATCH_KINDS
        and task.dispatched_at is None
        and task.accepted_at is None
        and task.delivery_attempt_count == 0
    )


def _capture_upgrade_session_baseline(*, task: NodeTask) -> None:
    """Persist the route session immediately before dispatching an upgrade."""
    if (
        task.correlation_type != node_conf.LIFECYCLE_CORRELATION_TYPE
        or task.kind != "agent.upgrade"
    ):
        return
    payload = task.payload if isinstance(task.payload, dict) else {}
    session_id = redis_store.get_agent_session(agent_id=task.node_id)
    if not session_id:
        # Keep a baseline captured at task creation when Redis is temporarily
        # unavailable at dispatch time; verification will fail closed if it
        # cannot establish a trustworthy session transition.
        return
    if str(payload.get("pre_upgrade_session_id") or "").strip() == session_id:
        return
    updated = NodeTask.objects.filter(
        pk=task.pk,
        status=NodeTask.Status.PENDING,
        accepted_at__isnull=True,
        dispatched_at__isnull=True,
    ).update(
        payload={**payload, "pre_upgrade_session_id": session_id},
        updated_at=timezone.now(),
    )
    if updated:
        task.payload = {**payload, "pre_upgrade_session_id": session_id}


def _node_route_state(*, task: NodeTask) -> _RouteState:
    node = task.node
    if node.role not in (NodeRole.AGENT, NodeRole.PROXY):
        return _RouteState.ONLINE
    if redis_store.ws_recovery_hold_active():
        return _RouteState.RECONNECTING
    if _node_ws_routable(node_id=node.id):
        return _RouteState.ONLINE
    # A lifecycle command has not reached the Agent yet.  Keep it pending for
    # the existing 30-second route grace even if the node status projection has
    # already crossed from Online to Offline during a brief reconnect flap.
    if _is_pre_dispatch_lifecycle_task(task) and _task_within_route_grace(task):
        return _RouteState.RECONNECTING
    if (
        node.availability == Node.Availability.ONLINE
        and _last_seen_within_task_route_grace(node)
        and _task_within_route_grace(task)
    ):
        return _RouteState.RECONNECTING
    return _RouteState.OFFLINE


def _sync_task_info(task: NodeTask) -> None:
    try:
        redis_store.set_task_info(
            task_id=str(task.id),
            data={
                "task_id": str(task.id),
                "status": task.status,
                "node_id": task.node_id,
                "kind": task.kind,
                "correlation_type": task.correlation_type,
                "correlation_id": task.correlation_id,
                "last_progress_at": (
                    task.last_progress_at.isoformat() if task.last_progress_at else None
                ),
                "accepted_at": (
                    task.accepted_at.isoformat() if task.accepted_at else None
                ),
                "last_delivery_at": (
                    task.last_delivery_at.isoformat() if task.last_delivery_at else None
                ),
                "delivery_attempt_count": task.delivery_attempt_count,
                "watchdog_deadline_at": task.watchdog_deadline_at.isoformat(),
                "result": task.result,
                "last_error": task.last_error,
            },
        )
    finally:
        project_node_lifecycle_task(node_task=task)


def _upgrade_node_status(*, node_task: NodeTask) -> str:
    from .node_upgrade_recovery import upgrade_recovery_verified

    if node_task.status == NodeTask.Status.SUCCESS:
        return Node.Status.ACTIVE
    if upgrade_recovery_verified(node_task):
        return Node.Status.ACTIVE
    if node_task.status not in {NodeTask.Status.PENDING, NodeTask.Status.RUNNING}:
        return Node.Status.UPGRADE_FAILED
    if node_task.status == NodeTask.Status.PENDING:
        return Node.Status.UPGRADING

    result = node_task.result if isinstance(node_task.result, dict) else {}
    progress = result.get("last_progress")
    detached = str(result.get("mode") or "").strip() == "local_detached" or (
        isinstance(progress, dict)
        and str(progress.get("mode") or "").strip() == "local_detached"
    )
    if not detached:
        return Node.Status.UPGRADING
    if result.get("verify_started_at"):
        return Node.Status.VERIFYING
    if result.get("reconnect_session_id") or result.get("inventory_session_id"):
        return Node.Status.VERIFICATION_PENDING
    return Node.Status.RESTARTING


def _update_node_lifecycle_status(*, node_id: int, status: str) -> None:
    Node.objects.filter(pk=node_id).exclude(status=status).update(status=status)
    # Always refresh the read model.  The Node row may already contain the
    # expected status while the Backup Wizard projection is stale (for
    # example after a worker restart or a missed transaction callback).
    _sync_agent_source_pipeline_status(node_id=node_id)


def project_node_lifecycle_task(
    *,
    node_task: NodeTask,
    status_override: str | None = None,
) -> None:
    """Project lifecycle task progress into the persisted Node state machine."""
    payload = node_task.payload if isinstance(node_task.payload, dict) else {}
    if node_task.correlation_type != node_conf.LIFECYCLE_CORRELATION_TYPE:
        return
    if node_task.kind == "agent.upgrade":
        try:
            from apps.node.services.internal.node_lifecycle_task import (
                sync_node_upgrade_operation_task,
            )

            sync_node_upgrade_operation_task(node_task=node_task)
        except Exception:
            logger.exception(
                "failed to project node upgrade task node_task_id=%s",
                node_task.pk,
            )
    latest_id = (
        NodeTask.objects.filter(
            node_id=node_task.node_id,
            correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE,
            kind__in=("agent.upgrade", "agent.uninstall"),
        )
        .order_by("-created_at", "-pk")
        .values_list("pk", flat=True)
        .first()
    )
    if latest_id != node_task.pk:
        return
    if node_task.kind == "agent.upgrade":
        from .node_upgrade_recovery import (
            is_reconnect_timeout_upgrade,
            project_reconnect_timeout_upgrade,
        )

        if is_reconnect_timeout_upgrade(node_task):
            # The parent-task sync above owns only its own transaction when
            # this function is called standalone. Recheck under the Node fence
            # rather than relying on those already-released locks or this
            # caller's possibly stale terminal-task snapshot.
            project_reconnect_timeout_upgrade(node_task=node_task)
            return
        _update_node_lifecycle_status(
            node_id=node_task.node_id,
            status=status_override or _upgrade_node_status(node_task=node_task),
        )
        return
    if node_task.kind != "agent.uninstall":
        return
    status = status_override or (
        Node.Status.REMOVING
        if node_task.status in {NodeTask.Status.PENDING, NodeTask.Status.RUNNING}
        else Node.Status.CLEANING_UP
        if node_task.status == NodeTask.Status.SUCCESS
        else Node.Status.DEREGISTRATION_FAILED
    )
    _update_node_lifecycle_status(node_id=node_task.node_id, status=status)
    if payload.get("source_unregister_task_id"):
        return
    try:
        from apps.node.services.internal.node_lifecycle_task import (
            sync_node_remove_operation_task,
        )

        sync_node_remove_operation_task(node_task=node_task)
    except Exception:
        logger.exception(
            "failed to project node lifecycle task node_task_id=%s",
            node_task.pk,
        )


def _sync_agent_source_pipeline_status(*, node_id: int) -> None:
    """Refresh the Backup Wizard read model after a Node lifecycle transition."""
    node = Node.objects.filter(
        pk=node_id, role=NodeRole.AGENT, is_deleted=False
    ).first()
    if node is None:
        return
    try:
        from apps.source.services.internal.source_pipeline import (
            sync_pipeline_projection,
        )

        sync_pipeline_projection(
            organization_id=node.organization_id,
            source_kind="agent",
            ref_id=node.id,
        )
    except Exception:
        logger.warning(
            "agent source pipeline status projection failed node_id=%s",
            node_id,
            exc_info=True,
        )


def _terminal_stream_message(task: NodeTask) -> dict[str, Any]:
    return {
        "task_id": str(task.id),
        "status": task.status,
        "result": task.result,
        "error": task.last_error,
    }


def _schedule_agent_task_redelivery(*, task: NodeTask) -> None:
    from apps.node.tasks.node_task import redeliver_agent_task

    redeliver_agent_task.apply_async(
        kwargs={"task_id": str(task.id)},
        countdown=1,
    )


def _delivery_diagnostic_error_code(reason: str) -> str:
    normalized_reason = reason.lower()
    if "reconnecting" in normalized_reason:
        return "AGENT_CONNECTION_UNSTABLE"
    if "not routable" in normalized_reason or (
        "agent" in normalized_reason and "unavailable" in normalized_reason
    ):
        return "AGENT_UNAVAILABLE"
    return "AGENT_DELIVERY_FAILED"


def _without_delivery_runtime_state(result: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(result or {})
    if merged.get("diagnostic_error_code") in {
        "AGENT_CONNECTION_UNSTABLE",
        "AGENT_UNAVAILABLE",
        "AGENT_DELIVERY_FAILED",
    }:
        merged.pop("diagnostic_error_code", None)
    merged.pop(_DELIVERY_PROTOCOL_KEY, None)
    merged.pop(REPOSITORY_WRITE_BUDGET_GATE, None)
    return merged


def _mark_task_reconnecting(*, task: NodeTask) -> NodeTask:
    task.refresh_from_db()
    if task.status != NodeTask.Status.PENDING:
        _sync_task_info(task)
        return task
    result = dict(task.result or {})
    result["diagnostic_error_code"] = "AGENT_CONNECTION_UNSTABLE"
    updated = NodeTask.objects.filter(
        pk=task.pk, status=NodeTask.Status.PENDING, cancel_requested_at__isnull=True,
    ).update(
        last_error="agent websocket is reconnecting",
        result=result,
        updated_at=timezone.now(),
    )
    task.refresh_from_db()
    if updated == 0 or task.status != NodeTask.Status.PENDING:
        _sync_task_info(task)
        return task
    _sync_task_info(task)
    # Durable ACK commands are retried by the coalesced PostgreSQL
    # reconciliation sweep. Scheduling a one-second Celery chain as well would
    # amplify a flapping Agent into avoidable broker traffic. Legacy commands
    # still need the one-shot chain because they are not reconciliation
    # candidates.
    if not task_uses_command_ack(task) and not _is_durable_repository_stop(task):
        try:
            _schedule_agent_task_redelivery(task=task)
        except Exception:
            logger.warning(
                "failed to schedule agent task redelivery task_id=%s",
                task.id,
                exc_info=True,
            )
    logger.info(
        "agent task delivery delayed while websocket reconnects task_id=%s node_id=%s kind=%s",
        task.id,
        task.node_id,
        task.kind,
    )
    return task


def _fail_task_delivery(
    *, task: NodeTask, reason: str, error_code: str = "",
    unsent_only: bool = False, error_meta: dict | None = None,
) -> NodeTask:
    result = _without_delivery_runtime_state(task.result)
    result["diagnostic_error_code"] = error_code or _delivery_diagnostic_error_code(reason)
    if error_meta:
        result["error_meta"] = error_meta
    pending = NodeTask.objects.filter(
        pk=task.pk,
        status=NodeTask.Status.PENDING,
        accepted_at__isnull=True,
        cancel_requested_at__isnull=True,
    )
    if unsent_only:
        pending = pending.filter(delivery_attempt_count=0, dispatched_at__isnull=True)
    updated = pending.update(
        status=NodeTask.Status.FAILED,
        last_error=reason[:2000],
        result=result,
        updated_at=timezone.now(),
    )
    task.refresh_from_db()
    if updated == 0:
        # A transport error can be ambiguous: the command may have reached a
        # legacy Agent and completed before Channels reported the failure.
        # Preserve the newer PostgreSQL state and its existing projection.
        return task
    _sync_task_info(task)
    redis_store.push_task_stream(
        task_id=str(task.id),
        message=_terminal_stream_message(task),
    )
    if error_code in {"AGENT_UPGRADE_REQUIRED", "SUBSCRIPTION.RECOVERY_ONLY"} or task.correlation_type in {
        "source.connection_probe",
        "storage.repository_health",
        "protection.snapshot_delete",
        "protection.backup_config_reset",
    }:
        try:
            _project_terminal_node_task(task=task)
        except Exception:
            logger.exception(
                "agent task delivery failure projection failed task_id=%s kind=%s",
                task.id,
                task.kind,
            )
    return task


@transaction.atomic
def create_agent_task(
    *,
    org: Organization | None,
    node: Node,
    kind: str,
    payload: dict | None = None,
    correlation_type: str = "",
    correlation_id: str = "",
    requesting_organization_id: int | None = None,
    parent_task: Task | None = None,
    repository_authority=None,
) -> NodeTask:
    from apps.node.services.internal.ownership import owner_id

    if (
        node.organization_id != owner_id(org)
        or (org is None and getattr(node, "scope", None) != Node.Scope.PLATFORM)
    ):
        raise ValueError("node/org mismatch")
    if org is None and requesting_organization_id is None and kind not in {
        "agent.upgrade", "agent.uninstall", "lens.gateway.browse",
    }:
        raise ValueError("Tenant business work requires a requesting organization")

    now = timezone.now()
    task = NodeTask.objects.create(
        organization=org,
        requesting_organization_id=(
            requesting_organization_id if requesting_organization_id is not None else owner_id(org)
        ),
        node=node,
        correlation_type=correlation_type or "",
        correlation_id=str(correlation_id or ""),
        parent_task=parent_task,
        kind=kind,
        payload=payload or {},
        # Only tasks created by the budget-aware dispatcher can prove that a
        # pristine PENDING row has not yet reached an unbudgeted writer.
        result={REPOSITORY_WRITE_BUDGET_GATE: True},
        status=NodeTask.Status.PENDING,
        watchdog_deadline_at=_initial_watchdog_deadline(
            correlation_type=correlation_type or "",
            from_time=now,
            kind=kind,
            payload=payload,
        ),
    )
    if repository_authority is not None:
        from apps.storage.repositories.models import Repository
        from apps.storage.services.internal.repository_provider import (
            RepositoryTaskAuthority, managed_repository_provider,
        )
        if not isinstance(repository_authority, RepositoryTaskAuthority):
            raise ValueError("invalid repository execution evidence")
        repository = Repository.objects.get(pk=repository_authority.repository_id)
        provider = managed_repository_provider(repository)
        if provider is None:
            raise ValueError("repository execution provider is unavailable")
        runtime = _resolve_task_delivery_payload(task.payload) or task.payload
        if (runtime.get("repository") or {}).get("id") != repository.pk:
            raise ValueError("repository execution evidence does not match the task payload")
        provider.bind_task_authority(task, repository_authority)
    logger.info(
        "agent task created %s",
        task_log_context(
            node_id=node.id,
            task_id=str(task.id),
            kind=kind,
            correlation_type=correlation_type,
            correlation_id=correlation_id,
        ),
    )
    project_node_lifecycle_task(node_task=task)
    return task


def _is_managed_workspace_restore_task(task: NodeTask) -> bool:
    """Return whether task may write one identity-bound Chat workspace."""

    payload = task.payload if isinstance(task.payload, dict) else {}
    return bool(
        task.kind in {"restore.run", "kopia.restore"}
        and task.correlation_type == "restore.record"
        and str(task.correlation_id or "").strip()
        and payload.get("workspace_kind") == "managed_restore"
        and str(payload.get("workspace_uid") or "").strip()
        and str(payload.get("managed_workspace_path") or "").strip()
    )


def _is_durable_repository_stop(task: NodeTask) -> bool:
    return (
        task.kind == "repository.server.stop"
        and task.correlation_type in _DURABLE_REPOSITORY_STOP_CORRELATIONS
    )


def _tracks_workflow_cancellation(task: NodeTask) -> bool:
    return task.correlation_type in {
        "protection.backup", "protection.backup.policy_prepare",
        "restore.record", "restore.repository_server",
    } and not _is_durable_repository_stop(task)


def _repository_start_is_active(task: NodeTask) -> bool:
    if not _is_durable_repository_stop(task):
        return False
    payload = task.payload or {}
    start_task_id = payload.get("repository_start_task_id") or payload.get("backup_start_task_id")
    return bool(start_task_id) and NodeTask.objects.filter(
        pk=start_task_id,
        organization_id=task.organization_id,
        node_id=task.node_id,
        kind="repository.server.start",
        correlation_type=task.correlation_type,
        correlation_id=task.correlation_id,
        status__in=_ACTIVE_STATUSES,
    ).exists()


def deliver_agent_task(
    *,
    task: NodeTask,
    delivery_payload: dict | None = None,
    allow_ack_redelivery: bool = False,
) -> NodeTask:
    """Serialize managed restore delivery against workspace teardown."""
    if _is_managed_workspace_restore_task(task):
        with transaction.atomic():
            locked = (
                NodeTask.objects.select_for_update(of=("self",))
                .select_related("node")
                .get(pk=task.pk)
            )
            return _deliver_agent_task(
                task=locked,
                delivery_payload=delivery_payload,
                allow_ack_redelivery=allow_ack_redelivery,
            )
    return _deliver_agent_task(
        task=task,
        delivery_payload=delivery_payload,
        allow_ack_redelivery=allow_ack_redelivery,
    )


def _deliver_agent_task(
    *,
    task: NodeTask,
    delivery_payload: dict | None = None,
    allow_ack_redelivery: bool = False,
) -> NodeTask:
    """Send ``task.command`` while preserving the selected delivery protocol.

    ACK-capable backup tasks remain pending until accepted. Their retries are
    rejected by default so only the bounded PostgreSQL reconciliation sweep
    can opt into redelivery.
    """
    if (
        task.status != NodeTask.Status.PENDING
        or task.accepted_at is not None
        or task.cancel_requested_at is not None
        or _repository_start_is_active(task)
    ):
        return task
    ctx = task_log_context(
        node_id=task.node_id,
        task_id=str(task.id),
        kind=task.kind,
        correlation_type=task.correlation_type,
        correlation_id=task.correlation_id,
    )
    uses_ack = _persist_delivery_protocol(task=task)
    if (
        task.status != NodeTask.Status.PENDING
        or task.accepted_at is not None
        or task.cancel_requested_at is not None
    ):
        return task
    if uses_ack and task.delivery_attempt_count > 0 and not allow_ack_redelivery:
        # ACK retries have one owner: the bounded PostgreSQL reconciliation
        # sweep. Backup orchestration may observe PENDING repeatedly, but must
        # not turn those observations into an unbounded delivery loop.
        return task
    try:
        requested_delivery_payload = delivery_payload
        ephemeral_delivery_payload = delivery_payload is not None
        if delivery_payload is None:
            delivery_payload = _resolve_task_delivery_payload(task.payload)
        from apps.node.services.internal.cache_management import attach_cache_context
        delivery_payload = attach_cache_context(node=task.node, payload=delivery_payload, kind=task.kind, correlation_type=task.correlation_type)
        route_state = _node_route_state(task=task)
        if route_state == _RouteState.RECONNECTING:
            if ephemeral_delivery_payload:
                return _fail_task_delivery(
                    task=task,
                    reason="agent websocket is reconnecting; retry the credential-bearing task",
                )
            return _mark_task_reconnecting(task=task)
        if route_state == _RouteState.OFFLINE:
            redis_store.clear_agent_location(agent_id=task.node_id)
            raise RuntimeError("agent websocket is not routable")
        _capture_upgrade_session_baseline(task=task)
        if (
            delivery_payload is None
            and task.correlation_type == node_conf.LIFECYCLE_CORRELATION_TYPE
            and task.kind == "agent.upgrade"
            and isinstance(task.payload, dict)
            and "pre_upgrade_session_id" in task.payload
        ):
            # A legacy/plain lifecycle payload may not have a delivery
            # envelope. The baseline is durable control-plane evidence, never
            # an Agent command argument; strip it before downlink delivery.
            delivery_payload = {
                key: value
                for key, value in task.payload.items()
                if key != "pre_upgrade_session_id"
            }
        candidate_payload = delivery_payload if delivery_payload is not None else task.payload
        if (
            isinstance(candidate_payload, dict)
            and isinstance(candidate_payload.get("repository"), dict)
            and candidate_payload["repository"].get("credential_mode")
        ):
            from apps.storage.repositories.models import Repository
            from apps.storage.services.internal.repository_provider import managed_repository_provider
            repository_id = candidate_payload["repository"].get("id")
            repository = Repository.objects.filter(pk=repository_id).first() if repository_id else None
            provider = managed_repository_provider(repository) if repository is not None else None
            if provider is not None:
                delivery_payload = provider.delivery_payload(task, candidate_payload)
                candidate_payload = delivery_payload
            else:
                raise RuntimeError("Managed Repository execution authorization is unavailable")
        if isinstance(candidate_payload, dict):
            from apps.storage.services.internal.repository_write_budget import attach_delivery_budget

            candidate_payload = attach_delivery_budget(task, candidate_payload)
            delivery_payload = candidate_payload
        if (
            isinstance(candidate_payload, dict)
            and isinstance(candidate_payload.get("repository"), dict)
            and task.node.role in {NodeRole.AGENT, NodeRole.PROXY}
        ):
            # Encrypted commands may have been queued before the upgrade or a
            # later user edit. Refresh only this non-secret setting at delivery.
            current_node = Node.objects.only("metadata", "role").get(pk=task.node_id)
            delivery_payload = attach_node_kopia_cache_policy(
                node=current_node, payload=candidate_payload,
            )
        repository_payload = (
            candidate_payload.get("repository")
            if isinstance(candidate_payload, dict) else None
        )
        managed_validation = (
            not uses_ack
            and task.kind == "repo.status"
            and task.correlation_type == "protection.target_validation"
            and isinstance(repository_payload, dict)
            and repository_payload.get("credential_mode") == "repository_temporary_identity_v1"
            and isinstance(repository_payload.get("credential_lease"), dict)
        )
        if managed_validation and transaction.get_connection().in_atomic_block:
            # Another API connection must see the delivery record before the
            # Agent receives its lease. Rebuild/recheck authority after commit;
            # never publish from inside an uncommitted caller transaction.
            def deliver_committed_validation() -> None:
                committed_task = (
                    NodeTask.objects.select_related("node").filter(pk=task.pk).first()
                )
                if committed_task is not None:
                    deliver_agent_task(
                        task=committed_task,
                        delivery_payload=requested_delivery_payload,
                    )

            transaction.on_commit(deliver_committed_validation)
            return task
        logger.info("agent task dispatching %s", ctx)
        dispatched_at = timezone.now()
        claim_before_send = (
            uses_ack
            or managed_validation
            or _tracks_workflow_cancellation(task)
            or _is_durable_repository_stop(task)
        )
        if claim_before_send:
            delivery_updates: dict[str, Any] = {
                "last_delivery_at": dispatched_at,
                "delivery_attempt_count": F("delivery_attempt_count") + 1,
                "last_error": "",
            }
            if task.dispatched_at is None:
                delivery_updates["dispatched_at"] = dispatched_at
            delivery_claim = NodeTask.objects.filter(
                pk=task.pk,
                status=NodeTask.Status.PENDING,
                accepted_at__isnull=True,
                cancel_requested_at__isnull=True,
                delivery_attempt_count=task.delivery_attempt_count,
            )
            if managed_validation:
                # This short validation has no automatic redelivery protocol.
                # Record its one attempt before publication without claiming
                # that the Agent has accepted or started it.
                delivery_claim = delivery_claim.filter(
                    delivery_attempt_count=0,
                )
            delivery_claimed = delivery_claim.update(**delivery_updates)
            if delivery_claimed == 0:
                # Another dispatcher claimed this attempt, or the Agent
                # accepted/completed it after protocol selection. Preserve the
                # newer PostgreSQL state and do not emit a duplicate command.
                task.refresh_from_db()
                return task
        if delivery_payload is None:
            _send_task_command(task=task)
        else:
            persisted_payload = task.payload
            task.payload = delivery_payload
            try:
                _send_task_command(task=task)
            finally:
                task.payload = persisted_payload
        if not uses_ack:
            completed_delivery_result = _without_delivery_runtime_state(task.result)
            legacy_updates: dict[str, Any] = {
                "status": NodeTask.Status.RUNNING,
                "last_progress_at": dispatched_at,
                "watchdog_deadline_at": _initial_watchdog_deadline(
                    correlation_type=task.correlation_type,
                    from_time=dispatched_at,
                    kind=task.kind,
                    payload=task.payload,
                ),
                "result": completed_delivery_result,
            }
            if not claim_before_send:
                legacy_updates.update(
                    dispatched_at=dispatched_at,
                    last_delivery_at=dispatched_at,
                    delivery_attempt_count=F("delivery_attempt_count") + 1,
                )
            NodeTask.objects.filter(
                pk=task.pk,
                status=NodeTask.Status.PENDING,
                accepted_at__isnull=True,
                cancel_requested_at__isnull=True,
            ).update(**legacy_updates)
        task.refresh_from_db()
        _sync_task_info(task)
        logger.info("agent task dispatched %s status=%s", ctx, task.status)
    except RepositoryAgentUpgradeRequired as exc:
        # Retrying an unsupported repository protocol cannot make progress.
        # Keep this distinct from ambiguous transport failures, which must
        # remain retryable for durable ACK commands.
        task = _fail_task_delivery(
            task=task, reason=exc.message, error_code=exc.code,
        )
    except _DOWNLINK_ERRORS as exc:
        if isinstance(exc, AppError) and exc.code == "SUBSCRIPTION.RECOVERY_ONLY" and _tracks_workflow_cancellation(task):
            return _fail_task_delivery(
                task=task, reason=exc.title, error_code=exc.code, unsent_only=True,
                error_meta={key: exc.meta[key] for key in ("scope", "quota_type", "user_id") if key in (exc.meta or {})},
            )
        logger.warning(
            "agent task dispatch failed %s error=%s",
            ctx,
            str(exc)[:500],
        )
        if uses_ack or _is_durable_repository_stop(task):
            result = dict(task.result or {})
            result["diagnostic_error_code"] = _delivery_diagnostic_error_code(str(exc))
            NodeTask.objects.filter(
                pk=task.pk, status=NodeTask.Status.PENDING, cancel_requested_at__isnull=True,
            ).update(
                last_error=str(exc)[:2000],
                result=result,
                updated_at=timezone.now(),
            )
            task.refresh_from_db()
            _sync_task_info(task)
        else:
            task = _fail_task_delivery(task=task, reason=str(exc))
    return task


@transaction.atomic
def accept_task(*, task_id: uuid.UUID | str, node_id: int) -> NodeTask:
    """Persist Agent's durable command acceptance without reviving terminal work."""
    task = (
        NodeTask.objects.select_for_update().filter(pk=task_id, node_id=node_id).first()
    )
    if task is None:
        raise LookupError("task not found")
    if task.status in _TERMINAL_STATUSES:
        return task
    now = timezone.now()
    task.status = NodeTask.Status.RUNNING
    task.accepted_at = task.accepted_at or now
    task.last_progress_at = task.last_progress_at or now
    task.watchdog_deadline_at = _initial_watchdog_deadline(
        correlation_type=task.correlation_type,
        from_time=now,
        kind=task.kind,
        payload=task.payload,
    )
    task.last_error = ""
    task.result = _without_delivery_runtime_state(task.result)
    task.save(
        update_fields=[
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "last_error",
            "result",
            "updated_at",
        ]
    )
    _sync_task_info(task)
    redis_store.push_task_stream(
        task_id=str(task.id),
        message={"task_id": str(task.id), "status": task.status, "accepted": True},
    )
    return task


def redeliver_pending_agent_task(*, task_id: uuid.UUID | str) -> NodeTask | None:
    task = NodeTask.objects.select_related("node").filter(pk=task_id).first()
    if task is None:
        return None
    if task.status != NodeTask.Status.PENDING:
        return task
    delivered = deliver_agent_task(task=task)
    if delivered.status == NodeTask.Status.RUNNING:
        logger.info(
            "agent task redelivery succeeded task_id=%s node_id=%s kind=%s",
            delivered.id,
            delivered.node_id,
            delivered.kind,
        )
    elif delivered.status == NodeTask.Status.FAILED:
        logger.info(
            "agent task redelivery failed task_id=%s node_id=%s kind=%s error=%s",
            delivered.id,
            delivered.node_id,
            delivered.kind,
            delivered.last_error,
        )
    return delivered


def _timeout_unaccepted_task(
    *,
    task_id: uuid.UUID | str,
    error_code: str = "AGENT_ACK_TIMEOUT",
    message: str = "Agent did not durably accept task.command",
) -> bool:
    with transaction.atomic():
        task = (
            NodeTask.objects.select_for_update()
            .filter(
                pk=task_id, status=NodeTask.Status.PENDING, accepted_at__isnull=True,
                cancel_requested_at__isnull=True,
            )
            .first()
        )
        if task is None:
            return False
        task.status = NodeTask.Status.TIMEOUT
        task.last_error = f"{error_code}: {message}"
        result = dict(task.result or {})
        result.pop(_DELIVERY_PROTOCOL_KEY, None)
        result["diagnostic_error_code"] = error_code
        result["delivery_timeout_sealed"] = True
        result["delivery_attempt_count"] = task.delivery_attempt_count
        task.result = result
        task.save(update_fields=["status", "last_error", "result", "updated_at"])
        _send_cancel_command(task=task)
        _sync_task_info(task)
        redis_store.push_task_stream(
            task_id=str(task.id),
            message=_terminal_stream_message(task),
        )
    from apps.node.services.internal.task_offline_reconcile import (
        sync_platform_tasks_for_node_task,
    )

    if task.correlation_type == "protection.backup.policy_prepare":
        from apps.protection.services.backup_orchestrator import (
            queue_backup_result_projection,
        )

        queue_backup_result_projection(node_task=task)
    else:
        sync_platform_tasks_for_node_task(node_task=task)
    return True


def reconcile_unaccepted_agent_tasks(*, limit: int = 200) -> dict[str, int | bool]:
    """Retry durable ACK commands with their original NodeTask identity."""
    now = timezone.now()
    ack_wait = timezone.timedelta(
        seconds=max(1, node_conf.TASK_COMMAND_ACK_TIMEOUT_SECONDS)
    )
    max_age = timezone.timedelta(
        seconds=max(1, node_conf.TASK_COMMAND_ACK_MAX_AGE_SECONDS)
    )
    max_attempts = 1 + max(0, node_conf.TASK_COMMAND_ACK_MAX_RETRIES)
    ack_task_filter = Q()
    for correlation_type, kind in _ACK_DURABLE_TASKS:
        ack_task_filter |= Q(correlation_type=correlation_type, kind=kind)
    protocol_lookup = f"result__{_DELIVERY_PROTOCOL_KEY}"
    candidate_query = NodeTask.objects.filter(
        ack_task_filter,
        status=NodeTask.Status.PENDING,
        accepted_at__isnull=True,
        cancel_requested_at__isnull=True,
    ).filter(
        # Keep only an explicit legacy selection out of later ACK sweeps.
        # Missing or unknown values must be reclassified so malformed or
        # future metadata cannot leave a capable task pending forever.
        ~Q(result__has_key=_DELIVERY_PROTOCOL_KEY)
        | Q(correlation_type__in=_DURABLE_REPOSITORY_STOP_CORRELATIONS, kind="repository.server.stop")
        | (
            Q(result__has_key=_DELIVERY_PROTOCOL_KEY)
            & ~Q(**{protocol_lookup: _DELIVERY_PROTOCOL_LEGACY})
        )
    )
    recovery_hold = redis_store.ws_recovery_hold_active()
    if recovery_hold:
        # Refresh every already-selected ACK command, not only the first
        # reconciliation page. Markerless, never-dispatched work may belong to
        # a legacy Agent and must retain its original watchdog semantics.
        # This makes a blue/green deployment a bounded pause while the Redis
        # hold TTL prevents an unbounded extension after recovery.
        # Refresh only after half of the bounded window is consumed. A long
        # Redis outage therefore causes at most one bulk write per half-window
        # instead of rewriting every pending row on each 15-second tick.
        candidate_query.filter(
            Q(**{protocol_lookup: _DELIVERY_PROTOCOL_ACK})
            | Q(delivery_attempt_count__gt=0),
            watchdog_deadline_at__lt=now + (max_age / 2),
        ).update(
            watchdog_deadline_at=now + max_age,
            updated_at=now,
        )
        return {
            "candidates": 0,
            "redelivered": 0,
            "timed_out": 0,
            "recovery_hold": True,
        }
    candidates = list(
        candidate_query.select_related("node").order_by("created_at", "id")[
            : max(1, int(limit))
        ]
    )
    redelivered = 0
    timed_out = 0
    considered = 0
    for task in candidates:
        uses_ack = _persist_delivery_protocol(task=task)
        if not uses_ack and not _is_durable_repository_stop(task):
            continue
        considered += 1
        route_state = _node_route_state(task=task)
        if task.watchdog_deadline_at <= now:
            if route_state == _RouteState.ONLINE:
                error_code = "AGENT_ACK_TIMEOUT"
                message = "Agent did not durably accept task.command"
            elif (
                task.node.availability == Node.Availability.ONLINE
                and _last_seen_within_task_route_grace(task.node)
            ):
                error_code = "AGENT_CONNECTION_UNSTABLE"
                message = "Agent connection remained unstable during delivery"
            else:
                error_code = "AGENT_UNAVAILABLE"
                message = "Agent remained unavailable during delivery"
            if _timeout_unaccepted_task(
                task_id=task.id,
                error_code=error_code,
                message=message,
            ):
                timed_out += 1
            continue
        if route_state != _RouteState.ONLINE:
            continue
        since_delivery = now - (task.last_delivery_at or task.created_at)
        if since_delivery < ack_wait:
            continue
        if task.delivery_attempt_count >= max_attempts and since_delivery >= ack_wait:
            if _timeout_unaccepted_task(task_id=task.id):
                timed_out += 1
            continue
        previous_attempts = task.delivery_attempt_count
        delivered = deliver_agent_task(task=task, allow_ack_redelivery=True)
        if delivered.delivery_attempt_count > previous_attempts:
            redelivered += 1
    return {
        "candidates": considered,
        "redelivered": redelivered,
        "timed_out": timed_out,
        "recovery_hold": False,
    }


@transaction.atomic
def dispatch_task(
    *,
    org: Organization | None,
    node: Node,
    kind: str,
    payload: dict | None = None,
    correlation_type: str = "",
    correlation_id: str = "",
    requesting_organization_id: int | None = None,
    parent_task: Task | None = None,
    repository_authority=None,
) -> NodeTask:
    task = create_agent_task(
        org=org,
        node=node,
        kind=kind,
        payload=payload,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
        requesting_organization_id=requesting_organization_id,
        parent_task=parent_task,
        **({"repository_authority": repository_authority} if repository_authority is not None else {}),
    )
    transaction.on_commit(
        lambda bound_task=task: deliver_agent_task(task=bound_task),
    )
    return task


@transaction.atomic
def record_task_progress(
    *,
    task_id: uuid.UUID | str,
    node_id: int,
    progress: dict[str, Any] | None = None,
    alive: bool = False,
) -> NodeTask:
    task = (
        NodeTask.objects.select_for_update().filter(pk=task_id, node_id=node_id).first()
    )
    if task is None:
        raise LookupError("task not found")

    if task.status not in _ACTIVE_STATUSES:
        return task

    now = timezone.now()
    existing_result = task.result if isinstance(task.result, dict) else {}
    existing_progress = existing_result.get("last_progress")
    source_nas_probe_started_at = None
    if _is_source_nas_probe(
        correlation_type=task.correlation_type,
        kind=task.kind,
    ):
        source_nas_probe_started_at = _source_nas_probe_started_at(
            task=task,
            fallback=now,
        )
    repository_initialize_started_at = None
    if _is_repository_initialize_task(
        correlation_type=task.correlation_type,
        kind=task.kind,
    ):
        repository_initialize_started_at = (
            task.accepted_at
            or task.dispatched_at
            or task.last_progress_at
            or task.created_at
            or now
        )
    if isinstance(progress, dict) and isinstance(progress.get("cache_space_check"), dict):
        from apps.node.services.internal.cache_management import project_cache_status
        project_cache_status(task, progress)
    task.status = NodeTask.Status.RUNNING
    task.accepted_at = task.accepted_at or now
    task.last_progress_at = now
    task.result = _without_delivery_runtime_state(task.result)
    if (
        task.correlation_type in {"storage.repository_health", "storage_repository"}
        and task.kind == "repo.status"
        and task.payload.get("health_timeout_seconds")
    ):
        task.watchdog_deadline_at = _initial_watchdog_deadline(
            correlation_type=task.correlation_type, kind=task.kind, payload=task.payload,
            from_time=task.accepted_at,
        )
        update_fields = [
            "status", "accepted_at", "last_progress_at",
            "watchdog_deadline_at", "result", "updated_at",
        ]
    elif _is_protection_backup_task(task):
        # task.alive and generic task.progress frames prove that the Agent's
        # execution goroutine is still running. Renew the activity lease even
        # when Kopia's byte counters or percentage have not changed.
        task.watchdog_deadline_at = _protection_backup_watchdog_deadline(from_time=now)
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    elif _is_source_nas_probe(
        correlation_type=task.correlation_type,
        kind=task.kind,
    ):
        task.watchdog_deadline_at = _source_nas_probe_deadline(
            accepted_at=source_nas_probe_started_at or now
        )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    elif _is_repository_initialize_task(
        correlation_type=task.correlation_type,
        kind=task.kind,
    ):
        # Agent task.alive is emitted by the task wrapper even when a mount or
        # Kopia child is stuck. Repository initialization therefore uses an
        # absolute execution deadline from durable acceptance rather than an
        # activity lease renewed by generic liveness frames.
        task.watchdog_deadline_at = _initial_watchdog_deadline(
            correlation_type=task.correlation_type,
            from_time=repository_initialize_started_at or now,
            kind=task.kind,
            payload=task.payload,
        )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    elif (
        task.correlation_type == node_conf.PATH_SIZE_CORRELATION_TYPE
        and task.kind == "path.size"
    ):
        # path.size can legitimately run for a long time. Keep an absolute
        # deadline from acceptance instead of renewing it on each heartbeat.
        task.watchdog_deadline_at = _initial_watchdog_deadline(
            correlation_type=task.correlation_type,
            from_time=task.accepted_at or now,
            kind=task.kind,
            payload=task.payload,
        )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    elif _is_insight_snapshot_operation(
        correlation_type=task.correlation_type,
        kind=task.kind,
    ):
        # Reader operations may emit liveness frames while Kopia is waiting
        # on repository/index work. Keep the 30-minute deadline absolute so
        # heartbeats cannot turn a stuck Reader into an unbounded task.
        task.watchdog_deadline_at = _initial_watchdog_deadline(
            correlation_type=task.correlation_type,
            from_time=task.accepted_at or now,
            kind=task.kind,
            payload=task.payload,
        )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    elif _uses_upgrade_download_progress(task):
        # task.alive proves the Agent process is responsive, not that a body
        # transfer is advancing. Only bytes, attempts, or meaningful state
        # transitions renew this bounded safety deadline.
        if _download_progress_advanced(
            incoming=progress,
            existing=(
                existing_progress if isinstance(existing_progress, dict) else None
            ),
        ):
            task.watchdog_deadline_at = now + timezone.timedelta(
                seconds=max(1, node_conf.UPGRADE_DOWNLOAD_STALL_TIMEOUT_SECONDS)
            )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "result",
            "updated_at",
        ]
        if task.watchdog_deadline_at is not None:
            update_fields.append("watchdog_deadline_at")
    else:
        task.watchdog_deadline_at = _initial_watchdog_deadline(
            correlation_type=task.correlation_type,
            from_time=now,
            kind=task.kind,
            payload=task.payload,
        )
        update_fields = [
            "status",
            "accepted_at",
            "last_progress_at",
            "watchdog_deadline_at",
            "result",
            "updated_at",
        ]
    task._progress_update_applied = False
    if progress:
        merged = dict(task.result or {})
        _merge_progress_into_result(
            task=task, progress=progress, merged=merged, now=now
        )
        task.result = merged
        if _task_has_detached_marker(task):
            update_fields = list(
                dict.fromkeys(
                    update_fields
                    + _apply_detached_running_state(task=task, merged=merged, now=now)
                )
            )
    task.save(update_fields=update_fields)
    _sync_task_info(task)

    stream_msg = {
        "task_id": str(task.id),
        "status": task.status,
        "alive": alive,
        "progress": progress or {},
    }
    redis_store.push_task_stream(task_id=str(task.id), message=stream_msg)
    return task


@transaction.atomic
def complete_task(
    *,
    task_id: uuid.UUID | str,
    node_id: int,
    status: str,
    result: dict[str, Any] | None = None,
    error: str = "",
    replace_result: bool = False,
) -> NodeTask:
    task = (
        NodeTask.objects.select_for_update().filter(pk=task_id, node_id=node_id).first()
    )
    if task is None:
        raise LookupError("task not found")

    from apps.storage.services.internal.repository_write_budget import settle_task_receipt

    try:
        settle_task_receipt(task, result or {})
    except AppError:
        # Invalid/conflicting receipts retain exposure, but must not prevent
        # the Agent's terminal result from being durably acknowledged.
        logger.warning("repository budget receipt rejected task_id=%s", task.pk)

    incoming = status.lower()
    if (
        task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT}
        and incoming in {"success", "succeeded", "ok"}
        and _is_protection_backup_task(task)
        and not str(
            (result or {}).get("kopia_snapshot_id")
            or (result or {}).get("snapshot_id")
            or ""
        ).strip()
    ):
        logger.warning(
            "late backup success ignored without snapshot identity %s",
            task_log_context(node_id=node_id, task_id=str(task_id), kind=task.kind),
        )
        return task

    incoming_result = dict(result or {})
    incoming_terminal_status = _incoming_terminal_status(incoming)
    from apps.protection.conf import BACKUP_STALL_CANCEL_KEY

    if (
        task.kind == "repository.server.start"
        and (
            task.correlation_type == "restore.repository_server"
            or (
                task.correlation_type == "protection.target_validation"
                and "validation_cleanup_pending" in task.payload
            )
        )
        and task.status in {NodeTask.Status.CANCELED, NodeTask.Status.TIMEOUT, NodeTask.Status.FAILED}
        and incoming_terminal_status == NodeTask.Status.SUCCESS
        and not task.payload.get("validation_cleanup_after_late_start")
        and not (task.result or {}).get("late_validation_start_seen")
    ):
        task.payload = {
            **task.payload,
            "validation_cleanup_pending": True,
            "validation_cleanup_after_late_start": True,
        }
        task.result = {**(task.result or {}), "late_validation_start_seen": True}
        task.save(update_fields=["payload", "result", "updated_at"])
        task._late_result_ignored = True
        return task
    executor_finished = (
        incoming_terminal_status is not None
        and has_executor_exit_result(incoming_result)
    )
    executor_stop_evidence = executor_finished and _is_restore_task(
        correlation_type=task.correlation_type, kind=task.kind,
    )
    restore_proxy_stopped = (
        _is_durable_repository_stop(task)
        and task.correlation_type == "restore.repository_server"
        and incoming_terminal_status == NodeTask.Status.SUCCESS
    )
    failed_wire_cancel = incoming_terminal_status == NodeTask.Status.FAILED and str(
        error or ""
    ).strip().lower() in {"canceled", "cancelled"}
    if _is_protection_backup_task(task) and (
        task.payload.get(BACKUP_STALL_CANCEL_KEY)
        and (
            incoming_terminal_status == NodeTask.Status.CANCELED
            or failed_wire_cancel
            or (incoming_terminal_status != NodeTask.Status.SUCCESS and restart_exit_unconfirmed(task))
        )
        and not executor_finished
    ):
        task._late_result_ignored = True
        return task
    if executor_stop_evidence and task.status == NodeTask.Status.CANCELED and (
        incoming_terminal_status == NodeTask.Status.CANCELED or failed_wire_cancel
    ):
        # Cancellation grace may seal the control-plane row before the Agent's
        # restore process group has actually exited. Older Agents report their
        # local cancelled terminal state as wire ``failed`` with error
        # ``canceled``. Normalize only this identity-bound executor proof and
        # preserve the cancellation audit fields.
        merged_cancel_result = dict(task.result or {})
        merged_cancel_result.update(incoming_result)
        incoming_result = merged_cancel_result
        incoming = "canceled"
        incoming_terminal_status = NodeTask.Status.CANCELED
    if (
        _is_lifecycle_correlated_task(task)
        and task.status == NodeTask.Status.SUCCESS
        and incoming_terminal_status == NodeTask.Status.SUCCESS
        and isinstance(task.result, dict)
        and task.result.get("lifecycle_terminal_sealed")
    ):
        # A coordinator-completed lifecycle task is immutable. Late duplicate
        # success frames are ACKed by the caller without a second stream event.
        task._result_retransmission_unchanged = True
        return task
    if (
        _is_lifecycle_correlated_task(task)
        and task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT}
        and incoming_terminal_status == NodeTask.Status.FAILED
        and isinstance(task.result, dict)
        and task.result.get("lifecycle_terminal_sealed")
    ):
        # Once a lifecycle failure is durably sealed, repeated host failure
        # frames must not refresh timestamps, duplicate stream events, or
        # overwrite the classified failure evidence.
        task._result_retransmission_unchanged = True
        return task
    if (
        _is_lifecycle_correlated_task(task)
        and task.kind in {"agent.upgrade", "agent.uninstall"}
        and task.status in {NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT}
        and incoming_terminal_status == NodeTask.Status.SUCCESS
        and _task_has_detached_marker(task)
    ):
        # A detached lifecycle task is sealed once the coordinator records a
        # terminal failure. ACK a late Agent result, but retain it only as
        # diagnostics; never resurrect the audited failure.
        merged = dict(task.result or {})
        from .node_upgrade_recovery import (
            is_reconnect_timeout_upgrade,
            queue_failed_upgrade_recovery,
        )

        reconnect_failure = is_reconnect_timeout_upgrade(task)
        previous_late = merged.get("late_result")
        previous_success = (
            isinstance(previous_late, dict)
            and str(previous_late.get("status") or "").lower() in {"success", "succeeded", "ok"}
            and isinstance(previous_late.get("result"), dict)
            and previous_late["result"].get("host_upgrade_status") == "success"
        )
        if not (reconnect_failure and previous_success):
            # Uplink results may contain a merge of the existing task result.
            # Never recursively embed previous late results/recovery evidence.
            late_payload = dict(incoming_result)
            if reconnect_failure:
                late_payload.pop("late_result", None)
                late_payload.pop("upgrade_recovery", None)
            merged["late_result"] = {
                "received_at": timezone.now().isoformat(),
                "status": incoming,
                "result": late_payload,
            }
            task.result = merged
            task.save(update_fields=["result", "updated_at"])
        else:
            task._result_retransmission_unchanged = True
        # The frame is retained for diagnostics and ACKed, but it must not
        # trigger ordinary task-result follow-up for a lifecycle operation
        # that has already been durably failed by the coordinator.
        task._late_result_ignored = True
        if reconnect_failure:
            transaction.on_commit(
                lambda: queue_failed_upgrade_recovery(node_id=task.node_id)
            )
            return task
        try:
            from apps.node.services.internal.node_lifecycle import (
                heal_upgrade_failed_after_late_host_success,
            )

            node = Node.objects.filter(pk=node_id).first()
            if node is not None:
                heal_upgrade_failed_after_late_host_success(node=node, task=task)
        except Exception:
            logger.exception(
                "late upgrade heal failed task_id=%s node_id=%s",
                task.id,
                node_id,
            )
        return task
    if (
        incoming_terminal_status is not None
        and task.status == incoming_terminal_status
        and dict(task.result or {}) == incoming_result
        and _terminal_error_matches(
            task=task,
            incoming=incoming,
            error=error,
        )
    ):
        # This is a byte-semantically identical replay of a result already
        # committed. Keep a transient marker for the WebSocket consumer so it
        # can ACK durable receipt without repeating streams or domain follow-up.
        task._result_retransmission_unchanged = True
        return task

    if task.status in _TERMINAL_STATUSES:
        backup_stop_evidence = executor_finished and _is_protection_backup_task(task)
        reboot_exit = incoming_result.get("completion_source") == "agent_host_reboot"
        unsealed_cancellation = (
            task.status == NodeTask.Status.CANCELED
            and incoming_terminal_status != NodeTask.Status.CANCELED
            and (reboot_exit or not _is_managed_workspace_restore_task(task))
        )
        if (executor_stop_evidence or backup_stop_evidence) and (
            (task.result or {}).get("delivery_timeout_sealed")
            or unsealed_cancellation
        ):
            evidence = {
                key: incoming_result[key]
                for key in ("executor_finished", "completion_source", "executor_finished_at")
                if key in incoming_result
            }
            merged = {**(task.result or {}), **evidence}
            if merged != task.result:
                task.result = merged
                task.save(update_fields=["result", "updated_at"])
            task._late_result_ignored = True
            return task
        if (task.result or {}).get("delivery_timeout_sealed") and not restore_proxy_stopped:
            return task
        if task.status == NodeTask.Status.SUCCESS and incoming not in (
            "success",
            "succeeded",
            "ok",
        ):
            return task
        if task.status == NodeTask.Status.CANCELED and not restore_proxy_stopped and incoming not in (
            "canceled",
            "cancelled",
        ):
            return task

    ctx = task_log_context(
        node_id=node_id,
        task_id=str(task_id),
        kind=task.kind,
        correlation_type=task.correlation_type,
        correlation_id=task.correlation_id,
    )

    terminal = incoming
    if terminal == "running":
        now = timezone.now()
        task.status = NodeTask.Status.RUNNING
        task.accepted_at = task.accepted_at or now
        if replace_result:
            merged = dict(result or {})
        else:
            merged = _without_delivery_runtime_state(task.result)
            if result:
                merged.update(result)
        task.result = merged
        if error:
            task.last_error = error[:2000]
        update_fields = ["status", "accepted_at", "result", "last_error", "updated_at"]
        if _task_has_detached_marker(task):
            update_fields = list(
                dict.fromkeys(
                    update_fields
                    + _apply_detached_running_state(task=task, merged=merged, now=now)
                )
            )
        task.save(update_fields=update_fields)
        _sync_task_info(task)
        redis_store.push_task_stream(
            task_id=str(task.id),
            message={
                "task_id": str(task.id),
                "status": task.status,
                "result": task.result,
                "error": task.last_error,
                "alive": True,
            },
        )
        return task
    task.accepted_at = task.accepted_at or timezone.now()
    if terminal in ("success", "succeeded", "ok"):
        task.status = NodeTask.Status.SUCCESS
        task.last_error = ""
    elif terminal in ("canceled", "cancelled"):
        task.status = NodeTask.Status.CANCELED
    else:
        task.status = NodeTask.Status.FAILED
        task.last_error = (error or terminal)[:2000]

    if incoming_result:
        if _is_durable_repository_stop(task):
            for key in ("cleanup_replacement_id", "restore_proxy_cleanup_status"):
                if key in (task.result or {}):
                    incoming_result[key] = task.result[key]
        task.result = incoming_result
    else:
        task.result = _without_delivery_runtime_state(task.result)
    if restore_proxy_stopped:
        task.result.pop("restore_proxy_cleanup_status", None)
        task.result.pop("delivery_timeout_sealed", None)
    if _is_lifecycle_correlated_task(task) and task.kind in {
        "agent.upgrade",
        "agent.uninstall",
    }:
        lifecycle_result = dict(task.result or {})
        lifecycle_result["lifecycle_terminal_sealed"] = True
        task.result = lifecycle_result
    task.save(
        update_fields=["status", "accepted_at", "result", "last_error", "updated_at"]
    )
    from apps.node.services.internal.cache_management import project_cache_status
    project_cache_status(task, task.result)
    _sync_task_info(task)
    redis_store.push_task_stream(
        task_id=str(task.id),
        message=_terminal_stream_message(task),
    )
    if task.status == NodeTask.Status.SUCCESS:
        logger.info("agent task completed %s status=%s", ctx, task.status)
    elif task.status == NodeTask.Status.CANCELED:
        logger.info(
            "agent task canceled %s status=%s error=%s",
            ctx,
            task.status,
            task.last_error[:200],
        )
    else:
        logger.warning(
            "agent task failed %s status=%s error=%s",
            ctx,
            task.status,
            (task.last_error or error or terminal)[:500],
        )
    return task


def _incoming_terminal_status(incoming: str) -> str | None:
    if incoming == "running":
        return None
    if incoming in {"success", "succeeded", "ok"}:
        return NodeTask.Status.SUCCESS
    if incoming in {"canceled", "cancelled"}:
        return NodeTask.Status.CANCELED
    return NodeTask.Status.FAILED


def _terminal_error_matches(*, task: NodeTask, incoming: str, error: str) -> bool:
    existing = str(task.last_error or "")
    if task.status == NodeTask.Status.SUCCESS:
        return existing == "" and str(error or "") == ""
    if task.status == NodeTask.Status.CANCELED:
        candidate = str(error or "").strip().lower()
        return (
            candidate in {"", "canceled", "cancelled"}
            or existing == str(error or "")[:2000]
        )
    return existing == str(error or incoming)[:2000]


@transaction.atomic
def cancel_task(
    *,
    task_id: uuid.UUID | str,
    reason: str = "canceled",
) -> NodeTask | None:
    task = NodeTask.objects.select_for_update().filter(pk=task_id).first()
    if task is None:
        return None
    if task.status not in _ACTIVE_STATUSES:
        return task

    task.last_error = reason[:2000]
    may_be_executing = _tracks_workflow_cancellation(task) and task.delivery_attempt_count > 0
    if task.status == NodeTask.Status.PENDING and not may_be_executing:
        task.status = NodeTask.Status.CANCELED
        task.save(update_fields=["status", "last_error", "updated_at"])
        _send_cancel_command(task=task)
        _sync_task_info(task)
        redis_store.push_task_stream(
            task_id=str(task.id),
            message=_terminal_stream_message(task),
        )
        return task

    now = timezone.now()
    merged = dict(task.result or {})
    merged["cancel_requested"] = True
    if task.cancel_requested_at is None:
        task.cancel_requested_at = now
    merged["cancel_requested_at"] = task.cancel_requested_at.isoformat()
    task.result = merged
    task.save(
        update_fields=["result", "last_error", "cancel_requested_at", "updated_at"]
    )
    _send_cancel_command(task=task)
    _sync_task_info(task)
    redis_store.push_task_stream(
        task_id=str(task.id),
        message={
            "task_id": str(task.id),
            "status": task.status,
            "result": task.result,
            "error": task.last_error,
            "cancel_requested": True,
            "alive": True,
        },
    )
    return task


def _project_terminal_node_task(*, task: NodeTask) -> None:
    if task.correlation_type == "protection.backup.policy_prepare":
        from apps.protection.services.backup_orchestrator import (
            queue_backup_result_projection,
        )

        queue_backup_result_projection(node_task=task)
        return

    from apps.node.services.internal.task_offline_reconcile import (
        sync_platform_tasks_for_node_task,
    )

    sync_platform_tasks_for_node_task(node_task=task)


def sweep_cancel_grace_expired(*, limit: int = 500) -> int:
    """Seal cancel requests that an Agent did not acknowledge within the grace window."""
    now = timezone.now()
    cutoff = now - timezone.timedelta(
        seconds=max(1, int(node_conf.TASK_CANCEL_GRACE_SECONDS))
    )
    from apps.protection.conf import BACKUP_STALL_CANCEL_KEY, PROTECTION_BACKUP_CORRELATION_TYPE

    waiting_for_stalled_executor = Q(
        correlation_type=PROTECTION_BACKUP_CORRELATION_TYPE,
        payload__has_key=BACKUP_STALL_CANCEL_KEY,
    )
    ids = list(
        NodeTask.objects.exclude(waiting_for_stalled_executor).filter(
            status__in=_ACTIVE_STATUSES,
            cancel_requested_at__isnull=False,
            cancel_requested_at__lte=cutoff,
        )
        .order_by("cancel_requested_at", "pk")
        .values_list("pk", flat=True)[: max(1, int(limit))]
    )

    marked = 0
    for pk in ids:
        with transaction.atomic():
            task = (
                NodeTask.objects.select_for_update().exclude(waiting_for_stalled_executor)
                .filter(
                    pk=pk,
                    status__in=_ACTIVE_STATUSES,
                    cancel_requested_at__isnull=False,
                    cancel_requested_at__lte=cutoff,
                )
                .first()
            )
            if task is None:
                continue
            finalized_at = timezone.now()
            merged = dict(task.result or {})
            merged["cancel_requested"] = True
            merged["cancel_requested_at"] = task.cancel_requested_at.isoformat()
            merged["cancel_finalized_by"] = "grace_timeout"
            merged["cancel_finalized_at"] = finalized_at.isoformat()
            task.status = NodeTask.Status.CANCELED
            task.result = merged
            task.save(update_fields=["status", "result", "updated_at"])
            logger.warning(
                "agent task cancellation grace expired %s grace_seconds=%s",
                task_log_context(
                    node_id=task.node_id,
                    task_id=str(task.id),
                    kind=task.kind,
                    correlation_type=task.correlation_type,
                    correlation_id=task.correlation_id,
                ),
                node_conf.TASK_CANCEL_GRACE_SECONDS,
            )
            _sync_task_info(task)
            redis_store.push_task_stream(
                task_id=str(task.id),
                message=_terminal_stream_message(task),
            )
            _project_terminal_node_task(task=task)
            marked += 1
    return marked


def _send_cancel_command(*, task: NodeTask) -> None:
    from apps.node.ws.downlink import send_task_cancel

    try:
        send_task_cancel(task=task)
    except _DOWNLINK_ERRORS as exc:
        logger.warning("cancel send failed task=%s: %s", task.id, exc)


@transaction.atomic
def fail_active_tasks_for_node(*, node_id: int, reason: str) -> int:
    qs = NodeTask.objects.select_for_update().filter(
        node_id=node_id,
        status__in=_ACTIVE_STATUSES,
    )
    count = 0
    for task in qs:
        if _task_has_detached_marker(task):
            continue
        task.status = NodeTask.Status.FAILED
        task.last_error = reason[:2000]
        task.save(update_fields=["status", "last_error", "updated_at"])
        _sync_task_info(task)
        logger.warning(
            "agent task failed (node offline) %s error=%s",
            task_log_context(node_id=node_id, task_id=str(task.id), kind=task.kind),
            reason[:200],
        )
        redis_store.push_task_stream(
            task_id=str(task.id),
            message=_terminal_stream_message(task),
        )
        from apps.node.services.internal.task_offline_reconcile import (
            sync_platform_tasks_for_node_task,
        )

        sync_platform_tasks_for_node_task(node_task=task)
        count += 1
    return count


def sweep_watchdog_timeouts(
    *, queryset: QuerySet[NodeTask] | None = None, limit: int = 500
) -> int:
    now = timezone.now()
    from apps.protection.conf import BACKUP_STALL_CANCEL_KEY, PROTECTION_BACKUP_CORRELATION_TYPE

    stalled = Q(
        correlation_type=PROTECTION_BACKUP_CORRELATION_TYPE,
        **{f"payload__{BACKUP_STALL_CANCEL_KEY}": True},
    )
    qs = queryset
    if qs is None:
        qs = NodeTask.objects.filter(
            status__in=_ACTIVE_STATUSES,
            watchdog_deadline_at__lt=now,
        ).exclude(
            Q(correlation_type=node_conf.LIFECYCLE_CORRELATION_TYPE)
            & (
                # Missing JSON paths yield SQL NULL. Guard each comparison
                # so NOT(detached) still includes tasks with no progress yet.
                Q(result__mode__isnull=False, result__mode="local_detached")
                | Q(
                    result__last_progress__mode__isnull=False,
                    result__last_progress__mode="local_detached",
                )
            )
        )
    ids = list(
        qs.exclude(pk__in=NodeTask.objects.filter(stalled).values("pk"))
        .order_by("watchdog_deadline_at", "pk").values_list("pk", flat=True)[
            : int(limit)
        ]
    )
    uplink_activities = redis_store.get_task_uplink_activities(
        task_ids=[str(task_id) for task_id in ids]
    )

    marked = 0
    for pk in ids:
        with transaction.atomic():
            task = (
                NodeTask.objects.select_for_update()
                .filter(
                    pk=pk,
                    status__in=_ACTIVE_STATUSES,
                    watchdog_deadline_at__lt=timezone.now(),
                )
                .first()
            )
            if task is None:
                continue
            if task.correlation_type == PROTECTION_BACKUP_CORRELATION_TYPE and task.payload.get(BACKUP_STALL_CANCEL_KEY):
                continue
            if _tracks_workflow_cancellation(task) and task.cancel_requested_at is not None:
                continue
            if _task_has_detached_marker(task):
                # Detached upgrade/uninstall has an independent durable
                # lifecycle deadline and coordinator. The generic execution
                # watchdog must not race it and publish a misleading timeout.
                continue
            # ACK-capable commands have a separate delivery/acceptance
            # watchdog. The reconciliation sweep owns its bounded deadline
            # and structured terminal reason; the execution watchdog must not
            # turn queue wait into a false WATCHDOG_STALL.
            if (
                task.status == NodeTask.Status.PENDING
                and task.accepted_at is None
                and (
                    task.delivery_attempt_count > 0
                    or task_uses_command_ack(task)
                    or _is_durable_repository_stop(task)
                )
            ):
                continue
            uplink_activity = uplink_activities.get(str(task.id))
            try:
                received_at = float((uplink_activity or {}).get("received_at", 0))
            except (TypeError, ValueError):
                received_at = 0
            activity_age = max(0.0, timezone.now().timestamp() - received_at)
            message_type = str((uplink_activity or {}).get("message_type", ""))
            projection_grace = (
                node_conf.TASK_RESULT_UPLINK_PROJECTION_GRACE_SECONDS
                if "result" in message_type.lower()
                else node_conf.TASK_UPLINK_PROJECTION_GRACE_SECONDS
            )
            bounded_remote_execution = _is_source_nas_probe(
                correlation_type=task.correlation_type,
                kind=task.kind,
            ) or _is_repository_initialize_task(
                correlation_type=task.correlation_type,
                kind=task.kind,
            )
            result_projection_pending = "result" in message_type.lower()
            # Download-capable Agents already use the durable progress lease
            # above. A recent task.alive/task.progress marker must not keep
            # extending the generic projection grace while the byte counter
            # remains stalled; only a terminal result may still need grace.
            download_progress_projection = _uses_upgrade_download_progress(task)
            if (
                received_at > 0
                and activity_age < projection_grace
                and (not bounded_remote_execution or result_projection_pending)
                and (not download_progress_projection or result_projection_pending)
            ):
                remaining_grace = max(
                    1,
                    int(projection_grace - activity_age),
                )
                task.watchdog_deadline_at = timezone.now() + timezone.timedelta(
                    seconds=remaining_grace
                )
                task.save(update_fields=["watchdog_deadline_at", "updated_at"])
                logger.info(
                    "agent task watchdog deferred for queued uplink %s "
                    "message_type=%s remaining_grace_seconds=%s",
                    task_log_context(
                        node_id=task.node_id,
                        task_id=str(task.id),
                        kind=task.kind,
                    ),
                    message_type or "unknown",
                    remaining_grace,
                )
                continue
            task.status = NodeTask.Status.TIMEOUT
            if "result" in message_type.lower():
                merged = dict(task.result or {})
                merged["diagnostic_error_code"] = "RESULT_ACK_TIMEOUT"
                task.result = merged
                task.last_error = "result acknowledgement timeout"
                update_fields = ["status", "result", "last_error", "updated_at"]
            elif (
                _uses_upgrade_download_progress(task)
                and _download_snapshot(
                    (task.result or {}).get("last_progress")
                    if isinstance(task.result, dict)
                    else None
                )
                is not None
            ):
                merged = dict(task.result or {})
                merged["diagnostic_error_code"] = (
                    "AGENT_PACKAGE_DOWNLOAD_PROGRESS_TIMEOUT"
                )
                task.result = merged
                task.last_error = "Agent package download stopped making progress"
                update_fields = ["status", "result", "last_error", "updated_at"]
            elif (
                task.kind == "agent.upgrade"
                and _is_lifecycle_correlated_task(task)
            ):
                merged = dict(task.result or {})
                merged["diagnostic_error_code"] = "AGENT_UPGRADE_PROGRESS_TIMEOUT"
                task.result = merged
                task.last_error = (
                    "Timed out waiting for upgrade progress. Please retry the upgrade."
                )
                update_fields = ["status", "result", "last_error", "updated_at"]
            else:
                task.last_error = "watchdog timeout (no progress)"
                update_fields = ["status", "last_error", "updated_at"]
            task.save(update_fields=update_fields)
            logger.warning(
                "agent task watchdog timeout %s",
                task_log_context(
                    node_id=task.node_id,
                    task_id=str(task.id),
                    kind=task.kind,
                ),
            )
            _send_cancel_command(task=task)
            _sync_task_info(task)
            redis_store.push_task_stream(
                task_id=str(task.id),
                message=_terminal_stream_message(task),
            )
            from apps.node.services.internal.task_offline_reconcile import (
                sync_platform_tasks_for_node_task,
            )

            sync_platform_tasks_for_node_task(node_task=task)
            marked += 1
    return marked
