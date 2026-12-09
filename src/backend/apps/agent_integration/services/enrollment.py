"""Single-use bootstrap codes for the trusted on-device client."""

import hashlib
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework import status
from rest_framework.exceptions import PermissionDenied

from apps.agent_integration.models import (
    IntegrationApiKey,
    IntegrationKeyEnrollment,
)
from apps.agent_integration.services.keys import record_event
from apps.agent_integration.services.secret_storage import IntegrationSecretUnavailable, load_secret
from apps.iam.models import Membership
from apps.iam.services.request_access import assert_authenticated_request_allowed

LIFETIME = timedelta(minutes=30)
REDEEM_ENDPOINT = "/api/v1/agent-integration/enrollment/redeem/"


@sensitive_variables("code")
def _digest(code):
    # Keep the original-key enrollment namespace separate from legacy device
    # enrollment codes across upgrades and blue/green cutovers.
    return hashlib.sha256(("hfl-original-key-enrollment-v2:" + code).encode("ascii")).hexdigest()


@sensitive_variables("code")
def issue_enrollment(key):
    """The caller holds the key lock and has verified the owner console session."""
    code = "hfl_connect_" + secrets.token_hex(32)
    expiry = timezone.now() + LIFETIME
    if key.expires_at is not None:
        expiry = min(expiry, key.expires_at)
    IntegrationKeyEnrollment.objects.update_or_create(
        api_key=key,
        defaults={
            "code_digest": _digest(code),
            "expires_at": expiry,
            "consumed_at": None,
        },
    )
    return {"connection_code": code, "expires_at": expiry.isoformat()}


@sensitive_variables("code", "value")
@transaction.atomic
def redeem_enrollment(request, key_id, code):
    """Lock key before code, the same order as issuance and key state changes."""
    digest = _digest(code)
    key = (
        IntegrationApiKey.objects.filter(pk=key_id, enrollment__code_digest=digest)
        .select_related("user", "organization")
        .select_for_update(of=("self",))
        .first()
    )
    if key is None:
        return status.HTTP_403_FORBIDDEN, None
    grant = IntegrationKeyEnrollment.objects.filter(
        api_key=key, code_digest=digest
    ).first()
    now = timezone.now()
    # Replays and expired codes cannot create unbounded audit rows.
    if grant is None or grant.consumed_at is not None or grant.expires_at <= now:
        return status.HTTP_403_FORBIDDEN, None
    response_status = status.HTTP_403_FORBIDDEN
    value = None
    if (
        key.revoked_at is None
        and key.disabled_at is None
        and (key.expires_at is None or key.expires_at > now)
        and key.user.is_active
        and key.organization.is_active
        and Membership.objects.filter(
            user_id=key.user_id, organization_id=key.organization_id, is_active=True
        ).exists()
    ):
        try:
            assert_authenticated_request_allowed(request, key.user)
            value = load_secret(key)
        except PermissionDenied:
            pass
        except IntegrationSecretUnavailable:
            response_status = status.HTTP_503_SERVICE_UNAVAILABLE
        else:
            grant.consumed_at = now
            grant.save(update_fields=["consumed_at"])
            response_status = status.HTTP_200_OK
    record_event(
        request,
        key,
        "enrollment_redeemed",
        status_code=response_status,
        endpoint=REDEEM_ENDPOINT,
    )
    return response_status, value
