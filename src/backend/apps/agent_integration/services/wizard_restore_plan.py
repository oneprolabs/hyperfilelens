"""One source-level recovery plan, backed by the console's mapping rows.

Saving stores mappings independently of recovery points. Execution binds the
selected compatible snapshot. Approved directory creation uses the console service.
"""
import hashlib
import json

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Coalesce
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_backup, wizard_extended, wizard_restore_destinations as destinations
from apps.agent_integration.services.access import lock_identity
from apps.iam.resource_access import assert_resource_access, filter_resource_queryset, record_resource_owner
from apps.protection.api.execution_access import assert_backup_config_execution
from apps.protection.models import BackupConfig, BackupSourceSnapshot
from apps.restore.models import RestorePlan
from apps.restore.services import interface as restores
from common.errors.app_error import AppError

MANAGE = "protection.restore_plans.manage"
RUN = "protection.restore_plans.run"


def can(request, kind):
    from apps.agent_integration.services.wizard_restore import can as restore_can
    return restore_can(request, kind)


def _rows(query, lock):
    return list(query.select_for_update() if lock else query)


def _node(request, pk, action, lock):
    rows = _rows(wizard.visible(request, "source").filter(pk=pk), lock)
    if not rows:
        raise NotFound("Selected Agent is unavailable.")
    node = rows[0]
    assert_resource_access(request, "node", node.pk, action=action)
    return node


def _node_summary(node):
    # Heartbeat-only updated_at changes are not configuration revisions.
    return {"id": node.pk, "name": node.name, "role": node.role,
            "status": node.status, "availability": node.availability, "os_name": node.os_name,
            "installation_id": node.installation_id, "host_fingerprint": node.host_fingerprint}


def _mapping(row):
    return {"mapping_id": row.pk, "scope": row.scope, "source_path": row.source_path,
            "target_source_id": row.target_ref_id, "target_path": row.restore_dir,
            "target_type": row.target_type, "conflict_mode": row.conflict_mode,
            "enabled": row.enabled, "revision": row.updated_at.isoformat()}


def _context(request, source_id, *, action=MANAGE, lock=False):
    source = _node(request, source_id, action, lock)
    configs = _rows(filter_resource_queryset(request, BackupConfig.objects.filter(
        organization_id=request.auth.organization_id, source_type="agent", source_ref_id=source.pk,
    ), "backup_config", action="resource.view").order_by("pk"), lock)
    if len(configs) != 1:
        raise ValidationError("Select a source with one visible backup configuration.")
    config = configs[0]
    assert_resource_access(request, "backup_config", config.pk, action=action)
    rows = _rows(RestorePlan.objects.filter(organization_id=request.auth.organization_id,
                 source_type="agent", source_ref_id=source.pk).order_by("sort_order", "pk"), lock)
    for row in rows:
        # Do not silently omit a hidden or foreign-configuration mapping.
        assert_resource_access(request, "restore_plan", row.pk, action=action)
        if row.backup_config_id != config.pk:
            raise ValidationError("The source has mappings for another backup configuration; review them in HFL.")
    return source, config, rows


def _snapshots(request, source, config):
    # _context has already checked visibility and access to the owning config.
    return BackupSourceSnapshot.objects.filter(organization_id=request.auth.organization_id,
        source_type="agent", source_ref_id=source.pk, backup_config_id=config.pk,
        deleted_at__isnull=True, status__in=restores.RESTORABLE_SNAPSHOT_STATUSES,
    ).order_by(Coalesce("finished_at", "created_at").desc(), "-created_at", "-pk")


def _snapshot_summary(snapshot):
    return {"id": snapshot.pk, "created_at": snapshot.created_at.isoformat(),
            "finished_at": snapshot.finished_at.isoformat() if snapshot.finished_at else None,
            "status": snapshot.status}


def _active_mappings(rows):
    active = [row for row in rows if row.enabled]
    if not active or any(row.conflict_mode != "skip" or row.target_type != "agent" for row in active):
        raise ValidationError("Select an enabled Agent recovery plan with skip-only conflicts.")
    if len({row.target_ref_id for row in active}) != 1:
        raise ValidationError({"target_source_id": "One recovery run requires a single target Agent."})
    return active


