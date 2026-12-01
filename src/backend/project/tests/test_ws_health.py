"""The WS watchdog must stay cheap, bounded and independent of Django."""

from __future__ import annotations

import os
import selectors
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from project import ws_health


class ProbeApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def response(self, **overrides):
        scope = {
            "type": "http",
            "path": ws_health.PROBE_PATH,
            "method": "GET",
            "client": ("127.0.0.1", 1234),
        }
        scope.update(overrides)
        messages = []

        async def send(message):
            messages.append(message)

        async def receive():
            raise AssertionError("probe must not wait for a request body")

        await ws_health.liveness(scope, receive, send)
        return messages

    async def test_loopback_get_returns_fixed_bounded_response(self):
        for host in ("127.0.0.1", "::1"):
            messages = await self.response(client=(host, 1234))
            self.assertEqual(messages[0]["status"], 200)
            self.assertEqual(messages[1]["body"], ws_health.PROBE_BODY)
            self.assertIn((b"cache-control", b"no-store"), messages[0]["headers"])

    async def test_rejects_other_clients_methods_and_paths(self):
        for override in (
            {"client": ("192.168.1.2", 1234)},
            {"client": None},
            {"client": ("::ffff:192.168.1.2", 1234)},
            {"method": "POST"},
            {"method": "HEAD"},
            {"path": "/health/ready"},
            {
                "client": ("192.168.1.2", 1234),
                "headers": [(b"x-forwarded-for", b"127.0.0.1")],
            },
        ):
            with self.subTest(override=override):
                self.assertEqual((await self.response(**override))[0]["status"], 404)


