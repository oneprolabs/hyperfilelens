from __future__ import annotations

from contextlib import nullcontext

import logging
import os
import time
from uuid import UUID, uuid4

from celery import shared_task
from celery.signals import worker_ready
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import CharField, Exists, OuterRef, Q
from django.db.models.functions import Cast
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from common.observability.celery_context import logged_celery_task

from apps.monitor.services.events import schedule_repository_health_event
from apps.node.models import Node, NodeTask
from apps.storage.conf import (
    repository_health_check_mode,
    repository_health_timeout_seconds,
    repository_health_interval_seconds,
    repository_usage_interval_seconds,
)
from apps.storage.services.internal.repository_sampling import (
    finish_sample,
    reserve_sample,
    retry_delay,
)
from apps.storage.services.internal.repository_health_budget import repository_health_budget
from apps.storage.repositories.models import (
    Repository,
    RepositoryExecutionTarget,
    RepositoryTask,
)
from apps.storage.services.internal.background_capacity import (
    BackgroundStorageLease,
    try_acquire_background_storage_capacity,
)
from apps.storage.services.internal.repository_capabilities import CAPABILITIES_NOT_READY
from apps.storage.services.internal.repository_location import (
    invalidate_repository_location_ownership,
)
from apps.storage.services.internal.repository_maintenance_summary import (
    maintenance_summary_from_result,
)
from apps.storage.services.internal.repository_health import (
    dispatch_automatic_repository_observation,
    is_repository_ownership_failure,
    probe_repository_health,
    repository_health_lock_key,
)
from apps.storage.services.internal.repository_errors import (
    ManagedRepositoryAuthorizationLost,
    is_repository_health_transport_unconfirmed,
)
from apps.storage.services.internal.s3_validation_errors import (
    classify_s3_validation_error,
)
from apps.storage.services.internal.repository_usage import (
    enqueue_repository_usage_refresh,
    repository_usage_scope,
    sync_all_repositories,
    sync_organization_repositories,
)
from apps.storage.services.internal.kopia_cli import (
    KopiaCliCancelled,
    KopiaCliError,
    KopiaControlDecision,
    KopiaExecutionLeaseLost,
    KopiaProcessTerminatedError,
    KopiaRepositoryBusyError,
    run_maintenance,
    usage_collection_execution,
)
from apps.storage.services.internal.repository_access import repository_payload_for_node
from apps.storage.services.internal.repository_agent_operation import (
    RepositoryAgentOperationResult,
    RepositoryAgentOperationStateUnknown,
    RepositoryAgentOperationTimeout,
    resolve_or_dispatch_repository_agent_operation,
)
from apps.storage.services.internal.repository_operations import (
    fence_controller_repository_operation,
    finalize_repository_operation,
    maintenance_settings,
    repository_execution_target_has_owned_location,
    schedule_due_maintenance,
    set_controller_repository_operation_step,
    set_task_step,
    start_controller_repository_operation,
)
from apps.storage.services.internal.repository_secrets import scrub_secrets
from apps.task.models import Task, TaskStep
from apps.task.services.interface import append_task_step_event, start_task
from apps.task.services.recovery import (
    CONTROL_PLANE_RESTART_INTERRUPTED,
    RecoveryDecision,
    RecoveryPlan,
    record_recovery_decision,
)


_REPOSITORY_USAGE_CAPACITY_MAX_RETRIES = 3


logger = logging.getLogger(__name__)

_REPOSITORY_HEALTH_LOCK_TIMEOUT_SECONDS = 300
_REPOSITORY_HEALTH_STARTUP_DISPATCH_LOCK_TIMEOUT_SECONDS = 600
_REPOSITORY_HEALTH_RETRY_DELAY_SECONDS = 30
_REPOSITORY_OPERATION_LOCK_TIMEOUT_SECONDS = 30
_REPOSITORY_OPERATION_CONFLICT_RETRY_SECONDS = 3


def _repository_health_lock(repository_id: int) -> str:
    return repository_health_lock_key(repository_id)


def _repository_health_startup_dispatch_lock() -> str:
    return "storage:repository-health:startup-dispatch"


def _project_bound_node_unavailability(repository: Repository) -> bool:
    """Mark a bound repository offline when its execution node is not online."""
    if (
        repository.bind_node_type != Repository.BindNodeType.PROXY
        or not repository.bind_node_id
    ):
        return False
    node_availability = Node.objects.filter(
        pk=repository.bind_node_id,
        organization_id=repository.organization_id,
        is_deleted=False,
    ).values_list("availability", flat=True).first()
    if node_availability != Node.Availability.OFFLINE:
        return False
    if repository.health == Repository.Health.OFFLINE:
        return True
    previous_health = repository.health
    current_scope = Repository.objects.filter(
        pk=repository.id,
        status=Repository.Status.CREATED,
        bind_node_type=Repository.BindNodeType.PROXY,
        bind_node_id=repository.bind_node_id,
        updated_at=repository.updated_at,
    )
    projected = bool(
        current_scope.update(
            health=Repository.Health.OFFLINE,
            health_failures=0,
            health_error_code="",
            health_error_message="",
        )
    )
    if projected:
        repository.health = Repository.Health.OFFLINE
        repository.health_failures = 0
        schedule_repository_health_event(
            organization_id=repository.organization_id,
            repository_id=repository.id,
            repository_name=repository.name,
            previous_health=previous_health,
            health=Repository.Health.OFFLINE,
        )
    return projected


@worker_ready.connect
def enqueue_startup_repository_health_checks(sender=None, **_kwargs) -> None:
    """Schedule one health sweep when a Celery worker becomes ready."""
    dispatch_repository_health_checks.apply_async(kwargs={"startup": True})


