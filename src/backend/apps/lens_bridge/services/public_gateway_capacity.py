"""Public Data Gateway capacity: infra (per-gateway) + occupancy metering.

Layers:
  1) License.max_public_gateways — instance Public Gateway count
  2) LensGatewayLink.capacity_bytes — per-gateway infrastructure capacity (this module)
  3) Org quota max_public_gateway_capacity_bytes — org share (usage via org_* helpers)
"""

from __future__ import annotations

import math
from typing import Any

from common.errors import AppError

_MAX_BIGINT = 2**63 - 1
_MIN_BIGINT = -(2**63)
_MIB = 1024**2

# Legacy instance-wide runtime setting (migrated onto LensGatewayLink.capacity_bytes).
KEY_PUBLIC_GATEWAY_CAPACITY_GB = "gateway.public_total_capacity_gb"

_CAPACITY_FULL_MESSAGE = (
    "Public Data Gateway capacity is full. Contact your platform administrator "
    "to raise the workspace limit on this gateway."
)


def _exact_stored_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("boolean is not an integer value")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError("stored value must be an exact integer")
        parsed = int(value)
    elif isinstance(value, str):
        parsed = int(value.strip())
    else:
        raise TypeError("stored value must be an integer")
    if parsed < _MIN_BIGINT or parsed > _MAX_BIGINT:
        raise OverflowError("stored value is outside the database integer range")
    return parsed


def _normalize_capacity_bytes(capacity_bytes: Any) -> int:
    value = _exact_stored_int(capacity_bytes)
    if value < -1:
        raise ValueError("capacity_bytes must be -1 (unlimited) or >= 0")
    if value >= 0 and value % _MIB != 0:
        raise ValueError("capacity_bytes must use whole MiB increments")
    return value


def _scope_directory_identity(scope: dict) -> int | str | None:
    value = scope.get("backup_snapshot_directory_id")
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value) if value is not None else None


def get_public_gateway_capacity_bytes(*, gateway_link) -> int:
    """Configured workspace capacity in bytes for one Public Gateway (-1 = unlimited)."""
    raw = getattr(gateway_link, "capacity_bytes", None)
    if raw is None:
        return -1
    return int(raw)


def set_public_gateway_capacity_bytes(
    *, gateway_link, capacity_bytes: Any, user=None
) -> int:
    del user  # reserved for audit callers
    value = _normalize_capacity_bytes(capacity_bytes)
    if get_public_gateway_capacity_bytes(gateway_link=gateway_link) == value:
        return value
    gateway_link.capacity_bytes = value
    gateway_link.save(update_fields=["capacity_bytes", "updated_at"])
    return value


def public_gateway_capacity_limit_bytes(*, gateway_link) -> int | None:
    capacity_bytes = get_public_gateway_capacity_bytes(gateway_link=gateway_link)
    if capacity_bytes < 0:
        return None
    return capacity_bytes


def lock_public_gateway_capacity(*, gateway_link):
    """Serialize capacity check + session create. Call inside transaction.atomic()."""
    from apps.lens_bridge.models import LensGatewayLink

    return LensGatewayLink.objects.select_for_update().get(pk=gateway_link.pk)


def session_scope_occupancy(*, session) -> tuple[int, bool]:
    """Bytes + unknown flag for a session's stored source_scopes_json."""
    if getattr(session, "capacity_reservation_status", "") == "reserved":
        try:
            reserved_bytes = _exact_stored_int(
                getattr(session, "capacity_reserved_bytes", 0) or 0
            )
        except (TypeError, ValueError, OverflowError):
            return 0, True
        if reserved_bytes < 0:
            return 0, True
        return reserved_bytes, False
    return _occupancy_from_scope_dicts(
        organization_id=int(getattr(session, "organization_id", 0) or 0),
        scopes=list(getattr(session, "source_scopes_json", None) or []),
        re_resolve=False,
    )


