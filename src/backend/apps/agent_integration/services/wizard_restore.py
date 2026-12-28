"""Use the existing restore domain with pinned snapshots and skip-only conflicts."""
from pathlib import PurePosixPath, PureWindowsPath

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_backup, wizard_extended, wizard_restore_plan
from apps.agent_integration.services import wizard_restore_destinations as destinations
from apps.agent_integration.services.access import lock_identity
from apps.iam.resource_access import assert_resource_access, filter_resource_queryset, record_resource_owner
from apps.protection.api.execution_access import assert_backup_config_execution
from apps.protection.models import BackupConfig, BackupSourceSnapshotDirectory
from apps.restore.models import RestorePlan, RestoreRecord
from apps.restore.services import interface as restores
from apps.restore.services.target_validation import validate_restore_targets
from apps.task.models import Task
from common.errors.app_error import AppError

RUN = "protection.restore_plans.run"
MANAGE = "protection.restore_plans.manage"


def can(request, kind):
    return wizard_extended.authorized(request, MANAGE if kind == "restore_plan" else RUN, "restore_plan")


def _one(rows, lock):
    return (rows.select_for_update() if lock else rows).first()


def _node(request, pk, action, lock):
    node = _one(wizard.visible(request, "source").filter(pk=pk), lock)
    if node is None:
        raise NotFound("Selected Agent is unavailable.")
    assert_resource_access(request, "node", node.pk, action=action)
    return node


def _separate_path(target, source):
    path = PureWindowsPath if PureWindowsPath(target).drive else PurePosixPath
    a, b = path(target), path(source)
    return a != b and a not in b.parents and b not in a.parents


def _safe_targets(request, target_id, targets, source_id, source_paths):
    # Existing business data must never be the destination, even for skip mode.
    paths = list(BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                 source_type="agent", source_ref_id=target_id).values_list("directories__path", flat=True))
    if target_id == source_id:
        paths.extend(source_paths)
    if any(path and not _separate_path(target, path) for target in targets for path in paths):
        raise ValidationError("Restore into a separate directory outside all configured backup source directories.")


def _summary(node):
    return {"id": node.pk, "name": node.name, "revision": node.updated_at.isoformat()}


def _batch_selection(selection):
    scope = selection.get("scope")
    if scope == "snapshot" and not (selection.keys() & {"mappings", "source_path"}):
        target_id, target_root = selection.get("target_source_id"), selection.get("target_path")
        if target_id and target_root:
            return target_id, target_root
    if scope == "paths" and not (selection.keys() & {"target_source_id", "target_path", "source_path"}):
        mappings = selection.get("mappings", [])
        if mappings and all(row["scope"] == "paths" and "mapping_id" not in row for row in mappings):
            target_ids = {row["target_source_id"] for row in mappings}
            if len(target_ids) == 1:
                return mappings[0]["target_source_id"], mappings[0]["target_path"]
            raise ValidationError("One restore task requires a single target Agent.")
    raise ValidationError("Choose the entire snapshot and one target, or provide mappings for selected directories.")


