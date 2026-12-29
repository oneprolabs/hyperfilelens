from __future__ import annotations

import logging
import os
import re
import shutil
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Iterable

from django.apps import apps
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.constants import AuditAction, AuditResult, AuditResourceType
from apps.audit.services.interface import write_audit_log
from apps.iam.models import Organization
from apps.node.models import Node, NodeTask
from apps.node.services.interface import cancel_agent_task
from apps.node.services.capabilities import node_capabilities
from apps.node.services.internal.agent_release import parse_semver
from apps.storage.repositories.models import (
    Credential,
    Repository,
    RepositoryExecutionTarget,
    RepositoryLocationClaim,
    RepositoryTask,
    RepositoryUsageShard,
)
from apps.storage.services.internal.repository_errors import (
    ManagedInitializationPending, RepositoryCleanupAuthorizationLost,
)
from apps.storage.services.internal.repository_retained_cleanup import (
    can_retain_unverified_data,
    retains_unverified_data,
)
from apps.storage.services.internal.repository_access import repository_payload_for_node
from apps.storage.services.internal.proxy_fs_repository import (
    proxy_fs_uses_managed_subdir,
)
from apps.storage.services.internal.repository_agent_operation import (
    RepositoryAgentOperationError,
    RepositoryAgentOperationResult,
    RepositoryAgentOperationStateUnknown,
    resolve_existing_repository_agent_operation,
    resolve_or_dispatch_repository_agent_operation,
)
from apps.storage.services.internal.repository_secrets import (
    resolve_repository_secrets,
    sanitize_repository_config,
    scrub_secrets,
    secret_values_for_scrub,
)
from apps.storage.services.internal.repository_endpoints import (
    repository_control_endpoint,
    repository_data_endpoint,
)
from apps.storage.services.internal.repository_execution_lock import (
    repository_execution_lock,
)
from apps.storage.services.internal.repository_location import (
    ACTIVE_CLAIM_STATES,
    mark_repository_location_residual,
    release_repository_location,
    repository_has_owned_location,
)
from apps.storage.services.internal.repository_initializer import (
    RepositoryInitializationError,
    check_s3_repository,
)
from apps.storage.services.internal.repository_health import (
    repository_health_lock_key,
)
from apps.storage.services.internal.repository_ownership import (
    RepositoryOwnershipMarkerMissingError,
    ownership_payload_for_node,
    s3_repository_ownership_marker,
    verify_s3_repository_deletion_ownership,
)
from apps.storage.services.internal.repository_task_naming import (
    repository_operation_display_name,
)
from apps.storage.services.internal.s3_client import (
    S3ClientError,
    delete_s3_bucket_if_empty,
    delete_s3_prefix,
)
from apps.storage.services.internal.s3_url_style import normalize_s3_url_style
from apps.task.models import Task, TaskEvent, TaskResource, TaskStep
from apps.task.services.interface import (
    append_task_event,
    complete_task,
    create_task,
    start_task,
)
from apps.task.services.recovery import (
    CONTROL_PLANE_RESTART_INTERRUPTED,
    MAX_AUTOMATIC_REPLACEMENTS,
    RecoveryDecision,
    RecoveryPlan,
    record_recovery_decision,
)


logger = logging.getLogger(__name__)


ACTIVE_TASK_STATUSES = (Task.Status.PENDING, Task.Status.RUNNING)
_AUTOMATIC_HEALTH_PROBE_CANCEL_RETRY_SECONDS = 30
CLEANUP_STEPS = (
    "check_cleanup_dependencies",
    "waiting_for_system_probe",
    "verify_cleanup_owner",
    "prepare_cleanup_target",
    "delete_physical_repository",
    "cleanup_owner_local_state",
    "verify_cleanup_result",
    "finalize_cleanup_metadata",
)
_S3_CLEANUP_OWNER_VERIFIED_KEY = "s3_cleanup_owner_verified"
_S3_CLEANUP_AGENT_ATTEMPTED_KEY = "s3_cleanup_agent_attempted"
_S3_CLEANUP_AGENT_NODE_ID_KEY = "s3_cleanup_agent_node_id"
_AGENT_CLEANUP_OWNER_VERIFIED_KEY = "agent_cleanup_owner_verified"
_MIN_SAFE_REPOSITORY_CLEANUP_AGENT_VERSION = (0, 2, 2)
_RELEASE_VERSION_PATTERN = re.compile(r"[vV]?\d+\.\d+\.\d+\Z")


class RepositoryCleanupBlocked(ValidationError):
    def __init__(self, preflight: dict[str, Any]):
        super().__init__("Repository cleanup is blocked.")
        self.preflight = preflight


def _can_attempt_nas_cleanup_with_incomplete_capabilities(
    *, repository: Repository, node: Node
) -> bool:
    """Trust only known-safe, online Proxy builds when inventory is incomplete.

    Agent 0.2.2 introduced the physical ownership check. The Agent's actual
    cleanup attestation remains authoritative; the fallback only replaces an
    incomplete control-plane capability snapshot for a known-safe build.
    """
    if (
        repository.repo_type != Repository.Type.NAS
        or repository.bind_node_type != Repository.BindNodeType.PROXY
        or repository.bind_node_id != node.id
        or node.role != Node.Role.PROXY
        or node.status != Node.Status.ACTIVE
    ):
        return False
    if node.availability != Node.Availability.ONLINE:
        return False
    metadata = node.metadata if isinstance(node.metadata, dict) else {}
    inventory = metadata.get("inventory")
    inventory = inventory if isinstance(inventory, dict) else {}
    session_id = str(metadata.get("inventory_session_id") or "").strip()
    capability_session_id = str(
        metadata.get("inventory_capabilities_session_id") or ""
    ).strip()
    if session_id and capability_session_id == session_id:
        # A complete inventory from the current session is authoritative. Do
        # not infer support from the Agent version when that session explicitly
        # reported an incomplete capability set.
        return False
    version_text = str(node.version or inventory.get("agent_version") or "").strip()
    if not _RELEASE_VERSION_PATTERN.fullmatch(version_text):
        return False
    version = parse_semver(version_text)
    return version is not None and version >= _MIN_SAFE_REPOSITORY_CLEANUP_AGENT_VERSION


def _require_nas_cleanup_compatibility_result(result: dict[str, Any]) -> None:
    """Do not turn an incomplete legacy Agent reply into a successful delete."""
    if result.get("physical_cleanup") == "skipped_unmounted":
        # Existing NAS policy explicitly retains data when the share is not mounted.
        return
    if result.get("cleanup_complete") is not True or (
        result.get("local_state_cleanup") != "completed"
        or result.get("mount_status") != "unmounted"
    ):
        raise ValidationError(
            "Proxy did not confirm complete NAS repository cleanup."
        )
    if result.get("physical_cleanup") == "deleted":
        if result.get("ownership_verified") is True:
            return
    elif (
        result.get("physical_cleanup") == "already_absent"
        and result.get("repository_existed") is False
    ):
        return
    raise ValidationError(
        "Proxy did not verify physical repository ownership and deletion."
    )


def _is_automatic_repository_health_probe(
    *, node_task: NodeTask, repository: Repository
) -> bool:
    """Return whether a NodeTask is the system probe we may coordinate.

    A task named ``repo.status`` is not sufficient evidence: users and older
    versions can create the same command for a real repository operation.  All
    persisted identity fields must agree before cleanup is allowed to cancel
    it automatically.
    """
    payload = node_task.payload if isinstance(node_task.payload, dict) else {}
    return bool(
        node_task.kind == "repo.status"
        and node_task.correlation_type == "storage.repository_health"
        and str(node_task.correlation_id or "") == str(repository.id)
        and payload.get("automatic_health_probe") is True
        and str(payload.get("repository_id") or "") == str(repository.id)
    )


def _active_automatic_repository_health_probes(
    *, repository: Repository
) -> list[NodeTask]:
    """List only active, explicitly identified automatic health probes."""
    candidates = (
        NodeTask.objects.filter(
            organization_id=repository.organization_id,
            status__in=[NodeTask.Status.PENDING, NodeTask.Status.RUNNING],
            kind="repo.status",
            correlation_type="storage.repository_health",
            correlation_id=str(repository.id),
        )
        .select_related("node")
        .order_by("created_at", "id")
    )
    return [
        task
        for task in candidates
        if _is_automatic_repository_health_probe(
            node_task=task,
            repository=repository,
        )
    ]


def _controller_repository_health_probe_active(
    *, repository: Repository
) -> bool:
    """Return whether the synchronous Controller health probe still holds."""
    try:
        return cache.get(repository_health_lock_key(repository.id)) is not None
    except Exception:
        # Redis availability is not evidence that the probe stopped. Keep the
        # cleanup fail-closed and let the durable retry proceed after recovery.
        logger.exception(
            "failed to read repository health lock repository_id=%s",
            repository.id,
        )
        return True


