"""Daphne launcher with monotonic timers installed before reactor construction."""

from __future__ import annotations

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from project.ws_health import PROBE_PATH


def install_reactor() -> asyncio.AbstractEventLoop:
    """Keep Twisted deadlines and asyncio scheduling on the same clock."""
    if "twisted.internet.reactor" in sys.modules:
        raise RuntimeError("WebSocket reactor must be installed by project.ws_server")

    from twisted.internet.asyncioreactor import AsyncioSelectorReactor
    from twisted.internet.main import installReactor

    class MonotonicReactor(AsyncioSelectorReactor):
        def seconds(self) -> float:
            return self._asyncioEventloop.time()

    loop = asyncio.new_event_loop()
    try:
        if "ASGI_THREADS" in os.environ:
            loop.set_default_executor(
                ThreadPoolExecutor(max_workers=int(os.environ["ASGI_THREADS"]))
            )
        asyncio.set_event_loop(loop)
        installReactor(MonotonicReactor(loop))
    except BaseException:
        loop.close()
        raise
    return loop


def run_daphne() -> None:
    # Importing daphne.cli installs a reactor, so this must follow install_reactor.
    from daphne.cli import CommandLineInterface
    from daphne.server import Server

    class ProbeQuietServer(Server):
        def log_action(
            self, protocol: str, action: str, details: dict[str, Any]
        ) -> None:
            if (
                protocol == "http"
                and action == "complete"
                and details.get("path") == PROBE_PATH
                and details.get("method") == "GET"
                and details.get("status") == 200
            ):
                return
            super().log_action(protocol, action, details)

    class WebSocketCLI(CommandLineInterface):
        server_class = ProbeQuietServer

    WebSocketCLI.entrypoint()


def main() -> None:
    loop = install_reactor()
    try:
        run_daphne()
    finally:
        loop.close()
        asyncio.set_event_loop(None)


if __name__ == "__main__":
    main()
