from __future__ import annotations

import logging
import secrets
import threading
import time
import uuid
from copy import copy
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import close_old_connections, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from apps.node import agent_paths
from apps.node.models import Node, NodeTask
from apps.node.services.internal import redis_store
from apps.task.error_contract import (
    node_task_error_contract,
    repository_ownership_failure_reason,
)
from apps.task.managed_storage_validation import (
    managed_storage_failure,
    managed_storage_ownership_failure,
    s3_clock_skew_failure,
)
from apps.node.services.internal.repository_server import (
    repository_server_diagnostic_code,
    repository_server_public_error_message,
)
from apps.node.services.interface import (
    cancel_agent_task,
    run_agent_task_async,
    wait_for_agent_task,
)
from apps.protection import conf as protection_conf
from apps.protection.services.backup_task import extract_kopia_failure_message
from apps.protection.services.repository_compatibility import (
    validate_backup_repository_compatible,
)
from apps.protection.services.source_execution import (
    ExecutionTarget,
    resolve_source_execution_target,
)
from apps.storage.repositories.models import Repository, RepositoryLocationClaim
from apps.storage.services.internal.nas_repository import (
    nas_agent_repository_subdir,
    nas_repository_payload,
    nas_validation_mount_point,
)
from apps.storage.services.internal.repository_access import (
    RepositoryAccess,
    explicit_repository_server_host,
    repository_uses_bound_proxy,
    resolve_repository_reader,
)
from apps.storage.services.internal.repository_endpoints import repository_data_endpoint
from apps.storage.services.internal.repository_provider import (
    MANAGED_REPOSITORY_AGENT_CAPABILITY,
    MANAGED_REPOSITORY_AGENT_UPGRADE_MESSAGE,
    ManagedRepositoryAgentUpgradeRequired,
)
from apps.storage.services.internal.repository_secrets import (
    SECRET_VALUE_KEYS,
    build_repository_runtime_payload,
    scrub_secrets,
)

logger = logging.getLogger(__name__)

TARGET_VALIDATION_TOTAL_SECONDS = 120
TARGET_VALIDATION_ACTIVE_SECONDS = 90
TARGET_VALIDATION_CLEANUP_SECONDS = 25
TARGET_VALIDATION_MAX_WORKERS = 4
TARGET_VALIDATION_AGENT_SECONDS = 60
# Keep the Controller wait budget above the Agent's 30-second final readiness
# boundary so validation cannot time out while the Proxy is still starting.
TARGET_VALIDATION_SERVER_START_SECONDS = 35
TARGET_VALIDATION_CORRELATION_TYPE = "protection.target_validation"
MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED = (
    "MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED"
)
MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED_MESSAGE = (
    "Could not confirm whether the host that accesses this "
    "backup source supports managed storage. Please try again later."
)
S3_CLOCK_SKEW_CODE = "S3_CLOCK_SKEW"
S3_CLOCK_SKEW_MESSAGE = (
    "The source host clock differs too much from the S3 server, so the signed "
    "request was rejected. Synchronize the source host date, time, and time zone "
    "with a trusted NTP source, verify time synchronization, then retry validation."
)
_NAS_MOUNT_HELPER_RESULTS = {
    (
        "NAS_MOUNT_HELPER_MISSING",
        "install_nas_mount_helper",
        "nfs-common",
        "mount.nfs",
    ),
    (
        "NAS_MOUNT_HELPER_MISSING",
        "install_nas_mount_helper",
        "cifs-utils",
        "mount.cifs",
    ),
    (
        "NAS_MOUNT_HELPER_UNUSABLE",
        "repair_nas_mount_helper",
        "cifs-utils",
        "mount.cifs",
    ),
}
_NAS_WRITE_FAILURE_REMEDIATIONS = {
    "NAS_MOUNT_READ_ONLY": "enable_write_access",
    "NAS_REPOSITORY_READ_ONLY": "enable_write_access",
    "NAS_MOUNT_SOURCE_MISMATCH": "remount_nas",
    "NAS_WRITE_PERMISSION_DENIED": "grant_write_access",
    "NAS_REPOSITORY_WRITE_DENIED": "grant_write_access",
}
_SMB_CHARSET_FAILURE_MARKERS = (
    "iocharset=utf8",
    "nls_utf8",
    "mount error(79)",
)


@dataclass(frozen=True)
class TargetValidationInput:
    key: str
    source_type: str
    source_ref_id: int
    repository_id: int
    repository_endpoint_type: str = "external"
    authorization_config_id: int | None = None


@dataclass(frozen=True)
class TargetValidationResult:
    status: str
    code: str | None = None
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    task_id: str | None = None
    error_details: dict[str, Any] | None = None


@dataclass(frozen=True)
class _ResolvedAssignment:
    request: TargetValidationInput
    target: ExecutionTarget
    repository: Repository
    repository_access: RepositoryAccess | None = None
    probe: str = "backup_target_validation"
    requested_by_id: int | None = None

    @property
    def route_key(self) -> tuple[int, int, str, str]:
        endpoint = ""
        if self.repository.repo_type == Repository.Type.S3:
            endpoint = repository_data_endpoint(
                self.repository.config,
                endpoint_type=self.request.repository_endpoint_type,
            )
        access = self.repository_access
        access_key = ""
        if access is not None:
            access_key = ":".join(
                (
                    str(access.node.id),
                    str(access.mode),
                    str(access.repository_payload.get("subdir") or ""),
                )
            )
        if (self.repository.config or {}).get("credential_mode"):
            # One physical route can represent different authorization
            # scopes. A managed probe must keep the actual source/target
            # and restore configuration attached to its own live Lease.
            access_key += (
                f":{self.request.source_type}:{self.request.source_ref_id}"
                f":{self.request.authorization_config_id}"
            )
        return (self.target.node.id, self.repository.id, endpoint, access_key)


@dataclass(frozen=True)
class _AgentOutcome:
    ok: bool
    status: str
    message: str
    result: dict[str, Any]
    timed_out: bool = False
    task_id: str | None = None
    error_details: dict[str, Any] | None = None


@dataclass
class _ActivityRegistry:
    task_ids: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, task_id: str) -> None:
        with self.lock:
            self.task_ids.add(str(task_id))

    def cancel_all(self) -> None:
        with self.lock:
            task_ids = tuple(self.task_ids)
        for task_id in task_ids:
            try:
                cancel_agent_task(
                    task_id=task_id,
                    reason="backup target validation deadline reached",
                )
            except Exception as exc:
                logger.warning(
                    "failed to cancel backup target validation task "
                    "task_id=%s error_type=%s",
                    task_id,
                    type(exc).__name__,
                )


