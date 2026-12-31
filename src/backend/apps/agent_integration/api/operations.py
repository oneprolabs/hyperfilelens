"""Narrow, account-authorized operation reads. Do not forward console payloads."""

from types import SimpleNamespace
from urllib.parse import urlencode

from django.db.models import Exists, OuterRef
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response

from apps.agent_integration.api.reports import ReportWindowSerializer
from apps.agent_integration.api.views import IntegrationReadView
from apps.agent_integration.services.keys import OAUTH_AUDIT_RESOURCE, audit_resource
from apps.agent_integration.services import reports, wizard
from apps.alert.constants import AlertSeverity, AlertStatus, AlertType
from apps.alert.selectors.interface import records_for_org
from apps.audit.selectors.interface import list_audit_logs
from apps.iam.activity_access import filter_activity_queryset
from apps.iam.permissions_org import IsOrgReader
from apps.iam.resource_access import filter_task_queryset
from apps.protection.models import BackupSourceSnapshotDirectory
from apps.task.models import Task, TaskStep
from common.extension_spi import get_authz_provider

LIMIT = 25
# Only commands implemented by this integration are included in the audit feed.
WIZARD_WRITES = ("agent_integration.wizard_backup_submitted", "agent_integration.wizard_backup_configuration_submitted",
                 "agent_integration.wizard_rule_created", "agent_integration.wizard_operation_submitted",
                 "agent_integration.wizard_deletion_submitted",
                 "agent_integration.wizard_windows_manual_command_issued", "agent_integration.wizard_linux_onboarding_prepared")
RESTORE_STEPS = ("prepare_restore", "restore", "finalize")


def allowed(request, *, action=None):
    if not request.is_secure():
        return False
    provider = get_authz_provider()
    if provider is not None and not callable(getattr(provider, "visible_resource_refs", None)):
        return False
    return not action or IsOrgReader().has_permission(request, SimpleNamespace(
        governance_read_action=action, governance_resource_type="backup_config",
    ))


def _require(request, *, action=None):
    if not allowed(request, action=action):
        raise PermissionDenied("The account is not authorized for this operation over HTTPS.")


def _page(queryset, fields):
    rows = list(queryset.values(*fields)[:LIMIT + 1])
    return {"items": rows[:LIMIT], "truncated": len(rows) > LIMIT}


def _tasks(request):
    return Task.objects.filter(organization_id=request.auth.organization_id, task_type__in=(Task.Type.BACKUP, Task.Type.RESTORE))


class TaskListQuery(serializers.Serializer):
    kind = serializers.ChoiceField(choices=(Task.Type.BACKUP, Task.Type.RESTORE), default=Task.Type.BACKUP)


class OperationsTaskListView(IntegrationReadView):
    audit_action = "operations_task_list_read"
    audit_endpoint = "/api/v1/agent-integration/operations/tasks/"

    def get(self, request):
        _require(request, action="operations.tasks.view")
        query = TaskListQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        queryset = filter_task_queryset(request, _tasks(request).filter(task_type=query.validated_data["kind"]))
        return Response(_page(queryset.order_by("-created_at", "-pk"), ("task_uuid", "task_type", "status", "created_at", "finished_at")))


def _task_recovery_point(request, task):
    roots = BackupSourceSnapshotDirectory.objects.filter(
        source_snapshot_id=OuterRef("pk"), organization_id=request.auth.organization_id,
        status=BackupSourceSnapshotDirectory.Status.AVAILABLE, kopia_snapshot_id__isnull=False,
        backup_config_id=OuterRef("backup_config_id"),
        repository_id__in=wizard.visible(request, "repository").order_by().values("pk"),
    ).exclude(kopia_snapshot_id="")
    snapshots = wizard.visible(request, "restore_snapshot").filter(
        task_id=task.pk, task_uuid=task.task_uuid, source_type="agent",
        source_ref_id__in=wizard.visible(request, "source").order_by().values("pk"),
    ).filter(Exists(roots)).order_by("pk")
    rows = list(snapshots.values("id", "source_ref_id", "backup_config_id", "status", "created_at")[:2])
    if len(rows) != 1:
        return None
    row = rows[0]
    return {"id": row["id"], "source_id": row["source_ref_id"], "backup_config_id": row["backup_config_id"],
            "status": row["status"], "created_at": row["created_at"]}