@shared_task(name="apps.storage.tasks.reconcile_storage_repositories")
@logged_celery_task(
    name="apps.storage.tasks.reconcile_storage_repositories",
    trace_keys=(
        "organization_id",
        "repo_type",
        "limit",
        "force",
        "background",
        "capacity_retry_attempt",
    ),
)
def reconcile_storage_repositories(
    *,
    organization_id: int | None = None,
    repository_ids: list[int] | None = None,
    repo_type: str | None = None,
    limit: int = 200,
    force: bool = False,
    stale_after_seconds: int | None = 900,
    background: bool = False,
    capacity_retry_attempt: int = 0,
    sample_recorded_at: str | None = None,
    periodic: bool = False,
    sample_key: str | None = None,
    refresh_key: str | None = None,
    sampling_interval_seconds: int | None = None,
):
    """Refresh repository capacity and usage metrics for dashboards and alerts."""
    recorded_at = (
        parse_datetime(sample_recorded_at) if sample_recorded_at else timezone.now()
    )
    if recorded_at is None:
        raise ValueError("sample_recorded_at must be an ISO 8601 datetime.")
    if repository_ids is not None and len(repository_ids) == 0:
        return {
            "repositories_scanned": 0, "repositories_synced": 0,
            "repositories_failed": 0, "failed_repository_ids": [],
            "repositories_deferred": 0, "deferred_repository_ids": [],
            "stopped_early": False, "snapshots_upserted": 0,
            "snapshots_marked_deleted": 0, "observations_dispatched": 0,
        }
    if periodic:
        queued = 0
        # A due-check only enqueues bounded individual scopes; it never opens Kopia.
        for repository in repository_usage_scope(
            Repository.objects.all(), periodic=True,
        ).order_by("usage_last_success_at", "id").iterator(chunk_size=200):
            if queued >= limit:
                break
            reservation = reserve_sample(
                repository, "usage", sampling_interval_seconds or repository_usage_interval_seconds(),
                stagger=sampling_interval_seconds is None,
            )
            if reservation is None:
                continue
            key, _slot = reservation
            pending_key = f"storage:usage-pending:{repository.organization_id}:{repository.id}"
            if not cache.add(pending_key, True, timeout=600):
                finish_sample(key, successful=False, deferred=True)
                continue
            try:
                reconcile_storage_repositories.apply_async(kwargs={
                    "organization_id": repository.organization_id,
                    "repository_ids": [repository.id], "force": True,
                    "background": True, "sample_key": key,
                    "refresh_key": pending_key,
                })
                queued += 1
            except Exception:
                finish_sample(key, successful=False, deferred=True)
                cache.delete(pending_key)
                logger.exception("Unable to dispatch usage repository_id=%s", repository.id)
        return {"queued": queued}
    serialized_recorded_at = recorded_at.isoformat()
    background_lease = None
    if background:
        background_lease = try_acquire_background_storage_capacity(
            operation="repository-usage-sync",
            identity=str(uuid4()),
        )
        if background_lease is None:
            retry_attempt = max(0, int(capacity_retry_attempt or 0))
            retry_scheduled = retry_attempt < _REPOSITORY_USAGE_CAPACITY_MAX_RETRIES
            if retry_scheduled:
                reconcile_storage_repositories.apply_async(
                    kwargs={
                        "organization_id": organization_id,
                        "repository_ids": repository_ids,
                        "repo_type": repo_type,
                        "limit": limit,
                        "force": force,
                        "stale_after_seconds": stale_after_seconds,
                        "background": True,
                        "capacity_retry_attempt": retry_attempt + 1,
                        "sample_recorded_at": serialized_recorded_at,
                        "sample_key": sample_key,
                        "refresh_key": refresh_key,
                    },
                    countdown=retry_delay(retry_attempt),
                )
            if not retry_scheduled:
                finish_sample(sample_key, successful=False, deferred=True)
                if refresh_key:
                    cache.delete(refresh_key)
            return {
                "repositories_scanned": 0,
                "repositories_synced": 0,
                "repositories_failed": 0,
                "failed_repository_ids": [],
                "repositories_deferred": 0,
                "deferred_repository_ids": [],
                "stopped_early": False,
                "snapshots_upserted": 0,
                "snapshots_marked_deleted": 0,
                "observations_dispatched": 0,
                "status": "deferred_background_capacity",
                "capacity_retry_attempt": retry_attempt,
                "retry_scheduled": retry_scheduled,
            }

    def synchronize() -> dict:
        if organization_id is not None:
            return sync_organization_repositories(
                organization_id=int(organization_id),
                repository_ids=repository_ids,
                repo_type=repo_type,
                limit=limit,
                force=force,
                stale_after_seconds=stale_after_seconds,
                recorded_at=recorded_at,
                async_agent_probes=True,
                should_continue=(
                    (lambda: background_lease.valid)
                    if background_lease is not None
                    else None
                ),
            )
        return sync_all_repositories(
            repository_ids=repository_ids,
            repo_type=repo_type,
            limit=limit,
            force=force,
            stale_after_seconds=stale_after_seconds,
            recorded_at=recorded_at,
            async_agent_probes=True,
            should_continue=(
                (lambda: background_lease.valid)
                if background_lease is not None
                else None
            ),
        )

    active_key = None
    if repository_ids and len(repository_ids) == 1:
        active_key = f"storage:usage-active:{organization_id}:{repository_ids[0]}"
        lifetime = max(600, 2 * int(os.getenv("HFL_KOPIA_TIMEOUT_SECONDS", "120")) + 420)
        if not cache.add(active_key, True, timeout=lifetime):
            if background_lease is not None:
                background_lease.release()
            if refresh_key:
                cache.set(f"{refresh_key}:followup", True, timeout=lifetime)
            finish_sample(sample_key, successful=False, deferred=True)
            return {"status": "deduplicated", "repositories_synced": 0}
    try:
        execution_started = timezone.now()
        if refresh_key:
            cache.delete(f"{refresh_key}:followup")
        if background_lease is None:
            result = synchronize()
        else:
            with background_lease, usage_collection_execution(lambda: background_lease.valid):
                result = synchronize()
        successful = not result.get("repositories_failed") and not result.get("stopped_early")
        if repository_ids:
            successful = successful and not Repository.objects.filter(
                organization_id=organization_id, id__in=repository_ids,
            ).exclude(
                usage_probe_status=Repository.MetricProbeStatus.SUCCESS,
                usage_last_success_at__gte=execution_started,
            ).exists()
        finish_sample(sample_key, successful=successful)
    except Exception:
        finish_sample(sample_key, successful=False)
        raise
    finally:
        if active_key:
            cache.delete(active_key)
        if refresh_key:
            if cache.get(f"{refresh_key}:followup"):
                cache.touch(refresh_key, timeout=600)
                reconcile_storage_repositories.apply_async(
                    kwargs={"organization_id": organization_id, "repository_ids": repository_ids,
                            "force": True, "background": True, "refresh_key": refresh_key},
                    countdown=120,
                )
            else:
                cache.delete(refresh_key)
    return {
        "repositories_scanned": result.get(
            "repositories_attempted", result.get("repositories_synced", 0)
        ),
        "repositories_synced": result.get("repositories_synced", 0),
        "repositories_failed": result.get("repositories_failed", 0),
        "failed_repository_ids": result.get("failed_repository_ids", []),
        "repositories_deferred": result.get("repositories_deferred", 0),
        "deferred_repository_ids": result.get("deferred_repository_ids", []),
        "stopped_early": bool(result.get("stopped_early", False)),
        "snapshots_upserted": result.get("snapshots_upserted", 0),
        "snapshots_marked_deleted": 0,
        "observations_dispatched": result.get("observations_dispatched", 0),
    }


