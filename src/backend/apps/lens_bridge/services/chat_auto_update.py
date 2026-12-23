"""Discover and schedule complete snapshots for opted-in Chat data resources."""

from datetime import datetime, timedelta

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.iam.models import Membership, Organization
from apps.lens_bridge.models import LensKnowledgeSource, LensSessionLink
from apps.lens_bridge.services import chat_data_update, gateway_chat_queue
from apps.lens_bridge.services.insight_access import assert_insight_access
from apps.protection.models import BackupSourceSnapshot, SnapshotUsageLease
from apps.protection.services.snapshot_usage import release_snapshot_usage
from common.platform_staff import is_installation_admin

CHECK_INTERVAL = timedelta(minutes=5)
QUEUED_CHECK_INTERVAL = timedelta(minutes=1)
_BLOCKING_STATES = ("pending", "running", "failed", "abandoned")


def assert_background_update_access(
    *, organization: Organization, user: AbstractBaseUser,
    snapshot_id: int, gateway_link_id: int,
) -> None:
    """Apply the HTTP tenant boundary before checking backup/Gateway grants."""
    if (
        not user.is_active
        or not Organization.objects.filter(pk=organization.pk, is_active=True).exists()
        or not (
            Membership.objects.filter(
                organization_id=organization.pk, user_id=user.pk, is_active=True,
            ).exists()
            or is_installation_admin(user)
        )
    ):
        raise PermissionDenied("The Chat owner can no longer authorize this automatic update.")
    assert_insight_access(
        organization=organization, user=user,
        snapshot_id=snapshot_id, gateway_link_id=gateway_link_id,
    )


def dispatch_check(knowledge_source_id: int) -> None:
    from apps.lens_bridge.tasks.chat_data_update import discover_chat_auto_updates_task

    discover_chat_auto_updates_task.delay(knowledge_source_id=knowledge_source_id)


def newer_complete_snapshot(
    *, chat: LensSessionLink, ks: LensKnowledgeSource,
) -> BackupSourceSnapshot | None:
    """Use picker ordering and the applied snapshot as a no-rollback watermark."""
    applied = BackupSourceSnapshot.objects.filter(
        pk=ks.pinned_snapshot_id or ks.backup_source_snapshot_id,
        backup_config_id=chat.backup_config_id,
        organization_id=chat.organization_id,
    ).first()
    if applied is None:
        # Never infer freshness from a snapshot id alone.
        return None
    watermark = applied.finished_at or applied.started_at or applied.created_at
    return (
        BackupSourceSnapshot.objects.filter(
            organization_id=chat.organization_id,
            backup_config_id=applied.backup_config_id,
            source_type=applied.source_type,
            source_ref_id=applied.source_ref_id,
            status=BackupSourceSnapshot.Status.AVAILABLE,
        )
        .annotate(selection_time=Coalesce("finished_at", "started_at", "created_at"))
        .filter(Q(selection_time__gt=watermark) | Q(selection_time=watermark, pk__gt=applied.pk))
        .order_by("-selection_time", "-pk")
        .first()
    )


def update_status(ks: LensKnowledgeSource) -> dict:
    state = (ks.sync_state_json or {}).get(chat_data_update.UPDATE_STATE_KEY) or {}
    return {
        "status": state.get("status") or "idle",
        "phase": state.get("phase") or "",
        "applied_snapshot_id": (
            state.get("applied_snapshot_id") or ks.pinned_snapshot_id or ks.backup_source_snapshot_id
        ),
        "target_snapshot_id": state.get("target_snapshot_id"),
        "error": str(state.get("error") or "")[:500],
        "auto_update_enabled": ks.chat_auto_update_enabled,
        "auto_update_error": ks.chat_auto_update_error,
    }


def freshness(
    chat: LensSessionLink, *, include_snapshot_discovery: bool = True,
) -> dict | None:
    """Read one Chat's freshness without starting a check task or mutating state."""
    ks = chat.knowledge_source
    if chat.lifecycle_status != LensSessionLink.LifecycleStatus.READY or ks is None:
        return None
    status = update_status(ks)
    latest = newer_complete_snapshot(chat=chat, ks=ks) if include_snapshot_discovery else None
    if latest is not None:
        try:
            assert_insight_access(
                organization=chat.organization, user=chat.hfl_user,
                snapshot_id=latest.pk, gateway_link_id=ks.gateway_link_id,
            )
        except (PermissionDenied, ValidationError):
            latest = None
    target = None
    applied = BackupSourceSnapshot.objects.filter(
        pk=status["applied_snapshot_id"], organization_id=chat.organization_id,
        backup_config_id=chat.backup_config_id,
    ).first()
    if status["status"] in _BLOCKING_STATES:
        target = BackupSourceSnapshot.objects.filter(
            pk=status["target_snapshot_id"], organization_id=chat.organization_id,
            backup_config_id=chat.backup_config_id,
        ).first()
    return {
        **status,
        "newer_snapshot_available": latest is not None,
        "applied_snapshot_at": (applied.finished_at or applied.started_at or applied.created_at) if applied else None,
        "target_snapshot_at": (target.finished_at or target.started_at or target.created_at) if target else None,
        "shared_chat_count": LensSessionLink.objects.filter(
            organization_id=chat.organization_id, knowledge_source_id=ks.pk,
            lifecycle_status=LensSessionLink.LifecycleStatus.READY,
        ).count(),
    }


