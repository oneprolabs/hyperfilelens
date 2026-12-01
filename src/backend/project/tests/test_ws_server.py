"""Isolated reactor initialization, timer rollback and real Daphne regressions."""

from __future__ import annotations

import base64
import hashlib
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from project import ws_health

BACKEND = Path(__file__).resolve().parents[2]


def run_isolated(source, *, env=None):
    environment = {**os.environ, "PYTHONPATH": str(BACKEND), **(env or {})}
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        env=environment,
        text=True,
        capture_output=True,
        timeout=15,
    )
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result


class ReactorTests(unittest.TestCase):
    def test_installs_before_daphne_and_preserves_loop_and_executor(self):
        run_isolated(
            """
            import asyncio, sys
            from project.ws_server import install_reactor
            loop = install_reactor()
            from twisted.internet import reactor
            assert reactor._asyncioEventloop is loop
            assert abs(reactor.seconds() - loop.time()) < .1
            assert loop._default_executor._max_workers == 3
            from daphne.server import reactor as used_reactor
            assert used_reactor is reactor
            assert asyncio.get_event_loop() is loop
            assert "django" not in sys.modules
            loop.close()
            """,
            env={"ASGI_THREADS": "3"},
        )

    def test_rejects_a_preinstalled_reactor(self):
        run_isolated(
            """
            from twisted.internet import reactor
            from project.ws_server import install_reactor
            try:
                install_reactor()
            except RuntimeError:
                pass
            else:
                raise AssertionError("must not replace a reactor with existing timers")
            """
        )

    def test_wall_clock_rollback_repro_and_monotonic_fix(self):
        run_isolated(
            """
            import asyncio
            from project.ws_server import install_reactor
            loop = install_reactor()
            from twisted.internet import reactor
            from twisted.internet.asyncioreactor import AsyncioSelectorReactor
            old_loop = asyncio.new_event_loop()
            old = AsyncioSelectorReactor(old_loop)
            wall = [1000.]
            mono = [1000.]
            old.seconds = lambda: wall[0]
            loop.time = lambda: mono[0]

            def exercise(r):
                calls = []
                def tick():
                    wall[0] = 1000.  # Rollback during a due callback.
                    calls.append(1)
                    if len(calls) < 5:
                        r.callLater(2, tick)
                r.callLater(0, tick)
                wall[0] += 28800
                r.runUntilCurrent()
                return calls

            assert len(exercise(old)) == 5  # Bounded reproduction of the defect.
            calls = exercise(reactor)
            assert len(calls) == 1
            wall[0] += 28800
            reactor.runUntilCurrent()
            assert len(calls) == 1
            wall[0] -= 28800
            mono[0] += 2
            reactor.runUntilCurrent()
            assert len(calls) == 2
            for r in (old, reactor):
                for dc in r.getDelayedCalls():
                    dc.cancel()
            old_loop.close()
            loop.close()
            """
        )

    def test_timer_cancel_reset_delay_and_real_execution(self):
        run_isolated(
            """
            from project.ws_server import install_reactor
            loop = install_reactor()
            from twisted.internet import reactor
            calls = []
            canceled = reactor.callLater(0, calls.append, "canceled")
            canceled.cancel()
            reset = reactor.callLater(10, calls.append, "reset")
            reset.reset(.01)
            delayed = reactor.callLater(0, calls.append, "delayed")
            delayed.delay(.03)
            reactor.callLater(.06, loop.stop)
            loop.run_forever()
            assert calls == ["reset", "delayed"], calls
            loop.close()
            """
        )

    def test_cli_arguments_remain_supported(self):
        result = subprocess.run(
            [sys.executable, "-m", "project.ws_server", "--help"],
            env={**os.environ, "PYTHONPATH": str(BACKEND)},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--ping-interval", result.stdout)
        self.assertIn("--application-close-timeout", result.stdout)


class RealDaphneTests(unittest.TestCase):
    def setUp(self):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.port = reservation.getsockname()[1]
        self.output = tempfile.TemporaryFile()
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "project.ws_server",
                "-b",
                "127.0.0.1",
                "-p",
                str(self.port),
                "--application-close-timeout",
                "1",
                "project.tests.test_ws_health:test_application",
            ],
            env={**os.environ, "PYTHONPATH": str(BACKEND), "ASGI_THREADS": "2"},
            stdout=self.output,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if ws_health.probe(self.port, timeout=0.2):
                    return
                if self.process.poll() is not None:
                    break
                time.sleep(0.05)
            self.fail("Daphne did not become ready: " + self.read_output())
        except BaseException:
            self.tearDown()
            raise

    def read_output(self):
        self.output.seek(0)
        return self.output.read().decode(errors="replace")

    def tearDown(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.output.close()

    def test_probe_and_sigterm_work_without_logging_successful_probes(self):
        for _ in range(3):
            self.assertTrue(ws_health.probe(self.port))
        with socket.create_connection(
            ("127.0.0.1", self.port), timeout=2
        ) as connection:
            connection.sendall(
                b"GET /other HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            )
            self.assertIn(b"404", connection.recv(1024))
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.process.wait(timeout=5), 0)
        output = self.read_output()
        self.assertNotIn(f"GET {ws_health.PROBE_PATH}", output)
        self.assertIn("GET /other", output)

    def test_websocket_upgrade_and_echo_remain_compatible(self):
        with socket.create_connection(
            ("127.0.0.1", self.port), timeout=2
        ) as connection:
            key = base64.b64encode(b"0123456789abcdef")
            connection.sendall(
                b"GET /agent HTTP/1.1\r\nHost: localhost\r\n"
                b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Key: " + key + b"\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            response = b""
            while b"\r\n\r\n" not in response:
                response += connection.recv(1024)
            self.assertIn(b"101", response)
            accept = base64.b64encode(
                hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
            )
            self.assertIn(accept, response)
            message = b"hello"
            mask = b"abcd"
            connection.sendall(
                b"\x81\x85"
                + mask
                + bytes(byte ^ mask[i % 4] for i, byte in enumerate(message))
            )
            echoed = b""
            while len(echoed) < 7:
                echoed += connection.recv(7 - len(echoed))
            self.assertEqual(echoed, b"\x81\x05hello")
        self.assertTrue(ws_health.probe(self.port))

    def test_stuck_loop_is_detected_even_though_tcp_connect_still_succeeds(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as trigger:
            trigger.sendall(b"GET /test/hang HTTP/1.1\r\nHost: localhost\r\n\r\n")
            time.sleep(0.1)
            with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                pass
            start = time.monotonic()
            self.assertFalse(ws_health.probe(self.port, timeout=0.15))
            self.assertLess(time.monotonic() - start, 1)
