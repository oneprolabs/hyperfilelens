"""Gateway install status reporting from hfl-enroll gateway-install."""

from __future__ import annotations

from datetime import timedelta
from time import monotonic

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.lens_bridge.models import LensGatewayLink
from apps.lens_bridge.services import provisioning, sl_client
from apps.node.api import permissions as node_permissions
from apps.node.models.base import NodeRole
from apps.node.services.internal.agent_ws_auth import validate_agent_ws_credentials
from apps.node.services.internal.transport_identity import node_for_transport


class GatewayInstallStatusView(APIView):
    """
    Report Data Gateway install progress/failure from hfl-enroll.

    Auth: ``X-Org-Key`` + ``X-Node-Token`` (same as heartbeat).
    Body: ``node_id``, ``status`` (``failed`` | ``success``), optional ``error_message``.
    """

    permission_classes = [node_permissions.AllowAny]

    def get(self, request: Request) -> Response:
        """Confirm a fresh heartbeat for this gateway without updating lifecycle state."""
        node, error = self._authenticated_gateway(
            str(request.headers.get("X-Org-Key") or "").strip(),
            str(request.headers.get("X-Node-Token") or "").strip(),
            str(request.query_params.get("node_id") or "").strip(),
        )
        if error is not None:
            return error
        lensnode_uuid = LensGatewayLink.objects.filter(
            organization=node.organization, gateway=node,
        ).values_list("sl_lensnode_uuid", flat=True).first()
        last_heartbeat = None
        if lensnode_uuid:
            try:
                snapshot = sl_client.request_json(
                    "GET", f"/api/lens/admin/lensnodes/{lensnode_uuid}/",
                    deadline=monotonic() + 3,
                )
            except sl_client.LensBridgeError:
                snapshot = None
            if isinstance(snapshot, dict) and snapshot.get("status") == "online":
                try:
                    last_heartbeat = parse_datetime(str(snapshot.get("last_heartbeat_at") or ""))
                except ValueError:
                    pass
        ready = (
            last_heartbeat is not None and timezone.is_aware(last_heartbeat)
            and timedelta(0) <= timezone.now() - last_heartbeat <= timedelta(seconds=90)
        )
        response = Response({"ready": ready, "last_heartbeat_at": last_heartbeat.isoformat() if ready else None})
        response["Cache-Control"] = "no-store"
        return response

    @staticmethod
    def _authenticated_gateway(org_key: str, node_token: str, node_id_raw: str):
        if not org_key or not node_token or not node_id_raw:
            return None, Response(
                {"error": "X-Org-Key, X-Node-Token, and node_id are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if (
            not node_id_raw.isascii() or not node_id_raw.isdigit()
            or len(node_id_raw) > 19
            or not 0 < int(node_id_raw) <= 9_223_372_036_854_775_807
        ):
            return None, Response({"error": "invalid node_id"}, status=status.HTTP_400_BAD_REQUEST)
        node = node_for_transport(namespace=org_key, node_id=int(node_id_raw))
        if node is None or node.role != NodeRole.GATEWAY:
            return None, Response({"error": "gateway not found"}, status=status.HTTP_404_NOT_FOUND)
        if not validate_agent_ws_credentials(node.id, node_token, expected_role=NodeRole.GATEWAY):
            return None, Response({"error": "invalid node credentials"}, status=status.HTTP_401_UNAUTHORIZED)
        return node, None

    def post(self, request: Request) -> Response:
        org_key = str(request.headers.get("X-Org-Key", "") or "").strip()
        node_token = str(request.headers.get("X-Node-Token", "") or "").strip()
        payload = request.data if isinstance(request.data, dict) else {}

        node_id_raw = str(
            payload.get("node_id") or request.query_params.get("node_id") or ""
        ).strip()
        install_status = str(payload.get("status") or "").strip().lower()
        phase = str(payload.get("phase") or "install").strip().lower()
        error_message = str(
            payload.get("error_message") or payload.get("message") or ""
        ).strip()
        progress_raw = payload.get("progress")
        progress = progress_raw if isinstance(progress_raw, dict) else None

        if not org_key or not node_token or not node_id_raw or not install_status:
            return Response(
                {"error": "X-Org-Key, X-Node-Token, node_id, and status are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if install_status not in {"failed", "success", "running"}:
            return Response(
                {"error": "status must be failed, success, or running"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if phase not in {"install", "sidecar_upgrade", "sidecar_uninstall"}:
            return Response(
                {"error": "invalid phase"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        node, error = self._authenticated_gateway(org_key, node_token, node_id_raw)
        if error is not None:
            return error

        link = provisioning.record_gateway_install_status(
            org=node.organization,
            gateway=node,
            status=install_status,
            error_message=error_message,
            phase=phase,
            progress=progress,
        )
        if link is None:
            return Response(
                {"error": "gateway lens link unavailable"},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {
                "node_id": node.id,
                "sidecar_status": link.sidecar_status,
            }
        )
