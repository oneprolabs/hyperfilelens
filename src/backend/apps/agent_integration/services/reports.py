"""Bounded, read-only operational facts for the HFL Skill."""

from datetime import timedelta
from urllib.parse import urlencode

from django.db.models import BooleanField, Case, CharField, Count, Exists, OuterRef, Q, Subquery, Value, When

from apps.iam.resource_access import filter_resource_queryset, filter_task_queryset
from apps.protection.models import BackupConfig, BackupPolicy, BackupSourceSnapshot
from apps.task.models import Task, TaskStep

SCHEMA = "hfl.ops-report.v1"
SAMPLE_LIMIT = 20
ACTIVE_STATUSES = (Task.Status.PENDING, Task.Status.WAITING, Task.Status.BLOCKED, Task.Status.RUNNING)
FAILURE_STATUSES = (Task.Status.FAILED, Task.Status.TIMEOUT)
ERROR_CATEGORIES = {
    "storage_capacity": ("USER_BACKUP_STORAGE_LIMIT_REACHED", "CACHE_SPACE_INSUFFICIENT"),
    "storage_check": ("CACHE_SPACE_CHECK_FAILED", "BACKUP_REPOSITORY_CHECK_TIMEOUT"),
    "agent_timeout": ("AGENT_TIMEOUT", "AGENT_ACK_TIMEOUT"),
    "policy": ("KOPIA_POLICY_NOT_FOUND",),
    "snapshot_engine": ("KOPIA_SIGNAL_KILLED", "KOPIA_SNAPSHOT_FATAL", "KOPIA_PROCESS_DIED"),
}
BACKUP_STEPS = ("create_logic_snapshot", "kopia_snapshot", "finalize_snapshot")


def _packet(request, kind, now, summary, examples, **scope):
    return {
        "schema": SCHEMA,
        "kind": kind,
        "organization": request.auth.organization.key,
        "generated_at": now.isoformat(),
        "scope": scope,
        "summary": summary,
        "examples": examples,
        "example_limit": SAMPLE_LIMIT,
    }


def _count_by(queryset, field, allowed):
    totals = dict.fromkeys(allowed, 0)
    for row in queryset.order_by().values(field).annotate(total=Count("pk")):
        value = row[field] if row[field] in totals else "unknown"
        totals[value] = totals.get(value, 0) + row["total"]
    return totals


def _organization_tasks(request):
    return Task.objects.filter(organization_id=request.auth.organization_id, task_type=Task.Type.BACKUP)


def _task_example(row):
    return {
        "task_uuid": str(row.task_uuid),
        "status": row.status if row.status in Task.Status.values else "unknown",
        "created_at": row.created_at.isoformat(),
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "detail_path": f"/ops/tasks?{urlencode({'taskUuid': row.task_uuid})}",
    }


def _window(start, end):
    return {"start": start.isoformat(), "end": end.isoformat(), "time_field": "created_at", "end_exclusive": True}


