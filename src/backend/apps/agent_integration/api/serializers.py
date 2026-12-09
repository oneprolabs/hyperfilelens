import re
from urllib.parse import urlencode

from django.utils import timezone
from rest_framework import serializers

from apps.agent_integration.models import IntegrationApiKey
from apps.agent_integration.services.keys import USER_PERMISSION_SCOPE
from apps.audit.api.serializers.log import AuditLogHTTPStatusSerializer
from apps.audit.models import AuditLog
from apps.task.models import Task


class KeyAuditFilterSerializer(serializers.Serializer):
    # This is a lifecycle view, not a request access log. New read events stay excluded.
    actions = tuple(f"agent_integration.{name}" for name in (
        "key_created", "key_revealed", "enrollment_issued", "enrollment_redeemed",
        "key_disabled", "key_enabled", "key_deleted", "key_revoked",
    ))
    action = serializers.ChoiceField(choices=actions, required=False)
    result = serializers.ChoiceField(choices=("success", "failure"), required=False)
    request_id = serializers.CharField(max_length=100, required=False)
    time_range = serializers.ChoiceField(choices=("1h", "24h", "7d", "30d"), required=False)
    start_date = serializers.DateTimeField(required=False)
    end_date = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        start, end = attrs.get("start_date"), attrs.get("end_date")
        if (start is None) != (end is None):
            raise serializers.ValidationError("Both start and end times are required.")
        if start is not None:
            if "time_range" in attrs:
                raise serializers.ValidationError("Use either a preset or a custom time range.")
            if start > end:
                raise serializers.ValidationError("The start time must not be after the end time.")
            attrs["start_date"] = start.isoformat()
            attrs["end_date"] = end.isoformat()
        return attrs


class KeyAuditDetailSerializer(AuditLogHTTPStatusSerializer):
    class Meta:
        model = AuditLog
        fields = (
            "id", "created_at", "action", "result", "request_id",
            "request_method", "request_path", "http_status", "error_code",
        )
        read_only_fields = fields


class KeyExpiryDateTimeField(serializers.DateTimeField):
    def enforce_timezone(self, value):
        if timezone.is_naive(value):
            raise serializers.ValidationError("Specify a time zone for the expiration time.", code="timezone_required")
        return super().enforce_timezone(value)


class KeyCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    lifetime_months = serializers.ChoiceField(choices=[0, 1, 3, 6, 12, 36], required=False)
    expires_at = KeyExpiryDateTimeField(input_formats=["iso-8601"], required=False)

    def validate(self, attrs):
        if "expires_at" in attrs and "lifetime_months" in attrs:
            raise serializers.ValidationError({"expires_at": "Choose either a preset lifetime or a custom expiration time."})
        return attrs

    def validate_name(self, name):
        if re.search(r"(?:hfl_api_)?[0-9a-f]{64}", name, flags=re.IGNORECASE):
            raise serializers.ValidationError("Do not put credentials in a key name.")
        return name


class KeyRevealSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=4096)


class EnrollmentRedeemSerializer(serializers.Serializer):
    key_id = serializers.UUIDField()
    connection_code = serializers.RegexField(r"\Ahfl_connect_[0-9a-f]{64}\Z", max_length=76, trim_whitespace=False)


class KeyOperationSerializer(serializers.Serializer):
    operation = serializers.ChoiceField(choices=["enable", "disable"])


class KeyMetadataSerializer(serializers.ModelSerializer):
    organization = serializers.CharField(source="organization.key")
    status = serializers.SerializerMethodField()
    scope = serializers.SerializerMethodField()

    class Meta:
        model = IntegrationApiKey
        fields = ("id", "name", "organization", "scope", "status", "created_at", "expires_at")

    def get_status(self, key):
        if key.revoked_at is not None:
            return "deleted"
        if key.expires_at is not None and key.expires_at <= timezone.now():
            return "expired"
        return "disabled" if key.disabled_at is not None else "active"

    def get_scope(self, key):
        return USER_PERMISSION_SCOPE


class TaskPageSerializer(serializers.Serializer):
    page = serializers.IntegerField(min_value=1, max_value=1000, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=50, default=20)


class BackupTaskSummarySerializer(serializers.ModelSerializer):
    detail_path = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = ("task_uuid", "status", "created_at", "started_at", "finished_at", "detail_path")

    def get_detail_path(self, task):
        return f"/ops/tasks?{urlencode({'taskUuid': task.task_uuid})}"
