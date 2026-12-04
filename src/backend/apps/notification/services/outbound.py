"""Bound untrusted channel destinations without restricting trusted admin endpoints.

Own-scoped members may configure channels, but must not use the control plane as
an internal-network HTTP/SMTP proxy. Resolve and pin public addresses at connect
time; disable HTTP redirects and environment proxies for these channels.
"""

import ipaddress
import smtplib
import socket
from http.client import HTTPConnection, HTTPSConnection
from typing import Any
from urllib import request as urlrequest
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.mail.backends.smtp import EmailBackend

from apps.iam.query_authorization import request_authorization
from apps.notification.exceptions import ChannelConfigError
from common.extension_spi import get_authz_provider
from common.resource_scope import ResourceScope


def request_requires_public_endpoints(request: Any) -> bool:
    if get_authz_provider() is None:
        return False
    context = request_authorization(request)
    return not (
        context and context.valid and context.has_organization_resource_scope()
    )


def configuration_requires_public_endpoints(request: Any, channel: Any = None) -> bool:
    """Use the full replacement's writer and live Owner, not the old config."""
    return request_requires_public_endpoints(request) or (
        channel is not None and owner_requires_public_endpoints(channel)
    )


def requires_public_endpoints(channel: Any) -> bool:
    if getattr(channel, "public_endpoints_only", False):
        return True
    override = getattr(channel, "_hfl_public_endpoints_only", None)
    if override is not None:
        return override
    return owner_requires_public_endpoints(channel)


def owner_requires_public_endpoints(channel: Any) -> bool:
    """Ownership can restrict egress further, never trust a configuration writer."""
    provider = get_authz_provider()
    if provider is None or channel.owner_scope == ResourceScope.PLATFORM:
        return False
    owner_lookup = getattr(provider, "get_resource_owner_id", None)
    factory = getattr(provider, "authorization_context", None)
    if not callable(owner_lookup) or not callable(factory) or not channel.pk:
        return True
    owner_id = owner_lookup(
        organization_id=channel.organization_id,
        resource_type="notification_channel",
        resource_id=channel.pk,
    )
    user = get_user_model().objects.filter(pk=owner_id, is_active=True).first()
    if user is None:
        return True
    context = factory(user, channel.organization.key)
    return not (
        context and context.valid and context.has_organization_resource_scope()
    )


def _validate_host(host: str) -> None:
    host = str(host or "").strip().rstrip(".")
    if not host or host.lower() == "localhost" or host.lower().endswith(".localhost"):
        raise ChannelConfigError("Self-service channels require public network destinations.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if not address.is_global:
        raise ChannelConfigError("Self-service channels require public network destinations.")


def validate_public_config(channel_type: str, config: dict) -> None:
    """Check syntax/literal addresses on save; DNS is rechecked on actual sends."""
    if channel_type == "email":
        if config.get("smtp_host"):
            _validate_host(config["smtp_host"])
        return
    url = str(
        config.get("url") or config.get("webhook_url") or config.get("endpoint")
        or config.get("api_url") or ""
    ).strip()
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
        ):
            raise ValueError
        _ = parsed.port
        _validate_host(parsed.hostname)
    except ValueError as exc:
        raise ChannelConfigError("A valid HTTP or HTTPS notification URL is required.") from exc


def public_connection(
    address: tuple[str, int],
    timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    """Validate every DNS answer and connect to that exact sockaddr, never re-resolve."""
    host, port = address
    _validate_host(host)
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ChannelConfigError("The notification destination could not be resolved.")
    for _family, _kind, _proto, _name, sockaddr in addresses:
        _validate_host(sockaddr[0])
    last_error = None
    for family, kind, proto, _name, sockaddr in addresses:
        sock = socket.socket(family, kind, proto)
        connected = False
        try:
            sock.settimeout(
                socket.getdefaulttimeout()
                if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout
            )
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            connected = True
            return sock
        except OSError as exc:
            last_error = exc
        finally:
            if not connected:
                sock.close()
    raise OSError("The notification destination could not be reached.") from last_error


class _PublicHTTPConnection(HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = public_connection


class _PublicHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = public_connection


class _PublicHTTPHandler(urlrequest.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_PublicHTTPConnection, request)


class _PublicHTTPSHandler(urlrequest.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(
            _PublicHTTPSConnection, request,
            context=self._context,
        )


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()
        raise ChannelConfigError("Self-service notification endpoints must not redirect.")


def public_urlopen(request: urlrequest.Request, *, timeout: float) -> Any:
    validate_public_config("webhook", {"url": request.full_url})
    return urlrequest.build_opener(
        urlrequest.ProxyHandler({}),
        _PublicHTTPHandler(), _PublicHTTPSHandler(), _NoRedirect(),
    ).open(request, timeout=timeout)


class _PublicSMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return public_connection((host, port), timeout, self.source_address)


class _PublicSMTPSSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        sock = public_connection((host, port), timeout, self.source_address)
        try:
            return self.context.wrap_socket(sock, server_hostname=host)
        except Exception:
            sock.close()
            raise


class PublicSMTPBackend(EmailBackend):
    @property
    def connection_class(self):
        return _PublicSMTPSSL if self.use_ssl else _PublicSMTP