@shared_task(name="apps.storage.tasks.dispatch_repository_health_checks")
@logged_celery_task(name="apps.storage.tasks.dispatch_repository_health_checks")
def dispatch_repository_health_checks(
    *, startup: bool = False, sampling_interval_seconds: int | None = None,
):
    """Fan out one lightweight health task per eligible repository."""
    if startup and not cache.add(
        _repository_health_startup_dispatch_lock(),
        "1",
        timeout=_REPOSITORY_HEALTH_STARTUP_DISPATCH_LOCK_TIMEOUT_SECONDS,
    ):
        return {"dispatched": 0, "startup": True, "skipped": "duplicate_startup"}

    repository_ids = list(
        Repository.objects.filter(
            status=Repository.Status.CREATED,
            repo_type__in=[
                Repository.Type.S3,
                Repository.Type.NAS,
                Repository.Type.PROXY_FS,
            ],
        )
        .order_by("id")
    )
    dispatched = 0
    for repository in repository_ids:
        reservation = None if startup else reserve_sample(
            repository, "health", sampling_interval_seconds or repository_health_interval_seconds(),
            stagger=sampling_interval_seconds is None,
        )
        if not startup and reservation is None:
            continue
        try:
            check_storage_repository_health.apply_async(
                kwargs={"repository_id": repository.id,
                        "sample_key": reservation[0] if reservation else None}
            )
            dispatched += 1
        except Exception:
            logger.exception(
                "failed to enqueue repository health check repository_id=%s",
                repository.id,
            )
            if reservation:
                finish_sample(reservation[0], successful=False, deferred=True)
    return {"dispatched": dispatched, "startup": startup}


@shared_task(name="apps.storage.tasks.check_storage_repository_health")
@logged_celery_task(
    name="apps.storage.tasks.check_storage_repository_health",
    trace_keys=("repository_id",),
)
def check_storage_repository_health(
    *, repository_id: int, retry_attempt: int = 0,
    capacity_retry_attempt: int = 0, sample_key: str | None = None,
):
    """Probe one repository; two consecutive failures confirm it as offline."""
    lock_key = _repository_health_lock(repository_id)
    budget = repository_health_timeout_seconds()
    mode = repository_health_check_mode()
    logger.info("repository health probe repository_id=%s mode=%s timeout_seconds=%s",
                repository_id, mode, budget)
    if not cache.add(
        lock_key, "1", timeout=max(_REPOSITORY_HEALTH_LOCK_TIMEOUT_SECONDS, budget + 60),
    ):
        return {"repository_id": repository_id, "status": "skipped", "locked": True}

    observed = False
    try:
        repository = Repository.objects.filter(
            id=repository_id,
            status=Repository.Status.CREATED,
            repo_type__in=[
                Repository.Type.S3,
                Repository.Type.NAS,
                Repository.Type.PROXY_FS,
            ],
        ).first()
        if repository is None:
            return {
                "repository_id": repository_id,
                "status": "skipped",
                "eligible": False,
            }
        if _project_bound_node_unavailability(repository):
            return {
                "repository_id": repository_id,
                "status": Repository.Health.OFFLINE,
                "probe_status": "bound_node_offline",
                "health_failures": repository.health_failures,
            }
        if repository.repo_type == Repository.Type.S3:
            if _controller_maintenance_is_running(repository.id):
                return _deferred_repository_health_result(
                    repository,
                    probe_status="deferred_maintenance",
                )
        try:
            node_tasks = dispatch_automatic_repository_observation(
                repository=repository,
                retry_attempt=retry_attempt,
            )
        except ValidationError:
            return {
                "repository_id": repository_id,
                "status": repository.health,
                "probe_status": "transport_unknown",
                "health_failures": repository.health_failures,
            }
        if node_tasks is not None:
            observed = bool(node_tasks)
            return {
                "repository_id": repository_id,
                "status": repository.health,
                "probe_status": "dispatched" if node_tasks else "deferred",
                "node_task_ids": [str(node_task.id) for node_task in node_tasks],
                "node_task_id": str(node_tasks[0].id) if node_tasks else "",
            }
        background_lease = None
        if repository.repo_type == Repository.Type.S3:
            background_lease = try_acquire_background_storage_capacity(
                operation="repository-health",
                identity=str(repository.id),
            )
            if background_lease is None:
                if capacity_retry_attempt < 3:
                    check_storage_repository_health.apply_async(
                        kwargs={"repository_id": repository_id, "retry_attempt": retry_attempt,
                                "capacity_retry_attempt": capacity_retry_attempt + 1,
                                "sample_key": sample_key},
                        countdown=retry_delay(capacity_retry_attempt),
                    )
                return _deferred_repository_health_result(
                    repository,
                    probe_status="deferred_background_capacity",
                )
        try:
            observed = True
            with repository_health_budget(budget):
                if background_lease is None:
                    health = probe_repository_health(repository)
                else:
                    with background_lease:
                        health = probe_repository_health(repository)
        except Exception as exc:
            if repository_health_check_mode() != mode:
                return {"repository_id": repository_id, "status": "skipped", "stale": True}
            if _exception_chain_contains(exc, KopiaRepositoryBusyError):
                observed = False
                return _deferred_repository_health_result(
                    repository,
                    probe_status="deferred_repository_busy",
                )
            logger.warning(
                "repository health check failed repository_id=%s retry_attempt=%s error_type=%s",
                repository_id,
                retry_attempt,
                type(exc).__name__,
            )
            error_code, error_message = _repository_health_error(repository, exc)
            if is_repository_ownership_failure(exc):
                invalidate_repository_location_ownership(repository)
                return _record_repository_health_failure(
                    repository=repository,
                    retry_attempt=retry_attempt,
                    fail_immediately=True,
                    error_code=error_code,
                    error_message=error_message,
                )
            if is_repository_health_transport_unconfirmed(exc):
                return {
                    "repository_id": repository_id,
                    "status": repository.health,
                    "probe_status": "transport_unknown",
                    "health_failures": repository.health_failures,
                }
            return _record_repository_health_failure(
                repository=repository,
                retry_attempt=retry_attempt,
                error_code=error_code,
                error_message=error_message,
            )
        if repository_health_check_mode() != mode:
            return {"repository_id": repository_id, "status": "skipped", "stale": True}
        current_scope = Repository.objects.filter(
            pk=repository_id,
            status=Repository.Status.CREATED,
            repo_type=repository.repo_type,
            bind_node_type=repository.bind_node_type,
            bind_node_id=repository.bind_node_id,
            updated_at=repository.updated_at,
        )
        if repository.health != health or repository.health_failures or repository.health_error_code:
            if not current_scope.update(
                health=health,
                health_failures=0,
                health_error_code="",
                health_error_message="",
            ):
                return {
                    "repository_id": repository_id,
                    "status": "skipped",
                    "stale": True,
                }
            schedule_repository_health_event(
                organization_id=repository.organization_id,
                repository_id=repository.id,
                repository_name=repository.name,
                previous_health=repository.health,
                health=health,
            )
        elif not current_scope.exists():
            return {
                "repository_id": repository_id,
                "status": "skipped",
                "stale": True,
            }
        return {"repository_id": repository_id, "status": health}
    finally:
        finish_sample(sample_key, successful=observed, deferred=not observed)
        cache.delete(lock_key)


