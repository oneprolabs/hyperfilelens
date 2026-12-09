"""Confirmed path and per-source rule association edits; never start backup or edit shared rules.

Both flows reuse the same two-phase path probes and domain write. The legacy
path-only kind cannot change associations; the settings kind explicitly selects
its changed fields. Omitted fields are preserved.
"""
import hashlib
import json

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core import signing
from django.db import transaction
from apps.agent_integration.services.access import lock_identity
from common.errors.app_error import AppError
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_backup, wizard_extended, wizard_paths
from apps.iam.resource_access import assert_resource_access
from apps.protection.api.execution_access import assert_scheduled_config_write
from apps.protection.models import BackupConfig
from apps.protection.services.backup_config import _validate_directories, _same_or_ancestor_path, update_backup_config
from apps.restore.models import RestorePlan
from apps.source.services.internal.backup_source_directory import (
    BackupSourceDirectoryError, BackupSourceDirectoryForbidden, BackupSourceDirectoryInvalid,
    BackupSourceDirectoryNotFound, BackupSourceDirectoryTimeout, get_backup_source_path_info,
)
from apps.source.services.internal.source_operation_fence import (
    assert_no_active_backup_for_sources, assert_no_active_restore_for_source,
)

ACTION = "protection.backup_configurations.manage"
OPERATIONS = {"backup_paths": "update_backup_directories", "backup_settings": "update_backup_configuration"}
RULE_FIELDS = {
    "policy": ("is_active", "schedule", "retention", "throttling", "error_handling"),
    "filter": ("is_active", "ignore_patterns", "ignore_cache_directories", "large_file_limit_enabled",
               "large_file_bytes_max", "current_filesystem_only"),
}


def _rule(request, kind, identifier, *, lock=False, selected=False):
    if identifier is None:
        return None
    record = wizard_backup._one(wizard.visible(request, kind).filter(pk=identifier), lock=lock)
    if record is None:
        raise NotFound("A configured or selected policy/filter is unavailable.")
    if selected and not record.is_active:
        raise wizard.DraftConflict("Select an active policy or filter; no configuration was changed.")
    return {"id": record.pk, "name": record.name, "revision": record.updated_at.isoformat(),
            **{field: getattr(record, field) for field in RULE_FIELDS[kind]}}


def can(request, kind="backup_paths"):
    return wizard_extended.authorized(request, ACTION, "backup_config")


