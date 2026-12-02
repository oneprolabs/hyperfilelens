from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.iam.resource_api import GovernedResourceMixin
from apps.iam.backup_repository_selection import (
    backup_repository_update_guard, validate_backup_repository_choice,
)
from apps.iam.org_context import require_org
from apps.iam.permissions_org import IsOrgOperator, IsOrgReader
from apps.iam.resource_access import assert_resource_access, filter_resource_queryset
from apps.iam.resource_access import record_resource_owner
from apps.protection.api.pagination import ProtectionPagination
from apps.protection.api.execution_access import (
    assert_source_cleanup, assert_scheduled_config_write,
)
from apps.protection.api.serializers import (
    BackupConfigDetailSerializer,
    BackupConfigListSerializer,
    BackupConfigResetSerializer,
    BackupConfigWriteSerializer,
)
from apps.protection.models import BackupConfig
from apps.protection.selectors.backup_config import (
    backup_configs_queryset,
    filter_backup_configs,
    get_backup_config,
)
from apps.protection import services as protection_services
from apps.protection.services.directory_size_estimate import (
    backup_config_needs_directory_estimate_refresh,
)
from apps.protection.services.backup_config_idempotency import (
    BackupConfigCreateIdempotencyConflict,
    execute_idempotent_backup_config_create,
)
from apps.protection.tasks.directory_size_estimate import (
    refresh_backup_config_directory_estimates_task,
)
from apps.protection.tasks.repository_policy import sync_backup_config_repository_policy_task


def _validation_error(exc: DjangoValidationError) -> ValidationError:
    if hasattr(exc, "message_dict"):
        return ValidationError(exc.message_dict)
    return ValidationError({"detail": exc.messages})


def _queue_directory_estimate_precache(config: BackupConfig) -> None:
    if not backup_config_needs_directory_estimate_refresh(config):
        return
    transaction.on_commit(
        lambda config_id=config.id: refresh_backup_config_directory_estimates_task.delay(
            config_id=config_id
        )
    )


def _update_touches_directory_estimate_inputs(data: dict) -> bool:
    """True when update may require (re)caching directory du estimates."""
    return any(
        field in data
        for field in ("directories", "source_type", "source_ref_id")
    )


def _idempotency_key(request) -> str:
    raw = str(request.headers.get("Idempotency-Key") or "")
    if not raw:
        return ""
    if raw != raw.strip() or len(raw) > 128 or any(ord(char) < 33 or ord(char) > 126 for char in raw):
        raise ValidationError(
            {"idempotency_key": "Must be at most 128 visible ASCII characters without surrounding whitespace."}
        )
    return raw


