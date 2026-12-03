from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable

from django.apps import apps
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.utils import timezone
from django.utils.crypto import salted_hmac
from billiard.exceptions import SoftTimeLimitExceeded

from apps.storage.repositories.models import (
    Repository,
    RepositoryLocationClaim,
    RepositoryUsageShard,
)
from apps.storage.services.internal.kopia_cli import (
    KopiaCliError,
    KopiaRepositoryBusyError,
    KopiaExecutionLeaseLost,
    KopiaCliCancelled,
    ensure_usage_connection,
    content_stats as kopia_content_stats,
    usage_config_file,
    _file_lock,
    assert_usage_collection_active,
    usage_repository_budget,
)
from common.errors import AppError

logger = logging.getLogger(__name__)

_GB = 1024**3
_KOPIA_ESTIMATED_USAGE_FACTOR = 1.05
_DEFAULT_STALE_AFTER_SECONDS = 900
_REPOSITORY_QUOTA_ERROR_CODE = "BACKUP.REPOSITORY_QUOTA_EXCEEDED"
_REPOSITORY_QUOTA_MESSAGE = (
    "This backup repository has reached its configured Storage Quota. "
    "Free repository space or increase Storage Quota before retrying."
)
_SIZE_RE = re.compile(
    r"(?P<key>total\s*packed|packed|total\s*size|total\s*bytes|size|used|total)\s*[:=]\s*(?P<num>[\d.,]+)\s*(?P<unit>[KMGT]?B)?",
    re.IGNORECASE,
)
_KOPIA_PHYSICAL_SIZE_KEYS = (
    "totalCompressedSize",
    "total_compressed_size",
    "compressedSize",
    "compressed_size",
    "totalPackedSize",
    "total_packed_size",
    "packedSize",
    "packed_size",
    "storedSize",
    "stored_size",
    "repositorySize",
    "repository_size",
    "contentSize",
    "content_size",
)
_KOPIA_LOGICAL_SIZE_KEYS = (
    "totalSize",
    "total_size",
    "totalLogicalSize",
    "total_logical_size",
    "size",
)


@dataclass(frozen=True)
class RepositoryUsageProbeResult:
    estimated_usage_bytes: int | None
    capacity_bytes: int | None
    error: str = ""
    mount_point: str = ""
    usage_error: str = ""
    capacity_error: str = ""
    storage_used_bytes: int | None = None
    storage_available_bytes: int | None = None
    storage_pool_key: str = ""
    physical_usage_bytes: int | None = None


