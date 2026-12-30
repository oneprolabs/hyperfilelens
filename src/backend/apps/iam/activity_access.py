"""Visibility of derived activity follows its underlying resource, not the page."""

from apps.iam.permissions_org import resolve_org_key
from common.extension_spi import get_authz_provider


ALIASES = {
    "agent": "node",
    "proxy": "node",
    "gateway": "node",
    "host": "node",
    "agent_proxy": "node",
    "sync_proxy": "node",
    "backup_repository": "repository",
    "target_storage": "repository",
    "policy": "backup_policy",
    "restore_restore_plan": "restore_plan",
}


def filter_activity_queryset(request, queryset, *, actor_field=None, action=None):
    provider = get_authz_provider()
    if provider is None:
        return queryset
    if getattr(request, "hfl_support_readonly", False):
        return (
            queryset
            if request.method in ("GET", "HEAD", "OPTIONS")
            else queryset.none()
        )
    org_key = resolve_org_key(request)
    action = action or (
        "operations.audit_logs.view"
        if "audit" in request.path
        else "operations.alerts.view" if "alert" in request.path else "operations.events.view"
    )
    from apps.iam.query_authorization import request_authorization

    context = request_authorization(request)
    if context is not None:
        return _filter_activity_sql(
            request,
            queryset,
            context,
            actor_field,
            action,
        )
    if provider.get_org_role(request.user, org_key) is None:
        return queryset.none()
    if provider.has_org_action(
        request.user, org_key, action
    ) and provider.resource_scope_for_role(request.user, org_key) == "organization":
        return queryset
    fields = ["pk", "resource_type", "resource_id"]
    if actor_field:
        fields.append(actor_field)
    rows = list(queryset.values(*fields))
    refs_by_pk = {}
    own_records = set()
    from apps.iam.org_context import require_org

    org = require_org(request)
    for row in rows:
        if (
            actor_field and row[actor_field] == request.user.id
            and row["resource_type"] == "user"
            and str(row["resource_id"]) == str(request.user.pk)
            and provider.has_org_action(request.user, org_key, action)
        ):
            own_records.add(row["pk"])
        kind = ALIASES.get(row["resource_type"], row["resource_type"])
        raw = str(row["resource_id"] or "")
        if raw.isdigit():
            refs_by_pk[row["pk"]] = (kind, int(raw))
        elif kind == "alert_policy" and raw:
            resolver = getattr(provider, "resolve_resource_reference", None)
            if resolver:
                try:
                    refs_by_pk[row["pk"]] = (
                        kind,
                        resolver(
                            organization_id=org.id,
                            resource_type=kind,
                            source_id=raw,
                        ),
                    )
                except (TypeError, ValueError):
                    pass
    refs = list(refs_by_pk.values())
    allowed = provider.visible_resource_refs(request.user, org_key, refs, action=action)
    visible_pks = own_records | {pk for pk, ref in refs_by_pk.items() if ref in allowed}
    return queryset.filter(pk__in=visible_pks)


