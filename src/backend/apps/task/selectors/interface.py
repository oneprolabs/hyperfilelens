from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from django.db.models import Case, Count, F, Q, QuerySet, When
from django.utils import timezone

from apps.task.models import Task, TaskEvent, TaskStep
from apps.task.selectors.query_filters import filter_task_time_window, order_task_list


def collapse_repository_task_replacements(
    queryset: QuerySet[Task],
    *,
    search: str | None = None,
    search_field: str | None = None,
    status: str | None = None,
) -> QuerySet[Task]:
    """Fold default rows, preserving exact UUID and explicit outcome searches."""
    if status in {
        Task.Status.FAILED, Task.Status.TIMEOUT, Task.Status.CANCELLED, Task.Status.SUCCESS,
    }:
        return queryset
    if search and search_field != "name":
        try:
            UUID(search.strip())
        except ValueError:
            pass
        else:
            return queryset
    return queryset.exclude(
        task_type=Task.Type.REPOSITORY_OPERATION,
        replacement_task__isnull=False,
    )


def list_tasks(
    *,
    organization_id: int,
    status: str | None = None,
    task_type: str | None = None,
    exclude_insight_workspace_restores: bool = False,
    trigger_type: str | None = None,
    resource_type: str | None = None,
    resource_subtype: str | None = None,
    resource_id: int | None = None,
    search: str | None = None,
    search_field: str | None = None,
    raw_detail_queryset: QuerySet[Task] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    finished_after: datetime | None = None,
    finished_before: datetime | None = None,
    active_after: datetime | None = None,
    active_before: datetime | None = None,
    ordering: str = "",
    terminal_only: bool = False,
    collapse_replacements: bool = False,
) -> QuerySet[Task]:
    """List tasks, projecting searchable names when raw-detail scope is supplied."""
    queryset = (
        Task.objects.filter(organization_id=organization_id)
        .select_related(
            "replaces_task",
            "replacement_task",
            "repository_operation__execution_target",
            "repository_operation__triggered_by_task",
        )
        .prefetch_related("resources", "dependencies__blocking_task")
        .order_by("-created_at", "-id")
    )
    if status:
        queryset = queryset.filter(status=status)
    if task_type:
        queryset = queryset.filter(task_type=task_type)
    if exclude_insight_workspace_restores:
        from apps.restore.models import RestoreRecord

        legacy_insight_task_ids = RestoreRecord.objects.filter(
            organization_id=organization_id,
            purpose=RestoreRecord.Purpose.LENS_WORKSPACE,
        ).values_list("task_id", flat=True)
        queryset = queryset.exclude(
            Q(task_type=Task.Type.INSIGHT_WORKSPACE_RESTORE)
            | Q(id__in=legacy_insight_task_ids)
        )
    if trigger_type:
        queryset = queryset.filter(trigger_type=trigger_type)
    if resource_type:
        resource_filter = Q(resources__resource_type=resource_type)
        if resource_subtype:
            resource_filter &= Q(resources__resource_subtype=resource_subtype)
        if resource_id is not None:
            resource_filter &= Q(resources__resource_id=resource_id)
        queryset = queryset.filter(resource_filter).distinct()
    if search:
        text = search.strip()
        if text:
            name_field = "display_name"
            command_scope = Q()
            if raw_detail_queryset is not None:
                raw_ids = raw_detail_queryset.order_by().values("pk")
                queryset = queryset.alias(_hfl_search_name=Case(
                    When(pk__in=raw_ids, then=F("display_name")),
                    default=F("task_type"),
                ))
                name_field = "_hfl_search_name"
                command_scope = Q(pk__in=raw_ids)
            name_filter = Q(**{f"{name_field}__icontains": text})
            if search_field == "name":
                search_filter = name_filter
            elif search_field == "uuid":
                try:
                    value = UUID(text)
                    search_filter = Q(task_uuid=value) | (
                        command_scope & Q(node_tasks__id=value)
                    )
                except ValueError:
                    search_filter = Q(pk__in=[])
            else:
                search_filter = name_filter | Q(
                    error_code__icontains=text
                )
                try:
                    value = UUID(text)
                    search_filter |= Q(task_uuid=value) | (
                        command_scope & Q(node_tasks__id=value)
                    )
                except ValueError:
                    pass
            queryset = queryset.filter(search_filter).distinct()
    queryset = filter_task_time_window(
        queryset, active_after=active_after, active_before=active_before,
        created_after=created_after, created_before=created_before,
        finished_after=finished_after, finished_before=finished_before,
    )
    if terminal_only:
        queryset = queryset.filter(
            status__in=[
                Task.Status.SUCCESS,
                Task.Status.FAILED,
                Task.Status.CANCELLED,
                Task.Status.TIMEOUT,
            ]
        )
    if collapse_replacements:
        queryset = collapse_repository_task_replacements(
            queryset, search=search, search_field=search_field, status=status,
        )
    return order_task_list(queryset, ordering)


