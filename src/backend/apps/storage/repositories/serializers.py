from __future__ import annotations

from rest_framework import serializers

from common.errors import AppError, FieldError
from common.extension_spi import get_authz_provider
from apps.iam.organization_policy import resolve_organization_policy

from apps.node.models import Node
from apps.node.models.base import NodeRole
from apps.node.services.internal.node_registry import agent_connection_status
from apps.protection.models import BackupConfig
from apps.source.constants import ResourceType
from apps.source.models import SourceResource
from apps.protection import conf as protection_conf
from apps.storage.repositories.models import (
    Repository,
    RepositoryLocationClaim,
    RepositoryTask,
)
from apps.task.error_contract import task_error_contract
from apps.task.models import Task
from apps.storage.selectors.interface import get_effective_storage_provider
from apps.storage.services.interface import create_repository, update_repository
from apps.storage.services.internal.repository_access import (
    explicit_repository_server_host,
    normalize_repository_server_host,
    repository_uses_bound_proxy,
)
from apps.storage.services.internal.repository_secrets import (
    SECRET_CONFIG_FIELDS,
    credential_hint,
    sanitize_repository_config,
)
from apps.storage.services.internal.repository_endpoints import (
    S3_ENDPOINT_EXTERNAL,
    compact_s3_repository_endpoints,
    normalize_s3_endpoint_host,
    s3_endpoint_snapshot,
)
from apps.storage.services.internal.nas_repair import (
    NAS_BIND_RECOVERY_CONFIRMATION,
    NAS_REPAIR_MUTABLE_CONFIG_FIELDS,
)
from apps.storage.services.internal.s3_bucket_name import s3_bucket_name_error
from apps.storage.services.internal.s3_url_style import normalize_s3_url_style
from apps.alert.models import AlertRecord


FORBIDDEN_CONFIG_FIELDS = {
    "bucket",
    "protocol",
    "nas_protocol",
    "bind_node_type",
    "bind_node_id",
    "repo_scope",
    "bind_node_name",
    "bind_node_ip",
    "proxy_node_id",
    "proxy_node_name",
    "proxy_node_ip",
    "mount_path",
    "repo_dir",
    "smb_server",
    "nfs_host",
    "nfs_export",
    "nfs_options",
    "endpoint_type",
    "external_endpoint",
    "internal_endpoint",
}

# These fields do not affect how an existing S3 repository is reached or
# authenticated. Updating them must not revalidate the repository's immutable
# location against today's Provider Catalog: a catalog entry can be renamed or
# removed after the repository was created while the saved endpoint remains
# valid.
S3_NON_CONNECTION_CONFIG_FIELDS = {
    "quota_gb",
    "quota_unit",
    "quota_alert_enabled",
    "quota_alert_threshold",
}


# Fields that an S3 repository cannot change once it has been created.
# Enforced in RepositoryWriteSerializer.validate() for update/partial_update.
LOCKED_S3_UPDATE_FIELDS = (
    "s3_platform",
    "s3_bucket",
    "config.endpoint",
    "config.prefix",
)


def normalize_nas_share_path(value: object) -> str:
    path = str(value or "").strip().replace("\\", "/")
    path = "/" + path.lstrip("/")
    while "//" in path:
        path = path.replace("//", "/")
    return path.rstrip("/") or "/"


def mount_options_include_read_only(value: object) -> bool:
    return any(option.strip().lower() == "ro" for option in str(value or "").split(","))


