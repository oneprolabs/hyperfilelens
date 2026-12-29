from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.audit.services.interface import write_audit_log
from apps.iam.permissions_org import IsOrgReader, IsOrgWriter
from apps.iam.activity_access import filter_activity_queryset
from apps.iam.organization_policy import resolve_organization_policy
from apps.notification.channel_push import push_to_org

from apps.alert.api.pagination import AlertPagination
from apps.alert.api.serializers import (
    AlertRecordActionSerializer,
    AlertRecordSerializer,
)
from apps.alert.api.views._org import require_org
from apps.alert.constants import AlertStatus
from apps.alert.selectors.interface import filter_records, records_for_org
from apps.alert.selectors.overview import alert_page_with_stats
from apps.alert.selectors.stats import record_statistics
from apps.alert.services.internal.lifecycle import resolve_alert
from common.drf.search import parse_search_aliases


class AlertRecordViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AlertRecordSerializer
    permission_classes = [IsAuthenticated, IsOrgReader]
    pagination_class = AlertPagination

    def get_permissions(self):
        if self.action in ("acknowledge", "resolve"):
            return [IsAuthenticated(), IsOrgWriter()]
        return super().get_permissions()

    def get_queryset(self):
        return self._record_queryset(
            require_org(self.request), status=self.request.query_params.get("status", ""),
        )

    def _record_queryset(self, org, *, status: str):
        qs = records_for_org(organization_id=org.id)
        params = self.request.query_params
        queryset = filter_records(
            qs,
            status=status,
            alert_type=params.get("type", ""),
            severity=params.get("severity", ""),
            resource_type=params.get("resource_type", ""),
            resource_id=params.get("resource_id", ""),
            search=params.get("search", ""),
            search_aliases=parse_search_aliases(params),
            include_state_fields=params.get("search_context") == "global",
        )
        action_key = (
            self.action if self.action in ("acknowledge", "resolve") else "view"
        )
        return filter_activity_queryset(
            self.request, queryset, action=f"operations.alerts.{action_key}"
        )

    def list(self, request, *args, **kwargs):
        if request.query_params.get("include_stats") != "true":
            return super().list(request, *args, **kwargs)
        org = require_org(request)
        if resolve_organization_policy(org.id, request=request).mode != "personal":
            return super().list(request, *args, **kwargs)
        # Ordinary numeric pages can share the SQL snapshot. Keep the legacy
        # paginator path for special inputs such as page=last.
        try:
            page_number = int(request.query_params.get("page") or "1")
        except ValueError:
            return super().list(request, *args, **kwargs)
        page_size = self.paginator.get_page_size(request)
        if not page_size or page_size < 1 or page_number < 1 or (page_number - 1) * page_size > 2**63 - 1:
            return super().list(request, *args, **kwargs)

        visible = self.filter_queryset(self._record_queryset(org, status=""))
        rows, count, stats = alert_page_with_stats(
            visible, status=request.query_params.get("status", ""),
            page=page_number, page_size=page_size,
        )
        # Preserve DRF pagination links, empty first pages and out-of-range 404s
        # without running another count or ever materializing the range.
        self.paginate_queryset(range(count))
        response = self.get_paginated_response(self.get_serializer(rows, many=True).data)
        response.data["stats"] = stats
        return response

    @action(detail=True, methods=["post"])
    def acknowledge(self, request, pk=None):
        alert = self.get_object()
        serializer = AlertRecordActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        alert.status = AlertStatus.ACKNOWLEDGED
        alert.acknowledged_at = timezone.now()
        if request.user.is_authenticated:
            alert.acknowledged_by = request.user.id
        metadata = dict(alert.metadata or {})
        note = serializer.validated_data.get("note")
        if note:
            metadata["acknowledge_note"] = note
        alert.metadata = metadata
        alert.save(
            update_fields=[
                "status",
                "acknowledged_at",
                "acknowledged_by",
                "metadata",
                "updated_at",
            ]
        )
        write_audit_log(
            organization=alert.organization,
            user=request.user,
            action="alert.record.acknowledge",
            target_type="alert_record",
            target_id=str(alert.id),
            ip_address=request.META.get("REMOTE_ADDR"),
            user_agent=str(request.META.get("HTTP_USER_AGENT", "") or ""),
            metadata={"status": alert.status},
        )
        push_to_org(
            alert.organization.key,
            {"type": "alert.update", "alert_id": str(alert.id), "status": alert.status},
        )
        return Response(self.get_serializer(alert).data)

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        alert = self.get_object()
        serializer = AlertRecordActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        note = serializer.validated_data.get("note")
        if note:
            metadata = dict(alert.metadata or {})
            metadata["resolve_note"] = note
            alert.metadata = metadata
            alert.save(update_fields=["metadata", "updated_at"])
        alert = resolve_alert(alert)
        write_audit_log(
            organization=alert.organization,
            user=request.user,
            action="alert.record.resolve",
            target_type="alert_record",
            target_id=str(alert.id),
            ip_address=request.META.get("REMOTE_ADDR"),
            user_agent=str(request.META.get("HTTP_USER_AGENT", "") or ""),
            metadata={"status": alert.status},
        )
        push_to_org(
            alert.organization.key,
            {"type": "alert.update", "alert_id": str(alert.id), "status": alert.status},
        )
        return Response(self.get_serializer(alert).data)

    @action(detail=False, methods=["get"])
    def stats(self, request):
        org = require_org(request)
        params = request.query_params
        return Response(
            record_statistics(
                organization_id=org.id,
                search=params.get("search", ""),
                severity=params.get("severity", ""),
                alert_type=params.get("type", ""),
                resource_type=params.get("resource_type", ""),
                resource_id=params.get("resource_id", ""),
                queryset=self.get_queryset(),
            )
        )