def _controller_maintenance_is_running(repository_id: int) -> bool:
    return RepositoryTask.objects.filter(
        repository_id=repository_id,
        owner_type=RepositoryExecutionTarget.OwnerType.CONTROLLER,
        operation_type__in=[
            RepositoryTask.OperationType.MAINTENANCE_QUICK,
            RepositoryTask.OperationType.MAINTENANCE_FULL,
        ],
        task__status=Task.Status.RUNNING,
    ).exists()


def _deferred_repository_health_result(
    repository: Repository,
    *,
    probe_status: str,
) -> dict:
    return {
        "repository_id": repository.id,
        "status": repository.health,
        "probe_status": probe_status,
        "health_failures": repository.health_failures,
    }


def _exception_chain_contains(exc: Exception, expected_type: type[Exception]) -> bool:
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, expected_type):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _repository_health_error(repository: Repository, exc: Exception) -> tuple[str, str]:
    """Return a stable, safe user-facing error for a failed health probe."""
    if is_repository_ownership_failure(exc):
        return (
            "STORAGE.OWNERSHIP_MISMATCH",
            "The repository ownership marker could not be verified. Check that the configured storage location belongs to this repository.",
        )
    if repository.repo_type == Repository.Type.S3:
        failure = classify_s3_validation_error(exc, operation="bucket_access")
        return failure.code, failure.message
    return (
        "STORAGE.REPOSITORY_CHECK_FAILED",
        "The repository health check failed. Try again or review the storage connection settings.",
    )


def _record_repository_health_failure(
    *,
    repository: Repository,
    retry_attempt: int,
    fail_immediately: bool = False,
    error_code: str = "STORAGE.REPOSITORY_CHECK_FAILED",
    error_message: str = "Repository health check failed. Try again or review the storage connection settings.",
) -> dict:
    """Persist a failed probe and retry it once before declaring the target offline."""
    failure_count = (
        2 if fail_immediately else min(int(repository.health_failures or 0) + 1, 2)
    )
    health = Repository.Health.OFFLINE if failure_count >= 2 else repository.health
    current_scope = Repository.objects.filter(
        pk=repository.id,
        status=Repository.Status.CREATED,
        repo_type=repository.repo_type,
        bind_node_type=repository.bind_node_type,
        bind_node_id=repository.bind_node_id,
        updated_at=repository.updated_at,
    )
    if not current_scope.update(
        health=health,
        health_failures=failure_count,
        health_error_code=error_code,
        health_error_message=error_message[:1000],
    ):
        return {"repository_id": repository.id, "status": "skipped", "stale": True}
    schedule_repository_health_event(
        organization_id=repository.organization_id,
        repository_id=repository.id,
        repository_name=repository.name,
        previous_health=repository.health,
        health=health,
    )

    if failure_count == 1 and retry_attempt == 0:
        check_storage_repository_health.apply_async(
            kwargs={"repository_id": repository.id, "retry_attempt": 1},
            countdown=_REPOSITORY_HEALTH_RETRY_DELAY_SECONDS,
        )
        return {
            "repository_id": repository.id,
            "status": repository.health,
            "health_failures": failure_count,
            "retry_scheduled": True,
        }
    return {
        "repository_id": repository.id,
        "status": health,
        "health_failures": failure_count,
    }


@shared_task(name="apps.storage.tasks.schedule_repository_maintenance")
@logged_celery_task(name="apps.storage.tasks.schedule_repository_maintenance")
def schedule_repository_maintenance():
    repository_task_ids = schedule_due_maintenance()
    for repository_task_id in repository_task_ids:
        execute_repository_operation.apply_async(
            kwargs={"repository_task_id": repository_task_id}
        )
    return {
        "scheduled": len(repository_task_ids),
        "repository_task_ids": repository_task_ids,
    }


