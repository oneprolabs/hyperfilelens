"""Create one confirmed backup configuration from existing resources."""

import hashlib
import json

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied

from apps.agent_integration.services import wizard, wizard_backup
from apps.agent_integration.services.access import drafts_ready
from apps.iam.permissions_org import IsOrgOperator
from apps.iam.query_authorization import request_authorization
from apps.iam.resource_access import assert_resource_access
from apps.protection.api.execution_access import assert_backup_config_execution, assert_scheduled_config_write
from apps.protection.models import BackupConfig
from apps.protection.services.backup_task import start_backup_tasks
from apps.protection.services.user_backup_config import create_user_backup_config
from apps.source.services.internal.backup_source_directory import BackupSourceDirectoryError, get_backup_source_path_info
from common.errors.app_error import AppError
from common.extension_spi import get_authz_provider

SAVE = "save_backup_configuration"
SAVE_AND_RUN = "create_and_run_backup"
MANAGE = "protection.backup_configurations.manage"
TOKEN_SALT = "hfl.agent_integration.create_backup_configuration.v1"


def can_configure(request):
    if not drafts_ready(request):
        return False
    provider = get_authz_provider()
    if provider is None:
        return IsOrgOperator().has_permission(request, None)
    context = request_authorization(request, fresh=True)
    if context is not None:
        return bool(context.has_org_action(MANAGE))
    gate = getattr(provider, "has_org_action", None)
    return bool(callable(gate) and gate(request.user, request.auth.organization.key, MANAGE))


def describe_source(request, source_id):
    """Choose create/edit only from an authoritative, scoped read, never a 404 guess."""
    source = wizard.visible(request, "source").filter(pk=source_id).first()
    if source is None:
        raise NotFound("The selected source is unavailable.")
    exists = BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                                        source_type="agent", source_ref_id=source_id).exists()
    if exists:
        # A hidden configuration or linked resource must fail, not be described
        # as an unconfigured source that the caller can overwrite.
        return {"mode": "edit", "flow": "1.4", **wizard_backup.describe(request, source_id)}
    return {"mode": "create", "flow": "1.4", "source": {"id": source.pk, "name": source.name,
            "status": source.status, "availability": source.availability, "os_name": source.os_name},
            "backup_config": None, "starts_backup": False, "recorded_status_only": True}


def _assert_configure(request):
    if not can_configure(request):
        raise PermissionDenied("The connected account is not authorized to create backup configurations.")


def _plan(request, draft, *, lock=False):
    wizard.assert_editable(draft)
    choice = draft.selection
    if draft.kind != "backup" or any(field not in choice for field in (
        "configuration_name", "source_id", "source_path", "repository_id", "run_now",
    )):
        raise wizard.DraftConflict("Provide the configuration name, Agent, exact source directory, repository and whether to start once.")
    wizard.validate_selection(request, draft.kind, choice)
    source = wizard_backup._one(wizard.visible(request, "source").filter(pk=choice["source_id"]), lock=lock)
    if not source or source.availability != source.Availability.ONLINE or source.status != source.Status.ACTIVE:
        raise wizard.DraftConflict("The selected Agent must be active and online.")
    if BackupConfig.objects.filter(organization_id=request.auth.organization_id, source_type="agent", source_ref_id=source.pk).exists():
        raise wizard.DraftConflict("This Agent already has a backup configuration. Use flow 1.4 to review and explicitly edit the existing configuration.")
    repository = wizard_backup._one(wizard.visible(request, "repository").filter(pk=choice["repository_id"]), lock=lock)
    if not repository or repository.status != repository.Status.CREATED or repository.repo_type != repository.Type.S3:
        raise wizard.DraftConflict("Select an existing, ready S3-compatible repository.")
    rules = {}
    for kind, fields in (
        ("policy", ("schedule", "retention")),
        ("filter", ("ignore_patterns", "ignore_cache_directories", "large_file_limit_enabled",
                    "large_file_bytes_max", "current_filesystem_only")),
    ):
        identifier = choice.get(kind + "_id")
        if identifier is None:
            rules[kind] = None
            continue
        row = wizard_backup._one(wizard.visible(request, kind).filter(pk=identifier), lock=lock)
        if not row or not row.is_active:
            raise wizard.DraftConflict("A selected policy or filter is inactive or unavailable.")
        rules[kind] = {"id": row.pk, "name": row.name, "revision": row.updated_at.isoformat(),
                       **{field: getattr(row, field) for field in fields}}
    policy = rules["policy"]
    scheduled = bool(policy and (policy["schedule"] or {}).get("enabled", False))
    if scheduled or choice["run_now"]:
        wizard_backup._assert_run(request)
        assert_resource_access(request, "node", source.pk, action=wizard_backup.ACTION)
        assert_resource_access(request, "repository", repository.pk, action=wizard_backup.ACTION)
    payload = {
        "name": choice["configuration_name"], "source_type": "agent", "source_ref_id": source.pk,
        "repository_id": repository.pk, "repository_endpoint_type": BackupConfig.RepositoryEndpointType.EXTERNAL,
        "backup_policy_id": choice.get("policy_id"),
        "file_filter_rule_id": choice.get("filter_id"),
        "directories": [{"path": choice["source_path"], "path_type": "directory"}],
    }
    assert_scheduled_config_write(request, payload)
    plan = {
        "operation": SAVE_AND_RUN if choice["run_now"] else SAVE,
        "draft_id": str(draft.pk), "version": draft.version, "organization": request.auth.organization.key,
        "configuration_name": payload["name"],
        "source": {"id": source.pk, "name": source.name, "revision": source.updated_at.isoformat()},
        "repository": {"id": repository.pk, "name": repository.name, "revision": repository.updated_at.isoformat(),
                       "endpoint_type": payload["repository_endpoint_type"]},
        "directories": [choice["source_path"]], **rules,
        "run_now": choice["run_now"], "scheduled_backup_enabled": scheduled,
        "source_check": "agent_directory_probe_after_confirmation_before_create", "filter_preview": "not_performed",
        "modifies_existing_resources": False,
    }
    return plan, payload