def _batch_plan(request, draft, source, target, snapshot, directories, base_path, *, lock):
    selection = draft.selection
    scope = selection["scope"]
    available = [row for row in directories if row.status == BackupSourceSnapshotDirectory.Status.AVAILABLE]
    if scope == "snapshot":
        selected = [(row, base_path) for row in available]
    else:
        selected = []
        seen = set()
        for mapping in selection["mappings"]:
            path = mapping["source_path"]
            matches = [row for row in available if row.source_path == path]
            if len(matches) != 1 or matches[0].pk in seen:
                raise ValidationError({"source_path": path, "detail": "Select each available, unambiguous root once."})
            selected.append((matches[0], mapping["target_path"]))
            seen.add(matches[0].pk)
    if not selected:
        raise ValidationError("The selected recovery point has no usable backup roots.")
    input_items = []
    roots = {}
    repositories = {}
    for directory, target_root in selected:
        if not directory.kopia_snapshot_id or directory.backup_config_id != snapshot.backup_config_id:
            raise ValidationError({"source_path": directory.source_path, "detail": "The backup root is unavailable."})
        if directory.repository_id not in repositories:
            repository = _one(wizard.visible(request, "repository").filter(pk=directory.repository_id), lock)
            if repository is None:
                raise ValidationError({"source_path": directory.source_path, "detail": "The repository is unavailable."})
            assert_resource_access(request, "repository", repository.pk, action=RUN)
            repositories[repository.pk] = _summary(repository)
        roots[directory.pk] = (directory, target_root)
        input_items.append({"source_snapshot_directory_id": directory.pk, "selected_paths": [],
                            "target_path": target_root, "conflict_mode": "skip"})
    # This is the console's manual restore expansion, including its collision naming.
    expanded = restores._expanded_directories(organization_id=request.auth.organization_id,
                                                source_snapshot=snapshot, item_inputs=input_items)
    mappings = []
    final_paths = []
    for item in expanded:
        directory, target_root = roots[item["source_snapshot_directory_id"]]
        final_path = item["target_path"]
        wizard.validate_path(final_path)
        if any(not _separate_path(final_path, previous) for previous in final_paths):
            raise ValidationError({"target_path": final_path, "detail": "Restore destinations overlap."})
        final_paths.append(final_path)
        mappings.append({"directory_id": directory.pk, "directory_revision": directory.updated_at.isoformat(),
                         "kopia_snapshot_id": directory.kopia_snapshot_id, "source_path": directory.source_path,
                         "path_type": directory.path_type, "target_root": target_root, "target_path": final_path,
                         "repository_id": directory.repository_id})
    target_roots = list(dict.fromkeys(root for _, root in selected))
    _safe_targets(request, target.pk, target_roots + final_paths, source.pk, [row.source_path for row in directories])
    target_summary = wizard_restore_plan._node_summary(target)
    roots = [{"target": target_summary, "path": path} for path in target_roots]
    return {"scope": scope, "target_path": base_path, "mappings": mappings, "repositories": list(repositories.values()),
            "directory_roots": roots, "unavailable_roots": [row.source_path for row in directories
                                  if row.status != BackupSourceSnapshotDirectory.Status.AVAILABLE],
            "items": input_items}


def _inspect_directory_plan(request, draft, current):
    roots = current["directory_roots"]
    depths, ancestors = destinations.hierarchy(request, roots,
        allow_create=draft.selection.get("create_missing_target_directories", False))
    steps = destinations.creation_steps(roots, depths).values()
    if any(depth > 1 for depth in depths):
        source_paths = BackupSourceSnapshotDirectory.objects.filter(organization_id=request.auth.organization_id,
                            source_snapshot_id=current["snapshot"]["id"]).values_list("source_path", flat=True)
        _safe_targets(request, current["target"]["id"], [step["path"] for step in steps], current["source"]["id"], source_paths)
    actions = [{**root, "action": "reuse"} for root, depth in zip(roots, depths, strict=True) if not depth]
    actions.extend({**step, "action": "create"} for step in steps)
    return {**current, "directory_depths": depths, "reused_ancestors": ancestors,
            "target_directories": actions, "creates_target_directories": any(depths)}


def _is_batch(draft):
    return draft.kind == "restore" and bool(draft.selection.keys() & {"scope", "mappings", "create_missing_target_directories"})