def validate_backup_targets(
    *,
    organization_id: int,
    sources: list[dict[str, Any]],
    requested_by_id: int | None = None,
) -> dict[str, Any]:
    started_at = time.monotonic()
    validation_deadline = started_at + TARGET_VALIDATION_ACTIVE_SECONDS
    cleanup_deadline = validation_deadline + TARGET_VALIDATION_CLEANUP_SECONDS
    request_id = str(uuid.uuid4())
    registry = _ActivityRegistry()
    inputs = [
        TargetValidationInput(
            key=str(item["key"]),
            source_type=str(item["source_type"]),
            source_ref_id=int(item["source_ref_id"]),
            repository_id=int(item["repository_id"]),
            repository_endpoint_type=str(
                item.get("repository_endpoint_type") or "external"
            ),
        )
        for item in sources
    ]
    results: dict[str, TargetValidationResult] = {}
    routes: dict[tuple[int, int, str, str], list[_ResolvedAssignment]] = {}

    for item in inputs:
        try:
            repository = validate_backup_repository_compatible(
                organization_id=organization_id,
                source_type=item.source_type,
                source_ref_id=item.source_ref_id,
                repository_id=item.repository_id,
            )
            if (
                repository.repo_type != Repository.Type.S3
                and item.repository_endpoint_type != "external"
            ):
                raise ValidationError(
                    {
                        "repository_endpoint_type": (
                            "Only object storage supports Endpoint selection."
                        )
                    }
                )
            target = resolve_source_execution_target(
                organization_id=organization_id,
                source_type=item.source_type,
                source_ref_id=item.source_ref_id,
            )
            assignment = _ResolvedAssignment(
                request=item,
                target=target,
                repository=repository,
                requested_by_id=requested_by_id,
            )
            routes.setdefault(assignment.route_key, []).append(assignment)
        except Exception as exc:
            results[item.key] = _validation_exception_result(exc)

    route_results = validate_resolved_repository_routes(
        organization_id=organization_id,
        routes=routes,
        request_id=request_id,
        registry=registry,
        validation_deadline=validation_deadline,
        cleanup_deadline=cleanup_deadline,
    )

    timeout_result = TargetValidationResult(
        status="failed",
        code="VALIDATION_TIMEOUT",
        message="Backup target validation timed out. Try again.",
    )
    for route_key, assignments in routes.items():
        route_result = route_results.get(route_key, timeout_result)
        for assignment in assignments:
            results[assignment.request.key] = route_result

    ordered_results = []
    for item in inputs:
        result = results[item.key]
        row = {
            "key": item.key,
            "status": result.status,
            "code": result.code,
            "message": result.message,
            "details": result.details,
        }
        if result.task_id:
            row["task_id"] = result.task_id
        if result.error_details:
            row["error_details"] = result.error_details
        ordered_results.append(row)
    overall = (
        "success"
        if all(item["status"] == "success" for item in ordered_results)
        else "failed"
    )
    logger.info(
        "backup target validation finished request_id=%s org_id=%s status=%s "
        "sources=%s routes=%s elapsed_ms=%s",
        request_id,
        organization_id,
        overall,
        len(inputs),
        len(routes),
        int((time.monotonic() - started_at) * 1000),
    )
    return {"status": overall, "results": ordered_results}


