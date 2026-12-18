"""Deliver opted-in Personal Edition webhooks using an account-owned Agent."""

import ipaddress
import json
import os
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.db import transaction

from apps.iam.organization_policy import resolve_organization_policy
from apps.iam.models import Membership
from apps.iam.resource_access import get_resource_owner_id
from apps.node.models import Node
from apps.node.services import run_agent_task_sync
from apps.node.services.capabilities import node_supports_capability
from apps.node.services.internal.redis_store import get_agent_session
from apps.notification.exceptions import ChannelConfigError, WebhookTestError
from common.resource_scope import ResourceScope


CAPABILITY = "personal_webhook_v1"
COMMAND = "notification.personal_webhook.send"
AGENT_KEY = "_personal_webhook_agent_id"
PRIVATE_RANGES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


def personal_webhook_target(channel_type, config):
    if channel_type != "webhook" or os.getenv("HFL_ENABLE_PERSONAL_WEBHOOK") != "1":
        return None
    target = str(config.get("url") or "").strip()
    try:
        parsed = urlsplit(target)
        address = ipaddress.ip_address(parsed.hostname or "")
        if not any(address in network for network in PRIVATE_RANGES):
            return None
        if (
            parsed.scheme not in {"http", "https"} or parsed.username is not None
            or "#" in target or "%" in (parsed.hostname or "") or parsed.port == 0
        ):
            return None
    except ValueError:
        return None
    return target


def validate_personal_webhook_config(config):
    if (
        str(config.get("method") or "POST").upper() != "POST"
        or any(config.get(key) for key in ("headers", "secret", "webhook_platform", "platform"))
    ):
        raise ChannelConfigError("Personal Agent Webhooks only support JSON POST without custom headers or signing secrets.")


def personal_webhook_owner(organization_id, channel=None):
    if channel is None or not channel.pk or not organization_id:
        return None
    if channel.owner_scope != ResourceScope.ORGANIZATION or channel.organization_id != organization_id:
        return None
    return get_resource_owner_id(
        organization_id=organization_id, resource_type="notification_channel", resource_id=channel.pk,
    )


def personal_webhook_for_request(request, organization_id, channel_type, config, channel=None):
    target = personal_webhook_target(channel_type, config)
    if not target or not organization_id:
        return None
    if resolve_organization_policy(organization_id, request=request).kind != "personal":
        return None
    if channel is not None and personal_webhook_owner(organization_id, channel) != request.user.pk:
        raise ChannelConfigError("Only the channel owner can configure its Personal Webhook Agent.")
    return target


def resolve_personal_webhook_agent(organization_id, owner_id, *, agent_id=None):
    if (
        not organization_id or not owner_id
        or resolve_organization_policy(organization_id).kind != "personal"
        or not get_user_model().objects.filter(pk=owner_id, is_active=True).exists()
        or not Membership.objects.filter(organization_id=organization_id, user_id=owner_id, is_active=True).exists()
    ):
        raise ChannelConfigError("Personal Agent Webhook delivery is unavailable for this account.")
    candidates = Node.objects.filter(
        organization_id=organization_id, scope=ResourceScope.ORGANIZATION,
        role=Node.Role.AGENT, installation_mode__in=(Node.InstallationMode.USER, Node.InstallationMode.USER_CONTINUOUS),
        status=Node.Status.ACTIVE,
    ).order_by("pk")
    if agent_id is not None:
        candidates = candidates.filter(pk=agent_id)
    agents = [
        node for node in candidates
        if node_supports_capability(node, CAPABILITY)
        and get_resource_owner_id(organization_id=organization_id, resource_type="node", resource_id=node.pk) == owner_id
    ]
    if len(agents) != 1:
        raise ChannelConfigError("Configure exactly one of your own Personal Agents for Webhook delivery.")
    node = agents[0]
    session = get_agent_session(agent_id=node.pk)
    if (
        not session or node.availability != Node.Availability.ONLINE
        or not isinstance(node.metadata, dict)
        or node.metadata.get("inventory_capabilities_session_id") != session
    ):
        raise ChannelConfigError("The Personal Webhook Agent is offline or not ready.")
    return node


def send_personal_webhook(*, organization_id, owner_id, config, target, payload, agent_id=None):
    validate_personal_webhook_config(config)
    if transaction.get_connection().in_atomic_block:
        raise ChannelConfigError("Personal Webhook delivery cannot start before the database transaction commits.")
    node = resolve_personal_webhook_agent(organization_id, owner_id, agent_id=agent_id)
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    if len(body.encode("utf-8")) > 64 * 1024:
        raise ChannelConfigError("The Personal Webhook payload exceeds the size limit.")
    outcome = run_agent_task_sync(
        organization_id=organization_id, node_id=node.pk, kind=COMMAND,
        payload={"url": target, "body": body}, persisted_payload={}, wait_timeout_seconds=12,
    )
    if not outcome.ok:
        message = (
            "The Personal Webhook Agent did not confirm delivery in time."
            if outcome.timed_out else "The Personal Webhook Agent could not deliver to its configured address."
        )
        raise WebhookTestError("NOTIFICATION.PERSONAL_WEBHOOK_FAILED", message, "")
