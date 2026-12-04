"""Shared time-window and display-order semantics for tenant and platform Tasks."""

from datetime import datetime

from django.db.models import DateTimeField, F, QuerySet, Value
from django.db.models.functions import Coalesce
from django.utils import timezone


def filter_task_time_window(
    queryset: QuerySet,
    *,
    active_after: datetime | None = None,
    active_before: datetime | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    finished_after: datetime | None = None,
    finished_before: datetime | None = None,
) -> QuerySet:
    """Match an activity interval, or preserve explicit legacy time filters."""
    queryset = queryset.alias(_window_start=Coalesce("started_at", "created_at"))
    if active_after is not None or active_before is not None:
        now = timezone.now()
        queryset = queryset.alias(
            _window_end=Coalesce(
                "finished_at", Value(now, output_field=DateTimeField()),
            ),
        )
        if active_after is not None:
            queryset = queryset.filter(_window_end__gte=active_after)
        return queryset.filter(_window_start__lte=active_before or now)
    for field, value in (
        ("created_at__gte", created_after),
        ("created_at__lte", created_before),
        ("finished_at__gte", finished_after),
        ("finished_at__lte", finished_before),
    ):
        if value is not None:
            queryset = queryset.filter(**{field: value})
    return queryset


def order_task_list(queryset: QuerySet, ordering: str) -> QuerySet:
    """Sort by displayed start time or end time, with unfinished tasks last."""
    if ordering in {"started_at", "-started_at"}:
        descending = ordering.startswith("-")
        return queryset.order_by(
            "-_window_start" if descending else "_window_start",
            "-id" if descending else "id",
        )
    if ordering == "finished_at":
        return queryset.order_by(F("finished_at").asc(nulls_last=True), "id")
    if ordering == "-finished_at":
        return queryset.order_by(F("finished_at").desc(nulls_last=True), "-id")
    return queryset.order_by("-created_at", "-id")