def get_task(*, organization_id: int, task_uuid: UUID | str) -> Task | None:
    return (
        Task.objects.filter(organization_id=organization_id, task_uuid=task_uuid)
        .select_related(
            "replaces_task",
            "replacement_task",
            "repository_operation__execution_target",
            "repository_operation__triggered_by_task",
        )
        .prefetch_related(
            "resources",
            "steps",
            "events",
            "dependencies__blocking_task",
        )
        .first()
    )


@dataclass
class ExecutionHistoryPage:
    records: list[Task]
    next_cursor: int | None = None


EXECUTION_HISTORY_PAGE_SIZE = 20


def repository_execution_history(
    *, task: Task, before_id: int | None = None,
) -> ExecutionHistoryPage:
    """Read a bounded page of the linked chain in one PostgreSQL query.

    UNION deduplicates visited nodes, including malformed cyclic links. Each
    recursive step is fenced to the same organization, repository and type.
    The cursor uses immutable IDs, so new executions do not shift older pages.
    """
    if task.task_type != Task.Type.REPOSITORY_OPERATION:
        return ExecutionHistoryPage([])
    sql = """
        WITH RECURSIVE executions(id, replaces_task_id) AS (
            SELECT id, replaces_task_id FROM task WHERE id = %s
            UNION
            SELECT candidate.id, candidate.replaces_task_id
            FROM task candidate
            JOIN executions previous
              ON candidate.id = previous.replaces_task_id
              OR candidate.replaces_task_id = previous.id
            JOIN storage_repository_task operation ON operation.task_id = candidate.id
            WHERE candidate.organization_id IS NOT DISTINCT FROM %s
              AND candidate.task_type = %s AND operation.repository_id = %s
        )
        SELECT t.id, t.task_uuid, t.status, t.started_at, t.finished_at, t.created_at
        FROM task t JOIN executions e ON e.id = t.id
        WHERE (%s IS NULL OR t.id < %s)
        ORDER BY t.id DESC LIMIT %s
    """
    records = list(Task.objects.using(task._state.db).raw(sql, [
        task.pk, task.organization_id, task.task_type,
        task.repository_operation.repository_id,
        before_id, before_id, EXECUTION_HISTORY_PAGE_SIZE + 1,
    ]))
    has_more = len(records) > EXECUTION_HISTORY_PAGE_SIZE
    records = records[:EXECUTION_HISTORY_PAGE_SIZE]
    next_cursor = records[-1].id if has_more else None
    return ExecutionHistoryPage(list(reversed(records)), next_cursor)


def list_task_steps(*, task: Task) -> QuerySet[TaskStep]:
    return task.steps.order_by("step_index", "id")


def list_task_events(
    *, task: Task, level: str | None = None, after_seq: int | None = None
) -> QuerySet[TaskEvent]:
    queryset = task.events.order_by("seq", "id")
    if level:
        queryset = queryset.filter(level=level)
    if after_seq is not None:
        queryset = queryset.filter(seq__gt=after_seq)
    return queryset


def task_statistics(
    *, organization_id: int | None = None, queryset: QuerySet[Task] | None = None
) -> dict:
    if queryset is None and organization_id is None:
        raise ValueError("An organization or an explicitly authorized queryset is required.")
    queryset = (
        queryset
        if queryset is not None
        else Task.objects.filter(organization_id=organization_id)
    )
    counts: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for row in queryset.order_by().values("status", "task_type").annotate(count=Count("id", distinct=True)):
        counts[row["status"]] = counts.get(row["status"], 0) + row["count"]
        by_type[row["task_type"]] = by_type.get(row["task_type"], 0) + row["count"]
    return _statistics_payload(counts, by_type)