def repository_active_task_blockers(
    *,
    repository: Repository,
    ignored_task_ids: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """Return read-only blockers from active tasks using a repository."""
    ignored = {int(task_id) for task_id in ignored_task_ids if task_id}
    blockers: list[dict[str, Any]] = []
    active_tasks = _active_repository_tasks(repository=repository).exclude(
        id__in=ignored
    )
    for task in active_tasks.order_by("-created_at", "-id")[:50]:
        blockers.append(
            {
                "code": "active_task",
                "detail": f'{task.task_type} task "{task.display_name}" is still active.',
                "task_id": task.id,
                "task_uuid": str(task.task_uuid),
                "task_type": task.task_type,
            }
        )
    remaining = max(0, 50 - len(blockers))
    if remaining:
        automatic_probe_filter = (
            Q(
                kind="repo.status",
                correlation_type="storage.repository_health",
                correlation_id=str(repository.id),
                payload__automatic_health_probe=True,
            )
            & (
                Q(payload__repository_id=repository.id)
                | Q(payload__repository_id=str(repository.id))
            )
        )
        active_node_tasks = (
            NodeTask.objects.filter(
                organization_id=repository.organization_id,
                status__in=[NodeTask.Status.PENDING, NodeTask.Status.RUNNING],
            )
            .filter(
                # Agent tasks created through ``run_agent_task_async`` persist
                # the redelivery-safe identity as a top-level
                # ``repository_id``. Older/direct callers may persist the
                # delivery shape under ``repository.id``. Recognize both so
                # an active Agent operation can never be missed by cleanup
                # preflight.
                Q(payload__repository_id=repository.id)
                | Q(payload__repository_id=str(repository.id))
                | Q(payload__repository__id=repository.id)
                | Q(payload__repository__id=str(repository.id))
            )
            .exclude(automatic_probe_filter)
            .select_related("node")
            .order_by("-created_at", "-id")[:remaining]
        )
        for node_task in active_node_tasks:
            if _is_automatic_repository_health_probe(
                node_task=node_task,
                repository=repository,
            ):
                # System health probes are coordinated by the cleanup task;
                # all user/data operations remain hard blockers below.
                continue
            blockers.append(
                {
                    "code": "active_repository_node_task",
                    "detail": (
                        f'Agent operation "{node_task.kind}" is still active for '
                        "this repository."
                    ),
                    "node_task_id": str(node_task.id),
                    "node_task_kind": node_task.kind,
                    "node_id": node_task.node_id,
                    "node_name": node_task.node.name,
                    "node_address": str(
                        node_task.node.ip_address
                        or node_task.node.connection_ip_address
                        or ""
                    ),
                }
            )
            if len(blockers) >= 50:
                break
    return blockers


def repository_cleanup_preflight(
    *,
    repository: Repository,
    force: bool = False,
    allow_associations: bool = False,
    ignored_task_ids: Iterable[int] = (),
    retain_unverified_data: bool = False,
    materialize_targets: bool = True,
) -> dict[str, Any]:
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    ignored = {int(task_id) for task_id in ignored_task_ids if task_id}
    backup_config_model = apps.get_model("protection", "BackupConfig")
    snapshot_model = apps.get_model("protection", "BackupSourceSnapshot")
    restore_plan_model = apps.get_model("restore", "RestorePlan")
    restore_record_model = apps.get_model("restore", "RestoreRecord")

    associated_configs = backup_config_model.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    )
    associated_config_ids = associated_configs.values_list("id", flat=True)
    associated_source_count = associated_configs.count()
    snapshot_count = snapshot_model.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    ).count()
    restore_plan_count = restore_plan_model.objects.filter(
        organization_id=repository.organization_id,
        backup_config_id__in=associated_config_ids,
    ).count()
    restore_record_count = (
        restore_record_model.objects.filter(
            Q(backup_config_id__in=associated_config_ids)
            | Q(items__repository_id=repository.id),
            organization_id=repository.organization_id,
        )
        .distinct()
        .count()
    )
    if not allow_associations and associated_source_count:
        blockers.append(
            {
                "code": "associated_sources",
                "detail": f"Repository has {associated_source_count} associated backup source(s).",
                "count": associated_source_count,
            }
        )
    if not allow_associations and snapshot_count:
        blockers.append(
            {
                "code": "associated_snapshots",
                "detail": f"Repository has {snapshot_count} snapshot record(s).",
                "count": snapshot_count,
            }
        )
    if not allow_associations and restore_plan_count:
        blockers.append(
            {
                "code": "associated_restore_plans",
                "detail": f"Repository has {restore_plan_count} restore plan(s).",
                "count": restore_plan_count,
            }
        )
    if not allow_associations and restore_record_count:
        warnings.append(
            {
                "code": "associated_restore_records",
                "detail": (
                    f"Repository has {restore_record_count} historical restore record(s). "
                    "The history is retained for audit and does not block deletion."
                ),
                "count": restore_record_count,
            }
        )

    # A removed repository is only eligible for control-plane residue cleanup.
    # Serialize target projection/materialization with deletion and read current state:
    # another request may still hold a pre-deletion Repository instance.
    with transaction.atomic():
        repository = Repository.objects.select_for_update().get(
            pk=repository.pk,
            organization_id=repository.organization_id,
        )
        targets = (
            list(repository.execution_targets.all())
            if _repository_was_removed(repository)
            else _ensure_cleanup_targets(repository, persist=materialize_targets)
        )
    initializing_claims = repository.location_claims.filter(
        state=RepositoryLocationClaim.State.INITIALIZING,
    )
    residual_claims = repository.location_claims.filter(
        state=RepositoryLocationClaim.State.RESIDUAL,
    )
    historical_direct_claims = repository.location_claims.none()
    if repository.repo_type == Repository.Type.NAS and repository.bind_node_id:
        historical_direct_claims = repository.location_claims.filter(
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
            state__in=ACTIVE_CLAIM_STATES,
        )
        residual_claims = residual_claims.exclude(
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
        )
    initializing_claim_count = initializing_claims.count()
    if initializing_claim_count and not allow_associations:
        blockers.append(
            {
                "code": "repository_initialization_in_progress",
                "detail": (
                    f"Repository data setup is still in progress for {initializing_claim_count} "
                    "backup source connection(s). Wait for setup to finish or retry it "
                    "before deleting the repository."
                ),
                "count": initializing_claim_count,
            }
        )
    residual_claim_count = residual_claims.count()
    if residual_claim_count and not allow_associations:
        item = {
            "code": "repository_ownership_unverified",
            "detail": (
                "HyperFileLens cannot verify ownership of repository data left by "
                f"{residual_claim_count} backup source connection(s). The data will not "
                "be deleted and must be reviewed manually."
            ),
            "count": residual_claim_count,
        }
        if force:
            warnings.append(item)
        else:
            blockers.append(item)
    if (
        _repository_was_removed(repository)
        and _has_residual_locations(repository)
        and not force
        and not allow_associations
    ):
        blockers.append(
            {
                "code": "removed_repository_requires_force",
                "detail": (
                    "An earlier deletion left a residual storage location. "
                    "Use Force Delete to finish removing the repository registration. "
                    "Physical data may still require manual cleanup."
                ),
            }
        )
    historical_direct_count = historical_direct_claims.count()
    if historical_direct_count and not allow_associations:
        item = {
            "code": "historical_direct_nas_locations",
            "detail": (
                f"This NAS repository still has data from {historical_direct_count} "
                "previous direct backup source connection(s). The data will not be "
                "deleted and must be reviewed manually."
            ),
            "count": historical_direct_count,
        }
        if force:
            warnings.append(item)
        else:
            blockers.append(item)
    if (
        not allow_associations
        and repository.repo_type == Repository.Type.NAS
        and repository.bind_node_id is None
    ):
        active_targets = [target for target in targets if target.is_active]
        if active_targets:
            warnings.append(
                {
                    "code": "physical_targets_to_cleanup",
                    "detail": (
                        f"Direct NAS repository still has {len(active_targets)} physical target(s) "
                        "that will be cleaned before repository removal."
                    ),
                    "count": len(active_targets),
                }
            )

    if (
        repository.repo_type == Repository.Type.PROXY_FS
        and not proxy_fs_uses_managed_subdir(repository)
    ):
        config = repository.config if isinstance(repository.config, dict) else {}
        warnings.append(
            {
                "code": "legacy_local_disk_preserved",
                "detail": (
                    "This Local Disk predates managed repository directories. "
                    f'Its physical data at "{str(config.get("proxy_node_dir") or "").strip()}" '
                    "will be preserved when the repository registration is removed."
                ),
            }
        )

    blockers.extend(
        repository_active_task_blockers(
            repository=repository,
            ignored_task_ids=ignored,
        )
    )

    automatic_probes = _active_automatic_repository_health_probes(
        repository=repository
    )
    controller_probe_active = _controller_repository_health_probe_active(
        repository=repository
    )
    controller_probe_only = controller_probe_active and not automatic_probes
    if automatic_probes or controller_probe_only:
        warnings.append(
            {
                "code": "automatic_repository_health_probe",
                "detail": (
                    f"{len(automatic_probes) + int(controller_probe_only)} "
                    "background repository health check(s) "
                    "will be stopped before physical cleanup."
                ),
                "count": len(automatic_probes) + int(controller_probe_only),
                "node_task_ids": [str(item.id) for item in automatic_probes],
                "tasks": [
                    {
                        "node_task_id": str(item.id),
                        "node_id": item.node_id,
                        "node_name": item.node.name,
                        "node_address": str(
                            item.node.ip_address
                            or item.node.connection_ip_address
                            or ""
                        ),
                        "status": item.status,
                    }
                    for item in automatic_probes
                ],
                "controller_probe_active": controller_probe_active,
            }
        )

    active_cleanup = (
        _logical_cleanup_tasks(repository)
        .filter(
            task__status__in=ACTIVE_TASK_STATUSES,
        )
        .select_related("task", "execution_target", "triggered_by_task")
        .first()
    )
    retention_candidate = (
        bool(residual_claim_count) and not force and not allow_associations
        and can_retain_unverified_data(repository)
    )
    retention_allowed = bool(
        retention_candidate
        and blockers
        and all(item["code"] == "repository_ownership_unverified" for item in blockers)
    )
    if retain_unverified_data:
        if not retention_candidate:
            blockers.append({
                "code": "unverified_data_retention_unavailable",
                "detail": "Only failed Managed Repository initialization with unverified residual data can use this deletion mode.",
            })
        else:
            blockers = [
                item for item in blockers
                if item["code"] != "repository_ownership_unverified"
            ]
            warnings.append({
                "code": "unverified_repository_data_retained",
                "detail": "The repository registration will be deleted. Unverified cloud data will be retained for manual review.",
            })
    return {
        "allowed": not blockers,
        "force": force,
        "repository_id": repository.id,
        "repository_status": repository.status,
        "can_retain_unverified_data": retention_allowed,
        "retain_unverified_data": retain_unverified_data,
        "associated_source_count": associated_source_count,
        "active_snapshot_count": snapshot_count,
        "snapshot_count": snapshot_count,
        "restore_plan_count": restore_plan_count,
        "restore_record_count": restore_record_count,
        "blockers": blockers,
        "warnings": warnings,
        "targets": _cleanup_target_payloads(repository=repository, targets=targets),
        "active_cleanup_task": (
            repository_cleanup_task_payload(active_cleanup) if active_cleanup else None
        ),
    }


def create_repository_cleanup_task(
    *,
    repository: Repository,
    requested_by=None,
    force: bool = False,
    dispatch: bool = True,
    retain_unverified_data: bool = False,
) -> RepositoryTask:
    if force and retain_unverified_data:
        raise ValidationError("Retaining unverified data cannot be combined with Force Delete.")
    existing = (
        _logical_cleanup_tasks(repository)
        .filter(
            task__status__in=ACTIVE_TASK_STATUSES,
        )
        .select_related("task", "execution_target", "triggered_by_task")
        .first()
    )
    if existing is not None:
        if existing.force == force and retains_unverified_data(existing.task) == retain_unverified_data:
            return existing
        raise ValidationError(
            {
                "detail": "Repository already has an active cleanup task in a different mode."
            }
        )
    if (
        repository.status == Repository.Status.REMOVED
        and not _has_residual_locations(repository)
    ):
        latest = (
            _logical_cleanup_tasks(repository)
            .filter(
                task__status=Task.Status.SUCCESS,
            )
            .select_related("task", "execution_target", "triggered_by_task")
            .first()
        )
        if latest is not None:
            return latest

    preflight = repository_cleanup_preflight(
        repository=repository, force=force, retain_unverified_data=retain_unverified_data,
    )
    if not preflight["allowed"]:
        raise RepositoryCleanupBlocked(preflight)

    with transaction.atomic():
        locked = Repository.objects.select_for_update().get(
            pk=repository.id,
            organization_id=repository.organization_id,
        )
        active = (
            _logical_cleanup_tasks(locked)
            .filter(
                task__status__in=ACTIVE_TASK_STATUSES,
            )
            .select_related("task", "execution_target", "triggered_by_task")
            .first()
        )
        if active is not None:
            if active.force == force and retains_unverified_data(active.task) == retain_unverified_data:
                return active
            raise ValidationError(
                {
                    "detail": "Repository already has an active cleanup task in a different mode."
                }
            )
        residual_cleanup = (
            _repository_was_removed(locked)
            and _has_residual_locations(locked)
        )
        if locked.status == Repository.Status.REMOVED and not residual_cleanup:
            latest = (
                _logical_cleanup_tasks(locked)
                .filter(
                    task__status=Task.Status.SUCCESS,
                )
                .select_related("task", "execution_target", "triggered_by_task")
                .first()
            )
            if latest is not None:
                return latest
        if not (residual_cleanup and force) and locked.status not in {
            Repository.Status.CREATED,
            Repository.Status.REMOVE_FAILED,
            Repository.Status.CREATE_FAILED,
            Repository.Status.CREATING,
        }:
            raise ValidationError(
                {
                    "detail": f"Repository in status {locked.status} cannot be cleaned up."
                }
            )
        second_preflight = repository_cleanup_preflight(
            repository=locked, force=force, retain_unverified_data=retain_unverified_data,
        )
        if not second_preflight["allowed"]:
            raise RepositoryCleanupBlocked(second_preflight)

        targets = [] if residual_cleanup else _ensure_cleanup_targets(locked)
        target: RepositoryExecutionTarget | None
        if residual_cleanup or (
            locked.repo_type == Repository.Type.NAS and locked.bind_node_id is None
        ):
            target = None
        else:
            target = targets[0] if targets else None
            if target is None:
                raise ValidationError(
                    {"detail": "Repository physical cleanup target was not found."}
                )

        from .repository_write_budget import assert_no_active_writers

        assert_no_active_writers(locked)
        locked.status = Repository.Status.REMOVING
        update_fields = ["status", "updated_at"]
        if residual_cleanup and locked.removed_at is None:
            # Older tombstones may lack this timestamp. Persist the removal
            # fence so a failed/retried local recovery never accesses storage.
            locked.removed_at = timezone.now()
            update_fields.append("removed_at")
        locked.save(update_fields=update_fields)
        repository_task = _create_cleanup_task(
            repository=locked,
            operation_type=RepositoryTask.OperationType.CLEANUP_REPOSITORY,
            target=target,
            requested_by=requested_by,
            force=force,
            triggered_by_task=None,
            release_residual_only=residual_cleanup,
            retain_unverified_data=retain_unverified_data,
        )
        _inherit_cleanup_owner_verification(repository_task)
        _write_cleanup_audit(
            repository_task=repository_task,
            user=requested_by,
            result=AuditResult.SUCCESS,
            details="Repository lifecycle cleanup accepted",
        )
        if dispatch:
            transaction.on_commit(lambda: _dispatch_cleanup_task(repository_task.id))
        return repository_task


