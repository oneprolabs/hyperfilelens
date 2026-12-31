"""Preview and submit one existing backup configuration; no configuration writes."""

import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework.exceptions import PermissionDenied, NotFound

from apps.agent_integration.services import wizard
from apps.agent_integration.services.access import drafts_ready, lock_identity
from apps.iam.permissions_org import IsOrgOperator, IsOrgReader
from apps.iam.resource_access import filter_resource_queryset, filter_task_queryset
from apps.protection.api.execution_access import assert_backup_config_execution
from apps.protection.models import BackupConfig
from apps.protection.services.backup_task import start_backup_tasks
from apps.task.models import Task
from common.errors.app_error import AppError

ACTION = "protection.backup_configurations.run"
TOKEN_SALT = "hfl.agent_integration.run_existing_backup.v1"
TOKEN_MAX_AGE = timedelta(minutes=10)


def can_run(request):
    if not drafts_ready(request):
        return False
    # Explicit resource action, with the existing operator role gate in Community.
    return IsOrgOperator().has_permission(request, SimpleNamespace(
        governance_org_action=ACTION, governance_read_action=ACTION, governance_resource_type="backup_config",
    ))


def _assert_run(request):
    if not can_run(request):
        raise PermissionDenied("The connected account is not authorized to start backups.")


def _one(queryset, *, lock):
    return (queryset.select_for_update() if lock else queryset).first()


def _plan(request, draft, *, lock=False):
    if (draft.kind != "backup" or wizard.is_backup_configuration_selection(draft.selection)
            or draft.selection.get("run_now") is not True):
        raise wizard.DraftConflict("Select a backup draft with an explicit request to run once.")
    selection = draft.selection
    if not selection.get("source_id"):
        raise wizard.DraftConflict("Select a configured backup source; its configured paths are loaded by HFL.")
    wizard.validate_selection(request, draft.kind, selection)
    source, config, repository = configured_source(request, selection["source_id"], lock=lock)
    if source.availability != source.Availability.ONLINE or source.status != source.Status.ACTIVE:
        raise wizard.DraftConflict("The selected Agent is not active and online.")
    if config.status != BackupConfig.Status.ACTIVE:
        raise wizard.DraftConflict("The existing backup configuration is not active.")
    assert_backup_config_execution(request, config.pk)
    if repository.status != repository.Status.CREATED:
        raise wizard.DraftConflict("The existing backup repository is not ready.")
    for field, actual in (("repository_id", config.repository_id), ("policy_id", config.backup_policy_id),
                          ("filter_id", config.file_filter_rule_id)):
        if field in selection and selection[field] != actual:
            raise wizard.DraftConflict("The existing configuration does not match the requested resources.")
    directories = directory_rows(config, lock=lock)
    paths = [row["path"] for row in directories]
    if not paths:
        raise wizard.DraftConflict("This backup source has no configured paths; configure it before running.")
    # Backward compatibility must not silently widen an older path-specific intent.
    if "source_path" in selection and paths != [selection["source_path"]]:
        raise wizard.DraftConflict("This operation backs up ALL configured paths. Confirm the configured-source scope, or edit its paths separately.")
    rules = {}
    for kind, identifier, fields in (
        ("policy", config.backup_policy_id, ("schedule", "retention")),
        ("filter", config.file_filter_rule_id, ("ignore_patterns", "ignore_cache_directories", "large_file_limit_enabled",
                                             "large_file_bytes_max", "current_filesystem_only")),
    ):
        if identifier is None:
            rules[kind] = None
            continue
        record = _one(wizard.visible(request, kind).filter(pk=identifier), lock=lock)
        if record is None or not record.is_active:
            raise wizard.DraftConflict("A linked policy or filter is disabled or unavailable.")
        rules[kind] = {"id": record.pk, "name": record.name, "revision": record.updated_at.isoformat(),
                       **{field: getattr(record, field) for field in fields}}
    return {
        "operation": "run_existing_backup", "organization": request.auth.organization.key,
        "draft_id": str(draft.pk), "version": draft.version,
        "source": {"id": source.pk, "name": source.name, "identity_revision": source_identity(source)},
        "backup_config": {"id": config.pk, "name": config.name, "revision": config.updated_at.isoformat()},
        "repository": {"id": repository.pk, "name": repository.name, "type": repository.repo_type,
                       "revision": repository.updated_at.isoformat()},
        "directories": paths, "directory_metadata": directories, "scope": "all_configured_paths", **rules, "configuration_changes": False,
        "source_check": "configured_paths_only", "filter_preview": "not_performed",
    }


