"""
``NodeAgentConsumer`` — Agent WSS session at ``/ws/node/agent/``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from apps.node import conf as node_conf
from apps.node.metrics import (
    AGENT_UPLINK_REJECTED,
    AGENT_WS_DISCONNECT_CLEANUP,
    AGENT_WS_DISCONNECTS,
    TASK_RESULT_ACK_LATENCY,
    TASK_RESULT_BYTES,
    TASK_RESULT_TRUNCATED,
)
from apps.node.services.internal.agent_ws_auth import validate_agent_ws_credentials
from apps.node.services.internal.client_ip import resolve_agent_client_ip_from_scope
from apps.node.ws.groups import agent_group_name, ws_instance_group_name
from apps.node.ws.uplink import (
    TaskResultHandling,
    handle_uplink,
    on_agent_connected,
    on_agent_disconnected,
    persist_heartbeat_liveness,
    project_identical_task_result_recovery,
    trigger_task_result_followup,
)
from apps.node.ws.uplink_queue import (
    enqueue_uplink,
    touch_agent_session_fast,
    touch_heartbeat_fast,
)
from apps.node.ws.wire import (
    TASK_RESULT_ACK_SUBPROTOCOL,
    WireType,
    dumps_wire,
    heartbeat_ack_wire,
    loads_json,
    parse_uplink,
    task_result_ack_wire,
)

logger = logging.getLogger(__name__)

_CLOSE_UNAUTHORIZED = 4401
_CLOSE_SERVICE_RESTART = 1012
_CLOSE_MESSAGE_TOO_LARGE = 1009
_MAX_AGENT_UPLINK_BYTES = 512 * 1024
_AGENT_GROUP_REFRESH_INTERVAL_SECONDS = 5 * 60
_AGENT_GROUP_REFRESH_TIMEOUT_SECONDS = 2


@dataclass(frozen=True)
class _ConnectParams:
    node_id: int
    token: str


def _parse_connect_params(scope: dict) -> _ConnectParams | None:
    raw = (scope.get("query_string") or b"").decode("utf-8")
    qs = parse_qs(raw)
    node_raw = (qs.get("node_id") or qs.get("agent_id") or [""])[0].strip()
    token = (qs.get("token") or [""])[0].strip()
    if not node_raw.isdigit() or not token:
        return None
    return _ConnectParams(node_id=int(node_raw), token=token)


class NodeAgentConsumer(AsyncWebsocketConsumer):
    """Handle registry heartbeats and ``NodeTask`` uplink frames."""

    node_id: int
    agent_group: str

    async def connect(self) -> None:
        params = _parse_connect_params(self.scope)
        if params is None:
            logger.warning("agent ws connect rejected: missing node_id or token")
            await self.close(code=_CLOSE_UNAUTHORIZED)
            return

        ok = await database_sync_to_async(validate_agent_ws_credentials)(
            params.node_id,
            params.token,
        )
        if not ok:
            logger.warning(
                "agent ws connect rejected: invalid credentials node_id=%s",
                params.node_id,
            )
            await self.close(code=_CLOSE_UNAUTHORIZED)
            return

        self.node_id = params.node_id
        self.session_id = uuid.uuid4().hex
        self.agent_group = agent_group_name(node_id=self.node_id)
        self.ws_instance_group = ws_instance_group_name(
            ws_instance_id=node_conf.WS_INSTANCE_ID
        )
        await self.channel_layer.group_add(self.agent_group, self.channel_name)
        await self.channel_layer.group_add(
            self.ws_instance_group,
            self.channel_name,
        )
        self._last_agent_group_refresh_at = time.monotonic()
        offered = set(self.scope.get("subprotocols") or [])
        self.task_result_ack_enabled = TASK_RESULT_ACK_SUBPROTOCOL in offered
        await self.accept(
            subprotocol=TASK_RESULT_ACK_SUBPROTOCOL
            if self.task_result_ack_enabled
            else None
        )
        await database_sync_to_async(on_agent_connected)(
            node_id=self.node_id,
            session_id=self.session_id,
            client_ip=resolve_agent_client_ip_from_scope(self.scope),
        )

    async def _refresh_agent_group_if_due(
        self,
        *,
        route_current: bool | None,
    ) -> None:
        """Keep this session's Agent downlink group membership alive."""
        if route_current is not True:
            return

        now = time.monotonic()
        last_refresh_at = getattr(self, "_last_agent_group_refresh_at", 0.0)
        if now - last_refresh_at < _AGENT_GROUP_REFRESH_INTERVAL_SECONDS:
            return

        # Record the attempt before touching the channel layer so a transient
        # failure is retried on the next refresh interval instead of every
        # heartbeat while the channel layer is unavailable.
        self._last_agent_group_refresh_at = now
        try:
            # Bound this best-effort operation locally; the channel layer's
            # blocking receive must keep its existing Redis timeout settings.
            async with asyncio.timeout(_AGENT_GROUP_REFRESH_TIMEOUT_SECONDS):
                await self.channel_layer.group_add(
                    self.agent_group,
                    self.channel_name,
                )
        except Exception:
            # Group membership is a best-effort transport lease. A transient
            # channel-layer failure must not break the authenticated socket's
            # heartbeat ACK or deferred uplink processing.
            logger.warning(
                "Agent WebSocket group refresh failed node_id=%s "
                "session=%s group=%s",
                self.node_id,
                self.session_id,
                self.agent_group,
                exc_info=True,
            )
            return

    async def disconnect(self, close_code: int) -> None:
        cleanup_started = time.monotonic()
        normalized_code = str(close_code) if close_code in {1000, 1001, 1006, 1009, 1012} else "other"
        AGENT_WS_DISCONNECTS.labels(code=normalized_code).inc()
        if getattr(self, "node_id", None) and getattr(self, "session_id", ""):
            try:
                # Release the authoritative route before best-effort channel
                # group cleanup. A slow group discard must not leave a
                # disconnected Agent routable.
                await database_sync_to_async(on_agent_disconnected)(
                    node_id=self.node_id,
                    session_id=self.session_id,
                )
            except Exception:
                logger.warning(
                    "Agent WebSocket disconnect state cleanup failed "
                    "node_id=%s session=%s",
                    self.node_id,
                    self.session_id,
                    exc_info=True,
                )
        for group_name in (
            getattr(self, "agent_group", ""),
            getattr(self, "ws_instance_group", ""),
        ):
            if not group_name:
                continue
            try:
                await self.channel_layer.group_discard(
                    group_name,
                    self.channel_name,
                )
            except Exception:
                logger.warning(
                    "Agent WebSocket group cleanup failed node_id=%s "
                    "group=%s",
                    getattr(self, "node_id", "-"),
                    group_name,
                    exc_info=True,
                )
        AGENT_WS_DISCONNECT_CLEANUP.observe(time.monotonic() - cleanup_started)

    async def receive(
        self,
        text_data: str | None = None,
        bytes_data: bytes | None = None,
    ) -> None:
        if text_data is None and bytes_data is not None:
            text_data = bytes_data.decode("utf-8", errors="replace")
        if not text_data:
            return

        frame_bytes = len(text_data.encode("utf-8"))
        if frame_bytes > _MAX_AGENT_UPLINK_BYTES:
            AGENT_UPLINK_REJECTED.labels(reason="message_too_large").inc()
            logger.warning(
                "agent uplink rejected node_id=%s reason=message_too_large bytes=%s max_bytes=%s",
                self.node_id,
                frame_bytes,
                _MAX_AGENT_UPLINK_BYTES,
            )
            await self.close(code=_CLOSE_MESSAGE_TOO_LARGE)
            return

        data = loads_json(text_data)
        if data is None:
            AGENT_UPLINK_REJECTED.labels(reason="invalid_json").inc()
            logger.warning(
                "agent uplink rejected node_id=%s reason=invalid_json bytes=%s",
                self.node_id,
                frame_bytes,
            )
            return

        message = parse_uplink(data)
        if message is None:
            AGENT_UPLINK_REJECTED.labels(reason="unknown_type").inc()
            logger.warning(
                "agent uplink rejected node_id=%s reason=unknown_type bytes=%s",
                self.node_id,
                frame_bytes,
            )
            return

        logger.debug(
            "agent uplink received node_id=%s type=%s task_id=%s bytes=%s",
            self.node_id,
            message.msg_type,
            message.task_id or "",
            frame_bytes,
        )

        result_received_at = time.monotonic()
        if message.msg_type == WireType.TASK_RESULT:
            TASK_RESULT_BYTES.observe(frame_bytes)
            if bool((message.result or {}).get("result_truncated")):
                TASK_RESULT_TRUNCATED.inc()
            logger.info(
                "agent task result received node_id=%s task_id=%s bytes=%s truncated=%s",
                self.node_id,
                message.task_id,
                frame_bytes,
                bool((message.result or {}).get("result_truncated")),
            )

        if message.msg_type == WireType.HEARTBEAT:
            route_current = await database_sync_to_async(touch_heartbeat_fast)(
                node_id=self.node_id,
                session_id=self.session_id,
            )
            if route_current is False:
                logger.debug(
                    "stale Agent heartbeat ignored node_id=%s session=%s",
                    self.node_id,
                    self.session_id,
                )
                return
            await self.send(text_data=dumps_wire(heartbeat_ack_wire()))
            await self._refresh_agent_group_if_due(route_current=route_current)
            try:
                await database_sync_to_async(persist_heartbeat_liveness)(
                    node_id=self.node_id,
                )
            except Exception:
                # Liveness is a best-effort projection after the protocol ACK.
                # A transient database failure must not make a healthy socket
                # miss its next heartbeat or its deferred inventory update.
                logger.warning(
                    "Agent heartbeat liveness persistence failed node_id=%s session=%s",
                    self.node_id,
                    self.session_id,
                    exc_info=True,
                )
            try:
                await database_sync_to_async(enqueue_uplink)(
                    node_id=self.node_id,
                    message=message,
                    session_id=self.session_id,
                )
            except Exception:
                # The route lease and heartbeat ACK are already complete.
                # Stream ingestion is a deferred projection; a transient
                # broker failure must not tear down this healthy WebSocket.
                logger.warning(
                    "Agent heartbeat follow-up enqueue failed node_id=%s session=%s",
                    self.node_id,
                    self.session_id,
                    exc_info=True,
                )
            return

        # Task frames drive watchdog + lifecycle; must persist synchronously.
        session_id = getattr(self, "session_id", "")
        if session_id:
            # A live socket can outlast the Redis route lease (for example
            # while heartbeats are delayed). Recreate/renew only this
            # authenticated session before applying the task frame. A route
            # owned by a newer socket remains stale and is rejected again by
            # handle_uplink's authoritative ownership check.
            await database_sync_to_async(touch_agent_session_fast)(
                node_id=self.node_id,
                session_id=session_id,
            )
        try:
            handled = await database_sync_to_async(handle_uplink)(
                node_id=self.node_id,
                message=message,
                session_id=session_id or None,
            )
        except Exception:
            AGENT_UPLINK_REJECTED.labels(reason="persistence_failed").inc()
            logger.exception(
                "agent uplink persist failed node_id=%s task_id=%s type=%s bytes=%s category=persistence_failed",
                self.node_id,
                message.task_id,
                message.msg_type,
                frame_bytes,
            )
            return

        if message.msg_type != WireType.TASK_RESULT:
            return
        if not isinstance(handled, TaskResultHandling):
            AGENT_UPLINK_REJECTED.labels(reason="invalid_result_handling").inc()
            logger.error(
                "agent task result handling missing node_id=%s task_id=%s",
                self.node_id,
                message.task_id,
            )
            return
        # Legacy Agents send the detached handoff as task.result(running).
        # Commit the handoff, but never ACK it using the terminal outbox's
        # task-id-only ACK: the installer may already have persisted failure.
        skip_upgrade_handoff_ack = (
            (message.status or "success").strip().lower() == "running"
            and (handled.node_task is None or handled.node_task.kind == "agent.upgrade")
        )
        if self.task_result_ack_enabled and handled.acknowledge_agent and not skip_upgrade_handoff_ack:
            try:
                await self.send(
                    text_data=dumps_wire(
                        task_result_ack_wire(task_id=handled.task_id)
                    )
                )
                TASK_RESULT_ACK_LATENCY.observe(time.monotonic() - result_received_at)
            except Exception:
                logger.warning(
                    "agent task result ACK send failed node_id=%s task_id=%s",
                    self.node_id,
                    handled.task_id,
                    exc_info=True,
                )
        task = handled.node_task
        if task is None:
            return
        if bool(getattr(task, "_late_result_ignored", False)):
            return
        if bool(getattr(task, "_result_retransmission_unchanged", False)):
            try:
                await database_sync_to_async(project_identical_task_result_recovery)(
                    node_task=task
                )
            except Exception:
                logger.exception(
                    "repository health retransmission projection failed node_id=%s task_id=%s",
                    self.node_id,
                    task.id,
                )
            return
        try:
            await database_sync_to_async(trigger_task_result_followup)(
                node_task_id=task.id
            )
        except Exception:
            logger.exception(
                "agent task result follow-up failed node_id=%s task_id=%s",
                self.node_id,
                task.id,
            )

    async def node_downlink(self, event: dict) -> None:
        """Deliver a flat downlink frame (``task.command`` / ``task.cancel``)."""
        body = event.get("message")
        if not isinstance(body, dict):
            return
        try:
            await self.send(text_data=dumps_wire(body))
        except Exception:
            logger.warning(
                "agent downlink send failed node_id=%s task_id=%s kind=%s",
                getattr(self, "node_id", "-"),
                body.get("task_id"),
                body.get("kind"),
                exc_info=True,
            )

    async def deployment_drain(self, event: dict) -> None:
        """Ask Agents to reconnect through stable Nginx during a color cutover."""
        logger.info(
            "closing agent websocket for deployment drain node_id=%s reason=%s",
            getattr(self, "node_id", "-"),
            event.get("reason", "service restart"),
        )
        await self.close(code=_CLOSE_SERVICE_RESTART)