def _filter_activity_sql(request, queryset, context, actor_field, action):
    """Derived records authorize their referenced live resource before paging."""
    from django.db.models import (
        BigIntegerField, Case, CharField, Exists, F, OuterRef, Q, UUIDField, Value, When,
    )
    from django.db.models.functions import Cast
    from apps.iam.query_authorization import nested_authorization_kwargs

    if not context.has_action("backup_config", action):
        return queryset.none()
    fence = getattr(context, "fence_queryset", None)
    if not callable(fence):
        return queryset.none()
    queryset = fence(queryset)
    queryset = queryset.filter(organization_id=context.org.pk)
    # Resource authorization is also compiled only for resource types present
    # in the candidate activity set. The page may contain only Task records,
    # while the old loop still expanded Node, Repository, Source and policy
    # scopes that could never match a row.
    activity_types = set(
        queryset.order_by().values_list("resource_type", flat=True).distinct()
    )
    # This single candidate probe also covers the empty result case and avoids
    # a second query just to detect Task rows.
    if not activity_types:
        return queryset.none()
    # Task activity has a much larger dependency projection than ordinary
    # resource activity. Do not compile it for pages whose candidate rows
    # contain no task records (for example delivery logs for node alerts).
    has_task_records = "task" in activity_types
    numeric = Q(resource_id__regex=r"^[0-9]{1,18}$") | (
        Q(resource_id__regex=r"^[0-9]{19}$") & Q(resource_id__lte="9223372036854775807")
    )
    queryset = queryset.annotate(_hfl_record_ref=Case(
        When(numeric, then=Cast(F("resource_id"), BigIntegerField())),
        default=Value(None), output_field=BigIntegerField(),
    ))
    # Match only the canonical text accepted by the old task_uuid::text
    # comparison. Cast the activity reference, not the indexed task column.
    queryset = queryset.alias(_hfl_task_uuid_ref=Case(
        When(
            resource_id__regex=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
            then=Cast(F("resource_id"), UUIDField()),
        ),
        output_field=UUIDField(),
    ))
    task_condition = (
        _task_activity_condition(
            context,
            action,
            candidate_activity=queryset.filter(resource_type="task"),
        )
        if has_task_records else Q(pk__in=[])
    )
    if context.has_org_action(action) and context.has_organization_resource_scope():
        # Organization scope does not include someone else's personal Chat
        # restore tasks, including errors copied into their activity records.
        if not has_task_records:
            return queryset
        return queryset.filter(~Q(resource_type="task") | task_condition)
    condition = Q(pk__in=[])
    if actor_field and context.has_org_action(action):
        condition |= Q(**{actor_field: request.user.pk}, resource_type="user", resource_id=str(request.user.pk))
    kinds = ("node", "repository", "source_resource", "backup_config", "restore_plan",
             "backup_policy", "file_filter_rule", "alert_policy", "notification_channel", "source_tag")
    for kind in kinds:
        names = [kind, *(alias for alias, actual in ALIASES.items() if actual == kind)]
        if not activity_types.intersection(names):
            continue
        model = context.resource_model(kind)
        allowed = context.filter_queryset(
            model.objects.all(),
            kind,
            action=action,
            **nested_authorization_kwargs(context),
        )
        if kind == "alert_policy":
            allowed = allowed.annotate(_uuid_text=Cast(F("pk"), CharField())).filter(
                Q(_hfl_ref=OuterRef("_hfl_record_ref"))
                | Q(_uuid_text=OuterRef("resource_id"))
            )
        else:
            allowed = allowed.filter(pk=OuterRef("_hfl_record_ref"))
        condition |= Q(resource_type__in=names) & Q(Exists(allowed))
    deleted_scope = getattr(get_authz_provider(), "filter_deleted_alert_records", None)
    if callable(deleted_scope):
        deleted = deleted_scope(queryset, context, action=action)
        condition |= Q(pk__in=deleted.order_by().values("pk"))
    return queryset.filter(condition | task_condition)


def _task_activity_condition(
    context,
    action,
    *,
    candidate_activity=None,
):
    """Authorize raw Task-derived content, including organization-wide reads."""
    from django.db.models import Exists, OuterRef, Q

    from apps.iam.resource_access import _filter_task_sql
    from apps.iam.task_projection import filter_task_detail_queryset
    from apps.task.models import Task

    # Candidate metadata only chooses which SQL predicates are needed. The
    # actual authorization decision remains in the SQL scopes below.
    candidate_scope = (
        _task_dependency_metadata(
            _task_candidates(candidate_activity, context.org.pk),
            context.org.pk,
        )
        if candidate_activity is not None else None
    )
    task_queryset = Task.objects.all()
    # Activity contains raw messages/metadata, not the safe task status
    # projection. Exclude unsafe rows before search, statistics and pagination.
    tasks = filter_task_detail_queryset(
        _filter_task_sql(
            task_queryset,
            context,
            action=action,
            include_actor_fence=False,
            candidate_resource_kinds=(
                candidate_scope["resource_kinds"] if candidate_scope else None
            ),
            candidate_payload_fields=(
                candidate_scope["payload_fields"] if candidate_scope else None
            ),
            candidate_has_restore_records=(
                candidate_scope["has_restore_records"] if candidate_scope else None
            ),
            candidate_has_chat_tasks=(
                candidate_scope["has_chat_tasks"] if candidate_scope else None
            ),
            candidate_source_types=(
                candidate_scope["source_types"] if candidate_scope else None
            ),
        ),
        context,
        action=action,
        include_actor_fence=False,
        candidate_resource_kinds=(
            candidate_scope["resource_kinds"] if candidate_scope else None
        ),
        candidate_payload_fields=(
            candidate_scope["payload_fields"] if candidate_scope else None
        ),
        candidate_has_snapshot_download=(
            candidate_scope["has_snapshot_download"] if candidate_scope else None
        ),
    )
    return Q(resource_type="task") & Q(Exists(tasks.filter(
        Q(pk=OuterRef("_hfl_record_ref")) | Q(task_uuid=OuterRef("_hfl_task_uuid_ref")),
    )))