def _metered_managed_restore_bindings(
    *,
    gateway_link_ids: list[int],
    organization_id: int | None = None,
    include_reservation_backed: bool = False,
):
    """Return live managed workspaces with their reservation de-duplication flag.

    Organization/instance meters exclude reservation-backed workspaces by
    default. User attribution also needs those rows to detect mixed ownership
    before de-duplication; opting in must not change those existing meters.
    """

    from django.db.models import Exists, OuterRef

    from apps.lens_bridge.models import LensSessionLink, LensWorkspaceBinding

    active_reservation = LensSessionLink.all_objects.filter(
        organization_id=OuterRef("organization_id"),
        knowledge_source_id=OuterRef("knowledge_source_id"),
        gateway_link_id=OuterRef("gateway_link_id"),
        lifecycle_status__in=(
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.DELETING,
        ),
        capacity_reservation_status=(
            LensSessionLink.CapacityReservationStatus.RESERVED
        ),
    )
    filters = {
        "gateway_link_id__in": gateway_link_ids,
        "workspace_kind": LensWorkspaceBinding.WorkspaceKind.MANAGED_RESTORE,
    }
    if organization_id is not None:
        filters["organization_id"] = int(organization_id)
    bindings = (
        LensWorkspaceBinding.all_objects.filter(**filters)
        .exclude(state=LensWorkspaceBinding.State.DELETED)
        .annotate(has_chat_reservation=Exists(active_reservation))
        .select_related("knowledge_source")
    )
    if not include_reservation_backed:
        bindings = bindings.filter(has_chat_reservation=False)
    return bindings


def _occupancy_from_scope_dicts(
    *,
    organization_id: int,
    scopes: list[dict],
    re_resolve: bool,
) -> tuple[int, bool]:
    """Return stored (bytes, has_unknown) without Agent or browser I/O."""
    del re_resolve  # retained for compatibility with current callers
    from apps.protection.models import BackupSourceSnapshotDirectory
    from apps.subscription.services.quota import summarize_gateway_select_scopes

    scope_entries = [scope for scope in scopes if isinstance(scope, dict)]
    if not scope_entries:
        return 0, False

    trusted_bytes = 0
    legacy_scopes: list[dict] = []
    legacy_dirs: list = []
    any_unknown = False
    for scope in scope_entries:
        path_type = str(scope.get("path_type") or "unknown").lower()
        has_summary = (
            scope.get("size_bytes") is not None
            and scope.get("file_count") is not None
        )
        if has_summary:
            try:
                size_bytes = _exact_stored_int(scope["size_bytes"])
                file_count = _exact_stored_int(scope["file_count"])
            except (TypeError, ValueError, OverflowError):
                any_unknown = True
                continue
            summary_valid = (
                path_type in {"file", "dir"}
                and size_bytes >= 0
                and file_count >= 0
                and (path_type != "file" or file_count == 1)
            )
            if not summary_valid:
                any_unknown = True
                continue
            # This immutable summary was resolved before Chat provisioning and
            # remains the workspace occupancy authority even when retention
            # later removes the source snapshot-directory metadata.
            trusted_bytes += size_bytes
            continue

        try:
            directory_id = int(scope.get("backup_snapshot_directory_id"))
        except (TypeError, ValueError):
            any_unknown = True
            continue
        directory_filters = {"id": directory_id}
        if organization_id > 0:
            directory_filters["organization_id"] = organization_id
        directory = BackupSourceSnapshotDirectory.objects.filter(
            **directory_filters
        ).first()
        if directory is None:
            any_unknown = True
            continue
        path = str(scope.get("source_path") or directory.source_path or "")
        resolved = {
            "source_path": path,
            "path_type": path_type,
        }
        if "size_bytes" in scope and scope.get("size_bytes") is not None:
            try:
                legacy_size_bytes = _exact_stored_int(scope["size_bytes"])
            except (TypeError, ValueError, OverflowError):
                any_unknown = True
            else:
                if legacy_size_bytes < 0:
                    any_unknown = True
                else:
                    resolved["size_bytes"] = legacy_size_bytes
        legacy_scopes.append(resolved)
        legacy_dirs.append(directory)
    if not legacy_scopes:
        return trusted_bytes, any_unknown
    _files, legacy_bytes, unknown = summarize_gateway_select_scopes(
        legacy_scopes,
        legacy_dirs,
    )
    nbytes = trusted_bytes + legacy_bytes
    return int(nbytes or 0), bool(any_unknown or unknown)


