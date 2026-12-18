"""Current integration identity and staged-upgrade fences for confirmed operations."""
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential, IntegrationOAuthGrant
from apps.agent_integration.services import oauth
from apps.iam.models import Membership
from apps.iam.services.request_access import assert_authenticated_request_allowed

MIGRATION = "0010_desktop_oauth"


class MigrationRequired(APIException):
    status_code = 503
    default_detail = "The integration operations database upgrade is pending; retry after the HFL upgrade completes."
    default_code = "integration_upgrade_pending"


def drafts_ready(request):
    if not hasattr(request, "_integration_drafts_ready"):
        request._integration_drafts_ready = MigrationRecorder.Migration.objects.filter(
            app="agent_integration", name=MIGRATION,
        ).exists()
    return request._integration_drafts_ready


def lock_identity(request):
    """Caller holds a transaction; lock key before an optional legacy device."""
    if isinstance(request.auth, IntegrationOAuthGrant):
        grant = IntegrationOAuthGrant.objects.select_for_update().filter(pk=request.auth.pk).first()
        if grant is None or not oauth.enabled() or not oauth.verify_grant(request, grant):
            raise PermissionDenied("The SaaS authorization is no longer active.")
        return grant, None
    now = timezone.now()
    key = IntegrationApiKey.objects.select_for_update().filter(
        pk=request.auth.pk, revoked_at__isnull=True, disabled_at__isnull=True,
    ).first()
    if (not key or (key.expires_at and key.expires_at <= now)
            or not key.user.is_active or not key.organization.is_active
            or not Membership.objects.filter(user_id=key.user_id, organization_id=key.organization_id, is_active=True).exists()):
        raise PermissionDenied("The integration key or account is no longer active.")
    device = None
    device_id = getattr(request, "integration_device_id", None)
    if device_id is not None:
        device = IntegrationDeviceCredential.objects.select_for_update().filter(
            pk=device_id, api_key_id=key.pk, expires_at__gt=now,
        ).first()
        if device is None:
            raise PermissionDenied("The legacy integration device is no longer active.")
    assert_authenticated_request_allowed(request, key.user)
    return key, device
