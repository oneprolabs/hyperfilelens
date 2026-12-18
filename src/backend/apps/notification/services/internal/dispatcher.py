"""Route deliveries to channel adapters."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from apps.notification.channels import EmailChannel, SmsChannel, WebhookChannel
from apps.notification.channels.webhook import webhook_url
from apps.notification.constants import ChannelType
from apps.notification.exceptions import ChannelError
from apps.notification.models import NotificationChannel, NotificationDelivery
from apps.notification.services.personal_webhook import (
    AGENT_KEY,
    personal_webhook_owner,
    personal_webhook_target,
    send_personal_webhook,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryAttemptResult:
    delivery: NotificationDelivery
    ok: bool
    error: str = ""


def _adapter_for(channel_type: str) -> EmailChannel | SmsChannel | WebhookChannel:
    if channel_type == ChannelType.EMAIL:
        return EmailChannel()
    if channel_type == ChannelType.SMS:
        return SmsChannel()
    if channel_type in (ChannelType.WEBHOOK, ChannelType.DINGTALK, ChannelType.WECOM):
        return WebhookChannel()
    raise ChannelError(f"unsupported channel_type: {channel_type}")


def _channel_for_delivery(channel: NotificationChannel) -> NotificationChannel:
    if channel.channel_type == ChannelType.WEBHOOK:
        return channel
    if channel.channel_type in (ChannelType.DINGTALK, ChannelType.WECOM):
        cfg = dict(channel.config or {})
        cfg["url"] = webhook_url(cfg)
        cfg["webhook_platform"] = channel.channel_type
        converted = NotificationChannel(
            id=channel.pk,
            organization_id=channel.organization_id,
            owner_scope=channel.owner_scope,
            public_endpoints_only=channel.public_endpoints_only,
            name=channel.name,
            channel_type=ChannelType.WEBHOOK,
            config=cfg,
            is_active=channel.is_active,
        )
        if hasattr(channel, "_hfl_public_endpoints_only"):
            converted._hfl_public_endpoints_only = channel._hfl_public_endpoints_only
        return converted
    return channel


def attempt_delivery(*, delivery: NotificationDelivery) -> DeliveryAttemptResult:
    channel = delivery.channel
    config = channel.config or {}
    personal = AGENT_KEY in config
    if personal:
        if transaction.get_connection().in_atomic_block:
            raise ChannelError("Personal Webhook delivery requires a committed notification.")
        claimed = NotificationDelivery.objects.filter(
            pk=delivery.pk, status=NotificationDelivery.Status.PENDING,
        ).update(status=NotificationDelivery.Status.SENDING, attempt_started_at=timezone.now())
        if not claimed:
            delivery.refresh_from_db(fields=["status", "error"])
            return DeliveryAttemptResult(
                delivery=delivery, ok=delivery.status == NotificationDelivery.Status.SENT,
                error=delivery.error or "The notification has already been claimed.",
            )
    try:
        from apps.alert.services.internal.delivery_access import can_deliver_notification

        if not can_deliver_notification(delivery):
            raise ChannelError("Alert delivery is no longer authorized.")
        if personal:
            target = personal_webhook_target(channel.channel_type, config)
            if not target or not config[AGENT_KEY] or channel.organization_id != delivery.organization_id:
                raise ChannelError("Personal Agent Webhook delivery is unavailable.")
            if not NotificationChannel.objects.filter(
                pk=channel.pk, organization_id=channel.organization_id, channel_type=channel.channel_type,
                config=config, is_active=True,
            ).exists():
                raise ChannelError("The Personal Webhook channel changed before delivery.")
            send_personal_webhook(
                organization_id=channel.organization_id,
                owner_id=personal_webhook_owner(channel.organization_id, channel),
                config=config, target=target, agent_id=config[AGENT_KEY],
                payload={
                    "event_type": delivery.event_type,
                    "delivery_id": delivery.pk,
                    "organization_id": delivery.organization_id,
                    "created_at": delivery.created_at.isoformat(),
                    "payload": delivery.payload or {},
                },
            )
        else:
            adapter = _adapter_for(channel.channel_type)
            adapter.send(channel=_channel_for_delivery(channel), delivery=delivery)
        delivery.status = NotificationDelivery.Status.SENT
        delivery.error = ""
        delivery.sent_at = timezone.now()
        delivery.save(update_fields=["status", "error", "sent_at"])
        return DeliveryAttemptResult(delivery=delivery, ok=True)
    except Exception as exc:
        msg = str(exc)
        logger.warning("Notification delivery failed: %s", msg)
        delivery.status = NotificationDelivery.Status.FAILED
        delivery.error = msg[:2000]
        delivery.save(update_fields=["status", "error"])
        return DeliveryAttemptResult(delivery=delivery, ok=False, error=msg)