def _binding(draft, plan):
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"id": str(draft.pk), "key": str(draft.owner_key_id), "device": draft.device_id, "version": draft.version, "digest": digest}


def preview(request, draft):
    _assert_configure(request)
    plan, _ = _plan(request, draft)
    return {"checklist": plan, "confirmation_token": signing.dumps(_binding(draft, plan), salt=TOKEN_SALT),
            "confirmation_required": True}


def _confirm(draft, plan, *, bound, version, confirmed):
    if draft.version != version or confirmed != plan["operation"] or bound != _binding(draft, plan):
        raise wizard.DraftConflict("The confirmation or resources changed. Review and confirm a new checklist.")


def _probe(*, org_id, source_id, path):
    # The synchronous Agent request must commit its NodeTask before waiting.
    # This function runs outside the configuration write transaction.
    try:
        result = get_backup_source_path_info(organization_id=org_id, source_id=f"agent:{source_id}", path=path,
                                              wait_timeout_seconds=8, include_metadata=False)
    except (BackupSourceDirectoryError, LookupError, OSError, DjangoValidationError, AppError):
        raise wizard.DraftConflict("The Agent could not verify the selected directory. No configuration was created.") from None
    if (not isinstance(result, dict) or result.get("exists") is not True or result.get("is_dir") is not True
            or result.get("node_id") != source_id or result.get("path") != path):
        raise wizard.DraftConflict("The Agent did not verify the exact directory. No configuration was created.")


def receipt(request, draft):
    result = draft.execution_receipt
    if not result or "operation" not in result or not _visible_config(request, result["backup_config_id"]):
        raise PermissionDenied("The saved configuration is no longer visible.")
    return wizard_backup.receipt(request, draft)


def _visible_config(request, config_id):
    from apps.iam.resource_access import filter_resource_queryset

    return filter_resource_queryset(request, BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                                                                         pk=config_id), "backup_config", action="resource.view").exists()


def _replay(request, draft, version, confirmed):
    if draft.version != version or draft.execution_receipt.get("operation") != confirmed:
        raise wizard.DraftConflict("A different operation already completed for this draft.")
    return receipt(request, draft)


def submit(request, draft_id, *, version, confirmation_token, confirmed):
    _assert_configure(request)
    draft = wizard.get(request, draft_id)
    if draft.execution_receipt:
        return _replay(request, draft, version, confirmed)
    try:
        bound = signing.loads(confirmation_token, salt=TOKEN_SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The configuration checklist confirmation is invalid or expired.") from None
    plan, _ = _plan(request, draft)
    _confirm(draft, plan, bound=bound, version=version, confirmed=confirmed)
    _probe(org_id=request.auth.organization_id, source_id=plan["source"]["id"], path=plan["directories"][0])
    return _commit(request, draft_id, version=version, confirmed=confirmed, bound=bound)


class _InitialRunRejected(Exception):
    pass


def _start_once(request, draft, config):
    try:
        with transaction.atomic():
            wizard_backup._assert_run(request)
            assert_backup_config_execution(request, config.pk)
            data = start_backup_tasks(organization_id=request.auth.organization_id, backup_config_ids=[config.pk],
                                      requested_by_id=request.user.pk, trigger_type="manual",
                                      idempotency_key=f"wizard-config:{draft.pk}:{draft.version}")
            row = data["results"][0] if len(data["results"]) == 1 else {}
            if row.get("status") != "created" or not row.get("task_uuid"):
                raise _InitialRunRejected()
            return {"task_id": row["task_id"], "task_uuid": row["task_uuid"], "state": "submitted", "initial_backup": "submitted"}
    except (DjangoValidationError, AppError, PermissionDenied, _InitialRunRejected):
        return {"initial_backup": "rejected", "next_action": "review_and_confirm_a_run_only_draft"}


@transaction.atomic
def _commit(request, draft_id, *, version, confirmed, bound):
    wizard_backup._lock_identity(request)
    _assert_configure(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        return _replay(request, draft, version, confirmed)
    plan, payload = _plan(request, draft, lock=True)
    _confirm(draft, plan, bound=bound, version=version, confirmed=confirmed)
    try:
        config = create_user_backup_config(organization_id=request.auth.organization_id, user_id=request.user.pk, data=payload)
    except (DjangoValidationError, AppError):
        raise wizard.DraftConflict("HFL did not accept the new configuration. Review the source and repository prerequisites.") from None
    result = {"draft_id": str(draft.pk), "version": version, "operation": confirmed, "backup_config_id": config.pk,
              "state": "configuration_saved", "initial_backup": "not_requested"}
    if plan["run_now"]:
        result.update(_start_once(request, draft, config))
    draft.execution_receipt = result
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)