def workspace_capacity_accounting(
    *,
    organization_id: int,
    scopes: list[dict],
) -> tuple[int, str]:
    """Resolve durable workspace bytes without browsing or contacting an Agent.

    Current Chat scopes carry exact summaries. Legacy nested selections use the
    containing snapshot-directory size as a safe upper bound, counted once per
    directory. Missing metadata remains explicitly unknown instead of silently
    undercounting quota usage.
    """
    from apps.lens_bridge.models import LensWorkspaceBinding
    from apps.protection.models import BackupSourceSnapshotDirectory
    from apps.subscription.services.quota import normalize_scope_path

    candidates = [scope for scope in scopes if isinstance(scope, dict)]
    entries: list[dict] = []
    ordered = sorted(
        enumerate(candidates),
        key=lambda row: (
            len(normalize_scope_path(row[1].get("source_path"))),
            row[0],
        ),
    )
    for _index, candidate in ordered:
        candidate_path = normalize_scope_path(candidate.get("source_path"))
        candidate_directory = _scope_directory_identity(candidate)
        covered = False
        for existing in entries:
            if _scope_directory_identity(existing) != candidate_directory:
                continue
            existing_path = normalize_scope_path(existing.get("source_path"))
            prefix = "/" if existing_path == "/" else f"{existing_path}/"
            if candidate_path == existing_path or candidate_path.startswith(prefix):
                covered = True
                break
        if not covered:
            entries.append(candidate)
    if not entries:
        return 0, LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN

    if all(
        scope.get("size_bytes") is not None
        and scope.get("file_count") is not None
        for scope in entries
    ):
        nbytes, unknown = _occupancy_from_scope_dicts(
            organization_id=organization_id,
            scopes=entries,
            re_resolve=False,
        )
        if not unknown:
            if nbytes > _MAX_BIGINT:
                return (
                    _MAX_BIGINT,
                    LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN,
                )
            return nbytes, LensWorkspaceBinding.CapacityAccountingStatus.EXACT

    grouped: dict[int, list[dict]] = {}
    ungrouped: list[dict] = []
    for scope in entries:
        try:
            directory_id = int(scope.get("backup_snapshot_directory_id"))
        except (TypeError, ValueError):
            ungrouped.append(scope)
            continue
        grouped.setdefault(directory_id, []).append(scope)

    total = 0
    status = LensWorkspaceBinding.CapacityAccountingStatus.EXACT
    for scope in ungrouped:
        nbytes, unknown = _occupancy_from_scope_dicts(
            organization_id=organization_id,
            scopes=[scope],
            re_resolve=False,
        )
        total += nbytes
        if unknown:
            status = LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN

    directories = {
        int(directory.id): directory
        for directory in BackupSourceSnapshotDirectory.objects.filter(
            id__in=list(grouped),
            organization_id=organization_id,
        )
    }
    for directory_id, directory_scopes in grouped.items():
        directory = directories.get(directory_id)
        if directory is None:
            known_bytes, unknown = _occupancy_from_scope_dicts(
                organization_id=organization_id,
                scopes=directory_scopes,
                re_resolve=False,
            )
            total += known_bytes
            if unknown:
                status = LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN
            continue

        root = normalize_scope_path(directory.source_path)
        selects_root = any(
            normalize_scope_path(scope.get("source_path")) == root
            for scope in directory_scopes
        )
        exact_bytes, unknown = _occupancy_from_scope_dicts(
            organization_id=organization_id,
            scopes=directory_scopes,
            re_resolve=False,
        )
        if not unknown:
            total += exact_bytes
            continue
        # A selected root already contains every nested path. Otherwise the
        # root is a conservative upper bound for the union of legacy paths.
        total += max(0, int(directory.size_bytes or 0))
        if (
            not selects_root
            and status != LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN
        ):
            status = LensWorkspaceBinding.CapacityAccountingStatus.CONSERVATIVE

    if total > _MAX_BIGINT:
        return _MAX_BIGINT, LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN
    return total, status