def repository_observation_revision(repository: Repository) -> str:
    """Return a stable revision for fields that change the physical target.

    Repository ``updated_at`` also changes when health and usage metrics are
    projected.  It therefore cannot fence concurrent per-node observations for
    a direct NAS repository.  This digest changes only when the target or its
    credentials/binding changes and contains no credential material itself.
    """

    identity = {
        "repository_uuid": str(repository.repository_uuid),
        "repo_type": repository.repo_type,
        "status": repository.status,
        "cleanup_result": repository.cleanup_result,
        "config": repository.config if isinstance(repository.config, dict) else {},
        "credential_id": repository.credential_id,
        "nas_protocol": repository.nas_protocol,
        "bind_node_type": repository.bind_node_type,
        "bind_node_id": repository.bind_node_id,
        "s3_platform": repository.s3_platform,
        "s3_bucket": repository.s3_bucket,
    }
    serialized = json.dumps(
        identity,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return salted_hmac(
        "hyperfilelens.repository-observation-revision",
        serialized,
        algorithm="sha256",
    ).hexdigest()


def capacity_bytes_from_config(config: dict | None) -> int:
    if not isinstance(config, dict):
        return 0
    try:
        quota_gb = float(config.get("quota_gb") or 0)
    except (TypeError, ValueError):
        return 0
    if quota_gb <= 0:
        return 0
    return int(quota_gb * _GB)


def assert_repository_quota_available(
    repository: Repository,
    *,
    now=None,
    stale_after_seconds: int | None = _DEFAULT_STALE_AFTER_SECONDS,
) -> None:
    """Reject new backup writes when a trusted repository observation is full.

    Repository usage is collected asynchronously.  A missing, failed, or stale
    observation therefore fails open so a transient metrics outage does not
    block every backup; the next successful observation will restore admission
    enforcement.  Callers that admit a write must lock the repository row in
    their transaction before invoking this helper.
    """
    limit = capacity_bytes_from_config(repository.config)
    if limit <= 0:
        return None
    if repository.usage_probe_status != Repository.MetricProbeStatus.SUCCESS:
        return None
    checked_at = repository.usage_last_success_at
    if checked_at is None:
        return None
    current_time = now or timezone.now()
    if stale_after_seconds is not None:
        try:
            stale_after = int(stale_after_seconds)
        except (TypeError, ValueError):
            stale_after = _DEFAULT_STALE_AFTER_SECONDS
        if stale_after >= 0 and current_time - checked_at > timedelta(seconds=stale_after):
            return None
    used = max(0, int(repository.estimated_usage_bytes or 0))
    if used < limit:
        return None
    raise AppError(
        code=_REPOSITORY_QUOTA_ERROR_CODE,
        status=403,
        title=_REPOSITORY_QUOTA_MESSAGE,
        diagnostic=_REPOSITORY_QUOTA_MESSAGE,
        meta={
            "quota_type": "repository.quota_gb",
            "repository_id": repository.id,
            "limit_bytes": limit,
            "used_bytes": used,
            "scope": "repository",
        },
    )


def apply_capacity_from_config(repository: Repository) -> bool:
    capacity = capacity_bytes_from_config(repository.config)
    if capacity <= 0:
        return False
    if repository.capacity_bytes == capacity:
        return False
    repository.capacity_bytes = capacity
    return True


def _parse_size_value(num: str, unit: str) -> int:
    try:
        value = float(str(num).replace(",", ""))
    except ValueError:
        return 0
    unit = (unit or "B").upper()
    multipliers = {
        "B": 1,
        "KB": 1024,
        "MB": 1024**2,
        "GB": 1024**3,
        "TB": 1024**4,
        "KIB": 1024,
        "MIB": 1024**2,
        "GIB": 1024**3,
        "TIB": 1024**4,
    }
    return int(value * multipliers.get(unit, 1))


def parse_kopia_content_stats(stdout: str) -> int:
    text = (stdout or "").strip()
    if not text:
        return 0
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None

    if isinstance(payload, dict):
        for key in (*_KOPIA_PHYSICAL_SIZE_KEYS, *_KOPIA_LOGICAL_SIZE_KEYS):
            value = payload.get(key)
            if isinstance(value, (int, float)) and value >= 0:
                return int(value)
        stats = payload.get("stats")
        if isinstance(stats, dict):
            nested = parse_kopia_content_stats(json.dumps(stats))
            if nested >= 0:
                return nested

    best = 0
    packed_best = 0
    for match in _SIZE_RE.finditer(text):
        key = (match.group("key") or "").lower().replace(" ", "")
        if "packed" in key:
            packed_best = max(packed_best, _parse_size_value(match.group("num"), match.group("unit") or "B"))
            continue
        if "total" not in key and key != "size":
            continue
        parsed = _parse_size_value(match.group("num"), match.group("unit") or "B")
        best = max(best, parsed)
    return packed_best or best


def kopia_estimated_usage_from_packed(packed_bytes: int) -> int:
    return max(0, int(packed_bytes * _KOPIA_ESTIMATED_USAGE_FACTOR))


def kopia_repository_estimated_usage_bytes(repository: Repository) -> int | None:
    if repository.repo_type != Repository.Type.S3:
        return None
    if repository.status != Repository.Status.CREATED:
        return None
    try:
        config_file = usage_config_file(repository)
        lock_started = time.monotonic()
        with _file_lock(config_file.parent / ".usage-collection.lock"):
            logger.info("repository usage collection lock repository_id=%s seconds=%.3f",
                        repository.id, time.monotonic() - lock_started)
            ensure_usage_connection(repository, config_file=config_file)
            started = time.monotonic()
            result = kopia_content_stats(repository, config_file=config_file)
        logger.info("repository usage stats repository_id=%s seconds=%.3f",
                    repository.id, time.monotonic() - started)
        packed = parse_kopia_content_stats(result.stdout)
        return kopia_estimated_usage_from_packed(packed)
    except KopiaRepositoryBusyError:
        raise
    except KopiaCliError as exc:
        logger.info("kopia content stats unavailable for repository %s: %s", repository.id, exc)
        return None


def agent_path_usage_bytes(
    *,
    organization_id: int,
    node_id: int,
    path: str,
) -> tuple[int, int] | None:
    from apps.node.models import Node
    from apps.node.services.internal.agent_log import log_agent_dispatch, log_agent_exception, log_agent_outcome
    from apps.node.services.interface import run_agent_task_sync

    clean_path = str(path or "").strip()
    if not clean_path:
        return None
    node = Node.objects.filter(
        id=node_id,
        organization_id=organization_id,
        availability=Node.Availability.ONLINE,
    ).first()
    if node is None:
        logger.info("path.usage skipped node offline node_id=%s path=%s", node_id, clean_path)
        return None
    log_agent_dispatch(
        "storage path usage",
        node_id=node.id,
        kind="path.usage",
        correlation_type="storage_repository",
        correlation_id=str(node_id),
        path=clean_path,
    )
    try:
        outcome = run_agent_task_sync(
            organization_id=organization_id,
            node_id=node.id,
            kind="path.usage",
            payload={"path": clean_path},
            correlation_type="storage_repository",
            correlation_id=str(node_id),
            wait_timeout_seconds=90,
        )
    except Exception as exc:
        log_agent_exception(
            "storage path usage",
            node_id=node.id,
            kind="path.usage",
            exc=exc,
            correlation_type="storage_repository",
            correlation_id=str(node_id),
            path=clean_path,
        )
        return None
    log_agent_outcome(
        "storage path usage",
        outcome=outcome,
        node_id=node.id,
        kind="path.usage",
        correlation_type="storage_repository",
        correlation_id=str(node_id),
        path=clean_path,
    )
    if outcome.task.status != "success":
        return None
    result = outcome.result if isinstance(outcome.result, dict) else {}
    used = int(result.get("used_bytes") or 0)
    total = int(result.get("total_bytes") or 0)
    if used <= 0 and total <= 0:
        return None
    return max(0, used), max(0, total)


def _agent_repository_payload(repository: Repository) -> tuple[int, dict[str, Any]] | None:
    from apps.storage.services.internal.nas_repository import (
        nas_proxy_repository_subdir,
        nas_repository_payload,
        validate_proxy_for_repository,
    )
    from apps.storage.services.internal.proxy_fs_repository import (
        proxy_fs_repository_payload,
        validate_proxy_for_proxy_fs,
    )

    if repository.repo_type == Repository.Type.PROXY_FS:
        try:
            node = validate_proxy_for_proxy_fs(repository)
        except ValidationError:
            return None
        return node.id, {"repository": proxy_fs_repository_payload(repository)}

    if repository.repo_type == Repository.Type.NAS:
        try:
            node = validate_proxy_for_repository(repository)
        except ValidationError:
            return None
        return node.id, {
            "repository": nas_repository_payload(
                repository=repository,
                subdir=nas_proxy_repository_subdir(repository),
                node_id=node.id,
            )
        }
    return None


def _strip_repository_subdir(path: str, repository_subdir: str = "") -> str:
    clean_path = str(path or "").strip().rstrip("/")
    subdir = str(repository_subdir or "").strip().strip("/")
    if not clean_path or not subdir:
        return clean_path
    normalized_path = clean_path.replace("\\", "/")
    suffix = f"/{subdir}"
    if normalized_path == subdir:
        return ""
    if normalized_path.endswith(suffix):
        return clean_path[: -len(suffix)].rstrip("/")
    return clean_path


def _repo_status_mount_point(result: dict[str, Any], *, repository_subdir: str = "") -> str:
    candidates: list[Any] = [
        result.get("mount_point"),
        result.get("resolved_mount_point"),
    ]
    repository = result.get("repository")
    if isinstance(repository, dict):
        candidates.extend([repository.get("mount_point"), repository.get("resolved_mount_point")])
        nas = repository.get("nas")
        if isinstance(nas, dict):
            candidates.extend([nas.get("mount_point"), nas.get("resolved_mount_point")])
    nas = result.get("nas")
    if isinstance(nas, dict):
        candidates.extend([nas.get("mount_point"), nas.get("resolved_mount_point")])

    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value.rstrip("/")

    for key in ("repository_path", "path"):
        value = str(result.get(key) or "").strip()
        stripped = _strip_repository_subdir(value, repository_subdir)
        if stripped:
            return stripped

    space = result.get("space_info")
    if isinstance(space, dict):
        mount_point = str(space.get("mount_point") or "").strip()
        if mount_point:
            return mount_point.rstrip("/")
        stripped = _strip_repository_subdir(str(space.get("path") or ""), repository_subdir)
        if stripped:
            return stripped
    return ""


def _parse_agent_storage_info(
    result: dict[str, Any],
    *,
    repository_subdir: str = "",
) -> tuple[int | None, int | None, int | None, str, str]:
    space = result.get("space_info")
    space = space if isinstance(space, dict) else {}

    def non_negative_int(value: Any) -> int | None:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None

    total = non_negative_int(space.get("total_bytes"))
    used = non_negative_int(space.get("used_bytes"))
    available = non_negative_int(space.get("free_bytes"))
    pool_key = str(space.get("pool_key") or "").strip()
    mount_point = _repo_status_mount_point(result, repository_subdir=repository_subdir)
    return total, used, available, pool_key, mount_point


def _parse_agent_repo_status_result(
    result: dict[str, Any],
    *,
    repository_subdir: str = "",
) -> tuple[int | None, int | None, str, str, str]:
    usage_error = ""
    capacity_error = ""
    usage_probe = result.get("usage_probe")
    capacity_probe = result.get("capacity_probe")

    estimated: int | None = None
    if isinstance(usage_probe, dict) and str(usage_probe.get("status") or "").lower() == "failed":
        usage_error = str(usage_probe.get("error") or "Unable to read repository usage.")[:1000]
    elif isinstance(usage_probe, dict) and "estimated_usage_bytes" in usage_probe:
        try:
            estimated = max(0, int(usage_probe.get("estimated_usage_bytes")))
        except (TypeError, ValueError):
            usage_error = "Unable to read repository usage."
    raw_estimated = result.get("estimated_usage_bytes")
    if estimated is None and not usage_error and raw_estimated is not None:
        try:
            estimated = max(0, int(raw_estimated))
        except (TypeError, ValueError):
            estimated = None
    if estimated is None and not usage_error:
        content_stats = result.get("content_stats")
        stdout = ""
        if isinstance(content_stats, dict):
            stdout = str(content_stats.get("stdout") or "")
        if not stdout:
            stdout = str(result.get("stdout") or "")
        packed = parse_kopia_content_stats(stdout)
        if packed > 0:
            estimated = kopia_estimated_usage_from_packed(packed)

    fs_total, fs_used, _fs_available, _pool_key, mount_point = _parse_agent_storage_info(
        result,
        repository_subdir=repository_subdir,
    )
    if isinstance(capacity_probe, dict) and str(capacity_probe.get("status") or "").lower() == "failed":
        capacity_error = str(capacity_probe.get("error") or "Unable to read filesystem capacity.")[:1000]
    elif isinstance(capacity_probe, dict) and "total_bytes" in capacity_probe:
        try:
            total = int(capacity_probe.get("total_bytes") or 0)
            if total > 0:
                fs_total = total
            else:
                capacity_error = "Unable to read filesystem capacity."
        except (TypeError, ValueError):
            capacity_error = "Unable to read filesystem capacity."
    if estimated is None and not usage_error and not isinstance(usage_probe, dict) and fs_used is not None:
        estimated = fs_used
    return estimated, fs_total, mount_point, usage_error, capacity_error


def repository_usage_probe_from_agent_result(
    result: dict[str, Any],
    *,
    repository_subdir: str = "",
) -> RepositoryUsageProbeResult:
    """Normalize a terminal Agent ``repo.status`` result for persistence."""

    estimated, capacity, mount_point, usage_error, capacity_error = (
        _parse_agent_repo_status_result(
            result,
            repository_subdir=repository_subdir,
        )
    )
    _total, storage_used, storage_available, storage_pool_key, _storage_mount = (
        _parse_agent_storage_info(
            result,
            repository_subdir=repository_subdir,
        )
    )
    return RepositoryUsageProbeResult(
        estimated,
        capacity,
        mount_point=mount_point,
        usage_error=usage_error,
        capacity_error=capacity_error,
        storage_used_bytes=storage_used,
        storage_available_bytes=storage_available,
        storage_pool_key=storage_pool_key,
    )


def _run_repository_usage_probe(
    *,
    repository: Repository,
    node_id: int,
    payload: dict[str, Any],
    log_scope: str = "storage repo usage probe",
) -> RepositoryUsageProbeResult:
    from apps.node.services.internal.agent_log import log_agent_dispatch, log_agent_exception, log_agent_outcome
    from apps.node.services.interface import run_agent_task_sync

    log_agent_dispatch(
        log_scope,
        node_id=node_id,
        kind="repo.status",
        correlation_type="storage_repository",
        correlation_id=str(repository.id),
        repository_id=repository.id,
        repo_type=repository.repo_type,
    )
    try:
        outcome = run_agent_task_sync(
            organization_id=repository.organization_id,
            node_id=node_id,
            kind="repo.status",
            payload=payload,
            correlation_type="storage_repository",
            correlation_id=str(repository.id),
            wait_timeout_seconds=180,
        )
    except Exception as exc:
        log_agent_exception(
            log_scope,
            node_id=node_id,
            kind="repo.status",
            exc=exc,
            correlation_type="storage_repository",
            correlation_id=str(repository.id),
            repository_id=repository.id,
        )
        return RepositoryUsageProbeResult(None, None, str(exc)[:1000])
    log_agent_outcome(
        log_scope,
        outcome=outcome,
        node_id=node_id,
        kind="repo.status",
        correlation_type="storage_repository",
        correlation_id=str(repository.id),
        repository_id=repository.id,
    )
    if outcome.task.status != "success":
        message = str(getattr(outcome.task, "last_error", "") or "").strip()
        result = outcome.result if isinstance(outcome.result, dict) else {}
        if not message:
            message = str(result.get("error") or result.get("stderr") or "").strip()
        return RepositoryUsageProbeResult(None, None, (message or "repo.status failed")[:1000])
    result = outcome.result if isinstance(outcome.result, dict) else {}
    repository_payload = (
        payload.get("repository")
        if isinstance(payload.get("repository"), dict)
        else {}
    )
    return repository_usage_probe_from_agent_result(
        result,
        repository_subdir=str(repository_payload.get("subdir") or "").strip(),
    )


def agent_repository_usage_probe(repository: Repository) -> RepositoryUsageProbeResult:
    """Return repository usage and filesystem capacity probe results via repo.status."""
    if repository.status != Repository.Status.CREATED:
        return RepositoryUsageProbeResult(None, None, "Repository is not ready for metrics collection.")
    resolved = _agent_repository_payload(repository)
    if resolved is None:
        return RepositoryUsageProbeResult(None, None, "Repository owner is unavailable.")
    node_id, payload = resolved
    result = _run_repository_usage_probe(
        repository=repository,
        node_id=node_id,
        payload=payload,
    )
    return result


def _is_unbound_nas_repository(repository: Repository) -> bool:
    return (
        repository.repo_type == Repository.Type.NAS
        and not repository.bind_node_type
        and not repository.bind_node_id
    )


def _direct_nas_agent_config_groups(repository: Repository) -> dict[int, list[int]]:
    backup_config_model = apps.get_model("protection", "BackupConfig")
    source_resource_model = apps.get_model("source", "SourceResource")
    groups: dict[int, list[int]] = {}
    rows = (
        backup_config_model.objects.filter(
            organization_id=repository.organization_id,
            repository_id=repository.id,
            status=backup_config_model.Status.ACTIVE,
        )
        .order_by("source_ref_id", "id")
        .values_list("id", "source_type", "source_ref_id")
    )
    nas_nodes = {
        int(row["id"]): int(row["bound_node_id"])
        for row in source_resource_model.objects.filter(
            organization_id=repository.organization_id,
            resource_type="nas",
            is_deleted=False,
            bound_node_id__isnull=False,
        ).values("id", "bound_node_id")
    }
    for config_id, source_type, source_ref_id in rows:
        if source_type == "nas":
            source_ref_id = nas_nodes.get(int(source_ref_id), 0)
        try:
            node_id = int(source_ref_id)
        except (TypeError, ValueError):
            continue
        if node_id <= 0:
            continue
        groups.setdefault(node_id, []).append(int(config_id))
    return groups


def _mark_direct_nas_inactive_shards(
    *,
    repository: Repository,
    active_keys: set[tuple[int, str]],
    checked_at,
) -> None:
    qs = RepositoryUsageShard.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
        usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
        is_active=True,
    )
    for shard in qs:
        key = (int(shard.node_id), str(shard.repository_subdir))
        if key in active_keys:
            continue
        shard.is_active = False
        shard.status = RepositoryUsageShard.Status.SKIPPED
        shard.source_config_count = 0
        shard.source_config_ids = []
        shard.last_error = ""
        shard.last_checked_at = checked_at
        shard.save(
            update_fields=[
                "is_active",
                "status",
                "source_config_count",
                "source_config_ids",
                "last_error",
                "last_checked_at",
                "updated_at",
            ]
        )