def _binding(draft, plan):
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"id": str(draft.pk), "key": draft.checklist_owner, "device": draft.device_id, "version": draft.version, "digest": digest}


def preview(request, draft_id):
    _assert_run(request)
    draft = wizard.get(request, draft_id)
    wizard.assert_editable(draft)
    plan = _plan(request, draft)
    return {"checklist": plan, "confirmation_token": signing.dumps(_binding(draft, plan), salt=TOKEN_SALT),
            "confirmation_required": True}


def _lock_identity(request):
    return lock_identity(request)


def backup_admission_failure(code, meta, *, user_id):
    if code not in {"SUBSCRIPTION.QUOTA_EXCEEDED", "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE",
                    "BACKUP.REPOSITORY_QUOTA_EXCEEDED", "SUBSCRIPTION.RECOVERY_ONLY"}:
        return {}
    meta = meta or {}
    result = {"error_code": code}
    for key in ("scope", "quota_type"):
        if key in meta:
            result[key] = meta[key]
    if (code == "SUBSCRIPTION.QUOTA_EXCEEDED" and meta.get("scope") == "personal_subscription"
            and meta.get("user_id") == user_id and meta.get("upgrade_available") is True):
        result["next_action"] = "view_personal_subscription_plans"
        if meta.get("quota_type") == "max_storage_bytes":
            result["upgrade_meter"] = "storage"
    if code == "SUBSCRIPTION.RECOVERY_ONLY":
        result["next_action"] = ("view_personal_subscription" if meta.get("scope") == "personal_subscription"
                                 and meta.get("user_id") == user_id else "contact_repository_owner")
    return result


def receipt(request, draft):
    result = dict(draft.execution_receipt)
    if result.get("task_uuid") and IsOrgReader().has_permission(request, SimpleNamespace(
        governance_read_action="operations.tasks.view", governance_resource_type="backup_config",
    )):
        task = filter_task_queryset(request, Task.objects.filter(
            organization_id=request.auth.organization_id, task_uuid=result["task_uuid"], task_type=Task.Type.BACKUP,
        )).values("status").first()
        if task:
            result["task_status"] = task["status"]
    return result


@transaction.atomic
def submit(request, draft_id, *, version, confirmation_token):
    _lock_identity(request)
    _assert_run(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        if "operation" in draft.execution_receipt:
            raise wizard.DraftConflict("This draft has already saved a configuration. Use a new run-only draft to continue.")
        assert_backup_config_execution(request, draft.execution_receipt["backup_config_id"])
        if draft.version != version:
            raise wizard.DraftConflict()
        return receipt(request, draft)
    wizard.assert_editable(draft)
    if draft.version != version:
        raise wizard.DraftConflict()
    try:
        bound = signing.loads(confirmation_token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The checklist confirmation is invalid or expired; request a new checklist.") from None
    plan = _plan(request, draft, lock=True)
    if bound != _binding(draft, plan):
        raise wizard.DraftConflict("The checklist or linked resources changed. Review an updated checklist before submitting.")
    config_id = plan["backup_config"]["id"]
    try:
        data = start_backup_tasks(organization_id=request.auth.organization_id, backup_config_ids=[config_id],
                                  requested_by_id=request.user.pk, trigger_type="manual",
                                  idempotency_key=f"wizard:{draft.pk}:{version}")
    except AppError as exc:
        failure = backup_admission_failure(exc.code, exc.meta, user_id=request.user.pk)
        if failure:
            raise AppError(code=exc.code, status=exc.status, meta=failure) from None
        raise wizard.DraftConflict("HFL rejected the backup admission checks; no new task was accepted.") from None
    except DjangoValidationError:
        raise wizard.DraftConflict("HFL rejected the backup admission checks; no new task was accepted.") from None
    row = data["results"][0] if len(data["results"]) == 1 else {}
    # An active job conflict does not mean this draft has started that job.
    if row.get("status") != "created" or not row.get("task_uuid"):
        failure = backup_admission_failure(row.get("error_code"), row.get("error_meta"), user_id=request.user.pk)
        if failure:
            status = 503 if failure["error_code"] == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE" else 403
            raise AppError(code=failure["error_code"], status=status, meta=failure)
        raise wizard.DraftConflict("HFL did not accept a new task. Check the configuration and existing task status before retrying.")
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": version, "backup_config_id": config_id,
                               "task_id": row["task_id"], "task_uuid": row["task_uuid"], "state": "submitted"}
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)


