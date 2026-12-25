from __future__ import annotations

import ntpath
import posixpath
import logging
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, close_old_connections
from django.db import transaction
from django.utils import timezone

from apps.node.models import Node, NodeTask
from apps.node.models.base import NodeRole
from apps.node.services.interface import (
    AgentTaskSyncResult,
    deliver_agent_task,
    run_agent_task_sync,
    wait_for_agent_task,
)
from apps.node.services.internal.node_registry import agent_connection_status
from apps.protection import conf as protection_conf
from apps.protection.models import (
    BackupConfig,
    BackupSourceSnapshot,
    BackupSourceSnapshotDirectory,
)
from apps.protection.services.backup_source_snapshot import (
    create_source_snapshot,
    mark_source_snapshot_failed,
)
from apps.protection.services.progress.orchestrated_progress import (
    BACKUP_TRANSFER_END,
    BACKUP_TRANSFER_END as _KOPIA_TASK_END,
    BACKUP_TRANSFER_START,
    orchestrated_backup_from_agent_progress,
)
from apps.protection.services.repository_compatibility import (
    validate_backup_repository_compatible,
)
from apps.protection.services.source_execution import (
    ExecutionTarget,
    resolve_source_execution_target,
)
from apps.source.constants import ResourceType
from apps.source.models import SourceResource
from apps.storage.repositories.models import Repository
from apps.storage.repositories.models import RepositoryUsageShard
from apps.source.services.internal.selectable_ids import parse_selectable_id
from apps.storage.services.internal.repository_secrets import (
    build_repository_runtime_payload,
)
from apps.storage.services.internal.repository_workload import (
    RepositoryWorkload,
    lock_repositories_for_workload,
)
from apps.storage.services.internal.repository_usage import (
    assert_repository_quota_available,
)
from apps.storage.services.internal.nas_repository import nas_agent_repository_subdir
from apps.task.models import Task, TaskResource, TaskStep
from apps.task.services.interface import (
    append_task_step_event,
    complete_task,
    create_task,
)
from common.errors import AppError

_ACTIVE_TASK_STATUSES = {
    Task.Status.PENDING,
    Task.Status.WAITING,
    Task.Status.BLOCKED,
    Task.Status.RUNNING,
}
_TASK_TRIGGER_MAP = {
    BackupSourceSnapshot.TriggerType.MANUAL: Task.TriggerType.MANUAL,
    BackupSourceSnapshot.TriggerType.SCHEDULE: Task.TriggerType.SYSTEM,
    BackupSourceSnapshot.TriggerType.RETRY: Task.TriggerType.MANUAL,
    BackupSourceSnapshot.TriggerType.API: Task.TriggerType.MANUAL,
}
_DEFAULT_DIRECTORY_WAIT_TIMEOUT_SECONDS = 3600
_BACKUP_EXECUTION_LOCK_TTL_BUFFER_SECONDS = 600
_BACKUP_EXECUTION_LOCK_VALUE = "running"
_QUOTA_EXCEEDED_ERROR_CODE = "SUBSCRIPTION.QUOTA_EXCEEDED"
_REPOSITORY_QUOTA_EXCEEDED_ERROR_CODE = "BACKUP.REPOSITORY_QUOTA_EXCEEDED"
_TASK_TERMINAL_STATUSES = {
    Task.Status.SUCCESS,
    Task.Status.FAILED,
    Task.Status.CANCELLED,
    Task.Status.TIMEOUT,
}
_NODE_TASK_TERMINAL_STATUSES = {
    NodeTask.Status.SUCCESS,
    NodeTask.Status.FAILED,
    NodeTask.Status.TIMEOUT,
    NodeTask.Status.CANCELED,
}
_DIRECT_NAS_CHECK_TIMEOUT_CODES = {
    "BACKUP_REPOSITORY_CHECK_TIMEOUT",
    "AGENT_TASK_PENDING",
    "REMOTE_RESULT_UNKNOWN",
    "AGENT_ACK_TIMEOUT",
}


def _direct_nas_source_connectivity(
    *, organization_id: int, source_type: str, source_ref_id: int, repository_id: int
) -> str:
    """Return connectivity for the exact source being admitted for backup."""
    node_id = int(source_ref_id) if source_type == "agent" else None
    if source_type == "nas":
        resource = SourceResource.objects.filter(
            organization_id=organization_id,
            id=source_ref_id,
            resource_type=ResourceType.NAS,
            is_deleted=False,
        ).select_related("bound_node").first()
        node_id = int(resource.bound_node_id) if resource and resource.bound_node_id else None
    if not node_id:
        return "unknown"
    node = Node.objects.filter(
        organization_id=organization_id, id=node_id, is_deleted=False
    ).first()
    if node is None or agent_connection_status(node) not in {"online", "reconnecting"}:
        return "unknown"
    shard = RepositoryUsageShard.objects.filter(
        organization_id=organization_id,
        repository_id=repository_id,
        usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
        node_id=node_id,
        repository_subdir=nas_agent_repository_subdir(node_id),
        is_active=True,
    ).first()
    if shard is not None:
        if shard.status == RepositoryUsageShard.Status.SUCCESS:
            return "reachable"
        if shard.status in {
            RepositoryUsageShard.Status.FAILED,
            RepositoryUsageShard.Status.SKIPPED,
        }:
            return "unreachable"
    return "unknown"
_DIRECTORY_TERMINAL_STATUSES = {
    BackupSourceSnapshotDirectory.Status.AVAILABLE,
    BackupSourceSnapshotDirectory.Status.FAILED,
    BackupSourceSnapshotDirectory.Status.DELETED,
}
_MAX_SKIPPED_EVENT_ITEMS = 10
_MAX_FAILURE_EVENT_ITEMS = 10


def _is_global_backup_admission_error(exc: Exception) -> bool:
    return isinstance(exc, AppError) and exc.code in {
        _QUOTA_EXCEEDED_ERROR_CODE,
        _REPOSITORY_QUOTA_EXCEEDED_ERROR_CODE,
    }


def _should_raise_backup_admission_error(
    exc: Exception,
    *,
    trigger_type: str,
) -> bool:
    if not _is_global_backup_admission_error(exc):
        return False
    if exc.code == _QUOTA_EXCEEDED_ERROR_CODE and (exc.meta or {}).get("scope") == "personal_subscription":
        return False
    if (
        isinstance(exc, AppError)
        and exc.code == _REPOSITORY_QUOTA_EXCEEDED_ERROR_CODE
        and str(trigger_type).strip().lower()
        == BackupSourceSnapshot.TriggerType.SCHEDULE
    ):
        return False
    return True


def _backup_admission_error_meta(exc: Exception) -> dict:
    if not isinstance(exc, AppError) or exc.code not in {
        _QUOTA_EXCEEDED_ERROR_CODE, "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE", "SUBSCRIPTION.RECOVERY_ONLY",
    }:
        return {}
    allowed = ("scope", "quota_type")
    if exc.code == _QUOTA_EXCEEDED_ERROR_CODE:
        allowed += ("used", "limit", "user_id")
    if exc.code == _QUOTA_EXCEEDED_ERROR_CODE and (exc.meta or {}).get("scope") == "personal_subscription":
        allowed += ("upgrade_available",)
    if exc.code == "SUBSCRIPTION.RECOVERY_ONLY" and (exc.meta or {}).get("scope") == "personal_subscription":
        allowed += ("user_id",)
    if exc.code == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE" and (exc.meta or {}).get("scope") == "organization":
        allowed += ("blocking_repository_ids", "blocking_repositories_truncated")
    if exc.code == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE" and (exc.meta or {}).get("scope") == "personal_subscription":
        allowed += ("user_id",)
    return {"error_meta": {key: exc.meta[key] for key in allowed if key in (exc.meta or {})}}


_BACKUP_QUOTA_RESULT_CODES = {
    _QUOTA_EXCEEDED_ERROR_CODE,
    "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
    "SUBSCRIPTION.RECOVERY_ONLY",
}
_BACKUP_QUOTA_RESULT_MESSAGES = {
    _QUOTA_EXCEEDED_ERROR_CODE: "Personal backup storage quota exhausted.",
    "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE": "Personal backup storage usage is not yet available.",
    "SUBSCRIPTION.RECOVERY_ONLY": "New personal backups are paused while the subscription is expired.",
}


def node_quota_error_meta(result: dict[str, Any] | None) -> dict[str, Any]:
    """Keep allowlisted quota fields from a node-task result."""
    payload = result if isinstance(result, dict) else {}
    code = str(payload.get("error_code") or "")
    meta = payload.get("error_meta")
    if code not in _BACKUP_QUOTA_RESULT_CODES or not isinstance(meta, dict):
        return {}
    allowed = ("scope", "quota_type")
    if code == _QUOTA_EXCEEDED_ERROR_CODE:
        allowed += ("used", "limit", "user_id")
    if code == _QUOTA_EXCEEDED_ERROR_CODE and meta.get("scope") == "personal_subscription":
        allowed += ("upgrade_available",)
    if code == "SUBSCRIPTION.RECOVERY_ONLY" and meta.get("scope") == "personal_subscription":
        allowed += ("user_id",)
    if code == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE" and meta.get("scope") == "organization":
        allowed += ("blocking_repository_ids", "blocking_repositories_truncated")
    if code == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE" and meta.get("scope") == "personal_subscription":
        allowed += ("user_id",)
    selected = {key: meta[key] for key in allowed if key in meta}
    return {"error_meta": selected} if selected else {}


logger = logging.getLogger(__name__)

_KOPIA_TASK_SPAN = _KOPIA_TASK_END - BACKUP_TRANSFER_START

_AGENT_PHASE_KOPIA_PERCENT = {
    "started": 1.0,
    "repository_prepare": 3.0,
    "repository_ready": 8.0,
    "snapshot_start": 10.0,
    "kopia_snapshot": 10.0,
    "hashing": 15.0,
    "uploading": 50.0,
    "running": 12.0,
    "snapshot_created": 100.0,
}


@dataclass(frozen=True)
class RequestedBackupSource:
    source_type: str
    source_ref_id: int