class OperationsTaskView(IntegrationReadView):
    audit_action = "operations_task_read"
    audit_endpoint = "/api/v1/agent-integration/operations/tasks/{task_id}/"

    def get(self, request, task_id):
        _require(request, action="operations.tasks.view")
        task = filter_task_queryset(request, _tasks(request).filter(task_uuid=task_id)).only("task_uuid", "task_type", "status", "created_at", "started_at", "finished_at", "error_code", "result_payload").first()
        if task is None:
            raise NotFound("The task is unavailable.")
        is_backup = task.task_type == Task.Type.BACKUP
        failed = task.status in (Task.Status.FAILED, Task.Status.TIMEOUT)
        known_steps = reports.BACKUP_STEPS if is_backup else RESTORE_STEPS
        steps = []
        category = None
        if failed:
            steps = list(TaskStep.objects.filter(task_id=task.pk, status=TaskStep.Status.FAILED, step_name__in=known_steps)
                         .order_by("step_index", "id").values_list("step_name", flat=True)[:LIMIT])
            category = next((kind for kind, codes in reports.ERROR_CATEGORIES.items() if is_backup and task.error_code in codes),
                            "timeout" if task.status == Task.Status.TIMEOUT else "unknown")
        data = {
            "task_uuid": str(task.task_uuid), "task_type": task.task_type, "status": task.status,
            "created_at": task.created_at, "started_at": task.started_at, "finished_at": task.finished_at,
            "diagnosis": {"category": category, "failed_steps": list(dict.fromkeys(steps)), "raw_error_included": False},
            "detail_path": f"/ops/tasks?{urlencode({'taskUuid': task.task_uuid})}",
        }
        if is_backup and failed and task.error_code == "SUBSCRIPTION.QUOTA_EXCEEDED":
            payload = task.result_payload if isinstance(task.result_payload, dict) else {}
            meta = payload.get("error_meta")
            if (isinstance(meta, dict) and meta.get("scope") == "personal_subscription"
                    and meta.get("quota_type") == "max_storage_bytes" and meta.get("user_id") == request.user.pk):
                data["diagnosis"]["upgrade_meter"] = "storage"
        if is_backup and task.status == Task.Status.SUCCESS:
            data["recovery_point"] = _task_recovery_point(request, task)
        return Response(data)


class HealthQuery(serializers.Serializer):
    kind = serializers.ChoiceField(choices=("source", "repository", "alerts"))


class OperationsHealthView(IntegrationReadView):
    audit_action = "operations_health_read"
    audit_endpoint = "/api/v1/agent-integration/operations/health/"

    def get(self, request):
        query = HealthQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        kind = query.validated_data["kind"]
        _require(request, action="operations.alerts.view" if kind == "alerts" else None)
        if kind == "alerts":
            rows = filter_activity_queryset(request, records_for_org(organization_id=request.auth.organization_id).filter(
                status__in=(AlertStatus.FIRING, AlertStatus.ACKNOWLEDGED), severity__in=AlertSeverity.values,
                type__in=AlertType.values,
            ), action="operations.alerts.view").order_by("-created_at", "-pk")
            data = _page(rows, ("id", "status", "type", "severity", "first_triggered_at", "last_triggered_at"))
        else:
            rows = wizard.visible(request, kind).order_by("pk")
            fields = ("id", "name", "status") + (("availability", "last_seen_at") if kind == "source" else ("health", "last_checked_at"))
            data = _page(rows, fields)
        return Response({"kind": kind, **data})


class OperationsAuditView(IntegrationReadView):
    audit_action = "operations_audit_read"
    audit_endpoint = "/api/v1/agent-integration/operations/audit/"

    def get(self, request):
        _require(request, action="operations.audit_logs.view")
        query = ReportWindowSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        rows = list_audit_logs(org_key=request.auth.organization.key, user_id=request.user.pk,
                               resource_type=audit_resource(request.auth), resource_id=str(request.auth.pk)).filter(
            action__in=WIZARD_WRITES, created_at__gte=values["start"], created_at__lt=values["end"],
        )
        rows = filter_activity_queryset(request, rows, actor_field="user_id", action="operations.audit_logs.view").order_by("-created_at", "-pk")
        scope = "current_grant_wizard_writes" if audit_resource(request.auth) == OAUTH_AUDIT_RESOURCE else "current_key_wizard_writes"
        return Response({"scope": scope, **_page(rows, ("id", "action", "result", "created_at"))})