def create_direct_nas_target_cleanup_task(
    *,
    repository: Repository,
    target_id: int,
    triggered_by_task: Task,
    requested_by=None,
    force: bool = False,
    dispatch: bool = False,
) -> RepositoryTask:
    if triggered_by_task.task_type not in {
        Task.Type.SOURCE_UNREGISTER,
        Task.Type.REPOSITORY_OPERATION,
    }:
        raise ValidationError(
            {
                "triggered_by_task": (
                    "Direct NAS physical cleanup must be triggered by source deregistration "
                    "or repository cleanup."
                )
            }
        )
    ignored_task_ids = [
        triggered_by_task.id,
        *_active_target_cleanup_task_ids(
            repository,
            triggered_by_task=triggered_by_task,
        ),
    ]
    preflight = repository_cleanup_preflight(
        repository=repository,
        allow_associations=True,
        ignored_task_ids=ignored_task_ids,
    )
    if not preflight["allowed"]:
        raise RepositoryCleanupBlocked(preflight)

    parent_payload = (
        triggered_by_task.request_payload
        if isinstance(triggered_by_task.request_payload, dict)
        else {}
    )
    recovery_claim_ids = {
        int(value)
        for value in parent_payload.get("residual_recovery_claim_ids", [])
        if str(value).isdigit()
    }
    recovery_parent = (
        triggered_by_task.task_type == Task.Type.REPOSITORY_OPERATION
        and parent_payload.get("operation_type")
        == RepositoryTask.OperationType.REPAIR_BIND
        and bool(recovery_claim_ids)
    )

    with transaction.atomic():
        locked = Repository.objects.select_for_update().get(
            pk=repository.id,
            organization_id=repository.organization_id,
        )
        if locked.repo_type != Repository.Type.NAS or locked.bind_node_id is not None:
            raise ValidationError(
                {
                    "detail": "Physical target cleanup is only supported for Direct NAS repositories."
                }
            )
        allowed_statuses = {Repository.Status.CREATED}
        if triggered_by_task.task_type == Task.Type.REPOSITORY_OPERATION:
            allowed_statuses.add(Repository.Status.REMOVING)
        if recovery_parent:
            allowed_statuses.add(Repository.Status.CREATING)
        if locked.status not in allowed_statuses:
            raise ValidationError(
                {
                    "detail": "Direct NAS physical cleanup requires an active logical repository."
                }
            )
        target = (
            RepositoryExecutionTarget.objects.select_for_update()
            .filter(
                pk=target_id,
                repository=locked,
                organization_id=locked.organization_id,
            )
            .first()
        )
        if target is None:
            raise ValidationError(
                {"detail": "Direct NAS physical cleanup target was not found."}
            )
        if recovery_parent:
            matching_claim = RepositoryLocationClaim.objects.filter(
                id__in=recovery_claim_ids,
                repository=locked,
                organization_id=locked.organization_id,
                scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
                state=RepositoryLocationClaim.State.RESIDUAL,
                owner_node_id=target.owner_node_id,
                root_path=str(target.repository_subdir or "").strip("/"),
            ).exists()
            if not matching_claim:
                raise ValidationError(
                    {
                        "detail": (
                            "The Direct NAS cleanup target no longer matches the "
                            "approved failed-provisioning recovery claim."
                        )
                    }
                )

        source_unregister_attempt = int(triggered_by_task.retry_count or 0)
        existing = (
            RepositoryTask.objects.filter(
                repository=locked,
                execution_target=target,
                operation_type=RepositoryTask.OperationType.CLEANUP_TARGET,
                triggered_by_task=triggered_by_task,
                task__request_payload__source_unregister_attempt=source_unregister_attempt,
            )
            .select_related("task", "execution_target", "triggered_by_task")
            .order_by("-created_at", "-id")
            .first()
        )
        if existing is not None:
            return existing

        second_ignored_task_ids = [
            triggered_by_task.id,
            *_active_target_cleanup_task_ids(
                locked,
                triggered_by_task=triggered_by_task,
            ),
        ]
        second_preflight = repository_cleanup_preflight(
            repository=locked,
            allow_associations=True,
            ignored_task_ids=second_ignored_task_ids,
        )
        if not second_preflight["allowed"]:
            raise RepositoryCleanupBlocked(second_preflight)

        repository_task = _create_cleanup_task(
            repository=locked,
            operation_type=RepositoryTask.OperationType.CLEANUP_TARGET,
            target=target,
            requested_by=requested_by,
            force=force,
            triggered_by_task=triggered_by_task,
        )
        _inherit_cleanup_owner_verification(repository_task)
        _write_cleanup_audit(
            repository_task=repository_task,
            user=requested_by,
            result=AuditResult.SUCCESS,
            details="Direct NAS physical target cleanup accepted",
        )
        if dispatch:
            transaction.on_commit(lambda: _dispatch_cleanup_task(repository_task.id))
        return repository_task


def _wait_for_automatic_repository_health_probes(
    *, repository_task: RepositoryTask, task: Task
) -> dict[str, Any] | None:
    """Cancel background probes and schedule a non-blocking follow-up.

    The cleanup worker must never sleep while an Agent acknowledges a cancel
    request.  Returning ``waiting`` leaves the durable parent task running;
    the delayed idempotent advance (and the existing reconciliation sweep)
    resumes it after the Agent reaches a terminal state.
    """
    probes = _active_automatic_repository_health_probes(
        repository=repository_task.repository
    )
    controller_probe_active = _controller_repository_health_probe_active(
        repository=repository_task.repository
    )
    if not probes and not controller_probe_active:
        if task.current_step == "waiting_for_system_probe":
            _set_cleanup_step(
                task,
                "waiting_for_system_probe",
                TaskStep.Status.SUCCESS,
                max(10, int(task.progress or 0)),
            )
        return None

    for probe in probes:
        try:
            cancel_agent_task(
                task_id=probe.id,
                reason="Repository cleanup is stopping the background health probe.",
            )
        except Exception:
            # A transient control-plane failure must keep cleanup in the
            # waiting state; it must never turn into an implicit permission to
            # delete while the probe may still be using the repository.
            logger.exception(
                "failed to cancel automatic repository health probe node_task_id=%s",
                probe.id,
            )

    _set_cleanup_step(
        task,
        "waiting_for_system_probe",
        TaskStep.Status.RUNNING,
        min(7, max(5, int(task.progress or 0))),
    )
    append_task_event(
        task=task,
        step=task.steps.filter(step_name="waiting_for_system_probe").first(),
        level=TaskEvent.Level.INFO,
        message="Waiting for background repository health probes to stop",
        metadata={
            "node_task_ids": [str(probe.id) for probe in probes],
            "node_ids": [probe.node_id for probe in probes],
            "controller_probe_active": controller_probe_active,
            "retry_after_seconds": _AUTOMATIC_HEALTH_PROBE_CANCEL_RETRY_SECONDS,
        },
    )
    from apps.storage.tasks import execute_repository_operation

    try:
        execute_repository_operation.apply_async(
            kwargs={"repository_task_id": repository_task.id},
            countdown=_AUTOMATIC_HEALTH_PROBE_CANCEL_RETRY_SECONDS,
        )
    except Exception:
        # The durable parent remains RUNNING so the existing repository
        # reconciliation sweep can requeue it when the broker recovers.
        logger.exception(
            "failed to schedule repository cleanup probe follow-up repository_task_id=%s",
            repository_task.id,
        )
    return {
        "status": "waiting",
        "repository_task_id": repository_task.id,
        "waiting_for": "automatic_repository_health_probe",
        "node_task_ids": [str(probe.id) for probe in probes],
        "controller_probe_active": controller_probe_active,
        "retry_after_seconds": _AUTOMATIC_HEALTH_PROBE_CANCEL_RETRY_SECONDS,
    }


def run_repository_cleanup_task(*, repository_task_id: int) -> dict[str, Any]:
    repository_task = RepositoryTask.objects.select_related(
        "task",
        "repository",
        "execution_target",
        "triggered_by_task",
    ).get(pk=repository_task_id)
    if repository_task.operation_type not in {
        RepositoryTask.OperationType.CLEANUP_TARGET,
        RepositoryTask.OperationType.CLEANUP_REPOSITORY,
    }:
        raise ValidationError("Repository task is not a cleanup operation.")
    task = repository_task.task
    if task.status in {
        Task.Status.SUCCESS,
        Task.Status.FAILED,
        Task.Status.CANCELLED,
        Task.Status.TIMEOUT,
    }:
        return (
            task.result_payload
            if isinstance(task.result_payload, dict)
            else {"status": task.status}
        )

    parent = repository_task.triggered_by_task
    repository_delete = (
        repository_task.operation_type == RepositoryTask.OperationType.CLEANUP_REPOSITORY
        or (
            parent is not None
            and parent.task_type == Task.Type.REPOSITORY_OPERATION
            and (parent.request_payload or {}).get("operation_type")
            == RepositoryTask.OperationType.CLEANUP_REPOSITORY
        )
    )
    started_now = task.status == Task.Status.PENDING
    if started_now:
        start_task(task_uuid=task.task_uuid, organization_id=task.organization_id)
    elif task.status == Task.Status.RUNNING:
        if (
            repository_task.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER
            and repository_task.operation_type
            not in {
                RepositoryTask.OperationType.CLEANUP_TARGET,
                RepositoryTask.OperationType.CLEANUP_REPOSITORY,
            }
        ):
            return {
                "status": task.status,
                "repository_task_id": repository_task.id,
                "idempotent": True,
            }
    else:
        return {
            "status": task.status,
            "repository_task_id": repository_task.id,
            "idempotent": True,
        }

    retain_unverified_data = retains_unverified_data(task)
    execution_guard = ExitStack()
    try:
        if retain_unverified_data:
            from apps.storage.services.internal.repository_initialization_execution import (
                initialization_execution,
            )
            # A terminated Worker may have left a live Kopia child. Keep its
            # kernel fence through validation AND metadata finalization.
            execution_guard.enter_context(initialization_execution(repository_task.repository))
        probe_wait = _wait_for_automatic_repository_health_probes(
            repository_task=repository_task,
            task=task,
        )
        if probe_wait is not None:
            return probe_wait
        resuming_physical_delete = (
            not retain_unverified_data
            and not started_now
            and task.current_step == "delete_physical_repository"
            and int(task.progress or 0) >= 40
        )
        if not resuming_physical_delete:
            _set_cleanup_step(
                task, "check_cleanup_dependencies", TaskStep.Status.RUNNING, 5
            )
            is_target_cleanup = (
                repository_task.operation_type
                == RepositoryTask.OperationType.CLEANUP_TARGET
            )
            ignored_task_ids = [task.id]
            if is_target_cleanup:
                ignored_task_ids.extend(
                    _active_target_cleanup_task_ids(repository_task.repository)
                )
                if repository_task.triggered_by_task_id:
                    ignored_task_ids.append(repository_task.triggered_by_task_id)
            elif (
                repository_task.repository.repo_type == Repository.Type.NAS
                and repository_task.repository.bind_node_id is None
            ):
                ignored_task_ids.extend(
                    _active_target_cleanup_task_ids(repository_task.repository)
                )
            preflight = repository_cleanup_preflight(
                repository=repository_task.repository,
                force=repository_task.force,
                allow_associations=is_target_cleanup,
                ignored_task_ids=ignored_task_ids,
                retain_unverified_data=retain_unverified_data,
            )
            if not preflight["allowed"]:
                raise RepositoryCleanupBlocked(preflight)
            _set_cleanup_step(
                task, "check_cleanup_dependencies", TaskStep.Status.SUCCESS, 10
            )
            _set_cleanup_step(task, "verify_cleanup_owner", TaskStep.Status.SUCCESS, 20)
            _set_cleanup_step(
                task, "prepare_cleanup_target", TaskStep.Status.SUCCESS, 30
            )
            _set_cleanup_step(
                task, "delete_physical_repository", TaskStep.Status.RUNNING, 40
            )
        physical_cleanup_complete = True
        try:
            physical_operation = _execute_physical_cleanup(
                repository_task,
                allow_dispatch=not resuming_physical_delete,
            )
            if isinstance(physical_operation, RepositoryAgentOperationResult):
                if physical_operation.waiting:
                    return {
                        "status": "waiting",
                        "repository_task_id": repository_task.id,
                        "remote_task_id": str(physical_operation.node_task_id),
                    }
                result = {"physical_cleanup": "deleted", **physical_operation.result}
                physical_cleanup_complete = bool(result.get("cleanup_complete", True))
            else:
                result = physical_operation
                if result.get("waiting"):
                    return {
                        "status": "waiting",
                        "repository_task_id": repository_task.id,
                        **result,
                    }
                physical_cleanup_complete = bool(result.get("cleanup_complete", True))
        except Exception as exc:
            if isinstance(exc, RepositoryCleanupAuthorizationLost) or not repository_task.force or (
                repository_delete
                and isinstance(exc, RepositoryAgentOperationStateUnknown)
                and not _has_completed_cleanup_command(repository_task)
            ):
                # An untracked dispatched command may still be executing.
                # Preserve the existing recovery path instead of releasing
                # its location as if this were an ordinary cleanup failure.
                raise
            physical_cleanup_complete = False
            safe_failure = str(
                scrub_secrets(
                    _cleanup_exception_message(exc),
                    extra_values=_repository_secret_values(
                        repository_task.repository,
                    ),
                )
            )[:2000]
            result = {
                "physical_cleanup": "failed",
                "force": True,
                "outcome": "force_cleanup_success",
                "cleanup_complete": False,
                "cleanup_failures": [
                    {
                        "code": _cleanup_error_code(exc),
                        "detail": safe_failure,
                    }
                ],
                "retained_resources": _retained_repository_resources(
                    repository_task,
                ),
            }
        retained_unmounted_nas = _is_unmounted_nas_cleanup(result)
        if (
            not physical_cleanup_complete
            and not repository_task.force
            and not retained_unmounted_nas
            and not retain_unverified_data
        ):
            cleanup_failures = [
                item
                for item in result.get("cleanup_failures") or []
                if isinstance(item, dict)
            ]
            first_failure = cleanup_failures[0] if cleanup_failures else {}
            raise ValidationError(
                str(
                    first_failure.get("detail")
                    or "Physical repository cleanup reported an incomplete result."
                )
            )
        if physical_cleanup_complete:
            physical_data_preserved = (
                result.get("physical_cleanup") == "preserved_legacy_directory"
            )
            result = {
                **result,
                "force": bool(repository_task.force),
                "outcome": (
                    "cleanup_success_data_preserved"
                    if physical_data_preserved
                    else "cleanup_success"
                ),
                "cleanup_complete": True,
                "cleanup_failures": [],
                "retained_resources": (
                    result.get("retained_resources") or []
                    if physical_data_preserved
                    else []
                ),
            }
        elif retained_unmounted_nas or retain_unverified_data:
            result = {
                **result,
                "force": bool(repository_task.force),
                "outcome": "cleanup_success_with_retained_resources",
                "cleanup_complete": False,
                "cleanup_failures": result.get("cleanup_failures") or [],
                "retained_resources": result.get("retained_resources") or [],
            }
            append_task_event(
                task=task,
                step=task.steps.filter(step_name="delete_physical_repository").first(),
                level=TaskEvent.Level.WARN,
                message=(
                    "Unverified Managed Repository data retained; no storage delete was attempted"
                    if retain_unverified_data else
                    "Remote NAS repository cleanup skipped because the target was not mounted"
                ),
                metadata={
                    "owner_node_id": repository_task.owner_node_id,
                    **({"mount_status": "not_mounted"} if retained_unmounted_nas else {}),
                    "physical_cleanup": result["physical_cleanup"],
                    "retained_resources": result["retained_resources"],
                },
            )
        else:
            result = {
                **result,
                "force": True,
                "outcome": "force_cleanup_success",
                "cleanup_complete": False,
                "cleanup_failures": result.get("cleanup_failures") or [],
                "retained_resources": result.get("retained_resources") or [],
            }
        _set_cleanup_step(
            task,
            "delete_physical_repository",
            (
                TaskStep.Status.SUCCESS
                if physical_cleanup_complete
                else TaskStep.Status.WARNING
            ),
            75,
        )
        _set_cleanup_step(
            task, "cleanup_owner_local_state", TaskStep.Status.SUCCESS, 85
        )
        _set_cleanup_step(task, "verify_cleanup_result", TaskStep.Status.SUCCESS, 95)
        # Commit the lifecycle metadata and terminal task state together. This
        # prevents a successful Task from being visible before the repository
        # tombstone or Direct NAS target state has been persisted.
        with transaction.atomic():
            _apply_cleanup_success(
                repository_task_id=repository_task.id,
                cleanup_complete=physical_cleanup_complete,
                cleanup_result=(
                    Repository.CleanupResult.PRESERVED
                    if result.get("physical_cleanup") == "preserved_legacy_directory"
                    else Repository.CleanupResult.FORCE_SKIPPED
                    if retained_unmounted_nas or retain_unverified_data
                    else None
                ),
            )
            _set_cleanup_step(
                task, "finalize_cleanup_metadata", TaskStep.Status.SUCCESS, 100
            )
            complete_task(
                task_uuid=task.task_uuid,
                organization_id=task.organization_id,
                status=Task.Status.SUCCESS,
                progress=100,
                result_payload=scrub_secrets(result),
            )
        _finalize_cleanup_task(repository_task_id=repository_task.id)
        return {
            "status": "success",
            "repository_task_id": repository_task.id,
            **scrub_secrets(result),
        }
    except ManagedInitializationPending:
        return {
            "status": "waiting",
            "repository_task_id": repository_task.id,
            "waiting_for": "managed_repository_initialization",
        }
    except RepositoryAgentOperationStateUnknown as exc:
        safe_message = str(exc)[:2000]
        _set_cleanup_step(
            task,
            str(task.current_step or "delete_physical_repository"),
            TaskStep.Status.FAILED,
            int(task.progress or 0),
        )
        complete_task(
            task_uuid=task.task_uuid,
            organization_id=task.organization_id,
            status=Task.Status.FAILED,
            progress=max(1, int(task.progress or 0)),
            error_code=CONTROL_PLANE_RESTART_INTERRUPTED,
            error_message=safe_message,
        )
        _finalize_cleanup_task(repository_task_id=repository_task.id)
        replacement = _create_replacement_cleanup_task(
            repository_task_id=repository_task.id
        )
        record_recovery_decision(
            task=task,
            plan=RecoveryPlan(
                decision=(
                    RecoveryDecision.FAIL_AND_REPLACE
                    if replacement is not None
                    else RecoveryDecision.FAIL
                ),
                reason=safe_message,
                evidence={
                    "current_step": task.current_step,
                    "operation_type": repository_task.operation_type,
                    "remote_task_id": None,
                },
            ),
            replacement_task=replacement.task if replacement is not None else None,
        )
        return {
            "status": "failed",
            "repository_task_id": repository_task.id,
            "replacement_task_uuid": (
                str(replacement.task.task_uuid) if replacement is not None else None
            ),
        }
    except Exception as exc:
        if isinstance(exc, RepositoryCleanupAuthorizationLost):
            current = RepositoryTask.objects.select_related("task", "execution_target").get(pk=repository_task.id)
            if (
                current.task.status not in ACTIVE_TASK_STATUSES
                or current.execution_target is None
                or current.execution_target.active_task_id != current.task_id
                or current.execution_token != getattr(exc, "execution_token", current.execution_token)
            ):
                return {"status": current.task.status, "repository_task_id": current.id, "stale_executor": True}
        message = _cleanup_exception_message(exc)
        safe_message = str(
            scrub_secrets(
                message,
                extra_values=_repository_secret_values(repository_task.repository),
            )
        )[:2000]
        _set_cleanup_step(
            task,
            str(task.current_step or "delete_physical_repository"),
            TaskStep.Status.FAILED,
            int(task.progress or 0),
        )
        complete_task(
            task_uuid=task.task_uuid,
            organization_id=task.organization_id,
            status=Task.Status.FAILED,
            progress=max(1, int(task.progress or 0)),
            error_code=_cleanup_error_code(exc),
            error_message=safe_message,
        )
        _finalize_cleanup_task(repository_task_id=repository_task.id)
        return {
            "status": "failed",
            "repository_task_id": repository_task.id,
            "error": safe_message,
        }
    finally:
        execution_guard.close()


