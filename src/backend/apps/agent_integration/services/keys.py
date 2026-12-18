import hashlib
import re
import secrets
from calendar import monthrange
from datetime import UTC, timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import ValidationError

from apps.agent_integration.models import (
    IntegrationApiKey, IntegrationApiKeySecret, IntegrationDeviceCredential, IntegrationKeyEnrollment, IntegrationRevokedDevice, IntegrationWizardDraft,
)
from apps.agent_integration.services.secret_storage import store_secret
from apps.agent_integration.services.access import drafts_ready
from apps.audit.constants import AuditResult
from apps.audit.services.interface import write_audit_log
from common.errors.app_error import AppError

# Legacy wire label retained for installed clients; it is not an authorization gate.
READ_SCOPE = "backup_tasks.read"
USER_PERMISSION_SCOPE = "user.permissions"
AUTHORIZATION = {"mode": "user_permissions", "business_changes": "checklist_confirmation"}
AUDIT_RESOURCE = "integration_api_key"
OAUTH_AUDIT_RESOURCE = "integration_oauth_grant"


def audit_resource(identity):
    from apps.agent_integration.models import IntegrationOAuthGrant
    return OAUTH_AUDIT_RESOURCE if isinstance(identity, IntegrationOAuthGrant) else AUDIT_RESOURCE


def integration_key_quota(user_id):
    return {
        "used": IntegrationApiKey.objects.filter(user_id=user_id, revoked_at__isnull=True).count(),
        "limit": settings.HFL_INTEGRATION_KEY_LIMIT_PER_USER,
    }


def key_expiry(now, months):
    if months == 0:
        return None
    now = now.astimezone(UTC)
    year, month = divmod(now.month - 1 + months, 12)
    year += now.year
    month += 1
    return now.replace(year=year, month=month, day=min(now.day, monthrange(year, month)[1]))


def record_event(request, key, action, *, status_code, endpoint="", metadata=None):
    request_id = getattr(request, "request_id", "")
    if not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", request_id):
        request_id = uuid4().hex
    succeeded = 200 <= status_code < 300
    write_audit_log(
        organization=key.organization,
        user=key.user,
        action=f"agent_integration.{action}",
        resource_type=audit_resource(key),
        resource_id=str(key.pk),
        resource_name=key.name,
        request_id=request_id,
        result=AuditResult.SUCCESS if succeeded else AuditResult.FAILURE,
        error_code="" if succeeded else f"ACCESS_{status_code}",
        request_method=request.method if request.method in {"GET", "HEAD", "POST", "OPTIONS", "PATCH", "DELETE", "PUT"} else "OTHER",
        request_path=endpoint,
        metadata={**(metadata or {}), "http_status": status_code},
    )


@sensitive_variables("value")
@transaction.atomic
def create_key(request, organization, *, name, lifetime_months=1, expires_at=None):
    # Serialize this user's creations across organizations, API workers and nodes.
    user_id = request.user.pk
    get_user_model().objects.select_for_update(no_key=True).only("pk").get(pk=user_id)
    quota = integration_key_quota(user_id)
    if quota["used"] >= quota["limit"]:
        raise AppError(
            code="AGENT_INTEGRATION.KEY_LIMIT_REACHED",
            status=409,
            title="The account has reached its integration API key limit.",
            meta=quota,
        )
    now = timezone.now()
    if expires_at is not None and expires_at <= now:
        raise ValidationError({"expires_at": "Expiration time must be in the future."})
    deadline = expires_at if expires_at is not None else key_expiry(now, lifetime_months)
    value = "hfl_api_" + secrets.token_hex(32)
    key = IntegrationApiKey.objects.create(
        user=request.user,
        organization=organization,
        name=name,
        key_digest=hashlib.sha256(value.encode("ascii")).hexdigest(),
        expires_at=deadline,
    )
    store_secret(key, value)
    record_event(request, key, "key_created", status_code=201, endpoint="/api/v1/agent-integration/keys/")
    return key


def _revoke_device_access(request, key, now):
    if drafts_ready(request):
        IntegrationWizardDraft.objects.filter(api_key=key, device__isnull=True, execution_receipt={},
                                              cancelled_at__isnull=True).update(
            cancelled_at=now, selection={}, version=F("version") + 1,
        )
    IntegrationKeyEnrollment.objects.filter(api_key=key).delete()
    devices = IntegrationDeviceCredential.objects.filter(api_key=key)
    IntegrationRevokedDevice.objects.filter(forget_after__lte=now).delete()
    # Delete active credentials and their drafts as before. Older API workers
    # do not consult this separate table, so they cannot re-authorize a device.
    digests = devices.filter(expires_at__gt=now).values_list("credential_digest", flat=True)
    IntegrationRevokedDevice.objects.bulk_create([
        IntegrationRevokedDevice(api_key=key, credential_digest=digest, forget_after=now + timedelta(days=7))
        for digest in digests
    ])
    devices.delete()


def update_state(request, key, operation):
    with transaction.atomic():
        key = IntegrationApiKey.objects.select_for_update().get(pk=key.pk)
        if key.revoked_at is not None:
            if operation == "delete":
                return
            raise ValidationError("A deleted or revoked key cannot be changed.")
        now = timezone.now()
        if operation == "enable" and key.expires_at is not None and key.expires_at <= now:
            raise ValidationError("An expired key cannot be enabled.")
        if operation == "delete":
            key.revoked_at = now
            key.save(update_fields=["revoked_at"])
            IntegrationApiKeySecret.objects.filter(api_key=key).delete()
            _revoke_device_access(request, key, now)
            action = "key_deleted"
        else:
            disabled = operation == "disable"
            if disabled == (key.disabled_at is not None):
                return
            key.disabled_at = now if disabled else None
            key.save(update_fields=["disabled_at"])
            if disabled:
                _revoke_device_access(request, key, now)
            action = "key_disabled" if disabled else "key_enabled"
        record_event(request, key, action, status_code=204, endpoint="/api/v1/agent-integration/keys/{key_id}/")
