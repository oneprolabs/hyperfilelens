"""Use the existing restore domain with pinned snapshots and skip-only conflicts."""
from pathlib import PurePosixPath, PureWindowsPath

from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_extended
from apps.iam.resource_access import assert_resource_access, filter_resource_queryset, record_resource_owner
from apps.protection.api.execution_access import assert_backup_config_execution
from apps.protection.models import BackupConfig, BackupSourceSnapshotDirectory
from apps.restore.models import RestorePlan, RestoreRecord
from apps.restore.services import interface as restores
from apps.restore.services.target_validation import validate_restore_targets
from apps.task.models import Task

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


def _safe_target(request, node, target, source_node, source_paths):
    # Existing business data must never be the destination, even for skip mode.
    paths = list(BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                 source_type="agent", source_ref_id=node.pk).values_list("directories__path", flat=True))
    if node.pk == source_node.pk:
        paths.extend(source_paths)
    if any(path and not _separate_path(target, path) for path in paths):
        raise ValidationError("Restore into a separate directory outside all configured backup source directories.")


def _summary(node):
    return {"id": node.pk, "name": node.name, "revision": node.updated_at.isoformat()}


def plan(request, draft, *, lock=False):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is not authorized for this restore operation.")
    selection = draft.selection
    action = MANAGE if draft.kind == "restore_plan" else RUN
    plan_row = None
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
    else:
        if not all(selection.get(field) for field in ("source_id", "snapshot_id", "source_path", "target_path")):
            raise ValidationError("Select an Agent, exact snapshot directory, recovery point and separate destination.")
        source_id = selection["source_id"]
        target_id = selection.get("target_source_id", source_id)
        source_path, target_path = selection["source_path"], selection["target_path"]
    # Existing plans were not necessarily created by this API; revalidate paths.
    wizard.validate_path(source_path)
    wizard.validate_path(target_path)
    source = _node(request, source_id, action, lock)
    target = source if target_id == source_id else _node(request, target_id, action, lock)
    if target.pk == source.pk:
        assert_resource_access(request, "node", target.pk, action=action)
    if draft.kind != "restore_plan" and (target.status != target.Status.ACTIVE or target.availability != target.Availability.ONLINE):
        raise wizard.DraftConflict("The target Agent must be active and online.")
    snapshot = _one(wizard.visible(request, "snapshot").filter(pk=selection.get("snapshot_id"),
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
    directories = list(snapshot.directories.filter(organization_id=request.auth.organization_id,
                       status=BackupSourceSnapshotDirectory.Status.AVAILABLE).order_by("pk"))
    directory = next((row for row in directories if row.source_path == source_path), None)
    if directory is None or sum(row.source_path == source_path for row in directories) != 1:
        raise ValidationError("Select one unambiguous, available backed-up directory.")
    repository = _one(wizard.visible(request, "repository").filter(pk=directory.repository_id), lock)
    if repository is None:
        raise NotFound("The recovery point repository is unavailable.")
    assert_resource_access(request, "repository", repository.pk, action=action)
    _safe_target(request, target, target_path, source, [row.source_path for row in directories])
    if plan_row is not None and (plan_row.backup_config_id != config.pk
                                or plan_row.backup_config_dir_id != directory.backup_config_dir_id):
        raise ValidationError("The selected recovery point does not match this restore plan.")
    config_directory = config.directories.filter(pk=directory.backup_config_dir_id, path=source_path).first()
    if draft.kind == "restore_plan" and config_directory is None:
        raise ValidationError("A reusable plan requires an existing configured backup directory.")
    operation = {"restore": "restore_once", "restore_plan": "create_restore_plan",
                 "restore_plan_run": "run_restore_plan"}[draft.kind]
    return {"operation": operation, "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "source": _summary(source), "target": _summary(target),
            "source_path": source_path, "target_path": target_path, "conflict_mode": "skip", "overwrites": False,
            "backup_config": {"id": config.pk, "revision": config.updated_at.isoformat()},
            "snapshot": {"id": snapshot.pk, "snapshot_uid": snapshot.snapshot_uid,
                         "created_at": snapshot.created_at.isoformat(), "revision": snapshot.updated_at.isoformat()},
            "directory": {"id": directory.pk, "backup_config_dir_id": directory.backup_config_dir_id,
                          "revision": directory.updated_at.isoformat(), "kopia_snapshot_id": directory.kopia_snapshot_id,
                          "path_type": directory.path_type},
            "repository": {"id": repository.pk, "name": repository.name, "revision": repository.updated_at.isoformat()},
            "restore_plan": ({"id": plan_row.pk, "revision": plan_row.updated_at.isoformat()} if plan_row else None),
            "starts_restore": draft.kind != "restore_plan", "automatic_execution": False,
            "admission_check": "repository connectivity checked after confirmation; target files are not previewed"}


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
    validation = validate_restore_targets(organization_id=org_id, requested_by_id=request.user.pk, targets=[{
        "key": str(draft.pk), "target_type": "agent", "target_ref_id": plan["target"]["id"],
        "source_snapshot_id": plan["snapshot"]["id"],
        "source_snapshot_directory_ids": [plan["directory"]["id"]],
    }])
    if validation.get("status") != "success":
        raise wizard.DraftConflict("The target Agent cannot access the recovery point repository; no restore was submitted.")
    if draft.kind == "restore_plan_run":
        row = RestorePlan.objects.get(organization_id=org_id, pk=plan["restore_plan"]["id"])
        record = restores.run_restore_plan(organization_id=org_id, plan=row, user_id=request.user.pk,
                     idempotency_key=f"wizard:{draft.pk}:{draft.version}", source_snapshot_id=plan["snapshot"]["id"])
    else:
        record = restores.create_manual_restore_record(organization_id=org_id, user_id=request.user.pk, data={
            "source_type": "agent", "source_ref_id": plan["source"]["id"], "source_snapshot_id": plan["snapshot"]["id"],
            "target_type": "agent", "target_ref_id": plan["target"]["id"], "target_path": plan["target_path"],
            "scope": "snapshot", "conflict_mode": "skip", "idempotency_key": f"wizard:{draft.pk}:{draft.version}",
            "items": [{"source_snapshot_directory_id": plan["directory"]["id"], "selected_paths": []}],
        })
    return {"state": "submitted", "restore_record_id": record.pk, "task_id": record.task_id,
            "task_uuid": str(record.task_uuid), "source_snapshot_id": plan["snapshot"]["id"]}


def check_receipt(request, draft):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account no longer has access to this operation.")
    data = draft.execution_receipt
    if "restore_plan_id" in data:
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
