"""Untrusted notification endpoints cannot reach the control-plane network."""

import socket
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.request import Request

from django.test import SimpleTestCase

from apps.notification.exceptions import ChannelConfigError
from apps.notification.services.outbound import (
    _NoRedirect, _PublicHTTPSConnection, _PublicSMTP, _PublicSMTPSSL,
    public_connection, public_urlopen, request_requires_public_endpoints,
    requires_public_endpoints, validate_public_config,
)


class PublicNotificationEndpointTests(SimpleTestCase):
    def test_unsafe_literal_urls_and_smtp_hosts_are_rejected(self):
        for url in (
            "http://127.0.0.1/private", "http://169.254.169.254/latest/meta-data",
            "http://[::1]/", "http://10.0.0.1/", "http://localhost/",
            "http://test.localhost/", "file:///etc/passwd",
            "http://user:password@example.com/", "https://example.com:invalid/",
        ):
            with self.subTest(url=url), self.assertRaises(ChannelConfigError):
                validate_public_config("webhook", {"url": url})
        for host in ("127.0.0.1", "10.0.0.1", "::1", "localhost"):
            with self.subTest(host=host), self.assertRaises(ChannelConfigError):
                validate_public_config("email", {"smtp_host": host})
        validate_public_config("email", {"to_emails": ["user@example.com"]})
        validate_public_config("webhook", {"url": "https://example.com/hook"})

    def test_mixed_or_private_dns_answers_are_rejected_before_connect(self):
        with (
            patch("apps.notification.services.outbound.socket.getaddrinfo") as dns,
            patch("apps.notification.services.outbound.socket.socket") as create_socket,
        ):
            for addresses in (
                ["10.0.0.1"], ["93.184.216.34", "127.0.0.1"],
                ["169.254.169.254"], ["::1"],
            ):
                dns.return_value = [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
                    for address in addresses
                ]
                with self.subTest(addresses=addresses), self.assertRaises(ChannelConfigError):
                    public_connection(("example.com", 443), 5)
            create_socket.assert_not_called()

    def test_connection_pins_the_validated_dns_address(self):
        with (
            patch("apps.notification.services.outbound.socket.getaddrinfo") as dns,
            patch("apps.notification.services.outbound.socket.socket") as create_socket,
        ):
            dns.return_value = [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            ]
            sock = public_connection(("example.com", 443), 5)
            dns.assert_called_once_with("example.com", 443, type=socket.SOCK_STREAM)
            sock.connect.assert_called_once_with(("93.184.216.34", 443))
            sock.settimeout.assert_called_once_with(5)
            self.assertIs(sock, create_socket.return_value)

    def test_https_and_smtp_use_the_public_connection_with_hostname_tls(self):
        self.assertIs(_PublicHTTPSConnection("example.com")._create_connection, public_connection)
        with patch("apps.notification.services.outbound.public_connection") as connect:
            smtp = _PublicSMTP()
            smtp._get_socket("smtp.example.com", 587, 5)
            connect.assert_called_once_with(("smtp.example.com", 587), 5, None)
            context = MagicMock()
            smtp_ssl = _PublicSMTPSSL(context=context)
            smtp_ssl._get_socket("smtp.example.com", 465, 5)
            context.wrap_socket.assert_called_once_with(
                connect.return_value, server_hostname="smtp.example.com",
            )

    def test_self_service_http_disables_redirects_and_environment_proxies(self):
        with patch("apps.notification.services.outbound.urlrequest.build_opener") as builder:
            request = Request("https://example.com/hook", data=b"test")
            public_urlopen(request, timeout=5)
            handlers = builder.call_args.args
            self.assertEqual(handlers[0].proxies, {})
            self.assertTrue(any(isinstance(handler, _NoRedirect) for handler in handlers))
            builder.return_value.open.assert_called_once_with(request, timeout=5)
        response = MagicMock()
        with self.assertRaises(ChannelConfigError):
            _NoRedirect().redirect_request(
                request, response, 302, "", {}, "http://127.0.0.1/private",
            )
        response.close.assert_called_once()

    def test_self_service_webhook_bounds_response_size(self):
        from apps.notification.channels.webhook import WebhookChannel
        from apps.notification.models import NotificationChannel, NotificationDelivery

        channel = NotificationChannel(
            channel_type="webhook", config={"url": "https://example.com/hook"},
        )
        channel._hfl_public_endpoints_only = True
        response = MagicMock(status=200)
        response.read.return_value = b"x" * 65537
        with patch(
            "apps.notification.channels.webhook.public_urlopen",
        ) as opener:
            opener.return_value.__enter__.return_value = response
            with self.assertRaises(ChannelConfigError):
                WebhookChannel().send(
                    channel=channel, delivery=NotificationDelivery(payload={}),
                )
            response.read.assert_called_once_with(65537)

    def test_runtime_policy_uses_current_owner_scope_not_role_names(self):
        channel = SimpleNamespace(
            pk=1, organization_id=7, organization=SimpleNamespace(key="org"),
            owner_scope="organization",
        )
        context = SimpleNamespace(valid=True, has_organization_resource_scope=lambda: False)
        provider = MagicMock()
        provider.get_resource_owner_id.return_value = 42
        provider.authorization_context.return_value = context
        with (
            patch("apps.notification.services.outbound.get_authz_provider", return_value=provider),
            patch("apps.notification.services.outbound.get_user_model") as users,
        ):
            self.assertTrue(requires_public_endpoints(channel))
            provider.get_resource_owner_id.assert_called_once_with(
                organization_id=7, resource_type="notification_channel", resource_id=1,
            )
            context.has_organization_resource_scope = lambda: True
            self.assertFalse(requires_public_endpoints(channel))
            users.return_value.objects.filter.return_value.first.return_value = None
            self.assertTrue(requires_public_endpoints(channel))

    def test_community_and_platform_channels_keep_existing_network_behavior(self):
        with patch("apps.notification.services.outbound.get_authz_provider", return_value=None):
            self.assertFalse(requires_public_endpoints(SimpleNamespace()))
            self.assertFalse(request_requires_public_endpoints(SimpleNamespace()))
        with patch("apps.notification.services.outbound.get_authz_provider", return_value=object()):
            self.assertFalse(requires_public_endpoints(SimpleNamespace(owner_scope="platform")))

    def test_persisted_writer_restriction_survives_adaptation_and_override(self):
        from apps.notification.models import NotificationChannel
        from apps.notification.services.internal.dispatcher import _channel_for_delivery

        channel = NotificationChannel(
            owner_scope="platform", channel_type="wecom",
            config={"url": "https://example.com/hook"}, public_endpoints_only=True,
        )
        channel._hfl_public_endpoints_only = False
        converted = _channel_for_delivery(channel)
        self.assertEqual(converted.owner_scope, "platform")
        self.assertTrue(converted.public_endpoints_only)
        self.assertTrue(requires_public_endpoints(converted))
        channel.public_endpoints_only = False
        channel._hfl_public_endpoints_only = True
        self.assertTrue(requires_public_endpoints(_channel_for_delivery(channel)))