@shared_task(name="apps.storage.tasks.reconcile_repository_operations")
@logged_celery_task(
    name="apps.storage.tasks.reconcile_repository_operations",
    trace_keys=("limit",),
)
def reconcile_repository_operations(*, limit: int = 100):
    """Requeue active repository operations for one idempotent advance."""
    active_agent_task = NodeTask.objects.filter(
        parent_task_id=OuterRef("task_id"),
        status__in=[NodeTask.Status.PENDING, NodeTask.Status.RUNNING],
    )
    resolved_create_agent_task = NodeTask.objects.filter(
        correlation_type="repository_create",
        kind="repo.initialize",
        status__in=[
            NodeTask.Status.SUCCESS,
            NodeTask.Status.FAILED,
            NodeTask.Status.CANCELED,
        ],
    ).filter(
        Q(pk=OuterRef("remote_task_id"))
        | Q(
            correlation_id=Cast(
                OuterRef("task__task_uuid"),
                output_field=CharField(),
            )
        )
    )
    repository_task_ids = list(
        RepositoryTask.objects.annotate(
            has_active_agent=Exists(active_agent_task),
            has_resolved_create_agent=Exists(resolved_create_agent_task),
        )
        .filter(
            Q(task__status__in=[Task.Status.PENDING, Task.Status.RUNNING])
            | Q(task__status=Task.Status.WAITING, has_active_agent=False)
            | Q(
                task__status=Task.Status.BLOCKED,
                has_resolved_create_agent=True,
            ),
        )
        .exclude(
            task__status=Task.Status.WAITING,
            task__error_code=CAPABILITIES_NOT_READY,
            due_at__gt=timezone.now(),
        )
        .exclude(
            task__status=Task.Status.WAITING,
            task__error_code="MANAGED_REPOSITORY_INITIALIZATION_PENDING",
            due_at__gt=timezone.now(),
        )
        .exclude(
            operation_type=RepositoryTask.OperationType.SNAPSHOT_RECONCILE,
            task__error_code="ORPHAN_EXECUTION_CONFIRMING",
            due_at__gt=timezone.now(),
        )
        .order_by("task__updated_at", "id")
        .values_list("id", flat=True)[: max(1, int(limit))]
    )
    for repository_task_id in repository_task_ids:
        execute_repository_operation.apply_async(
            kwargs={"repository_task_id": repository_task_id}
        )
    return {
        "scanned": len(repository_task_ids),
        "redispatched": len(repository_task_ids),
        "repository_task_ids": repository_task_ids,
    }


@shared_task(
    name="apps.storage.tasks.execute_repository_operation",
    soft_time_limit=maintenance_settings().execution_timeout_seconds + 60,
    time_limit=maintenance_settings().execution_timeout_seconds + 120,
)
@logged_celery_task(
    name="apps.storage.tasks.execute_repository_operation",
    trace_keys=("repository_task_id",),
)
def execute_repository_operation(*, repository_task_id: int):
    row = RepositoryTask.objects.select_related("task").get(pk=repository_task_id)
    if row.operation_type == RepositoryTask.OperationType.SNAPSHOT_RECONCILE:
        from apps.storage.services.internal.orphan_snapshots import run_orphan_reconciliation
        # Reuse the durable advance lock, but never treat its expiry as remote completion.
        key = f"storage:orphan:advance:{row.id}"
        token = str(uuid4())
        if not cache.add(key, token, timeout=21660):
            return {"status": "already_advancing"}
        try:
            return run_orphan_reconciliation(row.id)
        finally:
            if cache.get(key) == token:
                cache.delete(key)
    if (
        row.operation_type == RepositoryTask.OperationType.MAINTENANCE_FULL
        and row.task.status == Task.Status.PENDING
        and row.task.trigger_type in {Task.TriggerType.SYSTEM, Task.TriggerType.RETRY}
        and row.due_at is not None
    ):
        from apps.storage.services.internal.repository_operations import _inside_full_window
        if not _inside_full_window(timezone.now(), maintenance_settings()):
            return {"status": "deferred_maintenance_window"}
    task_identity = (
        RepositoryTask.objects.filter(pk=repository_task_id)
        .values_list("owner_type", "operation_type", "task__status")
        .first()
    )
    if task_identity is None:
        raise RepositoryTask.DoesNotExist(repository_task_id)
    owner_type, operation_type, task_status = task_identity
    is_controller_maintenance = (
        owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER
        and operation_type
        in {
            RepositoryTask.OperationType.MAINTENANCE_QUICK,
            RepositoryTask.OperationType.MAINTENANCE_FULL,
        }
    )
    if is_controller_maintenance and task_status == Task.Status.PENDING:
        background_lease = try_acquire_background_storage_capacity(
            operation="repository-maintenance",
            identity=str(repository_task_id),
        )
        if background_lease is None:
            return {
                "status": "deferred_background_capacity",
                "repository_task_id": repository_task_id,
            }
        with background_lease:
            return _execute_repository_operation(
                repository_task_id=repository_task_id,
                background_lease=background_lease,
            )
    is_cleanup = operation_type in {
        RepositoryTask.OperationType.CLEANUP_TARGET,
        RepositoryTask.OperationType.CLEANUP_REPOSITORY,
    }
    uses_controller_workflow_lock = operation_type in {
        RepositoryTask.OperationType.CREATE_REPOSITORY,
        RepositoryTask.OperationType.REPAIR_BIND,
        RepositoryTask.OperationType.REPAIR_REMOUNT,
        RepositoryTask.OperationType.CHECK,
        RepositoryTask.OperationType.CREDENTIAL_ROTATE,
    }
    if (
        owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER
        and not is_cleanup
        and not uses_controller_workflow_lock
    ):
        return _execute_repository_operation(repository_task_id=repository_task_id)

    lock_key = f"storage:repository-operation:advance:{int(repository_task_id)}"
    owner_token = str(uuid4())
    if not cache.add(
        lock_key,
        owner_token,
        timeout=_REPOSITORY_OPERATION_LOCK_TIMEOUT_SECONDS,
    ):
        execute_repository_operation.apply_async(
            kwargs={"repository_task_id": int(repository_task_id)},
            countdown=_REPOSITORY_OPERATION_CONFLICT_RETRY_SECONDS,
        )
        return {
            "status": "rescheduled",
            "repository_task_id": repository_task_id,
            "retry_in_seconds": _REPOSITORY_OPERATION_CONFLICT_RETRY_SECONDS,
        }
    try:
        return _execute_repository_operation(repository_task_id=repository_task_id)
    finally:
        if cache.get(lock_key) == owner_token:
            cache.delete(lock_key)