def snapshot_candidates(request, source_id, *, page, page_size):
    if not can(request, "restore_plan_run"):
        raise PermissionDenied("The connected account cannot run recovery plans.")
    source, config, rows = _context(request, source_id, action=RUN)
    assert_backup_config_execution(request, config.pk, action=RUN)
    active = _active_mappings(rows)
    _node(request, active[0].target_ref_id, RUN, False)
    start = (page - 1) * page_size
    snapshots = list(_snapshots(request, source, config)[start:start + page_size + 1])
    items = []
    for snapshot in snapshots[:page_size]:
        missing_paths = []
        directory_ids = set()
        no_usable_roots = False
        for mapping in active:
            try:
                entries = restores._restore_plan_raw_item_inputs(organization_id=request.auth.organization_id,
                    snapshot=snapshot, plan=mapping)
            except DjangoValidationError:
                if mapping.scope == "paths":
                    missing_paths.append(mapping.source_path)
                else:
                    no_usable_roots = True
            else:
                directory_ids.update(item["source_snapshot_directory_id"] for item in entries)
        reason = None
        if no_usable_roots:
            reason = "no_usable_roots"
        elif missing_paths:
            reason = "missing_plan_paths"
        else:
            repository_ids = set(snapshot.directories.filter(pk__in=directory_ids).values_list("repository_id", flat=True))
            try:
                for repository_id in repository_ids:
                    _repository(request, repository_id, RUN, False)
            except (NotFound, PermissionDenied):
                reason = "repository_unavailable"
        items.append({**_snapshot_summary(snapshot), "compatible": reason is None,
                      "reason": reason, "missing_paths": missing_paths})
    return {"source_id": source.pk, "items": items, "page": page, "page_size": page_size,
            "has_next": len(snapshots) > page_size}


def _status(enabled):
    if not enabled:
        return "not_configured"
    if all(enabled):
        return "enabled"
    return "partially_enabled" if any(enabled) else "disabled"


def source_state(request, source_id):
    from apps.agent_integration.services.wizard_restore import can
    if not can(request, "restore_plan"):
        raise PermissionDenied("The connected account cannot configure recovery plans.")
    source, config, rows = _context(request, source_id)
    return {"source": _node_summary(source), "plan_count": int(bool(rows)),
            "enabled_plan_count": int(any(row.enabled for row in rows)),
            "plan_status": "enabled" if any(row.enabled for row in rows) else "disabled" if rows else "not_configured",
            "snapshot_selection": "at_execution",
            "mappings": [_mapping(row) for row in rows if row.enabled],
            "disabled_mappings": [_mapping(row) for row in rows if not row.enabled],
            "configured_paths": [{"path": row.path, "path_type": row.path_type}
                                 for row in config.directories.order_by("sort_order", "pk")],
            "supported_scopes": ["snapshot", "paths"], "recommended_scope": "snapshot",
            "read_only": True, "starts_restore": False, "creates_target_directories": False}


def _selection(selection):
    mappings = selection.get("mappings")
    if mappings is not None:
        if any(key in selection for key in ("scope", "source_path", "target_path", "target_source_id")):
            raise ValidationError("Use either mappings or a single mapping, not both.")
        return mappings
    # Legacy single-path CLI requests remain readable, but still save one
    # source-level plan without a snapshot binding.
    scope = selection.get("scope") or ("paths" if selection.get("source_path") else None)
    if scope is None or not selection.get("target_source_id") or not selection.get("target_path"):
        raise ValidationError("Choose whole snapshot or selected backed-up paths, a target Agent and destination.")
    return [{"scope": scope, "source_path": selection.get("source_path", ""),
             "target_source_id": selection["target_source_id"], "target_path": selection["target_path"]}]