def plan(request, draft, *, lock=False):
    if not can(request):
        raise PermissionDenied("The connected account is not authorized to edit the backup configuration.")
    selection = draft.selection
    if not selection.get("source_id"):
        raise ValidationError("Select the configured backup source before changing configuration.")
    source, config, repository = wizard_backup.configured_source(request, selection["source_id"], lock=lock)
    assert_resource_access(request, "backup_config", config.pk, action=ACTION)
    if config.status != BackupConfig.Status.ACTIVE or source.status != source.Status.ACTIVE:
        raise wizard.DraftConflict("The source and backup configuration must be active.")
    additions, removals = selection.get("add_paths", []), selection.get("remove_paths", [])
    settings = draft.kind == "backup_settings"
    rule_changes = any(field in selection for field in ("policy_id", "filter_id")) or any(
        selection.get(field) for field in ("clear_policy", "clear_filter"))
    if not additions and not removals and not (settings and rule_changes):
        raise ValidationError("Explicitly select paths or rule associations to change; recommendations are not selections.")
    for kind in RULE_FIELDS:
        if selection.get("clear_" + kind) and kind + "_id" in selection:
            raise ValidationError("Do not select and clear the same rule association.")
    before = wizard_backup.directory_rows(config, lock=lock)
    existing = {wizard_paths.key(row["path"]): row for row in before}
    add_keys = [wizard_paths.key(path) for path in additions]
    remove_keys = [wizard_paths.key(path) for path in removals]
    if len(set(add_keys)) != len(add_keys) or len(set(remove_keys)) != len(remove_keys) or set(add_keys) & set(remove_keys):
        raise ValidationError("Path changes must be unambiguous and must not add and remove the same path.")
    if any(path in existing for path in add_keys) or any(path not in existing for path in remove_keys):
        raise ValidationError("Add only new paths and remove only exact currently configured paths.")
    after = [row["path"] for row in before if wizard_paths.key(row["path"]) not in remove_keys] + additions
    try:
        _validate_directories([{"path": path} for path in after])
    except DjangoValidationError:
        raise ValidationError("Keep at least one absolute path; duplicates and parent/child overlaps are not allowed.") from None
    if len(after) > 500:
        raise ValidationError("The resulting configured path list exceeds the checklist limit.")
    # Existing recovery-plan linkages must not be changed as an implicit side effect.
    plans = list(RestorePlan.objects.filter(organization_id=request.auth.organization_id,
                 backup_config_id=config.pk).order_by("pk").values(
                 "id", "source_path", "scope", "backup_config_dir_id", "updated_at"))
    for row in plans:
        if row["scope"] != "paths":
            continue
        matches = [path for path in after if _same_or_ancestor_path(path, row["source_path"])]
        matches.sort(key=len, reverse=True)
        current = next((item["path"] for item in before if item["id"] == row["backup_config_dir_id"]), None)
        if not matches or matches[0] != current:
            raise wizard.DraftConflict("The path change would orphan or remap an existing recovery plan; review that plan separately first.")
    linked_revision = hashlib.sha256(json.dumps(plans, sort_keys=True, default=str).encode()).hexdigest()
    if lock:
        # Lock old and newly selected rules in a deterministic order, including
        # concurrent configurations swapping two policies or filters.
        for kind, field in (("policy", "backup_policy_id"), ("filter", "file_filter_rule_id")):
            identifiers = {value for value in (getattr(config, field), selection.get(kind + "_id")) if value is not None}
            list(wizard.visible(request, kind).filter(pk__in=identifiers).order_by("pk").select_for_update())
    before_rules = {kind: _rule(request, kind, getattr(config, field), lock=lock)
                    for kind, field in (("policy", "backup_policy_id"), ("filter", "file_filter_rule_id"))}
    after_rules = dict(before_rules)
    if settings:
        for kind in RULE_FIELDS:
            if selection.get("clear_" + kind):
                after_rules[kind] = None
            elif kind + "_id" in selection:
                after_rules[kind] = _rule(request, kind, selection[kind + "_id"], lock=lock, selected=True)
    changed = {kind: (after_rules[kind] or {}).get("id") != (before_rules[kind] or {}).get("id")
               for kind in RULE_FIELDS}
    if settings and not additions and not removals and not any(changed.values()):
        raise ValidationError("The selected associations already match this configuration; no change was requested.")
    # A filter-only edit can also change future scheduled backup scope. Include
    # the effective policy and directories so it cannot bypass execution access.
    effective = {"directories": [{"path": path} for path in after]}
    if settings:
        effective.update(backup_policy_id=(after_rules["policy"] or {}).get("id"),
                         file_filter_rule_id=(after_rules["filter"] or {}).get("id"))
    assert_scheduled_config_write(request, effective, config)
    result = {"operation": OPERATIONS[draft.kind], "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "source": {"id": source.pk, "name": source.name,
            "identity_revision": wizard_backup.source_identity(source)},
            "backup_config": {"id": config.pk, "name": config.name, "revision": config.updated_at.isoformat()},
            "before": before, "after": after, "add_paths": additions,
            "remove_paths": [existing[path]["path"] for path in remove_keys], "recovery_plan_revision": linked_revision,
            "repository": {"id": repository.pk, "name": repository.name, "revision": repository.updated_at.isoformat()},
            **before_rules, "repository_endpoint_type": config.repository_endpoint_type,
            "repository_changed": False, "policy_changed": changed["policy"], "filter_changed": changed["filter"],
            "starts_backup": False, "deletes_source_files": False, "deletes_backup_data": False,
            "scheduled_effect": "Future backups, including scheduled backups, will use the saved configuration.",
            "path_verification": "Added paths are checked through the Agent after confirmation and before saving."}
    if settings:
        result.update(before_settings={"directories": [row["path"] for row in before], **before_rules},
                      after_settings={"directories": after, **after_rules},
                      shared_rules_changed=False, affected_configurations=[{"id": config.pk, "name": config.name}],
                      continue_backup=selection.get("continue_backup", False),
                      continuation_requires_new_confirmation=True,
                      scheduled_backup_enabled=bool(after_rules["policy"] and after_rules["policy"]["is_active"]
                                                    and (after_rules["policy"]["schedule"] or {}).get("enabled", False)))
    return result


def _assert_idle(request, source_id):
    assert_no_active_backup_for_sources(organization_id=request.auth.organization_id, sources=[("agent", source_id)])
    assert_no_active_restore_for_source(organization_id=request.auth.organization_id, source_type="agent", source_ref_id=source_id)


def _probe_paths(request, plan):
    # Must run after the prepare transaction commits: Agent replies need to see
    # each NodeTask row. No configuration locks are held while waiting on WSS.
    source_id = plan["source"]["id"]
    result = {}
    for path in plan["add_paths"]:
        try:
            info = get_backup_source_path_info(organization_id=request.auth.organization_id,
                       source_id=f"agent:{source_id}", path=path, include_metadata=True, wait_timeout_seconds=8)
        except (BackupSourceDirectoryError, BackupSourceDirectoryForbidden, BackupSourceDirectoryInvalid,
                BackupSourceDirectoryNotFound, BackupSourceDirectoryTimeout, DjangoValidationError, AppError):
            raise wizard.DraftConflict("An added path could not be verified; no configuration was saved.") from None
        actual = info.get("path") if isinstance(info, dict) else None
        if (not isinstance(info, dict) or info.get("exists") is not True or info.get("node_id") != source_id
                or not isinstance(actual, str) or wizard_paths.key(actual) != wizard_paths.key(path)
                or info.get("path_type") not in ("file", "directory") or info.get("selectable") is False or info.get("protected") is True):
            raise wizard.DraftConflict("An added path was missing, changed or unavailable; review the path before retrying.")
        result[path] = info
    return result


