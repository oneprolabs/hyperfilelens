"""Live scope for resource notifications, including already-published inbox rows."""

from django.db.models import BigIntegerField, Case, CharField, Q, UUIDField, Value, When
from django.db.models.functions import Cast

from apps.iam.activity_access import filter_activity_queryset
from apps.iam.resource_access import filter_resource_queryset
from common.extension_spi import get_authz_provider, get_repository_provider


def notification_source_ids(request, source_type, candidate_ids=None):
    if source_type == "alert":
        from apps.alert.models import AlertRecord

        rows = AlertRecord.objects.all()
        if candidate_ids is not None:
            # UserNotification stores source references as text. Cast the
            # small candidate subquery, not every AlertRecord primary key, so
            # PostgreSQL can keep using the AlertRecord UUID index. The CASE
            # also makes malformed legacy source IDs fail closed without
            # raising an invalid UUID error.
            alert_ids = candidate_ids.annotate(
                _hfl_inbox_uuid=Case(
                    When(
                        source_id__regex=(
                            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                            r"[0-9a-f]{4}-[0-9a-f]{12}$"
                        ),
                        then=Cast("source_id", UUIDField()),
                    ),
                    default=Value(None),
                    output_field=UUIDField(),
                ),
            ).values("_hfl_inbox_uuid")
            rows = rows.filter(pk__in=alert_ids)
        rows = filter_activity_queryset(
            request,
            rows,
            action="operations.alerts.view",
        )
    else:
        from apps.node.models import Node

        rows = Node.objects.all()
        if candidate_ids is not None:
            node_ids = candidate_ids.annotate(
                _hfl_inbox_id=Case(
                    When(
                        source_id__regex=r"^[1-9][0-9]{0,17}$",
                        then=Cast("source_id", BigIntegerField()),
                    ),
                    When(
                        source_id__regex=r"^[1-9][0-9]{18}$",
                        source_id__lte="9223372036854775807",
                        then=Cast("source_id", BigIntegerField()),
                    ),
                    default=Value(None),
                    output_field=BigIntegerField(),
                ),
            ).values("_hfl_inbox_id")
            rows = rows.filter(pk__in=node_ids)
        rows = filter_resource_queryset(
            request, rows, "node", action="resource.view",
        )
    return rows.annotate(_inbox_ref=Cast("pk", CharField())).order_by().values("_inbox_ref")


def filter_user_notification_queryset(request, queryset):
    # Custom repository notifications require live extension authorization,
    # even if EE was removed after the notification was created.
    provider = get_repository_provider()
    hook = getattr(provider, "filter_initialization_notifications", None)
    if callable(hook):
        queryset = hook(request, queryset)
    else:
        queryset = queryset.exclude(source_type__in=("managed_storage_owner", "managed_storage_admin"))
    if get_authz_provider() is None:
        return queryset
    # User and organization filtering happen before this function is called.
    # Avoid compiling Alert/Node authorization when this user's inbox has no
    # candidate rows.
    if not queryset.exists():
        return queryset.none()
    alert_ids = queryset.filter(source_type="alert").order_by().values("source_id")
    node_ids = queryset.filter(source_type="node").order_by().values("source_id")
    condition = ~Q(source_type__in=("alert", "node"))
    for kind, candidate_ids in (("alert", alert_ids), ("node", node_ids)):
        # Do not compile the authorization tree for a source type that is not
        # present in this user's inbox. This is especially important because
        # Node authorization also pulls the retained task-resource scope.
        if not candidate_ids.exists():
            continue
        condition |= Q(
            source_type=kind,
            source_id__in=notification_source_ids(
                request, kind, candidate_ids=candidate_ids,
            ),
        )
    return queryset.filter(condition)
