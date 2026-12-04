import uuid

from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.audit.services.interface import write_audit_log
from apps.iam.resource_api import GovernedResourceMixin
from apps.iam.resource_access import record_resource_owner
from apps.iam.permissions_org import IsOrgReader, IsOrgWriter

from apps.alert.api.pagination import AlertPagination
from apps.alert.api.serializers import (
    AlertPolicySerializer,
    BulkPolicyDeleteSerializer,
    BulkPolicyStateSerializer,
)
from apps.alert.api.views._org import require_org
from apps.alert.selectors.interface import filter_policies, policies_for_org
from apps.alert.selectors.stats import policy_statistics
from apps.alert.services.internal.policy_bulk import bulk_delete_policies, bulk_set_policy_state
from apps.alert.services.defaults import (
    preview_restore_default_alert_rules,
    restore_default_alert_rules,
)
from apps.alert.models import AlertPolicy
from apps.alert.services.access import can_restore_default_rules
from common.resource_scope import ResourceScope


class _AlertPolicyViewSetBase(viewsets.ModelViewSet):
    governance_resource_type = "alert_policy"
    governance_manage_action = "operations.manage"
    serializer_class = AlertPolicySerializer
    permission_classes = [IsAuthenticated, IsOrgWriter]
    pagination_class = AlertPagination

    def get_permissions(self):
        if self.action in ("list", "retrieve", "stats"):
            return [IsAuthenticated(), IsOrgReader()]
        return super().get_permissions()

    def get_queryset(self):
        org = require_org(self.request)
        qs = policies_for_org(organization_id=org.id)
        params = self.request.query_params
        return filter_policies(
            qs,
            search=params.get("search", ""),
            alert_type=params.get("type", ""),
            severity=params.get("severity", ""),
            resource_type=params.get("resource_type", ""),
            enabled=params.get("enabled", ""),
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        try:
            ctx["organization"] = require_org(self.request)
        except Exception:
            pass
        return ctx

    def perform_create(self, serializer):
        from common.resource_scope import ResourceScope

        org = require_org(self.request)
        from apps.subscription.services.interface import enforce_license_quota

        with transaction.atomic():
            enforce_license_quota(org, "max_alert_policies", additional=1)
            policy = serializer.save(
                organization=org,
                owner_scope=ResourceScope.ORGANIZATION,
            )
            write_audit_log(
                organization=org,
                user=self.request.user,
                action="alert.policy.create",
                target_type="alert_policy",
                target_id=str(policy.id),
                ip_address=self.request.META.get("REMOTE_ADDR"),
                user_agent=str(self.request.META.get("HTTP_USER_AGENT", "") or ""),
                metadata={"name": policy.name, "type": policy.type},
            )

    def perform_update(self, serializer):
        policy = serializer.save()
        write_audit_log(
            organization=policy.organization,
            user=self.request.user,
            action="alert.policy.update",
            target_type="alert_policy",
            target_id=str(policy.id),
            ip_address=self.request.META.get("REMOTE_ADDR"),
            user_agent=str(self.request.META.get("HTTP_USER_AGENT", "") or ""),
            metadata={"name": policy.name},
        )

    def perform_destroy(self, instance):
        org = instance.organization
        policy_id = str(instance.id)
        name = instance.name
        instance.delete()
        write_audit_log(
            organization=org,
            user=self.request.user,
            action="alert.policy.delete",
            target_type="alert_policy",
            target_id=policy_id,
            ip_address=self.request.META.get("REMOTE_ADDR"),
            user_agent=str(self.request.META.get("HTTP_USER_AGENT", "") or ""),
            metadata={"name": name},
        )

    @action(detail=True, methods=["post"])
    def enable(self, request, pk=None):
        policy = self.get_object()
        policy.enabled = True
        policy.save(update_fields=["enabled", "updated_at"])
        return Response(self.get_serializer(policy).data)

    @action(detail=True, methods=["post"])
    def disable(self, request, pk=None):
        policy = self.get_object()
        policy.enabled = False
        policy.save(update_fields=["enabled", "updated_at"])
        return Response(self.get_serializer(policy).data)

    @action(detail=False, methods=["post"], url_path="bulk-state")
    def bulk_state(self, request):
        org = require_org(request)
        serializer = BulkPolicyStateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = bulk_set_policy_state(
            organization_id=org.id,
            ids=list(serializer.validated_data["ids"]),
            enabled=bool(serializer.validated_data["enabled"]),
        )
        return Response(result)

    @action(detail=False, methods=["post"], url_path="bulk-delete")
    def bulk_delete(self, request):
        org = require_org(request)
        serializer = BulkPolicyDeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = bulk_delete_policies(
            organization_id=org.id,
            ids=list(serializer.validated_data["ids"]),
        )
        return Response(result)

    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        policy = self.get_object()
        org = policy.organization
        from apps.subscription.services.interface import enforce_license_quota

        with transaction.atomic():
            enforce_license_quota(org, "max_alert_policies", additional=1)
            policy.pk = None
            policy.id = uuid.uuid4()
            policy.name = f"{policy.name} Copy"
            policy.default_key = None
            if request.user.is_authenticated:
                policy.created_by = request.user.id
                from common.extension_spi import get_authz_provider

                policy.execution_author_id = (
                    request.user.id if get_authz_provider() is not None else None
                )
            policy.save()
            record_resource_owner(
                organization_id=org.id, resource_type="alert_policy",
                resource_id=policy.id, owner_id=request.user.id,
            )
            write_audit_log(
                organization=org,
                user=request.user,
                action="alert.policy.create",
                target_type="alert_policy",
                target_id=str(policy.id),
                ip_address=request.META.get("REMOTE_ADDR"),
                user_agent=str(request.META.get("HTTP_USER_AGENT", "") or ""),
                metadata={"name": policy.name, "source": "duplicate"},
            )
        return Response(self.get_serializer(policy).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="restore-defaults-preview")
    def restore_defaults_preview(self, request):
        org = require_org(request)
        return Response(
            preview_restore_default_alert_rules(
                owner_scope=ResourceScope.ORGANIZATION,
                organization=org,
            )
        )

    @action(detail=False, methods=["post"], url_path="restore-defaults")
    def restore_defaults(self, request):
        org = require_org(request)
        result = restore_default_alert_rules(
            owner_scope=ResourceScope.ORGANIZATION,
            organization=org,
            created_by=request.user.id if request.user.is_authenticated else None,
        )
        write_audit_log(
            organization=org,
            user=request.user,
            action="alert.policy.defaults.restore",
            target_type="alert_policy_defaults",
            target_id=str(org.id),
            ip_address=request.META.get("REMOTE_ADDR"),
            user_agent=str(request.META.get("HTTP_USER_AGENT", "") or ""),
            metadata=result,
        )
        return Response(result)

    @action(detail=True, methods=["post"], url_path="restore-default")
    def restore_default(self, request, pk=None):
        policy = self.get_object()
        if not policy.default_key:
            return Response(
                {"detail": "This policy is not a default rule."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        result = restore_default_alert_rules(
            owner_scope=policy.owner_scope,
            organization=policy.organization,
            created_by=request.user.id if request.user.is_authenticated else None,
            default_keys={policy.default_key},
        )
        restored = AlertPolicy.objects.get(pk=policy.pk)
        return Response({**result, "policy": self.get_serializer(restored).data})

    @action(detail=False, methods=["get"])
    def stats(self, request):
        org = require_org(request)
        params = request.query_params
        return Response(
            policy_statistics(
                organization_id=org.id,
                queryset=self.get_queryset(),
                search=params.get("search", ""),
                alert_type=params.get("type", ""),
                severity=params.get("severity", ""),
                resource_type=params.get("resource_type", ""),
                enabled=params.get("enabled", ""),
            )
        )


class AlertPolicyViewSet(GovernedResourceMixin, _AlertPolicyViewSetBase):
    """Resource-aware adapter over the unchanged business implementation."""

    governance_resource_type = "alert_policy"
    governance_manage_action = "operations.manage"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if self.action in (
            "restore_defaults_preview", "restore_defaults", "restore_default",
        ) and not can_restore_default_rules(self.request):
            raise PermissionDenied(
                "Organization-wide alert rule management is required to restore defaults."
            )