def _repository(request, pk, action, lock):
    rows = _rows(wizard.visible(request, "repository").filter(pk=pk), lock)
    if not rows:
        raise NotFound("The recovery point repository is unavailable.")
    repo = rows[0]
    assert_resource_access(request, "repository", repo.pk, action=action)
    # Bind connection configuration, not volatile health/observation timestamps.
    from apps.storage.repositories.models import Credential
    configuration = {field: getattr(repo, field) for field in (
        "repository_uuid", "config", "credential_id", "nas_protocol", "bind_node_type", "bind_node_id",
        "s3_platform", "s3_bucket", "s3_bucket_mode", "removed_at",
    )}
    if repo.credential_id:
        credentials = _rows(Credential.objects.filter(pk=repo.credential_id,
                             organization_id=request.auth.organization_id), lock)
        configuration["credential_revision"] = credentials[0].updated_at if credentials else None
    fingerprint = hashlib.sha256(json.dumps(configuration, sort_keys=True, default=str).encode()).hexdigest()
    return {"id": repo.pk, "name": repo.name, "type": repo.repo_type,
            "status": repo.status, "configuration_revision": fingerprint}


def plan(request, draft, *, lock=False):
    from apps.agent_integration.services import wizard_restore
    if not wizard_restore.can(request, draft.kind):
        raise PermissionDenied("The connected account cannot configure recovery plans.")
    selection = dict(draft.selection)
    running = draft.kind == "restore_plan_run"
    action = RUN if running else MANAGE
    if running and selection.get("plan_id"):
        if selection.get("source_id"):
            raise ValidationError("Choose a source plan or a mapping ID, not both.")
        row = wizard.visible(request, "restore_plan").filter(pk=selection["plan_id"]).first()
        if row is None:
            raise NotFound("Recovery plan is unavailable.")
        assert_resource_access(request, "restore_plan", row.pk, action=RUN)
        if not row.enabled or row.source_type != "agent":
            raise ValidationError("Select an enabled Agent recovery plan mapping.")
        selection["source_id"] = row.source_ref_id
    if not selection.get("source_id"):
        raise ValidationError("Select the registered source Agent.")
    source, config, existing = _context(request, selection["source_id"], action=action, lock=lock)
    if running:
        assert_backup_config_execution(request, config.pk, action=RUN)
        active = _active_mappings(existing)
        selection["mappings"] = [_mapping(row) for row in active]
        if not selection.get("snapshot_id"):
            raise ValidationError({"snapshot_id": "Select a compatible snapshot for this run."})
        snapshots = _snapshots(request, source, config).filter(pk=selection["snapshot_id"])
        snapshot = (snapshots.select_for_update() if lock else snapshots).first()
        if snapshot is None:
            raise ValidationError({"snapshot_id": "The selected snapshot is unavailable. Choose another recovery point."})
        directories = {row.pk: row for row in _rows(snapshot.directories.filter(
            organization_id=request.auth.organization_id).order_by("pk"), lock)}
    else:
        if "snapshot_id" in selection:
            raise ValidationError({"snapshot_id": "Choose a snapshot when running the saved plan."})
        snapshot, directories = None, {}
    config_dirs = _rows(config.directories.order_by("pk"), lock)
    mappings, repositories = [], {}
    unused = list(existing)
    choices = _selection(selection)
    explicit_ids = [choice["mapping_id"] for choice in choices if choice.get("mapping_id")]
    if len(set(explicit_ids)) != len(explicit_ids):
        raise ValidationError("Select each existing mapping at most once.")
    for index, choice in enumerate(choices):
        scope = choice.get("scope")
        if scope not in ("snapshot", "paths"):
            raise ValidationError("Choose whole snapshot or selected backed-up paths explicitly.")
        source_path = choice.get("source_path", "")
        if scope == "snapshot" and source_path:
            raise ValidationError("Whole-snapshot scope must not include a source path.")
        if scope == "paths":
            wizard.validate_path(source_path)
        target_path, target_id = choice.get("target_path"), choice.get("target_source_id")
        if not target_id:
            raise ValidationError("Explicitly select the target Agent, including when restoring to the original Agent.")
        wizard.validate_path(target_path)
        target = source if target_id == source.pk else _node(request, target_id, action, lock)
        if running and (target.status != target.Status.ACTIVE or target.availability != target.Availability.ONLINE):
            raise wizard.DraftConflict("The target Agent must be active and online.")
        wizard_restore._safe_targets(request, target.pk, [target_path], source.pk, [row.source_path for row in directories.values()])
        for previous in mappings:
            if (previous["target"]["id"] == target.pk
                    and not wizard_restore._separate_path(previous["target_path"], target_path)):
                # Distinct selected roots may intentionally share one target
                # root; domain preview resolves their actual leaf destinations.
                if not (scope == previous["scope"] == "paths" and target_path == previous["target_path"]
                        and source_path != previous["source_path"]):
                    raise ValidationError("Recovery mapping destinations overlap or duplicate an entire snapshot.")
        mapping_id = choice.get("mapping_id")
        if mapping_id:
            row = next((row for row in unused if row.pk == mapping_id), None)
            if row is None:
                raise ValidationError("Select each existing mapping at most once from this source's plan.")
        else:
            candidates = [row for row in unused if row.pk not in explicit_ids]
            row = next((row for row in candidates if row.scope == scope and row.source_path == source_path),
                       candidates[0] if candidates else None)
        if row:
            unused.remove(row)
        enabled = True if running else selection.get("plan_enabled", row.enabled if row else
                                                     not existing or any(old.enabled for old in existing))
        config_directory_id = None
        if scope == "paths":
            if running:
                config_directory_id = row.backup_config_dir_id
            else:
                matching = [directory for directory in config_dirs if
                            restores._same_or_ancestor_path(directory.path, source_path)]
                if len(matching) != 1 or (matching[0].path_type == "file" and not
                        restores._same_or_ancestor_path(source_path, matching[0].path)):
                    raise ValidationError({"source_path": "Select a path covered by one configured backup root."})
                config_directory_id = matching[0].pk
        payload = {"backup_config_id": config.pk, "backup_config_dir_id": config_directory_id,
                   "scope": scope, "source_type": "agent", "source_ref_id": source.pk, "source_path": source_path,
                   "target_type": "agent", "target_ref_id": target.pk, "restore_dir": target_path,
                   "conflict_mode": "skip", "enabled": enabled, "sort_order": index}
        selected, entries = [], []
        if running:
            try:
                entries = restores._restore_plan_raw_item_inputs(organization_id=request.auth.organization_id,
                    snapshot=snapshot, plan=row)
            except DjangoValidationError:
                message = ("The selected snapshot does not cover all plan paths." if scope == "paths"
                           else "The selected snapshot has no usable backup roots.")
                raise ValidationError({"snapshot_id": message}) from None
            selected = [directories[item["source_snapshot_directory_id"]] for item in entries]
            for directory in selected:
                if directory.repository_id not in repositories:
                    repositories[directory.repository_id] = _repository(request, directory.repository_id, action, lock)
        mappings.append({"mapping_id": row.pk if row else None, "scope": scope, "source_path": source_path,
                         "target": _node_summary(target), "target_path": target_path, "conflict_mode": "skip",
                         "payload": payload, "preview": entries,
                         "directories": [{"id": item.pk, "source_path": item.source_path, "path_type": item.path_type,
                             "backup_config_dir_id": item.backup_config_dir_id, "repository_id": item.repository_id,
                             "kopia_snapshot_id": item.kopia_snapshot_id, "revision": item.updated_at.isoformat()}
                             for item in selected]})
    # Finalize selected roots together, just like execution. In particular,
    # two source roots named "data" must not preview the same output path.
    if running:
        preview = restores._finalize_restore_item_targets(
            [item for mapping in mappings for item in mapping["preview"]])
        for mapping in mappings:
            keys = {(item["source_snapshot_directory_id"], tuple(item["selected_paths"]))
                    for item in mapping["preview"]}
            mapping["preview"] = [item for item in preview
                                  if (item["source_snapshot_directory_id"], tuple(item["selected_paths"])) in keys
                                  and restores._same_or_ancestor_path(mapping["target_path"], item["target_path"])]
    snapshot_info = _snapshot_summary(snapshot) if running else None
    snapshot_selection = "explicit" if running else "at_execution"
    display = {
        "action": "start_restore" if running else "save_recovery_plan_configuration",
        "plan_count": 1, "mapping_count": len(mappings), "snapshot_selection": snapshot_selection,
        "source": {"id": source.pk, "name": source.name},
        "snapshot": snapshot_info,
        "repositories": [{"id": repo["id"], "name": repo["name"]} for repo in repositories.values()],
        "mappings": [{"scope": mapping["scope"], "source_paths": ([mapping["source_path"]] if mapping["scope"] == "paths"
                                       else [item["source_path"] for item in mapping["directories"]]),
                      "target": {key: mapping["target"][key] for key in ("id", "name")},
                      "target_path": mapping["target_path"], "enabled": mapping["payload"]["enabled"], "resulting_paths": [item["target_path"] for item in mapping["preview"]]}
                     for mapping in mappings],
        "before": [{key: value for key, value in _mapping(row).items() if key != "revision"} for row in existing],
        "disabled_mapping_ids": [] if running else [row.pk for row in unused if row.enabled],
        "plan_status": _status([mapping["payload"]["enabled"] for mapping in mappings]),
        "conflict_mode": "skip", "starts_restore": running, "writes_restored_files": running,
        "creates_target_directories": False, "automatic_execution": False,
    }
    return {"operation": "run_restore_plan" if running else "create_restore_plan", "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "source": _node_summary(source), "display": display,
            "create_missing_target_directories": selection.get("create_missing_target_directories", False),
            "backup_config": {"id": config.pk, "revision": config.updated_at.isoformat(),
                "directories": [{"id": row.pk, "path": row.path, "path_type": row.path_type} for row in config_dirs]},
            "plan_count": 1, "mapping_count": len(mappings),
            "save_effects": {"plan_records_only": not running, "starts_restore": running,
                             "writes_restored_files": running, "creates_target_directories": False}, "snapshot_selection": snapshot_selection,
            "snapshot": {**snapshot_info, "revision": snapshot.updated_at.isoformat()} if running else None,
            "before": [_mapping(row) for row in existing], "mappings": mappings,
            "disabled_mapping_ids": [] if running else [row.pk for row in unused if row.enabled],
            "repositories": list(repositories.values()), "overwrites": False,
            "starts_restore": running, "automatic_execution": False, "creates_target_directories": False,
            "admission_check": ("Destination directories are verified again and repository connectivity is checked before restoring." if running
                                else "Destination directories are verified before saving; repository connectivity and target files are not previewed.")}


