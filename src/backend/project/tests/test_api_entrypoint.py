"""Exercise the real API shell supervisor with isolated child executables."""

from __future__ import annotations

import json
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

ROOT = Path(__file__).resolve().parents[4]
ENTRYPOINT = ROOT / "deploy/docker/backend-entrypoint.sh"

# No service, Docker container, database or Redis is started by these fixtures.
CHILD = r"""
import os, signal, sys, time
from pathlib import Path
state = Path(os.environ["CHILD_STATE"])
mode = Path(sys.argv[0]).name
if mode == "python":
    if sys.argv[1:3] == ["-m", "project.ws_server"]:
        mode = "daphne"
    elif sys.argv[1:3] == ["-m", "project.ws_health"]:
        mode = "watchdog"
    elif sys.argv[1:3] == ["manage.py", "ws_recovery_gate"]:
        if os.getenv("GATE_FAIL") == "1":
            sys.exit(1)
        deadline = time.monotonic() + 5
        if os.getenv("REAL_WS") == "1":
            from project.ws_health import probe
            while time.monotonic() < deadline:
                if probe(int(os.environ["WS_BIND_PORT"]), timeout=.1):
                    sys.exit(0)
                time.sleep(.02)
            sys.exit(1)
        while not (state / "daphne").exists() and time.monotonic() < deadline:
            time.sleep(.01)
        sys.exit(0)
    else:
        sys.exit(98)

def stopping(sig, frame):
    (state / (mode + ".term")).write_text("term")
    if mode == "daphne" and os.getenv("DAPHNE_IGNORE_TERM") == "1":
        return
    time.sleep(.05)
    sys.exit(0)

signal.signal(signal.SIGTERM, stopping)
signal.signal(signal.SIGINT, stopping)
(state / mode).write_text(str(os.getpid()))
if os.getenv("REAL_WS") == "1" and mode == "daphne":
    os.execv(sys.executable, [
        sys.executable, "-m", "project.ws_server", "-b", "127.0.0.1",
        "-p", os.environ["WS_BIND_PORT"],
        "project.tests.test_ws_health:test_application",
    ])
if os.getenv("REAL_WS") == "1" and mode == "watchdog":
    if os.getenv("REAL_WATCHDOG") == "1":
        from project import ws_health
        original_probe = ws_health.probe
        def ready_probe(port):
            result = original_probe(port)
            if result:
                (state / "watchdog.ready").write_text("ready")
            return result
        ws_health.probe = ready_probe
        sys.argv = ["ws-watchdog", "--port", os.environ["WS_BIND_PORT"]]
        sys.exit(ws_health.main())
    import threading
    from project.ws_health import watch
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *args: stopped.set())
    # Shorten only the test window; use the real probe, signals and watcher.
    sys.exit(watch(int(os.environ["WS_BIND_PORT"]), stopped,
                   interval=.05, failure_window=.2))
if mode == "watchdog" and os.getenv("WATCHDOG_EXIT"):
    deadline = time.monotonic() + 5
    while not (state / "gunicorn").exists() and time.monotonic() < deadline:
        time.sleep(.01)
    time.sleep(.1)
    sys.exit(int(os.environ["WATCHDOG_EXIT"]))
if mode == "gunicorn" and os.getenv("GUNICORN_EXIT"):
    time.sleep(.2)
    sys.exit(int(os.environ["GUNICORN_EXIT"]))
while True:
    time.sleep(.05)
"""


class ApiEntrypointTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.state = self.root / "state"
        self.state.mkdir()
        source = ENTRYPOINT.read_text()
        self.script = self.root / "supervisor.sh"
        self.script.write_text(
            "#!/bin/sh\nset -eu\n"
            + source[
                source.index("run_api_stack() {") : source.index(
                    "require_watchfiles() {"
                )
            ]
            + "\nrun_api_stack\n"
        )
        for name in ("python", "gunicorn"):
            path = self.root / name
            path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(CHILD))
            path.chmod(0o755)
        self.process = None
        self.output = self.root / "output"

    def tearDown(self):
        if self.process is not None:
            # The isolated session contains only this test's shell and children.
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=5)
        self.directory.cleanup()

    def start(self, **extra_env):
        with self.output.open("wb") as output:
            self.process = subprocess.Popen(
                ["sh", str(self.script)],
                env={
                    **os.environ,
                    "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    # Temporary Python scripts do not inherit manage.py's sys.path.
                    "PYTHONPATH": str(ROOT / "src/backend"),
                    "CHILD_STATE": str(self.state),
                    **extra_env,
                },
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def wait_for(self, name, *, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (self.state / name).exists():
                return
            if self.process.poll() is not None:
                break
            time.sleep(0.02)
        self.fail(f"{name} did not start: {self.output.read_text()}")

    def assert_children_stopped(self):
        for name in ("daphne", "gunicorn", "watchdog"):
            path = self.state / name
            if path.exists():
                pid = int(path.read_text())
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    # A killed process can briefly await its parent's reaper.
                    stat = Path(f"/proc/{pid}/stat")
                    if stat.exists() and stat.read_text().split()[2] == "Z":
                        break
                    time.sleep(0.02)
                else:
                    self.fail(f"child {name} was left running")

    def test_normal_term_stops_all_children_without_restart(self):
        self.start()
        self.wait_for("watchdog")
        self.process.terminate()
        self.assertEqual(self.process.wait(timeout=5), 0, self.output.read_text())
        for name in ("daphne", "gunicorn", "watchdog"):
            self.assertTrue((self.state / f"{name}.term").exists(), name)
        self.assertNotIn("forcing exit", self.output.read_text())
        self.assert_children_stopped()

    def test_failed_watchdog_closes_stack(self):
        self.start(WATCHDOG_EXIT="1")
        self.assertEqual(self.process.wait(timeout=5), 1, self.output.read_text())
        self.assertIn("websocket watchdog exited", self.output.read_text())
        self.assert_children_stopped()

    def test_unexpected_successful_watchdog_exit_also_closes_stack(self):
        self.start(WATCHDOG_EXIT="0")
        self.assertEqual(self.process.wait(timeout=5), 1, self.output.read_text())
        self.assert_children_stopped()

    def test_http_failure_preserves_nonzero_exit_and_stops_ws(self):
        self.start(GUNICORN_EXIT="7")
        self.assertEqual(self.process.wait(timeout=5), 7, self.output.read_text())
        self.assert_children_stopped()

    def test_startup_gate_failure_does_not_start_watchdog_or_http(self):
        self.start(GATE_FAIL="1")
        self.assertEqual(self.process.wait(timeout=5), 1, self.output.read_text())
        self.assertFalse((self.state / "gunicorn").exists())
        self.assertFalse((self.state / "watchdog").exists())
        self.assert_children_stopped()

    def test_wedged_ws_cannot_block_http_term_or_fault_cleanup(self):
        self.start(WATCHDOG_EXIT="1", DAPHNE_IGNORE_TERM="1")
        self.wait_for("gunicorn.term")
        self.assertIsNone(self.process.poll())
        self.assertEqual(self.process.wait(timeout=20), 1, self.output.read_text())
        self.assertIn("forcing exit", self.output.read_text())
        self.assert_children_stopped()

    def test_real_stuck_daphne_and_watchdog_close_the_supervised_stack(self):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        self.start(REAL_WS="1", WS_BIND_PORT=str(port))
        self.wait_for("watchdog")
        with socket.create_connection(("127.0.0.1", port), timeout=2) as connection:
            connection.sendall(b"GET /test/hang HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.wait_for("gunicorn.term", timeout=12)
            self.assertEqual(self.process.wait(timeout=20), 1, self.output.read_text())
        self.assertIn("requesting API stack restart", self.output.read_text())
        self.assertIn("forcing exit", self.output.read_text())
        self.assert_children_stopped()

    def test_normal_stop_with_real_watchdog_is_not_a_restart(self):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        self.start(REAL_WS="1", REAL_WATCHDOG="1", WS_BIND_PORT=str(port))
        self.wait_for("watchdog.ready")
        self.process.terminate()
        self.assertEqual(self.process.wait(timeout=5), 0, self.output.read_text())
        output = self.output.read_text()
        self.assertNotIn("websocket watchdog exited", output)
        self.assertNotIn("requesting API stack restart", output)
        self.assertNotIn("forcing exit", output)
        self.assert_children_stopped()


class DeploymentContractTests(unittest.TestCase):
    def test_production_probe_reuses_curl_with_bounded_total_budget(self):
        compose = (ROOT / "deploy/docker-compose.yml").read_text()
        api = compose[compose.index("x-api: &api") : compose.index("x-web: &web")]
        self.assertIn("interval: 5s", api)
        self.assertIn("timeout: 3s", api)
        self.assertIn("--max-time 1.5", api)
        self.assertIn("--max-time 1 ", api)
        self.assertIn("--noproxy '*'", api)
        self.assertIn("/_internal/ws-live", api)
        self.assertIn("= ws-ok", api)
        self.assertNotIn("python -c", api)

    def test_healthcheck_requires_both_curl_success_and_expected_body(self):
        compose = (ROOT / "deploy/docker-compose.yml").read_text()
        api = compose[compose.index("x-api: &api") : compose.index("x-web: &web")]
        command = json.loads(
            next(
                line.strip().rstrip(",")
                for line in api.splitlines()
                if line.strip().startswith('"curl ')
            )
        ).replace("$$", "$")  # Compose's escaped shell variables.
        with tempfile.TemporaryDirectory() as directory:
            curl = Path(directory) / "curl"
            curl.write_text(
                "#!/bin/sh\n"
                'case "$*" in *:8000/*) exit 0;; esac\n'
                "printf '%s\\n' \"$FIXTURE_BODY\"\n"
                'exit "$FIXTURE_STATUS"\n'
            )
            curl.chmod(0o755)
            for status, body, success in (
                ("0", "ws-ok", True),
                ("0", "other", False),
                ("18", "ws-ok", False),
            ):
                with self.subTest(status=status, body=body):
                    result = subprocess.run(
                        ["sh", "-c", command],
                        env={
                            **os.environ,
                            "PATH": directory + os.pathsep + os.environ["PATH"],
                            "FIXTURE_STATUS": status,
                            "FIXTURE_BODY": body,
                        },
                        timeout=5,
                    )
                    self.assertEqual(result.returncode == 0, success)

    def test_existing_normal_stop_grace_is_preserved(self):
        source = ENTRYPOINT.read_text()
        self.assertIn("api_stack_cleanup 90", source)
        self.assertIn("api_stack_cleanup 15", source)
        compose = (ROOT / "deploy/docker-compose.yml").read_text()
        self.assertIn("stop_grace_period: 90s", compose)