@transaction.atomic
def configure(chat: LensSessionLink, *, enabled: bool) -> LensKnowledgeSource:
    if chat.lifecycle_status != LensSessionLink.LifecycleStatus.READY or not chat.backup_config_id:
        raise ValidationError({"chat": "Chat data is not ready."})
    ks = LensKnowledgeSource.objects.select_for_update().filter(
        pk=chat.knowledge_source_id, organization_id=chat.organization_id,
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
        linked_version_mode=LensKnowledgeSource.LinkedVersionMode.PINNED,
    ).first()
    if ks is None:
        raise ValidationError({"chat": "Chat data is not ready."})
    owner_exists = LensSessionLink.objects.filter(
        pk=chat.pk, knowledge_source_id=ks.pk, hfl_user_id=chat.hfl_user_id,
        lifecycle_status=LensSessionLink.LifecycleStatus.READY,
    ).exists()
    if not owner_exists:
        raise ValidationError({"chat": "Chat data is not ready."})
    changed_fields = [
        "chat_auto_update_enabled", "chat_auto_update_due_at", "chat_auto_update_error",
    ]
    if enabled:
        assert_insight_access(
            organization=chat.organization, user=chat.hfl_user,
            snapshot_id=ks.pinned_snapshot_id or ks.backup_source_snapshot_id,
            gateway_link_id=ks.gateway_link_id,
        )
    else:
        state = dict(ks.sync_state_json or {})
        update = state.get(chat_data_update.UPDATE_STATE_KEY) or {}
        if update.get("automatic") and update.get("status") == "pending" and not update.get("started_at"):
            # No worker has claimed this request or contacted an executor.
            generation = update["generation"]
            state[chat_data_update.UPDATE_STATE_KEY] = {
                "status": "idle", "generation": generation,
            }
            ks.sync_state_json = state
            changed_fields.append("sync_state_json")
            release_snapshot_usage(
                snapshot_id=update["target_snapshot_id"],
                consumer_type=SnapshotUsageLease.ConsumerType.CHAT_UPDATE,
                consumer_id=ks.pk,
            )
            gateway_chat_queue.release_chat_update_slot(
                knowledge_source_id=ks.pk, generation=generation,
            )
    ks.chat_auto_update_enabled = enabled
    ks.chat_auto_update_due_at = timezone.now() if enabled else None
    ks.chat_auto_update_error = ""
    ks.save(update_fields=changed_fields)
    if enabled:
        transaction.on_commit(lambda: dispatch_check(ks.pk), robust=True)
    return ks


def _ready_chats() -> QuerySet[LensSessionLink]:
    return LensSessionLink.objects.filter(
        lifecycle_status=LensSessionLink.LifecycleStatus.READY,
        backup_config_id__isnull=False,
        hfl_user__is_active=True,
        organization_id=F("knowledge_source__organization_id"),
    )


def claim_due_checks(*, limit: int, knowledge_source_id: int | None = None) -> list[tuple[int, datetime]]:
    """Advance the due time in a short claim; concurrent scanners cannot duplicate work."""
    now = timezone.now()
    due = LensKnowledgeSource.objects.filter(
        chat_auto_update_enabled=True,
        chat_auto_update_error="",
        chat_auto_update_due_at__lte=now,
        lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
        status__in=(LensKnowledgeSource.Status.READY, LensKnowledgeSource.Status.DEGRADED),
    ).filter(
        Exists(_ready_chats().filter(knowledge_source_id=OuterRef("pk"))),
        Q(sync_state_json__chat_data_update__status__isnull=True)
        | ~Q(sync_state_json__chat_data_update__status__in=_BLOCKING_STATES),
    )
    if knowledge_source_id is not None:
        due = due.filter(pk=knowledge_source_id)
    next_due = now + CHECK_INTERVAL
    with transaction.atomic():
        ids = list(due.select_for_update(skip_locked=True).order_by(
            "chat_auto_update_due_at", "pk",
        ).values_list("pk", flat=True)[:limit])
        LensKnowledgeSource.objects.filter(pk__in=ids).update(chat_auto_update_due_at=next_due)
    return [(pk, next_due) for pk in ids]


def check_one(knowledge_source_id: int, claimed_due_at: datetime) -> bool:
    chat = _ready_chats().filter(knowledge_source_id=knowledge_source_id).select_related(
        "knowledge_source", "organization", "hfl_user",
    ).order_by("pk").first()
    if chat is None or not chat.knowledge_source.chat_auto_update_enabled:
        return False
    latest = newer_complete_snapshot(chat=chat, ks=chat.knowledge_source)
    if latest is None:
        return False
    try:
        chat_data_update.prepare_chat_data_update(
            chat=chat, snapshot_id=latest.pk, automatic=True,
        )
    except chat_data_update.AutomaticUpdateDeferred:
        LensKnowledgeSource.objects.filter(
            pk=knowledge_source_id, chat_auto_update_enabled=True,
            chat_auto_update_due_at=claimed_due_at,
        ).update(chat_auto_update_due_at=timezone.now() + QUEUED_CHECK_INTERVAL)
        return False
    except DjangoValidationError:
        # Source maintenance or retention can invalidate a candidate between
        # discovery and the snapshot pin. Re-evaluate rather than pinning it.
        return False
    except (PermissionDenied, ValidationError) as exc:
        # A racing manual update or settings change must not inherit this error.
        LensKnowledgeSource.objects.filter(
            pk=knowledge_source_id, chat_auto_update_enabled=True,
            chat_auto_update_due_at=claimed_due_at,
        ).filter(
            Q(sync_state_json__chat_data_update__status__isnull=True)
            | ~Q(sync_state_json__chat_data_update__status__in=_BLOCKING_STATES),
        ).update(chat_auto_update_error=first_error_message(exc.detail))
        return False
    return True


def first_error_message(detail: object) -> str:
    if isinstance(detail, dict) and detail:
        return first_error_message(next(iter(detail.values())))
    if isinstance(detail, list) and detail:
        return first_error_message(detail[0])
    return str(detail)[:500]