def _check_repository(request, draft, reviewed):
    org_id = request.auth.organization_id
    from apps.agent_integration.services.wizard_restore import validate_restore_targets
    validation = validate_restore_targets(organization_id=org_id, requested_by_id=request.user.pk, targets=[{
        "key": str(draft.pk), "target_type": "agent", "target_ref_id": reviewed["mappings"][0]["target"]["id"],
        "source_snapshot_id": reviewed["snapshot"]["id"],
        "source_snapshot_directory_ids": sorted({directory["id"] for mapping in reviewed["mappings"]
                                                for directory in mapping["directories"]}),
    }])
    if validation.get("status") != "success":
        raise wizard.DraftConflict("The target cannot access the repository; no restore was submitted.")


def execute(request, draft, reviewed):
    org_id = request.auth.organization_id
    if draft.kind == "restore_plan_run":
        records = restores.run_restore_plans_for_source(organization_id=org_id, source_type="agent",
                   source_ref_id=reviewed["source"]["id"], user_id=request.user.pk,
                   idempotency_key=f"wizard:{draft.pk}:{draft.version}", source_snapshot_id=reviewed["snapshot"]["id"],
                   allow_multiple_target_directories=True)
        record = records[0]
        return {"state": "submitted", "restore_record_id": record.pk, "task_id": record.task_id,
                "task_uuid": str(record.task_uuid), "source_snapshot_id": reviewed["snapshot"]["id"],
                "source_id": reviewed["source"]["id"], "mapping_ids": [item["mapping_id"] for item in reviewed["mappings"]]}
    # Disable obsolete mappings before saving reused rows, avoiding old mapping
    # uniqueness conflicts. These changes are shown explicitly in the checklist.
    existing_ids = [row["mapping_id"] for row in reviewed["before"]]
    RestorePlan.objects.filter(organization_id=org_id, pk__in=existing_ids).update(enabled=False)
    saved = []
    for mapping in reviewed["mappings"]:
        if mapping["mapping_id"]:
            row = RestorePlan.objects.get(organization_id=org_id, pk=mapping["mapping_id"])
            row = restores.update_restore_plan(plan=row, data=mapping["payload"])
        else:
            row = restores.create_restore_plan(organization_id=org_id, data=mapping["payload"])
            record_resource_owner(organization_id=org_id, resource_type="restore_plan", resource_id=row.pk,
                                  owner_id=request.user.pk)
        saved.append(row.pk)
    return {"state": "plan_saved", "source_id": reviewed["source"]["id"], "plan_count": 1,
            "mapping_count": len(saved), "mapping_ids": saved, "restore_plan_id": saved[0], "restore_plan_ids": saved,
            "disabled_mapping_ids": reviewed["disabled_mapping_ids"], "snapshot_selection": "at_execution",
            "starts_restore": False, "automatic_execution": False, "creates_target_directories": False}


