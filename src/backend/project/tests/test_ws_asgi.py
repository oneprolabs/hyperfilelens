"""The internal HTTP probe must not replace or initialize business WS routes."""

from importlib import import_module
from unittest.mock import patch

from channels.sessions import CookieMiddleware
from django.test import SimpleTestCase

from project.ws_health import liveness


class WebSocketAsgiTests(SimpleTestCase):
    def test_probe_is_separate_from_unchanged_websocket_middleware(self):
        with (
            patch(
                "apps.node.services.internal.redis_store.clear_ws_instance_routes",
                return_value={},
            ),
            patch("apps.node.services.internal.redis_store.begin_ws_recovery_hold"),
            patch("apps.node.ws.lifecycle.ensure_ws_instance_keepalive_started"),
        ):
            module = import_module("project.asgi_ws")
            routes = module._build_application().application_mapping
        self.assertEqual(set(routes), {"http", "websocket"})
        self.assertIs(routes["http"], liveness)
        self.assertIsInstance(routes["websocket"], CookieMiddleware)