def repository_cleanup_task_payload(repository_task: RepositoryTask) -> dict[str, Any]:
    repository_task = RepositoryTask.objects.select_related(
        "task",
        "execution_target",
        "triggered_by_task",
    ).get(pk=repository_task.pk)
    task = repository_task.task
    return {
        "id": task.id,
        "task_uuid": str(task.task_uuid),
        "repository_id": repository_task.repository_id,
        "status": task.status,
        "operation_type": repository_task.operation_type,
        "force": repository_task.force,
        "target_id": repository_task.execution_target_id,
        "target_key": (
            repository_task.execution_target.target_key
            if repository_task.execution_target_id
            else ""
        ),
        "owner_node_id": repository_task.owner_node_id,
        "repository_subdir": (
            repository_task.execution_target.repository_subdir
            if repository_task.execution_target_id
            else ""
        ),
        "triggered_by_task_uuid": (
            str(repository_task.triggered_by_task.task_uuid)
            if repository_task.triggered_by_task_id
            else None
        ),
        "triggered_by_task_type": (
            repository_task.triggered_by_task.task_type
            if repository_task.triggered_by_task_id
            else None
        ),
        "error_code": task.error_code,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
    }


def direct_nas_cleanup_target_ids(
    *,
    repository: Repository,
    backup_config_ids: Iterable[int],
    owner_node_id: int | None = None,
) -> list[int]:
    if repository.repo_type != Repository.Type.NAS or repository.bind_node_id:
        return []
    config_ids = {int(value) for value in backup_config_ids if value}
    targets = _ensure_cleanup_targets(repository)
    matching_keys: set[tuple[int, str]] = set()
    for shard in RepositoryUsageShard.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
        usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
    ):
        shard_config_ids = {
            int(value)
            for value in (
                shard.source_config_ids
                if isinstance(shard.source_config_ids, list)
                else []
            )
            if value
        }
        if config_ids & shard_config_ids or (
            owner_node_id is not None and int(shard.node_id) == int(owner_node_id)
        ):
            matching_keys.add((int(shard.node_id), str(shard.repository_subdir)))
    return [
        target.id
        for target in targets
        if target.owner_node_id is not None
        and (int(target.owner_node_id), str(target.repository_subdir)) in matching_keys
    ]


def _logical_cleanup_tasks(repository: Repository):
    return RepositoryTask.objects.filter(
        repository=repository,
        operation_type=RepositoryTask.OperationType.CLEANUP_REPOSITORY,
        triggered_by_task=None,
    )


def _has_residual_locations(repository: Repository) -> bool:
    return repository.location_claims.filter(
        state=RepositoryLocationClaim.State.RESIDUAL,
    ).exists()


def _repository_was_removed(repository: Repository) -> bool:
    return (
        repository.status == Repository.Status.REMOVED
        or repository.removed_at is not None
    )


def _has_completed_cleanup_command(repository_task: RepositoryTask) -> bool:
    """Distinguish missing execution state from an incomplete terminal proof."""
    if not repository_task.remote_task_id:
        return False
    return NodeTask.objects.filter(
        pk=repository_task.remote_task_id,
        organization_id=repository_task.repository.organization_id,
        kind="repository.operation",
        correlation_type="repository_cleanup",
        correlation_id=str(repository_task.task.task_uuid),
        status=NodeTask.Status.SUCCESS,
        payload__operation_type=repository_task.operation_type,
    ).filter(
        Q(payload__repository_id=repository_task.repository_id)
        | Q(payload__repository_id=str(repository_task.repository_id))
    ).exists()


def _active_repository_tasks(*, repository: Repository):
    resource_task_ids = TaskResource.objects.filter(
        resource_type=TaskResource.Type.REPOSITORY,
        resource_id=repository.id,
    ).values_list("task_id", flat=True)
    operation_task_ids = RepositoryTask.objects.filter(
        repository=repository,
    ).values_list("task_id", flat=True)
    snapshot_model = apps.get_model("protection", "BackupSourceSnapshot")
    snapshot_task_ids = snapshot_model.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    ).values_list("task_id", flat=True)
    restore_item_model = apps.get_model("restore", "RestoreRecordItem")
    restore_task_ids = restore_item_model.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    ).values_list("restore_record__task_id", flat=True)
    return (
        Task.objects.filter(
            organization_id=repository.organization_id,
        )
        .filter(
            Q(status__in=ACTIVE_TASK_STATUSES)
            | Q(
                id__in=operation_task_ids,
                status__in=[Task.Status.WAITING, Task.Status.BLOCKED],
            )
            | Q(
                task_type=Task.Type.BACKUP_CONFIG_PROVISION,
                status__in=[Task.Status.WAITING, Task.Status.BLOCKED],
            )
        )
        .filter(
            Q(id__in=resource_task_ids)
            | Q(id__in=operation_task_ids)
            | Q(id__in=snapshot_task_ids)
            | Q(id__in=restore_task_ids)
            | Q(request_payload__repository_id=repository.id)
        )
        .distinct()
    )


def _active_target_cleanup_task_ids(
    repository: Repository,
    *,
    triggered_by_task: Task | None = None,
) -> list[int]:
    queryset = RepositoryTask.objects.filter(
        repository=repository,
        operation_type=RepositoryTask.OperationType.CLEANUP_TARGET,
        task__status__in=ACTIVE_TASK_STATUSES,
    )
    if triggered_by_task is not None:
        queryset = queryset.filter(
            triggered_by_task=triggered_by_task,
            task__request_payload__source_unregister_attempt=int(
                triggered_by_task.retry_count or 0
            ),
        )
    return list(queryset.values_list("task_id", flat=True))


def _ensure_cleanup_targets(repository: Repository, *, persist: bool = True) -> list[RepositoryExecutionTarget]:
    definitions: list[tuple[str, str, int | None, str, bool]] = []
    if repository.repo_type == Repository.Type.S3:
        definitions.append(
            (
                f"repository:{repository.id}",
                RepositoryExecutionTarget.OwnerType.CONTROLLER,
                None,
                "",
                True,
            )
        )
    elif repository.bind_node_id:
        definitions.append(
            (
                f"repository:{repository.id}",
                RepositoryExecutionTarget.OwnerType.NODE,
                int(repository.bind_node_id),
                "",
                True,
            )
        )
    elif repository.repo_type == Repository.Type.NAS:
        shards = RepositoryUsageShard.objects.filter(
            organization_id=repository.organization_id,
            repository_id=repository.id,
            usage_scope=RepositoryUsageShard.Scope.DIRECT_NAS_AGENT,
        ).order_by("node_id", "repository_subdir")
        for shard in shards:
            definitions.append(
                (
                    f"repository:{repository.id}:node:{shard.node_id}:subdir:{shard.repository_subdir}",
                    RepositoryExecutionTarget.OwnerType.NODE,
                    int(shard.node_id),
                    str(shard.repository_subdir),
                    bool(shard.is_active),
                )
            )
    targets: list[RepositoryExecutionTarget] = []
    existing = {} if persist else {
        target.target_key: target for target in repository.execution_targets.filter(
            target_key__in=[key for key, *_ in definitions],
        )
    }
    for key, owner_type, node_id, subdir, reactivate in definitions:
        defaults: dict[str, Any] = {
            "organization_id": repository.organization_id,
            "repository": repository,
            "owner_type": owner_type,
            "owner_node_id": node_id,
            "owner_identity": _owner_identity(node_id),
            "is_active": bool(reactivate),
        }
        if not persist:
            persisted = existing.get(key)
            targets.append(RepositoryExecutionTarget(
                id=persisted.id if persisted else None, target_key=key,
                repository_subdir=subdir or (persisted.repository_subdir if persisted else ""), **defaults,
            ))
            continue
        target, _created = RepositoryExecutionTarget.objects.update_or_create(
            target_key=key,
            defaults=defaults,
        )
        if subdir and target.repository_subdir != subdir:
            target.repository_subdir = subdir
            target.save(update_fields=["repository_subdir", "updated_at"])
        targets.append(target)
    return targets