def _task_progress(value: int | float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _progress_number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _kopia_percent_from_agent_progress(progress: dict[str, Any]) -> float | None:
    for key in ("kopia_percent", "percent"):
        parsed = _progress_number(progress.get(key))
        if parsed is not None:
            return max(0.0, min(100.0, parsed))
    for key in ("kopia_phase", "phase"):
        phase = str(progress.get(key) or "").strip().lower()
        if phase in _AGENT_PHASE_KOPIA_PERCENT:
            return _AGENT_PHASE_KOPIA_PERCENT[phase]
    return None


def _backup_progress_for_directory(
    *,
    directory_index: int,
    total_dirs: int,
    kopia_percent: float,
) -> tuple[float, float]:
    _ = directory_index, total_dirs
    step_progress = max(0.0, min(100.0, kopia_percent))
    task_progress = min(
        BACKUP_TRANSFER_END - 0.01,
        BACKUP_TRANSFER_START + (step_progress / 100.0) * _KOPIA_TASK_SPAN,
    )
    return step_progress, task_progress


def _backup_success_progress(
    successful_directory_count: int, total_dirs: int
) -> tuple[float, float]:
    total = max(total_dirs, 1)
    successful = max(0, min(successful_directory_count, total))
    success_ratio = successful / total
    step_progress = success_ratio * 100.0
    task_progress = BACKUP_TRANSFER_START + success_ratio * _KOPIA_TASK_SPAN
    return step_progress, task_progress


def _apply_backup_agent_progress(
    *,
    task: Task,
    directory_index: int,
    total_dirs: int,
    progress: dict[str, Any],
    last_applied_percent: dict[str, float],
) -> None:
    _ = directory_index, total_dirs, last_applied_percent
    task_progress = orchestrated_backup_from_agent_progress(
        task=task, progress=progress
    )
    if task_progress is None:
        return
    kopia_percent = _kopia_percent_from_agent_progress(progress)
    step_progress = kopia_percent if kopia_percent is not None else 0.0
    _set_step_status(
        task=task,
        step_name="kopia_snapshot",
        status=TaskStep.Status.RUNNING,
        progress=step_progress,
        task_progress=task_progress,
    )


def _directory_wait_timeout_seconds() -> int:
    raw_value = getattr(
        settings,
        "PROTECTION_BACKUP_DIRECTORY_TIMEOUT_SECONDS",
        _DEFAULT_DIRECTORY_WAIT_TIMEOUT_SECONDS,
    )
    try:
        return max(1, int(raw_value))
    except (TypeError, ValueError):
        return _DEFAULT_DIRECTORY_WAIT_TIMEOUT_SECONDS


def _step(task: Task, step_name: str) -> TaskStep | None:
    return TaskStep.objects.filter(task=task, step_name=step_name).first()


def _set_step_status(
    *,
    task: Task,
    step_name: str,
    status: str,
    progress: int | float | Decimal | None = None,
    task_progress: int | float | Decimal | None = None,
    current_step: str | None = None,
) -> None:
    step = _step(task, step_name)
    if step is not None:
        update_fields = ["status"]
        step.status = status
        if progress is not None:
            step.progress = _task_progress(progress)
            update_fields.append("progress")
        step.save(update_fields=update_fields)
    task_updates: list[str] = []
    if current_step is not None:
        task.current_step = current_step
        task_updates.append("current_step")
    if task_progress is not None:
        current = float(task.progress or 0)
        next_progress = float(task_progress)
        if next_progress > current:
            task.progress = _task_progress(next_progress)
            task_updates.append("progress")
    if task_updates:
        task_updates.append("updated_at")
        task.save(update_fields=task_updates)


def _finalize_remaining_steps(task: Task, *, failed_step: str | None = None) -> None:
    for step in task.steps.all():
        if step.step_name == failed_step:
            continue
        if step.status in {
            TaskStep.Status.SUCCESS,
            TaskStep.Status.FAILED,
            TaskStep.Status.SKIPPED,
        }:
            continue
        step.status = TaskStep.Status.SKIPPED
        step.progress = _task_progress(0)
        step.save(update_fields=["status", "progress"])


def _is_windows_path(path: str) -> bool:
    return "\\" in path or (len(path) >= 2 and path[1] == ":")


def _clean_path(path: str) -> str:
    value = str(path or "").strip()
    if not value:
        return ""
    if _is_windows_path(value):
        return ntpath.normpath(value)
    return posixpath.normpath(value)


def _is_subpath(root: str, path: str) -> bool:
    clean_root = _clean_path(root)
    clean_path = _clean_path(path)
    if not clean_root or not clean_path:
        return False
    if _is_windows_path(clean_root) or _is_windows_path(clean_path):
        root_cmp = ntpath.normcase(clean_root.rstrip("\\/"))
        path_cmp = ntpath.normcase(clean_path.rstrip("\\/"))
        return path_cmp == root_cmp or path_cmp.startswith(root_cmp + "\\")
    root_cmp = clean_root.rstrip("/") or "/"
    path_cmp = clean_path.rstrip("/") or "/"
    return path_cmp == root_cmp or path_cmp.startswith(root_cmp + "/")


def _source_display_name(
    *, organization_id: int, source_type: str, source_ref_id: int
) -> str:
    if source_type == "agent":
        node = Node.objects.filter(
            organization_id=organization_id,
            id=source_ref_id,
            role=NodeRole.AGENT,
            is_deleted=False,
        ).first()
        return str(node.name if node else f"agent:{source_ref_id}")
    resource = SourceResource.objects.filter(
        organization_id=organization_id,
        id=source_ref_id,
        resource_type=ResourceType.NAS,
        is_deleted=False,
    ).first()
    return str(resource.name if resource else f"nas:{source_ref_id}")


def _normalize_sources(
    *,
    sources: list[dict[str, Any]] | None = None,
    source_ids: list[str] | None = None,
) -> list[RequestedBackupSource]:
    deduped: dict[tuple[str, int], RequestedBackupSource] = {}
    for item in sources or []:
        source_type = str(item.get("source_type") or "").strip().lower()
        if source_type not in {"agent", "nas"}:
            raise ValidationError({"sources": "source_type must be agent or nas."})
        try:
            source_ref_id = int(item.get("source_ref_id") or 0)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                {"sources": "source_ref_id must be a positive integer."}
            ) from exc
        if source_ref_id <= 0:
            raise ValidationError(
                {"sources": "source_ref_id must be a positive integer."}
            )
        key = (source_type, source_ref_id)
        deduped[key] = RequestedBackupSource(
            source_type=source_type, source_ref_id=source_ref_id
        )
    for source_id in source_ids or []:
        parsed = parse_selectable_id(str(source_id))
        if parsed is None or parsed[0] not in {"agent", "nas"}:
            raise ValidationError({"source_ids": f"Invalid source id: {source_id}"})
        key = (parsed[0], parsed[1])
        deduped[key] = RequestedBackupSource(
            source_type=parsed[0], source_ref_id=parsed[1]
        )
    if not deduped:
        raise ValidationError({"sources": "At least one backup source is required."})
    return list(deduped.values())


def _backup_config_sources(
    *,
    organization_id: int,
    backup_config_ids: list[int] | None,
) -> list[RequestedBackupSource]:
    if not backup_config_ids:
        return []
    configs = BackupConfig.objects.filter(
        organization_id=organization_id,
        id__in=backup_config_ids,
    ).order_by("id")
    deduped: dict[tuple[str, int], RequestedBackupSource] = {}
    for config in configs:
        key = (config.source_type, config.source_ref_id)
        deduped[key] = RequestedBackupSource(
            source_type=config.source_type,
            source_ref_id=config.source_ref_id,
        )
    return list(deduped.values())


def _validate_selected_sources(
    *, organization_id: int, sources: list[RequestedBackupSource]
) -> None:
    for source in sources:
        if source.source_type == "agent":
            exists = Node.objects.filter(
                organization_id=organization_id,
                id=source.source_ref_id,
                role=NodeRole.AGENT,
                is_deleted=False,
            ).exists()
        else:
            exists = SourceResource.objects.filter(
                organization_id=organization_id,
                id=source.source_ref_id,
                resource_type=ResourceType.NAS,
                is_deleted=False,
            ).exists()
        if not exists:
            raise ValidationError(
                {
                    "sources": f"Backup source not found: {source.source_type}:{source.source_ref_id}"
                }
            )


def _load_backup_configs(
    *,
    organization_id: int,
    sources: list[RequestedBackupSource],
    backup_config_ids: list[int] | None = None,
) -> dict[tuple[str, int], list[BackupConfig]]:
    queryset = BackupConfig.objects.filter(
        organization_id=organization_id
    ).prefetch_related("directories")
    if backup_config_ids:
        queryset = queryset.filter(id__in=backup_config_ids)
    configs = list(queryset.order_by("id"))
    config_map = {(config.source_type, config.source_ref_id): [] for config in configs}
    for config in configs:
        config_map.setdefault((config.source_type, config.source_ref_id), []).append(
            config
        )

    if backup_config_ids:
        found_ids = {config.id for config in configs}
        missing_ids = sorted({int(value) for value in backup_config_ids} - found_ids)
        if missing_ids:
            raise ValidationError(
                {
                    "backup_config_ids": f"Backup configs not found: {', '.join(str(v) for v in missing_ids)}"
                }
            )
        selected_sources = {
            (source.source_type, source.source_ref_id) for source in sources
        }
        invalid = [
            config.id
            for config in configs
            if (config.source_type, config.source_ref_id) not in selected_sources
        ]
        if invalid:
            raise ValidationError(
                {
                    "backup_config_ids": f"Backup configs do not belong to the selected sources: {', '.join(str(v) for v in invalid)}"
                }
            )
    return config_map


def find_active_backup_task(
    *,
    organization_id: int,
    source_type: str,
    source_ref_id: int,
    backup_config_id: int,
) -> Task | None:
    active_tasks = Task.objects.filter(
        organization_id=organization_id,
        task_type=Task.Type.BACKUP,
        status__in=_ACTIVE_TASK_STATUSES,
    ).order_by("-created_at", "-id")
    for task in active_tasks:
        payload = task.request_payload if isinstance(task.request_payload, dict) else {}
        if (
            str(payload.get("source_type") or "") == source_type
            and int(payload.get("source_ref_id") or 0) == source_ref_id
            and int(payload.get("backup_config_id") or 0) == backup_config_id
        ):
            return task
    from apps.source.services.internal.source_operation_fence import (
        product_task_is_stopping,
    )

    terminal_tasks = Task.objects.filter(
        organization_id=organization_id,
        task_type=Task.Type.BACKUP,
        status__in=(Task.Status.CANCELLED, Task.Status.FAILED),
    ).order_by("-created_at", "-id")
    for task in terminal_tasks:
        payload = task.request_payload if isinstance(task.request_payload, dict) else {}
        if (
            str(payload.get("source_type") or "") == source_type
            and int(payload.get("source_ref_id") or 0) == source_ref_id
            and int(payload.get("backup_config_id") or 0) == backup_config_id
            and product_task_is_stopping(
                organization_id=organization_id,
                task=task,
            )
        ):
            return task
    return None


def _existing_snapshot_by_idempotency(
    *,
    organization_id: int,
    idempotency_key: str,
) -> BackupSourceSnapshot | None:
    return BackupSourceSnapshot.objects.filter(
        organization_id=organization_id,
        idempotency_key=str(idempotency_key).strip(),
    ).first()