def workspace_binding_occupancy(*, binding) -> tuple[int, bool]:
    """Return one managed workspace's durable accounted bytes and unknown flag."""
    from apps.lens_bridge.models import LensWorkspaceBinding

    status = str(
        getattr(binding, "capacity_accounting_status", "")
        or LensWorkspaceBinding.CapacityAccountingStatus.PENDING
    )
    if status in {
        LensWorkspaceBinding.CapacityAccountingStatus.EXACT,
        LensWorkspaceBinding.CapacityAccountingStatus.CONSERVATIVE,
    }:
        try:
            nbytes = _exact_stored_int(
                getattr(binding, "capacity_accounted_bytes", 0) or 0
            )
        except (TypeError, ValueError, OverflowError):
            return 0, True
        return (nbytes, False) if nbytes >= 0 else (0, True)
    if status == LensWorkspaceBinding.CapacityAccountingStatus.UNKNOWN:
        try:
            lower_bound = _exact_stored_int(
                getattr(binding, "capacity_accounted_bytes", 0) or 0
            )
        except (TypeError, ValueError, OverflowError):
            lower_bound = 0
        return max(0, lower_bound), True
    knowledge_source = getattr(binding, "knowledge_source", None)
    if knowledge_source is None:
        return 0, True
    return _occupancy_from_scope_dicts(
        organization_id=int(binding.organization_id),
        scopes=list(knowledge_source.source_scopes_json or []),
        re_resolve=False,
    )


def bulk_public_gateway_used_bytes(
    link_ids: list[int] | None = None,
) -> dict[int, tuple[int, bool]]:
    """
    Logical occupancy keyed by gateway_link_id.

    Counts managed-restore workspaces, except while a PROVISIONING Chat's
    durable reservation is authoritative for that workspace.
    """
    from django.db.models import Q

    from apps.lens_bridge.models import LensSessionLink
    from apps.lens_bridge.services import platform_lens

    if link_ids is None:
        ids = list(platform_lens.platform_gateway_links().values_list("id", flat=True))
    else:
        ids = [int(x) for x in link_ids]
    if not ids:
        return {}

    totals: dict[int, int] = {link_id: 0 for link_id in ids}
    unknowns: dict[int, bool] = {link_id: False for link_id in ids}

    bindings = _metered_managed_restore_bindings(
        gateway_link_ids=ids,
    )
    for binding in bindings:
        link_id = int(binding.gateway_link_id)
        ks = binding.knowledge_source
        if ks is None or str(getattr(ks, "lifecycle_status", "")).lower() == "deleted":
            continue
        nbytes, unknown = workspace_binding_occupancy(binding=binding)
        totals[link_id] = totals.get(link_id, 0) + nbytes
        unknowns[link_id] = bool(unknowns.get(link_id) or unknown)

    provisioning = LensSessionLink.all_objects.filter(
        Q(lifecycle_status__in=(
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.DELETING,
        ))
        | Q(
            lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            cleanup_intent=LensSessionLink.CleanupIntent.NONE,
            knowledge_source__isnull=False,
            knowledge_source__workspace_binding__isnull=True,
        ),
        gateway_link_id__in=ids,
        capacity_reservation_status=(
            LensSessionLink.CapacityReservationStatus.RESERVED
        ),
    ).only("id", "capacity_reserved_bytes", "gateway_link_id")
    for session in provisioning:
        link_id = int(session.gateway_link_id)
        nbytes, unknown = session_scope_occupancy(session=session)
        totals[link_id] = totals.get(link_id, 0) + nbytes
        unknowns[link_id] = bool(unknowns.get(link_id) or unknown)

    return {
        link_id: (int(totals.get(link_id, 0)), bool(unknowns.get(link_id, False)))
        for link_id in ids
    }


def public_gateway_used_bytes(*, gateway_link_id: int) -> tuple[int, bool]:
    """Best-effort logical occupancy for one Public Gateway link."""
    return bulk_public_gateway_used_bytes([int(gateway_link_id)]).get(
        int(gateway_link_id),
        (0, False),
    )