def execute(request, draft, plan, verified_paths=None):
    source_id = plan["source"]["id"]
    _assert_idle(request, source_id)
    source, config, _ = wizard_backup.configured_source(request, source_id, lock=True)
    if verified_paths is None or set(verified_paths) != set(plan["add_paths"]):
        raise wizard.DraftConflict("Added paths must be verified outside the write transaction before saving.")
    if plan["add_paths"] and source.availability != source.Availability.ONLINE:
        raise wizard.DraftConflict("The Agent must be online to validate added paths; no configuration was saved.")
    rows = {row.path: row for row in config.directories.all()}
    payload = []
    for path in plan["after"]:
        row = rows.get(path)
        if row is not None:
            payload.append({"path": path, "path_type": row.path_type, "display_name": row.display_name,
                            "estimated_size_bytes": max(0, row.estimated_size_bytes)})
        else:
            payload.append({"path": path, "path_type": verified_paths[path]["path_type"]})
    changes = {}
    if plan["add_paths"] or plan["remove_paths"]:
        changes["directories"] = payload
    if draft.kind == "backup_settings":
        for kind, field in (("policy", "backup_policy_id"), ("filter", "file_filter_rule_id")):
            if plan[kind + "_changed"]:
                changes[field] = (plan["after_settings"][kind] or {}).get("id")
    updated = update_backup_config(config=config, data=changes)
    result = {"state": "configuration_updated" if draft.kind == "backup_settings" else "directories_updated",
              "source_id": source_id, "backup_config_id": updated.pk,
              "directories": wizard_backup.directory_rows(updated), "configuration_revision": updated.updated_at.isoformat(),
              "starts_backup": False, "deletes_source_files": False, "deletes_backup_data": False}
    if draft.kind == "backup_settings":
        result.update(policy_id=updated.backup_policy_id, filter_id=updated.file_filter_rule_id,
                      shared_rules_changed=False, continue_backup=plan["continue_backup"])
        if plan["continue_backup"]:
            result["continuation"] = {"flow": "1.1", "source_id": source_id,
                                      "requires_new_checklist": True, "requires_confirmation": True}
    return result


def check_receipt(request, draft):
    if not can(request):
        raise PermissionDenied("The connected account no longer has permission to edit configured paths.")
    config = BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                 pk=draft.execution_receipt.get("backup_config_id")).first()
    if config is None:
        raise NotFound("The backup configuration is unavailable.")
    assert_resource_access(request, "backup_config", config.pk, action=ACTION)


def receipt(request, draft):
    return dict(draft.execution_receipt)


def _replay(request, draft, version, confirmed):
    if (draft.kind not in OPERATIONS or draft.version != version
            or confirmed != OPERATIONS[draft.kind] or draft.execution_receipt.get("operation") != confirmed):
        raise wizard.DraftConflict("The confirmation does not match this path-edit draft.")
    check_receipt(request, draft)
    return receipt(request, draft)


def _verified_plan(request, draft, *, version, confirmation_token, confirmed, lock=False):
    wizard.assert_editable(draft)
    if draft.kind not in OPERATIONS or draft.version != version or confirmed != OPERATIONS[draft.kind]:
        raise wizard.DraftConflict("Review and confirm this exact configured-path change.")
    try:
        bound = signing.loads(confirmation_token, salt=wizard_extended.SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The checklist confirmation is invalid or expired.") from None
    current = plan(request, draft, lock=lock)
    if bound != wizard_extended._binding(draft, current):
        raise wizard.DraftConflict("The draft, paths or linked resources changed; review a fresh checklist.")
    return current


@transaction.atomic
def _prepare(request, draft_id, **confirmation):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        return None, _replay(request, draft, confirmation["version"], confirmation["confirmed"])
    current = _verified_plan(request, draft, lock=True, **confirmation)
    try:
        _assert_idle(request, current["source"]["id"])
    except (DjangoValidationError, AppError):
        raise wizard.DraftConflict("Active source work prevents this path change; no configuration was saved.") from None
    source, _, _ = wizard_backup.configured_source(request, current["source"]["id"])
    if current["add_paths"] and source.availability != source.Availability.ONLINE:
        raise wizard.DraftConflict("The Agent must be online to validate added paths.")
    return current, None


def submit(request, draft_id, **confirmation):
    current, replay = _prepare(request, draft_id, **confirmation)
    if replay is not None:
        return replay
    verified_paths = _probe_paths(request, current)
    return _commit(request, draft_id, verified_paths, **confirmation)


@transaction.atomic
def _commit(request, draft_id, verified_paths, **confirmation):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        return _replay(request, draft, confirmation["version"], confirmation["confirmed"])
    current = _verified_plan(request, draft, lock=True, **confirmation)
    try:
        with transaction.atomic():
            result = execute(request, draft, current, verified_paths)
    except (DjangoValidationError, AppError):
        raise wizard.DraftConflict("HFL rejected the directory change; no configuration was saved.") from None
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": draft.version,
                               "operation": current["operation"], **result}
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)
