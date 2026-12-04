from rest_framework import serializers

from apps.alert.constants import (
    HEALTH_CHECK_TYPES,
    HEALTH_RESOURCE_TYPES,
    METRICS_BY_RESOURCE_TYPE,
    PLATFORM_HEALTH_CHECK_TYPES,
    AlertType,
    PolicyScope,
    ResourceType,
)
from apps.alert.models import AlertPolicy
from apps.alert.services.access import tenant_alert_resource_types
from apps.alert.selectors.interface import notification_channels_for_policy
from apps.alert.services.internal.metadata_resources import selected_resource_options, _scoped
from apps.alert.services.internal.recovery import supports_numeric_recovery

_DEFAULT_EVALUATION_INTERVAL_SECONDS = 60


class AlertPolicySerializer(serializers.ModelSerializer):
    notification_channels = serializers.SerializerMethodField(read_only=True)
    monitoring_resources = serializers.SerializerMethodField(read_only=True)
    is_default = serializers.SerializerMethodField(read_only=True)
    default_modified = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = AlertPolicy
        fields = [
            "id",
            "organization",
            "name",
            "description",
            "type",
            "severity",
            "enabled",
            "resource_type",
            "scope",
            "resource_ids",
            "trigger_rule",
            "recovery_rule",
            "notification_channel_ids",
            "notification_channels",
            "monitoring_resources",
            "default_key",
            "is_default",
            "default_modified",
            "last_evaluated_at",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "organization",
            "created_by",
            "created_at",
            "updated_at",
            "notification_channels",
            "monitoring_resources",
            "default_key",
            "is_default",
            "default_modified",
            "last_evaluated_at",
        ]

    def validate(self, attrs):
        instance = self.instance
        data = {}
        if instance:
            for field in self.Meta.fields:
                if field in ("notification_channels",):
                    continue
                if hasattr(instance, field):
                    data[field] = getattr(instance, field)
        data.update(attrs)

        alert_type = data.get("type")
        scope = data.get("scope", PolicyScope.SELECTED)
        resource_ids = data.get("resource_ids") or []
        resource_type = data.get("resource_type")
        trigger_rule = data.get("trigger_rule") or {}

        try:
            duration_seconds = int(trigger_rule.get("duration_seconds") or 0)
        except (TypeError, ValueError):
            duration_seconds = -1
        if duration_seconds < 0:
            raise serializers.ValidationError(
                {"trigger_rule": "Duration must be zero or greater."}
            )

        recovery_rule = data.get("recovery_rule") or {}
        if instance is None and alert_type == AlertType.TASK and "enabled" not in recovery_rule:
            # New rules use manual resolution. Preserve explicitly supplied
            # legacy settings and never rewrite existing policies on read/edit.
            recovery_rule = {**recovery_rule, "enabled": False}
            attrs["recovery_rule"] = recovery_rule
        previous_recovery = (instance.recovery_rule or {}) if instance else {}
        previous_trigger = (instance.trigger_rule or {}) if instance else {}
        recovery_changed = (
            instance is None
            or alert_type != instance.type
            or supports_numeric_recovery(alert_type, trigger_rule)
            != supports_numeric_recovery(instance.type, previous_trigger)
            or any(
                recovery_rule.get(key) != previous_recovery.get(key)
                for key in ("enabled", "operator", "threshold", "duration_seconds")
            )
            or (
                "threshold" not in recovery_rule
                and trigger_rule.get("threshold") != previous_trigger.get("threshold")
            )
        )
        if (
            recovery_changed
            and supports_numeric_recovery(alert_type, trigger_rule)
            and recovery_rule
            and recovery_rule.get("enabled") is not False
        ):
            recovery_operator = recovery_rule.get("operator")
            if recovery_operator and recovery_operator not in {
                ">",
                ">=",
                "<",
                "<=",
                "==",
                "!=",
            }:
                raise serializers.ValidationError(
                    {"recovery_rule": "Recovery operator is not supported."}
                )
            try:
                recovery_duration = int(recovery_rule.get("duration_seconds") or 0)
                float(recovery_rule.get("threshold", trigger_rule.get("threshold", 0)))
            except (TypeError, ValueError):
                raise serializers.ValidationError(
                    {"recovery_rule": "Recovery threshold and duration must be numeric."}
                )
            if recovery_duration < 0:
                raise serializers.ValidationError(
                    {"recovery_rule": "Recovery duration must be zero or greater."}
                )

        if alert_type == AlertType.METRIC:
            # Legacy policies predate this field. Normalize the default on write
            # so old and new evaluators share the same cadence.
            if trigger_rule.get("evaluation_interval_seconds") in (None, ""):
                trigger_rule = {
                    **trigger_rule,
                    "evaluation_interval_seconds": _DEFAULT_EVALUATION_INTERVAL_SECONDS,
                }
                data["trigger_rule"] = trigger_rule
                attrs["trigger_rule"] = trigger_rule
            try:
                evaluation_interval = int(
                    trigger_rule.get("evaluation_interval_seconds")
                    or _DEFAULT_EVALUATION_INTERVAL_SECONDS
                )
            except (TypeError, ValueError):
                evaluation_interval = 0
            if evaluation_interval < _DEFAULT_EVALUATION_INTERVAL_SECONDS:
                raise serializers.ValidationError(
                    {"trigger_rule": "Evaluation interval must be at least 60 seconds."}
                )

        if not resource_type:
            raise serializers.ValidationError({"resource_type": "This field is required."})

        if alert_type == AlertType.METRIC and not METRICS_BY_RESOURCE_TYPE.get(resource_type):
            raise serializers.ValidationError({
                "resource_type": (
                    "This resource type does not support metric alerts. "
                    "Choose a resource type with collected metrics, such as Control Plane."
                )
            })

        if alert_type == AlertType.METRIC:
            allowed_metrics = METRICS_BY_RESOURCE_TYPE.get(resource_type, [])
            metric_key = trigger_rule.get("metric_key")
            if metric_key and metric_key not in allowed_metrics:
                raise serializers.ValidationError(
                    {
                        "trigger_rule": (
                            f"Metric '{metric_key}' is not available for "
                            f"resource type '{resource_type}'."
                        )
                    }
                )

        if scope == PolicyScope.SELECTED and resource_ids and resource_type in {
            ResourceType.AGENT_PROXY,
            ResourceType.SYNC_PROXY,
            ResourceType.GATEWAY,
        }:
            from apps.node.models import Node
            from apps.node.models.base import NodeRole

            role_by_resource_type = {
                ResourceType.AGENT_PROXY: NodeRole.AGENT,
                ResourceType.SYNC_PROXY: NodeRole.PROXY,
                ResourceType.GATEWAY: NodeRole.GATEWAY,
            }
            node_ids = []
            for raw_id in resource_ids:
                try:
                    node_ids.append(int(raw_id))
                except (TypeError, ValueError):
                    raise serializers.ValidationError(
                        {"resource_ids": "Selected resources must be valid node IDs."}
                    )
            from common.resource_scope import ResourceScope

            org = self.context.get("organization") or getattr(
                instance, "organization", None
            )
            owner_scope = None
            if instance is not None:
                owner_scope = instance.owner_scope
            elif self.context.get("owner_scope"):
                owner_scope = self.context.get("owner_scope")
            elif org is not None:
                owner_scope = ResourceScope.ORGANIZATION

            node_qs = Node.objects.filter(
                id__in=node_ids,
                role=role_by_resource_type[resource_type],
            )
            # Platform-owned policies target platform-scoped nodes (org is None).
            if owner_scope == ResourceScope.PLATFORM or org is None:
                node_qs = node_qs.filter(
                    scope=ResourceScope.PLATFORM,
                    organization__isnull=True,
                )
            else:
                node_qs = node_qs.filter(organization=org)
            found = set(node_qs.values_list("id", flat=True))
            if set(node_ids) != found:
                raise serializers.ValidationError(
                    {
                        "resource_ids": (
                            "Selected resources do not match the resource type "
                            "or organization."
                        )
                    }
                )

        if (
            scope == PolicyScope.SELECTED
            and alert_type != AlertType.EVENT
            and resource_type != "system"
            and not resource_ids
        ):
            raise serializers.ValidationError(
                {"resource_ids": "Required when scope is selected."}
            )

        required_by_type = {
            AlertType.METRIC: [
                "metric_key",
                "operator",
                "threshold",
                "duration_seconds",
            ],
            AlertType.HEALTH: ["check_type", "duration_seconds"],
            AlertType.TASK: ["task_type", "event_type"],
            AlertType.EVENT: ["event_category", "event_types"],
        }
        required = list(required_by_type.get(alert_type, []))
        if alert_type == AlertType.HEALTH:
            from common.resource_scope import ResourceScope

            legacy_rule = trigger_rule.get("_hfl_legacy_trigger_rule")
            legacy_system_health = bool(
                instance is not None
                and resource_type == ResourceType.SYSTEM
                and trigger_rule.get("_hfl_legacy_alert_type") == "system"
                and isinstance(legacy_rule, dict)
                and trigger_rule.get("check_type") == legacy_rule.get("check_type")
            )
            if resource_type not in HEALTH_RESOURCE_TYPES and not legacy_system_health:
                raise serializers.ValidationError(
                    {
                        "resource_type": (
                            "Health alerts require a Source Host, Proxy Host, "
                            "or Data Gateway target."
                        )
                    }
                )
            owner_scope = (
                instance.owner_scope
                if instance is not None
                else self.context.get("owner_scope")
            )
            if owner_scope is None and self.context.get("organization") is not None:
                owner_scope = ResourceScope.ORGANIZATION
            allowed_checks = (
                PLATFORM_HEALTH_CHECK_TYPES
                if owner_scope == ResourceScope.PLATFORM
                else HEALTH_CHECK_TYPES
            )
            check_type = str(trigger_rule.get("check_type") or "heartbeat")
            if check_type not in allowed_checks and not legacy_system_health:
                raise serializers.ValidationError(
                    {
                        "trigger_rule": (
                            f"Health check '{check_type}' is not available "
                            f"for {owner_scope or 'organization'} alert rules."
                        )
                    }
                )
        if (
            alert_type == AlertType.HEALTH
            and str(trigger_rule.get("check_type") or "heartbeat") == "heartbeat"
        ):
            required.append("timeout_seconds")
        missing = [
            key
            for key in required
            if trigger_rule.get(key) in (None, "", [])
        ]
        if missing:
            raise serializers.ValidationError(
                {"trigger_rule": f"Missing required fields: {', '.join(missing)}"}
            )

        org = self.context.get("organization")
        if org is None and instance is not None:
            org = instance.organization
        owner_scope = None
        if instance is not None:
            owner_scope = instance.owner_scope
        elif self.context.get("owner_scope"):
            owner_scope = self.context.get("owner_scope")
        elif org is not None:
            from common.resource_scope import ResourceScope

            owner_scope = ResourceScope.ORGANIZATION
        channel_ids = data.get("notification_channel_ids") or []
        if channel_ids and (org is not None or owner_scope):
            from common.resource_scope import ResourceScope
            from apps.notification.models import NotificationChannel

            int_ids = []
            for raw in channel_ids:
                try:
                    int_ids.append(int(raw))
                except (TypeError, ValueError):
                    raise serializers.ValidationError(
                        {"notification_channel_ids": f"Invalid channel id: {raw}"}
                    )
            channel_qs = NotificationChannel.objects.filter(id__in=int_ids, is_active=True)
            if owner_scope == ResourceScope.PLATFORM:
                channel_qs = channel_qs.filter(
                    owner_scope=ResourceScope.PLATFORM,
                    organization__isnull=True,
                )
            elif org is not None:
                channel_qs = channel_qs.filter(
                    owner_scope=ResourceScope.ORGANIZATION,
                    organization=org,
                )
            channel_qs = _scoped(self.context.get("request") if org is not None else None, channel_qs, "notification_channel")
            found = set(channel_qs.values_list("id", flat=True))
            missing_ids = [cid for cid in int_ids if cid not in found]
            if missing_ids:
                raise serializers.ValidationError(
                    {
                        "notification_channel_ids": (
                            f"Unknown or inactive channels: {missing_ids}"
                        )
                    }
                )
        request = self.context.get("request")
        org = self.context.get("organization") or getattr(instance, "organization", None)
        if request is not None and org is not None:
            from apps.iam.query_authorization import request_authorization
            authority = request_authorization(request, fresh=True)
            if authority is not None:
                if resource_type not in tenant_alert_resource_types(request, alert_type):
                    raise serializers.ValidationError({
                        "resource_type": "Select a resource type within your assigned scope.",
                    })
                if scope == PolicyScope.SELECTED and resource_ids:
                    choices = selected_resource_options(
                        organization_id=org.pk, resource_type=resource_type,
                        resource_ids=resource_ids, request=request, alert_type=alert_type,
                    )
                    if len(choices) != len(resource_ids) or any(row.get("available") is False for row in choices):
                        raise serializers.ValidationError({"resource_ids": "Select resources within your assigned scope."})
                # Never accept this identity from API input. Workers recheck
                # this writer as well as the rule's canonical resource Owner.
                if instance is None or any(field in attrs for field in (
                    "type", "resource_type", "scope", "resource_ids",
                    "trigger_rule", "recovery_rule", "notification_channel_ids",
                )):
                    attrs["execution_author_id"] = request.user.pk
        return attrs

    def create(self, validated_data):
        from common.resource_scope import ResourceScope

        request = self.context.get("request")
        org = self.context.get("organization")
        owner_scope = self.context.get("owner_scope")
        if owner_scope == ResourceScope.PLATFORM:
            validated_data["organization"] = None
            validated_data["owner_scope"] = ResourceScope.PLATFORM
        elif org is not None:
            validated_data["organization"] = org
            validated_data["owner_scope"] = ResourceScope.ORGANIZATION
        if request and request.user.is_authenticated:
            validated_data["created_by"] = request.user.id
        return super().create(validated_data)

    def get_notification_channels(self, obj):
        org = obj.organization
        if org is not None and self.context.get("request") is not None:
            from apps.notification.models import NotificationChannel
            rows = _scoped(self.context["request"], NotificationChannel.objects.filter(
                organization=org, pk__in=obj.notification_channel_ids or [],
            ), "notification_channel")
            return [{"id": ch.pk, "name": ch.name, "type": ch.channel_type, "enabled": ch.is_active} for ch in rows]
        return notification_channels_for_policy(obj, org)

    def get_monitoring_resources(self, obj):
        if obj.scope != PolicyScope.SELECTED and obj.resource_type != ResourceType.SYSTEM:
            return []
        return selected_resource_options(
            organization_id=obj.organization_id,
            resource_type=obj.resource_type,
            resource_ids=obj.resource_ids or [],
            owner_scope=obj.owner_scope,
            request=self.context.get("request") if obj.organization_id is not None else None,
            alert_type=obj.type,
        )

    def get_is_default(self, obj: AlertPolicy) -> bool:
        return bool(obj.default_key)

    def get_default_modified(self, obj: AlertPolicy) -> bool:
        if not obj.default_key:
            return False
        from apps.alert.services.defaults import default_catalog

        definition = next(
            (
                item
                for item in default_catalog(owner_scope=obj.owner_scope)
                if item["default_key"] == obj.default_key
            ),
            None,
        )
        if definition is None:
            return False
        # Enabled/disabled is presented separately in the list.  Keep this
        # flag focused on edits to the default rule definition itself.
        return any(
            getattr(obj, field) != definition[field]
            for field in (
                "name",
                "description",
                "type",
                "severity",
                "resource_type",
                "scope",
                "resource_ids",
                "trigger_rule",
                "recovery_rule",
            )
        )


class BulkPolicyStateSerializer(serializers.Serializer):
    """Request payload for bulk enable/disable of alert policies."""

    ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=500,
    )
    enabled = serializers.BooleanField()


class BulkPolicyDeleteSerializer(serializers.Serializer):
    """Request payload for bulk delete of alert policies."""

    ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=500,
    )