def org_public_gateway_used_bytes(*, organization_id: int) -> tuple[int, bool]:
    """
    Org occupancy across all Public Gateways (layer 3 usage meter).

    Sums managed-restore bindings + provisioning reservations for this org.
    """
    org_id = int(organization_id)
    if org_id <= 0:
        return 0, False

    return bulk_org_public_gateway_used_bytes([org_id]).get(org_id, (0, False))


def bulk_org_public_gateway_used_bytes(
    organization_ids: list[int] | tuple[int, ...] | None = None,
) -> dict[int, tuple[int, bool]]:
    """Return Public Gateway occupancy for organizations in one scan."""
    from django.db.models import Q

    from apps.lens_bridge.models import LensSessionLink
    from apps.lens_bridge.services import platform_lens

    requested_ids = (
        sorted({int(value) for value in organization_ids if int(value) > 0})
        if organization_ids is not None
        else None
    )
    if requested_ids == []:
        return {}

    platform_ids = list(
        platform_lens.platform_gateway_links().values_list("id", flat=True)
    )
    if not platform_ids:
        return {
            organization_id: (0, False)
            for organization_id in (requested_ids or [])
        }

    totals: dict[int, int] = {
        organization_id: 0 for organization_id in (requested_ids or [])
    }
    unknowns: dict[int, bool] = {
        organization_id: False for organization_id in (requested_ids or [])
    }

    bindings = _metered_managed_restore_bindings(
        gateway_link_ids=platform_ids,
    )
    if requested_ids is not None:
        bindings = bindings.filter(organization_id__in=requested_ids)
    for binding in bindings:
        ks = binding.knowledge_source
        if ks is None or str(getattr(ks, "lifecycle_status", "")).lower() == "deleted":
            continue
        organization_id = int(binding.organization_id)
        nbytes, unknown = workspace_binding_occupancy(binding=binding)
        totals[organization_id] = totals.get(organization_id, 0) + nbytes
        unknowns[organization_id] = bool(
            unknowns.get(organization_id, False) or unknown
        )

    provisioning = LensSessionLink.all_objects.filter(
        Q(lifecycle_status__in=(
            LensSessionLink.LifecycleStatus.PROVISIONING,
            LensSessionLink.LifecycleStatus.DELETING,
        ))
        | Q(
            lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            cleanup_intent=LensSessionLink.CleanupIntent.NONE,
            knowledge_source__isnull=False,
            knowledge_source__workspace_binding__isnull=True,
        ),
        gateway_link_id__in=platform_ids,
        capacity_reservation_status=(
            LensSessionLink.CapacityReservationStatus.RESERVED
        ),
    )
    if requested_ids is not None:
        provisioning = provisioning.filter(organization_id__in=requested_ids)
    provisioning = provisioning.only(
        "id",
        "organization_id",
        "capacity_reserved_bytes",
        "gateway_link_id",
    )
    for session in provisioning:
        organization_id = int(session.organization_id)
        nbytes, unknown = session_scope_occupancy(session=session)
        totals[organization_id] = totals.get(organization_id, 0) + nbytes
        unknowns[organization_id] = bool(
            unknowns.get(organization_id, False) or unknown
        )

    return {
        organization_id: (
            int(totals.get(organization_id, 0)),
            bool(unknowns.get(organization_id, False)),
        )
        for organization_id in totals
    }


