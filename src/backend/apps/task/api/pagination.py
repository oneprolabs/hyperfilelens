"""Opt-in Tasks statistics from the exact authorized, filtered list queryset."""

from functools import partial

from django.core.paginator import Paginator
from django.utils.functional import cached_property

from apps.task.selectors.interface import task_statistics
from common.http.pagination import APIPagination


class _TaskPaginator(Paginator):
    def __init__(self, *args, total: int, **kwargs):
        self.total = total
        super().__init__(*args, **kwargs)

    @cached_property
    def count(self):
        return self.total


class TaskPagination(APIPagination):
    def paginate_queryset(self, queryset, request, view=None):
        self.stats = None
        if request.query_params.get("include_stats", "").lower() == "true":
            self.stats = task_statistics(queryset=queryset)
            self.django_paginator_class = partial(
                _TaskPaginator, total=self.stats["total"],
            )
        return super().paginate_queryset(queryset, request, view)

    def get_paginated_response(self, data):
        response = super().get_paginated_response(data)
        if self.stats is not None:
            response.data["data"]["stats"] = self.stats
        return response