def _execute_repository_operation(
    *,
    repository_task_id: int,
    background_lease: BackgroundStorageLease | None = None,
):
    repository_task = RepositoryTask.objects.select_related(
        "task", "repository", "execution_target"
    ).get(pk=repository_task_id)
    if repository_task.operation_type == RepositoryTask.OperationType.CHECK:
        from apps.storage.services.internal.repository_check import (
            run_repository_check_task,
        )

        return run_repository_check_task(repository_task_id=repository_task.id)
    if repository_task.operation_type == RepositoryTask.OperationType.CREDENTIAL_ROTATE:
        from apps.storage.services.internal.repository_credential_rotation import (
            run_repository_credential_rotation_task,
        )

        return run_repository_credential_rotation_task(
            repository_task_id=repository_task.id
        )
    if repository_task.operation_type in {
        RepositoryTask.OperationType.CREATE_REPOSITORY,
        RepositoryTask.OperationType.REPAIR_BIND,
        RepositoryTask.OperationType.REPAIR_REMOUNT,
    }:
        from apps.storage.services.internal.repository_create import (
            run_repository_create_task,
        )

        return run_repository_create_task(repository_task_id=repository_task.id)
    if repository_task.operation_type in {
        RepositoryTask.OperationType.CLEANUP_TARGET,
        RepositoryTask.OperationType.CLEANUP_REPOSITORY,
    }:
        from apps.storage.services.internal.repository_cleanup import (
            run_repository_cleanup_task,
        )

        return run_repository_cleanup_task(repository_task_id=repository_task.id)
    task = repository_task.task
    if task.status in {
        Task.Status.SUCCESS,
        Task.Status.FAILED,
        Task.Status.CANCELLED,
        Task.Status.TIMEOUT,
    }:
        return {"status": task.status, "idempotent": True}
    started_now = task.status == Task.Status.PENDING
    execution_token: UUID | None = repository_task.execution_token
    if started_now:
        if repository_task.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER:
            execution_token = start_controller_repository_operation(
                repository_task_id=repository_task.id
            )
            repository_task.refresh_from_db()
            task.refresh_from_db()
            if execution_token is None:
                return {"status": task.status, "idempotent": True}
        else:
            start_task(task_uuid=task.task_uuid, organization_id=task.organization_id)
    elif task.status == Task.Status.RUNNING:
        if repository_task.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER:
            return _recover_controller_repository_operation(repository_task)
    else:
        return {"status": task.status, "idempotent": True}
    try:
        if started_now:
            _raise_for_control_decision(
                _set_repository_operation_step(
                    repository_task,
                    execution_token,
                    "prepare_repository_operation",
                    status=TaskStep.Status.SUCCESS,
                    progress=10,
                )
            )
            _raise_for_control_decision(
                _set_repository_operation_step(
                    repository_task,
                    execution_token,
                    "verify_repository_owner",
                    status=TaskStep.Status.RUNNING,
                    progress=10,
                )
            )
            if (
                repository_task.execution_target is None
                or not repository_execution_target_has_owned_location(
                    repository_task.execution_target
                )
            ):
                raise ValueError("Repository location ownership requires verification.")
            _raise_for_control_decision(
                _set_repository_operation_step(
                    repository_task,
                    execution_token,
                    "verify_repository_owner",
                    status=TaskStep.Status.SUCCESS,
                    progress=20,
                )
            )
            _raise_for_control_decision(
                _set_repository_operation_step(
                    repository_task,
                    execution_token,
                    "run_repository_operation",
                    status=TaskStep.Status.RUNNING,
                    progress=25,
                )
            )
        operation = _execute_maintenance(
            repository_task,
            allow_dispatch=started_now,
            execution_token=execution_token,
            background_lease=background_lease,
        )
        if operation.waiting:
            return {
                "status": "waiting",
                "repository_task_id": repository_task.id,
                "remote_task_id": str(operation.node_task_id),
            }
        result = operation.result
        summary = maintenance_summary_from_result(
            result,
            mode=("full" if repository_task.operation_type == RepositoryTask.OperationType.MAINTENANCE_FULL else "quick"),
        )
        if summary is not None:
            result = {**result, "maintenance_summary": summary}
            append_task_step_event(
                task=repository_task.task,
                step_name="run_repository_operation",
                message="Repository maintenance summary",
                metadata={
                    "event_type": "repository_maintenance_summary",
                    "maintenance_summary": summary,
                },
            )
        _raise_for_control_decision(
            _set_repository_operation_step(
                repository_task,
                execution_token,
                "run_repository_operation",
                status=TaskStep.Status.SUCCESS,
                progress=80,
            )
        )
        if task.steps.filter(step_name="refresh_repository_usage").exists():
            # Only pre-existing tasks have this legacy placeholder. New
            # maintenance tasks refresh usage independently after completion.
            _raise_for_control_decision(
                _set_repository_operation_step(
                    repository_task,
                    execution_token,
                    "refresh_repository_usage",
                    status=TaskStep.Status.SKIPPED,
                    progress=0,
                )
            )
        _raise_for_control_decision(
            _set_repository_operation_step(
                repository_task,
                execution_token,
                "finalize_repository_operation",
                status=TaskStep.Status.SUCCESS,
                progress=100,
            )
        )
        completed_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=True,
            result_payload=scrub_secrets(result),
            expected_execution_token=execution_token,
        )
        if completed_task.status == Task.Status.SUCCESS:
            transaction.on_commit(
                lambda: _enqueue_post_maintenance_usage(repository_task)
            )
        return {
            "status": completed_task.status,
            "repository_task_id": repository_task.id,
        }
    except KopiaCliCancelled as exc:
        repository_task.refresh_from_db(fields=["cancel_reason"])
        cancelled_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=False,
            cancelled=True,
            error_message=repository_task.cancel_reason or str(exc),
            expected_execution_token=execution_token,
        )
        return {
            "status": cancelled_task.status,
            "repository_task_id": repository_task.id,
        }
    except ManagedRepositoryAuthorizationLost:
        # The CLI supervisor has stopped/reaped its child before propagating
        # this exception. Never leave a known denial RUNNING until watchdog
        # recovery mislabels it as a Controller restart. Finalization still
        # fences replacements/cancellation using the exact execution token.
        failed_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=False,
            error_code=ManagedRepositoryAuthorizationLost.error_code,
            error_message=ManagedRepositoryAuthorizationLost.public_message,
            expected_execution_token=execution_token,
        )
        return {"status": failed_task.status, "repository_task_id": repository_task.id}
    except KopiaExecutionLeaseLost:
        if background_lease is not None and not background_lease.valid:
            logger.warning(
                "repository operation background capacity lease lost "
                "repository_task_id=%s task_uuid=%s",
                repository_task.id,
                task.task_uuid,
            )
            failed_task = finalize_repository_operation(
                repository_task_id=repository_task.id,
                succeeded=False,
                error_code="BACKGROUND_STORAGE_CAPACITY_LOST",
                error_message=(
                    "Controller background storage capacity coordination was lost. "
                    "The maintenance process was stopped and will be retried."
                ),
                expected_execution_token=execution_token,
            )
            return {
                "status": failed_task.status,
                "repository_task_id": repository_task.id,
            }
        logger.warning(
            "repository operation execution lease lost repository_task_id=%s task_uuid=%s",
            repository_task.id,
            task.task_uuid,
        )
        return {"status": "lease_lost", "repository_task_id": repository_task.id}
    except RepositoryAgentOperationStateUnknown as exc:
        task.refresh_from_db(fields=["current_step", "progress"])
        record_recovery_decision(
            task=task,
            plan=RecoveryPlan(
                decision=RecoveryDecision.FAIL,
                reason=str(exc),
                evidence={
                    "current_step": task.current_step,
                    "operation_type": repository_task.operation_type,
                },
            ),
        )
        failed_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=False,
            error_code=CONTROL_PLANE_RESTART_INTERRUPTED,
            error_message=str(exc),
            expected_execution_token=execution_token,
        )
        return {"status": failed_task.status, "repository_task_id": repository_task.id}
    except Exception as exc:
        logger.warning(
            "Repository maintenance failed task_uuid=%s: %s",
            task.task_uuid,
            scrub_secrets(str(exc)),
        )
        failed_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=False,
            error_code=_repository_operation_error_code(exc),
            error_message=_repository_operation_error_message(exc),
            expected_execution_token=execution_token,
        )
        return {"status": failed_task.status, "repository_task_id": repository_task.id}


