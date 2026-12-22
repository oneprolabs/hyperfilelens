"""Durable Chat data update queue and lost-worker reconciliation."""

import logging

from celery import shared_task
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from apps.lens_bridge.models import LensGatewayChatUpdateSlot, LensKnowledgeSource
from apps.lens_bridge.services.chat_data_update import UPDATE_CLAIM_TTL
from apps.lens_bridge.services.gateway_chat_queue import pending_manual_chat_updates

logger = logging.getLogger(__name__)


@shared_task(
    name="apps.lens_bridge.tasks.chat_data_update.execute_chat_data_update_task"
)
def execute_chat_data_update_task(
    *, organization_id: int, knowledge_source_id: int
) -> dict:
    from apps.lens_bridge.services.chat_data_update import run_chat_data_update

    result = run_chat_data_update(
        organization_id=organization_id, knowledge_source_id=knowledge_source_id
    )
    if result["status"] == "waiting":
        execute_chat_data_update_task.apply_async(
            kwargs={
                "organization_id": organization_id,
                "knowledge_source_id": knowledge_source_id,
            },
            countdown=max(1, int(result.get("retry_after_seconds") or 5)),
        )
    return result


@shared_task(
    name="apps.lens_bridge.tasks.chat_data_update.reconcile_chat_data_updates_task"
)
def reconcile_chat_data_updates_task(*, limit: int = 100) -> dict:
    from apps.lens_bridge.services.chat_data_update import reconcile_update_slot

    now = timezone.now()
    terminal_slots = LensGatewayChatUpdateSlot.objects.filter(
        Q(knowledge_source__lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETED)
        | Q(knowledge_source__sync_state_json__chat_data_update__status="failed")
        | Q(
            knowledge_source__lifecycle_status=LensKnowledgeSource.LifecycleStatus.DELETING,
            knowledge_source__teardown_state_json__cancel_chat_restore__status="success",
            knowledge_source__teardown_state_json__cancel_conversion__status="success",
            knowledge_source__teardown_state_json__workspace_cleanup_safety__workspace_quarantined=True,
        ),
    ).order_by("updated_at", "pk").values_list("knowledge_source_id", flat=True)[:3]
    for knowledge_source_id in terminal_slots:
        try:
            reconcile_update_slot(knowledge_source_id=knowledge_source_id)
        except Exception:
            logger.exception("Chat data update stop check deferred ks_id=%s", knowledge_source_id)
            LensGatewayChatUpdateSlot.objects.filter(knowledge_source_id=knowledge_source_id).update(updated_at=now)
    rows = (
        LensKnowledgeSource.objects.filter(
            lifecycle_status=LensKnowledgeSource.LifecycleStatus.READY,
            sync_state_json__chat_data_update__status__in=["pending", "running"],
        )
        .filter(
            Q(sync_next_poll_at__isnull=True) | Q(sync_next_poll_at__lte=now),
            Q(sync_claimed_at__isnull=True)
            | Q(sync_claimed_at__lte=now - UPDATE_CLAIM_TTL),
        )
        .filter(
            Q(sync_state_json__chat_data_update__status="running")
            | Q(chat_update_slot__isnull=False)
            | Q(
                gateway_link__chat_update_slot__isnull=True,
                pk=Subquery(
                    pending_manual_chat_updates(OuterRef("gateway_link_id")).values("pk")[:1],
                ),
            )
        )
        .order_by("sync_next_poll_at", "pk")
        .values_list("organization_id", "id")[: max(1, min(limit, 500))]
    )
    queued = 0
    for organization_id, knowledge_source_id in rows:
        try:
            execute_chat_data_update_task.delay(
                organization_id=organization_id,
                knowledge_source_id=knowledge_source_id,
            )
        except Exception:
            continue
        queued += 1
    return {"queued": queued}


@shared_task(
    name="apps.lens_bridge.tasks.chat_data_update.discover_chat_auto_updates_task"
)
def discover_chat_auto_updates_task(
    *, limit: int = 100, knowledge_source_id: int | None = None,
) -> dict:
    from apps.lens_bridge.services.chat_auto_update import check_one, claim_due_checks

    claims = claim_due_checks(limit=max(1, min(limit, 500)), knowledge_source_id=knowledge_source_id)
    accepted = 0
    for resource_id, claimed_due_at in claims:
        try:
            accepted += int(check_one(resource_id, claimed_due_at))
        except Exception:
            logger.exception("Automatic Chat data check deferred ks_id=%s", resource_id)
    return {"checked": len(claims), "accepted": accepted}
