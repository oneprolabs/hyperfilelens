"""Integration-only API for read-only backup operations reports."""

import re
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.agent_integration.api.views import IntegrationReadView
from apps.agent_integration.services import reports
from apps.iam.permissions_org import IsOrgReader
from apps.iam.resource_api import GovernedResourcePermission
from common.extension_spi import get_authz_provider

OFFSET_DATETIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})")


class OffsetDateTimeField(serializers.DateTimeField):
    def to_internal_value(self, value):
        if not isinstance(value, str) or not OFFSET_DATETIME.fullmatch(value):
            raise ValidationError("Use an RFC 3339 timestamp with an explicit UTC offset.")
        return super().to_internal_value(value)


class ReportWindowSerializer(serializers.Serializer):
    start = OffsetDateTimeField()
    end = OffsetDateTimeField()

    def validate(self, attrs):
        length = attrs["end"] - attrs["start"]
        if not timedelta(0) < length <= timedelta(days=31):
            raise ValidationError("The report window must be positive and at most 31 days.")
        return attrs


class OperationsReportSerializer(ReportWindowSerializer):
    overdue_minutes = serializers.IntegerField(min_value=1, max_value=10080, default=120)


class ProtectionReportSerializer(serializers.Serializer):
    max_snapshot_age_hours = serializers.IntegerField(min_value=1, max_value=744, default=24)


class BackupOperationsReportView(IntegrationReadView):
    permission_classes = [IsAuthenticated, IsOrgReader]
    governance_read_action = "operations.tasks.view"
    governance_resource_type = "backup_config"
    audit_action = "backup_operations_report_read"
    audit_endpoint = "/api/v1/agent-integration/reports/backup-operations/"

    def get(self, request):
        query = OperationsReportSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(reports.backup_operations(request, now=timezone.now(), **query.validated_data))


class BackupFailuresReportView(BackupOperationsReportView):
    audit_action = "backup_failures_report_read"
    audit_endpoint = "/api/v1/agent-integration/reports/backup-failures/"

    def get(self, request):
        query = ReportWindowSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(reports.backup_failures(request, now=timezone.now(), **query.validated_data))


class ProtectionGapsReportView(IntegrationReadView):
    permission_classes = [IsAuthenticated, IsOrgReader]
    governance_resource_type = "backup_config"
    audit_action = "protection_gaps_report_read"
    audit_endpoint = "/api/v1/agent-integration/reports/protection-gaps/"

    def _resource_action(self):
        return "resource.view"

    def get_permissions(self):
        # Match the protection configuration list's organization/resource gate.
        provider = get_authz_provider()
        if callable(getattr(provider, "has_resource_action", None)):
            return [IsAuthenticated(), GovernedResourcePermission()]
        return super().get_permissions()

    def get(self, request):
        provider = get_authz_provider()
        if provider is not None and not callable(getattr(provider, "visible_resource_refs", None)):
            raise PermissionDenied("Protection resource visibility could not be verified.")
        query = ProtectionReportSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(reports.protection_gaps(request, now=timezone.now(), **query.validated_data))