def user_public_gateway_usage(*, organization_id: int, user_id: int) -> dict:
    """Count exclusive workspaces once, plus the user's provisioning reservations.

    Conflicting attribution remains unknown for involved users. Unassigned
    history stays in the organization/pool meter, not in every user's meter.
    Reuse the organization meter's lifecycle and reservation de-duplication.
    """
    from django.db.models import Count, Exists, OuterRef, Q, Sum

    from apps.lens_bridge.models import LensSessionLink, LensWorkspaceBinding
    from apps.lens_bridge.services.platform_lens import platform_gateway_links

    gateways = list(platform_gateway_links().values_list("id", flat=True))
    if not gateways:
        return {"used": 0, "known_used": 0, "status": "complete", "reason": ""}
    sessions = LensSessionLink.all_objects.filter(
        organization_id=organization_id, knowledge_source_id=OuterRef("knowledge_source_id"),
    )
    bindings = _metered_managed_restore_bindings(
        gateway_link_ids=gateways, organization_id=organization_id,
        include_reservation_backed=True,
    ).select_related(None).exclude(knowledge_source__lifecycle_status="deleted").alias(
        _own=Exists(sessions.filter(hfl_user_id=user_id)),
        _other=Exists(sessions.filter(~Q(hfl_user_id=user_id))),
    ).filter(Q(billing_user_id=user_id) | Q(_own=True))
    # An orphan is still charged to its org/pool, but must not poison unrelated
    # users. Legacy rows with an exclusive session remain metered during rollout.
    conflict = Q(_other=True) | (
        Q(_own=True, billing_user_id__isnull=False) & ~Q(billing_user_id=user_id)
    )
    exclusive_unreserved = ~conflict & Q(has_chat_reservation=False)
    status = LensWorkspaceBinding.CapacityAccountingStatus
    complete = Q(
        capacity_accounting_status__in=(status.EXACT, status.CONSERVATIVE),
        capacity_accounted_bytes__gte=0,
    )
    measured = Q(
        capacity_accounting_status__in=(status.EXACT, status.CONSERVATIVE, status.UNKNOWN),
        capacity_accounted_bytes__gte=0,
    )
    # Attribution is independent of reservation de-duplication. In particular,
    # another user's reservation cannot turn a mixed workspace into a known
    # zero for this user. Only scalar results leave the database; never hydrate
    # all tenant workspaces/Knowledge Sources for a personal overview.
    facts = bindings.aggregate(
        total=Sum("capacity_accounted_bytes", filter=exclusive_unreserved & measured),
        incomplete=Count("pk", filter=(
            conflict
            | (exclusive_unreserved & ~complete)
        )),
        attribution_incomplete=Count("pk", filter=conflict),
    )
    reservations = LensSessionLink.all_objects.filter(
        Q(lifecycle_status__in=("provisioning", "deleting"))
        | Q(
            lifecycle_status="failed", cleanup_intent="none",
            knowledge_source__isnull=False,
            knowledge_source__workspace_binding__isnull=True,
        ),
        organization_id=organization_id, hfl_user_id=user_id, gateway_link_id__in=gateways,
        capacity_reservation_status="reserved",
    )
    reserved = reservations.aggregate(
        total=Sum("capacity_reserved_bytes", filter=Q(capacity_reserved_bytes__gte=0)),
        incomplete=Count("pk", filter=(
            Q(capacity_reserved_bytes__lt=0) | Q(capacity_reserved_bytes__isnull=True)
        )),
    )
    total = int((facts["total"] or 0) + (reserved["total"] or 0))
    incomplete = bool(facts["incomplete"] or reserved["incomplete"])
    result = {
        "used": None if incomplete else total,
        "known_used": total,
        "status": ("partial" if total else "unknown") if incomplete else "complete",
        "reason": "workspace_attribution" if incomplete else "",
    }
    if facts["attribution_incomplete"]:
        result["reason"] = "workspace_attribution_conflict"
    return result


def org_public_gateway_capacity_used_bytes(*, organization_id: int) -> int:
    """Bytes used by one organization across Public Gateways."""
    used_bytes, _unknown = org_public_gateway_used_bytes(
        organization_id=organization_id
    )
    return used_bytes


