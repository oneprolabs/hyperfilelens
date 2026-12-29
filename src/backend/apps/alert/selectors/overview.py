"""Read a page and its counters from one permission-filtered statement."""

from django.core.exceptions import EmptyResultSet
from django.db.models import QuerySet

from apps.alert.constants import AlertSeverity, AlertStatus
from apps.alert.models import AlertRecord


def alert_page_with_stats(
    visible: QuerySet[AlertRecord], *, status: str, page: int, page_size: int,
) -> tuple[list[AlertRecord], int, dict[str, int]]:
    """Share the authorized set while keeping the page's status filter local."""
    stats_fields = ("total", "firing", "acknowledged", "resolved", "critical", "warning", "info")
    try:
        projected = visible.order_by().values(
            "id", "status", "severity", "last_triggered_at", "created_at",
        )
        sql, params = projected.query.get_compiler(using=visible.db).as_sql()
    except EmptyResultSet:
        return [], 0, dict.fromkeys(stats_fields, 0)

    status = "" if status == "all" else status
    # This scoped set contains no message or metadata. Fetch full model rows
    # only for the authorized page, in the same statement/snapshot.
    statement = f"""
        WITH visible AS MATERIALIZED ({sql}),
        counters AS (
            SELECT count(*) FILTER (WHERE %s = '' OR status = %s) AS page_total,
                   count(*) AS stats_total,
                   count(*) FILTER (WHERE status = %s) AS stats_firing,
                   count(*) FILTER (WHERE status = %s) AS stats_acknowledged,
                   count(*) FILTER (WHERE status = %s) AS stats_resolved,
                   count(*) FILTER (WHERE status <> %s AND severity = %s) AS stats_critical,
                   count(*) FILTER (WHERE status <> %s AND severity = %s) AS stats_warning,
                   count(*) FILTER (WHERE status <> %s AND severity = %s) AS stats_info
            FROM visible
        ),
        selected AS (
            SELECT id, last_triggered_at, created_at FROM visible
            WHERE %s = '' OR status = %s
            ORDER BY last_triggered_at DESC, created_at DESC, id DESC
            LIMIT %s OFFSET %s
        )
        SELECT alert_records.*, counters.*
        FROM counters LEFT JOIN selected ON TRUE
        LEFT JOIN alert_records ON alert_records.id = selected.id
        ORDER BY selected.last_triggered_at DESC, selected.created_at DESC, selected.id DESC
    """
    binds = (
        *params, status, status,
        AlertStatus.FIRING, AlertStatus.ACKNOWLEDGED, AlertStatus.RESOLVED,
        AlertStatus.RESOLVED, AlertSeverity.CRITICAL,
        AlertStatus.RESOLVED, AlertSeverity.WARNING,
        AlertStatus.RESOLVED, AlertSeverity.INFO,
        status, status, page_size, (page - 1) * page_size,
    )
    # RawQuerySet still applies the model's database converters and serializer.
    # The LEFT JOIN supplies the counters even when the requested page is empty.
    rows = list(AlertRecord.objects.raw(statement, binds, using=visible.db))
    first = rows[0]
    return (
        [row for row in rows if row.pk is not None],
        first.page_total,
        {key: getattr(first, f"stats_{key}") for key in stats_fields},
    )
