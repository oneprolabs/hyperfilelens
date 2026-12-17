import hashlib
import re

from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential, IntegrationOAuthToken, IntegrationRevokedDevice
from apps.agent_integration.services import oauth
from apps.iam.constants import SUPPORT_SESSION_KEY
from apps.iam.models import Membership
from apps.iam.services.request_access import assert_authenticated_request_allowed
from common.impersonation import selector

KEY_FORMAT = re.compile(rb"hfl_api_[0-9a-f]{64}")


def _reject(reason, message):
    raise AuthenticationFailed({"error_code": f"AGENT_INTEGRATION.{reason}", "message": message})


def _check_key_state(key, now):
    if key.revoked_at is not None:
        _reject("KEY_REVOKED", "The integration API key has been revoked.")
    if key.expires_at is not None and key.expires_at <= now:
        _reject("KEY_EXPIRED", "The integration API key has expired.")
    if key.disabled_at is not None:
        _reject("KEY_DISABLED", "The integration API key is disabled.")


class IntegrationKeyAuthentication(BaseAuthentication):
    """Authenticate on the integration endpoints only; no session or JWT fallback."""

    def authenticate_header(self, request):
        return "Bearer"

    @sensitive_variables("header")
    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if len(header) != 2 or header[0].lower() != b"bearer":
            raise AuthenticationFailed("Invalid integration credential.")
        if header[1].startswith(b"hfl_oauth_"):
            return self._oauth(request, header[1])
        if not KEY_FORMAT.fullmatch(header[1]):
            raise AuthenticationFailed("Invalid integration API key.")
        now = timezone.now()
        digest = hashlib.sha256(header[1]).hexdigest()
        key = IntegrationApiKey.objects.select_related("user", "organization").filter(key_digest=digest).first()
        device = None
        if key is None:
            device = IntegrationDeviceCredential.objects.select_related("api_key__user", "api_key__organization").filter(
                credential_digest=digest,
            ).first()
            if device is None:
                revoked = IntegrationRevokedDevice.objects.select_related("api_key").filter(
                    credential_digest=digest, forget_after__gt=now,
                ).first()
                if revoked is not None:
                    _check_key_state(revoked.api_key, now)
                    _reject("DEVICE_REVOKED", "The saved HFL device connection has been revoked.")
                _reject("CREDENTIAL_INVALID", "The saved HFL credential is no longer recognized.")
            key = device.api_key
        request.integration_audit_key = key
        _check_key_state(key, now)
        if device is not None and device.expires_at <= now:
            _reject("DEVICE_EXPIRED", "The saved HFL device connection has expired.")
        if (
            not key.user.is_active
            or not key.organization.is_active
            or not Membership.objects.filter(
                organization_id=key.organization_id, user_id=key.user_id, is_active=True,
            ).exists()
        ):
            _reject("IDENTITY_UNAVAILABLE", "The connected user or organization no longer has access.")
        supplied = [request.headers.get("X-Org-Key", ""), *request.query_params.getlist("org")]
        if (
            selector(request)
            or getattr(request, "session", {}).get(SUPPORT_SESSION_KEY)
            or any(value and value != key.organization.key for value in supplied)
        ):
            raise PermissionDenied("The request does not match the key's organization or identity.")
        assert_authenticated_request_allowed(request, key.user)
        request._hfl_integration_org_key = key.organization.key
        request.integration_device_id = device.pk if device else None
        return key.user, key

    @staticmethod
    @sensitive_variables("credential", "value")
    def _oauth(request, credential):
        value = credential.decode("ascii", errors="replace")
        if not oauth.enabled() or not request.is_secure() or not oauth.ACCESS.fullmatch(value):
            _reject("OAUTH_INVALID", "The SaaS credential is unavailable.")
        token = IntegrationOAuthToken.objects.select_related("grant__user", "grant__organization").filter(
            access_digest=oauth.digest(value),
        ).first()
        if token is None:
            _reject("OAUTH_INVALID", "The SaaS credential is no longer recognized.")
        grant = token.grant
        request.integration_audit_key = grant
        if token.access_expires_at <= timezone.now():
            _reject("OAUTH_EXPIRED", "The SaaS access token expired.")
        # A tenant cookie or browser header is never authority for this client.
        supplied = [request.headers.get("X-Org-Key", ""), *request.query_params.getlist("org")]
        if (selector(request) or getattr(request, "session", {}).get(SUPPORT_SESSION_KEY)
                or any(candidate and candidate != grant.organization.key for candidate in supplied)):
            raise PermissionDenied("The request does not match the authorization's organization or identity.")
        if not oauth.verify_grant(request, grant):
            _reject("OAUTH_REVOKED", "The SaaS authorization is no longer active.")
        request._hfl_integration_org_key = grant.organization.key
        return grant.user, grant