def _statistics_payload(counts: dict[str, int], by_type: dict[str, int]) -> dict:
    """Keep ordinary and batched statistics on the same counting contract."""
    return {
        "total": sum(counts.values()),
        "running": counts.get(Task.Status.RUNNING, 0),
        "waiting": counts.get(Task.Status.WAITING, 0),
        "blocked": counts.get(Task.Status.BLOCKED, 0),
        "success": counts.get(Task.Status.SUCCESS, 0),
        "failed": counts.get(Task.Status.FAILED, 0),
        "cancelled": counts.get(Task.Status.CANCELLED, 0),
        "timeout": counts.get(Task.Status.TIMEOUT, 0),
        "by_status": counts,
        "by_task_type": by_type,
    }


def dashboard_task_statistics(
    *,
    organization_id: int,
    queryset: QuerySet[Task],
    windows: list[dict[str, datetime]],
    recovery_created_after: datetime,
) -> dict:
    """Evaluate one authorized task set once for all Dashboard time windows."""
    from apps.restore.models import RestoreRecord

    legacy_workspace = RestoreRecord.objects.filter(
        organization_id=organization_id,
        purpose=RestoreRecord.Purpose.LENS_WORKSPACE,
    ).values("task_id")
    recovery = (
        Q(task_type=Task.Type.RESTORE, created_at__gte=recovery_created_after)
        & ~Q(pk__in=legacy_workspace)
    )
    terminal = Q(status__in=[
        Task.Status.SUCCESS, Task.Status.FAILED,
        Task.Status.CANCELLED, Task.Status.TIMEOUT,
    ])
    fields = {
        "amount": Count("id"),
        "recovery_amount": Count("id", filter=recovery),
        **{
            f"day_{index}": Count("id", filter=terminal & Q(
                finished_at__gte=window["finished_after"],
                finished_at__lte=window["finished_before"],
            ))
            for index, window in enumerate(windows)
        },
    }
    rows = queryset.order_by().values("status", "task_type").annotate(**fields)
    keys = ["amount", "recovery_amount", *(f"day_{index}" for index in range(len(windows)))]
    counts: dict[str, dict[str, int]] = {key: {} for key in keys}
    types: dict[str, dict[str, int]] = {key: {} for key in keys}
    for row in rows:
        for key in keys:
            amount = row[key]
            if amount:
                counts[key][row["status"]] = counts[key].get(row["status"], 0) + amount
                types[key][row["task_type"]] = types[key].get(row["task_type"], 0) + amount
    return {
        "total": _statistics_payload(counts["amount"], types["amount"]),
        "recovery_24h": _statistics_payload(counts["recovery_amount"], types["recovery_amount"]),
        "days": [
            _statistics_payload(counts[f"day_{index}"], types[f"day_{index}"])
            for index in range(len(windows))
        ],
    }


def platform_task_counts(*, since: datetime) -> dict:
    failed_since = Task.objects.filter(
        status__in=[Task.Status.FAILED, Task.Status.TIMEOUT],
        finished_at__gte=since,
    ).count()
    return {
        "running": Task.objects.filter(status=Task.Status.RUNNING).count(),
        "failed_24h": failed_since,
        "failed_total": Task.objects.filter(
            status__in=[Task.Status.FAILED, Task.Status.TIMEOUT]
        ).count(),
    }


def recent_failed_tasks(*, limit: int = 10) -> QuerySet[Task]:
    fallback_since = timezone.now() - timedelta(days=30)
    return Task.objects.filter(
        status__in=[Task.Status.FAILED, Task.Status.TIMEOUT],
        created_at__gte=fallback_since,
    ).select_related("repository_operation").order_by(
        "-finished_at", "-updated_at", "-id"
    )[:limit]


def task_resource_options(*, organization_id: int, limit: int = 300) -> list[dict]:
    rows = Task.objects.filter(organization_id=organization_id).order_by(
        "-created_at", "-id"
    )[:limit]
    return [
        {
            "id": str(row.task_uuid),
            "name": f"{row.task_type} / {row.display_name}",
            "status": row.status,
        }
        for row in rows
    ]