class _BackupConfigViewSetBase(viewsets.ModelViewSet):
    governance_resource_type = "backup_config"
    governance_manage_action = "protection.manage"
    serializer_class = BackupConfigListSerializer
    permission_classes = [IsAuthenticated, IsOrgOperator]
    pagination_class = ProtectionPagination
    queryset = BackupConfig.objects.none()

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), IsOrgReader()]
        return super().get_permissions()

    def get_queryset(self):
        org = require_org(self.request)
        params = self.request.query_params
        repo_id = params.get("repository_id")
        queryset = filter_backup_configs(
            backup_configs_queryset(organization_id=org.id),
            search=params.get("search") or None,
            source_type=params.get("source_type") or None,
            repository_id=int(repo_id) if repo_id else None,
            ordering=params.get("ordering") or None,
        )
        for field in ("backup_policy_id", "file_filter_rule_id"):
            if value := params.get(field):
                if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 0 < int(value) < 2**63:
                    raise ValidationError({field: "Expected a positive integer."})
                queryset = queryset.filter(**{field: int(value)})
        if (recovery_enabled := params.get("recovery_plan_enabled")) is not None:
            if recovery_enabled not in {"true", "false"}:
                raise ValidationError({"recovery_plan_enabled": "Expected true or false."})
            queryset = queryset.filter(recovery_plan_enabled=recovery_enabled == "true")
        return filter_resource_queryset(
            self.request,
            queryset,
            "backup_config",
            action=self._resource_action(),
        )

    def get_object(self):
        org = require_org(self.request)
        config = get_backup_config(organization_id=org.id, config_id=int(self.kwargs["pk"]))
        if config is None:
            raise NotFound("backup config not found")
        assert_resource_access(
            self.request,
            "backup_config",
            config.id,
            action=self._resource_action(),
        )
        return config

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def create(self, request, *args, **kwargs):
        org = require_org(request)
        serializer = BackupConfigWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assert_scheduled_config_write(request, serializer.validated_data)
        idempotency_key = _idempotency_key(request)

        def create_result() -> tuple[BackupConfig, dict, int]:
            owner_id = validate_backup_repository_choice(request, serializer.validated_data)
            try:
                config = protection_services.backup_config.create_backup_config(
                    organization_id=org.id,
                    data=serializer.validated_data,
                )
            except DjangoValidationError as exc:
                raise _validation_error(exc) from exc
            record_resource_owner(
                organization_id=org.id,
                resource_type="backup_config",
                resource_id=config.id,
                owner_id=owner_id if owner_id is not None else request.user.id,
                **({"created_by_id": request.user.id} if owner_id is not None else {}),
            )
            if config.status == BackupConfig.Status.ACTIVE:
                transaction.on_commit(
                    lambda config_id=config.id: sync_backup_config_repository_policy_task.delay(
                        config_id=config_id
                    )
                )
                _queue_directory_estimate_precache(config)
            response_status = (
                status.HTTP_202_ACCEPTED
                if config.status == BackupConfig.Status.PROVISIONING
                else status.HTTP_201_CREATED
            )
            return config, dict(BackupConfigDetailSerializer(config).data), response_status

        if not idempotency_key:
            _config, payload, response_status = create_result()
            return Response(payload, status=response_status)

        try:
            result = execute_idempotent_backup_config_create(
                organization_id=org.id,
                idempotency_key=idempotency_key,
                data=dict(serializer.validated_data),
                create=create_result,
            )
        except BackupConfigCreateIdempotencyConflict as exc:
            return Response(
                {
                    "detail": str(exc),
                    "error_code": "BACKUP_CONFIG.IDEMPOTENCY_CONFLICT",
                },
                status=status.HTTP_409_CONFLICT,
            )
        response = Response(result.payload, status=result.status_code)
        response["Idempotency-Replayed"] = "true" if result.replayed else "false"
        return response

    def retrieve(self, request, *args, **kwargs):
        config = self.get_object()
        return Response(BackupConfigDetailSerializer(config).data)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        config = self.get_object()
        serializer = BackupConfigWriteSerializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        try:
            with backup_repository_update_guard(request, serializer.validated_data, config):
                assert_scheduled_config_write(request, serializer.validated_data, config)
                config = protection_services.backup_config.update_backup_config(
                    config=config,
                    data=serializer.validated_data,
                )
        except DjangoValidationError as exc:
            raise _validation_error(exc) from exc
        transaction.on_commit(
            lambda config_id=config.id: sync_backup_config_repository_policy_task.delay(
                config_id=config_id
            )
        )
        # Name/remark-only edits must not re-hammer path.size for leftover pending
        # estimates; create and directory/source changes still enqueue.
        if _update_touches_directory_estimate_inputs(serializer.validated_data):
            _queue_directory_estimate_precache(config)
        return Response(BackupConfigDetailSerializer(config).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        config = self.get_object()
        try:
            result = protection_services.backup_config.delete_backup_config(config=config)
        except DjangoValidationError as exc:
            raise _validation_error(exc) from exc
        return Response(result, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="reset")
    def reset(self, request, *args, **kwargs):
        org = require_org(request)
        serializer = BackupConfigResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assert_source_cleanup(
            request, serializer.validated_data["source_ids"],
            config_action="protection.backup_configurations.manage",
        )
        try:
            result = protection_services.backup_config_reset.create_reset_tasks_for_sources(
                organization_id=org.id,
                source_ids=serializer.validated_data["source_ids"],
                confirmation=serializer.validated_data["confirmation"],
            )
        except DjangoValidationError as exc:
            raise _validation_error(exc) from exc
        return Response(result, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["post"], url_path="retry-provision")
    def retry_provision(self, request, *args, **kwargs):
        config = self.get_object()
        try:
            from apps.protection.services.backup_config_provision import (
                retry_backup_config_provision,
            )

            task = retry_backup_config_provision(config=config)
        except DjangoValidationError as exc:
            raise _validation_error(exc) from exc
        config.refresh_from_db()
        return Response(
            {
                "backup_config": BackupConfigDetailSerializer(config).data,
                "task_uuid": str(task.task_uuid),
            },
            status=status.HTTP_202_ACCEPTED,
        )


class BackupConfigViewSet(GovernedResourceMixin, _BackupConfigViewSetBase):
    """Resource-aware adapter over the unchanged business implementation."""

    governance_resource_type = "backup_config"
    governance_manage_action = "protection.manage"