def ensure_direct_nas_cleanup_target_for_claim(
    *, repository: Repository, claim: RepositoryLocationClaim
) -> RepositoryExecutionTarget:
    """Materialize the durable cleanup target for one exact Direct NAS Claim."""
    if (
        claim.repository_id != repository.id
        or claim.organization_id != repository.organization_id
        or claim.scope != RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT
        or claim.state != RepositoryLocationClaim.State.RESIDUAL
        or not claim.owner_node_id
    ):
        raise ValidationError("Direct NAS recovery claim is no longer eligible.")
    repository_subdir = str(claim.root_path or "").strip("/")
    target_key = (
        f"repository:{repository.id}:node:{claim.owner_node_id}:"
        f"subdir:{repository_subdir}"
    )
    target, _created = RepositoryExecutionTarget.objects.update_or_create(
        target_key=target_key,
        defaults={
            "organization_id": repository.organization_id,
            "repository": repository,
            "owner_type": RepositoryExecutionTarget.OwnerType.NODE,
            "owner_node_id": int(claim.owner_node_id),
            "owner_identity": _owner_identity(int(claim.owner_node_id)),
            "repository_subdir": repository_subdir,
            "is_active": True,
        },
    )
    return target


def _create_cleanup_task(
    *,
    repository: Repository,
    operation_type: str,
    target: RepositoryExecutionTarget | None,
    requested_by,
    force: bool,
    triggered_by_task: Task | None,
    replaces_task: Task | None = None,
    release_residual_only: bool = False,
    retain_unverified_data: bool = False,
) -> RepositoryTask:
    owner_type = (
        target.owner_type if target else RepositoryExecutionTarget.OwnerType.CONTROLLER
    )
    owner_node_id = target.owner_node_id if target else None
    owner_identity = target.owner_identity if target else "hfl-cleanup@controller"
    action_label = (
        "Delete Subrepository"
        if operation_type == RepositoryTask.OperationType.CLEANUP_TARGET
        else "Delete Repository"
    )
    triggered_payload = (
        triggered_by_task.request_payload
        if triggered_by_task is not None
        and isinstance(triggered_by_task.request_payload, dict)
        else {}
    )
    residual_recovery_claim_ids = [
        int(value)
        for value in triggered_payload.get("residual_recovery_claim_ids", [])
        if str(value).isdigit()
    ]
    task = create_task(
        organization_id=repository.organization_id,
        task_type=Task.Type.REPOSITORY_OPERATION,
        display_name=repository_operation_display_name(
            action_label=action_label,
            repository=repository,
            target=(
                target
                if operation_type == RepositoryTask.OperationType.CLEANUP_TARGET
                else None
            ),
        ),
        trigger_type=(
            replaces_task.trigger_type
            if replaces_task is not None
            else Task.TriggerType.SYSTEM
            if triggered_by_task is not None
            else Task.TriggerType.MANUAL
        ),
        request_payload={
            "repository_id": repository.id,
            "operation_type": operation_type,
            "target_key": target.target_key if target else "",
            "force": force,
            "retain_unverified_data": bool(
                retain_unverified_data
                or (replaces_task is not None and retains_unverified_data(replaces_task))
            ),
            "release_residual_only": bool(
                release_residual_only
                or (
                    replaces_task is not None
                    and (replaces_task.request_payload or {}).get(
                        "release_residual_only"
                    )
                )
            ),
            "triggered_by_task_uuid": (
                str(triggered_by_task.task_uuid)
                if triggered_by_task is not None
                else None
            ),
            "source_unregister_attempt": (
                int(triggered_by_task.retry_count or 0)
                if triggered_by_task is not None
                else None
            ),
            "failed_provisioning_recovery": bool(
                operation_type == RepositoryTask.OperationType.CLEANUP_TARGET
                and triggered_payload.get("operation_type")
                == RepositoryTask.OperationType.REPAIR_BIND
                and residual_recovery_claim_ids
            ),
            "residual_recovery_claim_ids": residual_recovery_claim_ids,
            "cleanup_plan": _repository_cleanup_plan(
                repository=repository,
                target=target,
                operation_type=operation_type,
            ),
        },
        resources=[
            {
                "resource_type": TaskResource.Type.REPOSITORY,
                "resource_id": repository.id,
                "is_primary": True,
            }
        ],
        steps=list(CLEANUP_STEPS),
        normalize_trigger_type=False,
        replaces_task=replaces_task,
    )
    repository_task = RepositoryTask.objects.create(
        task=task,
        repository=repository,
        execution_target=target,
        triggered_by_task=triggered_by_task,
        force=force,
        requested_by_id=getattr(requested_by, "id", None),
        operation_type=operation_type,
        owner_type=owner_type,
        owner_node_id=owner_node_id,
        owner_identity=owner_identity,
        due_at=timezone.now(),
    )
    if target is not None:
        if target.active_task_id:
            active_status = (
                Task.objects.filter(pk=target.active_task_id)
                .values_list("status", flat=True)
                .first()
            )
            if active_status in {
                Task.Status.SUCCESS,
                Task.Status.FAILED,
                Task.Status.CANCELLED,
                Task.Status.TIMEOUT,
            }:
                target.active_task = None
            else:
                raise ValidationError(
                    {
                        "detail": f"Repository target {target.target_key} already has an active task."
                    }
                )
        target.active_task = task
        target.is_active = True
        target.save(update_fields=["active_task", "is_active", "updated_at"])
    return repository_task


def _repository_cleanup_plan(
    *,
    repository: Repository,
    target: RepositoryExecutionTarget | None,
    operation_type: str,
) -> dict[str, Any]:
    """Capture immutable, secret-free repository cleanup boundaries."""
    config = scrub_secrets(sanitize_repository_config(repository.config))
    identity_fields = {
        key: config.get(key)
        for key in (
            "prefix",
            "path",
            "proxy_node_dir",
            "server_address",
            "share_path",
            "mount_point",
        )
        if config.get(key) not in (None, "")
    }
    shards = list(
        RepositoryUsageShard.objects.filter(
            organization_id=repository.organization_id,
            repository_id=repository.id,
            is_active=True,
        )
        .order_by("id")
        .values(
            "id",
            "node_id",
            "repository_subdir",
            "mount_point",
        )
    )
    claims = repository.location_claims.filter(state__in=ACTIVE_CLAIM_STATES)
    if (
        target is not None
        and repository.repo_type == Repository.Type.NAS
        and repository.bind_node_id is None
    ):
        claims = claims.filter(
            owner_node_id=target.owner_node_id,
            root_path=str(target.repository_subdir or "").strip("/"),
        )
    return {
        "version": 2,
        "operation_type": operation_type,
        # Ownership verification may only be inherited while the same Claim
        # generation remains active. A released Direct NAS path can later be
        # initialized again at the same location and must be verified anew.
        "location_claim_ids": list(claims.order_by("id").values_list("id", flat=True)),
        "repository": {
            "id": repository.id,
            "name": repository.name,
            "type": repository.repo_type,
            "bucket": repository.s3_bucket,
            "bucket_mode": repository.s3_bucket_mode,
            "created_at": (
                repository.created_at.isoformat()
                if repository.created_at is not None
                else None
            ),
            **identity_fields,
        },
        "target": (
            {
                "id": target.id,
                "target_key": target.target_key,
                "owner_type": target.owner_type,
                "owner_node_id": target.owner_node_id,
                "repository_subdir": target.repository_subdir,
            }
            if target is not None
            else None
        ),
        "usage_shards": shards,
    }


@transaction.atomic
def _create_replacement_cleanup_task(
    *,
    repository_task_id: int,
) -> RepositoryTask | None:
    original = (
        RepositoryTask.objects.select_for_update()
        .select_related("task", "repository")
        .get(pk=repository_task_id)
    )
    original_task = original.task
    if original_task.status != Task.Status.FAILED:
        return None
    if int(original_task.recovery_attempt or 0) >= MAX_AUTOMATIC_REPLACEMENTS:
        return None
    try:
        return original_task.replacement_task.repository_operation
    except (ObjectDoesNotExist, RepositoryTask.DoesNotExist):
        pass

    repository = Repository.objects.select_for_update().get(pk=original.repository_id)
    target = (
        RepositoryExecutionTarget.objects.select_for_update().get(
            pk=original.execution_target_id
        )
        if original.execution_target_id
        else None
    )
    is_target_cleanup = (
        original.operation_type == RepositoryTask.OperationType.CLEANUP_TARGET
    )
    ignored_task_ids = [original_task.id]
    if original.triggered_by_task_id:
        ignored_task_ids.append(original.triggered_by_task_id)
    preflight = repository_cleanup_preflight(
        repository=repository,
        force=original.force,
        allow_associations=is_target_cleanup,
        ignored_task_ids=ignored_task_ids,
        retain_unverified_data=retains_unverified_data(original_task),
    )
    if not preflight["allowed"]:
        return None
    if not is_target_cleanup:
        repository.status = Repository.Status.REMOVING
        repository.save(update_fields=["status", "updated_at"])

    replacement = _create_cleanup_task(
        repository=repository,
        operation_type=original.operation_type,
        target=target,
        requested_by=_repository_task_user(original),
        force=original.force,
        triggered_by_task=original.triggered_by_task,
        replaces_task=original_task,
    )
    _inherit_cleanup_owner_verification(replacement)
    _write_cleanup_audit(
        repository_task=replacement,
        user=_repository_task_user(original),
        result=AuditResult.SUCCESS,
        details=f"Recovery replacement for interrupted task {original_task.task_uuid}",
    )
    transaction.on_commit(lambda: _dispatch_cleanup_task(replacement.id))
    return replacement


def _failed_provisioning_residual_cleanup_allowed(
    *, repository_task: RepositoryTask, target: RepositoryExecutionTarget
) -> bool:
    payload = (
        repository_task.task.request_payload
        if isinstance(repository_task.task.request_payload, dict)
        else {}
    )
    if payload.get("failed_provisioning_recovery") is not True:
        return False
    cleanup_plan = payload.get("cleanup_plan")
    cleanup_plan = cleanup_plan if isinstance(cleanup_plan, dict) else {}
    frozen_claim_ids = {
        int(value)
        for value in cleanup_plan.get("location_claim_ids", [])
        if str(value).isdigit()
    }
    approved_claim_ids = {
        int(value)
        for value in payload.get("residual_recovery_claim_ids", [])
        if str(value).isdigit()
    }
    if not frozen_claim_ids or not frozen_claim_ids.issubset(approved_claim_ids):
        return False
    return RepositoryLocationClaim.objects.filter(
        id__in=frozen_claim_ids,
        repository_id=repository_task.repository_id,
        organization_id=repository_task.repository.organization_id,
        scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
        state=RepositoryLocationClaim.State.RESIDUAL,
        owner_node_id=target.owner_node_id,
        root_path=str(target.repository_subdir or "").strip("/"),
    ).count() == len(frozen_claim_ids)