def plan(request, draft, *, lock=False, inspect_directories=True):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is not authorized for this restore operation.")
    selection = draft.selection
    action = MANAGE if draft.kind == "restore_plan" else RUN
    plan_row = None
    batch = _is_batch(draft)
    if draft.kind == "restore_plan_run":
        if not selection.get("plan_id"):
            raise ValidationError("Select an existing restore plan.")
        plan_row = _one(wizard.visible(request, "restore_plan").filter(pk=selection["plan_id"]), lock)
        if plan_row is None:
            raise NotFound("Restore plan is unavailable.")
        assert_resource_access(request, "restore_plan", plan_row.pk, action=RUN)
        if (not plan_row.enabled or plan_row.source_type != "agent" or plan_row.target_type != "agent"
                or plan_row.conflict_mode != "skip" or plan_row.scope != "paths"):
            raise ValidationError("Select an enabled Agent path plan with skip-only conflicts; overwrite is forbidden.")
        source_id, target_id = plan_row.source_ref_id, plan_row.target_ref_id
        source_path, target_path = plan_row.source_path, plan_row.restore_dir
    elif batch:
        source_id, source_path = selection.get("source_id"), None
        if not source_id or not selection.get("snapshot_id"):
            raise ValidationError("Select a source Agent and recovery point.")
        target_id, target_path = _batch_selection(selection)
    else:
        if not all(selection.get(field) for field in ("source_id", "snapshot_id", "source_path", "target_path")):
            raise ValidationError("Select an Agent, exact snapshot directory, recovery point and separate destination.")
        source_id = selection["source_id"]
        target_id = selection.get("target_source_id", source_id)
        source_path, target_path = selection["source_path"], selection["target_path"]
    # Existing plans were not necessarily created by this API; revalidate paths.
    if source_path is not None:
        wizard.validate_path(source_path)
    wizard.validate_path(target_path)
    source = _node(request, source_id, action, lock)
    target = source if target_id == source_id else _node(request, target_id, action, lock)
    if target.pk == source.pk:
        assert_resource_access(request, "node", target.pk, action=action)
    if draft.kind != "restore_plan" and (target.status != target.Status.ACTIVE or target.availability != target.Availability.ONLINE):
        raise wizard.DraftConflict("The target Agent must be active and online.")
    visibility = "restore_snapshot" if draft.kind == "restore" else "snapshot"
    snapshot = _one(wizard.visible(request, visibility).filter(pk=selection.get("snapshot_id"),
                    source_type="agent", source_ref_id=source.pk), lock)
    if snapshot is None:
        raise NotFound("Select an available recovery point belonging to this source.")
    config = _one(filter_resource_queryset(request, BackupConfig.objects.filter(
                  pk=snapshot.backup_config_id, organization_id=request.auth.organization_id),
                  "backup_config", action="resource.view"), lock)
    if config is None:
        raise NotFound("The snapshot's backup configuration is unavailable.")
    assert_resource_access(request, "backup_config", config.pk, action=action)
    if action == RUN:
        assert_backup_config_execution(request, config.pk, action=RUN)
    snapshot_info = {"id": snapshot.pk, "snapshot_uid": snapshot.snapshot_uid,
                     "created_at": snapshot.created_at.isoformat(), "revision": snapshot.updated_at.isoformat()}
    common = {"draft_id": str(draft.pk), "version": draft.version, "organization": request.auth.organization.key,
              "source": _summary(source), "target": _summary(target), "conflict_mode": "skip", "overwrites": False,
              "backup_config": {"id": config.pk, "revision": config.updated_at.isoformat()}, "snapshot": snapshot_info,
              "starts_restore": draft.kind != "restore_plan", "automatic_execution": False,
              "admission_check": "repository connectivity checked after confirmation; target files are not previewed"}
    directory_rows = snapshot.directories.filter(organization_id=request.auth.organization_id).order_by("pk")
    if batch:
        directories = list(directory_rows.select_for_update() if lock else directory_rows)
        common.update(source=wizard_restore_plan._node_summary(source), target=wizard_restore_plan._node_summary(target))
        common["snapshot"]["status"] = snapshot.status
        current = {**common, "operation": "restore_once",
                   **_batch_plan(request, draft, source, target, snapshot, directories, target_path, lock=lock)}
        return _inspect_directory_plan(request, draft, current) if inspect_directories else current
    directories = list(directory_rows.filter(status=BackupSourceSnapshotDirectory.Status.AVAILABLE))
    directory = next((row for row in directories if row.source_path == source_path), None)
    if directory is None or sum(row.source_path == source_path for row in directories) != 1:
        raise ValidationError("Select one unambiguous, available backed-up directory.")
    repository = _one(wizard.visible(request, "repository").filter(pk=directory.repository_id), lock)
    if repository is None:
        raise NotFound("The recovery point repository is unavailable.")
    assert_resource_access(request, "repository", repository.pk, action=action)
    _safe_targets(request, target.pk, [target_path], source.pk, [row.source_path for row in directories])
    if plan_row is not None and (plan_row.backup_config_id != config.pk
                                or plan_row.backup_config_dir_id != directory.backup_config_dir_id):
        raise ValidationError("The selected recovery point does not match this restore plan.")
    config_directory = config.directories.filter(pk=directory.backup_config_dir_id, path=source_path).first()
    if draft.kind == "restore_plan" and config_directory is None:
        raise ValidationError("A reusable plan requires an existing configured backup directory.")
    operation = {"restore": "restore_once", "restore_plan": "create_restore_plan",
                 "restore_plan_run": "run_restore_plan"}[draft.kind]
    return {**common, "operation": operation, "source_path": source_path, "target_path": target_path,
            "directory": {"id": directory.pk, "backup_config_dir_id": directory.backup_config_dir_id,
                          "revision": directory.updated_at.isoformat(), "kopia_snapshot_id": directory.kopia_snapshot_id,
                          "path_type": directory.path_type},
            "repository": _summary(repository),
            "restore_plan": ({"id": plan_row.pk, "revision": plan_row.updated_at.isoformat()} if plan_row else None)}


