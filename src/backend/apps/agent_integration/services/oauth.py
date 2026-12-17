"""HFL desktop public client: authorization code with PKCE and tenant-bound grants."""

import base64
import hashlib
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.agent_integration.models import IntegrationOAuthGrant, IntegrationOAuthRequest, IntegrationOAuthToken
from apps.iam.account_views import can_enter_organization
from apps.iam.models import Membership
from common.extension_spi import get_authz_provider
from apps.iam.services.request_access import assert_authenticated_request_allowed
from rest_framework.exceptions import PermissionDenied

CLIENT_ID = "hyperfilelens-chatgpt-desktop"
READ_SCOPE = "hfl.integration.read"
WRITE_SCOPE = "hfl.integration.write"
SCOPES = {READ_SCOPE, WRITE_SCOPE}
ACCESS_LIFETIME = timedelta(minutes=10)
GRANT_LIFETIME = timedelta(days=30)
REDIRECT = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/callback")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
STATE = re.compile(r"[A-Za-z0-9_-]{32,128}")
ACCESS = re.compile(r"hfl_oauth_at_[0-9a-f]{64}")
REFRESH = re.compile(r"hfl_oauth_rt_[0-9a-f]{64}")
CODE = re.compile(r"hfl_oauth_code_[0-9a-f]{64}")


def enabled():
    return settings.HFL_INTEGRATION_OAUTH_ENABLED


class OAuthError(Exception):
    def __init__(self, code):
        self.code = code


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def parsed(data, *allowed):
    if set(data) - set(allowed) or any(len(data.getlist(key)) != 1 for key in data):
        raise OAuthError("invalid_request")
    return {key: data.get(key, "") for key in allowed}


@transaction.atomic
def begin(params):
    p = parsed(params, "client_id", "response_type", "redirect_uri", "scope", "state", "code_challenge", "code_challenge_method")
    if p["client_id"] != CLIENT_ID:
        raise OAuthError("invalid_client")
    if p["response_type"] != "code":
        raise OAuthError("unsupported_response_type")
    redirect = REDIRECT.fullmatch(p["redirect_uri"])
    if (not redirect or not 1024 <= int(redirect[1]) <= 65535 or not STATE.fullmatch(p["state"])
            or p["code_challenge_method"] != "S256" or not CHALLENGE.fullmatch(p["code_challenge"])):
        raise OAuthError("invalid_request")
    scopes = set(p["scope"].split())
    if READ_SCOPE not in scopes or not scopes <= SCOPES:
        raise OAuthError("invalid_scope")
    return IntegrationOAuthRequest.objects.create(
        client_id=CLIENT_ID, redirect_uri=p["redirect_uri"], challenge=p["code_challenge"], state=p["state"],
        scopes=sorted(scopes), expires_at=timezone.now() + timedelta(minutes=10),
    )


def available_memberships(user):
    return Membership.objects.filter(user=user, user__is_active=True, organization__is_active=True, is_active=True)


def can_authorize(user, organization, provider):
    return provider is None or can_enter_organization(user, organization, provider)


def allowed_organizations(user):
    provider = get_authz_provider()
    return [row.organization for row in available_memberships(user).select_related("organization").order_by(
        "organization__name", "organization_id",
    ) if can_authorize(user, row.organization, provider)]


def authority_is_live(grant):
    return (grant.client_id == CLIENT_ID and grant.revoked_at is None and grant.expires_at > timezone.now()
            and available_memberships(grant.user).filter(organization=grant.organization).exists()
            and can_authorize(grant.user, grant.organization, get_authz_provider()))


def pending(request_id, *, lock=False):
    rows = IntegrationOAuthRequest.objects
    if lock:
        rows = rows.select_for_update()
    request = rows.filter(pk=request_id, resolved_at__isnull=True, expires_at__gt=timezone.now()).first()
    if request is None:
        raise OAuthError("invalid_request")
    return request