def check_receipt(request, draft):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account no longer has access to this operation.")
    if draft.kind == "restore_plan_run":
        from apps.agent_integration.services import wizard_restore
        for pk in draft.execution_receipt.get("mapping_ids", []):
            assert_resource_access(request, "restore_plan", pk, action=RUN)
        return wizard_restore.check_receipt(request, draft)
    if draft.execution_receipt["state"] == "plan_not_saved":
        assert_resource_access(request, "node", draft.execution_receipt["source_id"], action=MANAGE)
        for entry in draft.execution_receipt["directories"]:
            assert_resource_access(request, "node", entry["target"]["id"], action=MANAGE)
        return
    ids = draft.execution_receipt.get("restore_plan_ids") or [draft.execution_receipt["restore_plan_id"]]
    for pk in ids:
        rows = wizard.visible(request, "restore_plan").filter(pk=pk)
        row = rows.first()
        if row is None:
            raise NotFound("Recovery plan mapping is unavailable.")
        assert_resource_access(request, "restore_plan", pk, action=MANAGE)
        assert_resource_access(request, "backup_config", row.backup_config_id, action="resource.view")


def receipt(request, draft):
    if draft.kind == "restore_plan_run":
        from apps.agent_integration.services import wizard_restore
        return wizard_restore.receipt(request, draft)
    return dict(draft.execution_receipt)


