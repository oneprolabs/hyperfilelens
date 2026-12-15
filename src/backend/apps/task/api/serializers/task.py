from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ObjectDoesNotExist
from rest_framework import serializers

from apps.task.constants import CLEANUP_TASKS_WITHOUT_CANCELLATION, RESTORE_TASK_TYPES
from apps.task.error_contract import backup_source_failure_projection, sanitize_task_detail, task_error_contract
from apps.task.models import Task, TaskDependency, TaskEvent, TaskResource, TaskStep
from apps.task.services.interface import create_task
from apps.task.trigger import task_trigger_source


class TaskResourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskResource
        fields = ["resource_type", "resource_subtype", "resource_id", "is_primary"]


class TaskStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskStep
        fields = ["id", "step_index", "step_name", "status", "progress", "created_at"]
        read_only_fields = fields


class TaskEventSerializer(serializers.ModelSerializer):
    step_id = serializers.IntegerField(read_only=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.message == "Directory backup failed":
            data["metadata"] = backup_source_failure_projection(data.get("metadata"))
        return sanitize_task_detail(data)

    class Meta:
        model = TaskEvent
        fields = ["id", "step_id", "seq", "level", "message", "metadata", "created_at"]
        read_only_fields = fields


class TaskDependencySerializer(serializers.ModelSerializer):
    blocking_task_uuid = serializers.SerializerMethodField()
    blocking_task_status = serializers.SerializerMethodField()

    class Meta:
        model = TaskDependency
        fields = [
            "id",
            "blocking_task_uuid",
            "blocking_task_status",
            "reference_type",
            "reference_id",
            "reference_task_type",
            "code",
            "detail",
            "auto_resumable",
            "is_active",
            "created_at",
            "last_checked_at",
            "next_check_at",
            "resolved_at",
        ]
        read_only_fields = fields

    def get_blocking_task_uuid(self, obj: TaskDependency) -> str | None:
        return str(obj.blocking_task.task_uuid) if obj.blocking_task_id else None

    def get_blocking_task_status(self, obj: TaskDependency) -> str | None:
        return obj.blocking_task.status if obj.blocking_task_id else None


class TaskHistoryQuerySerializer(serializers.Serializer):
    history_before = serializers.IntegerField(
        min_value=1, max_value=9223372036854775807, required=False,
    )


def task_detail_serializer_context(request) -> dict:
    query = TaskHistoryQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    return {
        "include_execution_history": True,
        "history_before": query.validated_data.get("history_before"),
    }


class TaskSerializer(serializers.ModelSerializer):
    error_details = serializers.SerializerMethodField()
    trigger_type = serializers.SerializerMethodField()
    execution_history = serializers.SerializerMethodField()
    execution_history_next_cursor = serializers.SerializerMethodField()

    def get_trigger_type(self, obj: Task) -> str:
        return task_trigger_source(obj)

    def _execution_history_page(self, obj: Task):
        from apps.task.selectors.interface import ExecutionHistoryPage, repository_execution_history

        if (
            not self.context.get("include_execution_history")
            or self._repository_operation(obj) is None
        ):
            return ExecutionHistoryPage([])
        if not hasattr(self, "_history_pages"):
            self._history_pages = {}
        if obj.pk not in self._history_pages:
            self._history_pages[obj.pk] = repository_execution_history(
                task=obj, before_id=self.context.get("history_before"),
            )
        return self._history_pages[obj.pk]

    def get_execution_history(self, obj: Task) -> list[dict]:
        return [
            {
                "task_uuid": str(task.task_uuid),
                "status": task.status,
                "started_at": task.started_at.isoformat() if task.started_at else None,
                "finished_at": task.finished_at.isoformat() if task.finished_at else None,
                "created_at": task.created_at.isoformat(),
            }
            for task in self._execution_history_page(obj).records
        ]

    def get_execution_history_next_cursor(self, obj: Task) -> int | None:
        return self._execution_history_page(obj).next_cursor

    def get_error_details(self, obj):
        return task_error_contract(obj, obj.resources.all())

    def to_representation(self, instance):
        data = sanitize_task_detail(super().to_representation(instance))
        request = self.context.get("request")
        if request is None:
            return data
        from apps.iam.task_projection import task_detail_projection, _reference
        if "task_projection" not in self.context:
            records = self.parent.instance if isinstance(self.parent, serializers.ListSerializer) else [instance]
            self.context["task_projection"] = task_detail_projection(request, records)
        projection = self.context["task_projection"]
        if projection is None or projection[instance.pk]["details"]:
            return data
        visible = projection[instance.pk]["refs"]
        data["resources"] = [TaskResourceSerializer(row).data for row in instance.resources.all() if _reference(row) in visible]
        data["primary_resource"] = next((TaskResourceSerializer(row).data for row in instance.resources.all()
                                         if row.is_primary and _reference(row) in visible), None)
        for field in ("request_payload", "initiator_context", "result_payload", "error_details", "transfer_progress",
                      "repository_owner", "repository_target", "repository_cleanup", "repository_cancellation"):
            data[field] = None
        for field in ("steps", "recent_events", "dependencies", "execution_history"):
            data[field] = []
        data["error_message"] = ""
        data["display_name"] = instance.task_type
        data["current_step"] = ""
        data["replaces_task_uuid"] = None
        data["replacement_task_uuid"] = None
        data["execution_history_next_cursor"] = None
        return data

    resources = TaskResourceSerializer(many=True, read_only=True)
    steps = TaskStepSerializer(many=True, read_only=True)
    recent_events = serializers.SerializerMethodField()
    primary_resource = serializers.SerializerMethodField()
    transfer_progress = serializers.SerializerMethodField()
    operation_type = serializers.SerializerMethodField()
    repository_owner = serializers.SerializerMethodField()
    repository_target = serializers.SerializerMethodField()
    repository_cleanup = serializers.SerializerMethodField()
    repository_cancellation = serializers.SerializerMethodField()
    replaces_task_uuid = serializers.SerializerMethodField()
    replacement_task_uuid = serializers.SerializerMethodField()
    dependencies = serializers.SerializerMethodField()

    def get_dependencies(self, obj):
        request = self.context.get("request")
        if request is None:
            return TaskDependencySerializer(obj.dependencies.all(), many=True).data
        from apps.iam.task_dependencies import task_dependency_projection

        if "task_dependency_projection" not in self.context:
            records = (
                self.parent.instance
                if isinstance(self.parent, serializers.ListSerializer) else [obj]
            )
            self.context["task_dependency_projection"] = task_dependency_projection(
                request, records,
            )
        projection = self.context["task_dependency_projection"]
        if projection is None:
            return TaskDependencySerializer(obj.dependencies.all(), many=True).data
        results = []
        for row, redact in projection.get(obj.pk, []):
            data = dict(TaskDependencySerializer(row).data)
            if redact:
                data.update(
                    blocking_task_uuid=None, blocking_task_status=None,
                    reference_id="", reference_task_type="",
                    detail="Waiting for a prerequisite operation to finish.",
                )
            results.append(data)
        return results

    actions = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id",
            "organization_id",
            "task_uuid",
            "task_type",
            "display_name",
            "status",
            "progress",
            "current_step",
            "retry_count",
            "recovery_attempt",
            "replaces_task_uuid",
            "replacement_task_uuid",
            "execution_history",
            "execution_history_next_cursor",
            "trigger_type",
            "request_payload",
            "initiator_context",
            "group_uuid",
            "result_payload",
            "transfer_progress",
            "operation_type",
            "repository_owner",
            "repository_target",
            "repository_cleanup",
            "repository_cancellation",
            "error_code",
            "error_message",
            "error_details",
            "started_at",
            "finished_at",
            "created_at",
            "updated_at",
            "resources",
            "primary_resource",
            "steps",
            "recent_events",
            "dependencies",
            "actions",
        ]
        read_only_fields = fields

    def get_replaces_task_uuid(self, obj: Task) -> str | None:
        return str(obj.replaces_task.task_uuid) if obj.replaces_task_id else None

    def get_replacement_task_uuid(self, obj: Task) -> str | None:
        try:
            replacement = obj.replacement_task
        except ObjectDoesNotExist:
            return None
        return str(replacement.task_uuid)

    def get_actions(self, obj: Task) -> dict[str, bool]:
        source_unregister_not_started = (
            obj.task_type == Task.Type.SOURCE_UNREGISTER
            and obj.error_code
            in {
                "SOURCE_UNREGISTER_PREFLIGHT_FAILED",
                "SOURCE_UNREGISTER_DEFERRED_CANCELLED",
                "SOURCE_UNREGISTER_INVALID_REQUEST",
                "TASK_CANCELLED",
            }
        )
        backup_config_discarded = (
            obj.task_type == Task.Type.BACKUP_CONFIG_PROVISION
            and isinstance(obj.result_payload, dict)
            and obj.result_payload.get("backup_config_discarded") is True
        )
        actions = {
            "can_cancel": False
            if obj.task_type
            in {Task.Type.SOURCE_UNREGISTER, Task.Type.BACKUP_CONFIG_PROVISION}
            else (
                obj.status in {Task.Status.PENDING, Task.Status.RUNNING}
                and obj.task_type
                not in CLEANUP_TASKS_WITHOUT_CANCELLATION | {
                    Task.Type.NODE_LIFECYCLE,
                    Task.Type.REPOSITORY_OPERATION,
                }
            ),
            "can_recheck": False,
            "can_retry": (
                obj.task_type not in RESTORE_TASK_TYPES
                and obj.task_type
                not in {
                    Task.Type.NODE_LIFECYCLE,
                    Task.Type.REPOSITORY_OPERATION,
                    Task.Type.SNAPSHOT_DELETE,
                    Task.Type.BACKUP_CONFIG_RESET,
                }
                and not source_unregister_not_started
                and not backup_config_discarded
                and obj.status
                in {Task.Status.FAILED, Task.Status.TIMEOUT, Task.Status.CANCELLED}
            ),
            "can_force": False,
        }
        from common.extension_spi import get_authz_provider
        if get_authz_provider() is not None:
            request = self.context.get("request")
            can_cancel = False
            can_retry = False
            if request is not None and obj.task_type == Task.Type.BACKUP:
                from rest_framework.exceptions import PermissionDenied
                from apps.protection.api.views.backup_task import _assert_task_resource_access
                for action, permission in (
                    ("cancel", "protection.backup_configurations.cancel"),
                    ("retry", "protection.backup_configurations.run"),
                ):
                    try:
                        _assert_task_resource_access(request, obj, action=permission)
                    except PermissionDenied:
                        continue
                    if action == "cancel":
                        can_cancel = True
                    else:
                        can_retry = True
            elif request is not None and obj.task_type in RESTORE_TASK_TYPES:
                from rest_framework.exceptions import PermissionDenied
                from apps.restore.api.views.restore_task import assert_restore_task_access
                try:
                    assert_restore_task_access(request, obj)
                except PermissionDenied:
                    pass
                else:
                    can_cancel = True
            actions["can_cancel"] &= can_cancel
            actions["can_retry"] &= can_retry
        return actions

    def get_transfer_progress(self, obj: Task) -> dict | None:
        payload = obj.result_payload if isinstance(obj.result_payload, dict) else {}
        transfer = payload.get("transfer_progress")
        return transfer if isinstance(transfer, dict) else None

    def get_recent_events(self, obj: Task) -> list[dict]:
        events = obj.events.order_by("-seq", "-id")[:5]
        return TaskEventSerializer(list(reversed(list(events))), many=True).data

    def get_primary_resource(self, obj: Task) -> dict | None:
        resource = next((item for item in obj.resources.all() if item.is_primary), None)
        return TaskResourceSerializer(resource).data if resource else None

    def _repository_operation(self, obj: Task):
        if obj.task_type != Task.Type.REPOSITORY_OPERATION:
            return None
        try:
            return obj.repository_operation
        except ObjectDoesNotExist:
            return None

    def get_operation_type(self, obj: Task) -> str | None:
        operation = self._repository_operation(obj)
        return operation.operation_type if operation else None

    def get_repository_owner(self, obj: Task) -> dict | None:
        operation = self._repository_operation(obj)
        if operation is None:
            return None
        return {
            "type": operation.owner_type,
            "node_id": operation.owner_node_id,
            "identity": operation.owner_identity,
        }

    def get_repository_target(self, obj: Task) -> dict | None:
        operation = self._repository_operation(obj)
        if operation is None or operation.execution_target_id is None:
            return None
        return {
            "id": operation.execution_target_id,
            "key": operation.execution_target.target_key,
            "repository_subdir": operation.execution_target.repository_subdir,
        }

    def get_repository_cleanup(self, obj: Task) -> dict | None:
        operation = self._repository_operation(obj)
        if operation is None or operation.operation_type not in {
            "cleanup.target",
            "cleanup.repository",
        }:
            return None
        return {
            "force": operation.force,
            "triggered_by_task_uuid": (
                str(operation.triggered_by_task.task_uuid)
                if operation.triggered_by_task_id
                else None
            ),
            "triggered_by_task_type": (
                operation.triggered_by_task.task_type
                if operation.triggered_by_task_id
                else None
            ),
        }

    def get_repository_cancellation(self, obj: Task) -> dict | None:
        operation = self._repository_operation(obj)
        if operation is None:
            return None
        supported = (
            operation.owner_type == "controller"
            and operation.operation_type
            in {
                "maintenance.quick",
                "maintenance.full",
            }
        )
        return {
            "supported": supported,
            "requested_at": (
                operation.cancel_requested_at.isoformat()
                if operation.cancel_requested_at is not None
                else None
            ),
        }


