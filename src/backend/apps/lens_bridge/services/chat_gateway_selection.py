"""Personal-only automatic routing; signed preview bindings are never grants."""

from __future__ import annotations

from typing import Any

from django.core import signing
from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import QuerySet
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.iam.organization_policy import resolve_organization_policy
from apps.iam.models import Organization
from apps.lens_bridge.models import LensGatewayLink, LensSessionLink
from apps.lens_bridge.services import gateway_readiness, platform_lens, provisioning
from apps.lens_bridge.services.gateway_execution import context_for_gateway_link
from apps.lens_bridge.services.gateway_ownership import PRIVATE_GATEWAY_SCOPES
from common.extension_spi import get_authz_provider
from common.errors import AppError

_SALT = "hfl.personal-chat-gateway.v1"
SELECTION_MAX_AGE = 2 * 60 * 60
UNAVAILABLE = "Chat processing is temporarily unavailable. Try again later or contact your administrator."
RESELECT_REQUIRED = "INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED"


def _reselect_error(detail: str) -> AppError:
    """A pre-create routing failure, never a business quota refusal."""
    return AppError(
        code=RESELECT_REQUIRED, status=409, title=UNAVAILABLE,
        diagnostic=detail,
    )


def _require_preparation_gateway(*, organization: Organization, link: LensGatewayLink) -> None:
    try:
        context_for_gateway_link(tenant_organization=organization, gateway_link=link)
    except ValidationError:
        raise _reselect_error(UNAVAILABLE) from None


def is_personal(organization: Organization) -> bool:
    return resolve_organization_policy(organization.pk).mode == "personal"


def _private_links(*, organization: Organization, user: AbstractBaseUser) -> QuerySet:
    provider = get_authz_provider()
    adapter = getattr(provider, "shared_chat_gateway_ids", None)
    if not callable(adapter):
        return LensGatewayLink.objects.none()
    return LensGatewayLink.objects.filter(
        organization=organization, gateway__organization=organization,
        scope__in=PRIVATE_GATEWAY_SCOPES,
        gateway_id__in=adapter(user=user, organization=organization),
        gateway__is_deleted=False, is_deleted=False,
        sl_lensnode_uuid__isnull=False,
    ).select_related("gateway")


def _candidate_links(*, organization: Organization, user: AbstractBaseUser) -> list[LensGatewayLink]:
    return [
        *platform_lens._platform_gateway_links(require_lensnode=True).filter(gateway__is_deleted=False),
        *_private_links(organization=organization, user=user),
    ]


def select_gateway(
    *, organization: Organization, user: AbstractBaseUser,
    analysis_type: str = "knowledge_qa",
) -> dict[str, Any]:
    """Resolve once before browsing; quota refusal never triggers a different route."""
    if not is_personal(organization):
        raise ValidationError("Automatic managed Chat routing is only available in Personal Edition.")
    from apps.lens_bridge.services.public_gateway_capacity import (
        bulk_public_gateway_used_bytes, public_gateway_capacity_limit_bytes,
    )

    ready = [
        link for link in _candidate_links(organization=organization, user=user)
        if gateway_readiness.gateway_runtime_state(link).get("copilot_eligible")
    ]
    loads = platform_lens._bulk_chat_load([link.pk for link in ready])
    public_ids = [link.pk for link in ready if link.scope == LensGatewayLink.GatewayScope.PLATFORM]
    usage = bulk_public_gateway_used_bytes(public_ids)
    available = []
    for link in ready:
        if loads.get(link.pk, 0) >= link.chat_prepare_concurrency + link.chat_queue_capacity:
            continue
        if link.scope == LensGatewayLink.GatewayScope.PLATFORM:
            cap = public_gateway_capacity_limit_bytes(gateway_link=link)
            used, unknown = usage.get(link.pk, (0, False))
            if cap is not None and (unknown or used >= cap):
                continue
        available.append(link)
    if not available:
        raise _reselect_error(UNAVAILABLE)
    # Cached task summaries are routing hints, not a product capability ceiling.
    # The live Assistant task validation remains authoritative at provisioning.
    link = min(available, key=lambda row: (
        analysis_type not in provisioning.analysis_types_for_gateway(row),
        loads.get(row.pk, 0),
        row.scope == LensGatewayLink.GatewayScope.PLATFORM,
        row.pk,
    ))
    _require_preparation_gateway(organization=organization, link=link)
    token = signing.dumps({
        "organization": organization.pk, "user": user.pk,
        "gateway": link.pk, "analysis_type": analysis_type,
    }, salt=_SALT, compress=True)
    return {
        "gateway_link_id": link.pk, "gateway_selection_token": token,
        "expires_in": SELECTION_MAX_AGE,
    }


def bound_gateway(
    *, organization: Organization, user: AbstractBaseUser, token: str | None,
    gateway_link_id: int | None = None, analysis_type: str | None = None,
) -> LensGatewayLink:
    """Every use rechecks publication, live grants, identity, and readiness."""
    try:
        data = signing.loads(token or "", salt=_SALT, max_age=SELECTION_MAX_AGE)
    except (signing.BadSignature, TypeError, ValueError):
        raise _reselect_error("The Chat preparation context expired or is invalid. Refresh and try again.") from None
    if (
        not isinstance(data, dict)
        or data.get("organization") != organization.pk or data.get("user") != user.pk
        or type(data.get("gateway")) is not int
        or (gateway_link_id is not None and data["gateway"] != gateway_link_id)
        or (analysis_type is not None and data.get("analysis_type") != analysis_type)
    ):
        raise PermissionDenied("Chat preparation context does not match this request.")
    link = next((
        row for row in _candidate_links(organization=organization, user=user)
        if row.pk == data["gateway"]
    ), None)
    if link is None:
        raise _reselect_error("The assigned Chat processing resource is no longer authorized.")
    _require_preparation_gateway(organization=organization, link=link)
    return link


def validate_preview_gateway(
    *, organization: Organization, user: AbstractBaseUser,
    gateway_link_id: int, token: str | None,
) -> None:
    # These readers also serve existing Knowledge Source management flows.
    # Those retain their resource checks; only managed Chat supplies a context.
    # New Personal Chat creation always requires the signed context separately.
    if token and is_personal(organization):
        bound_gateway(
            organization=organization, user=user, token=token,
            gateway_link_id=gateway_link_id,
        )


def require_auto(*, gateway_mode: str, gateway_link_id: int | None) -> None:
    if gateway_mode != LensSessionLink.GatewaySelectionMode.AUTO or gateway_link_id is not None:
        raise ValidationError("Personal Edition selects Chat processing resources automatically.")


def assert_execution_access(
    *, organization: Organization, user: AbstractBaseUser, gateway_link_id: int | None,
) -> None:
    """A bound Chat drains off-pool resources, but never outlives its Use grant."""
    if not is_personal(organization):
        return
    if gateway_link_id is None:
        raise ValidationError("The Chat processing resource is missing.")
    provider = get_authz_provider()
    factory = getattr(provider, "authorization_context", None)
    context = factory(user, organization.key) if callable(factory) else None
    if context is None or not context.valid or not context.has_action("backup_config", "insights.chats.use"):
        raise PermissionDenied("Chat use is no longer authorized.")
    if not context.fence_queryset(Organization.objects.filter(pk=organization.pk)).exists():
        raise PermissionDenied("Chat use is no longer authorized.")
    from apps.lens_bridge.services.insight_access import assert_insight_access

    assert_insight_access(organization=organization, user=user, gateway_link_id=gateway_link_id)
