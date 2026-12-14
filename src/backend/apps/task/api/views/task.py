from __future__ import annotations

import json
from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.utils.dateparse import parse_datetime
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response

from apps.iam.permissions_org import IsOrgAuthorizedMember, IsOrgOperator, IsOrgReader, get_membership
from apps.iam.resource_access import filter_task_queryset
from apps.task.api.pagination import TaskPagination
from apps.task.api.serializers import (
    DashboardTaskStatisticsSerializer,
    TaskCancelSerializer,
    TaskCreateSerializer,
    TaskEventSerializer,
    TaskRetrySerializer,
    TaskSerializer,
    TaskStepSerializer,
)
from apps.task.api.serializers.task import task_detail_serializer_context
from apps.task.constants import RESTORE_TASK_TYPES
from apps.task.models import Task
from apps.task.selectors.interface import (
    dashboard_task_statistics,
    get_task,
    list_task_events,
    list_task_steps,
    list_tasks,
    task_statistics,
)
from apps.task.services.interface import cancel_task, retry_task


def health(_request):
    return JsonResponse({"app": "task", "status": "ok"})


class TaskViewSet(viewsets.ModelViewSet):
    serializer_class = TaskSerializer
    pagination_class = TaskPagination
    permission_classes = [IsAuthenticated, IsOrgOperator]
    lookup_field = "task_uuid"
    lookup_value_regex = "[0-9a-fA-F-]{36}"
    http_method_names = ["get", "post", "head", "options"]

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated(), IsOrgReader()]
        return [IsAuthenticated(), IsOrgAuthorizedMember()]

    def _membership(self):
        membership = get_membership(self.request)
        if membership is None:
            raise ValidationError({"org": "organization membership required"})
        return membership

    def _organization_id(self) -> int:
        return self._membership().organization_id

    def get_queryset(self):
        params = self.request.query_params
        ordering = (params.get("ordering") or "-started_at").strip()
        if ordering not in {"started_at", "-started_at", "finished_at", "-finished_at"}:
            ordering = "-started_at"
        search_field = (params.get("search_field") or "").strip().lower()
        if search_field not in {"", "name", "uuid"}:
            raise ValidationError(
                {"search_field": "search_field must be one of: name, uuid."}
            )
        resource_id = params.get("resource_id")
        try:
            resource_id_int = (
                int(resource_id) if resource_id not in (None, "") else None
            )
        except ValueError as exc:
            raise ValidationError(
                {"resource_id": "resource_id must be an integer."}
            ) from exc
        raw_details = None
        list_query = self.action in {"list", "statistics"}
        raw_uuids = params.get("task_uuids", "") if list_query else ""
        task_uuids = []
        if raw_uuids:
            values = raw_uuids.split(",")
            if len(values) > 100:
                raise ValidationError({"task_uuids": "Provide at most 100 task UUIDs."})
            try:
                task_uuids = [UUID(value.strip()) for value in values]
            except ValueError as exc:
                raise ValidationError({"task_uuids": "Expected valid task UUIDs."}) from exc
        config_id = None
        if list_query and "backup_config_id" in params:
            try:
                config_id = int(params["backup_config_id"])
                if not 0 < config_id <= 2**63 - 1:
                    raise ValueError
            except ValueError as exc:
                raise ValidationError({"backup_config_id": "Provide a positive configuration ID."}) from exc
        if ((params.get("search") or "").strip() or config_id is not None) and not getattr(
            self.request, "hfl_support_readonly", False,
        ):
            from apps.iam.query_authorization import request_authorization
            from apps.iam.task_projection import filter_task_detail_queryset

            context = request_authorization(self.request)
            if context is not None:
                # Search the same names the serializer can disclose, never a
                # hidden filename through matching rows or aggregate totals.
                raw_details = filter_task_detail_queryset(
                    Task.objects.all(), context, action="operations.tasks.view",
                )
        queryset = list_tasks(
            organization_id=self._organization_id(),
            status=params.get("status") or None,
            task_type=params.get("task_type") or None,
            exclude_insight_workspace_restores=(
                (params.get("exclude_insight_workspace_restores") or "").strip().lower()
                == "true"
            ),
            trigger_type=params.get("trigger_type") or None,
            resource_type=params.get("resource_type") or None,
            resource_subtype=params.get("resource_subtype") or None,
            resource_id=resource_id_int,
            search=params.get("search") or None,
            search_field=search_field or None,
            raw_detail_queryset=raw_details,
            created_after=parse_datetime(params.get("created_after") or ""),
            created_before=parse_datetime(params.get("created_before") or ""),
            finished_after=parse_datetime(params.get("finished_after") or ""),
            finished_before=parse_datetime(params.get("finished_before") or ""),
            active_after=parse_datetime(params.get("active_after") or ""),
            active_before=parse_datetime(params.get("active_before") or ""),
            ordering=ordering,
            terminal_only=(params.get("terminal_only") or "").strip().lower() == "true",
            collapse_replacements=(
                list_query
                and not task_uuids
                and not params.get("finished_after")
                and not params.get("finished_before")
                and (params.get("terminal_only") or "").strip().lower() != "true"
            ),
        )
        if task_uuids:
            queryset = queryset.filter(task_uuid__in=task_uuids)
        if config_id is not None:
            queryset = queryset.filter(
                Q(request_payload__backup_config_id=config_id)
                | Q(request_payload__backup_config_id=str(config_id))
            )
            if raw_details is not None:
                queryset = queryset.filter(pk__in=raw_details.order_by().values("pk"))
        return filter_task_queryset(self.request, queryset)

    def get_object(self):
        task = get_task(
            organization_id=self._organization_id(),
            task_uuid=self.kwargs[self.lookup_field],
        )
        if task is None:
            raise NotFound("task not found")
        visible = filter_task_queryset(
            self.request,
            Task.objects.filter(pk=task.pk),
        ).exists()
        if not visible:
            raise NotFound("task not found")
        return task

    def get_serializer_class(self):
        if self.action == "create":
            return TaskCreateSerializer
        return TaskSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action == "retrieve":
            context.update(task_detail_serializer_context(self.request))
        if self.action == "create":
            context["organization_id"] = self._organization_id()
        return context

    def create(self, request, *args, **kwargs):
        from common.extension_spi import get_authz_provider
        if get_authz_provider() is not None:
            raise PermissionDenied("Create tasks through the governed business workflow.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = serializer.save()
        return Response(TaskSerializer(task).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="statistics")
    def statistics(self, request):
        return Response(
            task_statistics(
                organization_id=self._organization_id(),
                queryset=self.get_queryset(),
            )
        )

    @action(detail=False, methods=["get"], url_path="dashboard-statistics")
    def dashboard_statistics(self, request):
        raw_windows = request.query_params.get("windows", "")
        if len(raw_windows) > 4096:
            raise ValidationError({"windows": "Statistics windows are too large."})
        try:
            windows = json.loads(raw_windows)
        except (TypeError, ValueError):
            raise ValidationError({"windows": "A JSON array of statistics windows is required."}) from None
        serializer = DashboardTaskStatisticsSerializer(data={
            "windows": windows,
            "recovery_created_after": request.query_params.get("recovery_created_after"),
        })
        serializer.is_valid(raise_exception=True)
        return Response(dashboard_task_statistics(
            organization_id=self._organization_id(),
            queryset=self.get_queryset(),
            **serializer.validated_data,
        ))

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, task_uuid=None):
        serializer = TaskCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = self.get_object()
        from common.extension_spi import get_authz_provider
        if get_authz_provider() is not None:
            if task.task_type != Task.Type.BACKUP:
                raise PermissionDenied("Use the governed business workflow to cancel this task.")
            from apps.protection.api.views.backup_task import _assert_task_resource_access
            _assert_task_resource_access(request, task, action="protection.backup_configurations.cancel")
        task_type = task.task_type
        if task_type in RESTORE_TASK_TYPES:
            raise ValidationError(
                {"detail": "Restore tasks must be stopped from the restore workflow."}
            )
        if task_type == Task.Type.REPOSITORY_OPERATION:
            raise ValidationError(
                {"detail": "Repository tasks are managed by the server scheduler."}
            )
        if task_type == Task.Type.BACKUP_CONFIG_PROVISION:
            raise ValidationError(
                {"detail": "Storage validation is managed by the backup configuration workflow."}
            )
        if task_type == Task.Type.SOURCE_UNREGISTER:
            raise ValidationError(
                {
                    "detail": (
                        "Source deregistration tasks cannot be cancelled. "
                        "Resolve the prerequisite and submit a new request if cleanup did not start."
                    )
                }
            )
        try:
            task = cancel_task(
                task_uuid=task_uuid,
                organization_id=self._organization_id(),
                reason=serializer.validated_data.get("reason") or "",
            )
        except Task.DoesNotExist as exc:
            raise NotFound("task not found") from exc
        except DjangoValidationError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(self.get_serializer(task).data)

    @action(detail=True, methods=["post"], url_path="retry")
    def retry(self, request, task_uuid=None):
        serializer = TaskRetrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        current_task = self.get_object()
        if current_task.task_type == Task.Type.SNAPSHOT_DELETE:
            raise ValidationError(
                {"detail": "Retry snapshot deletion from the snapshot workflow."}
            )
        if current_task.task_type == Task.Type.BACKUP_CONFIG_RESET:
            raise ValidationError(
                {"detail": "Retry from the backup configuration reset workflow."}
            )
        from common.extension_spi import get_authz_provider
        if get_authz_provider() is not None:
            if current_task.task_type != Task.Type.BACKUP:
                raise PermissionDenied("Use the governed business workflow to retry this task.")
            from apps.protection.api.views.backup_task import _assert_task_resource_access
            _assert_task_resource_access(request, current_task, action="protection.backup_configurations.run")
        if current_task.task_type in RESTORE_TASK_TYPES:
            raise ValidationError(
                {
                    "detail": (
                        "Restore tasks must be restarted from their originating "
                        "restore workflow."
                    )
                }
            )
        if current_task.task_type == Task.Type.REPOSITORY_OPERATION:
            raise ValidationError(
                {"detail": "Repository tasks are retried by the server scheduler."}
            )
        if (
            current_task.task_type == Task.Type.SOURCE_UNREGISTER
            and current_task.error_code
            in {
                "SOURCE_UNREGISTER_PREFLIGHT_FAILED",
                "SOURCE_UNREGISTER_DEFERRED_CANCELLED",
                "SOURCE_UNREGISTER_INVALID_REQUEST",
                "TASK_CANCELLED",
            }
        ):
            raise ValidationError(
                {
                    "detail": (
                        "This deregistration did not start. Resolve the prerequisite "
                        "and submit a new request from the source deregistration dialog."
                    )
                }
            )
        try:
            if current_task.task_type == Task.Type.SOURCE_UNREGISTER:
                from apps.source.services.internal.backup_source_delete import (
                    retry_source_unregister_task,
                )

                task = retry_source_unregister_task(
                    task_uuid=task_uuid,
                    organization_id=self._organization_id(),
                    reason=serializer.validated_data.get("reason") or "",
                )
            elif current_task.task_type == Task.Type.BACKUP_CONFIG_PROVISION:
                from apps.protection.models import BackupConfig
                from apps.protection.services.backup_config_provision import (
                    retry_backup_config_provision,
                )

                payload = (
                    current_task.request_payload
                    if isinstance(current_task.request_payload, dict)
                    else {}
                )
                config = BackupConfig.objects.filter(
                    id=int(payload.get("backup_config_id") or 0),
                    organization_id=self._organization_id(),
                ).first()
                if config is None:
                    raise ValidationError(
                        {"detail": "Backup configuration no longer exists."}
                    )
                task = retry_backup_config_provision(config=config)
            else:
                task = retry_task(
                    task_uuid=task_uuid,
                    organization_id=self._organization_id(),
                    reason=serializer.validated_data.get("reason") or "",
                )
        except Task.DoesNotExist as exc:
            raise NotFound("task not found") from exc
        except DjangoValidationError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(self.get_serializer(task).data)

    def _assert_raw_details(self, task):
        from apps.iam.task_projection import task_detail_projection
        projection = task_detail_projection(self.request, [task])
        if projection is not None and not projection[task.pk]["details"]:
            raise NotFound("Task details are outside your authorized resource scope.")

    @action(detail=True, methods=["get"], url_path="steps")
    def steps(self, request, task_uuid=None):
        task = self.get_object()
        self._assert_raw_details(task)
        return Response(TaskStepSerializer(list_task_steps(task=task), many=True).data)

    @action(detail=True, methods=["get"], url_path="events")
    def events(self, request, task_uuid=None):
        task = self.get_object()
        self._assert_raw_details(task)
        params = request.query_params
        after_seq = params.get("after_seq")
        try:
            after_seq_int = int(after_seq) if after_seq not in (None, "") else None
        except ValueError as exc:
            raise ValidationError(
                {"after_seq": "after_seq must be an integer."}
            ) from exc
        queryset = list_task_events(
            task=task,
            level=params.get("level") or None,
            after_seq=after_seq_int,
        )
        page = self.paginate_queryset(queryset)
        if page is not None:
            data = TaskEventSerializer(page, many=True).data
            return self.get_paginated_response(data)
        return Response(TaskEventSerializer(queryset, many=True).data)
