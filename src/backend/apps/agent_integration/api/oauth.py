"""Browser consent and machine endpoints for HFL's native desktop client."""

from urllib.parse import urlencode

from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt, csrf_protect, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.agent_integration.api.views import NoStoreAPIView
from apps.agent_integration.models import IntegrationOAuthGrant
from apps.agent_integration.services import oauth
from apps.agent_integration.services.keys import record_event
from apps.iam.auth.authentication import JWTAuthenticationFromCookies
from apps.iam.constants import SUPPORT_SESSION_KEY
from apps.iam.services.account_setup import assert_account_ready
from common.http.throttling import EnrollmentRateThrottle
from common.impersonation import selector


class AuthorizeRateThrottle(EnrollmentRateThrottle):
    scope = "desktop_oauth_authorize"


class TokenRateThrottle(EnrollmentRateThrottle):
    scope = "desktop_oauth_token"


def private(response):
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    return response


def oauth_error(code, status=400):
    return private(JsonResponse({"error": code}, status=status))


@require_GET
def authorize(request):
    if not oauth.enabled():
        return oauth_error("temporarily_unavailable", 503)
    if not request.is_secure():
        return oauth_error("invalid_request")
    if not AuthorizeRateThrottle().allow_request(request, None):
        return oauth_error("temporarily_unavailable", 429)
    if len(request.META.get("QUERY_STRING", "")) > 2048:
        return oauth_error("invalid_request")
    try:
        pending = oauth.begin(request.GET)
    except oauth.OAuthError as error:
        return oauth_error(error.code)
    return private(HttpResponseRedirect("/auth/hfl-integration?" + urlencode({"id": pending.pk})))


@csrf_exempt  # No browser credentials are consumed by this public client endpoint.
@require_POST
@sensitive_post_parameters()
@sensitive_variables("result")
def token(request):
    if not oauth.enabled():
        return oauth_error("temporarily_unavailable", 503)
    if not request.is_secure() or request.content_type != "application/x-www-form-urlencoded" or len(request.body) > 4096:
        return oauth_error("invalid_request")
    if not TokenRateThrottle().allow_request(request, None):
        return oauth_error("temporarily_unavailable", 429)
    try:
        result = oauth.exchange(request.POST)
    except oauth.OAuthError as error:
        return oauth_error(error.code)
    if result is None:
        return oauth_error("invalid_grant")
    return private(JsonResponse(result))


class ConsentDecision(serializers.Serializer):
    allow = serializers.BooleanField()
    organization = serializers.CharField(max_length=64, required=False)


class BulkRevokeDecision(serializers.Serializer):
    grant_ids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, max_length=100,
    )


@method_decorator(csrf_protect, name="dispatch")
@method_decorator(ensure_csrf_cookie, name="dispatch")
class OAuthConsoleView(NoStoreAPIView):
    authentication_classes = [JWTAuthenticationFromCookies]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def initial(self, request, *args, **kwargs):
        if not oauth.enabled():
            raise NotFound()
        super().initial(request, *args, **kwargs)
        if not request.is_secure():
            raise PermissionDenied("Desktop authorization requires HTTPS.")
        if selector(request) or getattr(request, "session", {}).get(SUPPORT_SESSION_KEY):
            raise PermissionDenied("Delegated sessions cannot manage desktop authorizations.")
        assert_account_ready(request.user)

    def finalize_response(self, request, response, *args, **kwargs):
        return private(super().finalize_response(request, response, *args, **kwargs))


class ConsentView(OAuthConsoleView):
    http_method_names = ["get", "post", "options"]

    def get(self, request, request_id):
        try:
            pending = oauth.pending(request_id)
        except oauth.OAuthError:
            raise NotFound("The authorization request has expired or is already complete.") from None
        return Response({
            "application": "HyperFileLens for ChatGPT",
            "scopes": pending.scopes,
            "organizations": [{"key": org.key, "name": org.name} for org in oauth.allowed_organizations(request.user)],
        })

    @sensitive_variables("callback")
    def post(self, request, request_id):
        form = ConsentDecision(data=request.data)
        form.is_valid(raise_exception=True)
        allow = form.validated_data["allow"]
        org_key = form.validated_data.get("organization")
        if allow and not org_key:
            raise ValidationError({"organization": "Choose an organization."})
        try:
            callback, grant = oauth.resolve(request_id, request.user, org_key, allow=allow)
        except oauth.OAuthError:
            raise NotFound("The authorization request has expired or is already complete.") from None
        if grant is not None:
            record_event(request, grant, "oauth_authorized", status_code=200, endpoint="oauth/consent/")
        return Response({"callback": callback})


class GrantsView(OAuthConsoleView):
    http_method_names = ["get", "post", "delete", "options"]

    def get(self, request):
        rows = IntegrationOAuthGrant.objects.filter(user=request.user, revoked_at__isnull=True,
                                                     expires_at__gt=timezone.now()).select_related("organization")
        try:
            page = max(1, int(request.query_params.get("page") or 1))
            page_size = min(100, max(1, int(request.query_params.get("page_size") or 20)))
        except ValueError:
            raise ValidationError({"page": "page and page_size must be integers."}) from None
        count = rows.count()
        start = (page - 1) * page_size
        return Response({"grants": [{
            "id": str(grant.pk), "application": grant.name, "organization": grant.organization.name,
            "scopes": grant.scopes, "created_at": grant.created_at, "expires_at": grant.expires_at,
        } for grant in rows.order_by("-created_at", "-id")[start : start + page_size]],
            "count": count, "page": page, "page_size": page_size})

    @transaction.atomic
    def post(self, request):
        form = BulkRevokeDecision(data=request.data)
        form.is_valid(raise_exception=True)
        grant_ids = form.validated_data["grant_ids"]
        if len(grant_ids) != len(set(grant_ids)):
            raise ValidationError({"grant_ids": "Authorization IDs must be unique."})
        grants = list(IntegrationOAuthGrant.objects.select_for_update().filter(
            user=request.user, pk__in=grant_ids,
        ).order_by("created_at", "id"))
        if len(grants) != len(grant_ids):
            raise NotFound("One or more authorizations were not found.")
        now = timezone.now()
        changed = [grant for grant in grants if grant.revoked_at is None]
        for grant in changed:
            grant.revoked_at = now
            grant.save(update_fields=["revoked_at"])
            record_event(request, grant, "oauth_revoked", status_code=200, endpoint="oauth/grants/revoke/")
        return Response({"revoked": len(changed)})

    @transaction.atomic
    def delete(self, request, grant_id=None):
        grant = get_object_or_404(IntegrationOAuthGrant.objects.select_for_update(), pk=grant_id, user=request.user)
        if grant.revoked_at is None:
            grant.revoked_at = timezone.now()
            grant.save(update_fields=["revoked_at"])
            record_event(request, grant, "oauth_revoked", status_code=204, endpoint="oauth/grants/")
        return Response(status=204)