def _upsert_direct_nas_agent_shard(
    *,
    repository: Repository,
    node_id: int,
    repository_subdir: str,
    source_config_ids: list[int],
    checked_at,
    probe: RepositoryUsageProbeResult | None = None,
    status: str | None = None,
    last_error: str = "",
    is_active: bool = True,
) -> RepositoryUsageShard:
    defaults: dict[str, Any] = {
        "source_config_count": len(source_config_ids),
        "source_config_ids": source_config_ids,
        "is_active": is_active,
        "last_checked_at": checked_at,
    }
    if probe is not None and probe.error == "":
        defaults.update({
            "estimated_usage_bytes": max(0, int(probe.estimated_usage_bytes or 0)),
            "capacity_bytes": max(0, int(probe.capacity_bytes or 0)),
            "status": RepositoryUsageShard.Status.SUCCESS,
            "last_error": "",
            "last_success_checked_at": checked_at,
        })
        if probe.mount_point:
            defaults["mount_point"] = str(probe.mount_point)[:1000]
    else:
        defaults.update({
            "status": status or RepositoryUsageShard.Status.FAILED,
            "last_error": str(last_error or (probe.error if probe else ""))[:1000],
        })
    shard, _created = RepositoryUsageShard.objects.update_or_create(
        organization_id=repository.organization_id,
        repository_id=repository.id,
        usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
        node_id=node_id,
        repository_subdir=repository_subdir,
        defaults=defaults,
    )
    return shard