def _enqueue_post_maintenance_usage(repository_task: RepositoryTask) -> None:
    """A broker outage must not relabel an already successful maintenance."""
    try:
        enqueue_repository_usage_refresh(
            organization_id=repository_task.repository.organization_id,
            repository_ids=[repository_task.repository_id],
            limit=1,
            force=True,
            trigger="storage.maintenance.completed",
        )
    except Exception:
        # Scheduled collection remains the fallback. Do not log broker secrets.
        logger.warning(
            "post-maintenance usage refresh could not be queued repository_id=%s",
            repository_task.repository_id,
        )


def _recover_controller_repository_operation(repository_task: RepositoryTask) -> dict:
    task = repository_task.task
    settings = maintenance_settings()
    now = timezone.now()
    token = repository_task.execution_token
    heartbeat = repository_task.execution_heartbeat_at
    heartbeat_fresh = bool(
        token
        and heartbeat
        and (now - heartbeat).total_seconds() <= settings.heartbeat_stale_seconds
    )
    if repository_task.cancel_requested_at is not None:
        if heartbeat_fresh:
            return {"status": "cancelling", "repository_task_id": repository_task.id}
        cancelled_task = finalize_repository_operation(
            repository_task_id=repository_task.id,
            succeeded=False,
            cancelled=True,
            error_message=repository_task.cancel_reason,
            expected_execution_token=token,
        )
        return {
            "status": cancelled_task.status,
            "repository_task_id": repository_task.id,
        }
    if heartbeat_fresh:
        return {"status": task.status, "idempotent": True}

    if token is None:
        legacy_started_at = task.started_at or task.updated_at or task.created_at
        if (
            now - legacy_started_at
        ).total_seconds() <= settings.execution_timeout_seconds:
            return {"status": task.status, "idempotent": True}

    recovery_token = fence_controller_repository_operation(
        repository_task_id=repository_task.id,
        expected_execution_token=token,
    )
    if recovery_token is None:
        repository_task.refresh_from_db()
        return {"status": repository_task.task.status, "idempotent": True}

    reason = (
        "Controller repository maintenance lost its execution heartbeat after a "
        "control-plane interruption."
    )
    record_recovery_decision(
        task=task,
        plan=RecoveryPlan(
            decision=RecoveryDecision.FAIL,
            reason=reason,
            evidence={
                "current_step": task.current_step,
                "operation_type": repository_task.operation_type,
                "execution_token": str(token) if token else None,
                "execution_heartbeat_at": heartbeat.isoformat() if heartbeat else None,
            },
        ),
    )
    failed_task = finalize_repository_operation(
        repository_task_id=repository_task.id,
        succeeded=False,
        error_code=CONTROL_PLANE_RESTART_INTERRUPTED,
        error_message=reason,
        expected_execution_token=recovery_token,
    )
    return {"status": failed_task.status, "repository_task_id": repository_task.id}


def _set_repository_operation_step(
    repository_task: RepositoryTask,
    execution_token: UUID | None,
    step_name: str,
    *,
    status: str,
    progress: int,
) -> KopiaControlDecision:
    if repository_task.owner_type != RepositoryExecutionTarget.OwnerType.CONTROLLER:
        set_task_step(
            repository_task.task,
            step_name,
            status=status,
            progress=progress,
        )
        return KopiaControlDecision.CONTINUE
    if execution_token is None:
        return KopiaControlDecision.LOST_LEASE
    result = set_controller_repository_operation_step(
        repository_task_id=repository_task.id,
        expected_execution_token=execution_token,
        step_name=step_name,
        status=status,
        progress=progress,
    )
    return KopiaControlDecision(result)


def _raise_for_control_decision(decision: KopiaControlDecision) -> None:
    if decision == KopiaControlDecision.CANCEL:
        raise KopiaCliCancelled("Kopia repository maintenance was cancelled")
    if decision == KopiaControlDecision.LOST_LEASE:
        raise KopiaExecutionLeaseLost(
            "Kopia repository maintenance execution lease was lost"
        )