def _existing_snapshot_result(
    *,
    organization_id: int,
    snapshot: BackupSourceSnapshot,
) -> dict[str, Any]:
    """Build the stable API result for an already accepted backup request."""
    task = Task.objects.filter(
        organization_id=organization_id,
        id=snapshot.task_id,
    ).first()
    return {
        "task_id": task.id if task is not None else snapshot.task_id,
        "task_uuid": (
            str(task.task_uuid) if task is not None else str(snapshot.task_uuid)
        ),
        "source_snapshot_id": snapshot.id,
        "source_snapshot_status": snapshot.status,
        "status": "skipped",
        "message": "A backup task already exists for this idempotency key.",
    }


def _backup_execution_lock_key(*, organization_id: int, task_uuid: str) -> str:
    return f"protection:backup:run:{organization_id}:{task_uuid}"


def _acquire_backup_execution_lock(*, organization_id: int, task_uuid: str) -> bool:
    # Short lock — orchestrator ticks are idempotent; prevents duplicate concurrent advances.
    ttl = max(
        120, int(protection_conf.PROTECTION_BACKUP_RECONCILE_INTERVAL_SECONDS) * 4
    )
    return bool(
        cache.add(
            _backup_execution_lock_key(
                organization_id=organization_id,
                task_uuid=task_uuid,
            ),
            _BACKUP_EXECUTION_LOCK_VALUE,
            timeout=ttl,
        )
    )


def _release_backup_execution_lock(*, organization_id: int, task_uuid: str) -> None:
    cache.delete(
        _backup_execution_lock_key(
            organization_id=organization_id,
            task_uuid=task_uuid,
        )
    )


def _queue_backup_execution(
    *,
    organization_id: int,
    task_uuid: str,
    source_snapshot_id: int,
) -> None:
    execution_backend = (
        str(
            getattr(settings, "PROTECTION_BACKUP_EXECUTION_BACKEND", "celery")
            or "celery"
        )
        .strip()
        .lower()
    )
    if execution_backend != "celery":
        thread = threading.Thread(
            target=_run_backup_task_in_thread,
            kwargs={
                "organization_id": organization_id,
                "task_uuid": task_uuid,
                "source_snapshot_id": source_snapshot_id,
            },
            name=f"protection-backup-{task_uuid}",
            daemon=True,
        )
        thread.start()
        return

    from apps.protection.tasks.backup import execute_backup_source_task

    try:
        execute_backup_source_task.delay(
            organization_id=organization_id,
            task_uuid=task_uuid,
            source_snapshot_id=source_snapshot_id,
        )
    except Exception as exc:
        task = Task.objects.filter(
            organization_id=organization_id,
            task_uuid=task_uuid,
        ).first()
        snapshot = BackupSourceSnapshot.objects.filter(
            organization_id=organization_id,
            id=source_snapshot_id,
        ).first()
        message = f"Failed to queue backup execution: {exc}"
        if snapshot is not None:
            mark_source_snapshot_failed(
                source_snapshot=snapshot,
                error_code="BACKUP_QUEUE_FAILED",
                error_message=message,
            )
        if task is not None:
            complete_task(
                task_uuid=task.task_uuid,
                organization_id=organization_id,
                status=Task.Status.FAILED,
                progress=0,
                result_payload={
                    "source_snapshot_id": source_snapshot_id,
                    "source_snapshot_status": BackupSourceSnapshot.Status.FAILED,
                },
                error_code="BACKUP_QUEUE_FAILED",
                error_message=message,
            )


def _run_backup_task_in_thread(
    *,
    organization_id: int,
    task_uuid: str,
    source_snapshot_id: int,
) -> None:
    close_old_connections()
    try:
        run_backup_task(
            organization_id=organization_id,
            task_uuid=task_uuid,
            source_snapshot_id=source_snapshot_id,
        )
    except Exception:
        logger.exception(
            "Backup task execution failed in local background thread: task_uuid=%s source_snapshot_id=%s",
            task_uuid,
            source_snapshot_id,
        )
    finally:
        close_old_connections()


def assert_backup_storage_admission(*, organization, repository: Repository) -> None:
    from apps.subscription.services.interface import enforce_license_quota, enforce_repository_user_quota

    enforce_license_quota(organization, "max_storage_bytes", additional=0)
    assert_repository_quota_available(repository)
    enforce_repository_user_quota(repository)