def _direct_nas_agent_payload(repository: Repository, *, node_id: int, subdir: str) -> dict[str, Any]:
    from apps.storage.services.internal.nas_repository import nas_repository_payload

    return {
        "repository": nas_repository_payload(
            repository=repository,
            subdir=subdir,
            node_id=node_id,
        )
    }


def _sync_direct_nas_agent_usage_shards(repository: Repository) -> tuple[int | None, int | None]:
    from apps.node.models import Node
    from apps.node.models.base import NodeRole
    from apps.storage.services.internal.nas_repository import nas_agent_repository_subdir

    if repository.status != Repository.Status.CREATED:
        return None, None

    checked_at = timezone.now()
    groups = _direct_nas_agent_config_groups(repository)
    owned_keys = {
        (int(node_id), str(root_path))
        for node_id, root_path in RepositoryLocationClaim.objects.filter(
            repository=repository,
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
            state=RepositoryLocationClaim.State.OWNED,
            owner_node_id__isnull=False,
        ).values_list("owner_node_id", "root_path")
    }
    active_keys: set[tuple[int, str]] = {
        (node_id, nas_agent_repository_subdir(node_id))
        for node_id in groups
        if (node_id, nas_agent_repository_subdir(node_id)) in owned_keys
    }
    _mark_direct_nas_inactive_shards(
        repository=repository,
        active_keys=active_keys,
        checked_at=checked_at,
    )

    if not groups:
        return 0, None

    nodes_by_id = {
        node.id: node
        for node in Node.objects.filter(
            organization_id=repository.organization_id,
            role__in=[NodeRole.AGENT, NodeRole.PROXY],
            id__in=list(groups.keys()),
            is_deleted=False,
        )
    }
    for node_id, source_config_ids in groups.items():
        subdir = nas_agent_repository_subdir(node_id)
        if (node_id, subdir) not in owned_keys:
            _upsert_direct_nas_agent_shard(
                repository=repository,
                node_id=node_id,
                repository_subdir=subdir,
                source_config_ids=source_config_ids,
                checked_at=checked_at,
                status=RepositoryUsageShard.Status.SKIPPED,
                last_error="Repository location ownership requires verification.",
                is_active=False,
            )
            continue
        node = nodes_by_id.get(node_id)
        if node is None:
            _upsert_direct_nas_agent_shard(
                repository=repository,
                node_id=node_id,
                repository_subdir=subdir,
                source_config_ids=source_config_ids,
                checked_at=checked_at,
                status=RepositoryUsageShard.Status.SKIPPED,
                last_error="Agent source not found.",
            )
            continue
        if node.availability != Node.Availability.ONLINE:
            _upsert_direct_nas_agent_shard(
                repository=repository,
                node_id=node_id,
                repository_subdir=subdir,
                source_config_ids=source_config_ids,
                checked_at=checked_at,
                status=RepositoryUsageShard.Status.SKIPPED,
                last_error=f'Agent source "{node.name}" is not online.',
            )
            continue
        probe = _run_repository_usage_probe(
            repository=repository,
            node_id=node.id,
            payload=_direct_nas_agent_payload(repository, node_id=node.id, subdir=subdir),
            log_scope="storage direct nas agent usage probe",
        )
        _upsert_direct_nas_agent_shard(
            repository=repository,
            node_id=node.id,
            repository_subdir=subdir,
            source_config_ids=source_config_ids,
            checked_at=checked_at,
            probe=probe,
        )

    active_shards = RepositoryUsageShard.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
        usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
        is_active=True,
        last_success_checked_at__isnull=False,
    )
    if not active_shards.exists():
        return None, None
    estimated = sum(max(0, int(shard.estimated_usage_bytes or 0)) for shard in active_shards)
    capacities = [
        int(shard.capacity_bytes or 0)
        for shard in active_shards
        if int(shard.capacity_bytes or 0) > 0
    ]
    return estimated, (max(capacities) if capacities else None)