def _task_candidates(activity_queryset, organization_id):
    from django.db.models import BigIntegerField, Case, Q, UUIDField, Value, When
    from django.db.models.functions import Cast

    from apps.task.models import Task

    rows = activity_queryset.order_by().values("resource_id")
    numeric = Q(resource_id__regex=r"^[0-9]{1,18}$") | (
        Q(resource_id__regex=r"^[0-9]{19}$")
        & Q(resource_id__lte="9223372036854775807")
    )
    numeric_ids = rows.annotate(
        _hfl_task_id=Case(
            When(numeric, then=Cast("resource_id", BigIntegerField())),
            default=Value(None),
            output_field=BigIntegerField(),
        ),
    ).filter(_hfl_task_id__isnull=False).values("_hfl_task_id")
    uuid_ids = rows.annotate(
        _hfl_task_uuid=Case(
            When(
                resource_id__regex=(
                    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                    r"[0-9a-f]{4}-[0-9a-f]{12}$"
                ),
                then=Cast("resource_id", UUIDField()),
            ),
            default=Value(None),
            output_field=UUIDField(),
        ),
    ).filter(_hfl_task_uuid__isnull=False).values("_hfl_task_uuid")
    return Task.objects.filter(
        organization_id=organization_id,
    ).filter(Q(pk__in=numeric_ids) | Q(task_uuid__in=uuid_ids))


def _task_dependency_metadata(candidate_tasks, organization_id):
    """Compile only dependency scopes used by the candidate Task alerts."""
    from django.db.models import Count, Q

    from apps.restore.models import RestoreRecord
    from apps.task.models import Task, TaskResource

    rows = TaskResource.objects.filter(
        task_id__in=candidate_tasks.values("pk"),
    ).values("resource_type", "resource_subtype").distinct()
    resource_kinds = set()
    for row in rows:
        resource_type = row["resource_type"]
        subtype = row["resource_subtype"]
        if resource_type in ("node", "host") or (
            resource_type == "backup_source" and subtype == "agent"
        ):
            resource_kinds.add("node")
        elif resource_type == "source_resource" or (
            resource_type == "backup_source" and subtype == "nas"
        ):
            resource_kinds.add("source_resource")
        elif resource_type == "backup_config":
            resource_kinds.add("backup_config")
        elif resource_type in ("repository", "target_repository"):
            resource_kinds.add("repository")
        elif resource_type == "restore_plan":
            resource_kinds.add("restore_plan")
        elif resource_type == "snapshot":
            resource_kinds.add("backup_config")

    fields = (
        "backup_config_id",
        "repository_id",
        "target_repository_id",
        "restore_plan_id",
        "source_ref_id",
        "restore_record_id",
        "source_snapshot_id",
        "source_snapshot_directory_id",
    )
    counts = candidate_tasks.aggregate(**{
        field: Count(
            "pk",
            filter=(
                Q(request_payload__has_key=field)
                & ~Q(**{f"request_payload__{field}": None})
            ),
        )
        for field in fields
    }, _hfl_snapshot_download=Count(
        "pk",
        filter=Q(task_type=Task.Type.SNAPSHOT_DOWNLOAD),
    ), _hfl_chat_tasks=Count(
        "pk",
        filter=Q(task_type=Task.Type.INSIGHT_WORKSPACE_RESTORE),
    ))
    has_snapshot_download = bool(counts.pop("_hfl_snapshot_download"))
    has_chat_task_type = bool(counts.pop("_hfl_chat_tasks"))
    payload_fields = {field for field, count in counts.items() if count}
    if "backup_config_id" in payload_fields:
        resource_kinds.add("backup_config")
    if {"repository_id", "target_repository_id"} & payload_fields:
        resource_kinds.add("repository")
    if "restore_plan_id" in payload_fields:
        resource_kinds.add("restore_plan")
    restore_purposes = set(RestoreRecord.objects.filter(
        organization_id=organization_id,
        task_id__in=candidate_tasks.values("pk"),
    ).values_list("purpose", flat=True))
    return {
        "resource_kinds": frozenset(resource_kinds),
        "payload_fields": frozenset(payload_fields),
        "has_snapshot_download": has_snapshot_download,
        "has_restore_records": bool(restore_purposes),
        "has_chat_tasks": has_chat_task_type or "lens_workspace" in restore_purposes,
        "source_types": frozenset(
            value for value in candidate_tasks.values_list(
                "request_payload__source_type", flat=True,
            ).distinct() if value
        ),
    }