def _execute_physical_cleanup(
    repository_task: RepositoryTask,
    *,
    allow_dispatch: bool = True,
) -> dict[str, Any] | RepositoryAgentOperationResult:
    repository = repository_task.repository
    target = repository_task.execution_target
    if retains_unverified_data(repository_task.task):
        # This mode NEVER reaches a cloud/Agent delete or establishes ownership.
        # It was separately confirmed by the administrator and rechecked above.
        repository.refresh_from_db()
        if repository_task.force or not can_retain_unverified_data(repository):
            raise ValidationError("The confirmed unverified-data deletion mode is no longer applicable.")
        from apps.storage.services.internal.repository_provider import managed_repository_provider

        provider = managed_repository_provider(repository)
        authorize = getattr(provider, "verify_retained_cleanup_authority", None)
        if not callable(authorize):
            raise ValidationError("Managed Repository cleanup authority is unavailable.")
        authorize(repository_task)
        return {
            "physical_cleanup": "retained_unverified",
            "cleanup_complete": False,
            "retained_resources": _retained_repository_resources(repository_task),
            "cleanup_failures": [{
                "code": "REPOSITORY_OWNERSHIP_UNVERIFIED",
                "detail": "Cloud data was retained because repository ownership could not be verified.",
            }],
        }
    if (repository_task.task.request_payload or {}).get("release_residual_only"):
        if (
            not repository_task.force
            or repository_task.operation_type
            != RepositoryTask.OperationType.CLEANUP_REPOSITORY
            or repository.removed_at is None
        ):
            raise ValidationError("Invalid removed-repository cleanup request.")
        # This is an explicit Force Delete of a legacy tombstone, not another
        # attempt to access storage after its credentials/owner were removed.
        previous = (
            _logical_cleanup_tasks(repository)
            .exclude(pk=repository_task.pk)
            .filter(task__status=Task.Status.SUCCESS)
            .select_related("task")
            .order_by("-id")
            .first()
        )
        previous_result = (
            previous.task.result_payload
            if previous is not None and isinstance(previous.task.result_payload, dict)
            else {}
        )
        return {
            "physical_cleanup": previous_result.get("physical_cleanup")
            or "unconfirmed",
            "cleanup_complete": False,
            "cleanup_failures": previous_result.get("cleanup_failures")
            or [
                {
                    "code": "REPOSITORY_PHYSICAL_CLEANUP_UNCONFIRMED",
                    "detail": (
                        "The repository registration was already removed. "
                        "Physical data cleanup remains unconfirmed and may "
                        "require manual cleanup."
                    ),
                }
            ],
            "retained_resources": (
                previous_result.get("retained_resources")
                or _retained_repository_resources(repository_task)
            ),
        }
    if target is None:
        if (
            repository.repo_type == Repository.Type.NAS
            and repository.bind_node_id is None
        ):
            return _execute_direct_nas_repository_cleanup(repository_task)
        return {"physical_cleanup": "not_required", "scope": "metadata"}
    if (
        repository.repo_type == Repository.Type.NAS
        and repository.bind_node_id is not None
        and repository.location_claims.filter(
            scope=RepositoryLocationClaim.Scope.DIRECT_NAS_AGENT,
            state__in=ACTIVE_CLAIM_STATES,
        ).exists()
    ):
        raise ValidationError(
            "This NAS repository still has data from previous direct backup source "
            "connections. The data will not be deleted and must be reviewed manually."
        )
    direct_nas_target = (
        repository.repo_type == Repository.Type.NAS and repository.bind_node_id is None
    )
    preserves_unmanaged_proxy_directory = (
        repository.repo_type == Repository.Type.PROXY_FS
        and not proxy_fs_uses_managed_subdir(repository)
    )
    has_owned_location = repository_has_owned_location(
        repository,
        owner_node_id=(target.owner_node_id if direct_nas_target else None),
        repository_subdir=(target.repository_subdir if direct_nas_target else None),
    )
    if (
        not has_owned_location
        and repository.repo_type == Repository.Type.S3
        and target.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER
        and repository.location_claims.filter(
            scope=RepositoryLocationClaim.Scope.REPOSITORY,
            state=RepositoryLocationClaim.State.OWNED,
            ownership_verified_at__isnull=True,
            legacy_adoption_required=True,
        ).exists()
    ):
        # Migrated S3 repositories have a valid legacy Claim but no marker
        # verification timestamp. Prove Kopia access and establish the marker
        # before applying the same destructive ownership gate as new repos.
        _prepare_s3_cleanup_ownership(repository)
        has_owned_location = repository_has_owned_location(repository)
    failed_provisioning_recovery = bool(
        direct_nas_target
        and _failed_provisioning_residual_cleanup_allowed(
            repository_task=repository_task,
            target=target,
        )
    )
    if (
        not preserves_unmanaged_proxy_directory
        and not has_owned_location
        and not failed_provisioning_recovery
    ):
        claims = repository.location_claims.filter(
            state__in=[
                RepositoryLocationClaim.State.RESERVED,
                RepositoryLocationClaim.State.INITIALIZING,
                RepositoryLocationClaim.State.RESIDUAL,
            ]
        )
        if direct_nas_target:
            claims = claims.filter(
                owner_node_id=target.owner_node_id,
                root_path=str(target.repository_subdir or "").strip("/"),
            )
        if (
            claims.filter(state=RepositoryLocationClaim.State.RESERVED).exists()
            and not claims.exclude(
                state=RepositoryLocationClaim.State.RESERVED,
            ).exists()
        ):
            return {
                "physical_cleanup": "not_initialized",
                "scope": "metadata",
                "cleanup_complete": True,
            }
        raise ValidationError(
            "Physical repository ownership cannot be verified. "
            "The product registration may be removed with Force Cleanup, "
            "but physical data must be retained for manual review."
        )
    if target.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER:
        if repository.repo_type != Repository.Type.S3:
            return {"physical_cleanup": "not_required", "scope": "metadata"}
        return _execute_s3_repository_cleanup(
            repository_task,
            allow_dispatch=allow_dispatch,
        )
    node = Node.objects.filter(
        id=target.owner_node_id,
        organization_id=repository.organization_id,
        is_deleted=False,
    ).first()
    if node is None:
        raise ValidationError("Repository owner node was not found.")
    capabilities = node_capabilities(node)
    cleanup_scope = "managed_repository"
    incomplete_capabilities_allowed = (
        _can_attempt_nas_cleanup_with_incomplete_capabilities(
            repository=repository,
            node=node,
        )
    )
    if repository.repo_type == Repository.Type.PROXY_FS:
        if not proxy_fs_uses_managed_subdir(repository):
            if "repository_cleanup_v2" not in capabilities:
                return {
                    "physical_cleanup": "preserved_legacy_directory",
                    "scope": "legacy_local_disk",
                    "local_state_cleanup": "agent_upgrade_required",
                    "cleanup_complete": True,
                    "retained_resources": ["legacy_local_disk_directory"],
                }
            cleanup_scope = "local_state_only"
        elif "repository_cleanup_v2" not in capabilities:
            raise ValidationError(
                "Repository owner does not advertise repository_cleanup_v2. Upgrade the Proxy before deleting this Local Disk."
            )
    elif (
        "repository_cleanup_v1" not in capabilities
        and not incomplete_capabilities_allowed
    ):
        raise ValidationError(
            "Repository owner does not advertise repository_cleanup_v1."
        )
    if cleanup_scope == "managed_repository" and (
        "repository_cleanup_ownership_v1" not in capabilities
        and not incomplete_capabilities_allowed
    ):
        raise ValidationError(
            "Repository owner cannot verify physical repository ownership. "
            "Upgrade the Agent or Proxy before deleting this repository."
        )
    repository_payload = repository_payload_for_node(
        repository=repository,
        node=node,
        source_type="proxy" if node.role == "proxy" else "agent",
        source_ref_id=node.id,
    )
    if repository.repo_type == Repository.Type.NAS and target.repository_subdir:
        repository_payload["subdir"] = target.repository_subdir
    if repository.repo_type == Repository.Type.NAS:
        unmounted_policy = "retain_and_continue"
    else:
        unmounted_policy = ""
    try:
        operation = resolve_or_dispatch_repository_agent_operation(
            repository_task=repository_task,
            node=node,
            payload={
                "operation_type": repository_task.operation_type,
                "cleanup_scope": cleanup_scope,
                "unmounted_policy": unmounted_policy,
                "ownership_verified": _agent_cleanup_owner_verified(
                    repository_task.task
                ),
                "repository": repository_payload,
            },
            persisted_payload={
                "repository_id": repository.id,
                "operation_type": repository_task.operation_type,
                "target_key": target.target_key,
            },
            correlation_type="repository_cleanup",
            timeout_seconds=1800,
            allow_dispatch=allow_dispatch,
        )
    except RepositoryAgentOperationError as exc:
        if exc.result.get("ownership_verified") is True:
            _persist_agent_cleanup_owner_verified(repository_task.task)
        raise
    if (
        failed_provisioning_recovery
        and operation.result.get("ownership_verified") is not True
    ):
        raise ValidationError(
            "Repository owner did not verify physical repository ownership. "
            "No retained Direct NAS target was released."
        )
    if incomplete_capabilities_allowed and not operation.waiting:
        _require_nas_cleanup_compatibility_result(operation.result)
    if operation.result.get("ownership_verified") is True:
        _persist_agent_cleanup_owner_verified(repository_task.task)
    return operation


def _execute_s3_repository_cleanup(
    repository_task: RepositoryTask,
    *,
    allow_dispatch: bool,
) -> dict[str, Any] | RepositoryAgentOperationResult:
    """Clean an S3 repository on an Agent, with a Controller fallback."""
    with repository_execution_lock(
        operation="s3-repository-cleanup",
        operation_id=repository_task.id,
    ) as acquired:
        if not acquired:
            return {
                "waiting": True,
                "reason": "controller_executor_active",
            }
        return _execute_s3_repository_cleanup_locked(
            repository_task,
            allow_dispatch=allow_dispatch,
        )


def _execute_s3_repository_cleanup_locked(
    repository_task: RepositoryTask,
    *,
    allow_dispatch: bool,
) -> dict[str, Any] | RepositoryAgentOperationResult:
    """Advance S3 cleanup while holding the cross-Controller execution fence."""
    repository = repository_task.repository
    from .repository_provider import managed_repository_provider
    provider = managed_repository_provider(repository)
    if provider is not None:
        result = provider.cleanup(repository_task)
        if not result.get("waiting"):
            _remove_controller_repository_state(repository.id)
        return result
    task = repository_task.task
    # Resolve one durable child snapshot before reading ownership state. The
    # Agent may legitimately delete the marker while its task is still
    # running, so terminal and in-flight states must never be queried
    # separately.
    try:
        existing_operation = resolve_existing_repository_agent_operation(
            repository_task=repository_task,
            correlation_type="repository_cleanup",
            timeout_seconds=21600,
        )
    except RepositoryAgentOperationStateUnknown:
        raise
    except RepositoryAgentOperationError as exc:
        result = exc.result
        if result.get("failure_class") == "ownership":
            raise ValidationError(
                result.get("error")
                or str(exc)
                or "S3 repository ownership could not be verified."
            ) from exc
        _persist_s3_cleanup_agent_attempted(task, result=result)
    else:
        if existing_operation is not None:
            if existing_operation.waiting:
                return existing_operation
            result = _validated_s3_agent_cleanup_result(existing_operation.result)
            _remove_controller_repository_state(repository.id)
            result.setdefault("executor", "agent")
            return result
    # The ownership marker is the destructive-operation authority. A healthy
    # Kopia connection is needed only to adopt a legacy repository that has no
    # marker yet; a damaged but correctly owned repository must remain
    # cleanable.
    if not _s3_cleanup_owner_verified(task):
        _prepare_s3_cleanup_ownership(repository)
        _persist_s3_cleanup_owner_verified(task)
    else:
        # A cached task flag never authorizes a later destructive attempt.
        verify_s3_repository_deletion_ownership(repository)

    agent = _select_s3_cleanup_agent(repository_task)
    attempted = _s3_cleanup_agent_attempted(task)
    if agent is not None and not attempted:
        payload = _s3_cleanup_repository_payload(repository)
        try:
            operation = resolve_or_dispatch_repository_agent_operation(
                repository_task=repository_task,
                node=agent,
                payload={
                    "operation_type": repository_task.operation_type,
                    "cleanup_scope": "managed_repository",
                    "delete_bucket_if_empty": repository.s3_bucket_mode
                    == Repository.S3BucketMode.NEW,
                    "repository": payload,
                },
                persisted_payload={
                    "repository_id": repository.id,
                    "operation_type": repository_task.operation_type,
                    "executor": "agent",
                },
                correlation_type="repository_cleanup",
                timeout_seconds=21600,
                allow_dispatch=allow_dispatch,
            )
        except RepositoryAgentOperationStateUnknown:
            # The remote outcome is not provably known. Never start a second
            # destructive executor that could race the original Agent.
            raise
        except RepositoryAgentOperationError as exc:
            result = exc.result
            if result.get("failure_class") == "ownership":
                raise ValidationError(
                    result.get("error")
                    or str(exc)
                    or "S3 repository ownership could not be verified."
                ) from exc
            _persist_s3_cleanup_agent_attempted(task, result=result)
        else:
            if operation.waiting:
                return operation
            result = _validated_s3_agent_cleanup_result(operation.result)
            _remove_controller_repository_state(repository.id)
            result.setdefault("executor", "agent")
            return result

    # Agent was unavailable or failed without an ownership signal. Re-read the
    # marker before Controller fallback; partial Agent work is therefore never
    # turned into an unscoped delete.
    verify_s3_repository_deletion_ownership(repository)
    config = sanitize_repository_config(repository.config)
    secrets_payload = resolve_repository_secrets(repository)
    s3_args = dict(
        endpoint=repository_control_endpoint(config),
        region=str(config.get("region") or ""),
        bucket=str(repository.s3_bucket or ""),
        access_key_id=str(config.get("access_key_id") or ""),
        secret_access_key=str(secrets_payload.get("secret_access_key") or ""),
        session_token=str(secrets_payload.get("session_token") or ""),
        s3_url_style=normalize_s3_url_style(
            config.get("s3_url_style"), platform=repository.s3_platform
        ),
        use_tls=config.get("use_tls") is not False,
    )
    ownership_marker_key, ownership_marker = s3_repository_ownership_marker(repository)
    result = delete_s3_prefix(
        **s3_args,
        prefix=str(config.get("prefix") or ""),
        ownership_marker_key=ownership_marker_key,
        ownership_marker=ownership_marker,
    )
    if repository.s3_bucket_mode == Repository.S3BucketMode.NEW:
        bucket_cleanup = delete_s3_bucket_if_empty(**s3_args)
    else:
        bucket_cleanup = {
            "bucket": str(repository.s3_bucket or ""),
            "status": "skipped_existing_bucket",
            "reason": "bucket_not_created_for_repository",
        }
    _remove_controller_repository_state(repository.id)
    return {
        "physical_cleanup": "deleted",
        "scope": "s3_prefix",
        "executor": "controller",
        **result,
        "bucket_cleanup": bucket_cleanup,
    }