def proxy_fs_filesystem_capacity_bytes(repository: Repository) -> int | None:
    config = repository.config if isinstance(repository.config, dict) else {}
    path = str(config.get("proxy_node_dir") or "").strip()
    node_id = int(repository.bind_node_id or 0)
    if not path or not node_id:
        return None
    stats = agent_path_usage_bytes(
        organization_id=repository.organization_id,
        node_id=node_id,
        path=path,
    )
    if stats is None:
        return None
    return stats[1]


def collect_usage_candidates(repository: Repository) -> RepositoryUsageProbeResult:
    """Return repository usage and independent backing-storage metrics."""
    fs_capacity: int | None = None
    estimated_usage_bytes: int | None = None
    usage_error = ""
    capacity_error = ""

    if repository.repo_type == Repository.Type.S3:
        from apps.storage.budget.models import RepositoryWriteBudget
        from .repository_write_budget import reconcile, measure_physical_usage

        if (
            capacity_bytes_from_config(repository.config) > 0
            or RepositoryWriteBudget.objects.filter(repository=repository).exists()
        ):
            # Only this fenced path can replace the accounting baseline.
            # Concurrent observations remain UI-only measurements.
            try:
                if reconcile(repository):
                    physical = RepositoryWriteBudget.objects.get(repository=repository).baseline_bytes
                else:
                    physical = measure_physical_usage(repository)
            except (KopiaExecutionLeaseLost, KopiaRepositoryBusyError, KopiaCliCancelled, SoftTimeLimitExceeded):
                raise
            except Exception as exc:
                logger.warning(
                    "Budgeted physical usage unavailable repository_id=%s error_type=%s",
                    repository.pk, type(exc).__name__,
                )
                return RepositoryUsageProbeResult(
                    None, None, usage_error="Unable to verify physical repository usage.",
                )
            return RepositoryUsageProbeResult(
                physical, None, physical_usage_bytes=physical,
            )
        from apps.storage.services.internal.repository_provider import managed_repository_provider

        provider = managed_repository_provider(repository)
        if provider is not None:
            # Never substitute Kopia estimates if the managed physical probe
            # fails. Projection retains the previous successful observation.
            try:
                physical = provider.measure_physical_usage(repository)
                if type(physical) is not int or physical < 0:
                    raise ValueError("Invalid managed physical usage.")
            except (KopiaExecutionLeaseLost, KopiaRepositoryBusyError, KopiaCliCancelled, SoftTimeLimitExceeded):
                raise
            except Exception as exc:
                logger.warning(
                    "Managed repository usage unavailable repository_id=%s error_type=%s",
                    repository.pk, type(exc).__name__,
                )
                return RepositoryUsageProbeResult(
                    None, None, usage_error="Unable to measure managed repository usage.",
                )
            return RepositoryUsageProbeResult(
                physical, None, physical_usage_bytes=physical,
            )
        kopia_estimated = kopia_repository_estimated_usage_bytes(repository)
        if kopia_estimated is not None:
            estimated_usage_bytes = max(0, int(kopia_estimated))
        else:
            usage_error = "Unable to read repository usage."

    if _is_unbound_nas_repository(repository):
        estimated, capacity = _sync_direct_nas_agent_usage_shards(repository)
        return RepositoryUsageProbeResult(
            estimated,
            capacity,
            usage_error="" if estimated is not None else "Unable to read repository usage.",
            capacity_error="" if capacity is not None else "Unable to read filesystem capacity.",
        )

    if repository.repo_type in (Repository.Type.NAS, Repository.Type.PROXY_FS):
        probe = agent_repository_usage_probe(repository)
        if probe.estimated_usage_bytes is not None:
            estimated_usage_bytes = probe.estimated_usage_bytes
        else:
            usage_error = probe.usage_error or probe.error or "Unable to read repository usage."
        if probe.capacity_bytes and probe.capacity_bytes > 0:
            fs_capacity = probe.capacity_bytes
        else:
            capacity_error = probe.capacity_error or probe.error or "Unable to read filesystem capacity."
        if fs_capacity is None and (
            repository.repo_type == Repository.Type.PROXY_FS
            and capacity_bytes_from_config(repository.config) <= 0
        ):
            total = proxy_fs_filesystem_capacity_bytes(repository)
            if total and total > 0:
                fs_capacity = total
                capacity_error = ""

        return RepositoryUsageProbeResult(
            estimated_usage_bytes,
            fs_capacity,
            error=probe.error,
            mount_point=probe.mount_point,
            usage_error=usage_error,
            capacity_error=capacity_error,
            storage_used_bytes=probe.storage_used_bytes,
            storage_available_bytes=probe.storage_available_bytes,
            storage_pool_key=probe.storage_pool_key,
        )

    return RepositoryUsageProbeResult(
        estimated_usage_bytes,
        fs_capacity,
        usage_error=usage_error,
        capacity_error=capacity_error,
    )