def preview(request, draft):
    wizard.assert_editable(draft)
    current = plan(request, draft)
    items = destinations.destinations(current)
    review = destinations.review(request, items, allow_create=current["create_missing_target_directories"])
    mask = review["mask"]
    binding = {**wizard_extended._binding(draft, current), "create_mask": mask}
    actions = review["actions"]
    current["display"].update(target_directories=actions, creates_target_directories=bool(mask))
    current.update(target_directories=actions, creates_target_directories=bool(mask))
    current["save_effects"].update(plan_records_only=not current["starts_restore"] and not mask,
                                   creates_target_directories=bool(mask))
    return {"checklist": current, "confirmation_token": signing.dumps(binding, salt=wizard_extended.SALT),
            "confirmation_required": True}


def _verified(request, draft, *, version, confirmation_token, confirmed):
    if draft.kind not in ("restore_plan", "restore_plan_run") or draft.version != version:
        raise wizard.DraftConflict()
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is not authorized for this operation.")
    if draft.execution_receipt:
        if draft.execution_receipt.get("operation") != confirmed:
            raise wizard.DraftConflict("The confirmed operation does not match this draft.")
        check_receipt(request, draft)
        return None, 0
    wizard.assert_editable(draft)
    try:
        bound = signing.loads(confirmation_token, salt=wizard_extended.SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The checklist confirmation is invalid or expired.") from None
    mask = bound.get("create_mask")
    current = plan(request, draft, lock=True)
    items = destinations.destinations(current)
    if (type(mask) is not int or not 0 <= mask < 1 << len(items)
            or (mask and not current["create_missing_target_directories"])
            or confirmed != current["operation"]
            or bound != {**wizard_extended._binding(draft, current), "create_mask": mask}):
        raise wizard.DraftConflict("The draft or linked resources changed. Review and confirm a new checklist.")
    destinations.authorize_creations(request, items, mask)
    return current, mask


@transaction.atomic
def _prepare(request, draft_id, **confirmation):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    current, mask = _verified(request, draft, **confirmation)
    return current, mask, draft, receipt(request, draft) if current is None else None


def _store_receipt(draft, verified_operation, result):
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": draft.version,
                               "operation": verified_operation, **result}
    draft.save(update_fields=["execution_receipt"])
    return dict(draft.execution_receipt)


