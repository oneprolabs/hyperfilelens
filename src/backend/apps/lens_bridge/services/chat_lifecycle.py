"""Chat lifecycle — each Chat owns one session and may share prepared resources."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid as uuid_lib
from datetime import timedelta
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http_status
from rest_framework.exceptions import APIException, ValidationError

from apps.iam.models import Organization
from apps.lens_bridge.models import (
    LensAssistantLink,
    LensChatBinding,
    LensGatewayChatSlot,
    LensGatewayLink,
    LensKnowledgeSource,
    LensSessionLink,
    LensWorkspaceBinding,
)
from apps.lens_bridge.services import (
    assistant_access,
    chat_user_provisioning,
    gateway_chat_queue,
    ingest_policy,
    knowledge_source_sync,
    platform_lens,
    provisioning,
    sl_client,
    teardown_blocking,
)
from apps.lens_bridge.services.chat_binding import _grant_assistant_to_chat_user
from apps.lens_bridge.services.chat_lifecycle_errors import (
    lifecycle_error_state_from_exception,
)
from apps.lens_bridge.services.teardown_claims import (
    PROVISION_CLAIM_TTL_SECONDS,
    TEARDOWN_CLAIM_TTL_SECONDS,
    next_retry_at,
)
from apps.protection.models import (
    BackupConfig,
    BackupSourceSnapshot,
    BackupSourceSnapshotDirectory,
)
from apps.storage.services.internal.repository_workload import (
    RepositoryWorkload,
    lock_repositories_for_workload,
    validate_repositories_for_workload,
)
from apps.protection.services.source_identity import resolve_source_display_name
from apps.protection.services.snapshot_usage import (
    acquire_snapshot_usage,
    release_chat_usage,
)

logger = logging.getLogger(__name__)

_ASSISTANT_CREATE_OPERATION = "assistant_create"
_SESSION_CREATE_OPERATION = "session_create"
_TEARDOWN_INTENT_DELETE = "delete_session"
_TEARDOWN_INTENT_RESET_FOR_RETRY = "reset_for_retry"
_PROVISION_TRANSIENT_RETRY_BASE_SECONDS = 15
_PROVISION_TRANSIENT_RETRY_MAX_SECONDS = 300
_SCOPE_TASK_STATE_KEY = "scope_resolution"
_REUSE_RESOURCE_STATE_KEY = "reuse_existing_resources"
_SHARED_SESSION_ONLY_STATE_KEY = "shared_session_only"
_MAX_BIGINT = 2**63 - 1
_MIN_BIGINT = -(2**63)


def private_chat_force_delete_reason(link: LensSessionLink) -> str:
    """Return why a private Chat cannot be detached without remote cleanup.

    An online Gateway needs durable stop evidence from the normal teardown,
    not a stale ``STARTED``/``REVOKED`` status or a UI-provided assertion.
    """

    now = timezone.now()

    def _claim_is_live(token: Any, claimed_at: Any, ttl_seconds: int) -> bool:
        if token is None:
            return False
        # Claims are considered live by their timestamp, matching the normal
        # worker claim rules. A malformed legacy token without a timestamp
        # must not block force deletion forever.
        if claimed_at is None:
            return False
        return claimed_at > now - timedelta(seconds=ttl_seconds)

    if (
        link.gateway_link_id is None
        or link.gateway_link.scope == LensGatewayLink.GatewayScope.PLATFORM
    ):
        return "private_gateway_required"
    if (
        link.lifecycle_status != LensSessionLink.LifecycleStatus.DELETING
        or link.cleanup_intent != LensSessionLink.CleanupIntent.DELETE_SESSION
        or link.cleanup_status
        not in {
            LensSessionLink.CleanupStatus.PENDING,
            LensSessionLink.CleanupStatus.RUNNING,
            LensSessionLink.CleanupStatus.BLOCKED,
        }
        or link.knowledge_source_id is None
    ):
        return "deletion_not_ready"
    if (
        _claim_is_live(
            link.provision_claim_token,
            link.provision_claimed_at,
            PROVISION_CLAIM_TTL_SECONDS,
        )
        or _claim_is_live(
            link.teardown_claim_token,
            link.teardown_claimed_at,
            TEARDOWN_CLAIM_TTL_SECONDS,
        )
    ):
        return "active_cleanup_lease"
    knowledge_source = link.knowledge_source
    if (
        knowledge_source is None
        or knowledge_source.lifecycle_status
        not in {
            LensKnowledgeSource.LifecycleStatus.READY,
            LensKnowledgeSource.LifecycleStatus.DELETING,
        }
        or _claim_is_live(
            knowledge_source.teardown_claim_token,
            knowledge_source.teardown_claimed_at,
            TEARDOWN_CLAIM_TTL_SECONDS,
        )
        or _claim_is_live(
            knowledge_source.sync_claim_token,
            knowledge_source.sync_claimed_at,
            knowledge_source_sync.SYNC_CLAIM_TTL_SECONDS,
        )
    ):
        return "active_cleanup_lease"
    if knowledge_source.session_links.exclude(pk=link.pk).exclude(
        lifecycle_status=LensSessionLink.LifecycleStatus.DELETED
    ).exists():
        return "workspace_shared_with_another_chat"
    if (knowledge_source.teardown_state_json or {}).get("shared_chat_resources"):
        session_operation = (link.provision_state_json or {}).get(
            _SESSION_CREATE_OPERATION
        ) or {}
        if (
            link.sl_session_uuid is not None
            or _late_remote_uuids(link, "session")
            or (link.teardown_state_json or {}).get("delete_session", {}).get(
                "status"
            )
            != "success"
            or (
                session_operation
                and session_operation.get("status")
                not in {"compensated", "not_created"}
            )
        ):
            return "shared_session_cleanup_unconfirmed"
    try:
        binding = knowledge_source.workspace_binding
    except LensWorkspaceBinding.DoesNotExist:
        return "workspace_binding_missing"
    if (
        binding.workspace_kind != LensWorkspaceBinding.WorkspaceKind.MANAGED_RESTORE
        or binding.state == LensWorkspaceBinding.State.DELETED
    ):
        return "workspace_not_force_deletable"
    from apps.node.services.internal.node_registry import agent_ws_routable

    if not agent_ws_routable(agent_id=link.gateway_link.gateway_id):
        return "safe_force_cleanup_available"

    if link.active_run_uuid or (
        (link.teardown_state_json or {}).get("cancel_run") or {}
    ).get("status") == "warning":
        return "active_run"
    state = knowledge_source.teardown_state_json or {}
    if teardown_blocking.is_safety_blocking(state):
        return "remote_task_state_unknown"
    restore_status = (state.get("cancel_chat_restore") or {}).get("status")
    conversion_status = (state.get("cancel_conversion") or {}).get("status")
    if restore_status != "success":
        return "restore_still_running"
    if conversion_status != "success":
        return "conversion_still_running"
    return "safe_force_cleanup_available"


def can_force_delete_private_chat(link: LensSessionLink) -> bool:
    """Return whether explicit Force Cleanup is safe for this private Chat."""

    return private_chat_force_delete_reason(link) == "safe_force_cleanup_available"


class ChatProvisionLeaseLostError(RuntimeError):
    """Raised when provisioning no longer owns the Chat lifecycle lease."""


class ChatTeardownIncompleteError(RuntimeError):
    """Raised after durable teardown state is saved so Celery retries it."""


class ChatCreateIdempotencyConflict(APIException):
    """Raised when an idempotency key is reused for another Chat request."""

    status_code = http_status.HTTP_409_CONFLICT
    default_detail = "The chat request key was already used with different data."
    default_code = "chat_create_idempotency_conflict"


def _acquire_chat_snapshot_usage(
    *, organization_id: int, snapshot_id: int, session_link_id: int
) -> None:
    try:
        acquire_snapshot_usage(
            organization_id=organization_id,
            snapshot_id=snapshot_id,
            consumer_type="chat",
            consumer_id=session_link_id,
        )
    except DjangoValidationError as exc:
        detail = exc.message_dict if hasattr(exc, "message_dict") else exc.messages
        raise ValidationError(detail=detail) from exc


def _chat_create_request_identity(
    *,
    backup_config_id: int,
    backup_source_snapshot_id: int,
    source_scopes: list[dict[str, Any]],
    gateway_mode: str,
    gateway_link_id: int | None,
    title: str | None,
    analysis_type: str | None = None,
    analysis_mode: str | None = None,
    agent_model_ref: str | uuid_lib.UUID | None = None,
    auto_update_enabled: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Return a stable request hash and normalized user-selected scopes."""

    from apps.subscription.services.quota import normalize_scope_path

    request_scopes: list[dict[str, Any]] = []
    for index, scope in enumerate(source_scopes):
        raw_path = str(scope.get("source_path") or "").strip()
        try:
            directory_id = int(scope.get("backup_snapshot_directory_id"))
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                {"source_scopes": {index: "Select a valid file or directory."}}
            ) from exc
        if not raw_path or directory_id <= 0:
            raise ValidationError(
                {"source_scopes": {index: "Select a valid file or directory."}}
            )
        selected_path = normalize_scope_path(raw_path)
        request_scopes.append(
            {
                "source_path": selected_path,
                "backup_snapshot_directory_id": directory_id,
            }
        )
    deduplicated_scopes: list[dict[str, Any]] = []
    for candidate in request_scopes:
        directory_id = candidate["backup_snapshot_directory_id"]
        candidate_path = candidate["source_path"]
        covered = False
        retained: list[dict[str, Any]] = []
        for existing in deduplicated_scopes:
            if existing["backup_snapshot_directory_id"] != directory_id:
                retained.append(existing)
                continue
            existing_path = existing["source_path"]
            if candidate_path == existing_path or candidate_path.startswith(
                f"{existing_path.rstrip('/')}/"
            ):
                covered = True
                retained.append(existing)
                continue
            if existing_path.startswith(f"{candidate_path.rstrip('/')}/"):
                continue
            retained.append(existing)
        if not covered:
            retained.append(candidate)
        deduplicated_scopes = retained
    request_scopes = deduplicated_scopes
    if not request_scopes:
        raise ValidationError({"source_scopes": "Select at least one file or folder."})

    canonical_request = {
        "backup_config_id": int(backup_config_id),
        "backup_source_snapshot_id": int(backup_source_snapshot_id),
        "source_scopes": request_scopes,
        "gateway_mode": str(gateway_mode),
        "gateway_link_id": (
            int(gateway_link_id) if gateway_link_id is not None else None
        ),
        "title": str(title or "").strip(),
    }
    # Keep omitted optional fields out of the identity so idempotent retries
    # from older clients remain compatible with records created before the
    # advanced execution options were introduced.
    if analysis_mode is not None:
        canonical_request["analysis_mode"] = str(analysis_mode)
    if analysis_type is not None:
        canonical_request["analysis_type"] = str(analysis_type)
    if agent_model_ref is not None:
        canonical_request["agent_model_ref"] = str(agent_model_ref)
    if auto_update_enabled:
        canonical_request["auto_update_enabled"] = True
    request_hash = hashlib.sha256(
        json.dumps(
            canonical_request,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return request_hash, request_scopes


def _scope_has_trusted_summary(scope: Any) -> bool:
    """Return whether a scope has a complete nonnegative Agent/root summary."""

    if not isinstance(scope, dict):
        return False
    path_type = str(scope.get("path_type") or "").lower()
    if path_type not in {"file", "dir"}:
        return False
    try:
        file_count = _exact_summary_int(scope["file_count"])
        size_bytes = _exact_summary_int(scope["size_bytes"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if file_count < 0 or size_bytes < 0:
        return False
    return path_type != "file" or file_count == 1


def _exact_summary_int(value: Any) -> int:
    """Parse one JSON integer without truncating fractional numeric values."""

    if isinstance(value, bool):
        raise ValueError("boolean is not an integer summary")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError("summary must be an exact integer")
        parsed = int(value)
    elif isinstance(value, str):
        parsed = int(value.strip())
    else:
        raise TypeError("summary must be an integer")
    if parsed < _MIN_BIGINT or parsed > _MAX_BIGINT:
        raise OverflowError("summary is outside the database integer range")
    return parsed


def _source_path_basename(path: str) -> str:
    normalized = path.strip().replace("\\", "/").rstrip("/")
    if not normalized or normalized.endswith(":"):
        return ""
    return normalized.rsplit("/", 1)[-1].strip()


def _unique_session_title(
    org: Organization,
    *,
    user: AbstractBaseUser,
    base_title: str,
) -> str:
    base = base_title.strip()[:160] or "New Chat"
    existing = {
        title.casefold()
        for title in LensSessionLink.objects.filter(
            organization=org,
            hfl_user=user,
            status=LensSessionLink.Status.ACTIVE,
        ).values_list("title", flat=True)
        if title
    }
    if base.casefold() not in existing:
        return base
    suffix_number = 2
    while True:
        suffix = f" ({suffix_number})"
        candidate = f"{base[: 160 - len(suffix)]}{suffix}"
        if candidate.casefold() not in existing:
            return candidate
        suffix_number += 1


def _default_session_title(
    org: Organization,
    *,
    user: AbstractBaseUser,
    source_name: str | None,
    source_scopes: list[dict[str, Any]],
) -> str:
    source_label = (source_name or "").strip() or "New Chat"
    first_item = _source_path_basename(str(source_scopes[0].get("source_path") or ""))
    base_title = first_item or source_label
    if len(source_scopes) > 1:
        base_title = f"{base_title} +{len(source_scopes) - 1}"
    return _unique_session_title(org, user=user, base_title=base_title)


def _configured_gateway_link_for_chat(
    org: Organization,
    *,
    user: AbstractBaseUser,
    gateway_mode: str,
    gateway_link_id: int | None,
    gateway_selection_token: str | None = None,
    analysis_type: str | None = None,
):
    """Select an authorized gateway using the same readiness-aware policy as Copilot."""

    from apps.lens_bridge.models import LensGatewayLink
    from apps.lens_bridge.services import chat_gateway_selection

    if chat_gateway_selection.is_personal(org):
        chat_gateway_selection.require_auto(gateway_mode=gateway_mode, gateway_link_id=gateway_link_id)
        return chat_gateway_selection.bound_gateway(
            organization=org, user=user, token=gateway_selection_token,
            analysis_type=analysis_type,
        )

    if gateway_mode == LensSessionLink.GatewaySelectionMode.AUTO:
        return platform_lens.resolve_auto_gateway_link_for_copilot(user=user)
    from apps.lens_bridge.services.gateway_ownership import PRIVATE_GATEWAY_SCOPES

    return (
        LensGatewayLink.objects.filter(
            pk=gateway_link_id,
            organization=org,
            scope__in=PRIVATE_GATEWAY_SCOPES,
            sl_lensnode_uuid__isnull=False,
            is_deleted=False,
        )
        .select_related("organization", "gateway")
        .first()
    )


def start_copilot_chat(
    org: Organization,
    *,
    user: AbstractBaseUser,
    binding: LensChatBinding,
    title: str | None = None,
) -> LensSessionLink:
    """Legacy adapter for old clients that still submit a prepared binding."""
    if not binding.gateway_link_id:
        raise ValidationError({"gateway_link_id": "Data gateway is required."})
    scopes = [
        {
            "source_path": binding.source_path,
            "backup_snapshot_directory_id": binding.backup_snapshot_directory_id,
            "path_type": "unknown",
        }
    ]
    link = create_copilot_chat(
        org,
        user=user,
        backup_config_id=binding.backup_config_id,
        backup_source_snapshot_id=binding.backup_source_snapshot_id,
        source_scopes=scopes,
        gateway_mode=LensSessionLink.GatewaySelectionMode.MANUAL,
        gateway_link_id=binding.gateway_link_id,
        title=title,
        idempotency_key=str(uuid_lib.uuid4()),
    )
    link.chat_binding = binding
    link.save(update_fields=["chat_binding", "updated_at"])
    return link


@transaction.atomic
def create_copilot_chat(
    org: Organization,
    *,
    user: AbstractBaseUser,
    backup_config_id: int,
    backup_source_snapshot_id: int,
    source_scopes: list[dict[str, Any]],
    gateway_mode: str,
    gateway_link_id: int | None,
    idempotency_key: str,
    title: str | None = None,
    analysis_type: str | None = None,
    analysis_mode: str | None = None,
    agent_model_ref: str | uuid_lib.UUID | None = None,
    gateway_selection_token: str | None = None,
    auto_update_enabled: bool = False,
) -> LensSessionLink:
    """Persist an idempotent local Chat shell without remote service calls."""
    from apps.lens_bridge.services.user_lifecycle import lock_chat_user

    lock_chat_user(user_id=user.pk)
    request_key = str(idempotency_key or "").strip()
    if not request_key:
        raise ValidationError({"idempotency_key": "A chat request key is required."})
    request_hash, request_scopes = _chat_create_request_identity(
        backup_config_id=backup_config_id,
        backup_source_snapshot_id=backup_source_snapshot_id,
        source_scopes=source_scopes,
        gateway_mode=gateway_mode,
        gateway_link_id=gateway_link_id,
        title=title,
        analysis_type=analysis_type,
        analysis_mode=analysis_mode,
        agent_model_ref=agent_model_ref,
        auto_update_enabled=auto_update_enabled,
    )
    existing = LensSessionLink.objects.filter(
        organization=org,
        hfl_user=user,
        create_idempotency_key=request_key,
        is_deleted=False,
    ).first()
    if existing is not None:
        if existing.create_request_hash != request_hash:
            raise ChatCreateIdempotencyConflict()
        if (
            existing.lifecycle_status
            == LensSessionLink.LifecycleStatus.PROVISIONING
            and existing.backup_source_snapshot_id is not None
        ):
            _acquire_chat_snapshot_usage(
                organization_id=org.id,
                snapshot_id=existing.backup_source_snapshot_id,
                session_link_id=existing.id,
            )
        return existing

    config = BackupConfig.objects.filter(
        id=backup_config_id, organization_id=org.id
    ).first()
    if config is None:
        raise ValidationError({"backup_config_id": "Backup source not found."})
    try:
        validate_repositories_for_workload(
            organization_id=org.id,
            repository_ids=[config.repository_id],
            workload=RepositoryWorkload.RESTORE_READ,
        )
    except DjangoValidationError as exc:
        raise ValidationError(exc.message_dict) from exc
    snapshot = BackupSourceSnapshot.objects.filter(
        id=backup_source_snapshot_id,
        organization_id=org.id,
        backup_config_id=config.id,
    ).first()
    if snapshot is None:
        raise ValidationError(
            {"backup_source_snapshot_id": "Snapshot not found for this backup source."}
        )
    if snapshot.status not in {
        BackupSourceSnapshot.Status.AVAILABLE,
        BackupSourceSnapshot.Status.PARTIAL,
    }:
        raise ValidationError(
            {"backup_source_snapshot_id": "Snapshot is no longer available."}
        )
    from apps.lens_bridge.services.insight_access import assert_insight_access
    assert_insight_access(
        organization=org, user=user,
        snapshot_id=snapshot.id, gateway_link_id=gateway_link_id,
    )

    normalized_scopes: list[dict[str, Any]] = []
    from apps.subscription.services.quota import (
        normalize_scope_path,
        relative_scope_path,
    )

    for index, scope in enumerate(request_scopes):
        path = str(scope["source_path"])
        directory_id = int(scope["backup_snapshot_directory_id"])
        directory = BackupSourceSnapshotDirectory.objects.filter(
            id=directory_id,
            source_snapshot_id=snapshot.id,
            status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
        ).first()
        if not path or directory is None:
            raise ValidationError(
                {
                    "source_scopes": {
                        index: "Select a valid file or directory from this snapshot."
                    }
                }
            )
        root_path = str(directory.source_path)
        relative_path = relative_scope_path(root=root_path, selected=path)
        if path != normalize_scope_path(root_path) and not relative_path:
            raise ValidationError(
                {
                    "source_scopes": {
                        index: "Selected path is outside the snapshot directory."
                    }
                }
            )
        is_root = path == normalize_scope_path(root_path)
        trusted_type = (
            "file"
            if is_root and str(directory.path_type or "").lower() == "file"
            else "dir"
            if is_root
            else "unknown"
        )
        normalized = {
            "source_path": path,
            "backup_snapshot_directory_id": directory.id,
            "path_type": trusted_type,
        }
        if is_root:
            normalized["file_count"] = (
                1 if trusted_type == "file" else max(0, int(directory.file_count or 0))
            )
            normalized["size_bytes"] = max(0, int(directory.size_bytes or 0))
        normalized_scopes.append(normalized)
    all_scopes_resolved = all(
        _scope_has_trusted_summary(scope) for scope in normalized_scopes
    )
    gateway_link = _configured_gateway_link_for_chat(
        org,
        user=user,
        gateway_mode=gateway_mode,
        gateway_link_id=gateway_link_id,
        gateway_selection_token=gateway_selection_token,
        analysis_type=analysis_type or "knowledge_qa",
    )
    if gateway_link is None:
        raise ValidationError(
            {"gateway_link_id": (platform_lens.NO_PUBLIC_DATA_GATEWAY_AVAILABLE)}
        )
    if gateway_link_id is None and gateway_link.scope != LensGatewayLink.GatewayScope.PLATFORM:
        assert_insight_access(
            organization=org, user=user, gateway_link_id=gateway_link.pk,
        )

    from apps.lens_bridge.services.gateway_execution import context_for_gateway_link

    context_for_gateway_link(
        tenant_organization=org,
        gateway_link=gateway_link,
        require_ready=False,
    )
    default_model_ref, multimodal_model_ref = (
        provisioning.configured_default_model_refs_for_org(org)
    )
    model_ref = str(agent_model_ref or default_model_ref or "")
    if not model_ref:
        raise ValidationError(
            {"model": "Configure an active AI model before creating a chat."}
        )
    if agent_model_ref is not None:
        from apps.lens_bridge.services import org_models

        org_models.validate_agent_model_ref(
            org,
            uuid_lib.UUID(str(agent_model_ref)),
        )
    normalized_analysis_type = provisioning.normalize_analysis_type(analysis_type)
    normalized_analysis_mode = str(
        analysis_mode or LensSessionLink.AnalysisMode.STANDARD
    )
    if normalized_analysis_mode not in LensSessionLink.AnalysisMode.values:
        raise ValidationError({"analysis_mode": "Select a supported analysis mode."})

    source_display_name = resolve_source_display_name(
        organization_id=org.id,
        source_type=config.source_type,
        source_ref_id=config.source_ref_id,
        fallback=config.name,
    )
    default_title = _default_session_title(
        org,
        user=user,
        source_name=source_display_name,
        source_scopes=normalized_scopes,
    )

    def _create_session_link() -> LensSessionLink:
        return LensSessionLink.objects.create(
            organization=org,
            hfl_user=user,
            create_idempotency_key=request_key,
            create_request_hash=request_hash,
            title=(title or "").strip() or default_title,
            backup_config_id=config.id,
            backup_source_snapshot_id=snapshot.id,
            initial_chat_auto_update=auto_update_enabled,
            source_scopes_json=normalized_scopes,
            gateway_link=gateway_link,
            gateway_selection_mode=gateway_mode,
            agent_model_ref=uuid_lib.UUID(model_ref),
            multimodal_model_ref=multimodal_model_ref,
            analysis_type=normalized_analysis_type,
            analysis_mode=normalized_analysis_mode,
            scope_resolution_status=(
                LensSessionLink.ScopeResolutionStatus.RESOLVED
                if all_scopes_resolved
                else LensSessionLink.ScopeResolutionStatus.PENDING
            ),
            capacity_reservation_status=(
                LensSessionLink.CapacityReservationStatus.PENDING
            ),
            capacity_reserved_bytes=0,
            status=LensSessionLink.Status.ACTIVE,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_phase=LensSessionLink.ProvisionPhase.QUEUED,
            provision_detail="Chat creation is queued.",
            lifecycle_error="",
            lifecycle_error_state_json={},
        )

    try:
        with transaction.atomic():
            from apps.source.services.internal.source_operation_fence import (
                assert_source_product_operation_allowed,
                lock_source_identity,
            )

            assert_source_product_operation_allowed(
                organization_id=org.id,
                source_type=(
                    "agent" if config.source_type == "host" else config.source_type
                ),
                source_ref_id=config.source_ref_id,
            )
            lock_source_identity(
                organization_id=org.id,
                source_type=(
                    "agent" if config.source_type == "host" else config.source_type
                ),
                source_ref_id=config.source_ref_id,
            )
            snapshot = (
                BackupSourceSnapshot.objects.select_for_update()
                .filter(
                    id=snapshot.id,
                    organization_id=org.id,
                    backup_config_id=config.id,
                )
                .first()
            )
            if snapshot is None or snapshot.status not in {
                BackupSourceSnapshot.Status.AVAILABLE,
                BackupSourceSnapshot.Status.PARTIAL,
            }:
                raise ValidationError(
                    {"backup_source_snapshot_id": "Snapshot is no longer available."}
                )
            try:
                lock_repositories_for_workload(
                    organization_id=org.id,
                    repository_ids=[config.repository_id],
                    workload=RepositoryWorkload.RESTORE_READ,
                )
            except DjangoValidationError as exc:
                raise ValidationError(exc.message_dict) from exc
            gateway_link = (
                LensGatewayLink.objects.select_for_update(of=("self", "gateway"))
                .select_related("gateway", "organization")
                .get(pk=gateway_link.pk)
            )
            if gateway_link.organization_id is not None:
                Organization.objects.select_for_update().get(pk=gateway_link.organization_id)
            existing = LensSessionLink.objects.filter(
                organization=org,
                hfl_user=user,
                create_idempotency_key=request_key,
                is_deleted=False,
            ).first()
            if existing is not None:
                if existing.create_request_hash != request_hash:
                    raise ChatCreateIdempotencyConflict()
                return existing
            gateway_link = gateway_chat_queue.assert_chat_queue_admission(
                gateway_link=gateway_link,
            )
            link = _create_session_link()
            _acquire_chat_snapshot_usage(
                organization_id=org.id,
                snapshot_id=snapshot.id,
                session_link_id=link.id,
            )
            link.gateway_queue_entered_at = timezone.now()
            link.save(update_fields=["gateway_queue_entered_at", "updated_at"])
    except IntegrityError:
        link = LensSessionLink.objects.filter(
            organization=org,
            hfl_user=user,
            create_idempotency_key=request_key,
            is_deleted=False,
        ).first()
        if link is None:
            raise
        if link.create_request_hash != request_hash:
            raise ChatCreateIdempotencyConflict()
        if link.lifecycle_status == LensSessionLink.LifecycleStatus.PROVISIONING:
            _acquire_chat_snapshot_usage(
                organization_id=org.id,
                snapshot_id=link.backup_source_snapshot_id,
                session_link_id=link.id,
            )
        return link

    transaction.on_commit(lambda: _queue_provision_or_mark_failed(link.id))
    return link


def _matching_reuse_request(
    existing: LensSessionLink | None,
    *,
    request_hash: str,
) -> LensSessionLink | None:
    if existing is None:
        return None
    if existing.create_request_hash != request_hash:
        raise ChatCreateIdempotencyConflict()
    if (
        existing.lifecycle_status
        in {
            LensSessionLink.LifecycleStatus.DELETING,
            LensSessionLink.LifecycleStatus.DELETED,
        }
        or existing.cleanup_intent == LensSessionLink.CleanupIntent.DELETE_SESSION
        or existing.status != LensSessionLink.Status.ACTIVE
    ):
        raise ChatCreateIdempotencyConflict(
            "The Chat created by this request is being deleted. Start a new request."
        )
    return existing


@transaction.atomic
def create_copilot_chat_from_existing(
    org: Organization,
    *,
    user: AbstractBaseUser,
    source_session_id: int,
    idempotency_key: str,
    title: str | None = None,
) -> LensSessionLink:
    """Create a new Chat session while reusing a prepared Chat workspace."""
    from apps.lens_bridge.services.user_lifecycle import lock_chat_user

    lock_chat_user(user_id=user.pk)

    request_key = str(idempotency_key or "").strip()
    if not request_key:
        raise ValidationError({"idempotency_key": "A chat request key is required."})
    request_hash = hashlib.sha256(
        json.dumps(
            {
                "source_session_id": int(source_session_id),
                "title": str(title or "").strip(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    existing = LensSessionLink.objects.filter(
        organization=org,
        hfl_user=user,
        create_idempotency_key=request_key,
        is_deleted=False,
    ).first()
    if _matching_reuse_request(existing, request_hash=request_hash):
        return existing
    source_identity = (
        LensSessionLink.objects
        .filter(
            pk=source_session_id,
            organization=org,
            hfl_user=user,
        )
        .values_list("knowledge_source_id", flat=True)
        .first()
    )
    if source_identity is None:
        raise ValidationError({"source_session_id": "Chat not found."})
    knowledge_source = (
        LensKnowledgeSource.objects.select_for_update()
        .filter(pk=source_identity)
        .first()
    )
    source = (
        LensSessionLink.objects.select_for_update()
        .filter(
            pk=source_session_id,
            organization=org,
            hfl_user=user,
            knowledge_source_id=source_identity,
        )
        .first()
    )
    if source is None:
        raise ValidationError({"source_session_id": "Chat resources changed."})
    if source.lifecycle_status != LensSessionLink.LifecycleStatus.READY:
        raise ValidationError({"source_session_id": "Chat is not ready."})
    if not source.sl_session_uuid or not source.sl_assistant_uuid:
        raise ValidationError({"source_session_id": "Chat resources are incomplete."})
    if source.gateway_link_id is None:
        raise ValidationError({"source_session_id": "Chat Gateway is unavailable."})
    if (
        knowledge_source is None
        or knowledge_source.lifecycle_status
        != LensKnowledgeSource.LifecycleStatus.READY
        or knowledge_source.status
        not in {
            LensKnowledgeSource.Status.READY,
            LensKnowledgeSource.Status.DEGRADED,
        }
    ):
        raise ValidationError({"source_session_id": "Chat data is not ready."})
    if knowledge_source.sl_assistant_uuid != source.sl_assistant_uuid:
        raise ValidationError({"source_session_id": "Chat Assistant is unavailable."})
    if (
        knowledge_source.gateway_link_id != source.gateway_link_id
        or not LensGatewayLink.objects.filter(
            pk=source.gateway_link_id,
            is_deleted=False,
        ).exists()
    ):
        raise ValidationError({"source_session_id": "Chat Gateway is unavailable."})
    from apps.lens_bridge.services.gateway_execution import (
        context_for_knowledge_source,
    )

    context_for_knowledge_source(
        tenant_organization=org,
        knowledge_source=knowledge_source,
        require_ready=False,
    )
    assistant_link = assistant_access.get_assistant_link(
        org, source.sl_assistant_uuid
    )
    if (
        assistant_link is None
        or assistant_link.lifecycle_owner != LensAssistantLink.LifecycleOwner.CHAT
        or assistant_link.knowledge_source_id != knowledge_source.id
        or assistant_link.owner_user_id != user.id
    ):
        raise ValidationError(
            {"source_session_id": "Chat resources are not owned by this user."}
        )
    if (
        source.cleanup_intent != LensSessionLink.CleanupIntent.NONE
        or knowledge_source.teardown_claim_token is not None
    ):
        raise ValidationError({"source_session_id": "Chat cleanup is in progress."})

    existing = LensSessionLink.objects.filter(
        organization=org,
        hfl_user=user,
        create_idempotency_key=request_key,
        is_deleted=False,
    ).first()
    if _matching_reuse_request(existing, request_hash=request_hash):
        return existing

    try:
        with transaction.atomic():
            resource_state = dict(knowledge_source.teardown_state_json or {})
            resource_state["shared_chat_resources"] = True
            knowledge_source.teardown_state_json = resource_state
            knowledge_source.save(
                update_fields=["teardown_state_json", "updated_at"]
            )
            link = LensSessionLink.objects.create(
                organization=org,
                hfl_user=user,
                create_idempotency_key=request_key,
                create_request_hash=request_hash,
                title=(title or "").strip() or _unique_session_title(
                    org, user=user, base_title="New Chat"
                ),
                backup_config_id=source.backup_config_id,
                backup_source_snapshot_id=(
                    knowledge_source.backup_source_snapshot_id
                    or source.backup_source_snapshot_id
                ),
                source_scopes_json=list(
                    knowledge_source.source_scopes_json or source.source_scopes_json or []
                ),
                gateway_link=source.gateway_link,
                gateway_selection_mode=source.gateway_selection_mode,
                knowledge_source=knowledge_source,
                sl_assistant_uuid=source.sl_assistant_uuid,
                agent_model_ref=source.agent_model_ref,
                multimodal_model_ref=source.multimodal_model_ref,
                analysis_type=source.analysis_type,
                analysis_mode=source.analysis_mode,
                scope_resolution_status=LensSessionLink.ScopeResolutionStatus.RESOLVED,
                capacity_reservation_status=LensSessionLink.CapacityReservationStatus.RELEASED,
                capacity_reserved_bytes=0,
                status=LensSessionLink.Status.ACTIVE,
                lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
                provision_phase=LensSessionLink.ProvisionPhase.CREATING_SESSION,
                provision_detail="Opening a new Chat.",
                provision_state_json={
                    _REUSE_RESOURCE_STATE_KEY: {"source_session_id": source.id}
                },
            )
    except IntegrityError:
        existing = LensSessionLink.objects.filter(
            organization=org,
            hfl_user=user,
            create_idempotency_key=request_key,
            is_deleted=False,
        ).first()
        if existing is None:
            raise
        return _matching_reuse_request(existing, request_hash=request_hash)
    transaction.on_commit(lambda: _queue_provision_or_mark_failed(link.id))
    return link


@transaction.atomic
def request_copilot_chat_teardown(link: LensSessionLink) -> LensSessionLink:
    """Mark chat deleting and enqueue teardown. Never touches DG."""
    from apps.lens_bridge.services.user_lifecycle import pending_chat_cleanup_q

    resource_id = (
        LensSessionLink.all_objects.filter(pk=link.pk)
        .values_list("knowledge_source_id", flat=True)
        .first()
    )
    if resource_id is not None:
        LensKnowledgeSource.all_objects.select_for_update().filter(
            pk=resource_id
        ).first()
    locked = LensSessionLink.all_objects.select_for_update().get(pk=link.pk)
    if locked.knowledge_source_id != resource_id:
        raise ChatTeardownIncompleteError(
            "Chat resources changed while deletion was requested."
        )
    if not LensSessionLink.all_objects.filter(
        pk=locked.pk,
    ).filter(pending_chat_cleanup_q()).exists():
        return locked
    # Recover hidden, incompletely deleted rows into the existing teardown
    # queue. This does not restore a usable Chat or release any capacity.
    if locked.is_deleted:
        locked.is_deleted = False
        locked.deleted_at = None
        locked.save(update_fields=["is_deleted", "deleted_at", "updated_at"])

    legacy_teardown_intent = str((locked.teardown_state_json or {}).get("intent") or "")
    delete_intent_already_active = (
        locked.lifecycle_status == LensSessionLink.LifecycleStatus.DELETING
        and (
            (
                locked.cleanup_intent == LensSessionLink.CleanupIntent.DELETE_SESSION
                and locked.cleanup_status
                in {
                    LensSessionLink.CleanupStatus.PENDING,
                    LensSessionLink.CleanupStatus.RUNNING,
                    LensSessionLink.CleanupStatus.BLOCKED,
                }
            )
            or legacy_teardown_intent == _TEARDOWN_INTENT_DELETE
        )
    )
    if (
        delete_intent_already_active
        and locked.cleanup_status == LensSessionLink.CleanupStatus.BLOCKED
    ):
        # An explicit retry never bypasses a safety fence. Ordinary failure
        # journals are cleared; safety evidence is retained so the next run
        # re-evaluates the remote executor instead of treating a user click as
        # proof that it stopped.
        retry_state = dict(locked.teardown_state_json or {})
        preserve_safety_state = teardown_blocking.is_safety_blocking(retry_state)
        locked.cleanup_status = LensSessionLink.CleanupStatus.PENDING
        locked.teardown_attempts = 0
        locked.teardown_claim_token = None
        locked.teardown_claimed_at = None
        locked.teardown_next_retry_at = None
        if not preserve_safety_state:
            retry_state = teardown_blocking.clear_blocking(retry_state)
        locked.teardown_state_json = retry_state
        locked.provision_detail = "Retrying chat cleanup."
        locked.save(
            update_fields=[
                "cleanup_status",
                "teardown_attempts",
                "teardown_claim_token",
                "teardown_claimed_at",
                "teardown_next_retry_at",
                "teardown_state_json",
                "provision_detail",
                "updated_at",
            ]
        )
        if locked.knowledge_source_id is not None:
            knowledge_source = (
                LensKnowledgeSource.all_objects.select_for_update()
                .filter(pk=locked.knowledge_source_id)
                .first()
            )
            if knowledge_source is not None:
                knowledge_state = dict(knowledge_source.teardown_state_json or {})
                if not teardown_blocking.is_safety_blocking(knowledge_state):
                    knowledge_state = teardown_blocking.clear_blocking(knowledge_state)
                knowledge_source.teardown_state_json = knowledge_state
                knowledge_source.teardown_attempts = 0
                knowledge_source.teardown_next_retry_at = None
                knowledge_source.save(
                    update_fields=[
                        "teardown_state_json",
                        "teardown_attempts",
                        "teardown_next_retry_at",
                        "updated_at",
                    ]
                )
    elif not delete_intent_already_active:
        locked.lifecycle_status = LensSessionLink.LifecycleStatus.DELETING
        locked.provision_phase = LensSessionLink.ProvisionPhase.DELETING
        locked.provision_detail = "Deleting chat resources."
        locked.lifecycle_error = ""
        locked.lifecycle_error_state_json = {}
        locked.status = LensSessionLink.Status.ARCHIVED
        locked.provision_claim_token = None
        locked.provision_claimed_at = None
        locked.provision_next_retry_at = None
        locked.provision_generation += 1
        locked.provision_poll_sequence = 0
        locked.cleanup_intent = LensSessionLink.CleanupIntent.DELETE_SESSION
        locked.cleanup_status = LensSessionLink.CleanupStatus.PENDING
        locked.teardown_attempts = 0
        locked.teardown_claim_token = None
        locked.teardown_claimed_at = None
        locked.teardown_next_retry_at = None
        # Reopening historical cleanup must not erase resource ownership or
        # executor-stop evidence. Only ordinary failure backoff is reset.
        retry_state = dict(locked.teardown_state_json or {})
        if not teardown_blocking.is_safety_blocking(retry_state):
            retry_state = teardown_blocking.clear_blocking(retry_state)
        retry_state["intent"] = _TEARDOWN_INTENT_DELETE
        locked.teardown_state_json = retry_state
        locked.save(
            update_fields=[
                "lifecycle_status",
                "provision_phase",
                "provision_detail",
                "lifecycle_error",
                "lifecycle_error_state_json",
                "status",
                "provision_claim_token",
                "provision_claimed_at",
                "provision_next_retry_at",
                "provision_generation",
                "provision_poll_sequence",
                "cleanup_intent",
                "cleanup_status",
                "teardown_attempts",
                "teardown_claim_token",
                "teardown_claimed_at",
                "teardown_next_retry_at",
                "teardown_state_json",
                "updated_at",
            ]
        )
    transaction.on_commit(lambda: _queue_teardown_or_record_error(locked.id))
    if locked.gateway_link_id is not None:
        transaction.on_commit(
            lambda: gateway_chat_queue.wake_gateway_queue(locked.gateway_link_id)
        )
    return locked


@transaction.atomic
def force_delete_private_copilot_chat(
    link: LensSessionLink,
    *,
    requested_by: AbstractBaseUser,
) -> LensSessionLink:
    """Force-clean a private Chat from the HFL control plane.

    The remote Data Gateway is deliberately not retried from this path. The
    caller must have passed the safety checks in
    :func:`private_chat_force_delete_reason`. Durable records retain the
    remote identities and a warning for audit, but no longer participate in
    Chat visibility, quota accounting, or cleanup scheduling.
    """

    resource_id = (
        LensSessionLink.objects.filter(pk=link.pk)
        .values_list("knowledge_source_id", flat=True)
        .first()
    )
    if resource_id is not None:
        LensKnowledgeSource.all_objects.select_for_update().filter(
            pk=resource_id
        ).first()
    locked = (
        LensSessionLink.objects.select_for_update(of=("self",))
        .select_related(
            "gateway_link",
            "knowledge_source",
            "knowledge_source__workspace_binding",
        )
        .get(pk=link.pk)
    )
    if locked.knowledge_source_id != resource_id:
        raise ValidationError(
            {"force_delete": "Chat resources changed during cleanup."}
        )
    # A legacy ``pending`` marker means the old implementation deferred remote
    # cleanup.  It must remain force-deletable so the HFL control plane can be
    # finalized; only the new terminal ``skipped`` marker is idempotent.
    if (
        teardown_blocking.forced_remote_cleanup(locked.teardown_state_json).get(
            "status"
        )
        == "skipped"
    ):
        return locked
    unavailable_error = {
        "force_delete": private_chat_force_delete_reason(locked),
    }
    if not can_force_delete_private_chat(locked):
        raise ValidationError(unavailable_error)
    knowledge_source = LensKnowledgeSource.all_objects.select_for_update().get(
        pk=locked.knowledge_source_id
    )
    workspace_binding = LensWorkspaceBinding.objects.select_for_update().get(
        knowledge_source_id=knowledge_source.id
    )
    # Re-evaluate after locking the full Session -> Knowledge Source ->
    # Workspace chain. This preserves the established teardown lock order and
    # prevents a worker claim from racing the detach decision.
    locked.knowledge_source = knowledge_source
    knowledge_source.workspace_binding = workspace_binding
    if not can_force_delete_private_chat(locked):
        raise ValidationError(unavailable_error)

    now = timezone.now()
    remote_resources = {
        "run_uuid": str(locked.active_run_uuid or ""),
        "run_status": str(locked.active_run_status or ""),
        "session_uuid": str(locked.sl_session_uuid or ""),
        "assistant_uuid": str(locked.sl_assistant_uuid or ""),
        "knowledge_source_assistant_uuid": str(
            knowledge_source.sl_assistant_uuid or ""
        ),
        "datasource_uuid": str(knowledge_source.sl_datasource_uuid or ""),
        "workspace_uid": str(workspace_binding.workspace_uid),
    }
    cleanup_record = {
        "status": "skipped",
        "requested_at": now.isoformat(),
        "requested_by_user_id": requested_by.pk,
        "session_link_id": locked.id,
        "gateway_link_id": locked.gateway_link_id,
        "reason": "force_cleanup",
        "remote_resources": remote_resources,
        "warning": (
            "Remote SourceLens resources and gateway workspace files may remain "
            "after Force Cleanup."
        ),
    }

    knowledge_source_state = teardown_blocking.clear_blocking(
        dict(knowledge_source.teardown_state_json or {})
    )
    knowledge_source_state[teardown_blocking.FORCED_REMOTE_CLEANUP_KEY] = dict(
        cleanup_record
    )
    knowledge_source.lifecycle_status = LensKnowledgeSource.LifecycleStatus.DELETED
    knowledge_source.is_deleted = True
    knowledge_source.deleted_at = now
    knowledge_source.status_detail = (
        "Deleted from HFL. Remote resources may remain after Force Cleanup."
    )
    # Keep remote identities in the durable force-delete audit record above,
    # but detach the soft-deleted Knowledge Source from active HFL mappings.
    knowledge_source.sl_assistant_uuid = None
    knowledge_source.sl_datasource_uuid = None
    knowledge_source.teardown_state_json = knowledge_source_state
    knowledge_source.teardown_attempts = 0
    knowledge_source.teardown_claim_token = None
    knowledge_source.teardown_claimed_at = None
    knowledge_source.teardown_next_retry_at = None
    knowledge_source.sync_claim_token = None
    knowledge_source.sync_claimed_at = None
    knowledge_source.sync_next_poll_at = None
    knowledge_source.save(
        update_fields=[
            "lifecycle_status",
            "is_deleted",
            "deleted_at",
            "status_detail",
            "sl_assistant_uuid",
            "sl_datasource_uuid",
            "teardown_state_json",
            "teardown_attempts",
            "teardown_claim_token",
            "teardown_claimed_at",
            "teardown_next_retry_at",
            "sync_claim_token",
            "sync_claimed_at",
            "sync_next_poll_at",
            "updated_at",
        ]
    )

    workspace_binding.state = LensWorkspaceBinding.State.DELETED
    workspace_binding.last_error = cleanup_record["warning"]
    workspace_binding.capacity_accounted_bytes = 0
    workspace_binding.capacity_accounting_status = (
        LensWorkspaceBinding.CapacityAccountingStatus.EXACT
    )
    workspace_binding.is_deleted = True
    workspace_binding.deleted_at = now
    workspace_binding.save(
        update_fields=[
            "state",
            "last_error",
            "capacity_accounted_bytes",
            "capacity_accounting_status",
            "is_deleted",
            "deleted_at",
            "updated_at",
        ]
    )

    for assistant_link in LensAssistantLink.all_objects.filter(
        knowledge_source_id=knowledge_source.id,
        lifecycle_owner=LensAssistantLink.LifecycleOwner.CHAT,
        is_deleted=False,
    ):
        assistant_link.soft_delete()

    session_state = teardown_blocking.clear_blocking(
        dict(locked.teardown_state_json or {})
    )
    session_state[teardown_blocking.FORCED_REMOTE_CLEANUP_KEY] = dict(cleanup_record)
    locked.knowledge_source = None
    locked.sl_session_uuid = None
    locked.sl_assistant_uuid = None
    locked.lifecycle_status = LensSessionLink.LifecycleStatus.DELETED
    locked.status = LensSessionLink.Status.ARCHIVED
    locked.provision_phase = LensSessionLink.ProvisionPhase.DELETED
    locked.provision_detail = cleanup_record["warning"]
    locked.lifecycle_error = ""
    locked.lifecycle_error_state_json = {}
    locked.cleanup_status = LensSessionLink.CleanupStatus.COMPLETE
    locked.capacity_reservation_status = (
        LensSessionLink.CapacityReservationStatus.RELEASED
    )
    locked.capacity_reserved_bytes = 0
    locked.capacity_reserved_at = None
    locked.teardown_state_json = session_state
    locked.teardown_claim_token = None
    locked.teardown_claimed_at = None
    locked.teardown_next_retry_at = None
    locked.provision_generation += 1
    locked.provision_poll_sequence = 0
    locked.provision_claim_token = None
    locked.provision_claimed_at = None
    locked.provision_next_retry_at = None
    locked.active_run_uuid = None
    locked.active_run_status = ""
    locked.is_deleted = True
    locked.deleted_at = now
    locked.save(
        update_fields=[
            "lifecycle_status",
            "status",
            "provision_phase",
            "provision_detail",
            "knowledge_source",
            "lifecycle_error",
            "lifecycle_error_state_json",
            "cleanup_status",
            "capacity_reservation_status",
            "capacity_reserved_bytes",
            "capacity_reserved_at",
            "sl_session_uuid",
            "sl_assistant_uuid",
            "active_run_uuid",
            "active_run_status",
            "teardown_state_json",
            "teardown_claim_token",
            "teardown_claimed_at",
            "teardown_next_retry_at",
            "provision_generation",
            "provision_poll_sequence",
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "is_deleted",
            "deleted_at",
            "updated_at",
        ]
    )

    LensGatewayChatSlot.objects.filter(session_link_id=locked.id).delete()

    # The slot release is durable; wake only the local HFL queue. No remote
    # cleanup task is dispatched or scheduled for this explicit Force Cleanup.
    def _wake_local_queue() -> None:
        try:
            gateway_chat_queue.wake_gateway_queue(locked.gateway_link_id)
        except Exception:
            logger.exception(
                "forced private Chat queue wake failed chat_id=%s gateway_link_id=%s",
                locked.id,
                locked.gateway_link_id,
            )

    transaction.on_commit(_wake_local_queue)
    if locked.backup_source_snapshot_id is not None:
        release_chat_usage(
            session_link_id=locked.id,
            snapshot_id=locked.backup_source_snapshot_id,
        )
    return locked


def _claim_copilot_chat_provision(
    session_link_id: int,
    *,
    expected_generation: int | None = None,
    expected_poll_sequence: int | None = None,
) -> tuple[str | None, str]:
    """Claim one queued or stale Chat provisioning execution."""
    now = timezone.now()
    with transaction.atomic():
        link = (
            LensSessionLink.objects.select_for_update()
            .filter(pk=session_link_id)
            .first()
        )
        if link is None:
            return None, "missing"
        if link.lifecycle_status != LensSessionLink.LifecycleStatus.PROVISIONING:
            return None, str(link.lifecycle_status)
        if expected_generation is None and expected_poll_sequence is None:
            # Messages published before poll fencing was deployed carry no
            # tokens. They may claim only the initial migrated generation;
            # accepting them after Retry/Delete has advanced the generation
            # would let an old message take ownership of a new lifecycle run.
            if link.provision_generation != 1 or link.provision_poll_sequence != 0:
                return None, "stale"
        elif expected_generation is None or expected_poll_sequence is None:
            return None, "stale"
        elif link.provision_generation != int(
            expected_generation
        ) or link.provision_poll_sequence != int(expected_poll_sequence):
            return None, "stale"
        if link.provision_claimed_at and link.provision_claimed_at > now - timedelta(
            seconds=PROVISION_CLAIM_TTL_SECONDS
        ):
            return None, "busy"
        if link.provision_next_retry_at and link.provision_next_retry_at > now:
            return None, "scheduled"

        claim_token = uuid_lib.uuid4()
        if link.provision_poll_sequence == 0:
            link.provision_attempts += 1
        link.provision_claim_token = claim_token
        link.provision_claimed_at = now
        link.provision_next_retry_at = next_retry_at(link.provision_attempts)
        link.lifecycle_error = ""
        link.lifecycle_error_state_json = {}
        link.save(
            update_fields=[
                "provision_attempts",
                "provision_claim_token",
                "provision_claimed_at",
                "provision_next_retry_at",
                "lifecycle_error",
                "lifecycle_error_state_json",
                "updated_at",
            ]
        )
    return str(claim_token), "claimed"


def run_copilot_chat_provision(
    *,
    session_link_id: int,
    expected_generation: int | None = None,
    expected_poll_sequence: int | None = None,
) -> dict[str, Any]:
    """Provision one chat and persist failures from every execution stage."""
    claim_token, claim_status = _claim_copilot_chat_provision(
        session_link_id,
        expected_generation=expected_generation,
        expected_poll_sequence=expected_poll_sequence,
    )
    if claim_token is None:
        result = {"session_link_id": session_link_id, "status": claim_status}
        if claim_status == "scheduled":
            next_poll = _scheduled_provision_poll(
                session_link_id,
                expected_generation=expected_generation,
                expected_poll_sequence=expected_poll_sequence,
            )
            if next_poll is not None:
                result["next_poll"] = next_poll
        return result
    try:
        result = _run_copilot_chat_provision(
            session_link_id=session_link_id,
            claim_token=claim_token,
        )
        if result.get("status") == "waiting":
            sync_result = (
                result.get("sync") if isinstance(result.get("sync"), dict) else {}
            )
            retry_after_seconds = int(
                result.get("retry_after_seconds")
                or sync_result.get("retry_after_seconds")
                or 5
            )
            result["next_poll"] = _defer_provision_poll(
                session_link_id,
                claim_token,
                retry_after_seconds=retry_after_seconds,
            )
        return result
    except ChatProvisionLeaseLostError:
        current_status = (
            LensSessionLink.objects.filter(pk=session_link_id)
            .values_list("lifecycle_status", flat=True)
            .first()
        )
        logger.info(
            "copilot chat provision fenced session_link_id=%s status=%s",
            session_link_id,
            current_status,
        )
        return {
            "session_link_id": session_link_id,
            "status": current_status or "missing",
        }
    except sl_client.LensBridgeUnavailable as exc:
        next_poll = _defer_provision_for_transient_error(
            session_link_id,
            claim_token,
            detail=str(exc.detail),
        )
        return {
            "session_link_id": session_link_id,
            "status": "waiting",
            "detail": str(exc.detail),
            "next_poll": next_poll,
        }
    except Exception as exc:
        logger.exception(
            "copilot chat provision failed session_link_id=%s",
            session_link_id,
        )
        error_state = lifecycle_error_state_from_exception(exc)
        link = LensSessionLink.objects.filter(pk=session_link_id).first()
        # A failed preparation is not a request to delete the Chat. Keep its
        # owned workspace and remote operation journal for a later retry;
        # destructive teardown is reserved for explicit Chat deletion.
        _mark_provision_failed_by_id(
            session_link_id,
            claim_token,
            str(exc),
            error_state=error_state,
            expected_generation=link.provision_generation if link else 0,
        )
        raise


def _run_copilot_chat_provision(
    *,
    session_link_id: int,
    claim_token: str,
) -> dict[str, Any]:
    link = (
        LensSessionLink.objects.select_related(
            "chat_binding",
            "chat_binding__gateway_link",
            "chat_binding__gateway_link__gateway",
            "gateway_link",
            "gateway_link__gateway",
            "hfl_user",
            "organization",
        )
        .filter(pk=session_link_id)
        .first()
    )
    if link is None:
        raise ValidationError({"session": "Session not found."})
    _require_provision_claim(link.id, claim_token)
    from apps.lens_bridge.services.chat_gateway_selection import assert_execution_access

    assert_execution_access(
        organization=link.organization, user=link.hfl_user,
        gateway_link_id=link.gateway_link_id or (
            link.chat_binding.gateway_link_id if link.chat_binding else None
        ),
    )

    if (link.provision_state_json or {}).get(_REUSE_RESOURCE_STATE_KEY):
        return _run_reused_chat_session_provision(
            link=link,
            claim_token=claim_token,
        )

    binding = link.chat_binding
    gateway_link = link.gateway_link or (binding.gateway_link if binding else None)
    if gateway_link is None:
        raise ValidationError({"gateway_link": "Data gateway is missing."})
    if link.gateway_link_id is None:
        # Sessions created before the direct Gateway binding was introduced
        # may still resolve it through their durable Chat binding. Persist the
        # canonical link before queue admission so they cannot wait forever
        # outside the per-Gateway scheduler.
        link.gateway_link = gateway_link
        _update_provision_claim(link, claim_token, "gateway_link")
    scopes = list(link.source_scopes_json or [])
    if not scopes and binding is not None:
        scopes = [
            {
                "source_path": binding.source_path,
                "backup_snapshot_directory_id": binding.backup_snapshot_directory_id,
                "path_type": "unknown",
            }
        ]
    if not scopes:
        raise ValidationError({"source_scopes": "Backup content selection is missing."})
    snapshot_id = link.backup_source_snapshot_id or (
        binding.backup_source_snapshot_id if binding else None
    )
    if not snapshot_id:
        raise ValidationError(
            {"backup_source_snapshot_id": "Backup snapshot is missing."}
        )
    org = link.organization
    user = link.hfl_user

    from apps.lens_bridge.services.gateway_execution import context_for_gateway_link

    context_for_gateway_link(
        tenant_organization=org,
        gateway_link=gateway_link,
        require_ready=True,
    )

    scope_result = _resolve_chat_scopes(
        link=link,
        claim_token=claim_token,
        scopes=scopes,
    )
    if scope_result is not None:
        return scope_result
    link.refresh_from_db()
    _reserve_chat_capacity(link=link, claim_token=claim_token)
    link.refresh_from_db()
    scopes = list(link.source_scopes_json or [])

    slot = gateway_chat_queue.try_acquire_chat_prepare_slot(
        session_link_id=link.id,
        expected_generation=link.provision_generation,
    )
    if not slot.acquired:
        ahead = gateway_chat_queue.chat_queue_ahead(session=link)
        detail = "Waiting for Data Gateway."
        if ahead:
            detail = f"Waiting for Data Gateway. {ahead} Chat(s) ahead."
        _set_phase(
            link,
            claim_token,
            LensSessionLink.ProvisionPhase.QUEUED,
            detail,
        )
        return {
            "session_link_id": link.id,
            "status": "waiting",
            "queue_position": slot.position,
            "retry_after_seconds": slot.retry_after_seconds,
        }
    gateway_chat_queue.heartbeat_chat_prepare_slot(
        session_link_id=link.id,
        generation=link.provision_generation,
    )

    # Resume the existing pipeline without flashing back to restoring on
    # every conversion poll, especially when sync returns busy/scheduled.
    if link.knowledge_source_id is None:
        _set_phase(
            link,
            claim_token,
            LensSessionLink.ProvisionPhase.RESTORING,
            "Restoring selected backup data.",
        )
    sl_user_link = chat_user_provisioning.ensure_sl_chat_user(user)

    # 1) Always create a fresh KS for this chat (no reuse).
    ks = link.knowledge_source
    if ks is None:
        first_path = str(scopes[0].get("source_path") or "Copilot")
        ks_name = (
            f"{first_path.rstrip('/').split('/')[-1] or 'Copilot'} · Chat {link.id}"
        )
        first_directory_id = scopes[0].get("backup_snapshot_directory_id")
        ks = LensKnowledgeSource.objects.create(
            organization=org,
            name=ks_name[:160],
            gateway=gateway_link.gateway,
            gateway_link=gateway_link,
            backup_source_snapshot_id=snapshot_id,
            backup_snapshot_directory_id=first_directory_id,
            source_path=first_path,
            source_scopes_json=scopes,
            linked_version_mode=LensKnowledgeSource.LinkedVersionMode.PINNED,
            pinned_snapshot_id=snapshot_id,
            chat_auto_update_enabled=link.initial_chat_auto_update,
            chat_auto_update_due_at=timezone.now() if link.initial_chat_auto_update else None,
            sl_lensnode_uuid=gateway_link.sl_lensnode_uuid,
            ingest_policy_json=ingest_policy.normalize_ingest_policy(
                {
                    "document": True,
                    "image": bool(link.multimodal_model_ref),
                    "embedded_image": bool(link.multimodal_model_ref),
                    "pdf_render_scanned_pages": bool(link.multimodal_model_ref),
                    "vision_model_ref": (
                        str(link.multimodal_model_ref)
                        if link.multimodal_model_ref
                        else None
                    ),
                },
            ),
            created_by=user,
        )
        ks = knowledge_source_sync.prepare_new_knowledge_source(
            org=org, ks=ks, billing_user_id=user.pk,
        )
        link.knowledge_source = ks
        try:
            _update_provision_claim(link, claim_token, "knowledge_source")
        except ChatProvisionLeaseLostError:
            _cleanup_orphan_knowledge_source(ks, owner_session_link_id=link.id)
            raise

    # 2) Advance the durable restore + conversion state machine. External
    # restore work returns ``waiting`` so this worker never blocks on polling.
    def sync_progress(phase: str, detail: str) -> None:
        provision_phase = (
            LensSessionLink.ProvisionPhase.CONVERTING
            if phase in {"ensure_managed_datasource", "convert_documents"}
            else LensSessionLink.ProvisionPhase.RESTORING
        )
        if phase in {"push_assistant", "finalize"}:
            provision_phase = LensSessionLink.ProvisionPhase.CREATING_KNOWLEDGE_SOURCE
        _set_phase(link, claim_token, provision_phase, detail)

    sync_result = knowledge_source_sync.run_knowledge_source_sync(
        organization_id=org.id,
        knowledge_source_id=ks.id,
        progress_callback=sync_progress,
    )
    if sync_result.get("status") in {"waiting", "busy", "scheduled"}:
        retry_after_seconds = int(sync_result.get("retry_after_seconds") or 0)
        if retry_after_seconds <= 0:
            next_poll_at = (
                LensKnowledgeSource.objects.filter(pk=ks.id)
                .values_list("sync_next_poll_at", flat=True)
                .first()
            )
            if next_poll_at is not None:
                retry_after_seconds = max(
                    1,
                    int((next_poll_at - timezone.now()).total_seconds()),
                )
        if retry_after_seconds <= 0:
            retry_after_seconds = 10 if sync_result.get("status") == "busy" else 5
        return {
            "session_link_id": link.id,
            "status": "waiting",
            "knowledge_source_id": ks.id,
            "sync": sync_result,
            "retry_after_seconds": retry_after_seconds,
        }
    ks.refresh_from_db()
    if ks.status not in (
        LensKnowledgeSource.Status.READY,
        LensKnowledgeSource.Status.DEGRADED,
    ):
        raise ValidationError(
            {
                "knowledge_source": f"Knowledge source sync did not complete ({ks.status})."
            }
        )

    # 3) Create Assistant (SL Admin) and grant to Chat User.
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.CREATING_KNOWLEDGE_SOURCE,
        "Finalizing the private knowledge source.",
    )
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.CREATING_ASSISTANT,
        "Creating the private assistant.",
    )
    assistant_uuid = link.sl_assistant_uuid or ks.sl_assistant_uuid
    if assistant_uuid is None:
        assistant_slug = provisioning.assistant_slug_for_ks(org=org, ks=ks)
        operation = _prepare_remote_operation(
            link,
            claim_token,
            kind=_ASSISTANT_CREATE_OPERATION,
            lookup_key=assistant_slug,
        )
        stored_remote_uuid = str(operation.get("remote_uuid") or "").strip()
        assistant_uuid = (
            uuid_lib.UUID(stored_remote_uuid)
            if stored_remote_uuid
            else _find_remote_uuid(
                path="/api/lens/assistants/",
                field="slug",
                value=assistant_slug,
            )
        )
        if assistant_uuid is None:
            assistant_uuid = provisioning.create_sl_assistant_for_ks(
                org=org,
                ks=ks,
                gateway_link=gateway_link,
                model_ref=link.agent_model_ref,
                multimodal_model_ref=link.multimodal_model_ref,
                analysis_type=link.analysis_type,
                analysis_mode=link.analysis_mode,
                slug=assistant_slug,
            )
    try:
        _bind_assistant_to_provision_claim(
            link,
            claim_token,
            knowledge_source=ks,
            assistant_uuid=assistant_uuid,
        )
    except (ChatProvisionLeaseLostError, RuntimeError):
        _compensate_late_assistant(link.id, assistant_uuid)
        raise
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.GRANTING_ASSISTANT,
        "Granting assistant access.",
    )
    _grant_assistant_to_chat_user(
        assistant_uuid=assistant_uuid,
        sl_user_id=sl_user_link.sl_user_id,
    )

    # 4) Create SL session as Chat User.
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.CREATING_SESSION,
        "Opening the chat session.",
    )
    session_uuid = link.sl_session_uuid
    if session_uuid is None:
        operation = _prepare_remote_operation(
            link,
            claim_token,
            kind=_SESSION_CREATE_OPERATION,
        )
        session_marker = str(operation["lookup_key"])
        stored_remote_uuid = str(operation.get("remote_uuid") or "").strip()
        session_uuid = (
            uuid_lib.UUID(stored_remote_uuid)
            if stored_remote_uuid
            else _find_remote_uuid(
                path="/api/lens/sessions/",
                field="title",
                value=session_marker,
                hfl_user=user,
            )
        )
        if session_uuid is None:
            sl_session = sl_client.request_json(
                "POST",
                "/api/lens/sessions/",
                json_body={
                    "assistant_uuid": str(assistant_uuid),
                    "title": session_marker,
                },
                hfl_user=user,
            )
            session_uuid = uuid_lib.UUID(str(sl_session["uuid"]))
        try:
            _record_remote_operation_resource(
                link,
                claim_token,
                kind=_SESSION_CREATE_OPERATION,
                field="sl_session_uuid",
                remote_uuid=session_uuid,
            )
        except (ChatProvisionLeaseLostError, RuntimeError):
            _compensate_late_session(link.id, session_uuid, user=user)
            raise

    sl_client.request_json(
        "PATCH",
        f"/api/lens/sessions/{session_uuid}/",
        json_body={"title": link.title},
        hfl_user=user,
    )
    _require_provision_claim(link.id, claim_token)

    _complete_copilot_chat_provision(
        link_id=link.id,
        claim_token=claim_token,
        knowledge_source_id=ks.id,
        assistant_uuid=assistant_uuid,
        session_uuid=session_uuid,
    )
    return {
        "session_link_id": link.id,
        "status": "ready",
        "knowledge_source_id": ks.id,
        "sync": sync_result,
    }


def _run_reused_chat_session_provision(
    *,
    link: LensSessionLink,
    claim_token: str,
) -> dict[str, Any]:
    """Create only the SourceLens session for a prepared shared Chat."""

    knowledge_source = link.knowledge_source
    assistant_uuid = link.sl_assistant_uuid
    if (
        knowledge_source is None
        or assistant_uuid is None
        or knowledge_source.lifecycle_status
        != LensKnowledgeSource.LifecycleStatus.READY
        or knowledge_source.status
        not in {
            LensKnowledgeSource.Status.READY,
            LensKnowledgeSource.Status.DEGRADED,
        }
    ):
        raise ValidationError({"session": "The prepared Chat data is unavailable."})
    if (
        link.gateway_link_id != knowledge_source.gateway_link_id
        or not LensGatewayLink.objects.filter(
            pk=link.gateway_link_id,
            is_deleted=False,
        ).exists()
    ):
        raise ValidationError({"session": "Chat Gateway is unavailable."})
    from apps.lens_bridge.services.gateway_execution import (
        context_for_knowledge_source,
    )

    context_for_knowledge_source(
        tenant_organization=link.organization,
        knowledge_source=knowledge_source,
        require_ready=False,
    )
    user = link.hfl_user
    sl_user_link = chat_user_provisioning.ensure_sl_chat_user(user)
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.GRANTING_ASSISTANT,
        "Granting access to the prepared Chat.",
    )
    _grant_assistant_to_chat_user(
        assistant_uuid=assistant_uuid,
        sl_user_id=sl_user_link.sl_user_id,
    )
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.CREATING_SESSION,
        "Opening the chat session.",
    )
    operation = _prepare_remote_operation(
        link,
        claim_token,
        kind=_SESSION_CREATE_OPERATION,
    )
    stored_remote_uuid = str(operation.get("remote_uuid") or "").strip()
    session_uuid = (
        uuid_lib.UUID(stored_remote_uuid) if stored_remote_uuid else None
    )
    if session_uuid is None:
        session_marker = str(operation["lookup_key"])
        session_uuid = _find_remote_uuid(
            path="/api/lens/sessions/",
            field="title",
            value=session_marker,
            hfl_user=user,
        )
    if session_uuid is None:
        sl_session = sl_client.request_json(
            "POST",
            "/api/lens/sessions/",
            json_body={
                "assistant_uuid": str(assistant_uuid),
                "title": str(operation["lookup_key"]),
            },
            hfl_user=user,
        )
        session_uuid = uuid_lib.UUID(str(sl_session["uuid"]))
    try:
        _record_remote_operation_resource(
            link,
            claim_token,
            kind=_SESSION_CREATE_OPERATION,
            field="sl_session_uuid",
            remote_uuid=session_uuid,
        )
    except (ChatProvisionLeaseLostError, RuntimeError):
        _compensate_late_session(link.id, session_uuid, user=user)
        raise
    sl_client.request_json(
        "PATCH",
        f"/api/lens/sessions/{session_uuid}/",
        json_body={"title": link.title},
        hfl_user=user,
    )
    _require_provision_claim(link.id, claim_token)
    _complete_copilot_chat_provision(
        link_id=link.id,
        claim_token=claim_token,
        knowledge_source_id=knowledge_source.id,
        assistant_uuid=assistant_uuid,
        session_uuid=session_uuid,
        reuse_prepared_resources=True,
    )
    return {
        "session_link_id": link.id,
        "status": "ready",
        "knowledge_source_id": knowledge_source.id,
        "reused_resources": True,
    }


def _resolve_chat_scopes(
    *,
    link: LensSessionLink,
    claim_token: str,
    scopes: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Resolve one selected scope per pass and release the worker while pending."""

    if link.scope_resolution_status == LensSessionLink.ScopeResolutionStatus.RESOLVED:
        return None
    from apps.lens_bridge.services import snapshot_scope_tasks
    from apps.node.models import NodeTask
    from apps.subscription.services.quota import normalize_scope_path

    state = dict(link.provision_state_json or {})
    scope_state = dict(state.get(_SCOPE_TASK_STATE_KEY) or {})
    for index, scope in enumerate(scopes):
        if _scope_has_trusted_summary(scope):
            continue
        _set_phase(
            link,
            claim_token,
            LensSessionLink.ProvisionPhase.RESOLVING_SCOPE,
            "Validating selected backup data.",
        )
        task_id = str(scope_state.get("task_id") or "")
        task_index = scope_state.get("scope_index")
        correlation_id = str(scope_state.get("correlation_id") or "")
        task = None
        if task_id and task_index == index:
            task = snapshot_scope_tasks.scope_task_for_reference(
                organization=link.organization,
                task_id=task_id,
                correlation_id=correlation_id,
            )
        if task is None and correlation_id and task_index == index:
            task = snapshot_scope_tasks.scope_task_for_correlation(
                organization=link.organization,
                correlation_id=correlation_id,
            )
            if task is not None:
                scope_state["task_id"] = str(task.id)
                state[_SCOPE_TASK_STATE_KEY] = scope_state
                link.provision_state_json = state
                _update_provision_claim(
                    link,
                    claim_token,
                    "provision_state_json",
                )
        if task is not None:
            if task.status in {NodeTask.Status.PENDING, NodeTask.Status.RUNNING}:
                return {
                    "session_link_id": link.id,
                    "status": "waiting",
                    "scope_task_id": str(task.id),
                }
            if task.status != NodeTask.Status.SUCCESS:
                logger.warning(
                    "copilot scope validation failed session_link_id=%s "
                    "node_task_id=%s task_status=%s error=%s",
                    link.id,
                    task.id,
                    task.status,
                    str(task.last_error or "")[:500],
                )
                raise ValidationError(
                    {
                        "source_scopes": snapshot_scope_tasks.snapshot_task_error(
                            task,
                            default=(
                                "Selected backup data could not be validated. "
                                "Try again or choose another file or folder."
                            ),
                        )
                    }
                )
            summary = snapshot_scope_tasks.resolved_scope_summary(task)
            updated_scopes = list(scopes)
            updated_scopes[index] = {
                **scope,
                **summary,
            }
            state.pop(_SCOPE_TASK_STATE_KEY, None)
            link.source_scopes_json = updated_scopes
            link.provision_state_json = state
            link.scope_resolution_status = (
                LensSessionLink.ScopeResolutionStatus.RESOLVED
                if all(_scope_has_trusted_summary(row) for row in updated_scopes)
                else LensSessionLink.ScopeResolutionStatus.PENDING
            )
            _update_provision_claim(
                link,
                claim_token,
                "source_scopes_json",
                "provision_state_json",
                "scope_resolution_status",
            )
            return _resolve_chat_scopes(
                link=link,
                claim_token=claim_token,
                scopes=updated_scopes,
            )

        directory = BackupSourceSnapshotDirectory.objects.filter(
            id=scope.get("backup_snapshot_directory_id"),
            source_snapshot_id=link.backup_source_snapshot_id,
            organization_id=link.organization_id,
            status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
        ).first()
        if directory is None:
            raise ValidationError(
                {"source_scopes": "Snapshot directory is no longer available."}
            )
        selected = normalize_scope_path(str(scope.get("source_path") or ""))
        root = normalize_scope_path(directory.source_path)
        relative_path = (
            "" if selected == root else selected[len(root.rstrip("/") + "/") :]
        )
        if not correlation_id or task_index != index:
            correlation_id = f"chat:{link.id}:scope:{index}:{uuid_lib.uuid4().hex}"
            state[_SCOPE_TASK_STATE_KEY] = {
                "scope_index": index,
                "correlation_id": correlation_id,
            }
            link.provision_state_json = state
            _update_provision_claim(link, claim_token, "provision_state_json")
        task = snapshot_scope_tasks.dispatch_scope_resolution(
            organization_id=link.organization_id,
            directory_id=directory.id,
            backup_source_snapshot_id=link.backup_source_snapshot_id,
            gateway_link_id=link.gateway_link_id,
            requesting_user_id=link.hfl_user_id,
            path=relative_path,
            correlation_id=correlation_id,
        )
        state[_SCOPE_TASK_STATE_KEY] = {
            "scope_index": index,
            "correlation_id": correlation_id,
            "task_id": str(task.id),
        }
        link.provision_state_json = state
        _update_provision_claim(link, claim_token, "provision_state_json")
        return {
            "session_link_id": link.id,
            "status": "waiting",
            "scope_task_id": str(task.id),
        }

    link.scope_resolution_status = LensSessionLink.ScopeResolutionStatus.RESOLVED
    _update_provision_claim(link, claim_token, "scope_resolution_status")
    return None


@transaction.atomic
def _reserve_chat_capacity(
    *,
    link: LensSessionLink,
    claim_token: str,
) -> None:
    """Atomically validate trusted summaries and reserve Chat capacity once."""

    locked = (
        LensSessionLink.objects.select_for_update(of=("self",))
        .select_related("gateway_link", "organization")
        .filter(
            pk=link.id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if locked is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    if (
        locked.capacity_reservation_status
        == LensSessionLink.CapacityReservationStatus.RESERVED
    ):
        return
    if locked.scope_resolution_status != LensSessionLink.ScopeResolutionStatus.RESOLVED:
        raise RuntimeError("Chat capacity cannot be reserved before scope resolution.")
    scopes = list(locked.source_scopes_json or [])
    if not scopes or not all(_scope_has_trusted_summary(scope) for scope in scopes):
        raise RuntimeError("Chat capacity requires trusted scope summaries.")

    total_files = sum(max(0, int(scope.get("file_count") or 0)) for scope in scopes)
    total_bytes = sum(max(0, int(scope.get("size_bytes") or 0)) for scope in scopes)
    if total_files > _MAX_BIGINT or total_bytes > _MAX_BIGINT:
        raise RuntimeError("Chat scope totals exceed the supported integer range.")
    from apps.lens_bridge.models import LensGatewayLink
    from apps.subscription.services.quota import assert_gateway_select_within_limits

    assert_gateway_select_within_limits(
        organization=locked.organization,
        file_count=total_files,
        size_bytes=total_bytes,
        unknown_directory=False,
    )
    if locked.gateway_link.scope == LensGatewayLink.GatewayScope.PLATFORM:
        from common.errors import AppError
        from common.extension_spi import get_quota_provider
        from apps.lens_bridge.services.public_gateway_capacity import (
            assert_public_gateway_capacity,
            lock_public_gateway_capacity,
        )
        from apps.subscription.services.interface import enforce_license_quota

        # Keep the reservation lock order stable: Session -> Organization ->
        # Public Gateway. Future admission locks must preserve this ordering.
        Organization.objects.select_for_update().get(pk=locked.organization_id)
        gateway = lock_public_gateway_capacity(gateway_link=locked.gateway_link)
        assert_public_gateway_capacity(
            gateway_link=gateway,
            additional_bytes=total_bytes,
            unknown_size=False,
        )
        provider = get_quota_provider()
        if provider is not None:
            limits = provider.get_limits(locked.organization) or {}
            if "max_public_gateway_capacity_bytes" not in limits:
                raise AppError(
                    code="SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
                    status=503,
                    retryable=True,
                    title="Organization public gateway capacity is unavailable.",
                    diagnostic="max_public_gateway_capacity_bytes missing from quota limits",
                    meta={
                        "quota_type": "max_public_gateway_capacity_bytes",
                        "scope": "organization",
                    },
                )
            enforce_license_quota(
                locked.organization,
                "max_public_gateway_capacity_bytes",
                additional=total_bytes,
            )
            from apps.subscription.services.interface import enforce_user_quota

            enforce_user_quota(
                locked.organization, locked.hfl_user_id,
                "max_public_gateway_capacity_bytes", additional=total_bytes,
            )

    now = timezone.now()
    locked.provision_phase = LensSessionLink.ProvisionPhase.RESERVING_CAPACITY
    locked.provision_detail = "Reserving Data Gateway capacity."
    locked.capacity_reservation_status = (
        LensSessionLink.CapacityReservationStatus.RESERVED
    )
    locked.capacity_reserved_bytes = total_bytes
    locked.capacity_reserved_at = now
    locked.provision_claimed_at = now
    locked.save(
        update_fields=[
            "provision_phase",
            "provision_detail",
            "capacity_reservation_status",
            "capacity_reserved_bytes",
            "capacity_reserved_at",
            "provision_claimed_at",
            "updated_at",
        ]
    )
    link.capacity_reservation_status = (
        LensSessionLink.CapacityReservationStatus.RESERVED
    )
    link.capacity_reserved_bytes = total_bytes
    link.capacity_reserved_at = now


def _require_provision_claim(link_id: int, claim_token: str) -> None:
    if not LensSessionLink.objects.filter(
        pk=link_id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_claim_token=claim_token,
    ).exists():
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")


def _scheduled_provision_poll(
    link_id: int,
    *,
    expected_generation: int | None,
    expected_poll_sequence: int | None,
) -> dict[str, int] | None:
    """Reschedule an early delivery without changing its durable poll identity."""
    if expected_generation is None and expected_poll_sequence is None:
        expected_generation, expected_poll_sequence = 1, 0
    if expected_generation is None or expected_poll_sequence is None:
        return None
    now = timezone.now()
    link = LensSessionLink.objects.filter(
        pk=link_id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_generation=expected_generation,
        provision_poll_sequence=expected_poll_sequence,
    ).filter(
        Q(provision_claimed_at__isnull=True)
        | Q(provision_claimed_at__lte=now - timedelta(seconds=PROVISION_CLAIM_TTL_SECONDS))
    ).first()
    if link is None:
        return None
    remaining = (
        (link.provision_next_retry_at - now).total_seconds()
        if link.provision_next_retry_at else 0
    )
    return {
        "generation": int(link.provision_generation),
        "sequence": int(link.provision_poll_sequence),
        "retry_after_seconds": max(1, math.ceil(remaining)),
    }


@transaction.atomic
def wake_chats_for_ready_knowledge_source(
    *, organization_id: int, knowledge_source_id: int,
) -> int:
    """Wake idle Chat continuations once per completed sync, after commit."""
    ks = LensKnowledgeSource.objects.filter(
        pk=knowledge_source_id,
        organization_id=organization_id,
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
        status__in=(LensKnowledgeSource.Status.READY, LensKnowledgeSource.Status.DEGRADED),
    ).first()
    if ks is None:
        return 0
    now = timezone.now()
    completed_at = str((ks.sync_state_json or {}).get("last_sync_at") or ks.updated_at.isoformat())
    sessions = LensSessionLink.objects.select_for_update().filter(
        organization_id=organization_id,
        knowledge_source_id=ks.id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_phase__in=(
            LensSessionLink.ProvisionPhase.RESTORING,
            LensSessionLink.ProvisionPhase.CONVERTING,
            LensSessionLink.ProvisionPhase.CREATING_KNOWLEDGE_SOURCE,
        ),
    ).filter(
        Q(provision_claimed_at__isnull=True)
        | Q(provision_claimed_at__lte=now - timedelta(seconds=PROVISION_CLAIM_TTL_SECONDS))
    ).order_by("id")
    awakened = 0
    for link in sessions:
        state = dict(link.provision_state_json or {})
        if state.get("source_lens_transient") and link.provision_next_retry_at and link.provision_next_retry_at > now:
            continue
        marker = {
            "knowledge_source_id": ks.id,
            "completed_at": completed_at,
            "generation": link.provision_generation,
        }
        if state.get("knowledge_source_ready_wakeup") == marker:
            continue
        state["knowledge_source_ready_wakeup"] = marker
        link.provision_state_json = state
        link.provision_poll_sequence += 1
        link.provision_claim_token = None
        link.provision_claimed_at = None
        link.provision_next_retry_at = now
        link.save(update_fields=[
            "provision_state_json", "provision_poll_sequence", "provision_claim_token",
            "provision_claimed_at", "provision_next_retry_at", "updated_at",
        ])
        tokens = (link.id, link.provision_generation, link.provision_poll_sequence)
        transaction.on_commit(lambda tokens=tokens: _dispatch_ready_chat_continuation(*tokens))
        awakened += 1
    return awakened


def _dispatch_ready_chat_continuation(link_id: int, generation: int, sequence: int) -> None:
    """Publish a fenced wakeup while keeping broker failures recoverable."""
    from apps.lens_bridge.services.sync_queue import queue_copilot_chat_provision

    if not LensSessionLink.objects.filter(
        pk=link_id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_generation=generation,
        provision_poll_sequence=sequence,
    ).exists():
        return
    try:
        queue_copilot_chat_provision(
            session_link_id=link_id,
            expected_generation=generation,
            expected_poll_sequence=sequence,
        )
    except Exception:
        logger.exception("ready knowledge source Chat wakeup failed session_link_id=%s", link_id)


@transaction.atomic
def _defer_provision_poll(
    link_id: int,
    claim_token: str,
    *,
    retry_after_seconds: int,
    transient_detail: str = "",
) -> dict[str, int]:
    """Advance one durable poll generation and release the worker lease."""

    link = (
        LensSessionLink.objects.select_for_update()
        .filter(
            pk=link_id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if link is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    delay = max(
        1, min(int(retry_after_seconds), _PROVISION_TRANSIENT_RETRY_MAX_SECONDS)
    )
    link.provision_poll_sequence += 1
    link.provision_claim_token = None
    link.provision_claimed_at = None
    link.provision_next_retry_at = timezone.now() + timedelta(seconds=delay)
    state = dict(link.provision_state_json or {})
    if transient_detail:
        transient = dict(state.get("source_lens_transient") or {})
        transient.update(
            {
                "count": int(transient.get("count") or 0) + 1,
                "detail": transient_detail[:500],
                "last_seen_at": timezone.now().isoformat(),
            }
        )
        state["source_lens_transient"] = transient
        link.provision_state_json = state
        link.provision_detail = (
            "SourceLens is temporarily unavailable. Retrying automatically."
        )
    else:
        state.pop("source_lens_transient", None)
        link.provision_state_json = state
    link.save(
        update_fields=[
            "provision_poll_sequence",
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "provision_state_json",
            "provision_detail",
            "updated_at",
        ]
    )
    return {
        "generation": int(link.provision_generation),
        "sequence": int(link.provision_poll_sequence),
        "retry_after_seconds": delay,
    }


def _defer_provision_for_transient_error(
    link_id: int,
    claim_token: str,
    *,
    detail: str,
) -> dict[str, int]:
    state = (
        LensSessionLink.objects.filter(pk=link_id)
        .values_list("provision_state_json", flat=True)
        .first()
        or {}
    )
    transient = state.get("source_lens_transient") if isinstance(state, dict) else {}
    count = int((transient or {}).get("count") or 0) + 1
    delay = min(
        _PROVISION_TRANSIENT_RETRY_MAX_SECONDS,
        _PROVISION_TRANSIENT_RETRY_BASE_SECONDS * (2 ** min(count - 1, 4)),
    )
    return _defer_provision_poll(
        link_id,
        claim_token,
        retry_after_seconds=delay,
        transient_detail=detail,
    )


def _update_provision_claim(
    link: LensSessionLink,
    claim_token: str,
    *fields: str,
) -> None:
    """Persist provisioning progress only while the current lease is valid."""
    now = timezone.now()
    values = {field: getattr(link, field) for field in fields}
    values.update(provision_claimed_at=now, updated_at=now)
    updated = LensSessionLink.objects.filter(
        pk=link.id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_claim_token=claim_token,
    ).update(**values)
    if updated != 1:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    link.provision_claimed_at = now


def _remote_items(raw: Any) -> list[dict[str, Any]]:
    """Normalize SourceLens list and paginated-list responses."""
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        for key in ("results", "items", "data"):
            value = raw.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = _remote_items(value)
                if nested:
                    return nested
    return []


@transaction.atomic
def _prepare_remote_operation(
    link: LensSessionLink,
    claim_token: str,
    *,
    kind: str,
    lookup_key: str = "",
) -> dict[str, Any]:
    """Persist remote-create intent before SourceLens receives the request."""
    locked = LensSessionLink.objects.select_for_update().filter(
        pk=link.id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_claim_token=claim_token,
    ).first()
    if locked is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    state = dict(locked.provision_state_json or {})
    operation = dict(state.get(kind) or {})
    if operation.get("status") in {"compensated", "not_created"}:
        operation = {}
    if not operation:
        operation_id = uuid_lib.uuid4()
        if kind == _SESSION_CREATE_OPERATION:
            lookup_key = f"__hfl_provision_{operation_id.hex}__"
        operation = {
            "operation_id": str(operation_id),
            "kind": kind,
            "lookup_key": lookup_key,
            "remote_uuid": "",
            "status": "intent",
            "created_at": timezone.now().isoformat(),
            "updated_at": timezone.now().isoformat(),
        }
    elif lookup_key and operation.get("lookup_key") != lookup_key:
        raise RuntimeError(f"Remote operation lookup key changed for {kind}.")
    state[kind] = operation
    locked.provision_state_json = state
    locked.provision_claimed_at = timezone.now()
    locked.save(
        update_fields=["provision_state_json", "provision_claimed_at", "updated_at"]
    )
    link.provision_state_json = state
    link.provision_claimed_at = locked.provision_claimed_at
    return operation


def _discard_adopted_late_resource(
    state: dict[str, Any],
    kind: str,
    remote_uuid: uuid_lib.UUID,
) -> dict[str, Any]:
    """Remove a late resource from the orphan journal once it is owned."""

    items = state.get("late_resources")
    if isinstance(items, list):
        state["late_resources"] = [
            item for item in items
            if not (
                isinstance(item, dict)
                and item.get("kind") == kind
                and str(item.get("remote_uuid") or "") == str(remote_uuid)
            )
        ]
    return state


@transaction.atomic
def _record_remote_operation_resource(
    link: LensSessionLink,
    claim_token: str,
    *,
    kind: str,
    field: str,
    remote_uuid: uuid_lib.UUID,
) -> None:
    """Atomically bind a returned UUID to its journal and Chat field."""
    locked = LensSessionLink.objects.select_for_update().filter(
        pk=link.id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        provision_claim_token=claim_token,
    ).first()
    if locked is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    state = dict(locked.provision_state_json or {})
    operation = dict(state.get(kind) or {})
    if not operation:
        raise RuntimeError(f"Remote operation intent is missing for {kind}.")
    if (
        operation.get("operation_id")
        != dict((link.provision_state_json or {}).get(kind) or {}).get("operation_id")
    ):
        raise ChatProvisionLeaseLostError("Chat remote operation changed.")
    if operation.get("remote_uuid") and operation["remote_uuid"] != str(remote_uuid):
        raise RuntimeError(f"Remote operation journal references another {kind}.")
    operation["remote_uuid"] = str(remote_uuid)
    operation["status"] = "remote_created"
    operation["updated_at"] = timezone.now().isoformat()
    state[kind] = operation
    _discard_adopted_late_resource(
        state,
        "session" if field == "sl_session_uuid" else "assistant",
        remote_uuid,
    )
    locked.provision_state_json = state
    setattr(locked, field, remote_uuid)
    locked.provision_claimed_at = timezone.now()
    locked.save(
        update_fields=[
            "provision_state_json", field, "provision_claimed_at", "updated_at",
        ]
    )
    link.provision_state_json = state
    setattr(link, field, remote_uuid)
    link.provision_claimed_at = locked.provision_claimed_at


@transaction.atomic
def _bind_assistant_to_provision_claim(
    link: LensSessionLink,
    claim_token: str,
    *,
    knowledge_source: LensKnowledgeSource,
    assistant_uuid: uuid_lib.UUID,
) -> None:
    """Atomically bind Assistant ownership while provisioning owns the Chat."""

    locked = (
        LensSessionLink.objects.select_for_update()
        .select_related("organization", "hfl_user")
        .filter(
            pk=link.id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if locked is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    locked_knowledge_source = (
        LensKnowledgeSource.objects.select_for_update()
        .filter(
            pk=knowledge_source.id,
            organization_id=locked.organization_id,
            lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
        )
        .first()
    )
    if locked_knowledge_source is None:
        raise ChatProvisionLeaseLostError(
            "Knowledge Source was deleted during Chat provisioning."
        )

    state = dict(locked.provision_state_json or {})
    operation = dict(state.get(_ASSISTANT_CREATE_OPERATION) or {})
    if operation:
        recorded_uuid = str(operation.get("remote_uuid") or "").strip()
        if recorded_uuid and recorded_uuid != str(assistant_uuid):
            raise RuntimeError("Assistant create journal references another resource.")
        operation["remote_uuid"] = str(assistant_uuid)
        operation["status"] = "remote_created"
        operation["updated_at"] = timezone.now().isoformat()
        state[_ASSISTANT_CREATE_OPERATION] = operation

    _discard_adopted_late_resource(state, "assistant", assistant_uuid)
    locked.provision_state_json = state
    locked.sl_assistant_uuid = assistant_uuid
    locked_knowledge_source.sl_assistant_uuid = assistant_uuid
    locked_knowledge_source.save(update_fields=["sl_assistant_uuid", "updated_at"])
    assistant_access.ensure_assistant_link(
        org=locked.organization,
        sl_assistant_uuid=assistant_uuid,
        knowledge_source=locked_knowledge_source,
        created_by=locked.hfl_user,
        owner_user=locked.hfl_user,
        visibility_scope="user",
        lifecycle_owner=LensAssistantLink.LifecycleOwner.CHAT,
    )
    now = timezone.now()
    locked.provision_claimed_at = now
    locked.save(
        update_fields=[
            "provision_state_json",
            "sl_assistant_uuid",
            "provision_claimed_at",
            "updated_at",
        ]
    )
    link.provision_state_json = state
    link.sl_assistant_uuid = assistant_uuid
    link.provision_claimed_at = now
    knowledge_source.sl_assistant_uuid = assistant_uuid


def _operation_remote_uuid(
    link: LensSessionLink,
    kind: str,
) -> uuid_lib.UUID | None:
    operation = dict((link.provision_state_json or {}).get(kind) or {})
    value = str(operation.get("remote_uuid") or "").strip()
    return uuid_lib.UUID(value) if value else None


def _set_operation_status(
    link: LensSessionLink,
    kind: str,
    *,
    status: str,
    error: str = "",
) -> None:
    state = dict(link.provision_state_json or {})
    operation = dict(state.get(kind) or {})
    if not operation:
        return
    operation["status"] = status
    operation["last_error"] = error[:1000]
    operation["updated_at"] = timezone.now().isoformat()
    state[kind] = operation
    link.provision_state_json = state


def _late_remote_uuids(
    link: LensSessionLink,
    resource_kind: str,
) -> set[uuid_lib.UUID]:
    state = dict(link.provision_state_json or {})
    return {
        uuid_lib.UUID(str(item["remote_uuid"]))
        for item in state.get("late_resources") or []
        if isinstance(item, dict)
        and item.get("kind") == resource_kind
        and item.get("remote_uuid")
    }


def _retain_failed_late_resources(
    link: LensSessionLink,
    resource_kind: str,
    failed_uuids: list[uuid_lib.UUID],
) -> None:
    state = dict(link.provision_state_json or {})
    retained = [
        item
        for item in state.get("late_resources") or []
        if isinstance(item, dict) and item.get("kind") != resource_kind
    ]
    retained.extend(
        {
            "kind": resource_kind,
            "remote_uuid": str(remote_uuid),
            "updated_at": timezone.now().isoformat(),
        }
        for remote_uuid in failed_uuids
    )
    state["late_resources"] = retained
    link.provision_state_json = state


def _find_remote_uuid(
    *,
    path: str,
    field: str,
    value: str,
    hfl_user: AbstractBaseUser | None = None,
) -> uuid_lib.UUID | None:
    page_size = 100
    seen_pages: set[tuple[str, ...]] = set()
    for page in range(1, 1001):
        raw = sl_client.request_json(
            "GET",
            path,
            params={"page": page, "page_size": page_size},
            hfl_user=hfl_user,
        )
        items = _remote_items(raw)
        matches = [item for item in items if str(item.get(field) or "") == value]
        if len(matches) > 1:
            raise sl_client.LensBridgeError(
                f"SourceLens returned multiple {field}={value!r} resources."
            )
        if matches:
            remote_uuid = matches[0].get("uuid")
            if not remote_uuid:
                raise sl_client.LensBridgeError(
                    f"SourceLens {field}={value!r} resource has no uuid."
                )
            return uuid_lib.UUID(str(remote_uuid))
        if isinstance(raw, list) or not items or len(items) < page_size:
            return None
        signature = tuple(
            str(item.get("uuid") or item.get(field) or "") for item in items
        )
        if signature in seen_pages:
            raise sl_client.LensBridgeError(
                "SourceLens pagination did not advance while finding "
                f"{field}={value!r}."
            )
        seen_pages.add(signature)
    raise sl_client.LensBridgeError(
        f"SourceLens pagination limit reached while finding {field}={value!r}."
    )


def _recover_journal_resource(
    link: LensSessionLink,
    kind: str,
    *,
    hfl_user: AbstractBaseUser | None = None,
) -> uuid_lib.UUID | None:
    """Resolve an intent whose worker may have crashed after remote creation."""
    known_uuid = _operation_remote_uuid(link, kind)
    if known_uuid is not None:
        return known_uuid
    state = dict(link.provision_state_json or {})
    operation = dict(state.get(kind) or {})
    if not operation:
        return None
    lookup_key = str(operation.get("lookup_key") or "").strip()
    if not lookup_key:
        raise RuntimeError(f"Remote operation lookup key is missing for {kind}.")
    if kind == _ASSISTANT_CREATE_OPERATION:
        remote_uuid = _find_remote_uuid(
            path="/api/lens/assistants/",
            field="slug",
            value=lookup_key,
        )
    elif kind == _SESSION_CREATE_OPERATION:
        remote_uuid = _find_remote_uuid(
            path="/api/lens/sessions/",
            field="title",
            value=lookup_key,
            hfl_user=hfl_user,
        )
    else:
        raise ValueError(f"Unsupported remote operation kind: {kind}.")
    operation["status"] = "remote_created" if remote_uuid else "not_created"
    operation["remote_uuid"] = str(remote_uuid) if remote_uuid else ""
    operation["updated_at"] = timezone.now().isoformat()
    state[kind] = operation
    link.provision_state_json = state
    return remote_uuid


def _set_phase(
    link: LensSessionLink,
    claim_token: str,
    phase: str,
    detail: str,
) -> None:
    link.provision_phase = phase
    link.provision_detail = detail[:300]
    _update_provision_claim(
        link,
        claim_token,
        "provision_phase",
        "provision_detail",
    )


@transaction.atomic
def _complete_copilot_chat_provision(
    *,
    link_id: int,
    claim_token: str,
    knowledge_source_id: int,
    assistant_uuid: uuid_lib.UUID,
    session_uuid: uuid_lib.UUID,
    reuse_prepared_resources: bool = False,
) -> None:
    """Commit READY only if provisioning still owns the lifecycle lease."""
    link = (
        LensSessionLink.objects.select_for_update()
        .filter(
            pk=link_id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if link is None:
        raise ChatProvisionLeaseLostError("Chat provisioning lease was lost.")
    if link.knowledge_source_id != knowledge_source_id:
        raise RuntimeError("Chat knowledge source changed during provisioning.")
    ks_query = LensKnowledgeSource.objects.filter(
        pk=knowledge_source_id,
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
    )
    if reuse_prepared_resources:
        # A new session must not silently turn a degraded shared KS into READY.
        updated_ks = ks_query.filter(
            status__in=(
                LensKnowledgeSource.Status.READY,
                LensKnowledgeSource.Status.DEGRADED,
            ),
            sl_assistant_uuid=assistant_uuid,
        ).exists()
    else:
        updated_ks = ks_query.update(
            status=LensKnowledgeSource.Status.READY,
            status_detail="Restored data and Assistant are ready for chat.",
            updated_at=timezone.now(),
        ) == 1
    if not updated_ks:
        raise ChatProvisionLeaseLostError(
            "Knowledge Source was deleted during Chat provisioning."
        )
    link.sl_assistant_uuid = assistant_uuid
    link.sl_session_uuid = session_uuid
    link.lifecycle_status = LensSessionLink.LifecycleStatus.READY
    link.provision_phase = LensSessionLink.ProvisionPhase.READY
    link.provision_detail = "Chat is ready."
    link.lifecycle_error = ""
    link.lifecycle_error_state_json = {}
    provision_state = dict(link.provision_state_json or {})
    for kind in (_ASSISTANT_CREATE_OPERATION, _SESSION_CREATE_OPERATION):
        operation = dict(provision_state.get(kind) or {})
        if operation:
            operation["status"] = "bound"
            operation["updated_at"] = timezone.now().isoformat()
            provision_state[kind] = operation
    provision_state.pop("source_lens_transient", None)
    link.provision_state_json = provision_state
    link.cleanup_intent = LensSessionLink.CleanupIntent.NONE
    link.cleanup_status = LensSessionLink.CleanupStatus.NONE
    link.provision_claim_token = None
    link.provision_claimed_at = None
    link.provision_next_retry_at = None
    link.save(
        update_fields=[
            "sl_assistant_uuid",
            "sl_session_uuid",
            "lifecycle_status",
            "provision_phase",
            "provision_detail",
            "lifecycle_error",
            "lifecycle_error_state_json",
            "provision_state_json",
            "cleanup_intent",
            "cleanup_status",
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "updated_at",
        ]
    )
    if link.backup_source_snapshot_id is not None:
        release_chat_usage(
            session_link_id=link.id,
            snapshot_id=link.backup_source_snapshot_id,
        )
    transaction.on_commit(
        lambda: gateway_chat_queue.release_chat_prepare_slot(
            session_link_id=link.id,
            expected_generation=link.provision_generation,
        )
    )
    if link.initial_chat_auto_update and not reuse_prepared_resources:
        from apps.lens_bridge.services.chat_auto_update import dispatch_check

        transaction.on_commit(lambda: dispatch_check(knowledge_source_id), robust=True)


def _orphan_knowledge_source_needs_enqueue(knowledge_source_id: int) -> bool:
    """Return True when no live lease or future retry already covers the KS."""
    now = timezone.now()
    knowledge_source = (
        LensKnowledgeSource.all_objects.filter(pk=knowledge_source_id)
        .only(
            "id",
            "lifecycle_status",
            "teardown_claimed_at",
            "teardown_next_retry_at",
            "teardown_state_json",
        )
        .first()
    )
    if knowledge_source is None:
        return False
    if knowledge_source.lifecycle_status == LensKnowledgeSource.LifecycleStatus.DELETED:
        return False
    if teardown_blocking.retry_exhausted(knowledge_source.teardown_state_json):
        return False
    if (
        knowledge_source.teardown_claimed_at
        and knowledge_source.teardown_claimed_at
        > now - timedelta(seconds=TEARDOWN_CLAIM_TTL_SECONDS)
    ):
        return False
    if (
        knowledge_source.teardown_next_retry_at
        and knowledge_source.teardown_next_retry_at > now
    ):
        return False
    return True


def _enqueue_orphan_knowledge_source_teardown(
    knowledge_source_id: int,
) -> None:
    """Enqueue durable KS teardown when no backoff/lease already covers it."""
    if not _orphan_knowledge_source_needs_enqueue(knowledge_source_id):
        return
    from apps.lens_bridge.services.knowledge_source_teardown import _queue_teardown

    _queue_teardown(knowledge_source_id)


def _assistant_still_owned_by_chat_resources(
    link: LensSessionLink,
    assistant_uuid: uuid_lib.UUID,
) -> bool:
    """Never compensate an Assistant adopted by another live Chat or KS."""

    return (
        LensSessionLink.all_objects.filter(
            organization_id=link.organization_id,
            sl_assistant_uuid=assistant_uuid,
        )
        .exclude(pk=link.pk)
        .exclude(lifecycle_status=LensSessionLink.LifecycleStatus.DELETED)
        .exists()
        or LensKnowledgeSource.all_objects.filter(
            organization_id=link.organization_id,
            sl_assistant_uuid=assistant_uuid,
        )
        .exclude(lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETED)
        .exists()
    )


def _cleanup_orphan_knowledge_source(
    knowledge_source: LensKnowledgeSource,
    *,
    owner_session_link_id: int,
) -> None:
    """Durably tear down a KS that could not be attached to its Chat.

    Prefer an owner-aware inline teardown. ``busy`` / ``scheduled`` already have
    a live worker or a recorded ``teardown_next_retry_at`` for reconciler, so
    they are not re-queued. Unexpected failures enqueue only when no live lease
    or future retry is already recorded (avoids IncompleteError no-op Celery).
    """
    from apps.lens_bridge.services.knowledge_source_teardown import (
        run_knowledge_source_teardown,
    )

    LensKnowledgeSource.all_objects.filter(pk=knowledge_source.id).exclude(
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETED
    ).update(
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETING,
        status_detail="Knowledge source deletion is queued.",
        updated_at=timezone.now(),
    )
    try:
        result = run_knowledge_source_teardown(
            knowledge_source_id=knowledge_source.id,
            owner_session_link_id=owner_session_link_id,
        )
        status = str(result.get("status") or "")
        if status in {"deleted", "busy", "scheduled"}:
            return
        raise RuntimeError("Knowledge Source teardown is " + status)
    except Exception:
        logger.exception(
            "orphan knowledge source cleanup deferred knowledge_source_id=%s",
            knowledge_source.id,
        )
        _enqueue_orphan_knowledge_source_teardown(knowledge_source.id)


@transaction.atomic
def _record_late_source_lens_resource(
    link_id: int,
    *,
    field: str,
    resource_uuid: uuid_lib.UUID,
    error: str,
) -> None:
    """Reopen teardown when immediate compensation cannot delete a late resource."""
    if field not in {"sl_session_uuid", "sl_assistant_uuid"}:
        raise ValueError("Unsupported late SourceLens resource field.")
    # Provisioning responses may arrive after an explicit force delete has
    # soft-deleted the control-plane row.  Keep using that row only to record
    # the late remote identity for audit; never recreate active lifecycle work.
    link = LensSessionLink.all_objects.select_for_update().get(pk=link_id)
    forced_cleanup = teardown_blocking.forced_remote_cleanup(
        link.teardown_state_json
    )
    if link.is_deleted and forced_cleanup.get("status") == "skipped":
        # A late response from a fenced provisioning task must not resurrect a
        # Chat that was explicitly force-deleted while its Gateway was offline.
        # Keep the UUID in the force-delete audit record without reopening any
        # lifecycle or cleanup work.
        resource_kind = "session" if field == "sl_session_uuid" else "assistant"
        late_resources = list(forced_cleanup.get("late_remote_resources") or [])
        marker = {
            "kind": resource_kind,
            "remote_uuid": str(resource_uuid),
            "error": error[:1000],
            "updated_at": timezone.now().isoformat(),
        }
        if not any(
            item.get("kind") == resource_kind
            and item.get("remote_uuid") == marker["remote_uuid"]
            for item in late_resources
            if isinstance(item, dict)
        ):
            late_resources.append(marker)
        forced_cleanup["late_remote_resources"] = late_resources
        state = dict(link.teardown_state_json or {})
        state[teardown_blocking.FORCED_REMOTE_CLEANUP_KEY] = forced_cleanup
        link.teardown_state_json = state
        link.save(update_fields=["teardown_state_json", "updated_at"])
        return
    if (
        field == "sl_assistant_uuid"
        and _assistant_still_owned_by_chat_resources(link, resource_uuid)
    ):
        return
    existing = getattr(link, field)
    if (
        link.lifecycle_status in {
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.READY,
        }
        and link.cleanup_intent != LensSessionLink.CleanupIntent.DELETE_SESSION
    ):
        if existing != resource_uuid:
            kind = "session" if field == "sl_session_uuid" else "assistant"
            resources = _late_remote_uuids(link, kind)
            resources.add(resource_uuid)
            _retain_failed_late_resources(link, kind, sorted(resources, key=str))
            link.save(update_fields=["provision_state_json", "updated_at"])
        # A newer worker can still adopt this resource. Never delete it based
        # on a stale observation made before its own response arrived.
        return
    if (
        link.lifecycle_status == LensSessionLink.LifecycleStatus.FAILED
        and link.cleanup_intent == LensSessionLink.CleanupIntent.NONE
    ):
        # A late response to failed preparation is still owned by this Chat.
        # Keep it in the journal for retry/deletion instead of tearing down
        # the entire preserved workspace.
        if existing not in {None, resource_uuid}:
            kind = "session" if field == "sl_session_uuid" else "assistant"
            resources = _late_remote_uuids(link, kind)
            resources.add(resource_uuid)
            _retain_failed_late_resources(link, kind, sorted(resources, key=str))
            link.save(update_fields=["provision_state_json", "updated_at"])
        else:
            setattr(link, field, resource_uuid)
            link.save(update_fields=[field, "updated_at"])
        return
    if existing not in {None, resource_uuid}:
        resource_kind = "session" if field == "sl_session_uuid" else "assistant"
        late_resources = _late_remote_uuids(link, resource_kind)
        late_resources.add(resource_uuid)
        _retain_failed_late_resources(
            link,
            resource_kind,
            sorted(late_resources, key=str),
        )
        update_fields = [
            "provision_state_json",
            "lifecycle_error",
            "updated_at",
        ]
    else:
        setattr(link, field, resource_uuid)
        update_fields = [field, "lifecycle_error", "updated_at"]
    delete_session = (
        link.lifecycle_status
        in {
            LensSessionLink.LifecycleStatus.DELETING,
            LensSessionLink.LifecycleStatus.DELETED,
        }
        or link.cleanup_intent == LensSessionLink.CleanupIntent.DELETE_SESSION
        or link.status == LensSessionLink.Status.ARCHIVED
    )
    cleanup_intent = (
        LensSessionLink.CleanupIntent.DELETE_SESSION
        if delete_session
        else LensSessionLink.CleanupIntent.RESET_FOR_RETRY
    )
    link.lifecycle_error = error[:2000]
    link.lifecycle_error_state_json = lifecycle_error_state_from_exception(
        RuntimeError(link.lifecycle_error)
    )
    link.cleanup_intent = cleanup_intent
    link.cleanup_status = LensSessionLink.CleanupStatus.PENDING
    teardown_state = dict(link.teardown_state_json or {})
    teardown_state["intent"] = cleanup_intent
    link.teardown_state_json = teardown_state
    update_fields.extend(
        [
            "lifecycle_error_state_json",
            "cleanup_intent",
            "cleanup_status",
            "teardown_state_json",
        ]
    )
    link.teardown_claim_token = None
    link.teardown_claimed_at = None
    link.teardown_next_retry_at = None
    update_fields.extend(
        [
            "teardown_claim_token",
            "teardown_claimed_at",
            "teardown_next_retry_at",
        ]
    )
    link.provision_claim_token = None
    link.provision_claimed_at = None
    link.provision_next_retry_at = None
    link.provision_generation += 1
    link.provision_poll_sequence = 0
    update_fields.extend(
        [
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "provision_generation",
            "provision_poll_sequence",
        ]
    )
    if delete_session:
        link.lifecycle_status = LensSessionLink.LifecycleStatus.DELETING
        link.status = LensSessionLink.Status.ARCHIVED
        link.provision_phase = LensSessionLink.ProvisionPhase.DELETING
        link.provision_detail = "Deleting a resource returned after Chat deletion."
    else:
        link.lifecycle_status = LensSessionLink.LifecycleStatus.FAILED
        link.status = LensSessionLink.Status.ACTIVE
        link.provision_phase = LensSessionLink.ProvisionPhase.CLEANING_UP
        link.provision_detail = "Cleaning up a late resource from failed preparation."
    update_fields.extend(
        [
            "lifecycle_status",
            "status",
            "provision_phase",
            "provision_detail",
        ]
    )
    link.save(update_fields=update_fields)
    transaction.on_commit(lambda: _queue_teardown_or_record_error(link.id))


def _compensate_late_session(
    link_id: int,
    session_uuid: uuid_lib.UUID,
    *,
    user: AbstractBaseUser,
) -> None:
    link = LensSessionLink.all_objects.filter(pk=link_id).first()
    if (
        link is not None
        and link.lifecycle_status in {
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.FAILED,
            LensSessionLink.LifecycleStatus.READY,
        }
        and link.cleanup_intent == LensSessionLink.CleanupIntent.NONE
    ):
        _record_late_source_lens_resource(
            link_id,
            field="sl_session_uuid",
            resource_uuid=session_uuid,
            error="Late session returned after failed Chat preparation.",
        )
        return
    if link is not None and link.sl_session_uuid == session_uuid:
        # A newer retry may have adopted the same idempotently recovered
        # session while the stale worker was returning. It is no longer an
        # orphan for the old worker to delete.
        return
    try:
        sl_client.request_json(
            "DELETE",
            f"/api/lens/sessions/{session_uuid}/",
            hfl_user=user,
        )
    except Exception as exc:
        if _source_lens_not_found(exc):
            return
        _record_late_source_lens_resource(
            link_id,
            field="sl_session_uuid",
            resource_uuid=session_uuid,
            error=f"Late session compensation failed: {exc}",
        )


def _compensate_late_assistant(
    link_id: int,
    assistant_uuid: uuid_lib.UUID,
) -> None:
    link = (
        LensSessionLink.objects.select_related("organization")
        .filter(pk=link_id)
        .first()
    )
    if link is None:
        return
    if (
        link.lifecycle_status in {
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.FAILED,
            LensSessionLink.LifecycleStatus.READY,
        }
        and link.cleanup_intent == LensSessionLink.CleanupIntent.NONE
    ):
        _record_late_source_lens_resource(
            link_id,
            field="sl_assistant_uuid",
            resource_uuid=assistant_uuid,
            error="Late Assistant returned after failed Chat preparation.",
        )
        return
    if link.sl_assistant_uuid == assistant_uuid or (
        link.knowledge_source_id
        and LensKnowledgeSource.objects.filter(
            pk=link.knowledge_source_id,
            sl_assistant_uuid=assistant_uuid,
        ).exists()
    ):
        # A newer generation may have bound this exact Assistant while the
        # stale worker was waiting for its response. Never delete an adopted
        # remote resource.
        return
    if _assistant_still_owned_by_chat_resources(link, assistant_uuid):
        return
    try:
        from apps.lens_bridge.services.assistants import _delete_sl_assistant

        _delete_sl_assistant(assistant_uuid)
        assistant_access.soft_delete_assistant_link(
            link.organization,
            assistant_uuid,
        )
    except Exception as exc:
        if _source_lens_not_found(exc):
            return
        _record_late_source_lens_resource(
            link_id,
            field="sl_assistant_uuid",
            resource_uuid=assistant_uuid,
            error=f"Late assistant compensation failed: {exc}",
        )


def _claim_copilot_chat_teardown(session_link_id: int) -> tuple[str | None, str]:
    now = timezone.now()
    with transaction.atomic():
        link = (
            LensSessionLink.objects.select_for_update()
            .filter(pk=session_link_id)
            .first()
        )
        if link is None:
            return None, "missing"
        if link.lifecycle_status == LensSessionLink.LifecycleStatus.DELETED:
            return None, "deleted"
        if link.cleanup_intent == LensSessionLink.CleanupIntent.NONE:
            legacy_intent = str((link.teardown_state_json or {}).get("intent") or "")
            if (
                link.lifecycle_status == LensSessionLink.LifecycleStatus.DELETING
                and not legacy_intent
            ):
                legacy_intent = _TEARDOWN_INTENT_DELETE
            if (
                link.lifecycle_status == LensSessionLink.LifecycleStatus.DELETING
                and legacy_intent
                in {_TEARDOWN_INTENT_DELETE, _TEARDOWN_INTENT_RESET_FOR_RETRY}
            ):
                link.cleanup_intent = legacy_intent
                link.cleanup_status = LensSessionLink.CleanupStatus.PENDING
                if legacy_intent == _TEARDOWN_INTENT_RESET_FOR_RETRY:
                    link.lifecycle_status = LensSessionLink.LifecycleStatus.FAILED
        delete_cleanup = (
            link.cleanup_intent == LensSessionLink.CleanupIntent.DELETE_SESSION
            and link.lifecycle_status == LensSessionLink.LifecycleStatus.DELETING
        )
        reset_cleanup = (
            link.cleanup_intent == LensSessionLink.CleanupIntent.RESET_FOR_RETRY
            and link.lifecycle_status == LensSessionLink.LifecycleStatus.FAILED
        )
        if not (delete_cleanup or reset_cleanup):
            return None, str(link.lifecycle_status)
        if link.cleanup_status == LensSessionLink.CleanupStatus.COMPLETE:
            return None, "complete"
        if teardown_blocking.retry_exhausted(link.teardown_state_json):
            return None, "retry_exhausted"
        if link.teardown_claimed_at and link.teardown_claimed_at > now - timedelta(
            seconds=TEARDOWN_CLAIM_TTL_SECONDS
        ):
            return None, "busy"
        if link.teardown_next_retry_at and link.teardown_next_retry_at > now:
            return None, "scheduled"
        claim_token = uuid_lib.uuid4()
        link.teardown_attempts += 1
        link.cleanup_status = LensSessionLink.CleanupStatus.RUNNING
        link.teardown_claim_token = claim_token
        link.teardown_claimed_at = now
        link.teardown_next_retry_at = next_retry_at(link.teardown_attempts)
        link.save(
            update_fields=[
                "teardown_attempts",
                "lifecycle_status",
                "cleanup_intent",
                "cleanup_status",
                "teardown_claim_token",
                "teardown_claimed_at",
                "teardown_next_retry_at",
                "updated_at",
            ]
        )
    return str(claim_token), "claimed"


def _source_lens_not_found(exc: Exception) -> bool:
    return (
        isinstance(exc, sl_client.LensBridgeError)
        and getattr(exc, "status_code", None) == 404
    )


def _teardown_step(
    state: dict[str, Any],
    step: str,
    *,
    status: str,
    error: str = "",
) -> None:
    state[step] = {
        "status": status,
        "error": error[:1000],
        "updated_at": timezone.now().isoformat(),
    }


def _update_chat_claim(
    link: LensSessionLink,
    claim_token: str,
    *fields: str,
) -> None:
    """Persist intermediate Chat teardown state under the current lease."""

    values = {field: getattr(link, field) for field in fields}
    values["updated_at"] = timezone.now()
    updated = LensSessionLink.objects.filter(
        pk=link.id,
        teardown_claim_token=claim_token,
        cleanup_status=LensSessionLink.CleanupStatus.RUNNING,
    ).update(**values)
    if updated != 1:
        raise ChatTeardownIncompleteError("Chat teardown lease was lost.")


@transaction.atomic
def _claim_shared_chat_resource_teardown(
    *,
    knowledge_source: LensKnowledgeSource,
    owner_session_link_id: int,
    claim_token: str | None = None,
) -> bool:
    """Claim/confirm final cleanup or durably detach this Chat under a KS lock."""
    from apps.lens_bridge.services.user_lifecycle import pending_chat_cleanup_q

    locked_ks = (
        LensKnowledgeSource.all_objects.select_for_update()
        .filter(pk=knowledge_source.pk)
        .first()
    )
    if locked_ks is None:
        raise ChatTeardownIncompleteError("Chat Knowledge Source is missing.")

    if locked_ks.lifecycle_status == LensKnowledgeSource.LifecycleStatus.DELETED:
        # A worker can finish KS cleanup before persisting the Chat detach.
        # Resume that finalization, not the shared-session-only branch. A
        # terminal label without matching resource evidence is not sufficient.
        workspace_deleted = LensWorkspaceBinding.all_objects.filter(
            organization_id=locked_ks.organization_id,
            knowledge_source_id=locked_ks.pk,
            state=LensWorkspaceBinding.State.DELETED,
        ).exists()
        if (
            not workspace_deleted
            or locked_ks.sl_assistant_uuid is not None
            or locked_ks.sl_datasource_uuid is not None
        ):
            raise ChatTeardownIncompleteError(
                "Knowledge Source is deleted but resource cleanup is incomplete."
            )
        return True

    def detach_session_only() -> None:
        if claim_token is None:
            return
        detached = (
            LensSessionLink.objects.select_for_update()
            .filter(
                pk=owner_session_link_id,
                knowledge_source_id=locked_ks.id,
                teardown_claim_token=claim_token,
                cleanup_status=LensSessionLink.CleanupStatus.RUNNING,
                sl_session_uuid__isnull=True,
            )
            .first()
        )
        if detached is None:
            raise ChatTeardownIncompleteError(
                "Chat session-only cleanup lease was lost."
            )
        state = dict(detached.teardown_state_json or {})
        state[_SHARED_SESSION_ONLY_STATE_KEY] = {
            "knowledge_source_id": locked_ks.id,
            "assistant_uuid": str(
                detached.sl_assistant_uuid or locked_ks.sl_assistant_uuid or ""
            ),
        }
        detached.knowledge_source = None
        detached.sl_assistant_uuid = None
        detached.teardown_state_json = state
        detached.save(
            update_fields=[
                "knowledge_source",
                "sl_assistant_uuid",
                "teardown_state_json",
                "updated_at",
            ]
        )

    resource_state = dict(locked_ks.teardown_state_json or {})
    current_owner = resource_state.get("chat_cleanup_owner_session_id")
    if locked_ks.lifecycle_status == LensKnowledgeSource.LifecycleStatus.DELETING:
        if str(current_owner or "") == str(owner_session_link_id):
            return True
        if current_owner:
            detach_session_only()
            return False
        if (
            not resource_state.get("shared_chat_resources")
            and not (
                locked_ks.teardown_claimed_at
                and locked_ks.teardown_claimed_at
                > timezone.now() - timedelta(seconds=TEARDOWN_CLAIM_TTL_SECONDS)
            )
            and not LensSessionLink.all_objects.filter(
                knowledge_source_id=locked_ks.id,
            ).exclude(pk=owner_session_link_id).filter(pending_chat_cleanup_q()).exists()
        ):
            # Older 1:1 Chat deletions may have begun KS cleanup before the
            # durable owner marker existed. Adopt only that exclusive legacy
            # case; shared resources without an owner remain fail-closed.
            resource_state["chat_cleanup_owner_session_id"] = owner_session_link_id
            locked_ks.teardown_state_json = resource_state
            locked_ks.save(update_fields=["teardown_state_json", "updated_at"])
            return True
        raise ChatTeardownIncompleteError(
            "Knowledge Source cleanup ownership is unavailable."
        )
    if locked_ks.lifecycle_status != LensKnowledgeSource.LifecycleStatus.READY:
        return False
    # A deleting Chat with no visible UUID can still have an unresolved remote
    # create journal. Finalization is serialized on KS; do not lock sibling
    # Chat rows in the opposite order to request_copilot_chat_teardown.
    if (
        LensSessionLink.all_objects.filter(knowledge_source_id=locked_ks.id)
        .exclude(pk=owner_session_link_id)
        .filter(pending_chat_cleanup_q())
        .exists()
    ):
        detach_session_only()
        return False
    resource_state["chat_cleanup_owner_session_id"] = owner_session_link_id
    locked_ks.teardown_state_json = resource_state
    locked_ks.lifecycle_status = LensKnowledgeSource.LifecycleStatus.DELETING
    locked_ks.status_detail = "Shared Chat resource cleanup is queued."
    locked_ks.save(
        update_fields=[
            "lifecycle_status",
            "status_detail",
            "teardown_state_json",
            "updated_at",
        ]
    )
    return True


def run_copilot_chat_teardown(*, session_link_id: int) -> dict[str, Any]:
    claim_token, claim_status = _claim_copilot_chat_teardown(session_link_id)
    if claim_token is None:
        return {"session_link_id": session_link_id, "status": claim_status}
    link = (
        LensSessionLink.objects.select_related(
            "knowledge_source",
            "knowledge_source__workspace_binding",
            "hfl_user",
            "organization",
            "chat_binding",
        )
        .filter(pk=session_link_id)
        .first()
    )
    if link is None:
        return {"session_link_id": session_link_id, "status": "missing"}

    org = link.organization
    user = link.hfl_user
    critical_errors: list[str] = []
    warnings: list[str] = []
    teardown_state = dict(link.teardown_state_json or {})
    forced_remote_cleanup_pending = teardown_blocking.remote_cleanup_pending(
        teardown_state
    )
    teardown_intent = str(link.cleanup_intent or teardown_state.get("intent") or "")
    if teardown_intent not in {
        _TEARDOWN_INTENT_DELETE,
        _TEARDOWN_INTENT_RESET_FOR_RETRY,
    }:
        teardown_intent = _TEARDOWN_INTENT_DELETE
    teardown_state["intent"] = teardown_intent

    if link.active_run_uuid:
        try:
            sl_client.request_json(
                "POST",
                f"/api/lens/runs/{link.active_run_uuid}/cancel/",
                hfl_user=user,
            )
        except Exception as exc:
            if not _source_lens_not_found(exc):
                warnings.append(f"cancel_run: {exc}")
                _teardown_step(
                    teardown_state, "cancel_run", status="warning", error=str(exc)
                )
            else:
                _teardown_step(teardown_state, "cancel_run", status="success")
        else:
            _teardown_step(teardown_state, "cancel_run", status="success")

    share_cleanup_complete = True
    try:
        from apps.lens_bridge.services.copilot_sharing import (
            revoke_session_shares,
        )

        revoked_share_count = revoke_session_shares(link)
        _teardown_step(teardown_state, "revoke_shares", status="success")
        teardown_state["revoke_shares"]["count"] = revoked_share_count
    except Exception as exc:
        share_cleanup_complete = False
        critical_errors.append(f"revoke_shares: {exc}")
        _teardown_step(
            teardown_state,
            "revoke_shares",
            status="retry",
            error=str(exc),
        )

    session_recovery_failed = False
    journal_session_uuid = None
    if share_cleanup_complete:
        try:
            journal_session_uuid = _recover_journal_resource(
                link,
                _SESSION_CREATE_OPERATION,
                hfl_user=user,
            )
        except Exception as exc:
            session_recovery_failed = True
            critical_errors.append(f"recover_session_operation: {exc}")
    session_uuids = {
        item
        for item in (link.sl_session_uuid, journal_session_uuid)
        if item is not None
    }
    session_uuids.update(_late_remote_uuids(link, "session"))
    failed_session_uuids: list[uuid_lib.UUID] = []
    if share_cleanup_complete:
        for session_uuid in sorted(session_uuids, key=str):
            try:
                sl_client.request_json(
                    "DELETE",
                    f"/api/lens/sessions/{session_uuid}/",
                    hfl_user=user,
                )
            except Exception as exc:
                if not _source_lens_not_found(exc):
                    failed_session_uuids.append(session_uuid)
                    critical_errors.append(f"delete_session {session_uuid}: {exc}")
    else:
        failed_session_uuids = sorted(session_uuids, key=str)
    link.sl_session_uuid = failed_session_uuids[0] if failed_session_uuids else None
    if journal_session_uuid and journal_session_uuid not in failed_session_uuids:
        _set_operation_status(
            link,
            _SESSION_CREATE_OPERATION,
            status="compensated",
        )
    _retain_failed_late_resources(
        link,
        "session",
        failed_session_uuids,
    )
    if not share_cleanup_complete:
        _teardown_step(
            teardown_state,
            "delete_session",
            status="blocked",
            error="Shared Q&A revocation must finish before session deletion.",
        )
    elif failed_session_uuids or session_recovery_failed:
        detail = "; ".join(
            error
            for error in critical_errors
            if error.startswith(("delete_session ", "recover_session_operation:"))
        )
        _teardown_step(
            teardown_state,
            "delete_session",
            status="retry",
            error=detail,
        )
    else:
        _teardown_step(teardown_state, "delete_session", status="success")
    _update_chat_claim(
        link,
        claim_token,
        "sl_session_uuid",
        "provision_state_json",
    )

    session_cleanup_complete = (
        share_cleanup_complete
        and not failed_session_uuids
        and not session_recovery_failed
    )
    assistant_recovery_failed = False
    journal_assistant_uuid: uuid_lib.UUID | None = None
    failed_assistant_uuids: list[uuid_lib.UUID] = []
    ks = link.knowledge_source
    cleanup_waiting_for_conversion_stop = False
    workspace_safety_blocked = False
    workspace_retry_exhausted = False
    workspace_blocking: dict[str, Any] = {}
    prepare_slot_release_safe = False
    assistant_uuids: set[uuid_lib.UUID] = set()
    shared_session_only = bool(
        teardown_state.get(_SHARED_SESSION_ONLY_STATE_KEY)
    )
    if (
        teardown_intent == _TEARDOWN_INTENT_DELETE
        and session_cleanup_complete
        and ks is not None
        and not shared_session_only
    ):
        owns_shared_resource_cleanup = _claim_shared_chat_resource_teardown(
            knowledge_source=ks,
            owner_session_link_id=link.id,
            claim_token=claim_token,
        )
        if not owns_shared_resource_cleanup:
            shared_session_only = True
            link.refresh_from_db(
                fields=[
                    "sl_assistant_uuid",
                    "knowledge_source",
                    "teardown_state_json",
                ]
            )
            marker = (link.teardown_state_json or {}).get(
                _SHARED_SESSION_ONLY_STATE_KEY
            )
            if not isinstance(marker, dict):
                raise ChatTeardownIncompleteError(
                    "Session-only cleanup ownership was not recorded."
                )
            teardown_state[_SHARED_SESSION_ONLY_STATE_KEY] = marker
            ks = None
    if session_cleanup_complete:
        if not shared_session_only:
            try:
                journal_assistant_uuid = _recover_journal_resource(
                    link,
                    _ASSISTANT_CREATE_OPERATION,
                )
            except Exception as exc:
                assistant_recovery_failed = True
                critical_errors.append(f"recover_assistant_operation: {exc}")
        assistant_uuids = {
            item for item in (link.sl_assistant_uuid, journal_assistant_uuid)
            if item is not None
        }
        assistant_uuids.update(_late_remote_uuids(link, "assistant"))
        if shared_session_only or ks is None:
            # Detached historical rows may have lost their session-only
            # marker. A creation journal alone is not proof that this Chat
            # may delete an Assistant still owned by another Chat or KS.
            marker = teardown_state.get(_SHARED_SESSION_ONLY_STATE_KEY) or {}
            shared_uuid = str(marker.get("assistant_uuid") or "")
            assistant_uuids = {
                item
                for item in assistant_uuids
                if str(item) != shared_uuid
                and not _assistant_still_owned_by_chat_resources(link, item)
            }
        for assistant_uuid in sorted(assistant_uuids, key=str):
            try:
                from apps.lens_bridge.services.assistants import (
                    _delete_sl_assistant,
                )

                _delete_sl_assistant(assistant_uuid)
                assistant_access.soft_delete_assistant_link(org, assistant_uuid)
            except Exception as exc:
                failed_assistant_uuids.append(assistant_uuid)
                critical_errors.append(f"delete_assistant {assistant_uuid}: {exc}")
        link.sl_assistant_uuid = (
            failed_assistant_uuids[0] if failed_assistant_uuids else None
        )
        if (
            journal_assistant_uuid
            and journal_assistant_uuid not in failed_assistant_uuids
        ):
            _set_operation_status(
                link,
                _ASSISTANT_CREATE_OPERATION,
                status="compensated",
            )
        _retain_failed_late_resources(
            link,
            "assistant",
            failed_assistant_uuids,
        )
        if ks is not None:
            deleted_assistant_uuids = assistant_uuids.difference(failed_assistant_uuids)
            if ks.sl_assistant_uuid in deleted_assistant_uuids:
                LensKnowledgeSource.objects.filter(
                    pk=ks.id,
                    sl_assistant_uuid=ks.sl_assistant_uuid,
                ).update(sl_assistant_uuid=None, updated_at=timezone.now())
                ks.sl_assistant_uuid = None
        if failed_assistant_uuids or assistant_recovery_failed:
            detail = "; ".join(
                error
                for error in critical_errors
                if error.startswith(
                    ("delete_assistant ", "recover_assistant_operation:")
                )
            )
            _teardown_step(
                teardown_state,
                "delete_assistant",
                status="retry",
                error=detail,
            )
        else:
            _teardown_step(
                teardown_state,
                "delete_assistant",
                status="success",
            )
    else:
        _teardown_step(
            teardown_state,
            "delete_assistant",
            status="blocked",
            error="Session deletion must finish before Assistant deletion.",
        )
    _update_chat_claim(
        link,
        claim_token,
        "sl_assistant_uuid",
        "provision_state_json",
    )

    if (
        ks is not None
        and session_cleanup_complete
        and not failed_assistant_uuids
        and not assistant_recovery_failed
    ):
        try:
            from apps.lens_bridge.services.knowledge_source_teardown import (
                chat_workspace_quarantine_confirmed,
                run_knowledge_source_teardown,
            )

            result = run_knowledge_source_teardown(
                knowledge_source_id=ks.id,
                owner_session_link_id=link.id,
            )
            if result.get("status") not in {"deleted"}:
                raise RuntimeError(
                    "Knowledge Source teardown is " + str(result.get("status"))
                )
            link.knowledge_source = None
            link.sl_assistant_uuid = None
            _update_chat_claim(
                link,
                claim_token,
                "knowledge_source",
                "sl_assistant_uuid",
                "provision_state_json",
            )
            _teardown_step(teardown_state, "delete_assistant", status="success")
            _teardown_step(teardown_state, "cleanup_workspace", status="success")
        except Exception as exc:
            critical_errors.append(f"cleanup_workspace: {exc}")
            latest_ks_teardown_state = (
                LensKnowledgeSource.all_objects.filter(pk=ks.id)
                .values_list("teardown_state_json", flat=True)
                .first()
                or {}
            )
            if isinstance(latest_ks_teardown_state, dict):
                candidate_blocking = latest_ks_teardown_state.get("blocking")
                if isinstance(candidate_blocking, dict):
                    workspace_blocking = candidate_blocking
                workspace_safety_blocked = teardown_blocking.is_safety_blocking(
                    latest_ks_teardown_state
                )
                workspace_retry_exhausted = teardown_blocking.retry_exhausted(
                    latest_ks_teardown_state
                )
                prepare_slot_release_safe = chat_workspace_quarantine_confirmed(
                    latest_ks_teardown_state,
                )
            cleanup_waiting_for_conversion_stop = bool(
                isinstance(latest_ks_teardown_state, dict)
                and (latest_ks_teardown_state.get("cancel_conversion") or {}).get(
                    "status"
                )
                == "waiting"
            )
            _teardown_step(
                teardown_state, "cleanup_workspace", status="retry", error=str(exc)
            )
    elif ks is None:
        _teardown_step(teardown_state, "cleanup_workspace", status="success")
    else:
        dependency = (
            "Session deletion must finish before workspace cleanup."
            if not session_cleanup_complete
            else "Assistant deletion must finish before workspace cleanup."
        )
        _teardown_step(
            teardown_state,
            "cleanup_workspace",
            status="blocked",
            error=dependency,
        )

    reset_for_retry = teardown_intent == _TEARDOWN_INTENT_RESET_FOR_RETRY
    blocking: dict[str, Any] = {}
    if critical_errors:
        if workspace_blocking:
            blocking_reason = str(
                workspace_blocking.get("reason") or "conversion_stop_unconfirmed"
            )
            blocking_task_id = str(workspace_blocking.get("task_id") or "")
            blocking_remote_status = str(workspace_blocking.get("remote_status") or "")
            blocking_stop_source = str(
                workspace_blocking.get("stop_confirmation_source") or ""
            )
        else:
            # Exception messages may contain transient details. Use the stable
            # step prefix for the retry fingerprint and retain full details in
            # lifecycle_error.
            blocking_reason = str(critical_errors[0].split(":", 1)[0])[:300]
            blocking_task_id = ""
            blocking_remote_status = ""
            blocking_stop_source = ""
        if workspace_blocking:
            blocking = dict(workspace_blocking)
            teardown_state["blocking"] = blocking
        else:
            teardown_state, blocking = teardown_blocking.record_blocking(
                teardown_state,
                reason=blocking_reason,
                task_id=blocking_task_id,
                gateway_link_id=link.gateway_link_id,
                remote_status=blocking_remote_status,
                stop_confirmation_source=blocking_stop_source,
            )
    else:
        teardown_state = teardown_blocking.clear_blocking(teardown_state)
    slot_generation = (
        LensGatewayChatSlot.objects.filter(session_link_id=link.id)
        .values_list("session_generation", flat=True)
        .first()
    )
    if prepare_slot_release_safe:
        teardown_state["prepare_slot_release_barrier"] = {
            "status": "satisfied",
            "reason": "workspace_quarantined",
            "session_generation": int(
                slot_generation
                if slot_generation is not None
                else link.provision_generation
            ),
            "updated_at": timezone.now().isoformat(),
        }
    retry_exhausted = bool(
        blocking.get(teardown_blocking.RETRY_EXHAUSTED_KEY)
    )
    if critical_errors and forced_remote_cleanup_pending:
        retry_exhausted = False
        blocking[teardown_blocking.RETRY_EXHAUSTED_KEY] = False
        teardown_state["blocking"] = blocking
    cleanup_blocked = (
        cleanup_waiting_for_conversion_stop
        or workspace_safety_blocked
        or workspace_retry_exhausted
        or retry_exhausted
    )
    if critical_errors:
        link.lifecycle_status = (
            LensSessionLink.LifecycleStatus.FAILED
            if reset_for_retry
            else LensSessionLink.LifecycleStatus.DELETING
        )
        link.status = (
            LensSessionLink.Status.ACTIVE
            if reset_for_retry
            else LensSessionLink.Status.ARCHIVED
        )
        link.provision_phase = LensSessionLink.ProvisionPhase.CLEANING_UP
        link.cleanup_status = (
            LensSessionLink.CleanupStatus.BLOCKED
            if cleanup_blocked
            else LensSessionLink.CleanupStatus.PENDING
        )
        link.provision_detail = (
            "Remote cleanup is pending until the Private Data Gateway can complete it."
            if forced_remote_cleanup_pending
            else "Chat cleanup failed. Retry the deletion or use Force Cleanup if available."
            if retry_exhausted or workspace_retry_exhausted
            else (
                "Cleanup is waiting for a remote restore or conversion task to stop."
                if cleanup_waiting_for_conversion_stop or workspace_safety_blocked
                else "Chat cleanup is incomplete and will be retried."
            )
        )
        link.lifecycle_error = "; ".join([*critical_errors, *warnings])[:2000]
        link.lifecycle_error_state_json = lifecycle_error_state_from_exception(
            RuntimeError(link.lifecycle_error)
        )
    elif reset_for_retry:
        link.lifecycle_status = LensSessionLink.LifecycleStatus.FAILED
        link.status = LensSessionLink.Status.ACTIVE
        link.provision_phase = LensSessionLink.ProvisionPhase.QUEUED
        link.provision_detail = "Chat preparation failed. Retry to try again."
        link.cleanup_status = LensSessionLink.CleanupStatus.COMPLETE
        provision_error = str(teardown_state.get("provision_error") or "")
        link.lifecycle_error = "; ".join(
            item for item in [provision_error, *warnings] if item
        )[:2000]
        provision_error_state = teardown_state.get("provision_error_state")
        link.lifecycle_error_state_json = (
            dict(provision_error_state)
            if isinstance(provision_error_state, dict)
            else {}
        )
    else:
        if forced_remote_cleanup_pending:
            completed_cleanup = dict(
                teardown_state.get(teardown_blocking.FORCED_REMOTE_CLEANUP_KEY)
                or {}
            )
            completed_cleanup.update(
                {
                    "status": "complete",
                    "completed_at": timezone.now().isoformat(),
                }
            )
            teardown_state[
                teardown_blocking.FORCED_REMOTE_CLEANUP_KEY
            ] = completed_cleanup
        link.lifecycle_status = LensSessionLink.LifecycleStatus.DELETED
        link.status = LensSessionLink.Status.ARCHIVED
        link.provision_phase = LensSessionLink.ProvisionPhase.DELETED
        link.provision_detail = "Chat resources deleted."
        link.cleanup_status = LensSessionLink.CleanupStatus.COMPLETE
        link.lifecycle_error = "; ".join(warnings)[:2000]
        link.lifecycle_error_state_json = {}
    link.active_run_uuid = None
    link.active_run_status = ""
    link.teardown_state_json = teardown_state
    link.teardown_claim_token = None
    link.teardown_claimed_at = None
    if critical_errors:
        link.teardown_next_retry_at = (
            None
            if retry_exhausted or workspace_retry_exhausted
            else next_retry_at(
                int(
                    blocking.get("consecutive_attempts")
                    or link.teardown_attempts
                    or 1
                )
            )
        )
    else:
        link.teardown_next_retry_at = None
    final_query = LensSessionLink.objects.filter(
        pk=link.id,
        teardown_claim_token=claim_token,
        cleanup_status=LensSessionLink.CleanupStatus.RUNNING,
    )
    if not critical_errors:
        final_query = final_query.filter(
            sl_session_uuid__isnull=True,
            sl_assistant_uuid__isnull=True,
            knowledge_source__isnull=True,
        )
    updated = final_query.update(
        lifecycle_status=link.lifecycle_status,
        status=link.status,
        provision_phase=link.provision_phase,
        provision_detail=link.provision_detail,
        lifecycle_error=link.lifecycle_error,
        lifecycle_error_state_json=link.lifecycle_error_state_json,
        active_run_uuid=None,
        active_run_status="",
        teardown_state_json=teardown_state,
        cleanup_status=link.cleanup_status,
        teardown_claim_token=None,
        teardown_claimed_at=None,
        teardown_next_retry_at=link.teardown_next_retry_at,
        capacity_reservation_status=(
            LensSessionLink.CapacityReservationStatus.RELEASED
            if not critical_errors
            else link.capacity_reservation_status
        ),
        updated_at=timezone.now(),
    )
    if updated != 1:
        raise ChatTeardownIncompleteError("Chat teardown lease was lost.")
    if not critical_errors and link.backup_source_snapshot_id is not None:
        release_chat_usage(
            session_link_id=link.id,
            snapshot_id=link.backup_source_snapshot_id,
        )
    if slot_generation is not None and prepare_slot_release_safe:
        gateway_chat_queue.release_chat_prepare_slot(
            session_link_id=link.id,
            expected_generation=int(slot_generation),
        )
    if critical_errors:
        logger.warning(
            "chat teardown blocked chat_id=%s knowledge_source_id=%s "
            "gateway_link_id=%s task_id=%s remote_status=%s reason=%s "
            "attempts=%s retry_exhausted=%s safety_blocked=%s",
            link.id,
            ks.id if ks is not None else None,
            link.gateway_link_id,
            blocking.get("task_id"),
            blocking.get("remote_status"),
            blocking.get("reason"),
            blocking.get("consecutive_attempts"),
            retry_exhausted or workspace_retry_exhausted,
            workspace_safety_blocked or cleanup_waiting_for_conversion_stop,
        )
        raise ChatTeardownIncompleteError("; ".join(critical_errors))
    if slot_generation is not None and not prepare_slot_release_safe:
        gateway_chat_queue.release_chat_prepare_slot(
            session_link_id=link.id,
            expected_generation=int(slot_generation),
        )
    return {
        "session_link_id": link.id,
        "status": "retryable" if reset_for_retry else "deleted",
        "warnings": warnings,
        "gateway_untouched": True,
    }


@transaction.atomic
def _mark_provision_failed_by_id(
    session_link_id: int,
    claim_token: str,
    message: str,
    *,
    error_state: dict[str, Any] | None = None,
    expected_generation: int,
) -> None:
    locked = (
        LensSessionLink.objects.select_for_update(of=("self",))
        .select_related("knowledge_source")
        .filter(
            pk=session_link_id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if locked is None:
        return
    ks = locked.knowledge_source
    policy_state = (ks.sync_state_json or {}).get("conversion") if ks else None
    # A READY knowledge source has completed its heavy preparation. A restored
    # source with no conversion state has not dispatched a conversion yet.
    # Otherwise keep its slot: an orphaned remote task may still own it.
    release_slot = ks is None or (
        ks is not None
        and (
            (
                ks.status in {
                    LensKnowledgeSource.Status.READY,
                    LensKnowledgeSource.Status.DEGRADED,
                }
                and (
                    not isinstance(policy_state, dict)
                    or str(policy_state.get("status") or "") == "SUCCESS"
                )
            )
            or (
                policy_state is None
                and "restore_snapshot"
                in (ks.sync_state_json or {}).get("completed_phases", [])
            )
        )
    )
    locked.lifecycle_status = LensSessionLink.LifecycleStatus.FAILED
    locked.provision_phase = LensSessionLink.ProvisionPhase.QUEUED
    locked.provision_detail = "Chat preparation failed. Retry or delete this Chat."
    locked.lifecycle_error = (message or "provision failed")[:2000]
    locked.lifecycle_error_state_json = dict(error_state or {})
    locked.provision_claim_token = None
    locked.provision_claimed_at = None
    locked.provision_next_retry_at = None
    locked.cleanup_intent = LensSessionLink.CleanupIntent.NONE
    locked.cleanup_status = LensSessionLink.CleanupStatus.NONE
    if ks is None:
        locked.capacity_reservation_status = (
            LensSessionLink.CapacityReservationStatus.RELEASED
        )
    locked.save(
        update_fields=[
            "lifecycle_status", "provision_phase", "provision_detail",
            "lifecycle_error", "lifecycle_error_state_json",
            "provision_claim_token", "provision_claimed_at",
            "provision_next_retry_at", "cleanup_intent", "cleanup_status",
            "capacity_reservation_status", "updated_at",
        ]
    )
    if ks is None:
        if locked.backup_source_snapshot_id is not None:
            release_chat_usage(
                session_link_id=session_link_id,
                snapshot_id=locked.backup_source_snapshot_id,
            )
    if release_slot:
        released_gateway_id = gateway_chat_queue.release_chat_prepare_slot(
            session_link_id=session_link_id,
            expected_generation=expected_generation,
        )
        if released_gateway_id is None:
            if locked.gateway_link_id is not None:
                gateway_chat_queue.wake_gateway_queue(locked.gateway_link_id)


@transaction.atomic
def _transition_failed_provision_to_teardown(
    session_link_id: int,
    claim_token: str,
    *,
    message: str,
    error_state: dict[str, Any] | None = None,
) -> bool:
    """Fence retry and hand incomplete compensation to durable teardown."""
    link = (
        LensSessionLink.objects.select_for_update()
        .filter(
            pk=session_link_id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token=claim_token,
        )
        .first()
    )
    if link is None:
        return False
    link.lifecycle_status = LensSessionLink.LifecycleStatus.FAILED
    link.status = LensSessionLink.Status.ACTIVE
    link.provision_phase = LensSessionLink.ProvisionPhase.CLEANING_UP
    link.provision_detail = "Provisioning cleanup is incomplete and will be retried."
    link.lifecycle_error = message[:2000]
    link.lifecycle_error_state_json = dict(error_state or {})
    link.provision_claim_token = None
    link.provision_claimed_at = None
    link.provision_next_retry_at = None
    link.provision_generation += 1
    link.provision_poll_sequence = 0
    link.cleanup_intent = LensSessionLink.CleanupIntent.RESET_FOR_RETRY
    link.cleanup_status = LensSessionLink.CleanupStatus.PENDING
    link.teardown_attempts = 0
    link.teardown_claim_token = None
    link.teardown_claimed_at = None
    link.teardown_next_retry_at = None
    link.teardown_state_json = {
        "intent": _TEARDOWN_INTENT_RESET_FOR_RETRY,
        "provision_error": message[:2000],
        "provision_error_state": dict(error_state or {}),
    }
    link.save(
        update_fields=[
            "lifecycle_status",
            "status",
            "provision_phase",
            "provision_detail",
            "lifecycle_error",
            "lifecycle_error_state_json",
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "provision_generation",
            "provision_poll_sequence",
            "cleanup_intent",
            "cleanup_status",
            "teardown_attempts",
            "teardown_claim_token",
            "teardown_claimed_at",
            "teardown_next_retry_at",
            "teardown_state_json",
            "updated_at",
        ]
    )
    transaction.on_commit(lambda: _queue_teardown_or_record_error(link.id))
    if link.gateway_link_id is not None:
        # A failure before slot acquisition removes this session from the FIFO
        # head without releasing a slot. Wake the next waiter immediately; if
        # this session does own a slot, the occupied-slot count keeps the
        # Gateway fenced until teardown confirms cleanup.
        transaction.on_commit(
            lambda: gateway_chat_queue.wake_gateway_queue(link.gateway_link_id)
        )
    return True


def _assert_retry_public_gateway_capacity(*, session: LensSessionLink) -> None:
    """Recheck Public Gateway admission before a failed Chat is requeued."""
    from apps.lens_bridge.models import LensGatewayLink

    if (
        session.gateway_link_id is None
        or session.gateway_link.scope != LensGatewayLink.GatewayScope.PLATFORM
    ):
        return

    # A stale provisioning attempt with a durable reservation, or a failed
    # attempt that already owns a Knowledge Source, is resuming an existing
    # allocation. Rechecking it as an addition would count the same workspace
    # in both current usage and requested usage.
    if (
        session.capacity_reservation_status
        == LensSessionLink.CapacityReservationStatus.RESERVED
        and (
            session.lifecycle_status == LensSessionLink.LifecycleStatus.PROVISIONING
            or session.knowledge_source_id is not None
        )
    ):
        return

    from common.errors import AppError
    from common.extension_spi import get_quota_provider
    from apps.lens_bridge.services.public_gateway_capacity import (
        assert_public_gateway_capacity,
        lock_public_gateway_capacity,
        session_scope_occupancy,
    )
    from apps.subscription.services.interface import enforce_license_quota

    requested_bytes, unknown_size = session_scope_occupancy(session=session)
    Organization.objects.select_for_update().get(pk=session.organization_id)
    gateway = lock_public_gateway_capacity(gateway_link=session.gateway_link)
    assert_public_gateway_capacity(
        gateway_link=gateway,
        additional_bytes=requested_bytes,
        unknown_size=unknown_size,
    )

    provider = get_quota_provider()
    if provider is None:
        return
    limits = provider.get_limits(session.organization) or {}
    if "max_public_gateway_capacity_bytes" not in limits:
        raise AppError(
            code="SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
            status=503,
            retryable=True,
            title="Organization public gateway capacity is unavailable.",
            diagnostic="max_public_gateway_capacity_bytes missing from quota limits",
            meta={
                "quota_type": "max_public_gateway_capacity_bytes",
                "scope": "organization",
            },
        )
    enforce_license_quota(
        session.organization,
        "max_public_gateway_capacity_bytes",
        additional=requested_bytes,
    )
    from apps.subscription.services.interface import enforce_user_quota

    enforce_user_quota(
        session.organization, session.hfl_user_id,
        "max_public_gateway_capacity_bytes", additional=requested_bytes,
    )


@transaction.atomic
def retry_copilot_chat_provision(link: LensSessionLink) -> LensSessionLink:
    locked = (
        LensSessionLink.objects.select_for_update(of=("self",))
        .select_related(
            "gateway_link",
            "organization",
            "chat_binding__gateway_link",
        )
        .get(pk=link.pk)
    )
    if locked.lifecycle_status == LensSessionLink.LifecycleStatus.READY:
        return locked
    if locked.lifecycle_status not in {
        LensSessionLink.LifecycleStatus.PROVISIONING,
        LensSessionLink.LifecycleStatus.FAILED,
    }:
        raise ValidationError({"lifecycle_status": "Session is not retryable."})
    if locked.cleanup_status in {
        LensSessionLink.CleanupStatus.PENDING,
        LensSessionLink.CleanupStatus.RUNNING,
        LensSessionLink.CleanupStatus.BLOCKED,
    }:
        raise ValidationError(
            {
                "lifecycle_status": (
                    "Chat recovery must finish before preparation can be retried."
                )
            }
        )
    if _late_remote_uuids(locked, "assistant") or _late_remote_uuids(
        locked, "session"
    ):
        raise ValidationError(
            {"lifecycle_status": "Conflicting remote resources require Chat deletion."}
        )
    if (
        locked.lifecycle_status == LensSessionLink.LifecycleStatus.FAILED
        and locked.knowledge_source_id is None
        and (locked.sl_assistant_uuid or locked.sl_session_uuid)
    ):
        raise ValidationError(
            {"knowledge_source": "Remote Chat resources have no linked workspace."}
        )
    if (locked.provision_state_json or {}).get(_REUSE_RESOURCE_STATE_KEY):
        if (
            locked.lifecycle_status == LensSessionLink.LifecycleStatus.PROVISIONING
            and locked.provision_claimed_at is not None
            and locked.provision_claimed_at
            > timezone.now() - timedelta(seconds=PROVISION_CLAIM_TTL_SECONDS)
        ):
            return locked
        # Deletion locks KS before Chat. Retrying already holds the Chat lock,
        # so a second KS row lock here would deadlock against concurrent delete.
        # Provisioning revalidates the resource before creating its session.
        knowledge_source = LensKnowledgeSource.objects.filter(
            pk=locked.knowledge_source_id
        ).first()
        if (
            knowledge_source is None
            or knowledge_source.lifecycle_status
            != LensKnowledgeSource.LifecycleStatus.READY
            or knowledge_source.sl_assistant_uuid != locked.sl_assistant_uuid
        ):
            raise ValidationError(
                {"knowledge_source": "Shared Chat resources are no longer available."}
            )
        locked.lifecycle_status = LensSessionLink.LifecycleStatus.PROVISIONING
        locked.provision_phase = LensSessionLink.ProvisionPhase.CREATING_SESSION
        locked.provision_detail = "Opening the chat session."
        locked.provision_claim_token = None
        locked.provision_claimed_at = None
        locked.provision_next_retry_at = None
        locked.provision_generation += 1
        locked.provision_poll_sequence = 0
        locked.cleanup_intent = LensSessionLink.CleanupIntent.NONE
        locked.cleanup_status = LensSessionLink.CleanupStatus.NONE
        locked.lifecycle_error = ""
        locked.lifecycle_error_state_json = {}
        locked.save(
            update_fields=[
                "lifecycle_status",
                "provision_phase",
                "provision_detail",
                "provision_claim_token",
                "provision_claimed_at",
                "provision_next_retry_at",
                "provision_generation",
                "provision_poll_sequence",
                "cleanup_intent",
                "cleanup_status",
                "lifecycle_error",
                "lifecycle_error_state_json",
                "updated_at",
            ]
        )
        transaction.on_commit(lambda: _queue_provision_or_mark_failed(locked.id))
        return locked
    if locked.lifecycle_status == LensSessionLink.LifecycleStatus.PROVISIONING:
        claim_is_live = (
            locked.provision_claimed_at is not None
            and locked.provision_claimed_at
            > timezone.now() - timedelta(seconds=PROVISION_CLAIM_TTL_SECONDS)
        )
        if claim_is_live:
            return locked
        conversion = (
            (locked.knowledge_source.sync_state_json or {}).get("conversion")
            if locked.knowledge_source_id
            else None
        )
        if (
            isinstance(conversion, dict)
            and (
                conversion.get("task_id")
                or str(conversion.get("status") or "").upper() == "STARTING"
            )
            and str(conversion.get("status") or "").upper()
            not in {"SUCCESS", "FAILURE", "REVOKED"}
        ):
            # Only a pending conversion retains the original generation/slot.
            # Other provisioning retries keep their existing admission flow.
            locked.provision_poll_sequence += 1
            locked.provision_claim_token = None
            locked.provision_claimed_at = None
            locked.provision_next_retry_at = None
            locked.save(
                update_fields=[
                    "provision_poll_sequence",
                    "provision_claim_token",
                    "provision_claimed_at",
                    "provision_next_retry_at",
                    "updated_at",
                ]
            )
            transaction.on_commit(lambda: _queue_provision_or_mark_failed(locked.id))
            return locked

    retained_ks = None
    if (
        locked.lifecycle_status == LensSessionLink.LifecycleStatus.FAILED
        and locked.knowledge_source_id is not None
    ):
        retained_ks = (
            LensKnowledgeSource.objects.select_for_update()
            .filter(pk=locked.knowledge_source_id)
            .first()
        )
        if (
            retained_ks is None
            or retained_ks.lifecycle_status != LensKnowledgeSource.LifecycleStatus.READY
        ):
            raise ValidationError(
                {"knowledge_source": "Chat workspace is being deleted."}
            )
        if (
            retained_ks.organization_id != locked.organization_id
            or retained_ks.gateway_link_id != locked.gateway_link_id
            or retained_ks.backup_source_snapshot_id
            != locked.backup_source_snapshot_id
        ):
            raise ValidationError(
                {"knowledge_source": "Chat workspace identity no longer matches."}
            )
        if (
            retained_ks.sl_assistant_uuid
            and locked.sl_assistant_uuid
            and retained_ks.sl_assistant_uuid != locked.sl_assistant_uuid
        ):
            raise ValidationError(
                {"knowledge_source": "Chat Assistant identity no longer matches."}
            )
        sync_state = dict(retained_ks.sync_state_json or {})
        conversion = dict(sync_state.get("conversion") or {})
        if conversion and str(conversion.get("status") or "").upper() != "SUCCESS":
            conversion["manual_retry_count"] = (
                int(conversion.get("manual_retry_count") or 0) + 1
            )
            conversion["resume_attempts"] = 0
            conversion["rebind_attempts"] = 0
            conversion.pop("rebind_next_retry_at", None)
            conversion.pop("error", None)
            conversion["manual_retry_pending"] = True
            if conversion.get("task_id"):
                # Re-read the same remote task; never create a second task
                # simply because the previous HFL attempt was paused.
                conversion["status"] = "STARTED"
            sync_state["conversion"] = conversion
        sync_state["last_error"] = None
        retained_ks.status = LensKnowledgeSource.Status.SYNCING
        retained_ks.status_detail = "Retrying Chat preparation."
        retained_ks.sync_state_json = sync_state
        retained_ks.sync_next_poll_at = None
        retained_ks.save(
            update_fields=[
                "status", "status_detail", "sync_state_json",
                "sync_next_poll_at", "updated_at",
            ]
        )

    existing_slot = LensGatewayChatSlot.objects.filter(
        session_link_id=locked.id,
        session_generation=locked.provision_generation,
    ).exists()
    if retained_ks is not None and existing_slot:
        # A remote executor may still own this workspace. Preserve its slot
        # generation while fencing every old worker via the poll sequence.
        locked.lifecycle_status = LensSessionLink.LifecycleStatus.PROVISIONING
        locked.provision_phase = LensSessionLink.ProvisionPhase.QUEUED
        locked.provision_detail = "Resuming Chat preparation."
        locked.lifecycle_error = ""
        locked.lifecycle_error_state_json = {}
        locked.provision_claim_token = None
        locked.provision_claimed_at = None
        locked.provision_next_retry_at = None
        locked.provision_poll_sequence += 1
        locked.save(
            update_fields=[
                "lifecycle_status", "provision_phase", "provision_detail",
                "lifecycle_error", "lifecycle_error_state_json",
                "provision_claim_token", "provision_claimed_at",
                "provision_next_retry_at", "provision_poll_sequence", "updated_at",
            ]
        )
        transaction.on_commit(lambda: _queue_provision_or_mark_failed(locked.id))
        return locked

    gateway_link = locked.gateway_link or (
        locked.chat_binding.gateway_link if locked.chat_binding_id else None
    )
    if locked.backup_source_snapshot_id is not None:
        _acquire_chat_snapshot_usage(
            organization_id=locked.organization_id,
            snapshot_id=locked.backup_source_snapshot_id,
            session_link_id=locked.id,
        )

    if gateway_link is not None:
        # Backfill the canonical binding for sessions created by an older
        # release. Invalid historical rows without any Gateway keep the prior
        # retry behavior and fail with the existing explicit validation when
        # provisioning runs.
        locked.gateway_link = gateway_link
        _assert_retry_public_gateway_capacity(session=locked)
        gateway_chat_queue.assert_chat_queue_admission(
            gateway_link=gateway_link,
        )

    locked.lifecycle_status = LensSessionLink.LifecycleStatus.PROVISIONING
    locked.provision_phase = LensSessionLink.ProvisionPhase.QUEUED
    locked.provision_detail = "Chat creation is queued."
    locked.lifecycle_error = ""
    locked.lifecycle_error_state_json = {}
    locked.provision_claim_token = None
    locked.provision_claimed_at = None
    locked.provision_next_retry_at = None
    locked.gateway_queue_entered_at = timezone.now()
    locked.provision_generation += 1
    locked.provision_poll_sequence = 0
    locked.cleanup_intent = LensSessionLink.CleanupIntent.NONE
    locked.cleanup_status = LensSessionLink.CleanupStatus.NONE
    locked.teardown_attempts = 0
    locked.teardown_claim_token = None
    locked.teardown_claimed_at = None
    locked.teardown_next_retry_at = None
    locked.teardown_state_json = {}
    provision_state = dict(locked.provision_state_json or {})
    provision_state.pop(_SCOPE_TASK_STATE_KEY, None)
    provision_state.pop("source_lens_transient", None)
    locked.provision_state_json = provision_state
    if locked.knowledge_source_id is None:
        locked.capacity_reservation_status = (
            LensSessionLink.CapacityReservationStatus.PENDING
        )
    locked.save(
        update_fields=[
            "lifecycle_status",
            "provision_phase",
            "provision_detail",
            "lifecycle_error",
            "lifecycle_error_state_json",
            "provision_claim_token",
            "provision_claimed_at",
            "provision_next_retry_at",
            "gateway_link",
            "gateway_queue_entered_at",
            "provision_generation",
            "provision_poll_sequence",
            "cleanup_intent",
            "cleanup_status",
            "teardown_attempts",
            "teardown_claim_token",
            "teardown_claimed_at",
            "teardown_next_retry_at",
            "teardown_state_json",
            "provision_state_json",
            "capacity_reservation_status",
            "updated_at",
        ]
    )
    transaction.on_commit(lambda: _queue_provision_or_mark_failed(locked.id))
    return locked


def _queue_provision_or_mark_failed(
    session_link_id: int,
) -> None:
    from apps.lens_bridge.services.sync_queue import queue_copilot_chat_provision

    try:
        tokens = (
            LensSessionLink.objects.filter(
                pk=session_link_id,
                lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            )
            .values_list("provision_generation", "provision_poll_sequence")
            .first()
        )
        if tokens is None:
            return
        generation, poll_sequence = tokens
        queue_copilot_chat_provision(
            session_link_id=session_link_id,
            expected_generation=generation,
            expected_poll_sequence=poll_sequence,
        )
    except Exception as exc:
        logger.exception(
            "copilot chat provision dispatch failed session_link_id=%s", session_link_id
        )
        error_state = lifecycle_error_state_from_exception(exc)
        LensSessionLink.objects.filter(
            pk=session_link_id,
            lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
            provision_claim_token__isnull=True,
        ).update(
            provision_phase=LensSessionLink.ProvisionPhase.QUEUED,
            provision_detail=("Chat preparation is waiting for the worker queue."),
            lifecycle_error=str(exc)[:2000],
            lifecycle_error_state_json=error_state,
            provision_next_retry_at=timezone.now() + timedelta(seconds=60),
            updated_at=timezone.now(),
        )


def _manually_revoked_slot_release_allowed(
    session: LensSessionLink,
    ks: LensKnowledgeSource,
    task: dict[str, Any],
) -> bool:
    """Allow logical slot release, not executor-stop or workspace cleanup."""

    metadata = task.get("metadata")
    return bool(
        session.lifecycle_status == LensSessionLink.LifecycleStatus.FAILED
        and session.cleanup_intent == LensSessionLink.CleanupIntent.NONE
        and session.cleanup_status
        not in {
            LensSessionLink.CleanupStatus.PENDING,
            LensSessionLink.CleanupStatus.RUNNING,
            LensSessionLink.CleanupStatus.BLOCKED,
        }
        and not (session.provision_state_json or {}).get(_REUSE_RESOURCE_STATE_KEY)
        and ks.lifecycle_status == LensKnowledgeSource.LifecycleStatus.READY
        and ks.organization_id == session.organization_id
        and ks.gateway_link_id == session.gateway_link_id
        and ks.sl_datasource_uuid
        and ks.sl_lensnode_uuid
        and isinstance(metadata, dict)
        and str(task.get("status") or "").upper() == "REVOKED"
        and metadata.get("stop_confirmation_source") == "manual_immediate"
        and str(metadata.get("datasource_uuid") or "") == str(ks.sl_datasource_uuid)
        and str(metadata.get("lensnode_uuid") or "") == str(ks.sl_lensnode_uuid)
    )


def release_stopped_failed_chat_slots(*, limit: int = 100) -> int:
    """Recover failed slots, including identity-verified immediate revocations.

    The revocation exception releases only HFL admission capacity. It does not
    acknowledge executor shutdown or authorize destructive workspace cleanup.
    """

    from apps.lens_bridge.services import managed_datasource

    now = timezone.now()
    session_ids = list(
        LensGatewayChatSlot.objects.filter(
            session_link__lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            session_link__cleanup_intent=LensSessionLink.CleanupIntent.NONE,
        )
        .filter(
            Q(session_link__provision_state_json__failed_slot_stop_probe_after__isnull=True)
            | Q(
                session_link__provision_state_json__failed_slot_stop_probe_after__lte=now.isoformat()
            )
        )
        .order_by("id")
        .values_list("session_link_id", flat=True)[: max(1, min(limit, 500))]
    )
    released = 0
    for session_id in session_ids:
        with transaction.atomic():
            session = LensSessionLink.objects.select_for_update().filter(
                pk=session_id,
                lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
                cleanup_intent=LensSessionLink.CleanupIntent.NONE,
            ).first()
            if session is None or session.knowledge_source_id is None:
                continue
            ks = LensKnowledgeSource.objects.filter(
                pk=session.knowledge_source_id
            ).first()
            state = (ks.sync_state_json or {}).get("conversion") if ks else None
            task_id = (
                str(state.get("task_id") or "") if isinstance(state, dict) else ""
            )
            if not task_id:
                continue
            generation = session.provision_generation
            poll_sequence = session.provision_poll_sequence
            datasource_uuid = ks.sl_datasource_uuid
            lensnode_uuid = ks.sl_lensnode_uuid
            slot = LensGatewayChatSlot.objects.filter(
                session_link_id=session_id,
                session_generation=generation,
            ).first()
            if slot is None:
                continue
            slot_id = slot.id
            journal = dict(session.provision_state_json or {})
            journal["failed_slot_stop_probe_after"] = (
                now + timedelta(minutes=10)
            ).isoformat()
            session.provision_state_json = journal
            session.save(update_fields=["provision_state_json", "updated_at"])
        if ks is None:
            continue
        try:
            task = sl_client.get_task_by_id(task_id)
            if not isinstance(task, dict) or str(task.get("task_id") or "") != task_id:
                continue
            stopped = managed_datasource.conversion_stop_confirmed(
                ks, task_response=task
            )
            immediate_revocation = (
                not stopped
                and _manually_revoked_slot_release_allowed(session, ks, task)
            )
            if not stopped and not immediate_revocation:
                continue
        except sl_client.LensBridgeError:
            continue
        with transaction.atomic():
            locked = LensSessionLink.objects.select_for_update().filter(
                pk=session_id,
                lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
                cleanup_intent=LensSessionLink.CleanupIntent.NONE,
                knowledge_source_id=ks.id,
                provision_generation=generation,
                provision_poll_sequence=poll_sequence,
            ).first()
            if locked is None:
                continue
            current_ks = LensKnowledgeSource.objects.filter(pk=ks.id).first()
            if current_ks is None:
                continue
            current_state = current_ks.sync_state_json or {}
            current_conversion = current_state.get("conversion") or {}
            if (
                not isinstance(current_conversion, dict)
                or str(current_conversion.get("task_id") or "") != task_id
            ):
                continue
            if immediate_revocation and (
                current_ks.sl_datasource_uuid != datasource_uuid
                or current_ks.sl_lensnode_uuid != lensnode_uuid
                or not _manually_revoked_slot_release_allowed(locked, current_ks, task)
            ):
                continue
            slot = LensGatewayChatSlot.objects.select_for_update().filter(
                pk=slot_id,
                session_link_id=session_id,
                session_generation=generation,
            ).first()
            if slot is None:
                continue
            if gateway_chat_queue.release_chat_prepare_slot(
                session_link_id=session_id,
                expected_generation=generation,
            ) is None:
                continue
            if immediate_revocation:
                journal = dict(locked.provision_state_json or {})
                journal["failed_prepare_slot_release"] = {
                    "reason": "sl_manual_immediate_revocation",
                    "task_id": task_id,
                    "datasource_uuid": str(datasource_uuid),
                    "lensnode_uuid": str(lensnode_uuid),
                    "session_generation": generation,
                    "poll_sequence": poll_sequence,
                    "remote_status": "REVOKED",
                    "stop_confirmation_source": "manual_immediate",
                    "executor_stop_confirmed": False,
                    "released_at": timezone.now().isoformat(),
                }
                locked.provision_state_json = journal
                locked.save(update_fields=["provision_state_json", "updated_at"])
            released += 1
    return released


def _queue_teardown_or_record_error(session_link_id: int) -> None:
    from apps.lens_bridge.services.sync_queue import queue_copilot_chat_teardown

    try:
        queue_copilot_chat_teardown(session_link_id=session_link_id)
    except Exception as exc:
        logger.exception(
            "copilot chat teardown dispatch failed session_link_id=%s", session_link_id
        )
        error_state = lifecycle_error_state_from_exception(exc)
        cleanup_query = LensSessionLink.objects.filter(
            pk=session_link_id,
            cleanup_status__in=(
                LensSessionLink.CleanupStatus.PENDING,
                LensSessionLink.CleanupStatus.RUNNING,
                LensSessionLink.CleanupStatus.BLOCKED,
            ),
        )
        cleanup_intent = cleanup_query.values_list("cleanup_intent", flat=True).first()
        cleanup_query.update(
            lifecycle_error=("Teardown queue unavailable: " + str(exc))[:2000],
            lifecycle_error_state_json=error_state,
            provision_detail=(
                "Recovery cleanup is waiting for the worker queue."
                if cleanup_intent == LensSessionLink.CleanupIntent.RESET_FOR_RETRY
                else "Deletion is waiting for the worker queue."
            ),
            updated_at=timezone.now(),
        )


def _cleanup_failed_provision(
    link: LensSessionLink,
    claim_token: str,
) -> list[str]:
    """Best-effort compensation before a failed chat can be retried.

    The identifiers are retained when a remote deletion fails, allowing a
    retry to resume rather than create another orphaned SourceLens resource.
    """
    _set_phase(
        link,
        claim_token,
        LensSessionLink.ProvisionPhase.CLEANING_UP,
        "Cleaning up incomplete chat resources.",
    )
    link.refresh_from_db()
    errors: list[str] = []
    for kind in (_ASSISTANT_CREATE_OPERATION, _SESSION_CREATE_OPERATION):
        operation = dict((link.provision_state_json or {}).get(kind) or {})
        if (
            operation
            and not operation.get("remote_uuid")
            and operation.get("status") not in {"not_created", "compensated"}
        ):
            errors.append(f"{kind}: remote create outcome is unknown")
    journal_assistant_uuid = _operation_remote_uuid(
        link,
        _ASSISTANT_CREATE_OPERATION,
    )
    journal_session_uuid = _operation_remote_uuid(
        link,
        _SESSION_CREATE_OPERATION,
    )
    if journal_assistant_uuid and journal_assistant_uuid != link.sl_assistant_uuid:
        errors.append("assistant_create: journaled resource requires teardown")
    if journal_session_uuid and journal_session_uuid != link.sl_session_uuid:
        errors.append("session_create: journaled resource requires teardown")
    if _late_remote_uuids(link, "assistant") or _late_remote_uuids(link, "session"):
        errors.append("late_resources: durable teardown is required")
    if errors:
        _update_provision_claim(
            link,
            claim_token,
            "provision_state_json",
        )
        return errors
    session_cleanup_complete = True
    if link.sl_session_uuid:
        session_uuid = link.sl_session_uuid
        try:
            sl_client.request_json(
                "DELETE",
                f"/api/lens/sessions/{session_uuid}/",
                hfl_user=link.hfl_user,
            )
            link.sl_session_uuid = None
        except Exception as exc:
            if _source_lens_not_found(exc):
                link.sl_session_uuid = None
                if (
                    _operation_remote_uuid(link, _SESSION_CREATE_OPERATION)
                    == session_uuid
                ):
                    _set_operation_status(
                        link,
                        _SESSION_CREATE_OPERATION,
                        status="compensated",
                    )
            else:
                errors.append(f"delete_session: {exc}")
                session_cleanup_complete = False
        else:
            if _operation_remote_uuid(link, _SESSION_CREATE_OPERATION) == session_uuid:
                _set_operation_status(
                    link,
                    _SESSION_CREATE_OPERATION,
                    status="compensated",
                )
    assistant_cleanup_complete = session_cleanup_complete
    if session_cleanup_complete and link.sl_assistant_uuid:
        assistant_uuid = link.sl_assistant_uuid
        try:
            from apps.lens_bridge.services.assistants import _delete_sl_assistant

            _delete_sl_assistant(assistant_uuid)
            assistant_access.soft_delete_assistant_link(
                link.organization, assistant_uuid
            )
            link.sl_assistant_uuid = None
            if (
                _operation_remote_uuid(link, _ASSISTANT_CREATE_OPERATION)
                == assistant_uuid
            ):
                _set_operation_status(
                    link,
                    _ASSISTANT_CREATE_OPERATION,
                    status="compensated",
                )
            ks = link.knowledge_source
            if ks is not None and ks.sl_assistant_uuid == assistant_uuid:
                LensKnowledgeSource.objects.filter(
                    pk=ks.id,
                    sl_assistant_uuid=assistant_uuid,
                ).update(sl_assistant_uuid=None, updated_at=timezone.now())
                ks.sl_assistant_uuid = None
        except Exception as exc:
            errors.append(f"delete_assistant: {exc}")
            assistant_cleanup_complete = False
    if (
        link.knowledge_source_id
        and session_cleanup_complete
        and assistant_cleanup_complete
    ):
        try:
            ks = link.knowledge_source
            if ks is not None:
                from apps.lens_bridge.services.knowledge_source_teardown import (
                    run_knowledge_source_teardown,
                )

                result = run_knowledge_source_teardown(
                    knowledge_source_id=ks.id,
                    owner_session_link_id=link.id,
                )
                if result.get("status") != "deleted":
                    raise RuntimeError(
                        "Knowledge Source teardown is " + str(result.get("status"))
                    )
            link.knowledge_source = None
        except Exception as exc:
            errors.append(f"delete_knowledge_source: {exc}")
    _update_provision_claim(
        link,
        claim_token,
        "sl_session_uuid",
        "sl_assistant_uuid",
        "knowledge_source",
        "provision_state_json",
    )
    if errors:
        logger.warning(
            "partial Copilot cleanup session_link_id=%s errors=%s", link.id, errors
        )
    return errors