def _repository_storage_pool_key(
    repository: Repository,
    probe: RepositoryUsageProbeResult,
) -> str:
    config = repository.config if isinstance(repository.config, dict) else {}
    if repository.repo_type == Repository.Type.PROXY_FS:
        identity = probe.storage_pool_key or probe.mount_point
        if identity:
            return f"proxy:{int(repository.bind_node_id or 0)}:{identity}"[:500]
    if repository.repo_type == Repository.Type.NAS:
        protocol = str(repository.nas_protocol or config.get("protocol") or "nas").strip().lower()
        server = str(config.get("server_address") or config.get("nfs_host") or config.get("smb_server") or "").strip().lower()
        share = str(config.get("share_path") or config.get("nfs_export") or "").strip().rstrip("/").lower()
        if server or share:
            return f"nas:{protocol}:{server}:{share}"[:500]
        identity = probe.storage_pool_key or probe.mount_point
        if identity:
            return f"nas-proxy:{int(repository.bind_node_id or 0)}:{identity}"[:500]
    return ""


def apply_repository_usage_probe(
    repository: Repository,
    probe: RepositoryUsageProbeResult,
    *,
    persist: bool = True,
    recorded_at=None,
    checked_at=None,
) -> Repository:
    """Persist one already-collected usage observation without remote I/O."""

    config_capacity = capacity_bytes_from_config(repository.config)
    capacity_changed = False
    if config_capacity > 0 and int(repository.capacity_bytes or 0) != config_capacity:
        repository.capacity_bytes = config_capacity
        capacity_changed = True
    estimated_usage_bytes = probe.estimated_usage_bytes
    fs_capacity = probe.capacity_bytes
    usage_error = probe.usage_error or probe.error
    capacity_error = probe.capacity_error or probe.error
    capacity_bytes = int(repository.capacity_bytes or 0)
    if config_capacity <= 0 and fs_capacity and fs_capacity > 0 and capacity_bytes != fs_capacity:
        capacity_bytes = fs_capacity
        capacity_changed = True

    usage_changed = (
        estimated_usage_bytes is not None
        and int(repository.estimated_usage_bytes or 0) != estimated_usage_bytes
    )
    if capacity_changed:
        repository.capacity_bytes = capacity_bytes
    if usage_changed:
        repository.estimated_usage_bytes = estimated_usage_bytes
    storage_metric_fields: list[str] = []
    if probe.physical_usage_bytes is not None:
        if type(probe.physical_usage_bytes) is not int or probe.physical_usage_bytes < 0:
            raise ValueError("Physical repository usage must be a nonnegative integer.")
        if repository.physical_usage_bytes != probe.physical_usage_bytes:
            repository.physical_usage_bytes = probe.physical_usage_bytes
            storage_metric_fields.append("physical_usage_bytes")
    if fs_capacity is not None and fs_capacity > 0 and repository.storage_total_bytes != fs_capacity:
        repository.storage_total_bytes = fs_capacity
        storage_metric_fields.append("storage_total_bytes")
    if probe.storage_used_bytes is not None and repository.storage_used_bytes != probe.storage_used_bytes:
        repository.storage_used_bytes = probe.storage_used_bytes
        storage_metric_fields.append("storage_used_bytes")
    if probe.storage_available_bytes is not None and repository.storage_available_bytes != probe.storage_available_bytes:
        repository.storage_available_bytes = probe.storage_available_bytes
        storage_metric_fields.append("storage_available_bytes")
    storage_pool_key = _repository_storage_pool_key(repository, probe)
    if storage_pool_key and repository.storage_pool_key != storage_pool_key:
        repository.storage_pool_key = storage_pool_key
        storage_metric_fields.append("storage_pool_key")
    if probe.mount_point and repository.storage_mount_point != probe.mount_point:
        repository.storage_mount_point = probe.mount_point
        storage_metric_fields.append("storage_mount_point")
    checked_at = checked_at or timezone.now()
    repository.last_checked_at = checked_at
    repository.metrics_last_attempt_at = checked_at
    update_fields: list[str] = ["last_checked_at", "metrics_last_attempt_at"]
    if capacity_changed:
        update_fields.append("capacity_bytes")
    if usage_changed:
        update_fields.append("estimated_usage_bytes")
    update_fields.extend(storage_metric_fields)
    if estimated_usage_bytes is not None:
        repository.usage_probe_status = Repository.MetricProbeStatus.SUCCESS
        repository.usage_last_success_at = checked_at
        repository.usage_last_error = ""
    else:
        repository.usage_probe_status = Repository.MetricProbeStatus.FAILED
        repository.usage_last_error = str(usage_error or "Unable to read repository usage.")[:1000]
    update_fields.extend([
        "usage_probe_status",
        "usage_last_success_at",
        "usage_last_error",
    ])
    if repository.repo_type in (Repository.Type.NAS, Repository.Type.PROXY_FS):
        if fs_capacity is not None and fs_capacity > 0:
            repository.capacity_probe_status = Repository.MetricProbeStatus.SUCCESS
            repository.capacity_last_success_at = checked_at
            repository.capacity_last_error = ""
        else:
            repository.capacity_probe_status = Repository.MetricProbeStatus.FAILED
            repository.capacity_last_error = str(capacity_error or "Unable to read filesystem capacity.")[:1000]
        update_fields.extend([
            "capacity_probe_status",
            "capacity_last_success_at",
            "capacity_last_error",
        ])
    update_fields.append("updated_at")
    if persist:
        persist_started = time.monotonic()
        repository.save(update_fields=update_fields)
        from apps.monitor.services.internal.repository_usage_history import (
            record_repository_usage_result,
        )

        record_repository_usage_result(
            repository,
            recorded_at=checked_at,
            usage_bytes=estimated_usage_bytes,
        )
        logger.info("repository usage persistence repository_id=%s seconds=%.3f",
                    repository.id, time.monotonic() - persist_started)
    return repository


