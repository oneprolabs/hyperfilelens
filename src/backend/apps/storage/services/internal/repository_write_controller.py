"""Local byte coordinator for supervised Controller Kopia processes."""

from __future__ import annotations

import hmac
import json
import secrets
import subprocess
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from django.db import close_old_connections, connection, transaction

from common.errors import AppError
from .repository_write_budget import (
    _error,
    _lock,
    controller_lock_id,
    open_prepared_execution,
    prepare_scope,
    read_guard_required,
    required,
    reserve,
    settle,
)

_current = ContextVar("repository_write_budget", default=None)


class ReadOnlyBudget:
    def __init__(self, repository):
        self.repository_id = repository.pk

    def environment(self):
        return {
            "HFL_WRITE_BUDGET_URL": "",
            "HFL_WRITE_BUDGET_TOKEN": "",
            "HFL_WRITE_BUDGET_READ_ONLY": "1",
            "KOPIA_DISABLE_REPOSITORY_LOG": "true",
        }


class ControllerWriteBudget:
    def __init__(self, repository):
        if connection.in_atomic_block:
            raise _error("TRANSACTION_ACTIVE", status=503)
        self.repository_id = repository.pk
        prepare_scope(repository)
        self.owner_connection = connection.copy(alias="write-budget-owner")
        try:
            with transaction.atomic():
                _lock(repository.organization_id)
                self.execution, _ = open_prepared_execution(repository)
                with self.owner_connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_advisory_lock(%s)",
                        [controller_lock_id(self.execution.pk)],
                    )
        except BaseException:
            self.owner_connection.close()
            raise
        self.token = secrets.token_hex(32)
        self.lock = threading.Lock()
        self.sequence = 0
        self.balance = [0, 0]
        self.consumed = 0
        self.operations = {}
        self.uncertain = False
        self.closed = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.path not in {"/reserve", "/finish"} or not hmac.compare_digest(
                    self.headers.get("X-HFL-Write-Token", ""),
                    owner.token,
                ):
                    self.send_error(403)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 1024:
                        raise ValueError
                    data = json.loads(self.rfile.read(size))
                    operation = data["operation"]
                    if not isinstance(operation, str) or len(operation) != 64:
                        raise ValueError
                    count = data["bytes"]
                    control = data["control_write"]
                    if (
                        type(count) is not int
                        or not 0 < count <= 2**53 - 1
                        or type(control) is not bool
                    ):
                        raise ValueError
                    with owner.lock:
                        if owner.closed:
                            raise _error("EXECUTION_CLOSED", status=403)
                        old = owner.operations.get(operation)
                        if old and old != (count, control):
                            raise ValueError
                        if self.path == "/reserve":
                            if old is None:
                                owner._consume(count, control)
                                owner.operations[operation] = (count, control)
                        else:
                            if old is None:
                                raise ValueError
                            if data.get("success") is not True:
                                owner.uncertain = True
                            del owner.operations[operation]
                    self.send_response(204)
                    self.end_headers()
                except AppError as exc:
                    self.send_response(exc.status)
                    self.end_headers()
                    self.wfile.write(exc.code.encode())
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                except Exception:
                    self.send_error(503, "STORAGE.WRITE_BUDGET_UNAVAILABLE")
                finally:
                    close_old_connections()

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except BaseException:
            self.owner_connection.close()
            raise
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _consume(self, count: int, control: bool) -> None:
        lane = int(control)
        if self.balance[lane] < count:
            result = reserve(
                self.execution.pk,
                sequence=self.sequence + 1,
                minimum=count - self.balance[lane],
                control_write=control,
            )
            self.balance[lane] += result["granted_bytes"]
            self.sequence += 1
        self.balance[lane] -= count
        self.consumed += count

    def environment(self) -> dict:
        return {
            "HFL_WRITE_BUDGET_URL": f"http://127.0.0.1:{self.server.server_port}",
            "HFL_WRITE_BUDGET_TOKEN": self.token,
            "HFL_WRITE_BUDGET_READ_ONLY": "",
        }

    @contextmanager
    def object_write(self, count: int):
        """Budget non-Kopia Controller marker PUTs too."""
        operation = secrets.token_hex(32)
        with self.lock:
            self._consume(count, True)
            self.operations[operation] = (count, True)
        try:
            yield
        except BaseException:
            with self.lock:
                self.uncertain = True
            raise
        finally:
            with self.lock:
                self.operations.pop(operation, None)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            uncertain = self.uncertain or bool(self.operations)
            consumed = self.consumed
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        try:
            settle(self.execution.pk, consumed=consumed, uncertain=uncertain)
        finally:
            self.owner_connection.close()


@contextmanager
def controller_write_budget(repository, *, binary: str | None = None, read_only=False):
    if read_only and read_guard_required(repository):
        if binary:
            _check_binary(binary)
        marker = _current.set(ReadOnlyBudget(repository))
        try:
            yield _current.get()
        finally:
            _current.reset(marker)
        return
    existing = _current.get()
    if existing is not None:
        if existing.repository_id != repository.pk:
            raise _error("EXECUTION_CLOSED", status=403)
        yield existing
        return
    if not required(repository):
        yield None
        return
    if binary:
        _check_binary(binary)
    budget = ControllerWriteBudget(repository)
    marker = _current.set(budget)
    try:
        yield budget
    finally:
        _current.reset(marker)
        budget.close()


def _check_binary(binary):
    probe = subprocess.run(
        [binary, "--help"],
        capture_output=True,
        timeout=15,
        check=False,
    )
    if probe.returncode or b"hfl-write-budget-v1" not in probe.stdout + probe.stderr:
        raise _error("UNSUPPORTED", status=409)