@contextmanager
def local_server(handler):
    """One bounded test connection; never contacts a deployed environment."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        errors = []

        def serve():
            try:
                with listener.accept()[0] as connection:
                    connection.settimeout(2)
                    connection.recv(4096)
                    handler(connection)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The bounded client may intentionally give up first.
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            thread.join(timeout=3)
            if thread.is_alive():
                raise AssertionError("probe test server did not finish")
            if errors:
                raise errors[0]


def http_response(body=ws_health.PROBE_BODY, status=b"200 OK", extra=b""):
    return (
        b"HTTP/1.1 "
        + status
        + b"\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n"
        + extra
        + b"\r\n"
        + body
    )


class ProbeClientTests(unittest.TestCase):
    def test_fixed_response_succeeds_without_proxy(self):
        with local_server(
            lambda connection: connection.sendall(http_response())
        ) as port:
            with patch.dict(
                "os.environ",
                {"HTTP_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"},
            ):
                self.assertTrue(ws_health.probe(port))

    def test_rejects_wrong_body_status_redirect_and_malformed_headers(self):
        for response in (
            http_response(body=b"other\n"),
            http_response(status=b"503 Unavailable"),
            http_response(
                status=b"302 Found", extra=b"Location: http://example.test\r\n"
            ),
            http_response(extra=b"Content-Length: 6\r\n"),
            http_response(extra=b"Transfer-Encoding: chunked\r\n"),
            b"HTTP/1.1 200 OK\r\nMalformed\r\n\r\nws-ok\n",
            b"x" * (ws_health.MAX_RESPONSE_BYTES + 1),
            b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nws-",
        ):
            with self.subTest(response=response[:80]):
                with local_server(
                    lambda connection: connection.sendall(response)
                ) as port:
                    self.assertFalse(ws_health.probe(port))

    def test_partial_headers_and_body_are_supported(self):
        def send(connection):
            for part in (
                b"HTTP/1.1 200",
                b" OK\r\ncontent-length: 6\r\n",
                b"\r\nws",
                b"-ok\n",
            ):
                connection.sendall(part)
                time.sleep(0.01)

        with local_server(send) as port:
            self.assertTrue(ws_health.probe(port))

    def test_slow_trickle_cannot_extend_total_deadline(self):
        def send(connection):
            for byte in http_response():
                connection.sendall(bytes([byte]))
                time.sleep(0.02)

        with local_server(send) as port:
            start = time.monotonic()
            self.assertFalse(ws_health.probe(port, timeout=0.12))
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.5)

    def test_connected_socket_without_response_times_out(self):
        with local_server(lambda _connection: time.sleep(0.2)) as port:
            self.assertFalse(ws_health.probe(port, timeout=0.05))

    def test_connection_refused_is_a_failure(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            # Reserve the port without listening.
            self.assertFalse(ws_health.probe(listener.getsockname()[1]))


class WatchdogTests(unittest.TestCase):
    def run_watch(self, results, times, *, window=120):
        stop = Mock()
        stop.is_set.return_value = False
        with (
            patch.object(ws_health, "probe", side_effect=results) as probe,
            patch.object(
                ws_health,
                "time",
                SimpleNamespace(monotonic=Mock(side_effect=times)),
            ),
        ):
            result = ws_health.watch(8001, stop, failure_window=window)
        return result, probe, stop

    def test_defaults_are_low_frequency_and_do_not_start_django(self):
        self.assertEqual(ws_health.PROBE_INTERVAL, 15)
        self.assertEqual(ws_health.PROBE_TIMEOUT, 2)
        self.assertEqual(ws_health.FAILURE_WINDOW, 120)

    def test_repeated_failure_requires_full_window(self):
        result, probe, stop = self.run_watch(
            [False] * 9,
            list(range(0, 121, 15)),
        )
        self.assertEqual(result, 1)
        self.assertEqual(probe.call_count, 9)
        self.assertEqual(stop.wait.call_count, 8)
        stop.wait.assert_called_with(15)

    def test_success_discards_previous_failures(self):
        result, probe, _ = self.run_watch(
            [False, False, True, False, False, False],
            [0, 110, 115, 120, 230, 240],
        )
        self.assertEqual(result, 1)
        self.assertEqual(probe.call_count, 6)

    def test_one_long_scheduling_gap_does_not_replace_repeated_failures(self):
        result, probe, _ = self.run_watch(
            [False, False, False],
            [0, 1000, 1015],
        )
        self.assertEqual(result, 1)
        self.assertEqual(probe.call_count, 3)

    def test_normal_stop_does_not_report_probe_failure_as_restart(self):
        stop = threading.Event()

        def stopped_during_probe(_port):
            stop.set()
            return False

        with patch.object(ws_health, "probe", side_effect=stopped_during_probe):
            self.assertEqual(ws_health.watch(8001, stop), 0)

    def test_normal_wait_is_interruptible(self):
        stop = threading.Event()
        with patch.object(ws_health, "probe", return_value=True) as probe:
            thread = threading.Thread(target=ws_health.watch, args=(8001, stop))
            thread.start()
            try:
                deadline = time.monotonic() + 2
                while probe.call_count == 0 and time.monotonic() < deadline:
                    time.sleep(0.01)
                stop.set()
                thread.join(timeout=1)
                self.assertFalse(thread.is_alive())
                self.assertEqual(probe.call_count, 1)
            finally:
                stop.set()
                thread.join(timeout=2)


class WatchdogSignalTests(unittest.TestCase):
    def run_child(self, source, *, before_exit=None):
        """Run the actual CLI signal setup, without touching parent handlers."""
        process = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent(source)],
            env={
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            if before_exit is not None:
                before_exit(process)
            try:
                stdout, stderr = process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                self.fail("watchdog did not exit promptly after its stop signal")
            self.assertEqual(process.returncode, 0, stderr)
            self.assertNotIn("requesting API stack restart", stderr)
            return stdout
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=3)

    def test_signal_during_event_wait_lock_exits_without_deadlock(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=sig):
                stdout = self.run_child(
                    f"""
                    import os, signal, sys, threading
                    from project import ws_health
                    ws_health.probe = lambda port: True
                    delivered = False
                    def trace(frame, event, arg):
                        global delivered
                        if (not delivered and event == "line"
                            and frame.f_code is threading.Event.wait.__code__
                            and frame.f_locals["self"]._cond._lock.locked()):
                            delivered = True
                            print("signal-while-locked", flush=True)
                            os.kill(os.getpid(), {int(sig)})
                        return trace
                    sys.argv = ["ws-watchdog"]
                    sys.settrace(trace)
                    raise SystemExit(ws_health.main())
                    """
                )
                self.assertIn("signal-while-locked", stdout)

    def test_signal_interrupts_the_normal_fifteen_second_wait(self):
        source = """
            import sys, threading
            from project import ws_health
            ws_health.probe = lambda port: True
            original_wait = threading.Event.wait
            def waiting(self, timeout=None):
                print("waiting", flush=True)
                return original_wait(self, timeout)
            threading.Event.wait = waiting
            sys.argv = ["ws-watchdog"]
            raise SystemExit(ws_health.main())
        """
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=sig):

                def stop_when_waiting(process):
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        self.assertTrue(
                            selector.select(timeout=3), "watchdog not ready"
                        )
                    self.assertEqual(process.stdout.readline().strip(), "waiting")
                    process.send_signal(sig)

                self.run_child(source, before_exit=stop_when_waiting)

    def test_signal_during_probe_closes_socket_and_exits_successfully(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=sig):
                connected = threading.Event()
                disconnected = threading.Event()

                def wait_for_disconnect(connection):
                    connected.set()
                    while connection.recv(4096):
                        pass
                    disconnected.set()

                def stop_during_probe(process):
                    self.assertTrue(connected.wait(timeout=2), "probe did not connect")
                    process.send_signal(sig)

                with local_server(wait_for_disconnect) as port:
                    self.run_child(
                        f"""
                        import sys
                        from project import ws_health
                        sys.argv = ["ws-watchdog", "--port", "{port}"]
                        raise SystemExit(ws_health.main())
                        """,
                        before_exit=stop_during_probe,
                    )
                self.assertTrue(disconnected.is_set(), "probe socket was not closed")


async def test_application(scope, receive, send):
    """Real Daphne fixture: no Django, Redis, database or business tasks."""
    if scope["type"] == "http":
        if scope["path"] == "/test/hang":
            # Deliberately block only this isolated test process's event loop.
            time.sleep(60)
        await ws_health.liveness(scope, receive, send)
        return
    if scope["type"] == "websocket":
        while True:
            message = await receive()
            if message["type"] == "websocket.connect":
                await send({"type": "websocket.accept"})
            elif message["type"] == "websocket.receive":
                await send({"type": "websocket.send", "text": message["text"]})
            elif message["type"] == "websocket.disconnect":
                return


# This fixture is an ASGI callable, not a pytest test function.
test_application.__test__ = False