def execute(request, draft, plan):
    org_id = request.auth.organization_id
    if draft.kind == "restore_plan":
        row = restores.create_restore_plan(organization_id=org_id, data={
            "backup_config_id": plan["backup_config"]["id"],
            "backup_config_dir_id": plan["directory"]["backup_config_dir_id"], "scope": "paths",
            "source_type": "agent", "source_ref_id": plan["source"]["id"], "source_path": plan["source_path"],
            "target_type": "agent", "target_ref_id": plan["target"]["id"], "restore_dir": plan["target_path"],
            "conflict_mode": "skip", "enabled": True,
        })
        record_resource_owner(organization_id=org_id, resource_type="restore_plan", resource_id=row.pk, owner_id=request.user.pk)
        return {"state": "plan_saved", "restore_plan_id": row.pk, "starts_restore": False}
    items = [{"source_snapshot_directory_id": plan["directory"]["id"], "selected_paths": []}]
    _admit(request, draft, plan, items)
    return _submit_record(request, draft, plan, items)


def _admit(request, draft, plan, items):
    org_id = request.auth.organization_id
    target = {"target_type": "agent", "target_ref_id": plan["target"]["id"],
              "source_snapshot_id": plan["snapshot"]["id"]}
    batch = "mappings" in plan
    probes = [{**target, "key": str(item["source_snapshot_directory_id"]) if batch else str(draft.pk),
               "source_snapshot_directory_ids": [item["source_snapshot_directory_id"]]} for item in items]
    validation = validate_restore_targets(organization_id=org_id, requested_by_id=request.user.pk, targets=probes)
    if validation.get("status") != "success":
        if batch:
            failed_keys = {result["key"] for result in validation.get("results", []) if result["status"] != "success"}
            raise wizard.DraftConflict({"error_code": "AGENT_INTEGRATION.RESTORE_REPOSITORY_ADMISSION_FAILED",
                "detail": "Repository admission failed; no restore was submitted.",
                "source_path": [mapping["source_path"] for mapping in plan["mappings"]
                                        if str(mapping["directory_id"]) in failed_keys]})
        raise wizard.DraftConflict("The target Agent cannot access the recovery point repository; no restore was submitted.")