def normalize_s3_object_prefix(value: object) -> str:
    """Trim, strip leading slashes, collapse repeats, and append a trailing "/".

    Returns "" for empty/whitespace input.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned = raw.replace("\\", "/").lstrip("/").rstrip("/")
    if not cleaned:
        return ""
    while "//" in cleaned:
        cleaned = cleaned.replace("//", "/")
    return cleaned + "/"


def _associated_source_online_counts(organization_id, repository_ids):
    counts = dict.fromkeys(repository_ids, 0)
    configs = list(BackupConfig.objects.filter(
        organization_id=organization_id,
        repository_id__in=repository_ids,
        status=BackupConfig.Status.ACTIVE,
    ).values_list("repository_id", "source_type", "source_ref_id"))
    nas_ids = {ref_id for _, kind, ref_id in configs if kind != "agent"}
    nas = SourceResource.objects.filter(
        organization_id=organization_id, resource_type=ResourceType.NAS,
        is_deleted=False,
    ).select_related("bound_node").in_bulk(nas_ids)
    agent_ids = {ref_id for _, kind, ref_id in configs if kind == "agent"}
    agents = Node.objects.filter(
        organization_id=organization_id, role=NodeRole.AGENT, is_deleted=False,
    ).in_bulk(agent_ids)
    online_nodes = {}
    for repository_id, kind, ref_id in configs:
        resource = nas.get(ref_id) if kind != "agent" else None
        node = agents.get(ref_id) if kind == "agent" else (resource.bound_node if resource else None)
        if node is not None:
            if node.pk not in online_nodes:
                online_nodes[node.pk] = agent_connection_status(node) in {"online", "reconnecting"}
            counts[repository_id] += int(online_nodes[node.pk])
        elif resource is not None and resource.status == "active":
            counts[repository_id] += 1
    return counts


def _personal_owner_labels(context: dict, items: list[Repository]) -> dict[int, str] | None:
    """Enrich only already-authorized Personal repository responses, in one batch."""
    if not items:
        return None
    organization_id = items[0].organization_id
    if resolve_organization_policy(
        organization_id, request=context.get("request"),
    ).mode != "personal":
        return None
    resolver = getattr(get_authz_provider(), "resource_owner_labels", None)
    return resolver(
        organization_id=organization_id, resource_type="repository",
        resource_ids=[item.pk for item in items if item.organization_id == organization_id],
    ) if callable(resolver) else {}


class RepositoryListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        items = list(data)
        node_ids = {item.bind_node_id for item in items if item.bind_node_id}
        nodes = Node.objects.filter(id__in=node_ids).in_bulk() if node_ids else {}
        alert_ids = [str(item.id) for item in items]
        organization_id = self.context.get("organization_id") or (
            items[0].organization_id if items else None
        )
        online_counts = _associated_source_online_counts(organization_id, [item.id for item in items])
        alerts = {}
        for alert in AlertRecord.objects.filter(
            organization_id=organization_id,
            resource_type="backup_repository",
            resource_id__in=alert_ids,
            status__in=["pending", "firing", "acknowledged"],
            policy_id__isnull=False,
        ).order_by("-last_triggered_at"):
            alerts.setdefault(alert.resource_id, alert)
        for item in items:
            item._list_bind_node = nodes.get(item.bind_node_id)
            item._list_quota_alert = alerts.get(str(item.id))
            item._list_associated_source_online_count = online_counts[item.id]
        self.context["_personal_owner_labels"] = _personal_owner_labels(self.context, items)
        return super().to_representation(items)


class RepositorySerializer(serializers.ModelSerializer):
    maintenance_schedule = serializers.SerializerMethodField()
    config = serializers.SerializerMethodField()
    credential_hint = serializers.SerializerMethodField()
    bind_node_display_name = serializers.SerializerMethodField()
    bind_node_ip = serializers.SerializerMethodField()
    cross_proxy_access = serializers.SerializerMethodField()
    active_cleanup_task = serializers.SerializerMethodField()
    active_create_task = serializers.SerializerMethodField()
    initialization_state = serializers.SerializerMethodField()
    initialized_target_count = serializers.SerializerMethodField()
    quota_alert = serializers.SerializerMethodField()
    associated_source_count = serializers.IntegerField(read_only=True, allow_null=True, default=None)
    associated_source_online_count = serializers.SerializerMethodField()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if "_personal_owner_labels" not in self.context:
            self.context["_personal_owner_labels"] = _personal_owner_labels(self.context, [instance])
        labels = self.context["_personal_owner_labels"]
        if labels is not None:
            data["owner_display_name"] = labels.get(instance.pk)
        return data

    class Meta:
        model = Repository
        list_serializer_class = RepositoryListSerializer
        fields = [
            "id",
            "organization_id",
            "name",
            "repo_type",
            "status",
            "health",
            "health_failures",
            "health_error_code",
            "health_error_message",
            "config",
            "credential_id",
            "credential_hint",
            "s3_platform",
            "s3_bucket",
            "s3_bucket_mode",
            "capacity_bytes",
            "estimated_usage_bytes",
            "physical_usage_bytes",
            "storage_total_bytes",
            "storage_used_bytes",
            "storage_available_bytes",
            "storage_pool_key",
            "storage_mount_point",
            "last_checked_at",
            "metrics_last_attempt_at",
            "usage_probe_status",
            "usage_last_success_at",
            "usage_last_error",
            "capacity_probe_status",
            "capacity_last_success_at",
            "capacity_last_error",
            "removed_at",
            "cleanup_result",
            "created_at",
            "updated_at",
            "nas_protocol",
            "bind_node_type",
            "bind_node_id",
            "bind_node_display_name",
            "bind_node_ip",
            "cross_proxy_access",
            "active_cleanup_task",
            "active_create_task",
            "initialization_state",
            "initialized_target_count",
            "quota_alert",
            "associated_source_count",
            "associated_source_online_count",
            "maintenance_schedule",
        ]
        read_only_fields = fields

    def get_maintenance_schedule(self, obj):
        from apps.storage.services.internal.repository_operations import maintenance_settings
        settings = maintenance_settings()
        return [
            {
                "target": target.target_key,
                "timezone": str(settings.timezone),
                "next_full_due_at": target.maintenance_state.next_full_due_at,
                "next_reconcile_due_at": target.maintenance_state.next_reconcile_due_at,
                "day_group": target.maintenance_state.full_day_group,
                "slot_seconds": target.maintenance_state.full_slot_seconds,
            }
            for target in obj.execution_targets.filter(is_active=True).select_related("maintenance_state")
            if hasattr(target, "maintenance_state")
        ]

    def get_associated_source_online_count(self, obj: Repository) -> int:
        if hasattr(obj, "_list_associated_source_online_count"):
            return obj._list_associated_source_online_count
        return _associated_source_online_counts(obj.organization_id, [obj.id])[obj.id]

    def get_quota_alert(self, obj):
        alert = getattr(obj, "_list_quota_alert", None)
        if not hasattr(obj, "_list_quota_alert"):
            alert = AlertRecord.objects.filter(
                organization_id=obj.organization_id,
                resource_type="backup_repository",
                resource_id=str(obj.id),
                status__in=["pending", "firing", "acknowledged"],
                policy_id__isnull=False,
            ).order_by("-last_triggered_at").first()
        if not alert:
            return None
        metadata = alert.metadata or {}
        return {
            "active": True,
            "severity": alert.severity,
            "title": alert.title,
            "message": alert.message,
            "current_value": float(alert.current_value) if alert.current_value is not None else None,
            "threshold_value": float(alert.threshold_value) if alert.threshold_value is not None else None,
            "triggered_at": alert.first_triggered_at,
            "repeat_count": int(metadata.get("repeat_count") or 0),
        }

    def get_bind_node_display_name(self, obj: Repository) -> str | None:
        if not (obj.bind_node_id and obj.bind_node_type):
            return None
        node = getattr(obj, "_list_bind_node", None)
        if not hasattr(obj, "_list_bind_node"):
            node = (
                Node.objects.filter(id=obj.bind_node_id)
                .values_list("name", flat=True)
                .first()
            )
        return node.name if isinstance(node, Node) else node

    def get_config(self, obj: Repository) -> dict:
        return sanitize_repository_config(
            obj.config if isinstance(obj.config, dict) else {}
        )

    def get_credential_hint(self, obj: Repository) -> dict:
        return credential_hint(obj)

    def get_bind_node_ip(self, obj: Repository) -> str | None:
        if not (obj.bind_node_id and obj.bind_node_type):
            return None
        node = getattr(obj, "_list_bind_node", None)
        if not hasattr(obj, "_list_bind_node"):
            node = (
                Node.objects.filter(id=obj.bind_node_id)
                .values_list("ip_address", flat=True)
                .first()
            )
        return node.ip_address if isinstance(node, Node) else node

    def get_cross_proxy_access(self, obj: Repository) -> dict:
        if not repository_uses_bound_proxy(obj):
            return {
                "enabled": False,
                "ready": False,
                "host": None,
                "reason": "not_applicable",
            }
        if not protection_conf.PROTECTION_PROXY_REPOSITORY_SERVER_ENABLED:
            return {
                "enabled": False,
                "ready": False,
                "host": None,
                "reason": "feature_disabled",
            }
        node = getattr(obj, "_list_bind_node", None)
        if not hasattr(obj, "_list_bind_node"):
            node = Node.objects.filter(
                id=obj.bind_node_id,
                organization_id=obj.organization_id,
                role=NodeRole.PROXY,
                is_deleted=False,
            ).first()
        elif node is not None and (
            node.organization_id != obj.organization_id
            or node.role != NodeRole.PROXY
            or node.is_deleted
        ):
            node = None
        if node is None:
            return {
                "enabled": True,
                "ready": False,
                "host": None,
                "reason": "proxy_missing",
            }
        if node.availability != Node.Availability.ONLINE:
            return {
                "enabled": True,
                "ready": False,
                "host": None,
                "reason": "proxy_offline",
            }
        host, _source = explicit_repository_server_host(repository=obj, node=node)
        if not host:
            return {
                "enabled": True,
                "ready": False,
                "host": None,
                "reason": "host_missing",
            }
        return {"enabled": True, "ready": True, "host": host, "reason": "ready"}

    def get_active_cleanup_task(self, obj: Repository) -> dict | None:
        prefetched = getattr(obj, "active_lifecycle_operations", None)
        if prefetched is not None:
            operation = next(
                (
                    item
                    for item in prefetched
                    if item.operation_type
                    == RepositoryTask.OperationType.CLEANUP_REPOSITORY
                ),
                None,
            )
            if operation is None:
                return None
            task = operation.task
            return {
                "task_uuid": str(task.task_uuid),
                "status": task.status,
                "error_code": task.error_code,
                "error_message": task.error_message,
                "error_details": task_error_contract(task, task.resources.all()),
                "created_at": task.created_at,
            }
        operation = (
            RepositoryTask.objects.filter(
                repository=obj,
                operation_type=RepositoryTask.OperationType.CLEANUP_REPOSITORY,
                task__status__in=(Task.Status.PENDING, Task.Status.RUNNING),
            )
            .select_related("task")
            .order_by("-created_at", "-id")
            .first()
        )
        if operation is None:
            return None
        task = operation.task
        return {
            "task_uuid": str(task.task_uuid),
            "status": task.status,
            "error_code": task.error_code,
            "error_message": task.error_message,
            "error_details": task_error_contract(task, task.resources.all()),
            "created_at": task.created_at,
        }

    def get_active_create_task(self, obj: Repository) -> dict | None:
        from apps.storage.services.internal.repository_create import (
            CREATE_OPERATION_TYPES,
            active_repository_create_task,
            repository_create_task_payload,
        )

        prefetched = getattr(obj, "active_lifecycle_operations", None)
        operation = (
            next(
                (
                    item
                    for item in prefetched
                    if item.operation_type in CREATE_OPERATION_TYPES
                ),
                None,
            )
            if prefetched is not None
            else active_repository_create_task(obj)
        )
        if operation is None:
            return None
        return repository_create_task_payload(operation)

    def get_initialization_state(self, obj: Repository) -> str:
        claims = list(obj.location_claims.all())
        states = {claim.state for claim in claims}
        if RepositoryLocationClaim.State.RESIDUAL in states:
            return "attention_required"
        if obj.status == Repository.Status.REMOVED:
            return "released"
        if states & {
            RepositoryLocationClaim.State.RESERVED,
            RepositoryLocationClaim.State.INITIALIZING,
        }:
            return "initializing"
        owned_claims = [
            claim
            for claim in claims
            if claim.state == RepositoryLocationClaim.State.OWNED
        ]
        if owned_claims and any(
            claim.ownership_verified_at is None for claim in owned_claims
        ):
            return "unverified"
        if owned_claims:
            return "ready"
        if obj.repo_type == Repository.Type.NAS and not obj.bind_node_id:
            return "not_initialized"
        return "unverified"

    def get_initialized_target_count(self, obj: Repository) -> int:
        return sum(
            1
            for claim in obj.location_claims.all()
            if claim.state == RepositoryLocationClaim.State.OWNED
            and claim.ownership_verified_at is not None
        )


class RepositoryWriteSerializer(serializers.ModelSerializer):
    credential_payload = serializers.DictField(required=False, write_only=True)

    class Meta:
        model = Repository
        fields = [
            "name",
            "repo_type",
            "config",
            "credential_payload",
            "s3_platform",
            "s3_bucket",
            "s3_bucket_mode",
            "nas_protocol",
            "bind_node_type",
            "bind_node_id",
        ]
        extra_kwargs = {
            "config": {"required": False},
            "s3_platform": {"required": False, "allow_null": True},
            "s3_bucket": {"required": False, "allow_blank": True, "allow_null": True},
            "s3_bucket_mode": {"required": False},
            "nas_protocol": {"required": False, "allow_null": True},
            "bind_node_type": {"required": False, "allow_null": True},
            "bind_node_id": {"required": False, "allow_null": True},
        }

    def validate_config(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("config must be an object.")
        forbidden = sorted(FORBIDDEN_CONFIG_FIELDS & set(value))
        if forbidden:
            raise serializers.ValidationError(
                f"config contains forbidden fields: {', '.join(forbidden)}"
            )
        if "quota_unit" in value and value["quota_unit"] not in {"GB", "TB", "PB"}:
            raise serializers.ValidationError(
                {"quota_unit": "Storage limit unit must be GB, TB, or PB."}
            )
        if "proxy_repository_server_host" in value:
            value = dict(value)
            try:
                value["proxy_repository_server_host"] = (
                    normalize_repository_server_host(
                        value.get("proxy_repository_server_host")
                    )
                )
            except ValueError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return value

    def validate(self, attrs):
        instance = self.instance
        incoming_config = dict(attrs.get("config") or {})
        if "credential_mode" in incoming_config:
            raise serializers.ValidationError({"config": "Credential mode cannot be supplied by this API."})
        if instance is not None:
            from apps.storage.services.internal.repository_provider import managed_repository_provider
            if managed_repository_provider(instance) is not None and (
                incoming_config or attrs.get("credential_payload") is not None
            ):
                raise serializers.ValidationError({"config": "Managed Repository storage and credentials cannot be edited here."})
        inline_secrets = {
            key: incoming_config.pop(key)
            for key in SECRET_CONFIG_FIELDS
            if key in incoming_config
        }
        if inline_secrets:
            credential_payload = dict(inline_secrets)
            credential_payload.update(attrs.get("credential_payload") or {})
            attrs["credential_payload"] = credential_payload
            attrs["config"] = incoming_config
        if instance is not None and self.context.get("request_action") in {
            "update",
            "partial_update",
        }:
            locked_errors: dict[str, str] = {}
            if "repo_type" in attrs and attrs["repo_type"] != instance.repo_type:
                locked_errors["repo_type"] = "Repository type cannot be modified."
            if "s3_platform" in attrs:
                locked_errors["s3_platform"] = "S3 platform cannot be modified."
            if "s3_bucket" in attrs:
                locked_errors["s3_bucket"] = "S3 bucket cannot be modified."
            if "s3_bucket_mode" in attrs:
                locked_errors["s3_bucket_mode"] = "S3 bucket mode cannot be modified."
            if (
                "bind_node_type" in attrs
                and attrs["bind_node_type"] != instance.bind_node_type
            ):
                locked_errors["bind_node_type"] = (
                    "Repository binding can only be changed through the repair workflow."
                )
            if (
                "bind_node_id" in attrs
                and attrs["bind_node_id"] != instance.bind_node_id
            ):
                locked_errors["bind_node_id"] = (
                    "Repository binding can only be changed through the repair workflow."
                )
            if isinstance(incoming_config, dict):
                if instance.repo_type == Repository.Type.S3:
                    for field in (
                        "endpoint",
                        "endpoint_type",
                        "external_endpoint",
                        "internal_endpoint",
                        "region",
                    ):
                        if field in incoming_config:
                            locked_errors[f"config.{field}"] = (
                                "S3 repository location cannot be modified."
                            )
                    if "prefix" in incoming_config:
                        locked_errors["config.prefix"] = (
                            "S3 object prefix cannot be modified."
                        )
                elif instance.repo_type == Repository.Type.NAS:
                    for field in ("server_address", "share_path"):
                        if field in incoming_config:
                            locked_errors[f"config.{field}"] = (
                                "NAS repository location cannot be modified."
                            )
                elif instance.repo_type == Repository.Type.PROXY_FS:
                    for field in (
                        "proxy_node_base_dir",
                        "proxy_node_dir",
                        "proxy_fs_layout",
                    ):
                        if field in incoming_config:
                            locked_errors[f"config.{field}"] = (
                                "Proxy filesystem repository path cannot be modified."
                            )
            if instance.repo_type == Repository.Type.NAS and "nas_protocol" in attrs:
                locked_errors["nas_protocol"] = "NAS protocol cannot be modified."
            if locked_errors:
                raise serializers.ValidationError(locked_errors)

            if (
                instance.repo_type == Repository.Type.S3
                and set(attrs).issubset({"name", "config"})
                and set(incoming_config).issubset(S3_NON_CONNECTION_CONFIG_FIELDS)
                and not attrs.get("credential_payload")
            ):
                # Keep this as a partial config. update_repository() performs
                # the shallow merge, preserving the validated connection
                # snapshot from repository creation.
                return attrs

        repo_type = attrs.get("repo_type") or getattr(instance, "repo_type", None)
        config = {
            **(getattr(instance, "config", {}) or {}),
            **(attrs.get("config") or {}),
        }
        credential_payload = attrs.get("credential_payload") or {}
        s3_platform = attrs.get("s3_platform", getattr(instance, "s3_platform", None))
        s3_bucket = attrs.get("s3_bucket", getattr(instance, "s3_bucket", None))
        s3_bucket_mode = attrs.get(
            "s3_bucket_mode", getattr(instance, "s3_bucket_mode", None)
        )
        nas_protocol = attrs.get(
            "nas_protocol", getattr(instance, "nas_protocol", None)
        )
        bind_node_type = attrs.get(
            "bind_node_type", getattr(instance, "bind_node_type", None)
        )
        bind_node_id = attrs.get(
            "bind_node_id", getattr(instance, "bind_node_id", None)
        )

        if repo_type not in {choice[0] for choice in Repository.Type.choices}:
            raise serializers.ValidationError(
                {"repo_type": "Unsupported repository type."}
            )

        if repo_type == Repository.Type.S3:
            if instance is None and "s3_bucket_mode" not in attrs:
                raise serializers.ValidationError(
                    {"s3_bucket_mode": "S3 bucket mode is required."}
                )
            s3_platform = str(s3_platform or "").strip().lower()
            if "s3_platform" in attrs:
                attrs["s3_platform"] = s3_platform
            if (
                instance is None
                and s3_bucket_mode == Repository.S3BucketMode.NEW
                and str(s3_bucket or "").strip()
            ):
                bucket_error = s3_bucket_name_error(
                    platform=s3_platform,
                    bucket=s3_bucket,
                )
                if bucket_error:
                    raise AppError(
                        code="STORAGE.S3_BUCKET_NAME_INVALID",
                        status=400,
                        title=bucket_error,
                        field_errors=[
                            FieldError(
                                field="s3_bucket",
                                code="STORAGE.S3_BUCKET_NAME_INVALID",
                                message=bucket_error,
                            )
                        ],
                    )
            self._validate_s3(config, credential_payload, s3_platform, s3_bucket)
        elif repo_type == Repository.Type.NAS:
            self._validate_nas(
                config, credential_payload, nas_protocol, bind_node_type, bind_node_id
            )
        elif repo_type == Repository.Type.PROXY_FS:
            self._validate_proxy_fs(config, bind_node_type, bind_node_id)

        if repo_type != Repository.Type.S3 and "s3_bucket_mode" in attrs:
            raise serializers.ValidationError(
                {
                    "s3_bucket_mode": "S3 bucket mode is only accepted for S3 repositories."
                }
            )

        attrs["config"] = config
        return attrs

    def _validate_s3(self, config, credential_payload, s3_platform, s3_bucket) -> None:
        s3_platform = str(s3_platform or "").strip().lower()
        if not s3_platform:
            raise serializers.ValidationError(
                {"s3_platform": "S3 platform is required."}
            )
        if not str(s3_bucket or "").strip():
            raise serializers.ValidationError({"s3_bucket": "S3 bucket is required."})

        if s3_platform != Repository.S3Platform.CUSTOM:
            provider_record = get_effective_storage_provider(str(s3_platform or ""))
            provider = provider_record.get("config") if provider_record else None
            if not provider or not provider.get("enabled"):
                raise serializers.ValidationError(
                    {
                        "s3_platform": "Managed S3 Provider is not enabled in the current Catalog."
                    }
                )
            region_id = str(config.get("region") or "").strip()
            region = next(
                (
                    item
                    for item in provider.get("regions", [])
                    if item.get("id") == region_id
                ),
                None,
            )
            if region is None:
                raise serializers.ValidationError(
                    {"config.region": "Region is not in the current Provider Catalog."}
                )
            try:
                snapshot = s3_endpoint_snapshot(
                    external_endpoint=region.get("external_endpoint"),
                    internal_endpoint=region.get("internal_endpoint"),
                    endpoint_type=S3_ENDPOINT_EXTERNAL,
                )
            except ValueError as exc:
                raise serializers.ValidationError(
                    {"config.endpoint": str(exc)}
                ) from exc
            submitted_endpoint = normalize_s3_endpoint_host(config.get("endpoint"))
            if submitted_endpoint and submitted_endpoint != snapshot["endpoint"]:
                raise serializers.ValidationError(
                    {
                        "config.endpoint": "Endpoint does not match the current Provider Catalog region."
                    }
                )
            compacted = compact_s3_repository_endpoints(
                config,
                s3_platform=s3_platform,
                external_endpoint=snapshot["external_endpoint"],
                internal_endpoint=snapshot["internal_endpoint"],
            )
            config.clear()
            config.update(compacted)
            config["s3_url_style"] = region.get("s3_url_style") or "auto"
            config["use_tls"] = region["use_tls"]
        else:
            endpoint = normalize_s3_endpoint_host(config.get("endpoint"))
            try:
                compacted = compact_s3_repository_endpoints(
                    config,
                    s3_platform=s3_platform,
                    external_endpoint=endpoint,
                    internal_endpoint=endpoint,
                )
            except ValueError as exc:
                raise serializers.ValidationError(
                    {"config.endpoint": str(exc)}
                ) from exc
            config.clear()
            config.update(compacted)

        instance = self.instance
        if str(credential_payload.get("access_key_id") or "").strip():
            config["access_key_id"] = str(
                credential_payload.get("access_key_id") or ""
            ).strip()
        if instance is not None and instance.repo_type == Repository.Type.S3:
            existing_config = instance.config or {}
            # On update, callers may omit credentials to keep the existing ones.
            if not str(config.get("access_key_id") or "").strip():
                config["access_key_id"] = existing_config.get("access_key_id", "")

        if not str(config.get("access_key_id") or "").strip():
            raise serializers.ValidationError(
                {"config.access_key_id": "Access key ID is required."}
            )
        has_secret = bool(
            str(config.get("secret_access_key") or "").strip()
            or str(credential_payload.get("secret_access_key") or "").strip()
        )
        if instance is not None and getattr(instance, "credential_id", None):
            has_secret = True
        if (
            instance is not None
            and str((instance.config or {}).get("secret_access_key") or "").strip()
        ):
            has_secret = True
        if not has_secret:
            raise serializers.ValidationError(
                {"config.secret_access_key": "Secret access key is required."}
            )

        config["prefix"] = normalize_s3_object_prefix(config.get("prefix"))
        try:
            config["s3_url_style"] = normalize_s3_url_style(
                config.get("s3_url_style"), platform=s3_platform
            )
        except ValueError as exc:
            raise serializers.ValidationError(
                {"config.s3_url_style": str(exc)}
            ) from exc

    def _validate_nas(
        self,
        config,
        credential_payload,
        nas_protocol,
        bind_node_type,
        bind_node_id,
    ) -> None:
        instance = self.instance
        if nas_protocol not in {choice[0] for choice in Repository.NasProtocol.choices}:
            raise serializers.ValidationError(
                {"nas_protocol": "NAS protocol is required."}
            )
        if not str(config.get("server_address") or "").strip():
            raise serializers.ValidationError(
                {"config.server_address": "Server address is required."}
            )
        if not str(config.get("share_path") or "").strip():
            raise serializers.ValidationError(
                {"config.share_path": "Share path is required."}
            )
        config["share_path"] = normalize_nas_share_path(config.get("share_path"))
        if bool(bind_node_type) != bool(bind_node_id):
            raise serializers.ValidationError(
                {"bind_node_id": "Bind node type and ID must be set together."}
            )
        if bind_node_type and bind_node_type != Repository.BindNodeType.PROXY:
            raise serializers.ValidationError(
                {"bind_node_type": "Only proxy bind nodes are supported."}
            )
        if bind_node_id:
            self._validate_proxy_node_target(bind_node_id, instance=instance)
        # Already-bound NAS repositories cannot unbind the Proxy.
        if (
            instance is not None
            and instance.bind_node_type == Repository.BindNodeType.PROXY
            and instance.bind_node_id
            and not bind_node_id
        ):
            raise serializers.ValidationError(
                {"bind_node_id": "Cannot unbind proxy. Replace the proxy instead."}
            )

        if nas_protocol == Repository.NasProtocol.SMB:
            if mount_options_include_read_only(config.get("mount_options")):
                raise serializers.ValidationError(
                    {
                        "config.mount_options": (
                            "SMB backup repositories cannot use the read-only (ro) mount option."
                        )
                    }
                )
            if str(credential_payload.get("smb_username") or "").strip():
                config["smb_username"] = str(
                    credential_payload.get("smb_username") or ""
                ).strip()
            if str(credential_payload.get("smb_domain") or "").strip():
                config["smb_domain"] = str(
                    credential_payload.get("smb_domain") or ""
                ).strip()
            if not str(config.get("smb_username") or "").strip():
                raise serializers.ValidationError(
                    {"config.smb_username": "SMB username is required."}
                )
            has_password = bool(
                str(config.get("smb_password") or "").strip()
                or str(credential_payload.get("smb_password") or "").strip()
            )
            if instance is not None and getattr(instance, "credential_id", None):
                has_password = True
            if (
                instance is not None
                and str((instance.config or {}).get("smb_password") or "").strip()
            ):
                has_password = True
            if not has_password:
                raise serializers.ValidationError(
                    {"config.smb_password": "SMB password is required."}
                )
        else:
            for key in ("smb_username", "smb_password", "smb_domain"):
                if key in config or key in credential_payload:
                    raise serializers.ValidationError(
                        {f"config.{key}": "SMB fields are not accepted for NFS."}
                    )

    def _validate_proxy_fs(self, config, bind_node_type, bind_node_id) -> None:
        instance = self.instance
        # Standalone-disk repositories must always stay bound to a Proxy.
        # Existing rows can replace the Proxy, but cannot unbind it.
        if not bind_node_id and instance is not None and instance.bind_node_id:
            raise serializers.ValidationError(
                {"bind_node_id": "Cannot unbind proxy. Replace the proxy instead."}
            )
        if not bind_node_id:
            raise serializers.ValidationError(
                {"bind_node_id": "Proxy filesystem must bind a proxy node."}
            )
        if bind_node_type and bind_node_type != Repository.BindNodeType.PROXY:
            raise serializers.ValidationError(
                {"bind_node_type": "Proxy filesystem must bind a proxy node."}
            )
        self._validate_proxy_node_target(bind_node_id, instance=instance)
        base_dir = str(
            config.get("proxy_node_base_dir") or config.get("proxy_node_dir") or ""
        ).strip()
        if not base_dir:
            raise serializers.ValidationError(
                {"config.proxy_node_base_dir": "Proxy node base directory is required."}
            )
        if self.instance is None:
            config["proxy_node_base_dir"] = base_dir

    def _validate_proxy_node_target(self, bind_node_id, *, instance) -> None:
        organization_id = self.context.get("organization_id")
        if organization_id is None:
            return
        node = Node.objects.filter(
            id=bind_node_id,
            organization_id=organization_id,
            role=NodeRole.PROXY,
            is_deleted=False,
        ).first()
        if node is None:
            raise serializers.ValidationError(
                {"bind_node_id": "Bound proxy node not found in this organization."}
            )

    def create(self, validated_data):
        organization_id = self.context["organization_id"]
        request = self.context.get("request")
        requested_by = getattr(request, "user", None) if request is not None else None
        return create_repository(
            organization_id=organization_id,
            name=validated_data["name"],
            repo_type=validated_data["repo_type"],
            config=validated_data.get("config") or {},
            s3_platform=validated_data.get("s3_platform"),
            s3_bucket=validated_data.get("s3_bucket"),
            s3_bucket_mode=validated_data.get("s3_bucket_mode"),
            nas_protocol=validated_data.get("nas_protocol"),
            bind_node_type=validated_data.get("bind_node_type"),
            bind_node_id=validated_data.get("bind_node_id"),
            credential_payload=validated_data.get("credential_payload") or {},
            requested_by=requested_by,
        )

    def update(self, instance, validated_data):
        request = self.context.get("request")
        requested_by = getattr(request, "user", None) if request is not None else None
        credential_payload = validated_data.get("credential_payload")
        incoming_config = validated_data.get("config")
        if credential_payload is None and isinstance(incoming_config, dict):
            if any(
                key in incoming_config
                for key in (
                    "access_key_id",
                    "secret_access_key",
                    "kopia_password",
                    "s3_url_style",
                    "use_tls",
                    "smb_password",
                )
            ):
                credential_payload = {}
        return update_repository(
            repository=instance,
            name=validated_data.get("name"),
            config=validated_data.get("config"),
            s3_platform=validated_data.get("s3_platform"),
            s3_bucket=validated_data.get("s3_bucket"),
            nas_protocol=validated_data.get("nas_protocol"),
            bind_node_type=validated_data.get("bind_node_type"),
            bind_node_id=validated_data.get("bind_node_id"),
            credential_payload=credential_payload,
            requested_by=requested_by,
        )


class RepositoryCleanupSerializer(serializers.Serializer):
    force = serializers.BooleanField(required=False, default=False)
    retain_unverified_data = serializers.BooleanField(required=False, default=False)
    confirmation = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=False
    )

    def validate(self, attrs):
        if attrs["retain_unverified_data"] and (
            attrs["force"] or attrs["confirmation"] != "DELETE"
        ):
            raise serializers.ValidationError(
                {"confirmation": 'Type "DELETE" exactly to confirm retaining unverified data.'}
            )
        if attrs["force"] and attrs["confirmation"] != "FORCE DELETE":
            raise serializers.ValidationError(
                {"confirmation": 'Type "FORCE DELETE" exactly to confirm.'}
            )
        return attrs


class RepositoryCleanupPreflightSerializer(serializers.Serializer):
    force = serializers.BooleanField(required=False, default=False)
    retain_unverified_data = serializers.BooleanField(required=False, default=False)


class RepositoryResidualReleaseSerializer(serializers.Serializer):
    confirmation = serializers.CharField(required=True, allow_blank=False)

    def validate_confirmation(self, value):
        if value != "RELEASE LOCATION":
            raise serializers.ValidationError(
                'Type "RELEASE LOCATION" exactly to confirm.'
            )
        return value


class NASRepositoryRepairSerializer(serializers.Serializer):
    """Validates the payload for ``PATCH /repositories/{id}/repair/``.

    The endpoint is intentionally narrower than the full write serializer:
    we only accept fields the repair UI can actually change, and we do not
    let callers mutate structural fields (type, host, share_path, ...).
    """

    name = serializers.CharField(
        required=False, allow_blank=False, max_length=200, trim_whitespace=True
    )
    bind_node_id = serializers.IntegerField(required=False, allow_null=True)
    cleanup_failed_provisioning_targets = serializers.BooleanField(
        required=False, default=False
    )
    cleanup_confirmation = serializers.CharField(
        required=False, allow_blank=True, default=""
    )

    # NAS mutable config fields. The "config" wrapper is reused so the
    # frontend keeps a single payload shape with create/update.
    config = serializers.DictField(required=False)

    def validate_config(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("config must be an object.")
        unsupported = sorted(set(value) - NAS_REPAIR_MUTABLE_CONFIG_FIELDS)
        if unsupported:
            raise serializers.ValidationError(
                "These NAS repository fields cannot be modified: %s"
                % ", ".join(unsupported)
            )
        if "quota_unit" in value and value["quota_unit"] not in {"GB", "TB", "PB"}:
            raise serializers.ValidationError(
                {"quota_unit": "Storage limit unit must be GB, TB, or PB."}
            )
        if "proxy_repository_server_host" in value:
            value = dict(value)
            try:
                value["proxy_repository_server_host"] = (
                    normalize_repository_server_host(
                        value.get("proxy_repository_server_host")
                    )
                )
            except ValueError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return value

    def validate(self, attrs):
        instance = self.context.get("repository")
        if instance is None or instance.repo_type != Repository.Type.NAS:
            raise serializers.ValidationError(
                {"detail": "Repair is only supported for NAS repositories."}
            )
        config = attrs.get("config") or {}
        protocol = instance.nas_protocol
        if protocol == Repository.NasProtocol.NFS:
            for key in ("smb_username", "smb_password", "smb_domain"):
                if key in config:
                    raise serializers.ValidationError(
                        {"config.%s" % key: "SMB fields are not accepted for NFS."}
                    )
        if attrs.get("cleanup_failed_provisioning_targets"):
            if attrs.get("cleanup_confirmation") != NAS_BIND_RECOVERY_CONFIRMATION:
                raise serializers.ValidationError(
                    {
                        "cleanup_confirmation": (
                            f'Type "{NAS_BIND_RECOVERY_CONFIRMATION}" exactly to confirm.'
                        )
                    }
                )
            if not attrs.get("bind_node_id"):
                raise serializers.ValidationError(
                    {"bind_node_id": "Select a Proxy before cleanup and binding."}
                )
        return attrs


class NASRepositoryBindingPreflightSerializer(serializers.Serializer):
    bind_node_id = serializers.IntegerField(required=True, min_value=1)