def start_backup_tasks(
    *,
    organization_id: int,
    sources: list[dict[str, Any]] | None = None,
    source_ids: list[str] | None = None,
    backup_config_ids: list[int] | None = None,
    trigger_type: str = BackupSourceSnapshot.TriggerType.MANUAL,
    idempotency_key: str | None = None,
    requested_by_id: int | None = None,
) -> dict[str, Any]:
    check_deadline = time.monotonic() + min(15, max(1, protection_conf.PROTECTION_BACKUP_REPOSITORY_CHECK_TIMEOUT_SECONDS))
    from apps.iam.models import Organization

    # Manual, API and scheduled backups all enter here. Resolve the organization
    # once, but defer quota admission until the idempotency and active-task
    # checks prove that this request will create a new storage write.
    organization = Organization.objects.get(pk=organization_id)

    requested_sources = (
        _normalize_sources(sources=sources, source_ids=source_ids)
        if sources or source_ids
        else []
    )
    if not requested_sources:
        requested_sources = _backup_config_sources(
            organization_id=organization_id,
            backup_config_ids=backup_config_ids,
        )
    _validate_selected_sources(
        organization_id=organization_id, sources=requested_sources
    )
    config_map = _load_backup_configs(
        organization_id=organization_id,
        sources=requested_sources,
        backup_config_ids=backup_config_ids,
    )

    batch_key = str(
        idempotency_key or timezone.now().strftime("%Y%m%d%H%M%S%f")
    ).strip()
    results: list[dict[str, Any]] = []
    created_count = 0
    skipped_count = 0

    for source in requested_sources:
        configs = config_map.get((source.source_type, source.source_ref_id), [])
        if not configs:
            skipped_count += 1
            results.append(
                {
                    "source_type": source.source_type,
                    "source_ref_id": source.source_ref_id,
                    "backup_config_id": None,
                    "task_id": None,
                    "task_uuid": None,
                    "source_snapshot_id": None,
                    "source_snapshot_status": None,
                    "status": "skipped",
                    "message": "No backup config is bound to the selected source.",
                }
            )
            continue

        source_name = _source_display_name(
            organization_id=organization_id,
            source_type=source.source_type,
            source_ref_id=source.source_ref_id,
        )
        for config in configs:
            if config.status != BackupConfig.Status.ACTIVE:
                skipped_count += 1
                provisioning_error_code = (
                    str(config.provisioning_error_code or "").strip() or None
                )
                if config.status == BackupConfig.Status.PROVISIONING:
                    status_message = "Target storage validation is still running."
                    provisioning_error_code = None
                elif config.status == BackupConfig.Status.PROVISION_FAILED:
                    provisioning_error_message = str(
                        config.provisioning_error_message or ""
                    ).strip()
                    status_message = provisioning_error_message or (
                        "Target storage validation failed. Resolve the issue "
                        "and retry validation."
                    )
                else:
                    provisioning_error_code = None
                    status_message = (
                        "Target storage validation failed. Resolve the issue "
                        "and retry validation."
                    )
                results.append(
                    {
                        "source_type": source.source_type,
                        "source_ref_id": source.source_ref_id,
                        "backup_config_id": config.id,
                        "task_id": None,
                        "task_uuid": None,
                        "source_snapshot_id": None,
                        "source_snapshot_status": None,
                        "status": "skipped",
                        "error_code": provisioning_error_code,
                        "message": status_message,
                    }
                )
                continue
            item_idempotency_key = (
                f"{batch_key}:{source.source_type}:{source.source_ref_id}:{config.id}"
            )
            # A replay reads an already accepted operation. Resolve it before
            # repository admission or remote Direct NAS initialization.
            existing_snapshot = _existing_snapshot_by_idempotency(
                organization_id=organization_id,
                idempotency_key=item_idempotency_key,
            )
            if existing_snapshot is not None:
                skipped_count += 1
                results.append(
                    {
                        "source_type": source.source_type,
                        "source_ref_id": source.source_ref_id,
                        "backup_config_id": config.id,
                        **_existing_snapshot_result(
                            organization_id=organization_id,
                            snapshot=existing_snapshot,
                        ),
                    }
                )
                continue

            repository = None
            try:
                with transaction.atomic():
                    from apps.source.services.internal.source_operation_fence import (
                        assert_source_product_operation_allowed,
                    )

                    assert_source_product_operation_allowed(
                        organization_id=organization_id,
                        source_type=source.source_type,
                        source_ref_id=source.source_ref_id,
                    )
                validate_backup_repository_compatible(
                    organization_id=organization_id,
                    source_type=source.source_type,
                    source_ref_id=source.source_ref_id,
                    repository_id=config.repository_id,
                )
                repository = Repository.objects.get(
                    organization_id=organization_id,
                    id=config.repository_id,
                )
                if (
                    repository.repo_type == Repository.Type.NAS
                    and not repository.bind_node_type
                    and not repository.bind_node_id
                ):
                    from apps.protection.services.backup_config import (
                        ensure_direct_nas_repository_for_backup,
                    )

                    # Fail-fast quota checks only. Do not wait on the Agent
                    # inside this transaction: run_agent_task_sync must commit
                    # the NodeTask before uplink can persist accept/result.
                    # Task/snapshot creation re-checks the license quota in
                    # its consuming transaction after initialization returns.
                    with transaction.atomic():
                        locked_repository = Repository.objects.select_for_update().get(
                            organization_id=organization_id,
                            id=repository.id,
                        )
                        assert_backup_storage_admission(
                            organization=organization, repository=locked_repository,
                        )
                    ensure_direct_nas_repository_for_backup(
                        organization_id=organization_id,
                        source_type=source.source_type,
                        source_ref_id=source.source_ref_id,
                        repository_id=repository.id,
                        check_deadline=check_deadline,
                    )
                # Directory size is refreshed asynchronously for every new
                # backup because configured path contents can change without a
                # config edit. Never block the Backup Now request on path.size.
            except (ValidationError, AppError) as exc:
                if _should_raise_backup_admission_error(
                    exc,
                    trigger_type=trigger_type,
                ):
                    raise
                skipped_count += 1
                diagnostic = (
                    _validation_message(exc)
                    if isinstance(exc, ValidationError)
                    else str(getattr(exc, "diagnostic", "") or exc)
                )
                connectivity = _direct_nas_source_connectivity(
                    organization_id=organization_id,
                    source_type=source.source_type,
                    source_ref_id=source.source_ref_id,
                    repository_id=config.repository_id,
                ) if repository is not None and repository.repo_type == Repository.Type.NAS and not repository.bind_node_id and not repository.bind_node_type else "unknown"
                error_code = None
                if repository is not None and repository.repo_type == Repository.Type.NAS and not repository.bind_node_id and not repository.bind_node_type:
                    lower_diagnostic = diagnostic.lower()
                    if (isinstance(exc, AppError) and exc.code in _DIRECT_NAS_CHECK_TIMEOUT_CODES) or "timed out" in lower_diagnostic or "timeout" in lower_diagnostic:
                        error_code = (
                            "BACKUP_REPOSITORY_CHECK_TIMEOUT"
                            if connectivity == "reachable"
                            else "BACKUP_REPOSITORY_UNREACHABLE"
                            if connectivity == "unreachable"
                            else "BACKUP_REPOSITORY_CHECK_UNAVAILABLE"
                        )
                    elif any(marker in lower_diagnostic for marker in ("mount point", "not accessible", "stale file handle", "no such file or directory")):
                        error_code = "BACKUP_REPOSITORY_UNREACHABLE"
                    if error_code == "BACKUP_REPOSITORY_CHECK_TIMEOUT":
                        diagnostic = "NAS repository check timed out. Confirm the NAS is accessible, the shared path is valid, and the mount is healthy, then retry."
                    elif error_code == "BACKUP_REPOSITORY_UNREACHABLE":
                        diagnostic = "Cannot start backup: the NAS repository is currently unreachable. Check that the NAS is online, the shared path is correct, and the mount is present, then retry."
                    elif error_code == "BACKUP_REPOSITORY_CHECK_UNAVAILABLE":
                        diagnostic = "Cannot verify the NAS repository right now. Check the source Agent and NAS mount status, then retry."
                results.append(
                    {
                        "source_type": source.source_type,
                        "source_ref_id": source.source_ref_id,
                        "backup_config_id": config.id,
                        "task_id": None,
                        "task_uuid": None,
                        "source_snapshot_id": None,
                        "source_snapshot_status": None,
                        "status": (
                            "conflict"
                            if isinstance(exc, AppError)
                            and exc.code == "RESTORE.ALREADY_RUNNING"
                            else "failed"
                        ),
                        **({"error_code": error_code or exc.code} if error_code or isinstance(exc, AppError) else {}),
                        **_backup_admission_error_meta(exc),
                        "message": diagnostic if error_code else (_validation_message(exc) if isinstance(exc, ValidationError) else str(exc)),
                    }
                )
                continue

            task_display_name = f"Backup {source_name}"
            task_trigger_type = _TASK_TRIGGER_MAP.get(
                str(trigger_type).strip().lower(),
                Task.TriggerType.MANUAL,
            )
            snapshot_trigger_type = (
                BackupSourceSnapshot.TriggerType.SCHEDULE
                if task_trigger_type == Task.TriggerType.SYSTEM
                else BackupSourceSnapshot.TriggerType.MANUAL
            )
            existing_result: dict[str, Any] | None = None
            task: Task | None = None
            snapshot: BackupSourceSnapshot | None = None
            try:
                with transaction.atomic():
                    from apps.source.services.internal.source_operation_fence import (
                        assert_source_product_operation_allowed,
                    )

                    assert_source_product_operation_allowed(
                        organization_id=organization_id,
                        source_type=source.source_type,
                        source_ref_id=source.source_ref_id,
                    )
                    locked_config = BackupConfig.objects.select_for_update().get(
                        organization_id=organization_id,
                        id=config.id,
                    )
                    existing_snapshot = _existing_snapshot_by_idempotency(
                        organization_id=organization_id,
                        idempotency_key=item_idempotency_key,
                    )
                    if existing_snapshot is not None:
                        existing_result = _existing_snapshot_result(
                            organization_id=organization_id,
                            snapshot=existing_snapshot,
                        )
                    else:
                        active_task = find_active_backup_task(
                            organization_id=organization_id,
                            source_type=source.source_type,
                            source_ref_id=source.source_ref_id,
                            backup_config_id=locked_config.id,
                        )
                        if active_task is not None:
                            existing_result = {
                                "task_id": active_task.id,
                                "task_uuid": str(active_task.task_uuid),
                                "source_snapshot_id": None,
                                "source_snapshot_status": None,
                                "status": "conflict",
                                "message": "A backup task for this source and backup config is already running.",
                            }

                    if existing_result is None:
                        # Keep quota admission in the same transaction as the
                        # consuming task/snapshot write. Replays and active-task
                        # conflicts return their existing result without being
                        # mistaken for new consumption after a quota downgrade.
                        locked_repository = Repository.objects.select_for_update().get(
                            organization_id=organization_id,
                            id=locked_config.repository_id,
                        )
                        assert_backup_storage_admission(
                            organization=organization, repository=locked_repository,
                        )
                        lock_repositories_for_workload(
                            organization_id=organization_id,
                            repository_ids=[locked_config.repository_id],
                            workload=RepositoryWorkload.BACKUP_WRITE,
                        )
                        directory_count = locked_config.directories.count()
                        task = create_task(
                            organization_id=organization_id,
                            task_type=Task.Type.BACKUP,
                            display_name=task_display_name,
                            trigger_type=task_trigger_type,
                            request_payload={
                                **({"execution_actor_id": requested_by_id} if requested_by_id is not None else {}),
                                "source_type": source.source_type,
                                "source_ref_id": source.source_ref_id,
                                "backup_config_id": locked_config.id,
                                "repository_id": locked_config.repository_id,
                                "directory_count": directory_count,
                                "directory_size_refresh_required": True,
                            },
                            resources=[
                                {
                                    "resource_type": TaskResource.Type.BACKUP_SOURCE,
                                    "resource_subtype": source.source_type,
                                    "resource_id": source.source_ref_id,
                                    "is_primary": True,
                                },
                                {
                                    "resource_type": TaskResource.Type.REPOSITORY,
                                    "resource_id": locked_config.repository_id,
                                },
                            ],
                            steps=[
                                {"step_name": "create_logic_snapshot"},
                                {"step_name": "kopia_snapshot"},
                                {"step_name": "finalize_snapshot"},
                            ],
                        )
                        snapshot = create_source_snapshot(
                            organization_id=organization_id,
                            source_type=source.source_type,
                            source_ref_id=source.source_ref_id,
                            backup_config_id=locked_config.id,
                            repository_id=locked_config.repository_id,
                            task_id=task.id,
                            task_uuid=task.task_uuid,
                            trigger_type=snapshot_trigger_type,
                            idempotency_key=item_idempotency_key,
                            directory_count=directory_count,
                            metadata={"task_display_name": task.display_name},
                        )

                        # Queue the latency-sensitive backup orchestration before
                        # the optional directory-size refresh. Both tasks share
                        # the default Celery worker pool, while a size refresh
                        # may legitimately run for several minutes. Registering
                        # it first can occupy the worker pool and leave the
                        # newly-created backup pending even though no backup is
                        # running.
                        transaction.on_commit(
                            lambda org_id=organization_id,
                            task_uuid=str(task.task_uuid),
                            snapshot_id=snapshot.id: _queue_backup_execution(
                                organization_id=org_id,
                                task_uuid=task_uuid,
                                source_snapshot_id=snapshot_id,
                            )
                        )
                        from apps.protection.tasks.directory_size_estimate import (
                            refresh_backup_config_directory_estimates_task,
                        )

                        transaction.on_commit(
                            lambda config_id=locked_config.id,
                            task_uuid=str(
                                task.task_uuid
                            ): refresh_backup_config_directory_estimates_task.delay(
                                config_id=config_id,
                                task_uuid=task_uuid,
                            )
                        )
            except IntegrityError:
                existing_snapshot = _existing_snapshot_by_idempotency(
                    organization_id=organization_id,
                    idempotency_key=item_idempotency_key,
                )
                if existing_snapshot is not None:
                    existing_task = Task.objects.filter(
                        organization_id=organization_id,
                        id=existing_snapshot.task_id,
                    ).first()
                    existing_result = {
                        "task_id": existing_task.id
                        if existing_task is not None
                        else existing_snapshot.task_id,
                        "task_uuid": str(existing_task.task_uuid)
                        if existing_task is not None
                        else str(existing_snapshot.task_uuid),
                        "source_snapshot_id": existing_snapshot.id,
                        "source_snapshot_status": existing_snapshot.status,
                        "status": "skipped",
                        "message": "A backup task already exists for this idempotency key.",
                    }
                else:
                    active_snapshot = BackupSourceSnapshot.objects.filter(
                        organization_id=organization_id,
                        backup_config_id=config.id,
                        status=BackupSourceSnapshot.Status.CREATING,
                    ).first()
                    active_task = (
                        Task.objects.filter(
                            organization_id=organization_id,
                            id=active_snapshot.task_id,
                        ).first()
                        if active_snapshot is not None
                        else None
                    )
                    if active_snapshot is None:
                        raise
                    existing_result = {
                        "task_id": active_task.id
                        if active_task is not None
                        else active_snapshot.task_id,
                        "task_uuid": str(active_task.task_uuid)
                        if active_task is not None
                        else str(active_snapshot.task_uuid),
                        "source_snapshot_id": active_snapshot.id,
                        "source_snapshot_status": active_snapshot.status,
                        "status": "conflict",
                        "message": "A backup task for this source and backup config is already running.",
                    }
            except (ValidationError, AppError) as exc:
                if _should_raise_backup_admission_error(
                    exc,
                    trigger_type=trigger_type,
                ):
                    raise
                skipped_count += 1
                results.append(
                    {
                        "source_type": source.source_type,
                        "source_ref_id": source.source_ref_id,
                        "backup_config_id": config.id,
                        "task_id": None,
                        "task_uuid": None,
                        "source_snapshot_id": None,
                        "source_snapshot_status": None,
                        "status": (
                            "conflict"
                            if isinstance(exc, AppError)
                            and exc.code == "RESTORE.ALREADY_RUNNING"
                            else "failed"
                        ),
                        **({"error_code": exc.code} if isinstance(exc, AppError) else {}),
                        **_backup_admission_error_meta(exc),
                        "message": (
                            _validation_message(exc)
                            if isinstance(exc, ValidationError)
                            else str(exc)
                        ),
                    }
                )
                continue

            if existing_result is not None:
                skipped_count += 1
                results.append(
                    {
                        "source_type": source.source_type,
                        "source_ref_id": source.source_ref_id,
                        "backup_config_id": config.id,
                        **existing_result,
                    }
                )
                continue

            if task is None or snapshot is None:
                raise RuntimeError(
                    "Backup task creation did not produce a task and snapshot."
                )

            created_count += 1
            results.append(
                {
                    "source_type": source.source_type,
                    "source_ref_id": source.source_ref_id,
                    "backup_config_id": config.id,
                    "task_id": task.id,
                    "task_uuid": str(task.task_uuid),
                    "source_snapshot_id": snapshot.id,
                    "source_snapshot_status": snapshot.status,
                    "status": "created",
                    "message": "Backup task created.",
                }
            )

    return {
        "created_count": created_count,
        "skipped_count": skipped_count,
        "results": results,
    }


def reconcile_interrupted_backup_tasks(*, limit: int = 100) -> dict[str, int]:
    from apps.protection.services.backup_orchestrator import reconcile_backup_tasks

    return reconcile_backup_tasks(limit=int(limit))


