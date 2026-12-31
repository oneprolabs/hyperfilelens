from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.agent_integration.api.authentication import IntegrationKeyAuthentication
from apps.agent_integration.api.serializers import (
    BackupTaskSummarySerializer,
    KeyAuditDetailSerializer,
    KeyAuditFilterSerializer,
    EnrollmentRedeemSerializer,
    KeyCreateSerializer,
    KeyMetadataSerializer,
    KeyOperationSerializer,
    KeyRevealSerializer,
    TaskPageSerializer,
)
from apps.agent_integration.models import IntegrationApiKey, IntegrationOAuthGrant
from apps.agent_integration.services.enrollment import issue_enrollment, redeem_enrollment
from apps.agent_integration.services.keys import AUDIT_RESOURCE, AUTHORIZATION, READ_SCOPE, create_key, integration_key_quota, record_event, update_state
from apps.agent_integration.services.reveal_verification import reserve_enrollment_issue, reserve_reveal_attempt
from apps.agent_integration.services.secret_storage import IntegrationSecretUnavailable, load_secret
from apps.audit.api.pagination import AuditPagination
from apps.audit.selectors.interface import list_audit_logs
from apps.iam.auth.authentication import COOKIE_ACCESS_TOKEN_NAME, JWTAuthenticationFromCookies, get_token_from_cookie
from apps.iam.constants import SUPPORT_SESSION_KEY
from apps.iam.models import Membership
from apps.iam.permissions_org import IsOrgReader, get_membership
from apps.iam.resource_access import filter_task_queryset
from apps.task.models import Task
from apps.task.selectors.interface import list_tasks
from common.impersonation import selector


class KeyStorageUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Integration key storage is unavailable. Contact your administrator."
    default_code = "key_storage_unavailable"


class NoStoreAPIView(APIView):
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