@transaction.atomic
def _commit(request, draft_id, directory_outcomes, **confirmation):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    current, _ = _verified(request, draft, **confirmation)
    if current is None:
        return receipt(request, draft)
    try:
        result = execute(request, draft, current)
    except (DjangoValidationError, AppError, IntegrityError) as exc:
        subscription_error = (wizard_extended.restore_subscription_error(exc, user_id=request.user.pk)
                              if draft.kind == "restore_plan_run" else None)
        if subscription_error is not None:
            raise subscription_error from None
        raise wizard.DraftConflict("HFL rejected the recovery plan operation; no plan changes or restore were accepted.") from None
    if draft.kind in ("restore_plan", "restore_plan_run"):
        # Read back the saved rows (not the input flags) in the same transaction.
        if draft.kind == "restore_plan":
            enabled = list(RestorePlan.objects.filter(organization_id=request.auth.organization_id,
                                                       pk__in=result["mapping_ids"]).values_list("enabled", flat=True))
            result.update(plan_status=_status(enabled), enabled_mapping_count=sum(enabled))
        result.update(
            directories=directory_outcomes,
            creates_target_directories=any(row["status"] == "created" for row in directory_outcomes),
        )
    return _store_receipt(draft, current["operation"], result)


@transaction.atomic
def _partial_receipt(request, draft_id, current, outcome, error, *, version, confirmed, **_):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        check_receipt(request, draft)
        return receipt(request, draft)
    if draft.version != version or draft.cancelled_at:
        raise wizard.DraftConflict("The draft changed; no plan was saved. Verify previously confirmed directories before retrying.")
    subscription_error = wizard_extended.restore_subscription_error(error, user_id=request.user.pk)
    running = draft.kind == "restore_plan_run"
    result = {
        "state": "restore_not_submitted" if running else "plan_not_saved",
        "source_id": current["source"]["id"],
        "directories": outcome, "starts_restore": False, "automatic_execution": False,
        "error": {
            "code": getattr(error, "reason", "PLAN_SAVE_REJECTED"),
            "detail": getattr(error, "message", "No recovery plan changes were saved. Verify directory results and prepare a new checklist."),
            **({"target_path": error.destination["path"]} if isinstance(error, destinations.DestinationConflict) else {}),
            **({"code": subscription_error.code, "detail": subscription_error.title,
                "next_action": subscription_error.meta["next_action"]} if subscription_error is not None else {}),
        },
    }
    if running:
        result.update(
            backup_config_id=current["backup_config"]["id"],
            target_source_id=current["mappings"][0]["target"]["id"],
            source_snapshot_id=current["snapshot"]["id"],
        )
    return _store_receipt(draft, confirmed, result)


def submit(request, draft_id, **confirmation):
    current, approved, draft, replay = _prepare(request, draft_id, **confirmation)
    if replay is not None:
        return replay
    items = destinations.destinations(current)
    running = draft.kind == "restore_plan_run"
    review = destinations.review(request, items, allow_create=current["create_missing_target_directories"],
                                 approved=approved)
    missing = review["mask"]
    outcomes = [{**item, "status": "pending" if item["action"] == "create" else "reused",
                 "verified": item["action"] != "create"} for item in review["actions"]]
    try:
        if running:
            _check_repository(request, draft, current)
        for index, item in enumerate(review["actions"]):
            if item["action"] == "create":
                # Recheck reviewed resources and identity before each remote write.
                _, _, _, replay = _prepare(request, draft_id, **confirmation)
                if replay is not None:
                    return replay
                destinations.create(request, item, outcomes[index])
        if missing:
            destinations.checks(request, items, allow_create=False)
        return _commit(request, draft_id, outcomes, **confirmation)
    except (APIException, AppError, DjangoValidationError) as exc:
        if not any(row["status"] in ("created", "creation_unconfirmed") for row in outcomes):
            raise
        # Filesystem effects are not transactional. Do not delete folders on failure;
        # expose partial results durably without claiming the plan was saved.
        return _partial_receipt(request, draft_id, current, outcomes, exc, **confirmation)