def _run_backup_task_locked(
    *,
    organization_id: int,
    task_uuid: str,
    source_snapshot_id: int,
) -> dict[str, Any]:
    from apps.protection.services.backup_orchestrator import advance_backup

    logger.info(
        "backup task run started task_uuid=%s source_snapshot_id=%s org_id=%s",
        task_uuid,
        source_snapshot_id,
        organization_id,
    )
    return advance_backup(
        organization_id=organization_id,
        task_uuid=task_uuid,
        source_snapshot_id=source_snapshot_id,
    )


def _resolve_execution_target(
    *, source_snapshot: BackupSourceSnapshot
) -> ExecutionTarget:
    return resolve_source_execution_target(
        organization_id=source_snapshot.organization_id,
        source_type=source_snapshot.source_type,
        source_ref_id=source_snapshot.source_ref_id,
    )


def _repository_runtime_payload(
    *,
    repository: Repository,
    execution_target: ExecutionTarget,
    repository_endpoint_type: object = "external",
    repository_endpoint: object = None,
) -> dict[str, Any]:
    return build_repository_runtime_payload(
        repository=repository,
        execution_target=execution_target,
        repository_endpoint_type=repository_endpoint_type,
        repository_endpoint=repository_endpoint,
    )


def _agent_backup_payload(
    *,
    source_path: str,
    backup_config_dir_id: int,
    repository_payload: dict[str, Any],
    nas_payload: dict[str, Any] | None = None,
    file_filter_payload: dict[str, Any] | None = None,
    backup_policy_payload: dict[str, Any] | None = None,
    compression_payload: dict[str, Any] | None = None,
    operation_id: str = "",
    operation_attempt: int = 0,
) -> dict[str, Any]:
    payload = {
        "source_path": source_path,
        "backup_config_dir_id": backup_config_dir_id,
        "repository": repository_payload,
    }
    if nas_payload:
        payload["nas"] = nas_payload
    if file_filter_payload:
        payload["file_filter"] = file_filter_payload
    if backup_policy_payload:
        payload["backup_policy"] = backup_policy_payload
    if compression_payload:
        payload["compression"] = compression_payload
    if operation_id:
        payload["operation_id"] = operation_id
    if operation_attempt > 0:
        payload["operation_attempt"] = operation_attempt
    return payload


