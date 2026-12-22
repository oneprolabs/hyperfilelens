"""Durable per-Data-Gateway admission and scheduling for heavy Chat preparation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from common.errors import AppError
from apps.lens_bridge.models import (
    LensGatewayChatSlot,
    LensGatewayChatUpdateSlot,
    LensGatewayLink,
    LensKnowledgeSource,
    LensSessionLink,
)

DEFAULT_CHAT_PREPARE_CONCURRENCY = 1
DEFAULT_CHAT_QUEUE_CAPACITY = 20
MAX_CHAT_PREPARE_CONCURRENCY = 32
MAX_CHAT_QUEUE_CAPACITY = 1000
# Slot release/configuration changes wake eligible sessions immediately. This
# is the normal delayed retry cadence; the periodic reconciler remains the
# durable fallback. Keep it slow enough that a large waiting queue cannot
# flood the worker broker.
QUEUE_RETRY_SECONDS = 60


@dataclass(frozen=True)
class ChatSlotResult:
    acquired: bool
    position: int
    retry_after_seconds: int = QUEUE_RETRY_SECONDS


def _strict_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and stripped.lstrip("-").isdigit():
            return int(stripped)
    raise ValueError(f"{field} must be an integer")


def normalize_chat_workload_settings(
    *,
    chat_prepare_concurrency: Any,
    chat_queue_capacity: Any,
) -> tuple[int, int]:
    concurrency = _strict_int(
        chat_prepare_concurrency,
        field="chat_prepare_concurrency",
    )
    queue_capacity = _strict_int(
        chat_queue_capacity,
        field="chat_queue_capacity",
    )
    if not 1 <= concurrency <= MAX_CHAT_PREPARE_CONCURRENCY:
        raise ValueError(
            "chat_prepare_concurrency must be between 1 and "
            f"{MAX_CHAT_PREPARE_CONCURRENCY}"
        )
    if not 0 <= queue_capacity <= MAX_CHAT_QUEUE_CAPACITY:
        raise ValueError(
            f"chat_queue_capacity must be between 0 and {MAX_CHAT_QUEUE_CAPACITY}"
        )
    return concurrency, queue_capacity


def _admitted_sessions_without_slot(gateway_link_id: int):
    """Return accepted Chat preparations that still consume queue capacity."""

    return LensSessionLink.objects.filter(
        gateway_link_id=gateway_link_id,
        lifecycle_status=LensSessionLink.LifecycleStatus.PROVISIONING,
        gateway_chat_slot__isnull=True,
    ).annotate(
        queue_order_at=Coalesce("gateway_queue_entered_at", "created_at"),
    )


def _schedulable_sessions(gateway_link_id: int):
    """Return Chat preparations ready to compete for a heavy-work slot."""

    return _admitted_sessions_without_slot(gateway_link_id).filter(
        capacity_reservation_status=(
            LensSessionLink.CapacityReservationStatus.RESERVED
        ),
    )


def _ordered_schedulable_sessions(gateway_link_id: int):
    return _schedulable_sessions(gateway_link_id).order_by("queue_order_at", "id")


def _occupied_slots(gateway_link_id: int):
    return LensGatewayChatSlot.objects.filter(
        gateway_link_id=gateway_link_id,
    ).exclude(
        Q(session_link__lifecycle_status=LensSessionLink.LifecycleStatus.READY)
        | Q(session_link__lifecycle_status=LensSessionLink.LifecycleStatus.DELETED)
        | Q(
            session_link__lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            session_link__cleanup_status=LensSessionLink.CleanupStatus.COMPLETE,
        )
    )


def active_chat_prepare_count(*, gateway_link_id: int) -> int:
    return _occupied_slots(gateway_link_id).count()


def active_chat_update_count(gateway_link_id: int) -> int:
    # Pre-upgrade running updates must be allowed to finish, but still count
    # against admission even though they never acquired a durable slot.
    return LensGatewayChatUpdateSlot.objects.filter(gateway_link_id=gateway_link_id).count() + (
        LensKnowledgeSource.objects.filter(
            gateway_link_id=gateway_link_id,
            lifecycle_status__in=(
                LensKnowledgeSource.LifecycleStatus.READY,
                LensKnowledgeSource.LifecycleStatus.DELETING,
            ),
            chat_update_slot__isnull=True,
            sync_state_json__chat_data_update__status="running",
        ).count()
    )


def pending_manual_chat_updates(gateway_link_id: int):
    return (
        LensKnowledgeSource.objects.filter(
            gateway_link_id=gateway_link_id,
            lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
            sync_state_json__chat_data_update__status="pending",
        )
        .filter(
            Q(sync_state_json__chat_data_update__automatic=False)
            | Q(sync_state_json__chat_data_update__automatic__isnull=True)
        )
        .order_by("updated_at", "pk")
    )


def try_acquire_chat_update_slot(
    *, gateway: LensGatewayLink, knowledge_source_id: int, generation: int, automatic: bool,
) -> bool:
    """Admit under the same Gateway row lock used by Chat preparation."""
    slot = LensGatewayChatUpdateSlot.objects.filter(gateway_link=gateway).first()
    if slot is not None:
        return slot.knowledge_source_id == knowledge_source_id and slot.generation == generation
    updates = active_chat_update_count(gateway.id)
    if (
        updates
        or active_chat_prepare_count(gateway_link_id=gateway.id) >= gateway.chat_prepare_concurrency
        or _schedulable_sessions(gateway.id).exists()
    ):
        return False
    first_manual = pending_manual_chat_updates(gateway.id).values_list("pk", flat=True).first()
    if first_manual is not None and (automatic or first_manual != knowledge_source_id):
        return False
    LensGatewayChatUpdateSlot.objects.create(
        gateway_link=gateway, knowledge_source_id=knowledge_source_id, generation=generation,
    )
    return True


def release_chat_update_slot(
    *, knowledge_source_id: int, generation: int,
) -> None:
    slots = LensGatewayChatUpdateSlot.objects.filter(
        knowledge_source_id=knowledge_source_id, generation=generation,
    )
    gateway_id = slots.values_list("gateway_link_id", flat=True).first()
    if gateway_id is not None and slots.delete()[0]:
        transaction.on_commit(lambda: wake_gateway_queue(gateway_id), robust=True)


def chat_queue_positions(*, gateway_link_id: int) -> dict[int, int]:
    """Return one privacy-safe FIFO position map with a single queue query."""

    session_ids = _ordered_schedulable_sessions(gateway_link_id).values_list(
        "id",
        flat=True,
    )
    return {
        int(session_id): position
        for position, session_id in enumerate(session_ids, start=1)
    }


def chat_queue_position(*, session: LensSessionLink) -> int:
    if (
        session.gateway_link_id is None
        or session.lifecycle_status != LensSessionLink.LifecycleStatus.PROVISIONING
        or session.capacity_reservation_status
        != LensSessionLink.CapacityReservationStatus.RESERVED
        or LensGatewayChatSlot.objects.filter(session_link_id=session.id).exists()
    ):
        return 0
    entered_at = session.gateway_queue_entered_at or session.created_at
    return (
        _schedulable_sessions(session.gateway_link_id)
        .filter(
            Q(queue_order_at__lt=entered_at)
            | Q(queue_order_at=entered_at, id__lt=session.id)
        )
        .count()
        + 1
    )


def chat_queue_ahead(
    *,
    session: LensSessionLink,
    queue_position: int | None = None,
    active_count: int | None = None,
) -> int:
    position = (
        chat_queue_position(session=session)
        if queue_position is None
        else int(queue_position)
    )
    if position <= 0 or session.gateway_link_id is None:
        return 0
    active = (
        active_chat_prepare_count(gateway_link_id=session.gateway_link_id)
        if active_count is None
        else int(active_count)
    )
    return max(0, active + position - 1)


def chat_workload_payload(*, gateway_link: LensGatewayLink, user=None) -> dict[str, Any]:
    from apps.lens_bridge.services.gateway_ownership import external_gateway_scope

    active_count = active_chat_prepare_count(gateway_link_id=gateway_link.id)
    admitted = _admitted_sessions_without_slot(gateway_link.id)
    if user is not None:
        active_count = _occupied_slots(gateway_link.id).filter(session_link__hfl_user=user).count()
        admitted = admitted.filter(hfl_user=user, organization_id=gateway_link.organization_id)
    oldest_at = (
        admitted.order_by("queue_order_at", "id")
        .values_list("queue_order_at", flat=True)
        .first()
    )
    return {
        "gateway_link_id": gateway_link.id,
        "gateway_id": gateway_link.gateway_id,
        "gateway_name": gateway_link.gateway.name,
        "gateway_scope": external_gateway_scope(gateway_link),
        "chat_prepare_concurrency": int(gateway_link.chat_prepare_concurrency),
        "chat_queue_capacity": int(gateway_link.chat_queue_capacity),
        "active_chat_preparations": active_count,
        "queued_chat_preparations": admitted.count(),
        "oldest_queued_at": oldest_at,
    }


@transaction.atomic
def set_chat_workload_settings(
    *,
    gateway_link: LensGatewayLink,
    chat_prepare_concurrency: Any,
    chat_queue_capacity: Any,
) -> LensGatewayLink:
    concurrency, queue_capacity = normalize_chat_workload_settings(
        chat_prepare_concurrency=chat_prepare_concurrency,
        chat_queue_capacity=chat_queue_capacity,
    )
    locked = (
        LensGatewayLink.objects.select_for_update()
        .select_related("gateway")
        .get(pk=gateway_link.pk)
    )
    _cleanup_releasable_slots(gateway_link_id=locked.id)
    update_fields: list[str] = []
    if locked.chat_prepare_concurrency != concurrency:
        locked.chat_prepare_concurrency = concurrency
        update_fields.append("chat_prepare_concurrency")
    if locked.chat_queue_capacity != queue_capacity:
        locked.chat_queue_capacity = queue_capacity
        update_fields.append("chat_queue_capacity")
    if update_fields:
        locked.save(update_fields=[*update_fields, "updated_at"])
        transaction.on_commit(lambda: wake_gateway_queue(locked.id))
    return locked


def assert_chat_queue_admission(*, gateway_link: LensGatewayLink) -> LensGatewayLink:
    """Lock one Gateway and reject only when its projected waiting queue is full."""

    locked = (
        LensGatewayLink.objects.select_for_update()
        .select_related("gateway")
        .get(pk=gateway_link.pk)
    )
    _cleanup_releasable_slots(gateway_link_id=locked.id)
    active = active_chat_prepare_count(gateway_link_id=locked.id)
    free_slots = max(
        0, int(locked.chat_prepare_concurrency) - active - active_chat_update_count(locked.id),
    )
    pending_without_slot = _admitted_sessions_without_slot(locked.id).count()
    projected_waiting = max(0, pending_without_slot + 1 - free_slots)
    if projected_waiting > int(locked.chat_queue_capacity):
        raise AppError(
            code="INSIGHT.GATEWAY_CHAT_QUEUE_FULL",
            status=429,
            title="Data Gateway Chat queue is full",
            diagnostic=(
                "The selected Data Gateway has reached its Chat waiting queue "
                "capacity. Try again later or choose another Data Gateway."
            ),
            retryable=True,
            meta={
                "gateway_id": locked.gateway_id,
                "gateway_link_id": locked.id,
                "chat_prepare_concurrency": int(locked.chat_prepare_concurrency),
                "chat_queue_capacity": int(locked.chat_queue_capacity),
                "active_chat_preparations": active,
                "queued_chat_preparations": pending_without_slot,
            },
        )
    return locked


def _cleanup_releasable_slots(*, gateway_link_id: int) -> None:
    """Recover slots whose owning lifecycle has durably finished.

    A deleting or failed Chat may still be waiting for SourceLens to confirm
    conversion shutdown. Those slots remain occupied until teardown completes
    or persists a matching workspace-quarantine release barrier.
    """

    slots = LensGatewayChatSlot.objects.filter(gateway_link_id=gateway_link_id)
    terminal_lifecycle = (
        Q(session_link__lifecycle_status=LensSessionLink.LifecycleStatus.READY)
        | Q(session_link__lifecycle_status=LensSessionLink.LifecycleStatus.DELETED)
        | Q(
            session_link__lifecycle_status=LensSessionLink.LifecycleStatus.FAILED,
            session_link__cleanup_status=LensSessionLink.CleanupStatus.COMPLETE,
        )
    )
    barrier_releasable_ids: list[int] = []
    for slot in slots.select_related("session_link").filter(
        session_link__lifecycle_status__in=(
            LensSessionLink.LifecycleStatus.DELETING,
            LensSessionLink.LifecycleStatus.FAILED,
        )
    ):
        teardown_state = slot.session_link.teardown_state_json
        barrier = (
            teardown_state.get("prepare_slot_release_barrier")
            if isinstance(teardown_state, dict)
            else None
        )
        if not isinstance(barrier, dict) or barrier.get("status") != "satisfied":
            continue
        try:
            barrier_generation = int(barrier.get("session_generation"))
        except (TypeError, ValueError):
            continue
        if barrier_generation == slot.session_generation:
            barrier_releasable_ids.append(slot.id)
    slots.filter(terminal_lifecycle | Q(pk__in=barrier_releasable_ids)).delete()


@transaction.atomic
def try_acquire_chat_prepare_slot(
    *,
    session_link_id: int,
    expected_generation: int,
) -> ChatSlotResult:
    session = (
        LensSessionLink.objects.select_for_update().filter(pk=session_link_id).first()
    )
    if (
        session is None
        or session.gateway_link_id is None
        or session.lifecycle_status != LensSessionLink.LifecycleStatus.PROVISIONING
        or session.provision_generation != int(expected_generation)
    ):
        return ChatSlotResult(acquired=False, position=0)

    gateway = LensGatewayLink.objects.select_for_update().get(
        pk=session.gateway_link_id
    )
    _cleanup_releasable_slots(gateway_link_id=gateway.id)
    now = timezone.now()
    existing = LensGatewayChatSlot.objects.filter(session_link_id=session.id).first()
    if existing is not None:
        if existing.session_generation != session.provision_generation:
            raise AppError(
                code="INSIGHT.GATEWAY_CHAT_SLOT_CONFLICT",
                status=409,
                title="Data Gateway Chat slot is still in use",
                diagnostic=(
                    "A previous Chat preparation generation still owns this Data "
                    "Gateway slot. Cleanup must finish before retrying."
                ),
                retryable=True,
                meta={
                    "gateway_link_id": gateway.id,
                    "session_link_id": session.id,
                    "slot_generation": int(existing.session_generation),
                    "session_generation": int(session.provision_generation),
                },
            )
        existing.heartbeat_at = now
        existing.save(update_fields=["heartbeat_at", "updated_at"])
        return ChatSlotResult(acquired=True, position=0)

    active_slots = list(
        LensGatewayChatSlot.objects.select_for_update()
        .filter(gateway_link_id=gateway.id)
        .order_by("slot_number")
    )
    concurrency = int(gateway.chat_prepare_concurrency)
    available = max(0, concurrency - len(active_slots) - active_chat_update_count(gateway.id))
    position = chat_queue_position(session=session)
    if available <= 0:
        return ChatSlotResult(acquired=False, position=position)
    eligible_ids = set(
        _ordered_schedulable_sessions(gateway.id).values_list("id", flat=True)[
            :available
        ]
    )
    if session.id not in eligible_ids:
        return ChatSlotResult(acquired=False, position=position)
    occupied = {slot.slot_number for slot in active_slots}
    slot_number = next(
        number for number in range(1, concurrency + 1) if number not in occupied
    )
    LensGatewayChatSlot.objects.create(
        gateway_link=gateway,
        slot_number=slot_number,
        session_link=session,
        session_generation=session.provision_generation,
        lease_token=uuid.uuid4(),
        acquired_at=now,
        heartbeat_at=now,
    )
    return ChatSlotResult(acquired=True, position=0)


def heartbeat_chat_prepare_slot(*, session_link_id: int, generation: int) -> bool:
    return bool(
        LensGatewayChatSlot.objects.filter(
            session_link_id=session_link_id,
            session_generation=generation,
        ).update(heartbeat_at=timezone.now(), updated_at=timezone.now())
    )


@transaction.atomic
def release_chat_prepare_slot(
    *,
    session_link_id: int,
    expected_generation: int,
) -> int | None:
    """Release only the slot owned by the expected provisioning generation."""

    slot = (
        LensGatewayChatSlot.objects.select_for_update()
        .filter(
            session_link_id=session_link_id,
            session_generation=int(expected_generation),
        )
        .first()
    )
    if slot is None:
        return None
    gateway_link_id = slot.gateway_link_id
    slot.delete()
    transaction.on_commit(lambda: wake_gateway_queue(gateway_link_id))
    return gateway_link_id


def wake_gateway_queue(gateway_link_id: int) -> None:
    gateway = LensGatewayLink.objects.filter(pk=gateway_link_id).first()
    if gateway is None:
        return
    active = active_chat_prepare_count(gateway_link_id=gateway.id)
    available = max(
        0, int(gateway.chat_prepare_concurrency) - active - active_chat_update_count(gateway.id),
    )
    if available <= 0:
        return
    candidates = list(
        _ordered_schedulable_sessions(gateway.id).values_list("id", flat=True)[
            :available
        ]
    )
    if not candidates:
        return
    from apps.lens_bridge.services.chat_lifecycle import (
        _queue_provision_or_mark_failed,
    )

    LensSessionLink.objects.filter(id__in=candidates).update(
        provision_next_retry_at=timezone.now(),
        updated_at=timezone.now(),
    )
    for session_id in candidates:
        _queue_provision_or_mark_failed(session_id)


__all__ = [
    "ChatSlotResult",
    "active_chat_prepare_count",
    "assert_chat_queue_admission",
    "chat_queue_ahead",
    "chat_queue_position",
    "chat_queue_positions",
    "chat_workload_payload",
    "heartbeat_chat_prepare_slot",
    "normalize_chat_workload_settings",
    "release_chat_prepare_slot",
    "set_chat_workload_settings",
    "try_acquire_chat_prepare_slot",
    "wake_gateway_queue",
]