def _provision(request, current, approved_depths, revalidate):
    roots = current["directory_roots"]
    missing = destinations.creation_steps(roots, current["directory_depths"])
    reviewed = destinations.creation_steps(roots, approved_depths)
    outcomes = [(item, {**item, "status": "not_attempted" if key in missing else "reused", "verified": key not in missing})
                for key, item in reviewed.items()]
    error = None
    for item, outcome in outcomes:
        if outcome["status"] != "not_attempted":
            continue
        try:
            revalidate()
        except APIException:
            error = {"code": "RESTORE_CHECKLIST_CHANGED", "detail": "Reviewed resources changed during directory creation.",
                     "target_path": item["path"]}
            break
        try:
            destinations.create(request, item, outcome, enforce_protected_paths=True)
        except (destinations.DestinationConflict, PermissionDenied) as exc:
            if outcome["status"] == "not_attempted":
                outcome["status"] = "failed"
            error = {"code": getattr(exc, "reason", "TARGET_ACCESS_DENIED"),
                     "detail": getattr(exc, "message", "Directory creation is not authorized."),
                     "target_path": exc.destination["path"] if isinstance(exc, destinations.DestinationConflict) else item["path"]}
            break
    return [outcome for _, outcome in outcomes], error


def _submit_record(request, draft, plan, items):
    org_id = request.auth.organization_id
    if draft.kind == "restore_plan_run":
        row = RestorePlan.objects.get(organization_id=org_id, pk=plan["restore_plan"]["id"])
        record = restores.run_restore_plan(organization_id=org_id, plan=row, user_id=request.user.pk,
                     idempotency_key=f"wizard:{draft.pk}:{draft.version}", source_snapshot_id=plan["snapshot"]["id"])
    else:
        record = restores.create_manual_restore_record(organization_id=org_id, user_id=request.user.pk, data={
            "source_type": "agent", "source_ref_id": plan["source"]["id"], "source_snapshot_id": plan["snapshot"]["id"],
            "target_type": "agent", "target_ref_id": plan["target"]["id"], "target_path": plan["target_path"],
            "scope": plan.get("scope", "snapshot"), "conflict_mode": "skip", "idempotency_key": f"wizard:{draft.pk}:{draft.version}",
            "items": items,
        })
    return {"state": "submitted", "restore_record_id": record.pk, "task_id": record.task_id,
            "task_uuid": str(record.task_uuid), "source_snapshot_id": plan["snapshot"]["id"]}


def _submission_draft(request, draft_id, version):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.version != version or not _is_batch(draft):
        raise wizard.DraftConflict()
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is no longer authorized for this restore operation.")
    if draft.execution_receipt:
        check_receipt(request, draft)
    else:
        wizard.assert_editable(draft)
    return draft


def _bound_plan(request, draft, bound):
    current = plan(request, draft, lock=True, inspect_directories=False)
    if {key: value for key, value in bound.items() if key != "restore_depths"} != wizard_extended._binding(draft, current):
        raise wizard.DraftConflict("The draft or linked resources changed. Review and confirm a new checklist.")
    return current