def validate_resolved_repository_routes(
    *,
    organization_id: int,
    routes: dict[tuple[int, int, str, str], list[_ResolvedAssignment]],
    request_id: str,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> dict[tuple[int, int, str, str], TargetValidationResult]:
    """Validate already-resolved execution-node to repository routes."""

    jobs: list[
        Callable[[], dict[tuple[int, int, str, str], TargetValidationResult]]
    ] = []
    proxy_groups: dict[
        tuple[int, int, str],
        dict[tuple[int, int, str, str], list[_ResolvedAssignment]],
    ] = {}
    for route_key, assignments in routes.items():
        assignment = assignments[0]
        repository = assignments[0].repository
        repository_access = assignment.repository_access
        if (
            repository_access is not None and repository_access.mode == "bound_proxy"
        ) or (repository_access is None and repository_uses_bound_proxy(repository)):
            access_group = (
                repository.id,
                repository_access.node.id if repository_access is not None else 0,
                str(
                    repository_access.repository_payload.get("subdir") or ""
                    if repository_access is not None
                    else ""
                ),
            )
            proxy_groups.setdefault(access_group, {})[route_key] = assignments
            continue
        jobs.append(
            _route_job(
                route_key=route_key,
                assignment=assignment,
                request_id=request_id,
                organization_id=organization_id,
                registry=registry,
                validation_deadline=validation_deadline,
                cleanup_deadline=cleanup_deadline,
            )
        )
    for grouped_routes in proxy_groups.values():
        jobs.append(
            _proxy_group_job(
                routes=grouped_routes,
                request_id=request_id,
                organization_id=organization_id,
                registry=registry,
                validation_deadline=validation_deadline,
                cleanup_deadline=cleanup_deadline,
            )
        )

    route_results: dict[tuple[int, int, str, str], TargetValidationResult] = {}
    executor = ThreadPoolExecutor(
        max_workers=TARGET_VALIDATION_MAX_WORKERS,
        thread_name_prefix="target-validation",
    )
    futures: list[Future[dict[tuple[int, int, str, str], TargetValidationResult]]] = []
    try:
        futures = [executor.submit(_run_thread_job, job) for job in jobs]
        remaining = max(0.0, cleanup_deadline - time.monotonic())
        done, not_done = wait(futures, timeout=remaining)
        if not_done:
            registry.cancel_all()
        for future in done:
            try:
                route_results.update(future.result())
            except Exception as exc:
                logger.warning(
                    "repository route validation worker failed "
                    "request_id=%s error_type=%s",
                    request_id,
                    type(exc).__name__,
                )
        for future in not_done:
            future.cancel()
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return route_results


def validate_restore_repository_assignments(
    *,
    organization_id: int,
    assignments: list[
        tuple[TargetValidationInput, ExecutionTarget, Repository, RepositoryAccess]
    ],
    requested_by_id: int | None = None,
) -> dict[str, TargetValidationResult]:
    """Validate snapshot repository access from restore execution nodes."""

    started_at = time.monotonic()
    validation_deadline = started_at + TARGET_VALIDATION_ACTIVE_SECONDS
    cleanup_deadline = validation_deadline + TARGET_VALIDATION_CLEANUP_SECONDS
    request_id = str(uuid.uuid4())
    registry = _ActivityRegistry()
    routes: dict[tuple[int, int, str, str], list[_ResolvedAssignment]] = {}
    for request, target, repository, repository_access in assignments:
        assignment = _ResolvedAssignment(
            request=request,
            target=target,
            repository=repository,
            repository_access=repository_access,
            probe="restore_target_validation",
            requested_by_id=requested_by_id,
        )
        routes.setdefault(assignment.route_key, []).append(assignment)
    route_results = validate_resolved_repository_routes(
        organization_id=organization_id,
        routes=routes,
        request_id=request_id,
        registry=registry,
        validation_deadline=validation_deadline,
        cleanup_deadline=cleanup_deadline,
    )
    timeout_result = TargetValidationResult(
        status="failed",
        code="VALIDATION_TIMEOUT",
        message="Restore target validation timed out. Try again.",
    )
    results: dict[str, TargetValidationResult] = {}
    for route_key, route_assignments in routes.items():
        route_result = route_results.get(route_key, timeout_result)
        for assignment in route_assignments:
            results[assignment.request.key] = route_result
    return results


def _route_job(
    *,
    route_key: tuple[int, int, str, str],
    assignment: _ResolvedAssignment,
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> Callable[[], dict[tuple[int, int, str, str], TargetValidationResult]]:
    def run() -> dict[tuple[int, int, str, str], TargetValidationResult]:
        if assignment.repository.repo_type == Repository.Type.S3:
            result = _validate_s3_route(
                assignment=assignment,
                request_id=request_id,
                organization_id=organization_id,
                registry=registry,
                validation_deadline=validation_deadline,
            )
        elif assignment.repository_access is not None:
            result = _validate_restore_direct_route(
                assignment=assignment,
                request_id=request_id,
                organization_id=organization_id,
                registry=registry,
                validation_deadline=validation_deadline,
                cleanup_deadline=cleanup_deadline,
            )
        elif assignment.repository.repo_type == Repository.Type.NAS:
            result = _validate_direct_nas_route(
                assignment=assignment,
                request_id=request_id,
                organization_id=organization_id,
                registry=registry,
                validation_deadline=validation_deadline,
                cleanup_deadline=cleanup_deadline,
            )
        else:
            result = TargetValidationResult(
                status="failed",
                code="REPOSITORY_INCOMPATIBLE",
                message="The selected repository is not compatible with this source.",
            )
        return {route_key: result}

    return run


def _proxy_group_job(
    *,
    routes: dict[tuple[int, int, str, str], list[_ResolvedAssignment]],
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> Callable[[], dict[tuple[int, int, str, str], TargetValidationResult]]:
    def run() -> dict[tuple[int, int, str, str], TargetValidationResult]:
        return _validate_proxy_repository_group(
            routes=routes,
            request_id=request_id,
            organization_id=organization_id,
            registry=registry,
            validation_deadline=validation_deadline,
            cleanup_deadline=cleanup_deadline,
        )

    return run


def _run_thread_job(
    job: Callable[[], dict[tuple[int, int, str, str], TargetValidationResult]],
) -> dict[tuple[int, int, str, str], TargetValidationResult]:
    close_old_connections()
    try:
        return job()
    finally:
        close_old_connections()


def _managed_validation_authority(assignment):
    from apps.storage.services.internal.repository_provider import managed_repository_provider, repository_task_authority
    if managed_repository_provider(assignment.repository) is None:
        return {}
    restoring = assignment.probe == "restore_target_validation"
    action = "protection.restore_plans.run" if restoring else "resource.view"
    refs = [
        ("node" if assignment.request.source_type == "agent" else "source_resource",
         assignment.request.source_ref_id, action),
        ("repository", assignment.repository.pk, action),
    ]
    if restoring:
        if not assignment.request.authorization_config_id:
            raise ValidationError("Restore validation requires an authorized Backup Configuration.")
        refs.append(("backup_config", assignment.request.authorization_config_id, action))
    authority = repository_task_authority(
        assignment.repository, actor_id=assignment.requested_by_id,
        organization_id=assignment.repository.organization_id,
        purpose="validation.restore" if restoring else "validation.backup",
        requirements=tuple(refs),
    )
    return {"repository_authority": authority} if authority is not None else {}


@lru_cache(maxsize=1)
def _capability_route_client(broker_url: str) -> Redis:
    # Capability readiness is a short diagnostic read. Do not let an
    # unavailable Redis turn a fast preflight into a long timeout.
    return Redis.from_url(
        broker_url,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        retry=Retry(NoBackoff(), 0),
    )


def _reload_node_metadata(node: Node) -> Node:
    """Use the latest persisted inventory instead of the request-start snapshot."""
    try:
        node.refresh_from_db(fields=["metadata"])
    except Node.DoesNotExist:
        return node
    return node


def _capability_snapshot_list(metadata: dict[str, Any]) -> list[str] | None:
    """Return a verifiable capability list from current or legacy metadata."""
    inventory = metadata.get("inventory")
    if isinstance(inventory, dict) and isinstance(inventory.get("capabilities"), list):
        capabilities = inventory.get("capabilities")
    elif isinstance(metadata.get("capabilities"), list):
        capabilities = metadata.get("capabilities")
    else:
        return None
    if not all(isinstance(capability, str) and capability.strip() for capability in capabilities):
        return None
    return capabilities


def _unverified_capability_reason(node: Node) -> str | None:
    """Return why a capability verdict cannot yet be verified."""
    metadata = node.metadata if isinstance(node.metadata, dict) else {}
    capabilities = _capability_snapshot_list(metadata)
    session = metadata.get("inventory_capabilities_session_id")
    if (
        not isinstance(session, str)
        or not session.strip()
        or capabilities is None
    ):
        return "capability_snapshot_missing_or_invalid"
    if metadata.get("inventory_session_id") != session:
        return "capability_snapshot_session_mismatch"
    route_matches = redis_store.is_agent_session_current(
        agent_id=node.id,
        session_id=session,
        redis_client=_capability_route_client(settings.CELERY_BROKER_URL),
    )
    if route_matches is None:
        return "agent_route_unverified"
    if not route_matches:
        return "agent_route_missing_or_changed"
    return None


def _unverified_capability_result() -> TargetValidationResult:
    return TargetValidationResult(
        status="failed",
        code=MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED,
        message=MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED_MESSAGE,
    )


def _log_managed_capability_rejection(
    *,
    request_id: str,
    node: Node,
    repository_id: int,
    code: str,
    reason: str,
) -> None:
    logger.info(
        "managed storage target capability check rejected "
        "request_id=%s node_id=%s repository_id=%s code=%s reason=%s",
        request_id,
        node.id,
        repository_id,
        code,
        reason,
    )


def _managed_backup_capability_gate(
    assignment: _ResolvedAssignment,
    request_id: str,
) -> TargetValidationResult | None:
    """Refresh and verify managed-storage capability evidence before dispatch."""
    if (
        assignment.probe != "backup_target_validation"
        or assignment.request.source_type not in {"agent", "nas"}
    ):
        return None
    from apps.storage.services.internal.repository_provider import (
        managed_repository_provider,
    )

    if managed_repository_provider(assignment.repository) is None:
        return None
    node = _reload_node_metadata(assignment.target.node)
    reason = _unverified_capability_reason(node)
    if reason:
        _log_managed_capability_rejection(
            request_id=request_id,
            node=node,
            repository_id=assignment.repository.id,
            code=MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED,
            reason=reason,
        )
        return _unverified_capability_result()
    metadata = node.metadata if isinstance(node.metadata, dict) else {}
    capabilities = _capability_snapshot_list(metadata) or []
    if MANAGED_REPOSITORY_AGENT_CAPABILITY not in {
        capability.strip() for capability in capabilities
    }:
        _log_managed_capability_rejection(
            request_id=request_id,
            node=node,
            repository_id=assignment.repository.id,
            code="AGENT_UPGRADE_REQUIRED",
            reason="capability_unsupported",
        )
        return _validation_exception_result(
            ManagedRepositoryAgentUpgradeRequired(),
            repository=assignment.repository,
        )
    return None


def _validate_s3_route(
    *,
    assignment: _ResolvedAssignment,
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
) -> TargetValidationResult:
    try:
        capability_gate = _managed_backup_capability_gate(assignment, request_id)
        if capability_gate is not None:
            return capability_gate
        repository_payload = (
            assignment.repository_access.repository_payload
            if assignment.repository_access is not None
            else build_repository_runtime_payload(
                repository=assignment.repository,
                execution_target=assignment.target,
                repository_endpoint_type=assignment.request.repository_endpoint_type,
            )
        )
        authority = _managed_validation_authority(assignment)
        outcome = _execute_agent_task(
            organization_id=organization_id,
            node_id=assignment.target.node.id,
            kind="repo.status",
            payload={
                "repository": repository_payload,
                "probe": assignment.probe,
                "health_only": True,
                "skip_ownership_check": assignment.probe == "restore_target_validation",
            },
            request_id=request_id,
            registry=registry,
            deadline=validation_deadline,
            max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
            **authority,
        )
        return _s3_outcome_result(
            outcome,
            repository=assignment.repository,
            managed_backup_validation=bool(authority) and assignment.probe == "backup_target_validation",
            execution_node_name=assignment.target.node.name,
        )
    except ManagedRepositoryAgentUpgradeRequired as exc:
        if (
            assignment.probe == "backup_target_validation"
            and assignment.request.source_type in {"agent", "nas"}
        ):
            node = _reload_node_metadata(assignment.target.node)
            reason = _unverified_capability_reason(node)
            _log_managed_capability_rejection(
                request_id=request_id,
                node=node,
                repository_id=assignment.repository.id,
                code=(
                    MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED
                    if reason
                    else exc.code
                ),
                reason=reason or "capability_unsupported",
            )
            if reason:
                return _unverified_capability_result()
        return _validation_exception_result(exc, repository=assignment.repository)
    except Exception as exc:
        return _validation_exception_result(exc, repository=assignment.repository)


def _validate_restore_direct_route(
    *,
    assignment: _ResolvedAssignment,
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> TargetValidationResult:
    repository_access = assignment.repository_access
    if repository_access is None:
        return TargetValidationResult(
            status="failed",
            code="TARGET_CONNECTION_FAILED",
            message="Restore repository access could not be resolved.",
        )
    repository_payload = repository_access.repository_payload
    cleanup_mount_point = ""
    if (
        assignment.repository.repo_type == Repository.Type.NAS
        and repository_access.mode == "fallback_node"
        and repository_access.node.id == assignment.target.node.id
    ):
        repository_payload = dict(repository_payload)
        nas_payload = dict(repository_payload.get("nas") or {})
        cleanup_mount_point = nas_validation_mount_point(
            assignment.repository,
            validation_id=request_id,
            node_id=assignment.target.node.id,
        )
        nas_payload["mount_point"] = cleanup_mount_point
        repository_payload["nas"] = nas_payload
    validation_result: TargetValidationResult
    try:
        outcome = _execute_agent_task(
            organization_id=organization_id,
            node_id=assignment.target.node.id,
            kind="repo.status",
            payload={
                "repository": repository_payload,
                "probe": assignment.probe,
                "health_only": True,
                # Restore validation is a temporary read probe. It must not
                # apply the ownership gate used by repository initialization
                # or destructive storage checks.
                "skip_ownership_check": True,
            },
            request_id=request_id,
            registry=registry,
            deadline=validation_deadline,
            max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
            **(_managed_validation_authority(assignment) if assignment.repository.repo_type == Repository.Type.S3 else {}),
        )
        if assignment.repository.repo_type == Repository.Type.NAS:
            validation_result = _nas_outcome_result(
                outcome,
                repository=assignment.repository,
                execution_node_name=assignment.target.node.name,
                execution_node_address=assignment.target.node.ip_address,
                execution_node_os_name=assignment.target.node.os_name,
                execution_node_inventory=(assignment.target.node.metadata or {}).get(
                    "inventory"
                ),
            )
        else:
            validation_result = _outcome_result(
                outcome,
                failure_code="TARGET_CONNECTION_FAILED",
                repository=assignment.repository,
            )
    except Exception as exc:
        validation_result = _validation_exception_result(
            exc, repository=assignment.repository
        )
    if not cleanup_mount_point:
        return validation_result
    cleanup = _execute_agent_task(
        organization_id=organization_id,
        node_id=assignment.target.node.id,
        kind="nas.unmount",
        payload={"mount_point": cleanup_mount_point},
        request_id=request_id,
        registry=registry,
        deadline=cleanup_deadline,
        max_wait_seconds=TARGET_VALIDATION_CLEANUP_SECONDS,
    )
    if cleanup.ok:
        return validation_result
    return _merge_cleanup_failure(
        validation_result,
        cleanup,
        repository=assignment.repository,
        resource_label="temporary restore repository mount",
    )


def _validate_direct_nas_route(
    *,
    assignment: _ResolvedAssignment,
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> TargetValidationResult:
    repository = assignment.repository
    repository_subdir = nas_agent_repository_subdir(assignment.target.node.id)
    existing_claim = (
        RepositoryLocationClaim.objects.filter(
            repository=repository,
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
            owner_node_id=assignment.target.node.id,
            root_path=repository_subdir,
            state__in=(
                RepositoryLocationClaim.State.RESERVED,
                RepositoryLocationClaim.State.INITIALIZING,
                RepositoryLocationClaim.State.OWNED,
                RepositoryLocationClaim.State.RESIDUAL,
            ),
        )
        .order_by("-id")
        .first()
    )
    claim = (
        RepositoryLocationClaim.objects.filter(
            repository=repository,
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
            state=RepositoryLocationClaim.State.OWNED,
            owner_node_id=assignment.target.node.id,
            root_path=repository_subdir,
        )
        .filter(
            Q(ownership_verified_at__isnull=False)
            | Q(
                ownership_verified_at__isnull=True,
                legacy_adoption_required=True,
            )
        )
        .order_by("-id")
        .first()
    )
    if existing_claim is not None and claim is None:
        return TargetValidationResult(
            status="failed",
            code="REPOSITORY_OWNERSHIP_INVALID",
            message=(
                "The existing NAS repository location is not ready for use. "
                "Repair or complete repository initialization, then retry validation."
            ),
            details={
                "stage": "repository_ownership",
                "remediation": "repair_repository_ownership",
                "execution_node_name": str(assignment.target.node.name or "").strip(),
                "execution_node_address": str(
                    assignment.target.node.ip_address or ""
                ).strip(),
            },
        )
    if claim is not None:
        try:
            outcome = _execute_agent_task(
                organization_id=organization_id,
                node_id=assignment.target.node.id,
                kind="repo.status",
                payload={
                    "repository": nas_repository_payload(
                        repository=repository,
                        subdir=repository_subdir,
                        node_id=assignment.target.node.id,
                    ),
                    "probe": "backup_target_validation",
                    "health_only": True,
                    "repair_mount": True,
                    "allow_ownership_adoption": (
                        claim.ownership_verified_at is None
                        and claim.legacy_adoption_required
                    ),
                },
                request_id=request_id,
                registry=registry,
                deadline=validation_deadline,
                max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
            )
            return _nas_outcome_result(
                outcome,
                repository=repository,
                execution_node_name=assignment.target.node.name,
                execution_node_address=assignment.target.node.ip_address,
                execution_node_os_name=assignment.target.node.os_name,
                execution_node_inventory=(assignment.target.node.metadata or {}).get(
                    "inventory"
                ),
            )
        except Exception as exc:
            return _validation_exception_result(exc, repository=repository)

    mount_point = agent_paths.validation_mount_point(
        request_id,
        repository.id,
        assignment.target.node.id,
    )
    validation_result: TargetValidationResult
    try:
        payload = nas_repository_payload(
            repository=repository,
            subdir="",
            node_id=assignment.target.node.id,
        )
        nas_payload = dict(payload.get("nas") or {})
        nas_payload["mount_point"] = mount_point
        task_payload = {
            "nas": nas_payload,
            **nas_payload,
            "cleanup_after_test": True,
            "require_write": True,
        }
        outcome = _execute_agent_task(
            organization_id=organization_id,
            node_id=assignment.target.node.id,
            kind="nas.test",
            payload=task_payload,
            request_id=request_id,
            registry=registry,
            deadline=validation_deadline,
            max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
        )
        validation_result = _nas_outcome_result(
            outcome,
            repository=repository,
            execution_node_name=assignment.target.node.name,
            execution_node_address=assignment.target.node.ip_address,
            execution_node_os_name=assignment.target.node.os_name,
            execution_node_inventory=(assignment.target.node.metadata or {}).get(
                "inventory"
            ),
        )
    except Exception as exc:
        validation_result = _validation_exception_result(exc, repository=repository)

    cleanup = _execute_agent_task(
        organization_id=organization_id,
        node_id=assignment.target.node.id,
        kind="nas.unmount",
        payload={"mount_point": mount_point},
        request_id=request_id,
        registry=registry,
        deadline=cleanup_deadline,
        max_wait_seconds=TARGET_VALIDATION_CLEANUP_SECONDS,
    )
    if cleanup.ok:
        return validation_result
    return _merge_cleanup_failure(
        validation_result,
        cleanup,
        repository=repository,
        resource_label="NAS validation mount",
    )


def _validate_proxy_repository_group(
    *,
    routes: dict[tuple[int, int, str, str], list[_ResolvedAssignment]],
    request_id: str,
    organization_id: int,
    registry: _ActivityRegistry,
    validation_deadline: float,
    cleanup_deadline: float,
) -> dict[tuple[int, int, str, str], TargetValidationResult]:
    assignments = [items[0] for items in routes.values()]
    repository = assignments[0].repository
    results: dict[tuple[int, int, str, str], TargetValidationResult] = {}
    try:
        repository_access = assignments[
            0
        ].repository_access or resolve_repository_reader(
            repository=repository,
            fallback_node=assignments[0].target.node,
            source_type=assignments[0].target.source_type,
            source_ref_id=assignments[0].target.source_ref_id,
        )
    except Exception as exc:
        failure = _validation_exception_result(exc, repository=repository)
        return {route_key: failure for route_key in routes}

    direct = [
        assignment
        for assignment in assignments
        if assignment.target.node.id == repository_access.node.id
    ]
    cross = [
        assignment
        for assignment in assignments
        if assignment.target.node.id != repository_access.node.id
    ]
    for assignment in direct:
        route_key = assignment.route_key
        try:
            outcome = _execute_agent_task(
                organization_id=organization_id,
                node_id=assignment.target.node.id,
                kind="repo.status",
                payload={
                    "repository": repository_access.repository_payload,
                    "probe": assignment.probe,
                    "health_only": True,
                    "repair_mount": assignment.probe == "backup_target_validation",
                    "skip_ownership_check": assignment.probe
                    == "restore_target_validation",
                },
                request_id=request_id,
                registry=registry,
                deadline=validation_deadline,
                max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
            )
            results[route_key] = _outcome_result(
                outcome,
                failure_code="TARGET_CONNECTION_FAILED",
                repository=repository,
            )
        except Exception as exc:
            results[route_key] = _validation_exception_result(
                exc,
                repository=repository,
            )

    if not cross:
        return results
    if not protection_conf.PROTECTION_PROXY_REPOSITORY_SERVER_ENABLED:
        failure = TargetValidationResult(
            status="failed",
            code="REPOSITORY_INCOMPATIBLE",
            message="Cross-node repository access is disabled.",
        )
        results.update({assignment.route_key: failure for assignment in cross})
        return results

    host, _host_source = explicit_repository_server_host(
        repository=repository,
        node=repository_access.node,
    )
    if not host:
        failure = TargetValidationResult(
            status="failed",
            code="PROXY_REPOSITORY_SERVER_ADDRESS_MISSING",
            message=(
                "The Proxy Host has no source-reachable Repository Server Address. "
                "Edit the Proxy Host and configure an address that backup sources can reach."
            ),
            details={
                "stage": "address_resolution",
                "proxy_name": repository_access.node.name,
                "proxy_address": "",
                "address_source": "unavailable",
                "port_range": "51515-52014",
            },
        )
        results.update({assignment.route_key: failure for assignment in cross})
        return results

    session_id = f"target-validation-{request_id}-repo-{repository.id}"
    username = f"hfl-validation-{request_id[:12]}@proxy-{repository_access.node.id}"
    password = secrets.token_urlsafe(24)
    server_dispatched = False
    start_task_id = ""
    server_result: TargetValidationResult | None = None
    try:
        server_dispatched = True
        start_outcome = _execute_agent_task(
            organization_id=organization_id,
            node_id=repository_access.node.id,
            kind="repository.server.start",
            payload={
                "session_id": session_id,
                "username": username,
                "password": password,
                "public_host": host,
                "public_host_source": _host_source,
                "repository": repository_access.repository_payload,
                "repair_mount": all(
                    assignment.probe == "backup_target_validation"
                    for assignment in assignments
                ),
            },
            request_id=request_id,
            registry=registry,
            deadline=validation_deadline,
            max_wait_seconds=TARGET_VALIDATION_SERVER_START_SECONDS,
        )
        start_task_id = start_outcome.task_id or ""
        if not start_outcome.ok:
            diagnostic_code = repository_server_diagnostic_code(
                start_outcome.result,
                start_outcome.message,
            )
            public_message = repository_server_public_error_message(diagnostic_code)
            port_exhausted = diagnostic_code == "REPOSITORY_SERVER_PORT_UNAVAILABLE"
            server_result = TargetValidationResult(
                status="failed",
                code=(
                    "PROXY_REPOSITORY_SERVER_PORT_EXHAUSTED"
                    if port_exhausted
                    else "PROXY_REPOSITORY_SERVER_START_FAILED"
                ),
                message=_sanitize_message(
                    public_message
                    or start_outcome.message
                    or "The temporary Repository Server could not start on the Proxy Host.",
                    repository=repository,
                ),
                details={
                    "stage": "server_start",
                    "proxy_name": repository_access.node.name,
                    "proxy_address": host,
                    "address_source": _host_source,
                    "port_range": "51515-52014",
                },
            )
            results.update(
                {assignment.route_key: server_result for assignment in cross}
            )
            return results

        server_payload = {
            "id": repository.id,
            "type": "kopia_server",
            "url": str(
                start_outcome.result.get("server_url")
                or start_outcome.result.get("url")
                or ""
            ).strip(),
            "username": str(start_outcome.result.get("username") or username).strip(),
            # The start outcome is scrubbed before it is returned so it is safe
            # to persist in the task audit record.  Keep using the in-memory
            # credential generated for this session when probing from another
            # node; the scrubbed value (``******``) must never be sent to the
            # Repository Server client.
            "password": password,
            "server_cert_fingerprint": str(
                start_outcome.result.get("server_cert_fingerprint") or ""
            ).strip(),
            "kopia_password": str(
                repository_access.repository_payload.get("kopia_password") or ""
            ).strip(),
            "session_id": session_id,
        }
        if not server_payload["url"] or not server_payload["server_cert_fingerprint"]:
            failure = TargetValidationResult(
                status="failed",
                code="PROXY_REPOSITORY_SERVER_START_FAILED",
                message="The repository Proxy returned incomplete server connection information.",
                details={
                    "stage": "server_start",
                    "proxy_name": repository_access.node.name,
                    "proxy_address": host,
                    "address_source": _host_source,
                    "port_range": "51515-52014",
                },
            )
            results.update({assignment.route_key: failure for assignment in cross})
            return results

        for assignment in cross:
            try:
                probe = _execute_agent_task(
                    organization_id=organization_id,
                    node_id=assignment.target.node.id,
                    kind="repo.status",
                    payload={
                        "repository": server_payload,
                        "probe": assignment.probe,
                        "health_only": True,
                        "skip_ownership_check": assignment.probe
                        == "restore_target_validation",
                    },
                    request_id=request_id,
                    registry=registry,
                    deadline=validation_deadline,
                    max_wait_seconds=TARGET_VALIDATION_AGENT_SECONDS,
                )
                if probe.ok:
                    results[assignment.route_key] = TargetValidationResult(
                        status="success"
                    )
                else:
                    network_failure = _is_proxy_repository_network_failure(
                        probe.message
                    )
                    results[assignment.route_key] = TargetValidationResult(
                        status="failed",
                        code=(
                            "PROXY_REPOSITORY_SERVER_UNREACHABLE"
                            if network_failure
                            else "PROXY_REPOSITORY_SERVER_CONNECTION_FAILED"
                        ),
                        message=_sanitize_message(
                            probe.message
                            or "The backup source could not connect to the Proxy Repository Server.",
                            repository=repository,
                        ),
                        details={
                            "stage": "source_probe",
                            "source_name": assignment.target.node.name,
                            "source_address": str(
                                assignment.target.node.ip_address or ""
                            ),
                            "proxy_name": repository_access.node.name,
                            "proxy_address": host,
                            "endpoint": server_payload["url"],
                            "address_source": _host_source,
                            "port_range": "51515-52014",
                        },
                    )
            except Exception as exc:
                results[assignment.route_key] = _validation_exception_result(
                    exc,
                    repository=repository,
                )
    except Exception as exc:
        failure = _validation_exception_result(exc, repository=repository)
        for assignment in cross:
            results.setdefault(assignment.route_key, failure)
    finally:
        if server_dispatched:
            stop_outcome = _execute_agent_task(
                organization_id=organization_id,
                node_id=repository_access.node.id,
                kind="repository.server.stop",
                payload={"session_id": session_id, "repository_start_task_id": start_task_id},
                request_id=request_id,
                registry=registry,
                deadline=cleanup_deadline,
                max_wait_seconds=TARGET_VALIDATION_CLEANUP_SECONDS,
            )
            if not stop_outcome.ok:
                for assignment in cross:
                    current = results.get(
                        assignment.route_key,
                        server_result
                        or TargetValidationResult(
                            status="failed",
                            code="TARGET_CONNECTION_FAILED",
                            message="Repository validation did not complete.",
                        ),
                    )
                    results[assignment.route_key] = _merge_cleanup_failure(
                        current,
                        stop_outcome,
                        repository=repository,
                        resource_label="temporary Kopia server",
                    )
    return results


def _is_proxy_repository_network_failure(message: object) -> bool:
    lower_message = str(message or "").lower()
    return any(
        token in lower_message
        for token in (
            "connection refused",
            "actively refused",
            "connection reset",
            "connection timed out",
            "context deadline exceeded",
            "i/o timeout",
            "no route to host",
            "network is unreachable",
            "name resolution",
            "no such host",
            "temporary failure in name resolution",
            "timeout awaiting response headers",
            "dial tcp",
            "connectex",
        )
    )


def _execute_agent_task(
    *,
    organization_id: int,
    node_id: int,
    kind: str,
    payload: dict[str, Any],
    request_id: str,
    registry: _ActivityRegistry,
    deadline: float,
    max_wait_seconds: int,
    repository_authority=None,
) -> _AgentOutcome:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _AgentOutcome(
            ok=False,
            status="timeout",
            message="Backup target validation timed out.",
            result={},
            timed_out=True,
        )
    secret_values = _secret_values(payload)
    handle = None
    try:
        persisted_payload = scrub_secrets(payload, extra_values=secret_values)
        if kind == "repository.server.start":
            persisted_payload["validation_cleanup_pending"] = True
        handle = run_agent_task_async(
            organization_id=organization_id,
            node_id=node_id,
            kind=kind,
            payload=payload,
            persisted_payload=persisted_payload,
            correlation_type=TARGET_VALIDATION_CORRELATION_TYPE,
            correlation_id=request_id,
            **({"repository_authority": repository_authority} if repository_authority is not None else {}),
        )
        registry.add(handle.task_id)
        timeout_seconds = max(1, min(int(remaining), int(max_wait_seconds)))
        outcome = wait_for_agent_task(
            task_id=handle.task_id,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        if handle is not None:
            _cancel_agent_task_safely(
                task_id=handle.task_id,
                reason="backup target validation operation failed",
            )
        logger.warning(
            "backup target validation Agent operation failed "
            "request_id=%s node_id=%s kind=%s error_type=%s",
            request_id,
            node_id,
            kind,
            type(exc).__name__,
        )
        return _AgentOutcome(
            ok=False,
            status="failed",
            message="Unable to run the backup target validation task.",
            result={},
            task_id=str(handle.task_id) if handle is not None else None,
        )
    raw_result = outcome.task.result
    result = dict(raw_result) if isinstance(raw_result, dict) else {}
    message = "" if outcome.ok else _agent_failure_message(outcome.task, result)
    try:
        _scrub_node_task(
            task=outcome.task,
            result=result,
            message=message,
            secret_values=secret_values,
        )
    except Exception as exc:
        logger.warning(
            "failed to scrub backup target validation task "
            "request_id=%s task_id=%s error_type=%s",
            request_id,
            handle.task_id,
            type(exc).__name__,
        )
        return _AgentOutcome(
            ok=False,
            status="failed",
            message="Unable to finalize the backup target validation task safely.",
            result={},
            task_id=str(handle.task_id),
        )
    if outcome.timed_out:
        _cancel_agent_task_safely(
            task_id=handle.task_id,
            reason="backup target validation operation timed out",
        )
        safe_task = copy(outcome.task)
        safe_task.result = scrub_secrets(result, extra_values=secret_values)
        safe_task.last_error = str(
            scrub_secrets(message, extra_values=secret_values) or ""
        )[:2000]
        return _AgentOutcome(
            ok=False,
            status="timeout",
            message="Backup target validation timed out.",
            result=scrub_secrets(result, extra_values=secret_values),
            timed_out=True,
            task_id=str(handle.task_id),
            error_details=node_task_error_contract(safe_task, timed_out=True),
        )
    safe_task = copy(outcome.task)
    safe_task.result = scrub_secrets(result, extra_values=secret_values)
    safe_task.last_error = str(
        scrub_secrets(message, extra_values=secret_values) or ""
    )[:2000]
    return _AgentOutcome(
        ok=outcome.ok,
        status=str(outcome.task.status),
        message=str(scrub_secrets(message, extra_values=secret_values) or "")[:1000],
        result=scrub_secrets(result, extra_values=secret_values),
        task_id=str(handle.task_id),
        error_details=node_task_error_contract(safe_task),
    )


def reconcile_validation_repository_servers(*, limit: int) -> None:
    cutoff = timezone.now() - timezone.timedelta(
        seconds=TARGET_VALIDATION_TOTAL_SECONDS + TARGET_VALIDATION_CLEANUP_SECONDS,
    )
    active_statuses = (NodeTask.Status.PENDING, NodeTask.Status.RUNNING)
    active_stops = _validation_repository_stops(
        organization_id=OuterRef("organization_id"),
        node_id=OuterRef("node_id"),
        correlation_type=OuterRef("correlation_type"),
        correlation_id=OuterRef("correlation_id"),
        session_id=OuterRef("payload__session_id"),
    ).filter(status__in=active_statuses)
    late_round = Q(payload__validation_cleanup_after_late_start=True)
    starts = NodeTask.objects.filter(
        kind="repository.server.start",
        payload__validation_cleanup_pending=True,
    ).filter(
        Q(correlation_type=TARGET_VALIDATION_CORRELATION_TYPE, created_at__lte=cutoff)
        | Q(correlation_type="restore.repository_server", payload__validation_cleanup_after_late_start=True)
    ).exclude(status__in=active_statuses)
    eligible = starts.filter(
        ~Exists(active_stops.filter(late_round)),
        late_round | Q(result__late_validation_start_seen=True) | ~Exists(active_stops),
    )
    ids = list(eligible.order_by("created_at", "id").values_list("id", flat=True)[:limit])
    for start_id in ids:
        try:
            with transaction.atomic():
                start = starts.select_for_update().filter(pk=start_id).first()
                if start is None:
                    continue
                session_id = start.payload["session_id"]
                after_late_start = bool(
                    start.payload.get("validation_cleanup_after_late_start")
                    or (start.result or {}).get("late_validation_start_seen")
                )
                stops = _validation_repository_stops(
                    organization_id=start.organization_id,
                    node_id=start.node_id,
                    correlation_type=start.correlation_type,
                    correlation_id=start.correlation_id,
                    session_id=session_id,
                )
                if after_late_start:
                    stops = stops.filter(late_round, payload__repository_start_task_id=str(start.id))
                if stops.filter(status__in=active_statuses).exists():
                    continue
                if not stops.filter(status=NodeTask.Status.SUCCESS).exists():
                    run_agent_task_async(
                        organization_id=start.organization_id,
                        node_id=start.node_id,
                        kind="repository.server.stop",
                        payload={
                            "session_id": session_id,
                            "repository_start_task_id": str(start.id),
                            "cleanup_attempt": 1,
                            "validation_cleanup_after_late_start": after_late_start,
                        },
                        correlation_type=start.correlation_type,
                        correlation_id=start.correlation_id,
                    )
                start.payload = {**start.payload, "validation_cleanup_pending": False}
                start.save(update_fields=["payload"])
        except Exception:
            logger.exception("failed to recover validation proxy cleanup start_id=%s", start_id)


def _validation_repository_stops(*, organization_id, node_id, correlation_type, correlation_id, session_id):
    return NodeTask.objects.filter(
        organization_id=organization_id,
        node_id=node_id,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
        kind="repository.server.stop",
        payload__session_id=session_id,
    )


def _cancel_agent_task_safely(*, task_id: str, reason: str) -> None:
    try:
        cancel_agent_task(task_id=task_id, reason=reason)
    except Exception as exc:
        logger.warning(
            "failed to cancel backup target validation task task_id=%s error_type=%s",
            task_id,
            type(exc).__name__,
        )


def _scrub_node_task(
    *,
    task: NodeTask,
    result: dict[str, Any],
    message: str,
    secret_values: list[str],
) -> None:
    safe_result = scrub_secrets(result, extra_values=secret_values)
    safe_error = str(scrub_secrets(message, extra_values=secret_values) or "")[:2000]
    update_fields: dict[str, Any] = {}
    if safe_result != task.result:
        update_fields["result"] = safe_result
    if safe_error != str(task.last_error or ""):
        update_fields["last_error"] = safe_error
    if update_fields:
        NodeTask.objects.filter(pk=task.pk).update(**update_fields)


def _secret_values(value: Any) -> list[str]:
    values: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in SECRET_VALUE_KEYS and item:
                values.append(str(item))
            else:
                values.extend(_secret_values(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            values.extend(_secret_values(item))
    return values


def _agent_failure_message(task: NodeTask, result: dict[str, Any]) -> str:
    message = str(task.last_error or "").strip()
    extracted = extract_kopia_failure_message(result, last_error=message)
    if extracted:
        return extracted
    for key in ("error", "message", "detail"):
        value = str(result.get(key) or "").strip()
        if value:
            return value
    return message or f"Agent task failed with status {task.status}."


def _outcome_result(
    outcome: _AgentOutcome,
    *,
    failure_code: str,
    repository: Repository,
) -> TargetValidationResult:
    task_id = getattr(outcome, "task_id", None)
    error_details = getattr(outcome, "error_details", None)
    if outcome.ok:
        return TargetValidationResult(status="success")
    if outcome.timed_out:
        return TargetValidationResult(
            status="failed",
            code="VALIDATION_TIMEOUT",
            message="Backup target validation timed out. Try again.",
            details=_agent_outcome_details(outcome),
            task_id=task_id,
            error_details=error_details,
        )
    if outcome.result.get("diagnostic_error_code") == "AGENT_UPGRADE_REQUIRED":
        return TargetValidationResult(
            status="failed",
            code="AGENT_UPGRADE_REQUIRED",
            message=MANAGED_REPOSITORY_AGENT_UPGRADE_MESSAGE,
            task_id=task_id,
            error_details=error_details,
        )
    specific_code = str(outcome.result.get("error_code") or "").strip()
    if specific_code == "REPOSITORY_OWNERSHIP_INVALID":
        message = _sanitize_message(
            outcome.message or "Repository ownership could not be verified.",
            repository=repository,
        )
        return TargetValidationResult(
            status="failed",
            code=specific_code,
            message=message,
            details={
                "stage": "repository_ownership",
                "repository_type": str(repository.repo_type),
                "ownership_error": repository_ownership_failure_reason(
                    outcome.result, message
                ),
                "remediation": "review_repository_ownership",
                **_agent_outcome_details(outcome),
            },
            task_id=task_id,
            error_details=error_details,
        )
    if specific_code in _NAS_WRITE_FAILURE_REMEDIATIONS:
        return TargetValidationResult(
            status="failed",
            code=specific_code,
            message=_sanitize_message(
                outcome.message or "NAS target is not writable.",
                repository=repository,
            ),
            details={
                "stage": "write_precheck",
                "remediation": str(
                    outcome.result.get("remediation")
                    or _NAS_WRITE_FAILURE_REMEDIATIONS[specific_code]
                ).strip(),
                **_agent_outcome_details(outcome),
            },
            task_id=task_id,
            error_details=error_details,
        )
    return TargetValidationResult(
        status="failed",
        code=failure_code,
        message=_sanitize_message(
            outcome.message or "Backup target connection failed.",
            repository=repository,
        ),
        details=_agent_outcome_details(outcome),
        task_id=task_id,
        error_details=error_details,
    )


def _agent_outcome_details(outcome: _AgentOutcome) -> dict[str, Any]:
    details: dict[str, Any] = {}
    task_id = getattr(outcome, "task_id", None)
    error_details = getattr(outcome, "error_details", None)
    if task_id:
        details["agent_task_id"] = task_id
    if error_details:
        details["agent_error_details"] = error_details
    return details


def _nas_outcome_result(
    outcome: _AgentOutcome,
    *,
    repository: Repository,
    execution_node_name: str,
    execution_node_address: str,
    execution_node_os_name: str = "",
    execution_node_inventory: dict[str, Any] | None = None,
) -> TargetValidationResult:
    result = _outcome_result(
        outcome,
        failure_code="NAS_MOUNT_FAILED",
        repository=repository,
    )
    if result.status != "failed":
        return result
    execution_details = dict(result.details)
    execution_details.update(
        {
            "execution_node_name": str(execution_node_name or "").strip(),
            "execution_node_address": str(execution_node_address or "").strip(),
        }
    )
    if result.code in _NAS_WRITE_FAILURE_REMEDIATIONS:
        return TargetValidationResult(
            status="failed",
            code=result.code,
            message=result.message,
            details=execution_details,
            task_id=result.task_id,
            error_details=result.error_details,
        )
    if result.code != "NAS_MOUNT_FAILED":
        return TargetValidationResult(
            status=result.status,
            code=result.code,
            message=result.message,
            details=execution_details,
            task_id=result.task_id,
            error_details=result.error_details,
        )

    smb_charset_unavailable = str(
        outcome.result.get("error_code") or ""
    ).strip() == "SMB_CHARSET_UNAVAILABLE" or any(
        marker in str(outcome.message or "").lower()
        for marker in _SMB_CHARSET_FAILURE_MARKERS
    )
    if smb_charset_unavailable:
        inventory = (
            execution_node_inventory
            if isinstance(execution_node_inventory, dict)
            else {}
        )
        return TargetValidationResult(
            status="failed",
            code="SMB_CHARSET_UNAVAILABLE",
            message=result.message,
            details={
                "stage": "smb_charset",
                "execution_node_name": str(execution_node_name or "").strip(),
                "execution_node_address": str(execution_node_address or "").strip(),
                "execution_node_os_name": str(
                    inventory.get("os_name") or execution_node_os_name or ""
                ).strip(),
                "os_family": str(
                    inventory.get("os_family") or inventory.get("os") or ""
                ).strip(),
                "os_version": str(inventory.get("os_version") or "").strip(),
                "charset": str(outcome.result.get("charset") or "utf8").strip(),
                "kernel": str(outcome.result.get("kernel") or "").strip(),
                "module": "nls_utf8",
                **_agent_outcome_details(outcome),
            },
            task_id=result.task_id,
            error_details=result.error_details,
        )

    helper_result = (
        str(outcome.result.get("error_code") or "").strip(),
        str(outcome.result.get("remediation") or "").strip(),
        str(outcome.result.get("dependency") or "").strip(),
        str(outcome.result.get("helper") or "").strip(),
    )
    if helper_result not in _NAS_MOUNT_HELPER_RESULTS:
        return TargetValidationResult(
            status=result.status,
            code=result.code,
            message=result.message,
            details=execution_details,
            task_id=result.task_id,
            error_details=result.error_details,
        )

    return TargetValidationResult(
        status=result.status,
        code=result.code,
        message=result.message,
        details={
            "stage": "mount_helper",
            "remediation": helper_result[1],
            "dependency": helper_result[2],
            "helper": helper_result[3],
            "execution_node_name": str(execution_node_name or "").strip(),
            "execution_node_address": str(execution_node_address or "").strip(),
            **_agent_outcome_details(outcome),
        },
        task_id=result.task_id,
        error_details=result.error_details,
    )


def _s3_outcome_result(
    outcome: _AgentOutcome,
    *,
    repository: Repository,
    managed_backup_validation: bool = False,
    execution_node_name: str = "",
) -> TargetValidationResult:
    if (
        managed_backup_validation and not outcome.ok
        and (not managed_storage_ownership_failure(outcome.result, outcome.message) or outcome.timed_out)
    ):
        code, message, _, details = managed_storage_failure(
            outcome.result, node_name=execution_node_name,
            status="timeout" if outcome.timed_out else outcome.status, message=outcome.message,
        )
        return TargetValidationResult(
            status="failed", code=code, message=message, details=details,
            task_id=outcome.task_id,
        )
    if not outcome.ok and not outcome.timed_out and s3_clock_skew_failure(outcome.result, outcome.message):
        return TargetValidationResult(
            status="failed",
            code=S3_CLOCK_SKEW_CODE,
            message=S3_CLOCK_SKEW_MESSAGE,
            details={
                "stage": "repository_connect",
                "remediation": "synchronize_source_time",
            },
        )
    return _outcome_result(
        outcome,
        failure_code="S3_CONNECTION_FAILED",
        repository=repository,
    )


def _merge_cleanup_failure(
    current: TargetValidationResult,
    cleanup: _AgentOutcome,
    *,
    repository: Repository,
    resource_label: str,
) -> TargetValidationResult:
    cleanup_code = repository_server_diagnostic_code(
        cleanup.result,
        cleanup.message,
    )
    public_cleanup_message = repository_server_public_error_message(cleanup_code)
    cleanup_message = _sanitize_message(
        public_cleanup_message
        or cleanup.message
        or f"Failed to clean up the {resource_label}.",
        repository=repository,
    )
    cleanup_details = _agent_outcome_details(cleanup)
    if cleanup.task_id:
        cleanup_details["cleanup_task_id"] = cleanup.task_id
    if cleanup.error_details:
        cleanup_details["cleanup_error_details"] = cleanup.error_details
    if current.status == "success":
        return TargetValidationResult(
            status="failed",
            code="CLEANUP_FAILED",
            message=f"Connection succeeded, but cleanup failed: {cleanup_message}"[
                :1000
            ],
            details={
                **current.details,
                **cleanup_details,
            },
            task_id=current.task_id or cleanup.task_id,
            error_details=current.error_details or cleanup.error_details,
        )
    message = current.message or "Backup target connection failed."
    return TargetValidationResult(
        status="failed",
        code=current.code or "TARGET_CONNECTION_FAILED",
        message=f"{message} Cleanup also failed: {cleanup_message}"[:1000],
        details={
            **current.details,
            **cleanup_details,
        },
        task_id=current.task_id or cleanup.task_id,
        error_details=current.error_details or cleanup.error_details,
    )


def _validation_exception_result(
    exc: Exception,
    *,
    repository: Repository | None = None,
) -> TargetValidationResult:
    if isinstance(exc, (ValidationError, ValueError)):
        message = _exception_message(exc)
    else:
        logger.warning(
            "unexpected backup target validation failure error_type=%s",
            type(exc).__name__,
        )
        message = "Backup target validation failed unexpectedly. Try again."
    lowered = message.lower()
    if isinstance(exc, ManagedRepositoryAgentUpgradeRequired):
        code = exc.code
    elif "source" in lowered and "not found" in lowered:
        code = "SOURCE_NOT_FOUND"
    elif "offline" in lowered or "not online" in lowered:
        code = "SOURCE_NODE_OFFLINE"
    elif "not bound" in lowered:
        code = "SOURCE_PROXY_NOT_BOUND"
    elif "repository" in lowered and "not found" in lowered:
        code = "REPOSITORY_NOT_FOUND"
    elif "endpoint" in lowered or "compatible" in lowered:
        code = "REPOSITORY_INCOMPATIBLE"
    else:
        code = "TARGET_CONNECTION_FAILED"
    return TargetValidationResult(
        status="failed",
        code=code,
        message=_sanitize_message(message, repository=repository),
    )


def _exception_message(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        if hasattr(exc, "message_dict"):
            messages = [
                str(message)
                for values in exc.message_dict.values()
                for message in (values if isinstance(values, list) else [values])
            ]
            if messages:
                return " ".join(messages)
        if getattr(exc, "messages", None):
            return " ".join(str(message) for message in exc.messages)
    return str(exc or "Backup target validation failed.").strip()


def _sanitize_message(
    message: str,
    *,
    repository: Repository | None = None,
) -> str:
    extra_values = _secret_values(repository.config) if repository is not None else []
    safe = str(
        scrub_secrets(str(message or ""), extra_values=extra_values) or ""
    ).strip()
    return (safe or "Backup target validation failed.")[:1000]


__all__ = [
    "TARGET_VALIDATION_ACTIVE_SECONDS",
    "TARGET_VALIDATION_MAX_WORKERS",
    "TARGET_VALIDATION_TOTAL_SECONDS",
    "validate_backup_targets",
]
