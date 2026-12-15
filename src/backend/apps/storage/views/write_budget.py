"""Task-bound node API; browser roles and caller-supplied repo IDs grant nothing."""

import hashlib
import hmac
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.node.models import NodeTask
from apps.node.services.internal.agent_ws_auth import validate_agent_ws_credentials
from apps.node.services.internal.transport_identity import node_for_transport
from apps.storage.budget.models import RepositoryWriteExecution
from apps.storage.services.internal.repository_write_budget import (
    _error,
    _lock,
    reserve,
    settle,
)
from common.errors import AppError


class RepositoryWriteBudgetView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def post(self, request, execution_id):
        try:
            result = self._post(request, execution_id)
            response = Response(result)
        except AppError as exc:
            payload = {"code": exc.code}
            limit_scope = exc.meta.get("limit_scope")
            if exc.code == "STORAGE.WRITE_BUDGET_EXCEEDED" and limit_scope in (
                "repository", "repository_owner", "repository_and_owner",
            ):
                payload["limit_scope"] = limit_scope
            response = Response(payload, status=exc.status)
        response["Cache-Control"] = "no-store"
        return response

    def _post(self, request, execution_id):
        identifier = str(request.headers.get("X-Node-ID", ""))
        credential = str(request.headers.get("X-Node-Token", ""))
        namespace = str(request.headers.get("X-Org-Key", ""))
        if (
            not identifier.isascii()
            or not identifier.isdigit()
            or len(identifier) > 19
            or not 0 < int(identifier) < 2**63
            or not 0 < len(credential) <= 512
            or not 0 < len(namespace) <= 128
        ):
            raise _error("UNAUTHORIZED", status=403)
        node = node_for_transport(node_id=int(identifier), namespace=namespace)
        if node is None or not validate_agent_ws_credentials(node.pk, credential):
            raise _error("UNAUTHORIZED", status=403)
        execution = (
            RepositoryWriteExecution.objects.select_related(
                "budget__repository",
            )
            .filter(pk=execution_id, node_id=node.pk)
            .first()
        )
        bearer = str(request.headers.get("Authorization", ""))
        if (
            execution is None
            or not bearer.startswith("Bearer ")
            or len(bearer) > 128
            or not hmac.compare_digest(
                execution.token_digest,
                hashlib.sha256(bearer[7:].encode()).hexdigest(),
            )
        ):
            raise _error("UNAUTHORIZED", status=403)
        if not isinstance(request.data, dict):
            raise _error("INVALID_REQUEST", status=400)
        try:
            runner_id = uuid.UUID(str(request.data.get("runner_id")))
        except (ValueError, TypeError):
            raise _error("INVALID_REQUEST", status=400) from None
        with transaction.atomic():
            # Recheck the live task under its row lock; settlement is allowed
            # after cancellation, but no new growth is authorized.
            task = (
                NodeTask.objects.select_for_update()
                .filter(
                    pk=execution.node_task_id,
                    node_id=node.pk,
                )
                .first()
            )
            if task is None:
                raise _error("UNAUTHORIZED", status=403)
            organization_id = task.requesting_organization_id or task.organization_id
            if organization_id != execution.budget.repository.organization_id:
                raise _error("UNAUTHORIZED", status=403)
            _lock(organization_id)
            execution.refresh_from_db()
            action = request.data.get("action")
            if action != "settle" and (
                task.status not in {"pending", "running"}
                or task.cancel_requested_at
                or task.watchdog_deadline_at <= timezone.now()
                or execution.state != "open"
                or task.parent_task_id is not None
                and task.parent_task.status
                not in {"pending", "running", "waiting", "blocked"}
            ):
                raise _error("EXECUTION_CLOSED", status=403)
            if execution.runner_id is None and action == "start":
                if execution.state != "open":
                    raise _error("EXECUTION_CLOSED", status=403)
                execution.runner_id = runner_id
                execution.save(update_fields=["runner_id"])
            if execution.runner_id != runner_id:
                raise _error("EXECUTION_CLOSED", status=403)
            if action == "start":
                return {"started": execution.state == "open"}
            if action == "reserve":
                return reserve(
                    execution.pk,
                    sequence=request.data.get("sequence"),
                    minimum=request.data.get("minimum_bytes"),
                    control_write=request.data.get("control_write", False),
                )
            if action == "settle":
                settle(
                    execution.pk,
                    consumed=request.data.get("consumed_bytes"),
                    uncertain=request.data.get("uncertain"),
                )
                return {"settled": True}
            raise _error("INVALID_REQUEST", status=400)