def _execute_maintenance(
    repository_task: RepositoryTask,
    *,
    allow_dispatch: bool = True,
    execution_token: UUID | None = None,
    background_lease: BackgroundStorageLease | None = None,
) -> RepositoryAgentOperationResult:
    if repository_task.operation_type not in {
        RepositoryTask.OperationType.MAINTENANCE_QUICK,
        RepositoryTask.OperationType.MAINTENANCE_FULL,
    }:
        raise ValueError(
            f"Operation {repository_task.operation_type} is not implemented"
        )
    full = (
        repository_task.operation_type == RepositoryTask.OperationType.MAINTENANCE_FULL
    )
    settings = maintenance_settings()
    if repository_task.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER:
        if execution_token is None:
            raise KopiaExecutionLeaseLost(
                "Controller repository maintenance has no execution lease"
            )
        if background_lease is None or not background_lease.valid:
            raise KopiaExecutionLeaseLost(
                "Controller repository maintenance has no background capacity lease"
            )
        from apps.storage.services.internal.repository_provider import managed_repository_provider
        provider = managed_repository_provider(repository_task.repository)
        execution = (
            provider.maintenance_execution(repository_task, execution_token)
            if provider is not None else nullcontext()
        )
        from apps.storage.services.internal.repository_write_budget import (
            controller_budget_preparation,
        )

        with execution, controller_budget_preparation(repository_task, execution_token):
            result = run_maintenance(
                repository_task.repository,
                full=full,
                owner_identity=repository_task.owner_identity,
                timeout_seconds=settings.execution_timeout_seconds,
                control=_controller_execution_control(
                    repository_task_id=repository_task.id,
                    execution_token=execution_token,
                    heartbeat_interval_seconds=settings.heartbeat_interval_seconds,
                    background_lease=background_lease,
                ),
            )
        if not background_lease.valid:
            raise KopiaExecutionLeaseLost(
                "Controller repository maintenance background capacity lease was lost"
            )
        return RepositoryAgentOperationResult(
            waiting=False,
            node_task_id=repository_task.remote_task_id,
            result={
                "operation_type": repository_task.operation_type,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "maintenance_summary": result.maintenance_summary,
            },
        )

    from apps.node.models import Node

    node = Node.objects.filter(
        id=repository_task.owner_node_id,
        organization_id=repository_task.repository.organization_id,
        is_deleted=False,
    ).first()
    if node is None:
        raise ValueError("Repository owner node was not found")
    inventory = (
        (node.metadata or {}).get("inventory")
        if isinstance(node.metadata, dict)
        else {}
    )
    capabilities = inventory.get("capabilities") if isinstance(inventory, dict) else []
    if "repository_operation_v1" not in (
        capabilities if isinstance(capabilities, list) else []
    ):
        raise ValueError("Repository owner does not advertise repository_operation_v1")
    repository_payload = repository_payload_for_node(
        repository=repository_task.repository,
        node=node,
        source_type="proxy" if node.role == "proxy" else "agent",
        source_ref_id=node.id,
    )
    outcome = resolve_or_dispatch_repository_agent_operation(
        repository_task=repository_task,
        node=node,
        payload={
            "operation_type": repository_task.operation_type,
            "owner_identity": repository_task.owner_identity,
            "repository": repository_payload,
        },
        persisted_payload={
            "repository_id": repository_task.repository_id,
            "operation_type": repository_task.operation_type,
            "owner_node_id": node.id,
        },
        correlation_type="repository_operation",
        timeout_seconds=settings.execution_timeout_seconds,
        allow_dispatch=allow_dispatch,
    )
    return RepositoryAgentOperationResult(
        waiting=outcome.waiting,
        node_task_id=outcome.node_task_id,
        result=scrub_secrets(outcome.result),
    )


def _controller_execution_control(
    *,
    repository_task_id: int,
    execution_token: UUID,
    heartbeat_interval_seconds: int,
    background_lease: BackgroundStorageLease,
):
    next_heartbeat = time.monotonic() + heartbeat_interval_seconds

    def control() -> KopiaControlDecision:
        nonlocal next_heartbeat
        if not background_lease.valid:
            return KopiaControlDecision.LOST_LEASE
        state = (
            RepositoryTask.objects.filter(
                pk=repository_task_id,
                execution_token=execution_token,
            )
            .values("cancel_requested_at")
            .first()
        )
        if state is None:
            return KopiaControlDecision.LOST_LEASE
        if state["cancel_requested_at"] is not None:
            return KopiaControlDecision.CANCEL
        monotonic_now = time.monotonic()
        if monotonic_now >= next_heartbeat:
            updated = RepositoryTask.objects.filter(
                pk=repository_task_id,
                execution_token=execution_token,
            ).update(execution_heartbeat_at=timezone.now())
            if updated != 1:
                return KopiaControlDecision.LOST_LEASE
            next_heartbeat = monotonic_now + heartbeat_interval_seconds
        return KopiaControlDecision.CONTINUE

    return control


def _repository_operation_error_code(exc: Exception) -> str:
    if isinstance(exc, (TimeoutError, RepositoryAgentOperationTimeout)) or (
        isinstance(exc, KopiaCliError) and "timed out" in str(exc).lower()
    ):
        return "REPOSITORY_OPERATION_TIMEOUT"
    if isinstance(exc, KopiaCliError):
        return "REPOSITORY_MAINTENANCE_FAILED"
    return "REPOSITORY_OPERATION_FAILED"


def _repository_operation_error_message(exc: Exception) -> str:
    from apps.task.event_text import neutral_event_text

    if isinstance(exc, KopiaProcessTerminatedError):
        return (
            "Repository maintenance stopped unexpectedly. Check Controller "
            "resource and service diagnostics before retrying."
        )
    if isinstance(exc, (TimeoutError, RepositoryAgentOperationTimeout)) or (
        isinstance(exc, KopiaCliError) and "timed out" in str(exc).lower()
    ):
        return "Repository maintenance did not finish within the execution time limit."
    if isinstance(exc, KopiaRepositoryBusyError):
        return "Repository is busy with another operation. Wait for it to finish before retrying maintenance."
    message = str(exc).lower()
    if isinstance(exc, KopiaCliError):
        if any(marker in message for marker in ("accessdenied", "access denied", "permission denied")):
            return "Repository maintenance was denied access to storage. Check the repository credentials and permissions before retrying."
        if any(marker in message for marker in ("connection refused", "no such host", "name resolution")):
            return "Repository maintenance could not connect to storage. Check the storage endpoint and network connectivity before retrying."
        return (
            "Repository maintenance could not complete. Check the repository "
            "configuration and Controller service logs for this task before retrying."
        )
    return neutral_event_text(str(scrub_secrets(str(exc)))) or (
        "Repository maintenance failed. Check service logs for this task before retrying."
    )


@shared_task(name="apps.storage.tasks.run_storage_provider_validation")
@logged_celery_task(name="apps.storage.tasks.run_storage_provider_validation")
def run_storage_provider_validation(run_id: str):
    from apps.storage.provider_catalog.validation import execute_validation_run

    execute_validation_run(run_id)
    return {"run_id": run_id}


@shared_task(name="apps.storage.tasks.cleanup_storage_provider_validation")
@logged_celery_task(name="apps.storage.tasks.cleanup_storage_provider_validation")
def cleanup_storage_provider_validation(run_id: str):
    from apps.storage.provider_catalog.validation import cleanup_validation_run

    cleanup_validation_run(run_id)
    return {"run_id": run_id}


@shared_task(name="apps.storage.tasks.cleanup_expired_storage_provider_validations")
@logged_celery_task(
    name="apps.storage.tasks.cleanup_expired_storage_provider_validations"
)
def cleanup_expired_storage_provider_validations():
    from apps.storage.provider_catalog.validation import cleanup_expired_validation_runs

    return cleanup_expired_validation_runs()