def _validated_s3_agent_cleanup_result(result_payload: object) -> dict[str, Any]:
    """Validate the Agent's terminal attestation before finalizing cleanup."""
    if not isinstance(result_payload, dict):
        raise RepositoryAgentOperationStateUnknown(
            "S3 Agent cleanup returned an invalid terminal result."
        )
    result = dict(result_payload)
    if not (
        result.get("ownership_verified") is True
        and result.get("cleanup_complete") is True
        and result.get("physical_cleanup") == "deleted"
        and result.get("scope") == "s3_prefix"
    ):
        raise RepositoryAgentOperationStateUnknown(
            "S3 Agent cleanup did not provide a complete deletion attestation."
        )
    return result


def _prepare_s3_cleanup_ownership(repository: Repository) -> None:
    """Verify the marker, adopting only a proven legacy Kopia repository."""
    try:
        verify_s3_repository_deletion_ownership(repository)
    except RepositoryOwnershipMarkerMissingError:
        # Legacy repositories predate the ownership marker. The normal health
        # path proves Kopia access before writing and verifying that marker.
        # A repository that previously had a verified marker is rejected by
        # check_s3_repository and is never silently re-adopted.
        try:
            check_s3_repository(repository)
        except RepositoryInitializationError as exc:
            raise ValidationError(str(exc)) from exc


def _s3_cleanup_repository_payload(repository: Repository) -> dict[str, Any]:
    config = sanitize_repository_config(repository.config)
    secrets_payload = resolve_repository_secrets(repository)
    return {
        "id": repository.id,
        "type": Repository.Type.S3,
        "platform": str(repository.s3_platform or "").strip(),
        "bucket": str(repository.s3_bucket or "").strip(),
        "region": str(config.get("region") or "").strip(),
        "endpoint": repository_data_endpoint(config),
        "prefix": str(config.get("prefix") or "").strip(),
        "access_key_id": str(config.get("access_key_id") or "").strip(),
        "secret_access_key": str(
            secrets_payload.get("secret_access_key") or ""
        ).strip(),
        "session_token": str(secrets_payload.get("session_token") or "").strip(),
        "use_tls": config.get("use_tls") is not False,
        "s3_url_style": normalize_s3_url_style(
            config.get("s3_url_style"), platform=repository.s3_platform
        ),
        "ownership": ownership_payload_for_node(repository),
    }


def _select_s3_cleanup_agent(repository_task: RepositoryTask) -> Node | None:
    repository = repository_task.repository
    payload = _task_payload(repository_task.task)
    selected_id = _positive_int(payload.get(_S3_CLEANUP_AGENT_NODE_ID_KEY))
    candidates = list(
        Node.objects.filter(
            organization_id=repository.organization_id,
            status=Node.Status.ACTIVE,
            availability=Node.Availability.ONLINE,
            role__in=[Node.Role.AGENT, Node.Role.PROXY],
            is_deleted=False,
        )
    )
    eligible = [
        node
        for node in candidates
        if _node_has_s3_cleanup(node, platform=repository.s3_platform)
    ]
    if selected_id:
        selected_any = Node.objects.filter(
            id=selected_id,
            organization_id=repository.organization_id,
            is_deleted=False,
        ).first()
        if repository_task.remote_task_id and selected_any is not None:
            return selected_any
        selected = next((node for node in eligible if node.id == selected_id), None)
        if selected is not None:
            return selected
        # One lifecycle attempt uses at most one Agent. Do not fan the same
        # destructive request out to a second node after selection.
        return None

    historical_ids = list(
        NodeTask.objects.filter(
            organization_id=repository.organization_id,
            kind="repository.operation",
        )
        .filter(
            Q(payload__repository_id=repository.id)
            | Q(payload__repository_id=str(repository.id))
        )
        .order_by("-created_at")
        .values_list("node_id", flat=True)[:20]
    )
    for node_id in historical_ids:
        node = next((item for item in eligible if item.id == node_id), None)
        if node is not None:
            _persist_s3_cleanup_agent_node(repository_task.task, node.id)
            return node
    if not eligible:
        return None
    eligible.sort(key=lambda node: (node.role != Node.Role.AGENT, node.id))
    _persist_s3_cleanup_agent_node(repository_task.task, eligible[0].id)
    return eligible[0]


def _node_has_s3_cleanup(node: Node, *, platform: str = "") -> bool:
    capabilities = node_capabilities(node)
    if str(platform or "").strip().lower() == Repository.S3Platform.ALIYUN:
        return "repository_cleanup_s3_md5_v2" in capabilities
    return (
        "repository_cleanup_s3_v1" in capabilities
        or "repository_cleanup_s3_md5_v2" in capabilities
    )


def _task_payload(task: Task) -> dict[str, Any]:
    return task.request_payload if isinstance(task.request_payload, dict) else {}


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _persist_s3_cleanup_agent_node(task: Task, node_id: int) -> None:
    payload = dict(_task_payload(task))
    if payload.get(_S3_CLEANUP_AGENT_NODE_ID_KEY) == node_id:
        return
    payload[_S3_CLEANUP_AGENT_NODE_ID_KEY] = node_id
    task.request_payload = payload
    task.save(update_fields=["request_payload", "updated_at"])


def _s3_cleanup_agent_attempted(task: Task) -> bool:
    return _task_payload(task).get(_S3_CLEANUP_AGENT_ATTEMPTED_KEY) is True


def _persist_s3_cleanup_agent_attempted(task: Task, *, result: dict[str, Any]) -> None:
    payload = dict(_task_payload(task))
    payload[_S3_CLEANUP_AGENT_ATTEMPTED_KEY] = True
    payload["s3_cleanup_agent_result"] = {
        "failure_class": str(result.get("failure_class") or "storage"),
        "cleanup_complete": bool(result.get("cleanup_complete")),
    }
    task.request_payload = payload
    task.save(update_fields=["request_payload", "updated_at"])


def _inherit_cleanup_owner_verification(
    repository_task: RepositoryTask,
) -> None:
    """Carry durable ownership proof into a retry for the same Claim generation."""
    current_payload = (
        repository_task.task.request_payload
        if isinstance(repository_task.task.request_payload, dict)
        else {}
    )
    current_plan = current_payload.get("cleanup_plan")
    current_claim_ids = (
        current_plan.get("location_claim_ids")
        if isinstance(current_plan, dict)
        else None
    )
    if not isinstance(current_claim_ids, list) or not current_claim_ids:
        return
    predecessors = (
        RepositoryTask.objects.filter(
            repository_id=repository_task.repository_id,
            operation_type=repository_task.operation_type,
            execution_target_id=repository_task.execution_target_id,
        )
        .exclude(pk=repository_task.pk)
        .select_related("task")
    )

    def has_matching_proof(key: str) -> bool:
        for predecessor in predecessors.filter(
            **{f"task__request_payload__{key}": True},
        ):
            payload = (
                predecessor.task.request_payload
                if isinstance(predecessor.task.request_payload, dict)
                else {}
            )
            plan = payload.get("cleanup_plan")
            claim_ids = (
                plan.get("location_claim_ids") if isinstance(plan, dict) else None
            )
            if claim_ids == current_claim_ids:
                return True
        return False

    if (
        repository_task.repository.repo_type == Repository.Type.S3
        and has_matching_proof(_S3_CLEANUP_OWNER_VERIFIED_KEY)
    ):
        _persist_s3_cleanup_owner_verified(repository_task.task)
    if has_matching_proof(_AGENT_CLEANUP_OWNER_VERIFIED_KEY):
        _persist_agent_cleanup_owner_verified(repository_task.task)


def _agent_cleanup_owner_verified(task: Task) -> bool:
    payload = task.request_payload if isinstance(task.request_payload, dict) else {}
    return payload.get(_AGENT_CLEANUP_OWNER_VERIFIED_KEY) is True


def _persist_agent_cleanup_owner_verified(task: Task) -> None:
    payload = dict(task.request_payload or {})
    if payload.get(_AGENT_CLEANUP_OWNER_VERIFIED_KEY) is True:
        return
    payload[_AGENT_CLEANUP_OWNER_VERIFIED_KEY] = True
    task.request_payload = payload
    task.save(update_fields=["request_payload", "updated_at"])


def _s3_cleanup_owner_verified(task: Task) -> bool:
    payload = task.request_payload if isinstance(task.request_payload, dict) else {}
    return payload.get(_S3_CLEANUP_OWNER_VERIFIED_KEY) is True


def _persist_s3_cleanup_owner_verified(task: Task) -> None:
    payload = dict(task.request_payload or {})
    if payload.get(_S3_CLEANUP_OWNER_VERIFIED_KEY) is True:
        return
    payload[_S3_CLEANUP_OWNER_VERIFIED_KEY] = True
    task.request_payload = payload
    task.save(update_fields=["request_payload", "updated_at"])


def _execute_direct_nas_repository_cleanup(
    repository_task: RepositoryTask,
) -> dict[str, Any]:
    """Advance every historical Direct NAS Agent target under one parent."""
    repository = repository_task.repository
    targets = [
        target for target in _ensure_cleanup_targets(repository) if target.is_active
    ]
    if not targets:
        retained_claims = repository.location_claims.filter(
            state__in=[
                RepositoryLocationClaim.State.INITIALIZING,
                RepositoryLocationClaim.State.OWNED,
                RepositoryLocationClaim.State.RESIDUAL,
            ],
        )
        if retained_claims.exists():
            return {
                "physical_cleanup": "retained_unverified",
                "scope": "direct_nas_targets",
                "target_cleanup_tasks": [],
                "cleanup_complete": False,
                "cleanup_failures": [
                    {
                        "code": "REPOSITORY_OWNERSHIP_UNVERIFIED",
                        "detail": (
                            "A previous direct NAS backup source setup left repository "
                            "data whose ownership could not be verified. The data was retained."
                        ),
                    }
                ],
                "retained_resources": [
                    f"repository_location_claim:{claim.id}"
                    for claim in retained_claims.order_by("id")
                ],
            }
        return {
            "physical_cleanup": "already_absent",
            "scope": "direct_nas_targets",
            "target_cleanup_tasks": [],
        }

    waiting = False
    cleanup_complete = True
    cleanup_failures: list[dict[str, Any]] = []
    retained_resources: list[str] = []
    task_payloads: list[dict[str, Any]] = []
    for target in targets:
        child = create_direct_nas_target_cleanup_task(
            repository=repository,
            target_id=target.id,
            triggered_by_task=repository_task.task,
            requested_by=_repository_task_user(repository_task),
            force=repository_task.force,
            dispatch=False,
        )
        run_repository_cleanup_task(repository_task_id=child.id)
        child.task.refresh_from_db()
        payload = repository_cleanup_task_payload(child)
        task_payloads.append(payload)
        if child.task.status in ACTIVE_TASK_STATUSES:
            waiting = True
            continue
        if child.task.status != Task.Status.SUCCESS:
            if child.task.error_code == CONTROL_PLANE_RESTART_INTERRUPTED:
                raise RepositoryAgentOperationStateUnknown(child.task.error_message)
            raise ValidationError(
                child.task.error_message
                or f"Direct NAS target {target.target_key} cleanup failed."
            )
        child_result = (
            dict(child.task.result_payload or {})
            if isinstance(child.task.result_payload, dict)
            else {}
        )
        if not bool(child_result.get("cleanup_complete", True)):
            cleanup_complete = False
            cleanup_failures.extend(child_result.get("cleanup_failures") or [])
            retained_resources.extend(child_result.get("retained_resources") or [])

    retained_claims = repository.location_claims.filter(
        state__in=[
            RepositoryLocationClaim.State.INITIALIZING,
            RepositoryLocationClaim.State.OWNED,
            RepositoryLocationClaim.State.RESIDUAL,
        ],
    )
    if retained_claims.exists():
        cleanup_complete = False
        cleanup_failures.append(
            {
                "code": "REPOSITORY_OWNERSHIP_UNVERIFIED",
                "detail": (
                    "Repository data left by one or more direct NAS backup source "
                    "connections could not be verified and was retained."
                ),
            }
        )
        retained_resources.extend(
            f"repository_location_claim:{claim.id}"
            for claim in retained_claims.order_by("id")
        )

    if waiting:
        return {
            "waiting": True,
            "scope": "direct_nas_targets",
            "target_cleanup_tasks": task_payloads,
        }
    return {
        "physical_cleanup": ("deleted" if cleanup_complete else "partially_deleted"),
        "scope": "direct_nas_targets",
        "target_cleanup_tasks": task_payloads,
        "cleanup_complete": cleanup_complete,
        "cleanup_failures": cleanup_failures,
        "retained_resources": retained_resources,
    }