def sync_repository_usage(
    repository: Repository,
    *,
    persist: bool = True,
    recorded_at=None,
) -> Repository:
    """Collect repository usage synchronously for interactive/local workflows."""

    with usage_repository_budget(enabled=repository.repo_type == Repository.Type.S3):
        revision = repository_observation_revision(repository)
        probe = collect_usage_candidates(repository)
        assert_usage_collection_active()
        if not persist:
            return apply_repository_usage_probe(repository, probe, persist=False, recorded_at=recorded_at)
        # Never hold this transaction during remote I/O. Recheck the target before
        # saving a result collected using an older config or execution location.
        with transaction.atomic():
            current = Repository.objects.select_for_update().get(pk=repository.pk)
            assert_usage_collection_active()
            if repository_observation_revision(current) != revision:
                logger.info("Repository usage result superseded repository_id=%s", repository.id)
                return current
            return apply_repository_usage_probe(current, probe, recorded_at=recorded_at)


def _valid_repo_type(value: str | None) -> str | None:
    if value in {choice[0] for choice in Repository.Type.choices}:
        return value
    return None


def _normalize_repository_ids(repository_ids: list[int] | tuple[int, ...] | None) -> list[int]:
    normalized: list[int] = []
    for value in repository_ids or []:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            continue
        try:
            repository_id = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < repository_id <= 2**63 - 1 and repository_id not in normalized:
            normalized.append(repository_id)
    return normalized


def _stale_cutoff(*, force: bool, stale_after_seconds: int | None):
    if force:
        return None
    seconds = int(stale_after_seconds or 0)
    if seconds <= 0:
        return None
    return timezone.now() - timedelta(seconds=seconds)


def repository_usage_scope(queryset, *, periodic: bool = False):
    """Include extension-owned retained namespaces without reviving resources."""
    from common.extension_spi import get_repository_provider

    scope = Q(status=Repository.Status.CREATED) if periodic else ~Q(status=Repository.Status.REMOVED)
    provider = get_repository_provider()
    retained_ids = getattr(provider, "retained_usage_repository_ids", None)
    if callable(retained_ids):
        scope |= Q(pk__in=retained_ids())
    return queryset.filter(scope)


def _repository_usage_queryset(
    *,
    organization_id: int | None = None,
    repository_ids: list[int] | tuple[int, ...] | None = None,
    repo_type: str | None = None,
    limit: int = 200,
    force: bool = False,
    stale_after_seconds: int | None = None,
    queryset: QuerySet[Repository] | None = None,
):
    qs = repository_usage_scope(Repository.objects.all() if queryset is None else queryset)
    if organization_id is not None:
        qs = qs.filter(organization_id=organization_id)
    ids = None if repository_ids is None else _normalize_repository_ids(repository_ids)
    if repository_ids is not None:
        qs = qs.filter(id__in=ids)
    clean_repo_type = _valid_repo_type(repo_type)
    if clean_repo_type:
        qs = qs.filter(repo_type=clean_repo_type)
    cutoff = _stale_cutoff(force=force, stale_after_seconds=stale_after_seconds)
    if cutoff is not None:
        qs = qs.filter(Q(last_checked_at__isnull=True) | Q(last_checked_at__lt=cutoff))
    return qs.order_by(F("last_checked_at").asc(nulls_first=True), "id")[
        : max(1, int(limit or 1))
    ]


def select_repository_usage_ids(
    *, queryset: QuerySet[Repository], organization_id: int,
    repository_ids: list[int] | None = None, repo_type: str | None = None,
    limit: int = 200, force: bool = False, stale_after_seconds: int | None = None,
) -> list[int]:
    """Freeze a bounded authorized selection before sending work to Celery."""
    return list(_repository_usage_queryset(
        queryset=queryset, organization_id=organization_id,
        repository_ids=repository_ids, repo_type=repo_type, limit=limit,
        force=force, stale_after_seconds=stale_after_seconds,
    ).values_list("pk", flat=True))