def submit(request, draft_id, *, version, confirmation_token, confirmed, nas_credentials=None, repository_credentials=None):
    draft = wizard.get(request, draft_id)
    if not _is_batch(draft):
        return wizard_extended.submit(request, draft_id, version=version, confirmation_token=confirmation_token,
                                      confirmed=confirmed, nas_credentials=nas_credentials,
                                      repository_credentials=repository_credentials)
    if nas_credentials is not None or repository_credentials is not None:
        raise wizard.DraftConflict("Restore does not accept credentials in the checklist submission.")
    with wizard.restore_execution_lock(draft_id):
        with transaction.atomic():
            # Replay a durable result even if the token has since expired.
            draft = _submission_draft(request, draft_id, version)
            if draft.execution_receipt:
                return receipt(request, draft)
            try:
                bound = signing.loads(confirmation_token, salt=wizard_extended.SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
            except signing.BadSignature:
                raise wizard.DraftConflict("The checklist confirmation is invalid or expired.") from None
            current = _bound_plan(request, draft, bound)
        current = _inspect_directory_plan(request, draft, current)
        if not wizard_extended._matches_binding(bound, wizard_extended._binding(draft, current)):
            raise wizard.DraftConflict("The destination now needs additional directory creation. Review a new checklist.")
        _admit(request, draft, current, current["items"])

        def revalidate():
            with transaction.atomic():
                latest = _submission_draft(request, draft_id, version)
                _bound_plan(request, latest, bound)

        outcomes, error = _provision(request, current, bound["restore_depths"], revalidate)
        return _commit(request, draft_id, version, bound, current, outcomes, error)


@transaction.atomic
def _commit(request, draft_id, version, bound, reviewed, outcomes, error):
    draft = _submission_draft(request, draft_id, version)
    if draft.execution_receipt:
        return receipt(request, draft)
    if error is None:
        try:
            current = _bound_plan(request, draft, bound)
        except APIException:
            if not any(row["status"] == "created" for row in outcomes):
                raise
            error = {"code": "RESTORE_CHECKLIST_CHANGED", "detail": "Reviewed resources changed after directory creation."}
    if error:
        result = _not_submitted(reviewed, outcomes, error)
    else:
        try:
            with transaction.atomic():
                result = _submit_record(request, draft, current, current["items"])
        except (DjangoValidationError, AppError) as exc:
            subscription = wizard_extended.restore_subscription_error(exc, user_id=request.user.pk)
            if not any(row["status"] == "created" for row in outcomes):
                if subscription:
                    raise subscription from None
                raise wizard.DraftConflict("HFL rejected the restore admission checks; no restore was submitted.") from None
            result = _not_submitted(current, outcomes, {
                "code": subscription.code if subscription else "RESTORE_ADMISSION_REJECTED",
                "detail": subscription.title if subscription else "Restore admission failed after directory creation.",
            })
        else:
            result.update(directories=outcomes, reused_ancestors=reviewed["reused_ancestors"])
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": version, "operation": "restore_once", **result}
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)


def _not_submitted(plan, directories, error):
    return {"state": "restore_not_submitted", "starts_restore": False,
            "backup_config_id": plan["backup_config"]["id"], "source_id": plan["source"]["id"],
            "target_source_id": plan["target"]["id"], "source_snapshot_id": plan["snapshot"]["id"],
            "directories": directories, "reused_ancestors": plan["reused_ancestors"], "error": error}


def check_receipt(request, draft):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account no longer has access to this operation.")
    data = draft.execution_receipt
    if data["state"] == "restore_not_submitted":
        assert_backup_config_execution(request, data["backup_config_id"], action=RUN)
        assert_resource_access(request, "node", data["target_source_id"], action=RUN)
    elif "restore_plan_id" in data:
        row = wizard.visible(request, "restore_plan").filter(pk=data["restore_plan_id"]).first()
        if row is None:
            raise NotFound("Restore plan is unavailable.")
        assert_resource_access(request, "restore_plan", row.pk, action=MANAGE)
        assert_resource_access(request, "backup_config", row.backup_config_id, action="resource.view")
    else:
        record = RestoreRecord.objects.filter(organization_id=request.auth.organization_id, pk=data.get("restore_record_id")).first()
        if record is None:
            raise NotFound("Restore record is unavailable.")
        if record.plan_id:
            assert_resource_access(request, "restore_plan", record.plan_id, action=RUN)
        assert_backup_config_execution(request, record.backup_config_id, action=RUN)
        for repo_id in record.items.values_list("repository_id", flat=True).distinct():
            assert_resource_access(request, "repository", repo_id, action=RUN)
        assert_resource_access(request, "node", record.target_ref_id, action=RUN)


def receipt(request, draft):
    result = dict(draft.execution_receipt)
    if result.get("task_id"):
        from apps.iam.resource_access import filter_task_queryset
        task = filter_task_queryset(request, Task.objects.filter(organization_id=request.auth.organization_id,
                                    pk=result["task_id"])).first()
        if task is not None:
            result["task_status"] = task.status
    return result