class TaskResourceInputSerializer(serializers.Serializer):
    resource_type = serializers.ChoiceField(choices=TaskResource.Type.choices)
    resource_subtype = serializers.CharField(
        required=False, allow_blank=True, max_length=32
    )
    resource_id = serializers.IntegerField(min_value=1)
    is_primary = serializers.BooleanField(required=False, default=False)


class TaskStepInputSerializer(serializers.Serializer):
    step_name = serializers.CharField(max_length=64)
    status = serializers.ChoiceField(
        choices=TaskStep.Status.choices,
        required=False,
        default=TaskStep.Status.PENDING,
    )
    progress = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0.00"),
        max_value=Decimal("100.00"),
        required=False,
        default=Decimal("0.00"),
    )


class TaskCreateSerializer(serializers.Serializer):
    task_type = serializers.ChoiceField(
        choices=[
            choice
            for choice in Task.Type.choices
            if choice[0]
            not in {
                *RESTORE_TASK_TYPES,
                Task.Type.NODE_LIFECYCLE,
                Task.Type.REPOSITORY_OPERATION,
                Task.Type.STORAGE_PROVIDER_VALIDATION,
            }
        ]
    )
    display_name = serializers.CharField(max_length=255, trim_whitespace=True)
    trigger_type = serializers.ChoiceField(
        choices=Task.TriggerType.choices,
        default=Task.TriggerType.MANUAL,
    )
    request_payload = serializers.JSONField(required=False)
    resources = TaskResourceInputSerializer(many=True, required=False)
    steps = TaskStepInputSerializer(many=True, required=False)

    def validate_resources(self, resources):
        if sum(1 for resource in resources if resource.get("is_primary")) > 1:
            raise serializers.ValidationError(
                "A task can have at most one primary resource."
            )
        return resources

    def create(self, validated_data):
        organization_id = self.context["organization_id"]
        return create_task(
            organization_id=organization_id,
            task_type=validated_data["task_type"],
            display_name=validated_data["display_name"],
            trigger_type=validated_data["trigger_type"],
            request_payload=validated_data.get("request_payload") or None,
            resources=validated_data.get("resources") or [],
            steps=validated_data.get("steps") or None,
        )


class TaskCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)


class TaskRetrySerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)


class TaskStatisticsWindowSerializer(serializers.Serializer):
    finished_after = serializers.DateTimeField()
    finished_before = serializers.DateTimeField()

    def validate(self, attrs):
        span = attrs["finished_before"] - attrs["finished_after"]
        if span < timedelta(0) or span > timedelta(days=2):
            raise serializers.ValidationError("Each statistics window must span at most two days.")
        return attrs


class DashboardTaskStatisticsSerializer(serializers.Serializer):
    recovery_created_after = serializers.DateTimeField()
    windows = TaskStatisticsWindowSerializer(many=True, allow_empty=False, max_length=7)