@sensitive_variables("value")
@transaction.atomic
def resolve(request_id, user, org_key, *, allow):
    request = pending(request_id, lock=True)
    now = timezone.now()
    query = {"state": request.state}
    if allow:
        membership = available_memberships(user).select_related("organization").filter(organization__key=org_key).first()
        if membership is None or not can_authorize(user, membership.organization, get_authz_provider()):
            raise PermissionDenied("This organization cannot be authorized.")
        request.grant = IntegrationOAuthGrant.objects.create(
            user=user, organization=membership.organization, client_id=CLIENT_ID, scopes=request.scopes,
            expires_at=now + GRANT_LIFETIME,
        )
        value = "hfl_oauth_code_" + secrets.token_hex(32)
        request.code_digest = digest(value)
        query["code"] = value
    else:
        query["error"] = "access_denied"
    request.resolved_at = now
    request.expires_at = now + timedelta(minutes=2)
    request.save(update_fields=["resolved_at", "expires_at", "grant", "code_digest"])
    return request.redirect_uri + "?" + urlencode(query), request.grant


@sensitive_variables("access", "refresh")
def issue_pair(grant, now):
    access = "hfl_oauth_at_" + secrets.token_hex(32)
    refresh = "hfl_oauth_rt_" + secrets.token_hex(32)
    access_expiry = min(now + ACCESS_LIFETIME, grant.expires_at)
    IntegrationOAuthToken.objects.create(grant=grant, access_digest=digest(access), refresh_digest=digest(refresh),
                                         access_expires_at=access_expiry)
    return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer",
            "expires_in": max(1, int((access_expiry - now).total_seconds())), "scope": " ".join(grant.scopes)}


@sensitive_variables("params", "p")
@transaction.atomic
def exchange(params):
    p = parsed(params, "grant_type", "client_id", "redirect_uri", "code", "code_verifier", "refresh_token")
    if p["client_id"] != CLIENT_ID:
        raise OAuthError("invalid_client")
    now = timezone.now()
    if p["grant_type"] == "authorization_code":
        if p["refresh_token"] or not CODE.fullmatch(p["code"]) or not VERIFIER.fullmatch(p["code_verifier"]):
            raise OAuthError("invalid_grant")
        row = IntegrationOAuthRequest.objects.select_for_update().filter(code_digest=digest(p["code"])).first()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(p["code_verifier"].encode("ascii")).digest()).decode().rstrip("=")
        if (not row or row.expires_at <= now or row.consumed_at is not None or not row.grant_id
                or row.redirect_uri != p["redirect_uri"] or not secrets.compare_digest(challenge, row.challenge)):
            raise OAuthError("invalid_grant")
        grant = IntegrationOAuthGrant.objects.select_for_update().get(pk=row.grant_id)
        if not authority_is_live(grant):
            raise OAuthError("invalid_grant")
        row.consumed_at = now
        row.save(update_fields=["consumed_at"])
        return issue_pair(grant, now)
    if p["grant_type"] == "refresh_token":
        if any(p[key] for key in ("code", "code_verifier", "redirect_uri")) or not REFRESH.fullmatch(p["refresh_token"]):
            raise OAuthError("invalid_grant")
        row = IntegrationOAuthToken.objects.filter(refresh_digest=digest(p["refresh_token"])).first()
        if row is None:
            raise OAuthError("invalid_grant")
        grant = IntegrationOAuthGrant.objects.select_for_update().get(pk=row.grant_id)
        row.refresh_from_db(fields=["rotated_at"])
        if not authority_is_live(grant):
            raise OAuthError("invalid_grant")
        if row.rotated_at is not None:
            grant.revoked_at = now
            grant.save(update_fields=["revoked_at"])
            return None  # Commit revocation before returning invalid_grant.
        row.rotated_at = now
        row.save(update_fields=["rotated_at"])
        return issue_pair(grant, now)
    raise OAuthError("unsupported_grant_type")


def verify_grant(request, grant, *, check_scope=True):
    if not authority_is_live(grant):
        return False
    assert_authenticated_request_allowed(request, grant.user)
    if check_scope:
        scope = READ_SCOPE if request.method in {"GET", "HEAD", "OPTIONS"} else WRITE_SCOPE
        if scope not in grant.scopes:
            raise PermissionDenied("The authorization does not grant access to this operation.")
    return True