@method_decorator(csrf_protect, name="dispatch")
@method_decorator(ensure_csrf_cookie, name="dispatch")
class ConsoleKeysView(NoStoreAPIView):
    authentication_classes = [JWTAuthenticationFromCookies]
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "patch", "delete", "options"]

    def _membership(self, request):
        membership = get_membership(request)
        if selector(request) or not isinstance(membership, Membership):
            raise PermissionDenied("An active organization membership is required to manage keys.")
        return membership

    def _keys(self, request, membership):
        return IntegrationApiKey.objects.select_related("organization").filter(
            user=request.user, organization=membership.organization,
        )

    def get(self, request):
        keys = self._keys(request, self._membership(request)).filter(revoked_at__isnull=True)
        return Response({
            "keys": KeyMetadataSerializer(keys, many=True).data,
            "quota": integration_key_quota(request.user.pk),
        })

    def post(self, request):
        membership = self._membership(request)
        serializer = KeyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            key = create_key(request, membership.organization, **serializer.validated_data)
        except IntegrationSecretUnavailable:
            raise KeyStorageUnavailable() from None
        return Response(KeyMetadataSerializer(key).data, status=status.HTTP_201_CREATED)

    def delete(self, request, key_id):
        key = get_object_or_404(self._keys(request, self._membership(request)), pk=key_id)
        update_state(request, key, "delete")
        return Response(status=status.HTTP_204_NO_CONTENT)


    def patch(self, request, key_id):
        key = get_object_or_404(self._keys(request, self._membership(request)), pk=key_id, revoked_at__isnull=True)
        serializer = KeyOperationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        update_state(request, key, serializer.validated_data["operation"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ConsoleKeyAuditView(ConsoleKeysView):
    http_method_names = ["get", "head", "options"]

    def _events(self, request, key_id, **filters):
        membership = self._membership(request)
        key = get_object_or_404(self._keys(request, membership), pk=key_id)
        return list_audit_logs(
            org_key=membership.organization.key,
            user_id=request.user.pk,
            resource_type=AUDIT_RESOURCE,
            resource_id=str(key.pk),
            **filters,
        ).filter(action__in=KeyAuditFilterSerializer.actions)

    def get(self, request, key_id):
        filters = KeyAuditFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        queryset = self._events(request, key_id, **filters.validated_data)
        paginator = AuditPagination()
        page = paginator.paginate_queryset(queryset.values("id", "created_at", "action", "result", "request_id"), request)
        return paginator.get_paginated_response(page)


class ConsoleKeyAuditDetailView(ConsoleKeyAuditView):
    def get(self, request, key_id, event_id):
        event = get_object_or_404(self._events(request, key_id), pk=event_id)
        return Response(KeyAuditDetailSerializer(event).data)


class ConsoleKeyActionView(ConsoleKeysView):
    http_method_names = ["post", "options"]
    endpoint = "/api/v1/agent-integration/keys/{key_id}/reveal/"
    audit_action = "key_revealed"
    success_status = status.HTTP_200_OK

    @sensitive_variables("payload")
    def post(self, request, key_id):
        membership = self._membership(request)
        if getattr(request, "session", {}).get(SUPPORT_SESSION_KEY):
            raise PermissionDenied("Support sessions cannot export or connect integration keys.")
        with transaction.atomic():
            key = get_object_or_404(self._keys(request, membership).select_for_update(of=("self",)), pk=key_id)
            failure = self._base_failure(request, key) or self._action_failure(request)
            if failure is None:
                try:
                    payload = self.success_payload(key)
                except IntegrationSecretUnavailable:
                    failure = Response({"detail": KeyStorageUnavailable.default_detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            code = self.success_status if failure is None else failure.status_code
            record_event(request, key, self.audit_action, status_code=code, endpoint=self.endpoint)
        if failure is not None:
            return failure
        return Response(payload, status=self.success_status)

    def _base_failure(self, request, key):
        if not request.is_secure() or not get_token_from_cookie(request, COOKIE_ACCESS_TOKEN_NAME):
            return Response({"detail": "An HTTPS console session is required."}, status=status.HTTP_403_FORBIDDEN)
        if KeyMetadataSerializer().get_status(key) != "active":
            return Response({"detail": "This action requires an active integration key."}, status=status.HTTP_400_BAD_REQUEST)
        return None


@method_decorator(sensitive_post_parameters("password"), name="dispatch")
class ConsoleKeyVerifiedActionView(ConsoleKeyActionView):
    password_purpose = "view this key"

    @sensitive_variables("verification")
    def _action_failure(self, request):
        if not request.user.has_usable_password():
            return Response({
                "error_code": "INTEGRATION.REVEAL_PASSWORD_UNAVAILABLE",
                "detail": f"Set an account password before continuing to {self.password_purpose}.",
            }, status=status.HTTP_403_FORBIDDEN)
        verification = KeyRevealSerializer(data=request.data)
        if not verification.is_valid():
            return Response({
                "error_code": "INTEGRATION.REVEAL_PASSWORD_REQUIRED",
                "detail": f"Enter the current account password to {self.password_purpose}.",
            }, status=status.HTTP_400_BAD_REQUEST)
        wait = reserve_reveal_attempt(request.user.pk)
        if wait:
            return Response(
                {"detail": "Too many password confirmation attempts. Try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS, headers={"Retry-After": str(wait)},
            )
        if not request.user.check_password(verification.validated_data["password"]):
            return Response({
                "error_code": "INTEGRATION.REVEAL_PASSWORD_INVALID",
                "detail": "The current account password is incorrect.",
            }, status=status.HTTP_403_FORBIDDEN)
        return None


class ConsoleKeyRevealView(ConsoleKeyVerifiedActionView):
    @sensitive_variables()
    def success_payload(self, key):
        return {"secret": load_secret(key)}


@method_decorator(sensitive_post_parameters("password"), name="dispatch")
class ConsoleKeyEnrollmentView(ConsoleKeyActionView):
    endpoint = "/api/v1/agent-integration/keys/{key_id}/enrollment/"
    audit_action = "enrollment_issued"
    success_status = status.HTTP_201_CREATED

    def _action_failure(self, request):
        wait = reserve_enrollment_issue(request.user.pk)
        if wait:
            return Response(
                {"detail": "Too many connection codes were requested. Try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS, headers={"Retry-After": str(wait)},
            )
        return None

    def success_payload(self, key):
        return issue_enrollment(key)


class EnrollmentRedeemView(NoStoreAPIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]
    http_method_names = ["post", "options"]

    @sensitive_variables("data", "value")
    def post(self, request):
        if not request.is_secure():
            raise PermissionDenied("HTTPS is required to redeem a connection code.")
        data = EnrollmentRedeemSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        key_id = data.validated_data["key_id"]
        result, value = redeem_enrollment(request, key_id, data.validated_data["connection_code"])
        if result == status.HTTP_503_SERVICE_UNAVAILABLE:
            raise KeyStorageUnavailable()
        if result != status.HTTP_200_OK or value is None:
            raise PermissionDenied("Connection code is invalid, expired, or already used.")
        return Response({"key_id": str(key_id), "secret": value})


class IntegrationReadView(NoStoreAPIView):
    authentication_classes = [IntegrationKeyAuthentication]
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "head", "options"]
    audit_action = ""

    audit_endpoint = ""

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        key = getattr(request, "integration_audit_key", None)
        if key is not None:
            record_event(request, key, self.audit_action, status_code=response.status_code, endpoint=self.audit_endpoint,
                         metadata=getattr(request, "integration_audit_metadata", None))
        return response


class ContextView(IntegrationReadView):
    audit_action = "context_read"
    audit_endpoint = "/api/v1/agent-integration/context/"

    def get(self, request):
        key = request.auth
        if isinstance(key, IntegrationOAuthGrant):
            credential = {"authorization_id": str(key.pk), "credential_type": "oauth", "oauth_scopes": key.scopes}
        else:
            credential = {"key_id": str(key.pk), "key_expires_at": key.expires_at.isoformat() if key.expires_at else None}
        return Response({
            **credential,
            "user": {"id": request.user.pk, "name": request.user.get_username()},
            "organization": {"key": key.organization.key, "name": key.organization.name},
            "scope": READ_SCOPE,
            "authorization": AUTHORIZATION,
        })


class BackupTasksView(IntegrationReadView):
    permission_classes = [IsAuthenticated, IsOrgReader]
    governance_read_action = "operations.tasks.view"
    governance_resource_type = "backup_config"
    audit_action = "backup_tasks_read"
    audit_endpoint = "/api/v1/agent-integration/backup-tasks/"

    def get(self, request):
        pagination = TaskPageSerializer(data=request.query_params)
        pagination.is_valid(raise_exception=True)
        page = pagination.validated_data["page"]
        page_size = pagination.validated_data["page_size"]
        start = (page - 1) * page_size
        queryset = filter_task_queryset(
            request,
            list_tasks(organization_id=request.auth.organization_id, task_type=Task.Type.BACKUP),
        )
        tasks = list(queryset[start : start + page_size + 1])
        return Response({
            "tasks": BackupTaskSummarySerializer(tasks[:page_size], many=True).data,
            "page": page,
            "page_size": page_size,
            "has_next": len(tasks) > page_size and page < 1000,
        })