def _sync_repository_usage_candidates(
    repositories,
    *,
    recorded_at=None,
    async_agent_probes: bool = False,
    should_continue: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    attempted = 0
    synced = 0
    snapshots_upserted = 0
    observations_dispatched = 0
    failed_repository_ids: list[int] = []
    deferred_repository_ids: list[int] = []
    stopped_early = False
    for repository in repositories:
        if should_continue is not None and not should_continue():
            stopped_early = True
            break
        attempted += 1
        try:
            if async_agent_probes and repository.repo_type in {
                Repository.Type.NAS,
                Repository.Type.PROXY_FS,
            }:
                from apps.storage.services.internal.repository_health import (
                    dispatch_automatic_repository_observation,
                )

                node_tasks = dispatch_automatic_repository_observation(
                    repository=repository,
                    include_usage=True,
                    recorded_at=recorded_at,
                )
                observations_dispatched += len(node_tasks or [])
            else:
                observed = sync_repository_usage(repository, recorded_at=recorded_at)
                if observed.usage_probe_status != Repository.MetricProbeStatus.SUCCESS:
                    failed_repository_ids.append(repository.id)
                    continue
                snapshots_upserted += 1
        except KopiaRepositoryBusyError:
            deferred_repository_ids.append(repository.id)
            logger.info(
                "repository usage sync deferred; repository busy repository_id=%s",
                repository.id,
            )
            continue
        except Exception:
            failed_repository_ids.append(repository.id)
            logger.exception(
                "repository usage sync failed; continuing batch repository_id=%s "
                "repository_type=%s",
                repository.id,
                repository.repo_type,
            )
            continue
        synced += 1
    return {
        "repositories_attempted": attempted,
        "repositories_synced": synced,
        "repositories_failed": len(failed_repository_ids),
        "failed_repository_ids": failed_repository_ids,
        "repositories_deferred": len(deferred_repository_ids),
        "deferred_repository_ids": deferred_repository_ids,
        "stopped_early": stopped_early,
        "snapshots_upserted": snapshots_upserted,
        "observations_dispatched": observations_dispatched,
    }


def sync_organization_repositories(
    *,
    organization_id: int,
    limit: int = 200,
    repository_ids: list[int] | tuple[int, ...] | None = None,
    repo_type: str | None = None,
    force: bool = False,
    stale_after_seconds: int | None = None,
    recorded_at=None,
    async_agent_probes: bool = False,
    should_continue: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    ids = None if repository_ids is None else _normalize_repository_ids(repository_ids)
    logger.info(
        "repository usage sync org started org_id=%s limit=%s repo_type=%s repository_ids=%s force=%s stale_after_seconds=%s",
        organization_id,
        limit,
        repo_type or "",
        ids,
        force,
        stale_after_seconds,
    )
    qs = _repository_usage_queryset(
        organization_id=organization_id,
        repository_ids=ids,
        repo_type=repo_type,
        limit=limit,
        force=force,
        stale_after_seconds=stale_after_seconds,
    )
    result = _sync_repository_usage_candidates(
        qs,
        recorded_at=recorded_at,
        async_agent_probes=async_agent_probes,
        should_continue=should_continue,
    )
    logger.info(
        "repository usage sync org finished org_id=%s repositories_attempted=%s "
        "repositories_synced=%s repositories_failed=%s",
        organization_id,
        result["repositories_attempted"],
        result["repositories_synced"],
        result["repositories_failed"],
    )
    return {"organization_id": organization_id, **result}


def sync_all_repositories(
    *,
    limit: int = 500,
    repository_ids: list[int] | tuple[int, ...] | None = None,
    repo_type: str | None = None,
    force: bool = False,
    stale_after_seconds: int | None = None,
    recorded_at=None,
    async_agent_probes: bool = False,
    should_continue: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    logger.info(
        "repository usage sync all started limit=%s repo_type=%s force=%s stale_after_seconds=%s",
        limit,
        repo_type or "",
        force,
        stale_after_seconds,
    )
    qs = _repository_usage_queryset(
        repository_ids=repository_ids,
        repo_type=repo_type,
        limit=limit,
        force=force,
        stale_after_seconds=stale_after_seconds,
    )
    result = _sync_repository_usage_candidates(
        qs,
        recorded_at=recorded_at,
        async_agent_probes=async_agent_probes,
        should_continue=should_continue,
    )
    logger.info(
        "repository usage sync all finished repositories_attempted=%s "
        "repositories_synced=%s repositories_failed=%s",
        result["repositories_attempted"],
        result["repositories_synced"],
        result["repositories_failed"],
    )
    return result


def enqueue_repository_usage_refresh(
    *,
    organization_id: int | None = None,
    repository_ids: list[int] | tuple[int, ...] | None = None,
    repo_type: str | None = None,
    limit: int = 200,
    force: bool = False,
    stale_after_seconds: int | None = _DEFAULT_STALE_AFTER_SECONDS,
    trigger: str = "api",
) -> dict[str, Any]:
    ids = None if repository_ids is None else _normalize_repository_ids(repository_ids)
    clean_repo_type = _valid_repo_type(repo_type)
    repositories = _repository_usage_queryset(
        organization_id=organization_id, repository_ids=ids,
        repo_type=clean_repo_type, limit=limit, force=True,
    )
    from apps.storage.tasks import reconcile_storage_repositories

    queued_ids = []
    deduplicated = 0
    for repository in repositories:
        key = f"storage:usage-pending:{repository.organization_id}:{repository.id}"
        # Scope-based coalescing works across differently shaped API/event batches.
        if not cache.add(key, True, timeout=600):
            if trigger not in {"api", "periodic"}:
                cache.set(f"{key}:followup", True, timeout=600)
            deduplicated += 1
            continue
        delay = 0
        if trigger not in {"api", "periodic"} and repository.usage_last_success_at:
            age = (timezone.now() - repository.usage_last_success_at).total_seconds()
            delay = max(0, int(120 - age))
        try:
            task = reconcile_storage_repositories.apply_async(
                kwargs={
                    "organization_id": repository.organization_id,
                    "repository_ids": [repository.id], "limit": 1,
                    "force": True, "background": True, "refresh_key": key,
                },
                countdown=delay,
            )
            queued_ids.append(str(task.id))
        except Exception:
            cache.delete(key)
            logger.exception("Repository usage dispatch failed repository_id=%s", repository.id)
    return {
        "queued": bool(queued_ids), "deduplicated": bool(deduplicated),
        "task_id": queued_ids[0] if queued_ids else None,
        "task_ids": queued_ids, "organization_id": organization_id,
        "repository_ids": ids, "repo_type": clean_repo_type,
        "limit": max(1, int(limit or 1)),
    }
