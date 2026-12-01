"""Dependency-free, local WebSocket event-loop probe and runtime watchdog."""

from __future__ import annotations

import argparse
import logging
import signal
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn

PROBE_PATH = "/_internal/ws-live"
PROBE_BODY = b"ws-ok\n"
PROBE_TIMEOUT = 2.0
PROBE_INTERVAL = 15.0
FAILURE_WINDOW = 120.0
MAX_RESPONSE_BYTES = 4096

logger = logging.getLogger("ws-watchdog")


async def liveness(
    scope: dict[str, Any],
    receive: Callable[[], Awaitable[dict[str, Any]]],
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    """Respond on the WS loop without Django middleware or external services."""
    client = scope.get("client")
    healthy = (
        scope.get("path") == PROBE_PATH
        and scope.get("method") == "GET"
        and client is not None
        and client[0] in ("127.0.0.1", "::1")
    )
    body = PROBE_BODY if healthy else b"Not found\n"
    await send(
        {
            "type": "http.response.start",
            "status": 200 if healthy else 404,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def probe(port: int, *, timeout: float = PROBE_TIMEOUT) -> bool:
    """Use one total deadline, a bounded response and no proxy/DNS/redirects."""
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise TimeoutError("WebSocket probe deadline exceeded")
        return budget

    request = (
        f"GET {PROBE_PATH} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(remaining())
            connection.connect(("127.0.0.1", port))
            connection.settimeout(remaining())
            connection.sendall(request)
            response = b""
            while len(response) < MAX_RESPONSE_BYTES:
                connection.settimeout(remaining())
                chunk = connection.recv(MAX_RESPONSE_BYTES - len(response))
                if not chunk:
                    return False
                response += chunk
                if b"\r\n\r\n" not in response:
                    continue
                head, body = response.split(b"\r\n\r\n", 1)
                lines = head.split(b"\r\n")
                if lines[0].split()[:2] not in (
                    [b"HTTP/1.1", b"200"],
                    [b"HTTP/1.0", b"200"],
                ):
                    return False
                headers = [line.lower().split(b":", 1) for line in lines[1:]]
                lengths = [
                    value.strip()
                    for name, value in headers
                    if name == b"content-length"
                ]
                if lengths != [str(len(PROBE_BODY)).encode("ascii")] or any(
                    name == b"transfer-encoding" for name, _ in headers
                ):
                    return False
                if len(body) >= len(PROBE_BODY):
                    return body == PROBE_BODY and time.monotonic() < deadline
    except (OSError, ValueError):
        return False
    return False


def watch(
    port: int,
    stop: threading.Event,
    *,
    interval: float = PROBE_INTERVAL,
    failure_window: float = FAILURE_WINDOW,
) -> int:
    """Exit unsuccessfully only after repeated, sustained probe failures."""
    failed_since: float | None = None
    failures = 0
    while not stop.is_set():
        healthy = probe(port)
        if stop.is_set():
            break
        now = time.monotonic()
        if healthy:
            if failed_since is not None:
                logger.info("WebSocket event loop is responding again")
            failed_since = None
            failures = 0
        else:
            failures += 1
            if failed_since is None:
                failed_since = now
                logger.warning("WebSocket event loop probe failed; awaiting recovery")
            # A delayed supervisor must not restart after just one failed check.
            if failures >= 3 and now - failed_since >= failure_window:
                logger.error(
                    "WebSocket event loop unresponsive for %.1fs (%d failed probes); "
                    "requesting API stack restart",
                    now - failed_since,
                    failures,
                )
                return 1
        # No catch-up probes after CPU starvation or a VM pause.
        stop.wait(interval)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    logging.basicConfig(level=logging.INFO, format="[ws-watchdog] %(message)s")
    stop = threading.Event()

    def request_stop(_sig: int, _frame: Any) -> NoReturn:
        # This standalone process owns no business work. Exit without taking
        # Event's lock: the signal may have interrupted wait() while it held it.
        # SystemExit also unwinds an in-flight probe's socket context manager.
        raise SystemExit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, request_stop)
    return watch(args.port, stop)


if __name__ == "__main__":
    raise SystemExit(main())