def assert_public_gateway_capacity(
    *,
    gateway_link,
    additional_bytes: int = 0,
    unknown_size: bool = False,
) -> None:
    """
    Reject when this Public Gateway cannot accept additional_bytes.

    Unknown sizes under a finite cap are rejected (fail closed).
    """
    limit = public_gateway_capacity_limit_bytes(gateway_link=gateway_link)
    if limit is None:
        return
    used, used_unknown = public_gateway_used_bytes(gateway_link_id=int(gateway_link.pk))
    limit_bytes = get_public_gateway_capacity_bytes(gateway_link=gateway_link)
    if unknown_size or used_unknown:
        raise AppError(
            code="SUBSCRIPTION.QUOTA_EXCEEDED",
            status=403,
            title=_CAPACITY_FULL_MESSAGE,
            diagnostic=_CAPACITY_FULL_MESSAGE,
            meta={
                "quota_type": "gateway.public_capacity_bytes",
                "gateway_link_id": int(gateway_link.pk),
                "limit": limit_bytes,
                "used": used,
                "requested": 0,
                "unknown_size": True,
                "scope": "gateway",
            },
        )
    needed = max(0, int(additional_bytes or 0))
    # Match org-pool semantics: at/over capacity, even a zero-byte admit is denied
    # (capacity_bytes=0 must stay hard-empty).
    if used + needed > limit or (needed == 0 and used >= limit):
        raise AppError(
            code="SUBSCRIPTION.QUOTA_EXCEEDED",
            status=403,
            title=_CAPACITY_FULL_MESSAGE,
            diagnostic=_CAPACITY_FULL_MESSAGE,
            meta={
                "quota_type": "gateway.public_capacity_bytes",
                "gateway_link_id": int(gateway_link.pk),
                "limit": limit_bytes,
                "used": used,
                "requested": needed,
                "scope": "gateway",
            },
        )


def public_gateway_capacity_payload(*, gateway_link) -> dict:
    limit_bytes = get_public_gateway_capacity_bytes(gateway_link=gateway_link)
    used_bytes, used_unknown = public_gateway_used_bytes(
        gateway_link_id=int(gateway_link.pk)
    )
    gateway = getattr(gateway_link, "gateway", None)
    return {
        "gateway_link_id": int(gateway_link.pk),
        "gateway_id": int(getattr(gateway_link, "gateway_id", 0) or 0),
        "gateway_name": str(getattr(gateway, "name", "") or ""),
        "capacity_bytes": limit_bytes,
        "unlimited": limit_bytes < 0,
        "used_bytes": used_bytes,
        "used_incomplete": used_unknown,
        "limit_bytes": None if limit_bytes < 0 else limit_bytes,
    }


def list_public_gateway_capacity_payloads() -> list[dict]:
    """Capacity payload for every platform Public Gateway link."""
    from apps.lens_bridge.services import platform_lens

    links = list(
        platform_lens.platform_gateway_links().select_related("gateway").order_by("id")
    )
    used_map = bulk_public_gateway_used_bytes([int(link.id) for link in links])
    payloads = []
    for link in links:
        used_bytes, used_unknown = used_map.get(int(link.id), (0, False))
        limit_bytes = get_public_gateway_capacity_bytes(gateway_link=link)
        payloads.append(
            {
                "gateway_link_id": int(link.id),
                "gateway_id": int(link.gateway_id),
                "gateway_name": str(getattr(link.gateway, "name", "") or ""),
                "capacity_bytes": limit_bytes,
                "unlimited": limit_bytes < 0,
                "used_bytes": used_bytes,
                "used_incomplete": used_unknown,
                "limit_bytes": None if limit_bytes < 0 else limit_bytes,
            }
        )
    return payloads


__all__ = [
    "KEY_PUBLIC_GATEWAY_CAPACITY_GB",
    "assert_public_gateway_capacity",
    "bulk_org_public_gateway_used_bytes",
    "bulk_public_gateway_used_bytes",
    "get_public_gateway_capacity_bytes",
    "list_public_gateway_capacity_payloads",
    "lock_public_gateway_capacity",
    "org_public_gateway_capacity_used_bytes",
    "org_public_gateway_used_bytes",
    "public_gateway_capacity_limit_bytes",
    "public_gateway_capacity_payload",
    "public_gateway_used_bytes",
    "session_scope_occupancy",
    "set_public_gateway_capacity_bytes",
    "user_public_gateway_usage",
    "workspace_binding_occupancy",
    "workspace_capacity_accounting",
]
