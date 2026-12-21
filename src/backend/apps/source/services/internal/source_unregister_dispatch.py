"""Dispatch durable source-unregister work without putting the broker on the API path."""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.source.models import SourceUnregisterDispatch
from apps.task.models import Task

logger = logging.getLogger(__name__)
_REDELIVERY_DELAY = timedelta(seconds=15)


def _claim_due(*, limit: int) -> list[int]:
    now = timezone.now()
    with transaction.atomic():
        task_ids = list(
            SourceUnregisterDispatch.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(next_attempt_at__lte=now, task__status=Task.Status.PENDING)
            .order_by("next_attempt_at", "task_id")
            .values_list("task_id", flat=True)[:limit]
        )
        SourceUnregisterDispatch.objects.filter(task_id__in=task_ids).update(
            next_attempt_at=now + _REDELIVERY_DELAY,
        )
    return task_ids


def _publish_initial_unregister(task_id: int) -> None:
    from apps.source.tasks.source_unregister import execute_source_unregister_task

    app = execute_source_unregister_task.app
    transport_options = {
        **(app.conf.broker_transport_options or {}),
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
    }
    with app.connection_for_write(transport_options=transport_options) as connection:
        execute_source_unregister_task.apply_async(
            kwargs={"task_id": task_id}, connection=connection, retry=False,
        )


def dispatch_due_source_unregisters(*, limit: int = 20) -> dict[str, int]:
    """Claim a bounded batch, then publish outside all database locks.

    The Worker removes each record when it durably starts or rejects the task.
    A failed or lost publish, or an interrupted dispatcher, leaves it eligible
    for redelivery. Duplicate messages are fenced by the existing worker lease.
    """
    limit = max(1, min(int(limit), 100))
    # Cancellation can finish without a worker ever observing the initial handoff.
    finished = list(
        SourceUnregisterDispatch.objects.exclude(task__status=Task.Status.PENDING)
        .order_by("task_id").values_list("task_id", flat=True)[:limit]
    )
    SourceUnregisterDispatch.objects.filter(task_id__in=finished).exclude(
        task__status=Task.Status.PENDING,
    ).delete()

    published = 0
    failed = 0
    for task_id in _claim_due(limit=limit):
        try:
            _publish_initial_unregister(task_id)
        except Exception as exc:
            failed += 1
            # Leave the rest claimed until the next retry interval instead of
            # spending one broker timeout per item during a Redis outage.
            logger.warning("source unregister dispatch unavailable error_type=%s", type(exc).__name__)
            break
        published += 1
    return {"published": published, "failed": failed}