def backup_operations(request, *, start, end, now, overdue_minutes):
    base = _organization_tasks(request)
    window = filter_task_queryset(request, base.filter(created_at__gte=start, created_at__lt=end))
    counts = _count_by(window, "status", [*Task.Status.values, "unknown"])
    # The current backlog is separate from the selected historical cohort. It
    # includes pending work created before the report period.
    active = filter_task_queryset(request, base.filter(status__in=ACTIVE_STATUSES, created_at__lte=now))
    overdue = active.filter(status=Task.Status.RUNNING, started_at__lte=now - timedelta(minutes=overdue_minutes))
    failed = window.filter(status__in=FAILURE_STATUSES)
    denominator = counts[Task.Status.SUCCESS] + sum(counts[state] for state in FAILURE_STATUSES)
    summary = {
        "tasks": sum(counts.values()),
        "status_counts": counts,
        "success_denominator": denominator,
        "success_rate_percent": round(100 * counts[Task.Status.SUCCESS] / denominator, 2) if denominator else None,
        "current_active_counts": _count_by(active, "status", ACTIVE_STATUSES),
        "current_long_running": overdue.count(),
    }
    available = (failed.order_by("-created_at", "-pk"), overdue.order_by("started_at", "pk"))
    sample = []
    for reason, queryset in zip(("failed_in_window", "long_running_now"), available):
        sample += [{**_task_example(row), "reason": reason} for row in queryset[:SAMPLE_LIMIT // 2]]
    return _packet(request, "backup_operations", now, summary, sample,
                   window=_window(start, end), overdue_minutes=overdue_minutes, status_as_of="report_generation")


def backup_failures(request, *, start, end, now):
    base = _organization_tasks(request)
    failed = filter_task_queryset(request, base.filter(created_at__gte=start, created_at__lt=end, status__in=FAILURE_STATUSES))
    failure_category = Case(
        *(When(error_code__in=codes, then=Value(category)) for category, codes in ERROR_CATEGORIES.items()),
        When(status=Task.Status.TIMEOUT, then=Value("timeout")), default=Value("unknown"), output_field=CharField(),
    )
    categorized = failed.annotate(category=failure_category)
    groups = _count_by(categorized, "category", [*ERROR_CATEGORIES, "timeout", "unknown"])
    safe_steps = TaskStep.objects.filter(task_id=OuterRef("pk"), status=TaskStep.Status.FAILED,
                                         step_name__in=BACKUP_STEPS).order_by("step_index", "pk")
    # Bound diagnostics to the returned examples before looking up a retry.
    examples = list(categorized.annotate(failed_step=Subquery(safe_steps.values("step_name")[:1]))
                    .order_by("-created_at", "-pk")[:SAMPLE_LIMIT])
    recovered = set(filter_task_queryset(request, base.filter(
        replaces_task_id__in=[row.pk for row in examples], status=Task.Status.SUCCESS, finished_at__lte=now,
    )).order_by().values_list("replaces_task_id", flat=True))
    sample = [{**_task_example(row), "category": row.category, "failed_step": row.failed_step,
               "verified_retry_success": row.pk in recovered} for row in examples]
    return _packet(request, "backup_failures", now, {"failures": sum(groups.values()), "by_category": groups}, sample,
                   window=_window(start, end), retry_evidence="visible_direct_replacement_only",
                   raw_error_text_included=False)


def protection_gaps(request, *, now, max_snapshot_age_hours):
    org_id = request.auth.organization_id
    visible = filter_resource_queryset(request, BackupConfig.objects.filter(organization_id=org_id),
                                       "backup_config", action="resource.view")
    policies = filter_resource_queryset(request, BackupPolicy.objects.filter(organization_id=org_id),
                                        "backup_policy", action="resource.view")
    policy = policies.filter(pk=OuterRef("backup_policy_id"))
    # The snapshot metadata list uses the same visible backup-config resource.
    available = BackupSourceSnapshot.objects.filter(
        organization_id=org_id, backup_config_id=OuterRef("pk"), status=BackupSourceSnapshot.Status.AVAILABLE,
        deleted_at__isnull=True, created_at__lte=now,
    ).order_by("-created_at", "-pk")
    annotated = visible.annotate(
        policy_visible=Exists(policy),
        policy_active=Subquery(policy.values("is_active")[:1], output_field=BooleanField()),
        last_point=Subquery(available.values("created_at")[:1]),
    ).annotate(
        policy_state=Case(
            When(backup_policy_id__isnull=True, then=Value("missing")),
            When(policy_visible=False, then=Value("unknown")),
            When(policy_active=False, then=Value("disabled")), default=Value("active"), output_field=CharField(),
        ),
        recovery_point_state=Case(
            When(last_point__isnull=True, then=Value("none_visible")),
            When(last_point__lt=now - timedelta(hours=max_snapshot_age_hours), then=Value("older_than_threshold")),
            default=Value("recent"), output_field=CharField(),
        ),
    )
    policy_counts = _count_by(annotated, "policy_state", ["active", "missing", "disabled", "unknown"])
    point_counts = _count_by(annotated, "recovery_point_state", ["recent", "none_visible", "older_than_threshold"])
    gaps = annotated.filter(~Q(policy_state="active") | ~Q(recovery_point_state="recent"))
    examples = [
        {"backup_config_id": row.pk, "detail_path": f"/protection/backups/{row.pk}", "policy_state": row.policy_state,
         "recovery_point_state": row.recovery_point_state,
         "latest_available_snapshot_created_at": row.last_point.isoformat() if row.last_point else None}
        for row in gaps.order_by("pk")[:SAMPLE_LIMIT]
    ]
    return _packet(request, "protection_gaps", now, {
        "visible_backup_configurations": sum(policy_counts.values()),
        "configurations_with_findings": gaps.count(),
        "policy_counts": policy_counts,
        "recovery_point_counts": point_counts,
    }, examples, max_snapshot_age_hours=max_snapshot_age_hours, snapshot_time_field="created_at",
        scheduled_execution_coverage="unknown", restore_verified=False)