def _apply_cleanup_success(
    *,
    repository_task_id: int,
    cleanup_complete: bool,
    cleanup_result: str | None = None,
) -> None:
    with transaction.atomic():
        repository_task = (
            RepositoryTask.objects.select_for_update()
            .select_related("task", "repository")
            .get(pk=repository_task_id)
        )
        target = (
            RepositoryExecutionTarget.objects.select_for_update().get(
                pk=repository_task.execution_target_id
            )
            if repository_task.execution_target_id
            else None
        )
        repository = repository_task.repository
        if (
            repository_task.operation_type
            == RepositoryTask.OperationType.CLEANUP_TARGET
        ):
            if target is not None:
                task_payload = (
                    repository_task.task.request_payload
                    if isinstance(repository_task.task.request_payload, dict)
                    else {}
                )
                defer_recovery_release = bool(
                    task_payload.get("failed_provisioning_recovery") is True
                )
                if (
                    cleanup_complete
                    and cleanup_result != Repository.CleanupResult.PRESERVED
                    and not defer_recovery_release
                ):
                    release_repository_location(
                        repository,
                        owner_node_id=target.owner_node_id,
                        repository_subdir=target.repository_subdir,
                    )
                else:
                    mark_repository_location_residual(
                        repository,
                        owner_node_id=target.owner_node_id,
                        repository_subdir=target.repository_subdir,
                    )
                target.is_active = False
                target.save(update_fields=["is_active", "updated_at"])
                RepositoryUsageShard.objects.filter(
                    organization_id=repository.organization_id,
                    repository_id=repository.id,
                    node_id=target.owner_node_id,
                    repository_subdir=target.repository_subdir,
                ).update(is_active=False)
        else:
            if retains_unverified_data(repository_task.task):
                preflight = repository_cleanup_preflight(
                    repository=repository,
                    ignored_task_ids=[repository_task.task_id],
                    retain_unverified_data=True,
                )
                if not preflight["allowed"]:
                    raise RepositoryCleanupBlocked(preflight)
            if repository_task.force:
                # Do not release a location while another task could still
                # write to it. The current cleanup task is the only exception.
                blockers = repository_active_task_blockers(
                    repository=repository,
                    ignored_task_ids=[repository_task.task_id],
                )
                if blockers:
                    raise RepositoryCleanupBlocked(
                        {"allowed": False, "blockers": blockers}
                    )
                if _active_automatic_repository_health_probes(
                    repository=repository
                ) or _controller_repository_health_probe_active(repository=repository):
                    raise ValidationError(
                        "Repository health checks must finish before location release."
                    )
            if repository_task.force or (
                cleanup_complete
                and cleanup_result != Repository.CleanupResult.PRESERVED
            ):
                release_repository_location(repository)
            else:
                mark_repository_location_residual(repository)
            _tombstone_repository(
                repository=repository,
                cleanup_complete=cleanup_complete,
                cleanup_result=cleanup_result,
            )


def _finalize_cleanup_task(*, repository_task_id: int) -> None:
    with transaction.atomic():
        repository_task = (
            RepositoryTask.objects.select_for_update()
            .select_related("task", "repository")
            .get(pk=repository_task_id)
        )
        task = repository_task.task
        target = (
            RepositoryExecutionTarget.objects.select_for_update().get(
                pk=repository_task.execution_target_id
            )
            if repository_task.execution_target_id
            else None
        )
        if (
            target
            and target.active_task_id == task.id
            and task.status
            in {
                Task.Status.SUCCESS,
                Task.Status.FAILED,
                Task.Status.CANCELLED,
                Task.Status.TIMEOUT,
            }
        ):
            target.active_task = None
            if task.status == Task.Status.SUCCESS:
                target.is_active = False
            target.save(update_fields=["active_task", "is_active", "updated_at"])

        repository = repository_task.repository
        task_result = (
            task.result_payload if isinstance(task.result_payload, dict) else {}
        )
        if task.status == Task.Status.SUCCESS:
            audit_result = (
                AuditResult.PARTIAL
                if repository_task.force or task_result.get("cleanup_complete") is False
                else AuditResult.SUCCESS
            )
        else:
            if (
                repository_task.operation_type
                == RepositoryTask.OperationType.CLEANUP_REPOSITORY
            ):
                repository.status = Repository.Status.REMOVE_FAILED
                repository.save(update_fields=["status", "updated_at"])
            audit_result = AuditResult.FAILURE
        _write_cleanup_audit(
            repository_task=repository_task,
            user=_repository_task_user(repository_task),
            result=audit_result,
            details=(
                f"{repository_task.operation_type} finished with task status {task.status}; "
                f"physical_cleanup={task_result.get('physical_cleanup') or 'unknown'}"
            ),
        )
        triggered_task = (
            Task.objects.filter(pk=repository_task.triggered_by_task_id).first()
            if repository_task.triggered_by_task_id
            else None
        )
        if (
            triggered_task is not None
            and triggered_task.task_type == Task.Type.SOURCE_UNREGISTER
            and triggered_task.status in ACTIVE_TASK_STATUSES
            and task.status
            in {
                Task.Status.SUCCESS,
                Task.Status.FAILED,
                Task.Status.CANCELLED,
                Task.Status.TIMEOUT,
            }
        ):
            triggered_task_id = int(triggered_task.id)

            def queue_source_unregister_advance() -> None:
                from apps.source.tasks.source_unregister import (
                    queue_source_unregister_task,
                )

                queue_source_unregister_task(
                    task_id=triggered_task_id,
                    countdown_seconds=1,
                )

            transaction.on_commit(queue_source_unregister_advance)
        elif (
            triggered_task is not None
            and triggered_task.task_type == Task.Type.REPOSITORY_OPERATION
            and triggered_task.status in ACTIVE_TASK_STATUSES
            and task.status
            in {
                Task.Status.SUCCESS,
                Task.Status.FAILED,
                Task.Status.CANCELLED,
                Task.Status.TIMEOUT,
            }
        ):
            parent = RepositoryTask.objects.filter(task=triggered_task).first()
            if parent is not None:
                parent_id = int(parent.id)

                def queue_repository_parent_advance() -> None:
                    from apps.storage.tasks import execute_repository_operation

                    execute_repository_operation.apply_async(
                        kwargs={"repository_task_id": parent_id},
                        countdown=1,
                    )

                transaction.on_commit(queue_repository_parent_advance)


def _tombstone_repository(
    *,
    repository: Repository,
    cleanup_complete: bool,
    cleanup_result: str | None = None,
) -> None:
    credential_id = repository.credential_id
    repository.status = Repository.Status.REMOVED
    repository.health = Repository.Health.OFFLINE
    repository.removed_at = timezone.now()
    repository.cleanup_result = cleanup_result or (
        Repository.CleanupResult.DELETED
        if cleanup_complete
        else Repository.CleanupResult.FORCE_SKIPPED
    )
    repository.config = sanitize_repository_config(repository.config)
    repository.credential_id = None
    repository.save(
        update_fields=[
            "status",
            "health",
            "removed_at",
            "cleanup_result",
            "config",
            "credential_id",
            "updated_at",
        ]
    )
    if repository.cleanup_result == Repository.CleanupResult.DELETED:
        from .repository_write_budget import release_deleted_budget

        release_deleted_budget(repository)
    RepositoryExecutionTarget.objects.filter(repository=repository).update(
        is_active=False, active_task=None
    )
    RepositoryUsageShard.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    ).update(is_active=False)
    if (
        credential_id
        and not Repository.objects.filter(
            organization_id=repository.organization_id,
            credential_id=credential_id,
        ).exists()
    ):
        Credential.objects.filter(
            organization_id=repository.organization_id,
            id=credential_id,
        ).delete()
    purge_model = apps.get_model("source", "BackupSourceRepositoryPurgePending")
    purge_model.objects.filter(
        organization_id=repository.organization_id,
        repository_id=repository.id,
    ).delete()


def _set_cleanup_step(task: Task, step_name: str, status: str, progress: int) -> None:
    from apps.storage.services.internal.repository_operations import set_task_step

    task.refresh_from_db(fields=["current_step", "progress"])
    set_task_step(task, step_name, status=status, progress=progress)


def _cleanup_target_payloads(
    *,
    repository: Repository,
    targets: list[RepositoryExecutionTarget],
) -> list[dict[str, Any]]:
    nodes = {
        node.id: node
        for node in Node.objects.filter(
            organization_id=repository.organization_id,
            id__in=[target.owner_node_id for target in targets if target.owner_node_id],
            is_deleted=False,
        )
    }
    return [
        {
            "id": target.id,
            "target_key": target.target_key,
            "repository_subdir": target.repository_subdir,
            "owner_type": target.owner_type,
            "owner_node_id": target.owner_node_id,
            "owner_node_name": nodes[target.owner_node_id].name
            if target.owner_node_id in nodes
            else "",
            "owner_online": (
                nodes[target.owner_node_id].availability == Node.Availability.ONLINE
                if target.owner_node_id in nodes
                else target.owner_type == RepositoryExecutionTarget.OwnerType.CONTROLLER
            ),
            "is_active": target.is_active,
        }
        for target in targets
    ]


def _dispatch_cleanup_task(repository_task_id: int) -> None:
    from apps.storage.tasks import execute_repository_operation

    execute_repository_operation.apply_async(
        kwargs={"repository_task_id": repository_task_id}
    )


def _remove_controller_repository_state(repository_id: int) -> None:
    base_dir = Path(os.environ.get("HFL_KOPIA_CONFIG_DIR", "/tmp/hfl-kopia")) / str(
        repository_id
    )
    shutil.rmtree(base_dir, ignore_errors=True)


def _cleanup_error_code(exc: Exception) -> str:
    if isinstance(exc, RepositoryCleanupBlocked):
        return "REPOSITORY_CLEANUP_BLOCKED"
    if isinstance(exc, TimeoutError):
        return "REPOSITORY_CLEANUP_TIMEOUT"
    if isinstance(exc, S3ClientError):
        return "REPOSITORY_S3_CLEANUP_FAILED"
    if isinstance(exc, ValidationError):
        return "REPOSITORY_CLEANUP_INVALID"
    return "REPOSITORY_CLEANUP_FAILED"


def _cleanup_exception_message(exc: Exception) -> str:
    if isinstance(exc, RepositoryCleanupBlocked):
        details = [
            str(item.get("detail") or item.get("code") or "")
            for item in exc.preflight.get("blockers", [])
            if isinstance(item, dict)
        ]
        return (
            "; ".join(item for item in details if item)
            or "Repository cleanup is blocked."
        )
    if isinstance(exc, ValidationError):
        messages = list(getattr(exc, "messages", []) or [])
        if messages:
            return "; ".join(str(item) for item in messages)
    return str(exc)


def _is_unmounted_nas_cleanup(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("physical_cleanup") != "skipped_unmounted":
        return False
    failures = result.get("cleanup_failures")
    if not isinstance(failures, list) or not failures:
        return False
    return all(
        isinstance(item, dict) and item.get("code") == "NAS_NOT_MOUNTED"
        for item in failures
    )


def _retained_repository_resources(
    repository_task: RepositoryTask,
) -> list[str]:
    """Return stable, non-secret residue identifiers for Force Cleanup."""
    repository = repository_task.repository
    target = repository_task.execution_target
    if target is not None:
        resources = [f"repository_target:{target.target_key}"]
    elif repository.repo_type == Repository.Type.S3:
        resources = [f"s3_prefix:repository-{repository.id}"]
    else:
        resources = [f"repository:{repository.id}"]
    resources.extend(
        f"repository_location_claim:{claim_id}"
        for claim_id in repository.location_claims.filter(
            state__in=ACTIVE_CLAIM_STATES,
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    return resources


def _repository_secret_values(repository: Repository) -> list[str]:
    try:
        secrets_payload = resolve_repository_secrets(repository)
    except Exception:
        secrets_payload = {}
    return secret_values_for_scrub(repository, secrets_payload)


def _owner_identity(node_id: int | None) -> str:
    return (
        f"hfl-maintenance@node-{node_id}" if node_id else "hfl-maintenance@controller"
    )


def _repository_task_user(repository_task: RepositoryTask):
    if not repository_task.requested_by_id:
        return None
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(pk=repository_task.requested_by_id).first()


def _write_cleanup_audit(
    *,
    repository_task: RepositoryTask,
    user,
    result: str,
    details: str,
) -> None:
    organization = Organization.objects.filter(
        pk=repository_task.repository.organization_id
    ).first()
    if organization is None:
        return
    task = repository_task.task
    write_audit_log(
        organization=organization,
        user=user,
        action=AuditAction.DELETE,
        resource_type=AuditResourceType.REPOSITORY,
        resource_id=str(repository_task.repository_id),
        resource_name=repository_task.repository.name,
        correlation_id=str(task.task_uuid),
        details=details,
        result=result,
        error_code=str(task.error_code or ""),
        error_message=str(task.error_message or ""),
        metadata={
            "task_uuid": str(task.task_uuid),
            "operation_type": repository_task.operation_type,
            "force": repository_task.force,
            "retain_unverified_data": retains_unverified_data(task),
            "target_id": repository_task.execution_target_id,
            "triggered_by_task_uuid": (
                str(repository_task.triggered_by_task.task_uuid)
                if repository_task.triggered_by_task_id
                else None
            ),
        },
    )


__all__ = [
    "RepositoryCleanupBlocked",
    "create_direct_nas_target_cleanup_task",
    "create_repository_cleanup_task",
    "direct_nas_cleanup_target_ids",
    "repository_cleanup_preflight",
    "repository_active_task_blockers",
    "repository_cleanup_task_payload",
    "run_repository_cleanup_task",
]
