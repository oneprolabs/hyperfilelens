"""Conservative write admission; object PUTs never query the control plane.

Lock order is any Repository/NodeTask row lock, then the organization budget
advisory lock, then budget/execution rows. Reconciliation locks Repository
before the budget lock in each short transaction; it never holds either
across cloud I/O. Grant and settlement helpers take no Repository/NodeTask locks.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import connection, transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.storage.budget.models import RepositoryWriteBudget, RepositoryWriteExecution
from apps.storage.repositories.models import Repository
from common.errors import AppError
from common.extension_spi import get_quota_provider

if TYPE_CHECKING:
    from collections.abc import Iterator

    from apps.storage.repositories.models import RepositoryTask
    from .orphan_delete_execution import ControllerDelete

BATCH_BYTES = 128 * 1024**2
# This is part of the cap, shared by all writers, not extra task capacity.
FINALIZATION_BYTES = 8 * 1024**2
MAX_REQUEST_BYTES = 2**53 - 1
logger = logging.getLogger(__name__)
CAPABILITY = "repository_write_budget_v1"


@dataclass(frozen=True)
class _ControllerPreparation:
    repository_id: int
    operation_id: int
    execution_token: uuid.UUID | None
    orphan_execution: ControllerDelete | None = None


_controller_preparation: ContextVar[_ControllerPreparation | None] = ContextVar(
    "repository_write_budget_preparation", default=None,
)
_snapshot_cleanup_repository: ContextVar[int | None] = ContextVar(
    "snapshot_cleanup_repository", default=None,
)


@contextmanager
def controller_snapshot_cleanup_budget(repository: Repository) -> Iterator[None]:
    """Scope recovery writes to an authorized fallback under its execution lock."""
    marker = _snapshot_cleanup_repository.set(repository.pk)
    try:
        yield
    finally:
        _snapshot_cleanup_repository.reset(marker)


@contextmanager
def controller_budget_preparation(
    repository_task: RepositoryTask, execution_token: uuid.UUID,
) -> Iterator[None]:
    """Bind the current supervised maintenance before its first Kopia write.

    Only this exact, live execution may exclude itself from the legacy drain.
    The token is rechecked around physical measurement; other repositories
    and concurrent/unconfirmed operations keep their normal barriers.
    """
    marker = _controller_preparation.set(_ControllerPreparation(
        repository_id=repository_task.repository_id,
        operation_id=repository_task.pk,
        execution_token=execution_token,
    ))
    try:
        _preparing_controller_operation_id(repository_task.repository)
        yield
    finally:
        _controller_preparation.reset(marker)


def _preparing_controller_operation_id(repository: Repository) -> int | None:
    from apps.storage.repositories.models import RepositoryTask
    from .kopia_cli import KopiaExecutionLeaseLost

    preparation = _controller_preparation.get()
    if preparation is None or preparation.repository_id != repository.pk:
        return None
    if preparation.orphan_execution is not None:
        return _preparing_orphan_operation_id(repository, preparation)
    if preparation.execution_token is None or not RepositoryTask.objects.filter(
        pk=preparation.operation_id,
        repository=repository,
        owner_type="controller",
        operation_type__in=("maintenance.quick", "maintenance.full"),
        execution_token=preparation.execution_token,
        cancel_requested_at__isnull=True,
        task__status="running",
    ).exists():
        raise KopiaExecutionLeaseLost(
            "Controller maintenance lost its execution lease during budget preparation."
        )
    return preparation.operation_id


def prepare_orphan_write_budget(execution: ControllerDelete) -> None:
    """Prepare before the current orphan deleter creates any execution intent.

    Ordinary orphan tasks may not have an execution token yet. Their exact
    ControllerDelete context, active target, candidate and lack of pending
    deletion intents provide the bootstrap proof instead. The narrow scope
    ends before Kopia starts; deletion keeps its existing journal/lease checks.
    """
    repository = execution.rt.repository
    if not required(repository):
        return
    budget = RepositoryWriteBudget.objects.filter(repository=repository).first()
    if budget is not None and budget.ready:
        return
    marker = _controller_preparation.set(_ControllerPreparation(
        repository_id=repository.pk,
        operation_id=execution.rt.pk,
        execution_token=execution.rt.execution_token,
        orphan_execution=execution,
    ))
    try:
        _preparing_controller_operation_id(repository)
        prepare_scope(repository)
    finally:
        _controller_preparation.reset(marker)


def _preparing_orphan_operation_id(
    repository: Repository, preparation: _ControllerPreparation,
) -> int:
    from django.db.models import F

    from apps.storage.repositories.models import (
        OrphanSnapshotDeleteAttempt, RepositoryOrphanSnapshot, RepositoryTask,
    )
    from .kopia_cli import KopiaExecutionLeaseLost
    from .orphan_delete_execution import current_delete_execution, repository_delete_revision

    execution = preparation.orphan_execution
    if (
        execution is not current_delete_execution()
        or execution.attempt is not None
    ):
        raise KopiaExecutionLeaseLost(
            "Orphan budget preparation requires the current unstarted deletion executor."
        )
    operation = RepositoryTask.objects.select_related("repository").filter(
        pk=preparation.operation_id,
        repository=repository,
        owner_type="controller",
        operation_type="snapshot.reconcile",
        execution_token=preparation.execution_token,
        cancel_requested_at__isnull=True,
        task__status="running",
        task__organization_id=repository.organization_id,
        execution_target__repository=repository,
        execution_target__organization_id=repository.organization_id,
        execution_target__owner_type="controller",
        execution_target__is_active=True,
        execution_target__active_task_id=F("task_id"),
    ).first()
    if (
        operation is None
        or repository_delete_revision(operation.repository) != execution.revision
        or not RepositoryOrphanSnapshot.objects.filter(
            pk=execution.candidate.pk,
            target_id=operation.execution_target_id,
            snapshot_id=execution.candidate.snapshot_id,
            status="candidate",
        ).exists()
    ):
        raise KopiaExecutionLeaseLost(
            "Orphan deletion ownership changed during budget preparation."
        )
    if (
        RepositoryOrphanSnapshot.objects.filter(
            target__repository=repository, status="deleting",
        ).exists()
        or OrphanSnapshotDeleteAttempt.objects.filter(
            candidate__target__repository=repository, state="prepared",
        ).exists()
    ):
        raise _error("UNSETTLED")
    return operation.pk


READ_TASKS = frozenset(
    {
        "restore",
        "restore.run",
        "kopia.restore",
        "snapshot.list",
        "snapshot.browse",
        "snapshot.download",
        "snapshot.download.plan",
        "lens.snapshot.browse",
        "lens.snapshot.scope.resolve",
        "repo.status",
    }
)
ERROR_MESSAGE = "The repository has no safe write capacity available."
MESSAGES = {
    "EXCEEDED": "The repository or its Owner has reached the storage limit. Free space or increase the limit before retrying.",
    "RESERVED": "Available storage capacity is reserved by other tasks. Wait for them to finish, then retry.",
    "RECONCILING": "Repository usage is being reconciled. Retry after the current executions finish.",
    "NOT_READY": "Physical repository usage cannot be verified. Check storage access and repository ownership.",
    "UNSETTLED": "The repository still has active or unconfirmed write executions.",
    "UNSUPPORTED": "Upgrade the Agent and Kopia to support repository write budgets.",
    "EXECUTION_CLOSED": "Repository write authorization is no longer active.",
}


def _error(reason: str, *, status: int = 409, limit_scope: str | None = None) -> AppError:
    return AppError(
        code=f"STORAGE.WRITE_BUDGET_{reason}",
        status=status,
        title=ERROR_MESSAGE,
        diagnostic=MESSAGES.get(reason, f"Repository write budget: {reason}."),
        meta={"reason": reason, **({"limit_scope": limit_scope} if limit_scope else {})},
    )


def _lock(organization_id: int) -> None:
    if not connection.in_atomic_block:
        raise RuntimeError("Write budget locking requires a transaction.")
    # Independent from repository row locks and EE license admission locks.
    if connection.vendor == "postgresql":
        key = int.from_bytes(
            hashlib.sha256(f"storage-budget:{organization_id}".encode()).digest()[:8],
            "big",
            signed=True,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])
    else:
        raise RuntimeError("Repository write budgets require PostgreSQL.")


def lock_organization_write_budgets(organization_id: int) -> None:
    _lock(organization_id)


def personal_pool(repository: Repository) -> dict | None:
    """EE supplies a proven Owner scope; Host never imports EE modules."""
    provider = get_quota_provider()
    method = getattr(provider, "repository_write_budget_pool", None)
    if (repository.config or {}).get("credential_mode") and not callable(method):
        # An old EE plugin must not silently turn finite Personal capacity
        # into an ordinary Unlimited Host repository.
        raise _error("NOT_READY", status=503)
    pool = method(repository) if callable(method) else None
    if pool is not None and (
        not isinstance(pool, dict)
        or type(pool.get("limit_bytes")) is not int
        or not 0 <= pool["limit_bytes"] <= MAX_REQUEST_BYTES
        or not isinstance(pool.get("repository_ids"), list)
        or repository.pk not in pool["repository_ids"]
        or any(
            type(identifier) is not int or identifier <= 0
            for identifier in pool["repository_ids"]
        )
    ):
        raise _error("NOT_READY", status=503)
    return pool


def required(repository: Repository) -> bool:
    from .repository_usage import capacity_bytes_from_config

    return repository.repo_type == Repository.Type.S3 and (
        capacity_bytes_from_config(repository.config) > 0
        or personal_pool(repository) is not None
        or RepositoryWriteBudget.objects.filter(repository_id=repository.pk).exists()
    )


def read_guard_required(repository: Repository) -> bool:
    """Read access must not depend on an available Owner growth policy."""
    from .repository_usage import capacity_bytes_from_config

    return repository.repo_type == "s3" and (
        bool((repository.config or {}).get("credential_mode"))
        or capacity_bytes_from_config(repository.config) > 0
        or RepositoryWriteBudget.objects.filter(repository=repository).exists()
    )


def _exposure(budget: RepositoryWriteBudget) -> int:
    held = (
        budget.executions.filter(accounted_bytes__gt=0).aggregate(
            value=Sum("accounted_bytes"),
        )["value"]
        or 0
    )
    return budget.baseline_bytes + held


def controller_lock_id(execution_id) -> int:
    return int.from_bytes(
        hashlib.sha256(f"storage-budget-controller:{execution_id}".encode()).digest()[
            :8
        ],
        "big",
        signed=True,
    )


def _pool_exposure(pool: dict) -> int:
    """Use durable baselines where present, physical observations otherwise.

    An unprepared sibling cannot silently contribute zero. Preparing each
    sibling uses its own write barrier before it can authorize new growth.
    """
    total = 0
    for repository in Repository.objects.filter(pk__in=pool["repository_ids"]):
        if (
            repository.status == Repository.Status.REMOVED
            and repository.cleanup_result == Repository.CleanupResult.DELETED
        ):
            continue
        budget = RepositoryWriteBudget.objects.filter(repository=repository).first()
        if budget is not None:
            if budget.epoch == 0:
                raise _error("NOT_READY", status=503)
            total += _exposure(budget)
        else:
            raise _error("NOT_READY", status=503)
    return total


def measure_physical_usage(repository: Repository) -> int:
    """Count the full trusted prefix, including Kopia config/ownership objects."""
    from .repository_provider import managed_repository_provider
    from .kopia_cli import assert_usage_collection_active
    from .repository_secrets import resolve_repository_secrets
    from .s3_client import _client
    from .repository_endpoints import repository_control_endpoint

    provider = managed_repository_provider(repository)
    if provider is not None:
        return provider.measure_physical_usage(repository)
    claims = repository.location_claims.filter(
        scope="repository",
        namespace_resolved_at__isnull=False,
    )
    if repository.status == Repository.Status.CREATING:
        claims = claims.filter(state__in=("reserved", "initializing", "owned"))
    else:
        claims = claims.filter(state="owned", ownership_verified_at__isnull=False)
        if (
            not claims.exists()
            and repository.status == Repository.Status.CREATED
            and repository.location_claims.filter(
                scope="repository",
                state="owned",
                legacy_adoption_required=True,
                ownership_verified_at__isnull=True,
            ).exists()
        ):
            from .repository_ownership import verify_legacy_s3_repository_access

            # Bootstrap only a proven migrated scope. This does not establish
            # ownership or permit destructive work; the marker still needs
            # its usual conditional PUT, budget debit and durable readback.
            verify_legacy_s3_repository_access(repository)
            claims = repository.location_claims.filter(
                scope="repository",
                state="owned",
                legacy_adoption_required=True,
                ownership_verified_at__isnull=True,
                namespace_resolved_at__isnull=False,
            )
    if not claims.exists():
        raise _error("NOT_READY", status=503)
    config = repository.config or {}
    secret = resolve_repository_secrets(repository)
    with closing(
        _client(
            endpoint=repository_control_endpoint(config),
            region=config.get("region"),
            access_key_id=str(
                config.get("access_key_id") or secret.get("access_key_id") or ""
            ),
            secret_access_key=str(secret.get("secret_access_key") or ""),
            s3_url_style=config.get("s3_url_style"),
            use_tls=config.get("use_tls", True),
            timeout_seconds=20,
        )
    ) as client:
        total = 0
        prefix = str(config.get("prefix") or "")
        for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=repository.s3_bucket,
            Prefix=prefix,
        ):
            assert_usage_collection_active()
            for item in page.get("Contents", []):
                size, key = item.get("Size"), item.get("Key")
                if (
                    type(size) is not int
                    or size < 0
                    or not isinstance(key, str)
                    or not key.startswith(prefix)
                ):
                    raise _error("NOT_READY", status=503)
                total += size
        return total


def reconcile(repository: Repository, *, exclude_task_id=None) -> bool:
    """Fence new grants during LIST. Unknown executions retain their exposure.

    No recovery timeout reopens a lost fence: a failed/abandoned measurement
    can be retried, but only with a fresh token and unchanged execution set.
    """
    from apps.node.models import NodeTask
    from apps.storage.repositories.models import RepositoryTask
    from .repository_usage import repository_observation_revision

    revision = repository_observation_revision(repository)
    token = uuid.uuid4()
    with transaction.atomic():
        # Cleanup and Owner changes already lock Repository before _lock().
        # Match that order, including the FK check when creating a budget.
        current = Repository.objects.select_for_update().get(pk=repository.pk)
        if repository_observation_revision(current) != revision:
            raise _error("NOT_READY", status=503)
        _lock(repository.organization_id)
        budget, _ = RepositoryWriteBudget.objects.get_or_create(repository=repository)
        preparing_operation_id = _preparing_controller_operation_id(repository)
        # Pre-upgrade Controller maintenance has no write-budget execution.
        # Drain it before establishing the first enforceable baseline. The
        # current token-verified supervisor has not started its first writer.
        if (
            budget.epoch == 0
            and RepositoryTask.objects.filter(
                repository=repository,
                owner_type="controller",
                task__status__in=("pending", "running", "waiting", "blocked"),
                operation_type__in=(
                    "maintenance.quick",
                    "maintenance.full",
                    "snapshot.reconcile",
                ),
            ).exclude(pk=preparing_operation_id).exists()
        ):
            return False
        open_executions = list(budget.executions.filter(state="open"))
        for execution in open_executions:
            if execution.node_task_id is None:
                # A dedicated PG session belongs to the local coordinator.
                # Its loss revokes further grants, not already issued bytes.
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_try_advisory_xact_lock(%s)",
                        [controller_lock_id(execution.pk)],
                    )
                    if not cursor.fetchone()[0]:
                        return False
            task = NodeTask.objects.filter(pk=execution.node_task_id).first()
            if (
                task
                and task.status in {"pending", "running"}
                and not task.cancel_requested_at
            ):
                return False
            execution.state = RepositoryWriteExecution.State.UNCERTAIN
            execution.closed_at = timezone.now()
            execution.save(update_fields=["state", "closed_at"])
        # Drain pre-upgrade tasks too, including encrypted delivery payloads.
        from apps.task.models import TaskResource
        from apps.node.services.internal.task import REPOSITORY_WRITE_BUDGET_GATE

        parent_ids = TaskResource.objects.filter(
            resource_type="repository",
            resource_id=repository.pk,
        ).values_list("task_id", flat=True)
        from django.db.models import Q

        old_tasks = NodeTask.objects.filter(
            Q(parent_task_id__in=parent_ids)
            | Q(payload__repository__id=repository.pk)
            | Q(payload__repository_id=repository.pk)
            | Q(
                pk__in=RepositoryTask.objects.filter(
                    repository=repository,
                )
                .exclude(remote_task_id=None)
                .values_list("remote_task_id", flat=True)
            )
            | Q(
                correlation_type__in=("repository_create", "storage_repository"),
                correlation_id=str(repository.pk),
            ),
            status__in=("pending", "running"),
        ).exclude(pk=exclude_task_id).exclude(
            status="pending",
            dispatched_at__isnull=True,
            accepted_at__isnull=True,
            last_delivery_at__isnull=True,
            last_progress_at__isnull=True,
            delivery_attempt_count=0,
            result__has_key=REPOSITORY_WRITE_BUDGET_GATE,
            **{f"result__{REPOSITORY_WRITE_BUDGET_GATE}": True},
        )
        # Never infer "not sent" from PENDING alone: old legacy dispatchers
        # could disappear after sending but before recording delivery. Only
        # new, gated tasks with no delivery/progress evidence are safe to skip.
        if old_tasks.exists():
            return False
        # Snapshot only charged executions already confirmed closed before
        # LIST. A late closure can include a PUT in an already-scanned key
        # range, so its charge must survive until the next fenced scan.
        closed_before_scan = list(
            budget.executions.filter(
                state=RepositoryWriteExecution.State.CLOSED,
                accounted_bytes__gt=0,
            ).values_list("pk", flat=True)
        )
        budget.ready = False
        budget.reconcile_token = token
        budget.save(update_fields=["ready", "reconcile_token"])
    try:
        from .kopia_cli import usage_repository_budget

        with usage_repository_budget():
            physical = measure_physical_usage(repository)
        if type(physical) is not int or physical < 0:
            raise _error("NOT_READY", status=503)
        with transaction.atomic():
            current = Repository.objects.select_for_update().get(pk=repository.pk)
            if repository_observation_revision(current) != revision:
                raise _error("NOT_READY", status=503)
            _lock(repository.organization_id)
            _preparing_controller_operation_id(repository)
            budget = RepositoryWriteBudget.objects.get(repository=repository)
            if (
                budget.reconcile_token != token
                or budget.executions.filter(state="open").exists()
            ):
                return False
            budget.executions.filter(
                pk__in=closed_before_scan,
                state=RepositoryWriteExecution.State.CLOSED,
            ).update(accounted_bytes=0)
            budget.baseline_bytes = physical
            budget.epoch += 1
            budget.measured_at = timezone.now()
            budget.ready = True
            budget.reconcile_token = None
            budget.save()
            Repository.objects.filter(pk=repository.pk).update(
                physical_usage_bytes=physical,
            )
        return True
    except Exception:
        # Deliberately leave the barrier closed on measurement failure.
        raise


def prepare(repository: Repository, *, exclude_task_id=None) -> None:
    budget = RepositoryWriteBudget.objects.filter(repository=repository).first()
    if budget is not None and budget.ready:
        return
    if not reconcile(repository, exclude_task_id=exclude_task_id):
        raise _error("RECONCILING")


def prepare_scope(repository: Repository, *, exclude_task_id=None) -> None:
    """Prepare all owned namespaces before an aggregate pool can grant growth."""
    prepare(repository, exclude_task_id=exclude_task_id)
    pool = personal_pool(repository)
    if pool is not None:
        for sibling in Repository.objects.filter(pk__in=pool["repository_ids"]).exclude(
            pk=repository.pk
        ):
            if sibling.status == "removed" and sibling.cleanup_result == "deleted":
                continue
            prepare(sibling)


def open_execution(
    repository: Repository, *, node_task=None
) -> tuple[RepositoryWriteExecution, str]:
    """A one-shot execution identity. Redelivery cannot reopen a closed run."""
    prepare_scope(repository, exclude_task_id=getattr(node_task, "pk", None))
    return open_prepared_execution(repository, node_task=node_task)


def open_prepared_execution(repository, *, node_task=None):
    """No cloud I/O: usable inside the Controller owner-fence transaction."""
    with transaction.atomic():
        _lock(repository.organization_id)
        budget = RepositoryWriteBudget.objects.get(repository=repository)
        if not budget.ready:
            raise _error("RECONCILING")
        first_backup_delivery = node_task is not None and (
            node_task.correlation_type, node_task.kind
        ) in {
            ("protection.backup", "backup.run"),
            ("protection.backup", "backup.snapshot.create"),
            ("protection.backup.policy_prepare", "repository.policy.apply"),
        } and node_task.delivery_attempt_count == 0 and node_task.dispatched_at is None
        pool = personal_pool(repository) if first_backup_delivery else None
        if pool is not None and pool.get("writes_paused"):
            from apps.iam.resource_access import get_resource_owner_id

            owner = get_resource_owner_id(
                organization_id=repository.organization_id, resource_type="repository", resource_id=repository.pk,
            )
            raise AppError(
                code="SUBSCRIPTION.RECOVERY_ONLY", status=403,
                title="New personal backups are paused while the subscription is expired.",
                meta={"scope": "personal_subscription", "quota_type": "max_storage_bytes", "user_id": owner},
            )
        if node_task is not None:
            old = budget.executions.filter(node_task_id=node_task.pk).first()
            if old is not None:
                if old.state != "open":
                    raise _error("EXECUTION_CLOSED", status=403)
                return old, _execution_token(old.pk)
        if not first_backup_delivery:
            pool = personal_pool(repository)
        recovery_maintenance = (node_task.kind == "snapshot.delete" if node_task is not None else (
            _snapshot_cleanup_repository.get() == repository.pk
            or _preparing_controller_operation_id(repository) is not None
        ))
        if pool is not None and pool.get("writes_paused") and not (
            recovery_maintenance and pool.get("recovery_limit_bytes") is not None and not pool.get("checkout_hold")
        ):
            raise _error("EXECUTION_CLOSED", status=403)
        identifier = uuid.uuid4()
        token = _execution_token(identifier)
        execution = RepositoryWriteExecution.objects.create(
            id=identifier,
            budget=budget,
            epoch=budget.epoch,
            node_task_id=getattr(node_task, "pk", None),
            node_id=getattr(node_task, "node_id", None),
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            recovery_maintenance=recovery_maintenance,
        )
        return execution, token


def _execution_token(identifier) -> str:
    return salted_hmac(
        "storage-write-budget-v1", str(identifier), algorithm="sha256"
    ).hexdigest()


@transaction.atomic
def reserve(
    execution_id, *, sequence: int, minimum: int, control_write: bool = False
) -> dict:
    if (
        type(sequence) is not int
        or sequence < 1
        or type(minimum) is not int
        or not 0 < minimum <= MAX_REQUEST_BYTES
        or type(control_write) is not bool
    ):
        raise _error("INVALID_REQUEST", status=400)
    execution = RepositoryWriteExecution.objects.select_related(
        "budget__repository"
    ).get(pk=execution_id)
    repository = execution.budget.repository
    _lock(repository.organization_id)
    execution.refresh_from_db()
    repository = Repository.objects.get(pk=repository.pk)
    budget = RepositoryWriteBudget.objects.get(pk=execution.budget_id)
    if execution.state != "open" or execution.epoch != budget.epoch:
        raise _error("EXECUTION_CLOSED", status=403)
    if not budget.ready:
        raise _error("RECONCILING")
    if sequence == execution.request_sequence:
        if (
            minimum != execution.last_minimum_bytes
            or control_write != execution.last_control_write
        ):
            raise _error("INVALID_REQUEST", status=400)
        return {"sequence": sequence, "granted_bytes": execution.last_granted_bytes}
    if sequence != execution.request_sequence + 1:
        raise _error("INVALID_REQUEST", status=400)
    if repository.status not in {Repository.Status.CREATED, Repository.Status.CREATING}:
        raise _error("EXECUTION_CLOSED", status=403)
    from .repository_usage import capacity_bytes_from_config

    cap = capacity_bytes_from_config(repository.config)
    pool = personal_pool(repository)
    available = MAX_REQUEST_BYTES
    finalizing = False
    pool_limit = pool.get("limit_bytes") if pool is not None else None
    if pool is not None and pool.get("writes_paused"):
        paid_end = pool.get("recovery_paid_end")
        recovery_limit = pool.get("recovery_limit_bytes")
        if pool.get("checkout_hold") or paid_end is None or recovery_limit is None:
            raise _error("EXECUTION_CLOSED", status=403)
        pool_limit = recovery_limit
        if execution.recovery_maintenance:
            pool_limit += BATCH_BYTES
            if cap:
                cap += BATCH_BYTES
        elif control_write and execution.node_task_id and execution.created_at < paid_end:
            finalizing = True
            available = FINALIZATION_BYTES - execution.recovery_finalization_bytes
        else:
            raise _error("EXECUTION_CLOSED", status=403)
    headroom = 0 if control_write else FINALIZATION_BYTES
    repository_shortfall = 0
    owner_shortfall = 0
    limit_scope = None
    if cap:
        repository_available = cap - _exposure(budget) - headroom
        repository_shortfall = max(0, minimum - repository_available)
        if repository_shortfall:
            limit_scope = "repository"
        available = min(available, repository_available)
    if pool is not None:
        owner_available = pool_limit - _pool_exposure(pool) - headroom
        owner_shortfall = max(0, minimum - owner_available)
        if owner_shortfall:
            limit_scope = "repository_and_owner" if limit_scope else "repository_owner"
        available = min(available, owner_available)
    if available < minimum:
        scopes = pool["repository_ids"] if owner_shortfall else [repository.pk]
        competing = RepositoryWriteExecution.objects.filter(
            budget__repository_id__in=scopes,
            accounted_bytes__gt=0,
            state__in=(RepositoryWriteExecution.State.OPEN, RepositoryWriteExecution.State.UNCERTAIN),
        ).exclude(pk=execution.pk).exclude(
            budget__repository__status=Repository.Status.REMOVED,
            budget__repository__cleanup_result=Repository.CleanupResult.DELETED,
        )
        held = {row["state"]: row for row in competing.values("state").annotate(
            owner=Sum("accounted_bytes"),
            repository=Sum("accounted_bytes", filter=Q(budget_id=budget.pk)),
        )}
        waiting = held.get(RepositoryWriteExecution.State.OPEN, {})
        uncertain = held.get(RepositoryWriteExecution.State.UNCERTAIN, {})
        open_repository = waiting.get("repository") or 0
        open_owner = waiting.get("owner") or 0
        pending = bool(limit_scope) and repository_shortfall <= open_repository and owner_shortfall <= open_owner
        if not pending and limit_scope and (
            repository_shortfall <= open_repository + (uncertain.get("repository") or 0)
            and owner_shortfall <= open_owner + (uncertain.get("owner") or 0)
        ):
            raise _error("UNSETTLED")
        raise _error(
            "RESERVED" if pending else "EXCEEDED", status=409 if pending else 403,
            limit_scope=None if pending else limit_scope,
        )
    batch = 64 * 1024 if control_write else BATCH_BYTES
    amount = min(available, max(batch, minimum))
    execution.authorized_bytes += amount
    execution.accounted_bytes += amount
    if finalizing:
        execution.recovery_finalization_bytes += amount
    execution.request_sequence = sequence
    execution.last_minimum_bytes = minimum
    execution.last_control_write = control_write
    execution.last_granted_bytes = amount
    execution.save()
    return {"sequence": sequence, "granted_bytes": amount}


@transaction.atomic
def settle(execution_id, *, consumed: int, uncertain: bool) -> None:
    execution = RepositoryWriteExecution.objects.select_related(
        "budget__repository"
    ).get(pk=execution_id)
    _lock(execution.budget.repository.organization_id)
    execution.refresh_from_db()
    if (
        type(consumed) is not int
        or not 0 <= consumed <= execution.authorized_bytes
        or type(uncertain) is not bool
    ):
        raise _error("INVALID_REQUEST", status=400)
    state = "uncertain" if uncertain else "closed"
    if execution.state != "open":
        if execution.consumed_bytes == consumed and execution.state == state:
            return
        # A late positive closure receipt can settle an execution quarantined
        # by reconciliation. A prior final settlement cannot be rewritten.
        if execution.state != "uncertain" or execution.consumed_bytes is not None:
            raise _error("EXECUTION_CLOSED", status=409)
    execution.consumed_bytes = consumed
    execution.accounted_bytes = consumed
    execution.state = state
    execution.closed_at = timezone.now()
    execution.save()


def settle_task_receipt(task, result: dict) -> None:
    """Authenticated task-result retransmission is the settlement fallback."""
    receipt = result.get("repository_write_budget")
    if not isinstance(receipt, dict):
        return
    execution = RepositoryWriteExecution.objects.filter(
        node_task_id=task.pk,
        node_id=task.node_id,
    ).first()
    if execution is None or execution.runner_id is None:
        return
    if receipt.get("runner_id") != str(execution.runner_id):
        raise _error("EXECUTION_CLOSED", status=403)
    settle(
        execution.pk,
        consumed=receipt.get("consumed_bytes"),
        uncertain=receipt.get("uncertain"),
    )


@transaction.atomic
def assert_transferable(repository_id: int) -> None:
    repository = Repository.objects.get(pk=repository_id)
    _lock(repository.organization_id)
    if (
        _active_executions(repository_id).exists()
        or RepositoryWriteExecution.objects.filter(
            budget__repository_id=repository_id,
            accounted_bytes__gt=0,
        ).exists()
    ):
        raise _error("UNSETTLED")


@transaction.atomic
def assert_no_active_writers(repository: Repository) -> None:
    _lock(repository.organization_id)
    executions = RepositoryWriteExecution.objects.filter(budget__repository=repository)
    if (
        _active_executions(repository.pk).exists()
        or executions.filter(
            state="uncertain",
            accounted_bytes__gt=0,
        ).exists()
    ):
        raise _error("UNSETTLED")


def _active_executions(repository_id):
    from apps.node.models import NodeTask

    terminal_tasks = NodeTask.objects.exclude(
        status__in=("pending", "running"),
    ).values_list("pk", flat=True)
    return RepositoryWriteExecution.objects.filter(
        budget__repository_id=repository_id,
        state="open",
    ).exclude(node_task_id__in=terminal_tasks, authorized_bytes=0)


@transaction.atomic
def discard_unwritten_budget(repository: Repository) -> bool:
    """A rejected create can drop bookkeeping only if no bytes were granted."""
    _lock(repository.organization_id)
    budgets = RepositoryWriteBudget.objects.filter(repository=repository)
    executions = RepositoryWriteExecution.objects.filter(budget__in=budgets)
    if executions.filter(authorized_bytes__gt=0).exists():
        return False
    executions.delete()
    budgets.delete()
    return True


@transaction.atomic
def release_deleted_budget(repository: Repository) -> None:
    """Only positively verified physical deletion releases retained exposure."""
    if repository.status != "removed" or repository.cleanup_result != "deleted":
        raise _error("UNSETTLED")
    _lock(repository.organization_id)
    budgets = RepositoryWriteBudget.objects.filter(repository=repository)
    RepositoryWriteExecution.objects.filter(budget__in=budgets).delete()
    budgets.delete()


@transaction.atomic
def confirm_no_pending_writes(repository: Repository, execution_ids: list) -> None:
    """Privileged recovery only, after independent storage termination proof.

    This is intentionally not exposed by a browser/node endpoint or a TTL.
    Confirmation does not refund bytes: a new fenced physical LIST must still
    succeed before the conservative exposure can be removed.
    """
    from apps.node.models import NodeTask

    identifiers = {uuid.UUID(str(value)) for value in execution_ids}
    if not identifiers:
        raise _error("INVALID_REQUEST", status=400)
    _lock(repository.organization_id)
    executions = list(
        RepositoryWriteExecution.objects.filter(
            pk__in=identifiers,
            budget__repository=repository,
            state__in=("uncertain", "closed"),
        )
    )
    if len(executions) != len(identifiers):
        raise _error("UNSETTLED")
    for execution in executions:
        if execution.node_task_id is not None:
            if NodeTask.objects.filter(
                pk=execution.node_task_id,
                status__in=("pending", "running"),
            ).exists():
                raise _error("UNSETTLED")
        else:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_try_advisory_xact_lock(%s)",
                    [controller_lock_id(execution.pk)],
                )
                if not cursor.fetchone()[0]:
                    raise _error("UNSETTLED")
    # A previous confirmation may have committed before its physical scan
    # failed. Recheck safety above, but do not rewrite an existing closure or
    # restore a charge already incorporated into a successful baseline.
    newly_confirmed = [
        execution.pk for execution in executions if execution.state == "uncertain"
    ]
    RepositoryWriteExecution.objects.filter(pk__in=newly_confirmed).update(
        state="closed",
        closed_at=timezone.now(),
    )
    if newly_confirmed:
        logger.warning(
            "Operator confirmed no pending storage writes repository_id=%s executions=%s",
            repository.pk,
            sorted(str(value) for value in newly_confirmed),
        )


def attach_delivery_budget(task, payload: dict) -> dict:
    """Attach only server-derived execution authority to repository commands."""
    raw = payload.get("repository")
    if not isinstance(raw, dict) or not raw.get("id"):
        return payload
    repository = Repository.objects.filter(
        pk=raw.get("id"),
        organization_id=task.requesting_organization_id or task.organization_id,
    ).first()
    if repository is None or repository.repo_type != "s3":
        return payload
    read_only = task.kind in READ_TASKS and read_guard_required(repository)
    if not read_only and not required(repository):
        return payload
    from apps.node.services.capabilities import node_supports_capability
    from apps.node.models import Node
    from .repository_provider import RepositoryAgentUpgradeRequired

    if not node_supports_capability(
        Node.objects.only("metadata").get(pk=task.node_id), CAPABILITY
    ):
        raise RepositoryAgentUpgradeRequired(
            "The execution Agent must be upgraded to support repository storage quotas. "
            "Upgrade it from Source Hosts, then retry the operation.",
        )
    if task.kind == "repository.server.start":
        raise _error("UNSUPPORTED", status=409)
    if read_only:
        result = dict(payload)
        result["write_budget"] = {"read_only": True}
        return result
    execution, token = open_execution(repository, node_task=task)
    result = dict(payload)
    result["write_budget"] = {
        "path": f"/api/v1/storage/write-budgets/{execution.pk}/",
        "token": token,
    }
    return result