def _int_result(data: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = data.get(key)
        if isinstance(value, bool):
            continue
        try:
            if value not in (None, ""):
                return int(value)
        except (TypeError, ValueError):
            continue
    return 0


_SNAPSHOT_SIZE_KEYS = (
    "size",
    "size_bytes",
    "sizeBytes",
    "total_size",
    "totalSize",
    "total_size_bytes",
    "totalSizeBytes",
    "total_file_size",
    "totalFileSize",
)
_SNAPSHOT_FILE_COUNT_KEYS = (
    "files",
    "file_count",
    "fileCount",
    "total_file_count",
    "totalFileCount",
    "total_files",
    "totalFiles",
    "num_files",
    "numFiles",
)
_SNAPSHOT_DIR_COUNT_KEYS = (
    "dirs",
    "dir_count",
    "dirCount",
    "directory_count",
    "directoryCount",
    "total_dir_count",
    "totalDirCount",
    "total_directory_count",
    "totalDirectoryCount",
    "total_directories",
    "totalDirectories",
    "num_directories",
    "numDirectories",
)
_SNAPSHOT_STATS_KEYS = (
    "stats",
    "summary",
    "summ",
    "snapshot",
    "rootEntry",
    "root_entry",
    "root",
)


def _nested_dict_result(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        value = data.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _int_result_deep(data: dict[str, Any], *keys: str) -> int:
    value = _int_result(data, *keys)
    if value > 0:
        return value
    for nested_key in _SNAPSHOT_STATS_KEYS:
        nested = _nested_dict_result(data, nested_key)
        if nested:
            value = _int_result_deep(nested, *keys)
            if value > 0:
                return value
    return 0


def _optional_nonnegative_int_result_deep(
    data: dict[str, Any],
    *keys: str,
) -> int | None:
    for key in keys:
        if key not in data:
            continue
        value = data.get(key)
        if isinstance(value, bool):
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        return parsed if parsed >= 0 else None
    for nested_key in _SNAPSHOT_STATS_KEYS:
        nested = _nested_dict_result(data, nested_key)
        if nested:
            value = _optional_nonnegative_int_result_deep(nested, *keys)
            if value is not None:
                return value
    return None


def _extract_snapshot_metrics(
    result: dict[str, Any],
    *,
    include_skipped_items: bool = True,
) -> tuple[str, int, int, int, dict[str, Any]]:
    snapshot_id = str(
        result.get("kopia_snapshot_id")
        or result.get("snapshot_id")
        or result.get("id")
        or ""
    ).strip()
    stats = _nested_dict_result(result, *_SNAPSHOT_STATS_KEYS)
    size_bytes = _int_result_deep(result, *_SNAPSHOT_SIZE_KEYS)
    file_count = _int_result_deep(result, *_SNAPSHOT_FILE_COUNT_KEYS)
    dir_count = _int_result_deep(result, *_SNAPSHOT_DIR_COUNT_KEYS)
    new_original_content_bytes = _optional_nonnegative_int_result_deep(
        result,
        "new_original_content_bytes",
        "newOriginalContentBytes",
    )
    new_packed_content_bytes = _optional_nonnegative_int_result_deep(
        result,
        "new_packed_content_bytes",
        "newPackedContentBytes",
    )
    if (
        stats
        or new_original_content_bytes is not None
        or new_packed_content_bytes is not None
    ):
        stats = {
            **stats,
            "size_bytes": size_bytes,
            "file_count": file_count,
            "dir_count": dir_count,
        }
        if new_original_content_bytes is not None:
            stats["new_original_content_bytes"] = new_original_content_bytes
        if new_packed_content_bytes is not None:
            stats["new_packed_content_bytes"] = new_packed_content_bytes
    basis = result.get("storage_stats_basis")
    if basis in {"creation_session_data_v1", "unavailable"}:
        stats["storage_stats_basis"] = basis
    skipped = (
        kopia_snapshot_skipped_metadata(result).get("skipped_details", {})
        if include_skipped_items
        else {}
    )
    if skipped:
        stats = {
            **stats,
            "skipped_item_count": int(skipped.get("count") or 0),
            "skipped_file_count": int(skipped.get("file_count") or 0),
            "skipped_directory_count": int(skipped.get("directory_count") or 0),
            "skipped_special_count": int(skipped.get("special_count") or 0),
        }
    return snapshot_id, size_bytes, file_count, dir_count, stats


def extract_kopia_failure_message(
    result: dict[str, Any] | None, *, last_error: str = ""
) -> str:
    """Pull human-readable Kopia/agent failure text from a NodeTask result payload."""
    if not isinstance(result, dict):
        return str(last_error or "").strip()

    terminal = _extract_kopia_terminal_error(result, last_error=last_error)
    if terminal:
        lower_terminal = terminal.lower()
        if "device or resource busy" in lower_terminal:
            if (
                result.get("snapshot_terminal_side") == "source"
                and result.get("snapshot_terminal_path")
            ):
                return "The backup source reported Device or resource busy."
            return (
                "Backup processing failed: Device or resource busy. "
                "The affected path could not be determined from the available diagnostics."
            )
        return terminal[:2000]

    failure_details = extract_kopia_snapshot_failure_details(result)
    if failure_details and all(
        _is_source_resource_busy_error(item["error"]) for item in failure_details
    ):
        count = max(len(failure_details), _snapshot_failure_count(result))
        noun = "source item" if count == 1 else "source items"
        return (
            f"The backup could not read {count} {noun} because the source reported "
            "Device or resource busy. Review the affected paths and remediation guidance."
        )
    if failure_details and all(
        _is_windows_file_lock_error(item["error"]) for item in failure_details
    ):
        count = len(failure_details)
        noun = "file" if count == 1 else "files"
        pronoun = "it" if count == 1 else "them"
        return (
            f"{count} {noun} could not be read because another process locked "
            f"{pronoun}. Review the failed file list and remediation guidance."
        )
    if failure_details:
        count = max(len(failure_details), _snapshot_failure_count(result))
        noun = "item" if count == 1 else "items"
        return (
            f"The backup could not process {count} source {noun}. "
            "Review the affected items and remediation guidance."
        )

    chunks: list[str] = []
    for key in ("stderr", "stderr_tail", "stdout", "stdout_tail"):
        text = str(result.get(key) or "").strip()
        if text:
            chunks.append(text)

    nested_keys = [
        "policy_reset",
        "policy_apply",
        "snapshot_create",
        "repository_create",
        "repository_connect",
        "repository_status",
    ]
    policy_phase = str(result.get("policy_phase") or "").strip().lower()
    phase_key = f"policy_{policy_phase}"
    if phase_key in nested_keys:
        nested_keys.remove(phase_key)
        nested_keys.insert(0, phase_key)

    for nested_key in nested_keys:
        nested = result.get(nested_key)
        if not isinstance(nested, dict):
            continue
        try:
            exit_code = int(nested.get("exit_code", 0))
        except (TypeError, ValueError):
            exit_code = 0
        if (
            nested_key == "repository_status"
            and "exit_code" in nested
            and exit_code == 0
        ):
            continue
        for key in ("stderr", "stderr_tail", "stdout", "stdout_tail"):
            text = str(nested.get(key) or "").strip()
            if text:
                chunks.append(text)

    combined = "\n".join(chunks)
    if "device or resource busy" in combined.lower():
        return (
            "Backup processing failed: Device or resource busy. "
            "The affected path could not be determined from the available diagnostics."
        )
    interesting: list[str] = []
    for line in combined.splitlines():
        stripped = line.strip().lstrip("!").strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if (
            "error when processing" in lower
            or "fatal error" in lower
            or "permissiondenied" in lower
            or "permission denied" in lower
            or "access denied" in lower
            or "rpc error:" in lower
            or "failed to open repository" in lower
            or "error connecting to repository" in lower
            or lower.startswith("error:")
            or "quota exceeded" in lower
            or "enospc" in lower
            or "no space left" in lower
            or "storage limit reached" in lower
            or "unable to get policy tree" in lower
            or "policy not found" in lower
            or "unable to open" in lower
            or "found " in lower
            and "fatal error" in lower
        ):
            interesting.append(stripped)

    if interesting:
        seen: set[str] = set()
        unique: list[str] = []
        for line in interesting:
            if line in seen:
                continue
            seen.add(line)
            unique.append(line)
        summary = "; ".join(unique[:3])
        if len(unique) > 3:
            summary += f" (+{len(unique) - 3} more)"
        return summary[:2000]

    for line in reversed(combined.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if any(
            token in lower
            for token in ("hashing", "hashed", "uploaded", "estimating", "snapshotting")
        ):
            continue
        if stripped:
            return stripped[:2000]

    cleaned_error = str(last_error or "").strip()
    if cleaned_error and not _is_generic_exit_message(cleaned_error):
        return cleaned_error[:2000]
    if combined:
        tail = combined.strip().splitlines()[-1].strip()
        if tail:
            return tail[:2000]
    return cleaned_error[:2000]


def _extract_kopia_terminal_error(
    result: dict[str, Any] | None, *, last_error: str = ""
) -> str:
    """Return a terminal command failure without confusing it with skipped entries."""
    if not isinstance(result, dict):
        return "" if _is_generic_exit_message(last_error) else str(last_error or "").strip()
    explicit = str(result.get("snapshot_terminal_error") or "").strip()
    if explicit:
        return explicit
    nested = result.get("snapshot_create")
    messages: list[str] = []
    if isinstance(nested, dict):
        for key in ("stderr", "stderr_tail", "stdout", "stdout_tail"):
            value = str(nested.get(key) or "").strip()
            if value:
                messages.extend(value.splitlines())
    for line in reversed(messages):
        stripped = line.strip().lstrip("!").strip()
        lower = stripped.lower()
        if (
            "upload error:" in lower
            or "error flushing writer" in lower
        ):
            return stripped
    return ""


def kopia_terminal_technical_detail(result: dict[str, Any] | None) -> str:
    """Return a bounded raw diagnostic tail for the directory that failed."""
    if not isinstance(result, dict):
        return ""
    diagnostic = str(result.get("snapshot_terminal_diagnostic") or "").strip()
    if diagnostic:
        return "\n".join(_terminal_diagnostic_lines(diagnostic)[-10:])
    nested = result.get("snapshot_create")
    if not isinstance(nested, dict):
        return ""
    raw = str(nested.get("stderr_tail") or nested.get("stderr") or "").strip()
    if not raw:
        return ""
    lines = _terminal_diagnostic_lines(raw)
    return "\n".join(lines[-10:])[-12000:]


def _terminal_diagnostic_lines(raw: str) -> list[str]:
    lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        terminal_at = stripped.lower().find("upload error:")
        if terminal_at > 0:
            stripped = stripped[terminal_at:]
        if not stripped or "hfl_snapshot_progress" in stripped:
            continue
        if "ignored error when processing" in stripped.lower():
            continue
        # The Agent's bounded stderr tail can start in the middle of a
        # progress JSON line, without the type marker.
        if stripped.startswith(('"', "{", "}")) or '"phase":' in stripped:
            continue
        lines.append(stripped)
    return lines


def kopia_terminal_source_context(
    result: dict[str, Any] | None, source_path: str
) -> dict[str, str]:
    """Expose an exact source-relative path and safe copyable exclusion rule."""
    if not isinstance(result, dict) or result.get("snapshot_terminal_side") != "source":
        return {}
    absolute = str(result.get("snapshot_terminal_path") or "").strip()
    root = str(source_path or "").strip()
    if not absolute or not root:
        return {}
    root = posixpath.normpath(root)
    absolute = posixpath.normpath(absolute)
    if not root.startswith("/") or not absolute.startswith("/"):
        return {}
    relative = posixpath.relpath(absolute, root)
    if relative in {".", ".."} or relative.startswith("../"):
        return {}
    path = "/" + relative
    context = {"path": path, "side": "source", "confidence": "exact"}
    if not any(char in path for char in "*?[]!\n\r"):
        context["filter_rule"] = path
    return context


def extract_kopia_snapshot_failure_details(
    result: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """Return Kopia's structured per-path snapshot errors without log truncation."""
    if not isinstance(result, dict):
        return []
    summary = result.get("snapshot_failure_summary")
    if isinstance(summary, dict):
        errors = summary.get("items")
    else:
        snapshot = result.get("snapshot")
        if not isinstance(snapshot, dict):
            return []
        root_entry = snapshot.get("rootEntry")
        if not isinstance(root_entry, dict):
            return []
        snapshot_summary = root_entry.get("summ")
        if not isinstance(snapshot_summary, dict):
            return []
        errors = snapshot_summary.get("errors")
    if not isinstance(errors, list):
        return []

    skipped_keys: set[tuple[str, str]] = set()
    skipped_summary = result.get("snapshot_skipped_summary")
    if isinstance(skipped_summary, dict):
        for skipped in skipped_summary.get("items") or []:
            if isinstance(skipped, dict):
                skipped_keys.add((
                    str(skipped.get("path") or "").strip(),
                    str(skipped.get("error") or "").strip(),
                ))
    details: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in errors:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        error = str(item.get("error") or "").strip()
        if str(item.get("disposition") or "").strip().lower() == "skipped":
            continue
        if (path, error) in skipped_keys:
            continue
        if not path and not error:
            continue
        key = (path, error)
        if key in seen:
            continue
        seen.add(key)
        detail = {"path": path, "error": error}
        cause = str(item.get("cause") or "").strip()
        item_type = str(item.get("item_type") or "").strip()
        if cause:
            detail["cause"] = cause
        if item_type:
            detail["item_type"] = item_type
        details.append(detail)
    return details


def _is_windows_file_lock_error(message: str) -> bool:
    lower = str(message or "").lower()
    return any(
        marker in lower
        for marker in (
            "another process has locked a portion of the file",
            "the process cannot access the file because it is being used by another process",
            "sharing violation",
        )
    )


def _is_source_resource_busy_error(message: str) -> bool:
    return "device or resource busy" in str(message or "").lower()


def _snapshot_error_item_type(message: str) -> str:
    lower = str(message or "").lower()
    if any(
        marker in lower
        for marker in (
            "unknown or unsupported entry type",
            "unsupported entry type",
            "unsupported filesystem entry",
            "unix socket",
            "socket",
            "named pipe",
        )
    ):
        return "special"
    if any(
        marker in lower
        for marker in (
            "readdir",
            "read directory",
            "open directory",
            "cannot list directory",
            "unable to list directory",
            "cannot create iterator",
            "unable to read directory",
        )
    ):
        return "directory"
    return "file"


def _snapshot_error_cause(item: dict[str, str]) -> tuple[str, str]:
    """Return a stable user-facing cause code and item type."""
    supplied_cause = str(item.get("cause") or "").strip()
    supplied_type = str(item.get("item_type") or "").strip()
    if supplied_cause in {
        "macos_privacy_denied",
        "permission_denied",
        "unreadable_directory",
        "unreadable_file",
        "unsupported_entry_type",
        "source_resource_busy",
    } and supplied_type in {"directory", "file", "special"}:
        return supplied_cause, supplied_type
    message = str(item.get("error") or "").lower()
    item_type = _snapshot_error_item_type(message)
    if item_type == "special" or "unsupported source" in message:
        return "unsupported_entry_type", item_type
    if "device or resource busy" in message:
        return "source_resource_busy", item_type
    if "operation not permitted" in message:
        return "macos_privacy_denied", item_type
    if any(marker in message for marker in ("permission denied", "access denied")):
        return "permission_denied", item_type
    return (
        "unreadable_directory" if item_type == "directory" else "unreadable_file",
        item_type,
    )


def _snapshot_failure_count(result: dict[str, Any] | None) -> int:
    """Recover Kopia's total even when its JSON line was truncated."""
    if not isinstance(result, dict):
        return 0
    summary = result.get("snapshot_failure_summary")
    if isinstance(summary, dict):
        try:
            count = int(summary.get("total_count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            return count
    chunks: list[str] = []
    for key in ("stdout", "stdout_tail", "stderr", "stderr_tail"):
        value = result.get(key)
        if value:
            chunks.append(str(value))
    for nested_key in ("snapshot_create", "snapshot"):
        nested = result.get(nested_key)
        if not isinstance(nested, dict):
            continue
        for key in ("stdout", "stdout_tail", "stderr", "stderr_tail"):
            value = nested.get(key)
            if value:
                chunks.append(str(value))
    matches = re.findall(r"found\s+(\d+)\s+fatal\s+error", "\n".join(chunks), re.IGNORECASE)
    return max((int(value) for value in matches), default=0)


def _sample_snapshot_failure_items(
    details: list[dict[str, str]], *, limit: int = _MAX_FAILURE_EVENT_ITEMS
) -> tuple[list[dict[str, str]], dict[str, list[dict[str, str]]]]:
    """Keep a small representative sample while retaining exact category counts."""
    grouped: dict[str, list[dict[str, str]]] = {}
    for item in details:
        cause, item_type = _snapshot_error_cause(item)
        grouped.setdefault(cause, []).append(
            {**item, "cause": cause, "item_type": item_type}
        )
    sample: list[dict[str, str]] = []
    buckets = list(grouped.values())
    while len(sample) < limit and any(buckets):
        for bucket in buckets:
            if bucket and len(sample) < limit:
                sample.append(bucket.pop(0))
    by_cause: dict[str, list[dict[str, str]]] = {}
    for item in sample:
        by_cause.setdefault(item["cause"], []).append(item)
    return sample, by_cause


def _effective_backup_advanced_settings(
    backup_policy: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    if not isinstance(backup_policy, dict):
        return False, {}
    active = bool(backup_policy.get("active", False))
    advanced = backup_policy.get("advanced_settings")
    if not isinstance(advanced, dict):
        advanced = {}
    return active and bool(advanced.get("enabled", False)), advanced


def backup_target_capacity_diagnostic(
    result: dict[str, Any] | None, *, last_error: str = ""
) -> str:
    """Find capacity failures in backup writes before source-error summarization."""
    result = result if isinstance(result, dict) else {}
    messages = [item["error"] for item in extract_kopia_snapshot_failure_details(result)]
    messages.append(last_error)
    for command in (result, *(result.get(key) for key in (
        "snapshot_create", "policy_reset", "policy_apply",
        "repository_create", "repository_connect",
    ))):
        if not isinstance(command, dict):
            continue
        for key in ("stderr", "stderr_tail", "stdout", "stdout_tail"):
            messages.extend(str(command.get(key) or "").splitlines())
    for message in messages:
        lower = message.lower()
        if not any(marker in lower for marker in (
            "enospc", "no space left on device", "quota exceeded",
            "storage limit reached",
        )):
            continue
        if any(marker in lower for marker in ("unable to open log file", "cli-logs/")):
            continue
        if any(marker in lower for marker in (
            "write", "writing", "sync", "pack", "putblob", "quota", "storage limit",
        )):
            return message
    return ""


def kopia_snapshot_failure_metadata(
    result: dict[str, Any] | None,
    *,
    backup_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build actionable task-event metadata from structured Kopia failures."""
    details = extract_kopia_snapshot_failure_details(result)
    diagnostic = backup_target_capacity_diagnostic(result)
    if diagnostic:
        total = max(len(details), _snapshot_failure_count(result))
        return {
            "error_diagnostic": diagnostic,
            "failure_details": {
                "category": "BACKUP_TARGET_STORAGE_FULL",
                "count": total,
                "total_count": total,
                "items": details[:_MAX_FAILURE_EVENT_ITEMS],
                "reported_count": min(len(details), _MAX_FAILURE_EVENT_ITEMS),
                "truncated": total > min(len(details), _MAX_FAILURE_EVENT_ITEMS),
                "causes": [],
                "remediation": ["BACKUP_TARGET_STORAGE_FULL"],
            },
        }
    summary = result.get("snapshot_failure_summary") if isinstance(result, dict) else None
    summary_counts: dict[str, int] = {}
    summary_types: dict[str, str] = {}
    summary_item_type_counts: dict[str, int] = {}
    if isinstance(summary, dict):
        raw_counts = summary.get("cause_counts")
        raw_types = summary.get("item_types")
        raw_item_type_counts = summary.get("item_type_counts")
        if isinstance(raw_counts, dict):
            for cause, raw_count in raw_counts.items():
                cause = str(cause or "").strip()
                if cause not in {
                    "macos_privacy_denied",
                    "permission_denied",
                    "unreadable_directory",
                    "unreadable_file",
                    "unsupported_entry_type",
                    "snapshot_errors",
                    "source_resource_busy",
                }:
                    continue
                try:
                    count = int(raw_count)
                except (TypeError, ValueError):
                    continue
                if count > 0:
                    summary_counts[cause] = count
        if isinstance(raw_types, dict):
            for cause, item_type in raw_types.items():
                item_type = str(item_type or "").strip()
                if item_type in {"directory", "file", "special", "unknown"}:
                    summary_types[str(cause)] = item_type
        if isinstance(raw_item_type_counts, dict):
            for item_type, raw_count in raw_item_type_counts.items():
                item_type = str(item_type or "").strip()
                if item_type not in {"directory", "file", "special", "unknown"}:
                    continue
                try:
                    count = int(raw_count)
                except (TypeError, ValueError):
                    continue
                if count > 0:
                    summary_item_type_counts[item_type] = count
    summary_fatal_count = 0
    summary_ignored_count = 0
    if isinstance(summary, dict):
        try:
            summary_fatal_count = int(summary.get("fatal_count") or 0)
        except (TypeError, ValueError):
            summary_fatal_count = 0
        try:
            summary_ignored_count = int(summary.get("ignored_count") or 0)
        except (TypeError, ValueError):
            summary_ignored_count = 0
        if not details and summary_fatal_count == 0 and summary_ignored_count > 0:
            return {}
    if not details and isinstance(result.get("snapshot_skipped_summary"), dict):
        return {}
    has_explicit_disposition = any(
        isinstance(item, dict)
        and str(item.get("disposition") or "").strip()
        for item in (summary.get("items") if isinstance(summary, dict) else [])
    ) or isinstance(result.get("snapshot_skipped_summary"), dict)
    # Agent cause_counts summarize the whole snapshot, while items are only a
    # bounded path sample. Never replace an all-fatal Agent tally with sample
    # counts. Mixed fatal/skipped summaries need their own disposition split;
    # without one, only the fatal samples can safely be classified here.
    if details and has_explicit_disposition and (
        not summary_counts or summary_ignored_count > 0
    ):
        detail_counts: dict[str, int] = {}
        detail_types: dict[str, str] = {}
        detail_type_counts: dict[str, int] = {}
        for item in details:
            cause, item_type = _snapshot_error_cause(item)
            detail_counts[cause] = detail_counts.get(cause, 0) + 1
            detail_types[cause] = item_type
            detail_type_counts[item_type] = detail_type_counts.get(item_type, 0) + 1
        summary_counts = detail_counts
        summary_types = detail_types
        summary_item_type_counts = detail_type_counts
    total_count = max(
        len(details),
        summary_fatal_count,
        _snapshot_failure_count(result) if summary_fatal_count == 0 else 0,
        sum(summary_counts.values()),
    )
    if not total_count:
        return {}
    busy = bool(details) and all(
        _is_source_resource_busy_error(item["error"]) for item in details
    )
    if not busy and total_count > 0:
        busy_count = summary_counts.get("source_resource_busy", 0)
        busy = busy_count == total_count and busy_count > 0
    locked = bool(details) and all(
        _is_windows_file_lock_error(item["error"]) for item in details
    )
    effective, advanced = _effective_backup_advanced_settings(backup_policy)
    sample_items, sampled_by_cause = _sample_snapshot_failure_items(details)
    cause_counts: dict[str, int] = dict(summary_counts)
    item_types: dict[str, str] = dict(summary_types)
    if not cause_counts:
        for item in details:
            cause, item_type = _snapshot_error_cause(item)
            cause_counts[cause] = cause_counts.get(cause, 0) + 1
            item_types[cause] = item_type
    default_item_types = {
        "macos_privacy_denied": "directory",
        "permission_denied": "file",
        "unreadable_directory": "directory",
        "unreadable_file": "file",
        "unsupported_entry_type": "special",
        "snapshot_errors": "unknown",
        "source_resource_busy": "file",
    }
    for cause in cause_counts:
        item_types.setdefault(cause, default_item_types.get(cause, "unknown"))
    has_file_error = summary_item_type_counts.get("file", 0) > 0 or any(
        item_type == "file" for item_type in item_types.values()
    )
    has_directory_error = summary_item_type_counts.get("directory", 0) > 0 or any(
        item_type == "directory" for item_type in item_types.values()
    )
    unclassified_count = total_count - sum(cause_counts.values())
    if unclassified_count > 0:
        cause_counts["snapshot_errors"] = unclassified_count
        item_types["snapshot_errors"] = "unknown"
    remediation: list[str]
    if busy:
        remediation = []
        if not effective:
            remediation.append("enable_backup_policy")
        if not effective or not bool(advanced.get("skip_unreadable_files", False)):
            remediation.append("enable_skip_unreadable_files")
        remediation.extend(["exclude_unreadable_source_items", "use_vss", "retry_backup"])
    elif locked:
        remediation = []
        if not effective:
            remediation.append("enable_backup_policy")
        if not effective or not bool(advanced.get("skip_unreadable_files", False)):
            remediation.append("enable_skip_unreadable_files")
        remediation.extend(["exclude_runtime_cache", "use_vss", "stop_owning_service"])
    else:
        remediation = []
        if not effective:
            remediation.append("enable_backup_policy")
        if has_file_error and (
            not effective or not bool(advanced.get("skip_unreadable_files", False))
        ):
            remediation.append("enable_skip_unreadable_files")
        if has_directory_error and (
            not effective
            or not bool(advanced.get("skip_unreadable_directories", False))
        ):
            remediation.append("enable_skip_unreadable_directories")
        if "unsupported_entry_type" in cause_counts and (
            not effective
            or not bool(advanced.get("skip_unsupported_filesystem_entries", False))
        ):
            remediation.append("enable_skip_unsupported_entries")
        permission_failure = any(
            cause in cause_counts
            for cause in ("permission_denied", "macos_privacy_denied")
        )
        if "macos_privacy_denied" in cause_counts:
            remediation.append("grant_macos_full_disk_access")
        if permission_failure:
            remediation.append("check_source_access")
        if "unsupported_entry_type" in cause_counts:
            remediation.append("exclude_runtime_cache")
        remediation.append("retry_backup")
    causes = [
        {
            "code": cause,
            "item_type": item_types[cause],
            "count": count,
            "items": sampled_by_cause.get(cause, []),
        }
        for cause, count in cause_counts.items()
    ]
    category = "source_resource_busy" if busy else (
        "source_file_locked" if locked else (
            causes[0]["code"] if len(causes) == 1 else "mixed_source_errors"
        )
    )
    return {
        "failure_details": {
            "category": category,
            "count": total_count,
            "total_count": total_count,
            "items": sample_items,
            "reported_count": len(sample_items),
            "truncated": total_count > len(sample_items),
            "causes": causes,
            "remediation": remediation,
            "backup_policy_active": effective,
        }
    }


def kopia_snapshot_skipped_metadata(
    result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Describe source items Kopia explicitly skipped, including failed tasks."""
    if not isinstance(result, dict):
        return {}
    skipped_summary = result.get("snapshot_skipped_summary")
    if isinstance(skipped_summary, dict):
        raw_items = skipped_summary.get("items")
        details = [
            {
                str(key): str(value)
                for key, value in item.items()
                if key in {"path", "error", "cause", "item_type", "disposition"}
            }
            for item in (raw_items or [])
            if isinstance(item, dict)
            and str(item.get("disposition") or "skipped").strip().lower() == "skipped"
        ]
    else:
        summary = result.get("snapshot_failure_summary")
        raw_items = summary.get("items") if isinstance(summary, dict) else []
        details = [
            {
                str(key): str(value)
                for key, value in item.items()
                if key in {"path", "error", "cause", "item_type", "disposition"}
            }
            for item in (raw_items or [])
            if isinstance(item, dict)
            and str(item.get("disposition") or "").strip().lower() == "skipped"
        ]
    summary = skipped_summary if isinstance(skipped_summary, dict) else result.get("snapshot_failure_summary")
    ignored_count = 0
    if isinstance(summary, dict):
        try:
            ignored_count = max(0, int(summary.get("ignored_count") or 0))
        except (TypeError, ValueError):
            ignored_count = 0
        if "ignored_count" in summary and ignored_count == 0:
            return {}
    if not details and not ignored_count:
        return {}
    items = [
        {
            **item,
            "item_type": _snapshot_error_item_type(item["error"]),
        }
        for item in details
    ]
    file_count = sum(1 for item in items if item["item_type"] == "file")
    directory_count = sum(1 for item in items if item["item_type"] == "directory")
    special_count = sum(1 for item in items if item["item_type"] == "special")
    total_count = len(items)
    if isinstance(summary, dict):
        if isinstance(skipped_summary, dict):
            try:
                reported_total = max(0, int(summary.get("total_count") or 0))
            except (TypeError, ValueError):
                reported_total = 0
        else:
            # A failure summary's total and type counts include fatal entries.
            # Only its ignored count belongs to the skipped warning.
            reported_total = ignored_count
        raw_type_counts = summary.get("item_type_counts") if isinstance(skipped_summary, dict) else None
        if isinstance(raw_type_counts, dict):
            parsed_counts: dict[str, int] = {}
            for item_type in ("file", "directory", "special"):
                try:
                    parsed_counts[item_type] = max(
                        0,
                        int(raw_type_counts.get(item_type) or 0),
                    )
                except (TypeError, ValueError):
                    parsed_counts[item_type] = 0
            file_count = parsed_counts["file"]
            directory_count = parsed_counts["directory"]
            special_count = parsed_counts["special"]
        total_count = max(
            total_count,
            reported_total,
            file_count + directory_count + special_count,
        )
        if isinstance(skipped_summary, dict) and "total_count" in summary and reported_total == 0:
            return {}
    return {
        "skipped_details": {
            "category": "source_items_skipped",
            "count": total_count,
            "file_count": file_count,
            "directory_count": directory_count,
            "special_count": special_count,
            "items": items[:_MAX_SKIPPED_EVENT_ITEMS],
            "reported_count": min(len(items), _MAX_SKIPPED_EVENT_ITEMS),
            "truncated": total_count > min(len(items), _MAX_SKIPPED_EVENT_ITEMS),
        }
    }


def kopia_snapshot_has_explicit_skipped(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict):
        return False
    if isinstance(result.get("snapshot_skipped_summary"), dict):
        return True
    summary = result.get("snapshot_failure_summary")
    if not isinstance(summary, dict):
        return False
    return any(
        isinstance(item, dict)
        and str(item.get("disposition") or "").strip().lower() == "skipped"
        for item in summary.get("items") or []
    )


def public_repository_failure_message(message: str) -> str:
    """Return an actionable repository error without backend implementation details."""
    text = re.sub(r"https?://\S+", "", str(message or "")).strip()
    lower = text.lower()
    if any(
        marker in lower
        for marker in (
            "quota exceeded",
            "enospc",
            "no space left",
            "storage limit reached",
        )
    ):
        return (
            "The underlying storage rejected the backup because its capacity "
            "or provider-side quota was reached. Free space or increase the "
            "quota on the NAS or object-storage platform, then retry."
        )
    if "not initialized" in lower:
        return "Backup repository is not initialized. Initialize or repair the repository before retrying."
    if "repository is not connected" in lower or "not connected" in lower:
        return "Backup repository is not connected. Check the repository and retry."
    text = re.sub(r"\bKopia\b", "backup repository", text, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", text).strip(" ;")[:2000]


def _is_generic_exit_message(message: str) -> bool:
    text = str(message or "").strip().lower()
    if not text:
        return True
    if re.fullmatch(r"exit \d+: exit status \d+", text):
        return True
    if re.fullmatch(r"exit status \d+", text):
        return True
    return False


def classify_kopia_execution_failure(
    result: dict[str, Any] | None,
    *,
    last_error: str = "",
) -> tuple[str, str]:
    """Classify a failed Kopia execution from its most specific evidence."""
    result = result if isinstance(result, dict) else {}
    if result.get("error_code") in {
        "STORAGE.WRITE_BUDGET_EXCEEDED", "STORAGE.WRITE_BUDGET_RESERVED",
        "STORAGE.WRITE_BUDGET_RECONCILING", "STORAGE.WRITE_BUDGET_UNAVAILABLE",
        "STORAGE.WRITE_BUDGET_EXECUTION_CLOSED",
        "STORAGE.WRITE_BUDGET_UNSETTLED",
    }:
        return result["error_code"], str(last_error or "Repository write capacity is unavailable.")[:2000]
    if result.get("error_code") == "USER_BACKUP_STORAGE_LIMIT_REACHED":
        return (
            "USER_BACKUP_STORAGE_LIMIT_REACHED",
            "The repository owner's Backup Storage limit has been reached. "
            "Review Resource Usage or contact your administrator before retrying. "
            "Restore and cleanup remain available.",
        )
    if result.get("error_code") in _BACKUP_QUOTA_RESULT_CODES:
        code = str(result["error_code"])
        return code, _BACKUP_QUOTA_RESULT_MESSAGES[code]
    if result.get("error_code") in {"CACHE_SPACE_INSUFFICIENT", "CACHE_SPACE_CHECK_FAILED", "CACHE_UNAVAILABLE"}:
        return result["error_code"], str(last_error or "Cache space check failed; free space or check the cache mount, then start a new backup.")[:2000]
    message = extract_kopia_failure_message(result, last_error=last_error)
    if not message:
        message = str(last_error or "Agent backup command failed.").strip()

    lower = message.lower()
    last_error_lower = str(last_error or "").lower()
    diagnostic = backup_target_capacity_diagnostic(result, last_error=last_error)
    if diagnostic:
        return "BACKUP_TARGET_STORAGE_FULL", public_repository_failure_message(diagnostic)
    if "unable to get policy tree" in lower or "policy not found" in lower:
        return "KOPIA_POLICY_NOT_FOUND", message[:2000]
    if any(
        marker in last_error_lower
        for marker in ("signal", "sigkill", "exit 137", "exit 9")
    ):
        return "KOPIA_SIGNAL_KILLED", message[:2000]

    failure_metadata = kopia_snapshot_failure_metadata(result)
    failure_details = failure_metadata.get("failure_details")
    if isinstance(failure_details, dict):
        if failure_details.get("category") == "source_resource_busy":
            return "SOURCE_ITEMS_UNREADABLE", message[:2000]
        if failure_details.get("category") == "source_file_locked":
            return "SOURCE_FILE_LOCKED", message[:2000]
        return "SOURCE_ITEMS_UNREADABLE", message[:2000]

    if "fatal error" in lower or "error when processing" in lower:
        return "KOPIA_SNAPSHOT_FATAL", message[:2000]

    exit_codes: list[int] = []
    for command_result in (result, result.get("snapshot_create")):
        if not isinstance(command_result, dict):
            continue
        try:
            exit_codes.append(int(command_result.get("exit_code")))
        except (TypeError, ValueError):
            continue
    if (
        any(exit_code != 0 for exit_code in exit_codes)
        or _is_generic_exit_message(last_error)
        or "exit" in last_error_lower
    ):
        return "KOPIA_PROCESS_DIED", message[:2000]
    return "AGENT_BACKUP_FAILED", message[:2000]


def _directory_error(outcome, *, timed_out: bool = False) -> tuple[str, str]:
    if timed_out:
        return (
            "AGENT_TIMEOUT",
            "Agent task timed out while creating the Kopia snapshot.",
        )
    result = outcome.result if isinstance(outcome.result, dict) else {}
    last_error = str(outcome.task.last_error or "").strip()
    if str(result.get("error_code") or "") == "KOPIA_POLICY_NOT_FOUND":
        message = extract_kopia_failure_message(result, last_error=last_error)
        return "KOPIA_POLICY_NOT_FOUND", message
    return classify_kopia_execution_failure(result, last_error=last_error)


def _directory_snapshot_result(
    *,
    source_snapshot: BackupSourceSnapshot,
    backup_config_dir_id: int,
) -> BackupSourceSnapshotDirectory | None:
    return BackupSourceSnapshotDirectory.objects.filter(
        source_snapshot=source_snapshot,
        backup_config_dir_id=int(backup_config_dir_id),
    ).first()


def _matching_backup_node_task(
    *,
    organization_id: int,
    node_id: int,
    task_uuid: str,
    backup_config_dir_id: int,
) -> NodeTask | None:
    candidates = NodeTask.objects.filter(
        organization_id=organization_id,
        node_id=node_id,
        kind__in=protection_conf.PROTECTION_BACKUP_NODE_TASK_KINDS,
        correlation_type="protection.backup",
        correlation_id=str(task_uuid),
    ).order_by("-created_at", "-id")
    for candidate in candidates:
        payload = candidate.payload if isinstance(candidate.payload, dict) else {}
        try:
            payload_dir_id = int(payload.get("backup_config_dir_id") or 0)
        except (TypeError, ValueError):
            continue
        if payload_dir_id == int(backup_config_dir_id):
            return candidate
    return None


def _agent_task_result(
    *,
    task: Task,
    organization_id: int,
    node_id: int,
    source_path: str,
    directory_index: int,
    total_dirs: int,
    backup_config_dir_id: int,
    repository_payload: dict[str, Any],
    nas_payload: dict[str, Any] | None,
    file_filter_payload: dict[str, Any] | None,
    backup_policy_payload: dict[str, Any] | None,
    wait_timeout_seconds: int,
) -> AgentTaskSyncResult:
    last_applied_percent: dict[str, float] = {"value": -1.0}

    def _on_agent_stream(stream_message: dict[str, Any]) -> None:
        progress = stream_message.get("progress")
        if not isinstance(progress, dict) or not progress:
            return
        _apply_backup_agent_progress(
            task=task,
            directory_index=directory_index,
            total_dirs=total_dirs,
            progress=progress,
            last_applied_percent=last_applied_percent,
        )

    existing_node_task = _matching_backup_node_task(
        organization_id=organization_id,
        node_id=node_id,
        task_uuid=str(task.task_uuid),
        backup_config_dir_id=backup_config_dir_id,
    )
    if existing_node_task is not None:
        if existing_node_task.status == NodeTask.Status.PENDING:
            existing_node_task = deliver_agent_task(task=existing_node_task)
        if existing_node_task.status in _NODE_TASK_TERMINAL_STATUSES:
            return AgentTaskSyncResult(
                task=existing_node_task,
                stream_message=None,
                timed_out=existing_node_task.status == NodeTask.Status.TIMEOUT,
            )
        append_task_step_event(
            task=task,
            step_name="kopia_snapshot",
            message="Resuming directory backup agent task",
            metadata={
                "backup_config_dir_id": backup_config_dir_id,
                "source_path": source_path,
                "node_task_id": str(existing_node_task.id),
                "node_task_status": existing_node_task.status,
                "wait_timeout_seconds": wait_timeout_seconds,
                "object_name": source_path,
            },
        )
        return wait_for_agent_task(
            task_id=existing_node_task.id,
            timeout_seconds=wait_timeout_seconds,
            on_stream_message=_on_agent_stream,
        )

    return run_agent_task_sync(
        organization_id=organization_id,
        node_id=node_id,
        kind="backup.run",
        payload=_agent_backup_payload(
            source_path=source_path,
            backup_config_dir_id=backup_config_dir_id,
            repository_payload=repository_payload,
            nas_payload=nas_payload,
            file_filter_payload=file_filter_payload,
            backup_policy_payload=backup_policy_payload,
        ),
        correlation_type="protection.backup",
        correlation_id=str(task.task_uuid),
        wait_timeout_seconds=wait_timeout_seconds,
        on_stream_message=_on_agent_stream,
    )


def _validation_message(exc: ValidationError) -> str:
    if hasattr(exc, "message_dict"):
        for messages in exc.message_dict.values():
            if messages:
                return str(messages[0])
    messages = getattr(exc, "messages", None)
    if messages:
        return str(messages[0])
    return str(exc)


def run_backup_task(
    *,
    organization_id: int,
    task_uuid: str,
    source_snapshot_id: int,
) -> dict[str, Any]:
    task_uuid_value = str(task_uuid)
    if not _acquire_backup_execution_lock(
        organization_id=organization_id,
        task_uuid=task_uuid_value,
    ):
        return {
            "task_uuid": task_uuid_value,
            "source_snapshot_id": source_snapshot_id,
            "status": "already_running",
        }
    try:
        return _run_backup_task_locked(
            organization_id=organization_id,
            task_uuid=task_uuid_value,
            source_snapshot_id=source_snapshot_id,
        )
    finally:
        _release_backup_execution_lock(
            organization_id=organization_id,
            task_uuid=task_uuid_value,
        )