def configured_source(request, source_id, *, lock=False):
    """Read only the current source/configuration and visible linked repository."""
    source = _one(wizard.visible(request, "source").filter(pk=source_id), lock=lock)
    if source is None:
        raise NotFound("The selected source is unavailable.")
    rows = filter_resource_queryset(request, BackupConfig.objects.filter(
        organization_id=request.auth.organization_id, source_type="agent", source_ref_id=source_id,
    ), "backup_config", action="resource.view")
    config = _one(rows, lock=lock)
    if config is None:
        raise NotFound("No visible backup configuration is available for this source.")
    repository = _one(wizard.visible(request, "repository").filter(pk=config.repository_id), lock=lock)
    if repository is None:
        raise NotFound("The configured repository is unavailable.")
    return source, config, repository


def directory_rows(config, *, lock=False):
    rows = config.directories.order_by("sort_order", "pk")
    if lock:
        rows = rows.select_for_update()
    result = list(rows.values("id", "path", "path_type", "display_name")[:501])
    if len(result) > 500:
        raise wizard.DraftConflict("The configured path list exceeds the review limit; no partial scope will be submitted.")
    return result


def describe(request, source_id):
    source, config, repository = configured_source(request, source_id)
    rules = {}
    for kind, identifier, fields in (
        ("policy", config.backup_policy_id, ("schedule", "retention", "is_active")),
        ("filter", config.file_filter_rule_id, ("ignore_patterns", "ignore_cache_directories", "large_file_limit_enabled",
                                             "large_file_bytes_max", "current_filesystem_only", "is_active")),
    ):
        if identifier is None:
            rules[kind] = None
            continue
        record = wizard.visible(request, kind).filter(pk=identifier).first()
        if record is None:
            raise NotFound("A configured policy or filter is unavailable.")
        rules[kind] = {"id": record.pk, "name": record.name, "revision": record.updated_at.isoformat(),
                       **{field: getattr(record, field) for field in fields}}
    return {"source": {"id": source.pk, "name": source.name, "os_name": source.os_name,
                       "status": source.status, "availability": source.availability},
            "backup_config": {"id": config.pk, "name": config.name, "status": config.status,
                              "revision": config.updated_at.isoformat(), "repository_endpoint_type": config.repository_endpoint_type},
            "directories": directory_rows(config),
            "repository": {"id": repository.pk, "name": repository.name, "type": repository.repo_type, "status": repository.status},
            **rules, "scope": "all_configured_paths", "starts_backup": False,
            "recorded_status_only": True, "directory_changes_require_separate_confirmation": True}


def source_identity(source):
    # Heartbeat/metric timestamps are not business-scope changes. Bind the
    # installation identity instead, while checking active/online at submit.
    identity = {"id": source.pk, "installation_id": source.installation_id, "role": source.role, "os_name": source.os_name}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
