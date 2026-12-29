"""Explicit console deletion adapters behind the integration confirmation gate."""

from dataclasses import dataclass
import hashlib
import json
from uuid import UUID

from django.core import signing
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpRequest
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.request import Request

from apps.agent_integration.services import wizard
from apps.agent_integration.services.access import lock_identity
from apps.agent_integration.services.wizard_backup import TOKEN_MAX_AGE
from apps.alert.api.views.policy import AlertPolicyViewSet
from apps.iam.query_authorization import request_authorization
from apps.iam.resource_access import assert_resource_access, filter_resource_queryset
from apps.node.api.views.node_operation import NodeOperationBatchPreviewView, NodeOperationBatchStartView
from apps.node.models import Node, NodeTask
from apps.node.services.internal.bindings import collect_proxy_bindings
from apps.notification.api.views.channel import NotificationChannelViewSet
from apps.protection.api.execution_access import assert_source_cleanup
from apps.protection.api.views.backup_config import BackupConfigViewSet
from apps.protection.api.views.backup_source_snapshot import BackupSourceSnapshotViewSet
from apps.protection.api.views.file_filter_rule import FileFilterRuleViewSet
from apps.protection.api.views.policy import BackupPolicyViewSet
from apps.protection.models import BackupConfig, BackupSourceSnapshot, BackupSourceSnapshotDirectory
from apps.protection.services.backup_config_reset import _reset_block_message
from apps.protection.services.snapshot_usage import snapshot_is_protected
from apps.restore.api.views.restore_plan import RestorePlanViewSet
from apps.restore.models import RestorePlan
from apps.source.api.views.backup_selectable import BackupSelectableBulkDeleteView, BackupSelectableDeletePreflightView
from apps.source.api.views.source_tag import SourceTagDetailView, _visible_tags
from apps.source.models import SourceTagAssignment
from apps.storage.repositories.views import RepositoryViewSet
from apps.storage.services.internal.repository_cleanup import repository_cleanup_preflight
from apps.storage.services.internal.repository_workload import RepositoryWorkload, validate_repositories_for_workload
from apps.task.models import Task


KIND = "deletion"
OPERATION = "execute_deletion"
SALT = "hfl.agent_integration.deletion.v1"
MAX_TARGETS = 200


@dataclass(frozen=True)
class Spec:
    risk: str
    view: type | None = None
    bulk: bool = False
    force: bool = False
    inventory: str | None = None


SPECS = {
    "deregister_agent": Spec(
        "Removes the registered backup source. Associated configurations, recovery plans and backup data may be "
        "removed; the Agent may be uninstalled. Source files are not deleted.", force=True, bulk=True, inventory="source"),
    "deregister_nas": Spec(
        "Removes the NAS backup source and can clean up associated configurations, plans and backup data. "
        "This does not delete source files from the NAS share.", force=True, bulk=True, inventory="nas"),
    "remove_agent": Spec(
        "Removes the node and may uninstall the Agent. Forced removal may leave the local installation or data; "
        "it does not bypass active work or resource restrictions.", bulk=True, inventory="source"),
    "remove_proxy": Spec(
        "Removes the Proxy and may uninstall it. Bound resources block removal; forced removal may leave local "
        "installation or data behind.", force=True, bulk=True, inventory="proxy"),
    "delete_repository": Spec(
        "Removes the repository and attempts physical cleanup of HFL-owned backup data. This can permanently "
        "remove recovery points. Unverified data may remain for review; force does not bypass live dependencies.",
        RepositoryViewSet, bulk=True, force=True),
    "delete_backup_policy": Spec(
        "Removes the policy. A policy referenced by a backup configuration cannot be deleted. "
        "No source files, recovery points or backup data are deleted.", BackupPolicyViewSet, bulk=True),
    "delete_file_filter": Spec(
        "Removes the filter rule. A rule referenced by a backup configuration cannot be deleted. "
        "No source files, recovery points or backup data are deleted.", FileFilterRuleViewSet, bulk=True),
    "delete_snapshot": Spec(
        "Removes this recovery point and cleans up the backup data associated with it. "
        "It may no longer be possible to restore from this snapshot. Source files are not deleted.",
        BackupSourceSnapshotViewSet),
    "reset_agent_backup": Spec(
        "Resets the Agent backup configuration and cleans up its recovery points and backup data. "
        "Backups must be configured again. The Agent and source files are not deleted.", bulk=True, inventory="source"),
    "reset_nas_backup": Spec(
        "Resets the NAS backup configuration and cleans up its recovery points and backup data. "
        "Backups must be configured again. The NAS share and source files are not deleted.", bulk=True, inventory="nas"),
    "discard_failed_configuration": Spec(
        "Discards the failed backup configuration and removes its recovery plans. A configuration with "
        "snapshots cannot be discarded. Source files and backup data are not deleted.", BackupConfigViewSet),
    "delete_restore_plan": Spec(
        "Removes a saved recovery plan used by the backup configuration. It does not remove backup data, "
        "source files or previously restored files.", RestorePlanViewSet, bulk=True),
    "delete_source_tag": Spec(
        "Removes the tag and its assignments, not the tagged backup sources or their data.", SourceTagDetailView),
    "delete_alert_policy": Spec(
        "Removes the alert rule and stops future evaluation under that rule. It does not delete backup data.",
        AlertPolicyViewSet, bulk=True),
    "delete_notification_channel": Spec(
        "Removes the channel. Rules using it may stop delivering notifications to that destination. "
        "It does not delete backup data.", NotificationChannelViewSet, bulk=True),
}


def _console(request, cls, action, *, method, data=None, pk=None, initialize=True):
    """Bind a fixed console action to the authenticated identity and organization.

    No routing or authentication is delegated. In particular, external headers,
    query parameters, IDs other than the reviewed target, and arbitrary routes
    are never forwarded. The console action still runs its own permission and
    domain checks.
    """
    raw = HttpRequest()
    raw.method = method
    raw.META = {key: request.META.get(key, "") for key in ("REMOTE_ADDR", "HTTP_USER_AGENT")}
    bound = Request(raw)
    bound.user = request.user
    bound.auth = request.auth
    bound._hfl_integration_org_key = request.auth.organization.key
    bound._full_data = data or {}
    view = cls()
    view.request = bound
    view.args = ()
    view.kwargs = {"pk": pk} if pk is not None else {}
    view.action = action
    view.action_map = {method.lower(): action}
    if initialize:
        view.initial(bound, **view.kwargs)
    else:
        view.check_permissions(bound)
    return view


def _call(request, cls, action, *, method, data=None, pk=None):
    view = _console(request, cls, action, method=method, data=data, pk=pk)
    return getattr(view, action)(view.request, **view.kwargs)


def _destroy_view(request, spec, pk=None, *, read=False, initialize=True):
    action = "retrieve" if read else "destroy"
    if spec.view is SourceTagDetailView:
        action = "get" if read else "delete"
    return _console(request, spec.view, action, method="GET" if read else "DELETE", pk=pk, initialize=initialize)


def _inventory(request, operation):
    spec = SPECS[operation]
    if spec.inventory:
        return wizard.visible(request, spec.inventory).filter(is_deleted=False)
    view = _destroy_view(request, spec, read=True)
    if spec.view is SourceTagDetailView:
        return _visible_tags(view.request)
    rows = view.get_queryset()
    if operation == "discard_failed_configuration":
        rows = rows.filter(status=BackupConfig.Status.PROVISION_FAILED)
    if operation == "delete_snapshot":
        rows = rows.filter(status__in=SNAPSHOT_STATES)
    return rows


def _target(row, operation):
    item = {"id": str(row.pk)}
    if hasattr(row, "name"):
        item["name"] = row.name
    if operation == "delete_snapshot":
        item.update(snapshot_time=row.created_at.isoformat(), source_type=row.source_type, source_id=str(row.source_ref_id))
    elif operation == "delete_restore_plan":
        item.update(scope=row.scope, source_path=row.source_path, target_path=row.restore_dir, enabled=row.enabled)
    for key in ("status", "repo_type", "health", "availability"):
        if hasattr(row, key):
            item[key] = getattr(row, key)
    return item


def candidates(request, operation, *, name=None, offset=0):
    rows = _inventory(request, operation)
    if name is not None:
        if operation in {"delete_snapshot", "delete_restore_plan"}:
            raise ValidationError("Select these resources by ID, not name.")
        rows = rows.filter(name__iexact=name)
    page = list(rows.order_by("pk")[offset:offset + wizard.LIMIT + 1])
    return {"operation": operation, "items": [_target(row, operation) for row in page[:wizard.LIMIT]],
            "next_offset": offset + wizard.LIMIT if len(page) > wizard.LIMIT else None}


def validate_choice(choice):
    if set(choice) != {"deletion_operation", "target_ids", "force"}:
        raise ValidationError("Select one deletion operation, its exact IDs and mode.")
    operation, ids, force = choice["deletion_operation"], choice["target_ids"], choice["force"]
    spec = SPECS[operation]
    if len(ids) != len(set(ids)):
        raise ValidationError("Select each target only once.")
    if not spec.bulk and len(ids) != 1:
        raise ValidationError("The console supports this operation for one target at a time.")
    if force and (not spec.force or (operation == "delete_repository" and len(ids) != 1)):
        raise ValidationError("Force is not available for this operation and selection.")
    for target_id in ids:
        try:
            canonical = str(UUID(target_id)) if operation == "delete_alert_policy" else str(int(target_id))
            if canonical != target_id or (operation != "delete_alert_policy" and not 0 < int(target_id) < 2**63):
                raise ValueError
        except ValueError as exc:
            raise ValidationError("Use the exact server-provided resource IDs.") from exc
    return spec


SNAPSHOT_STATES = (
    BackupSourceSnapshot.Status.AVAILABLE, BackupSourceSnapshot.Status.PARTIAL,
    BackupSourceSnapshot.Status.DELETE_FAILED, BackupSourceSnapshot.Status.FAILED,
)


def _action_object(request, spec, pk):
    view = _destroy_view(request, spec, pk)
    try:
        return view._get(view.request, pk) if spec.view is SourceTagDetailView else view.get_object()
    except Http404 as exc:
        raise NotFound("A selected resource is unavailable.") from exc


def _source_ids(spec, ids):
    kind = "nas" if spec.inventory == "nas" else "agent"
    return [f"{kind}:{pk}" for pk in ids]


def _source_impact(org_id, kind, pk, *, lock):
    configs = BackupConfig.objects.filter(organization_id=org_id, source_type=kind, source_ref_id=pk)
    if lock:
        configs = configs.select_for_update()
    bindings = list(configs.order_by("pk").values_list("pk", "repository_id", "status"))
    counts, revision = _config_impact(org_id, [item[0] for item in bindings])
    return {"backup_configurations": len(bindings), **counts}, [bindings, revision]


def _references(rows):
    """Bind the actual reference set, not only the displayed count."""
    count = 0
    digest = hashlib.sha256()
    for pk in rows.order_by("pk").values_list("pk", flat=True).iterator():
        count += 1
        digest.update(f"{pk}\n".encode())
    return count, digest.hexdigest()


def _config_impact(org_id, config_ids):
    snapshot_count, snapshots = _references(BackupSourceSnapshot.objects.filter(
        organization_id=org_id, backup_config_id__in=config_ids, deleted_at__isnull=True))
    plan_count, plans = _references(RestorePlan.objects.filter(organization_id=org_id, backup_config_id__in=config_ids))
    return {"recovery_points": snapshot_count, "recovery_plans": plan_count}, [snapshots, plans]


def _safe_reason_codes(entries):
    return sorted({str(item["code"]) for item in entries if isinstance(item, dict) and item.get("code")})


def _reason_codes(entries, pk):
    return _safe_reason_codes(item for item in entries if item.get("source_id") in (None, pk))


def _source_review(request, operation, spec, targets, force, *, lock):
    ids = [target["id"] for target in targets]
    source_ids = _source_ids(spec, ids)
    org_id = request.auth.organization_id
    if operation.startswith("deregister_"):
        data = _call(request, BackupSelectableDeletePreflightView, "post", method="POST",
                     data={"ids": source_ids, "force": force}).data
    else:
        view = _console(request, BackupConfigViewSet, "reset", method="POST", data={"source_ids": source_ids})
        assert_source_cleanup(view.request, source_ids, config_action="protection.backup_configurations.manage")
        data = {}
    revisions = []
    for target, source_id in zip(targets, source_ids, strict=True):
        kind, pk = source_id.split(":")
        impact, revision = _source_impact(org_id, kind, int(pk), lock=lock)
        target["impact"] = impact
        revisions.append(revision)
        if data:
            target["blockers"] = _reason_codes(data["blocking"], source_id)
            target["warnings"] = _reason_codes(data["risks"], source_id)
        else:
            detail = _reset_block_message(organization_id=org_id, source_type=kind, source_ref_id=int(pk))
            if detail:
                target["blockers"] = ["active_source_operation"]
            elif not impact["backup_configurations"]:
                target["blockers"] = ["not_configured"]
    return revisions


def _node_review(request, operation, targets, force):
    org_id = request.auth.organization_id
    data = _call(request, NodeOperationBatchPreviewView, "post", method="POST",
                 data={"kind": "remove", "node_ids": [int(target["id"]) for target in targets]}).data
    eligible = {str(item["node_id"]): item for item in data["eligible"]}
    rejected = {str(item["node_id"]): item["reason"] for key, values in data.items() if key.startswith("skipped_")
                for item in values}
    revisions = []
    for target in targets:
        pk = target["id"]
        if operation == "remove_proxy":
            bindings = collect_proxy_bindings(organization_id=org_id, proxy_id=int(pk))
            target["impact"] = bindings.totals
            revisions.append(bindings.to_payload())
        if pk not in eligible:
            target["blockers"] = [rejected.get(pk, "node_not_eligible")]
        else:
            node = eligible[pk]
            conditions = [name for name in ("offline", "upgrade_required") if node.get(name)]
            target["warnings" if force else "blockers"] = conditions
            if node.get("capability_error") and not conditions:
                target["warnings" if force else "blockers"] = [node["capability_error"]]
        revisions.append(eligible.get(pk, {}))
    return revisions


def _detail_review(request, operation, target, row, force, selected_ids):
    org_id = request.auth.organization_id
    revisions = []
    if operation == "delete_repository":
        view = _destroy_view(request, SPECS[operation], row.pk)
        assert_resource_access(view.request, "repository", row.pk, action="protection.backup_data.delete")
        result = repository_cleanup_preflight(repository=row, force=force, materialize_targets=False)
        target["blockers"] = _safe_reason_codes(result["blockers"])
        target["warnings"] = _safe_reason_codes(result["warnings"])
        target["impact"] = {"backup_configurations": result["associated_source_count"],
                            "recovery_points": result["snapshot_count"], "recovery_plans": result["restore_plan_count"],
                            "historical_restore_records": result["restore_record_count"]}
        if "legacy_local_disk_preserved" in target["warnings"]:
            target["data_effect"] = "Legacy local disk data is retained; only the HFL repository registration is removed."
        else:
            target["data_effect"] = "Attempts physical cleanup of HFL backup data; unverified data can remain."
        # A target row becoming materialized does not change the physical
        # selection when the logical target key, route and ownership match.
        stable_targets = [{key: value for key, value in target.items() if key != "id"} for target in result["targets"]]
        revisions.append([{**result, "targets": stable_targets}, str(row.repository_uuid), row.config])
    elif operation in ("delete_backup_policy", "delete_file_filter"):
        field = "backup_policy_id" if operation == "delete_backup_policy" else "file_filter_rule_id"
        count, revision = _references(BackupConfig.objects.filter(organization_id=org_id, **{field: row.pk}))
        target["impact"] = {"referencing_configurations": count}
        if count:
            target["blockers"] = ["rule_in_use"]
        revisions.append(revision)
    elif operation == "delete_restore_plan":
        # The console removes saved mappings from an editable backup configuration.
        # Viewing a recovery plan alone does not authorize editing that configuration.
        view = _console(request, BackupConfigViewSet, "partial_update", method="PATCH", pk=row.backup_config_id)
        config = view.get_object()
        remaining = RestorePlan.objects.filter(organization_id=org_id, backup_config_id=config.pk).exclude(pk__in=selected_ids)
        count, revision = _references(remaining)
        target["impact"] = {"saved_recovery_mappings": 1, "remaining_mappings": count,
                            "disables_configuration_recovery_plan": bool(config.recovery_plan_enabled and not count)}
        target["source_id"] = str(row.source_ref_id)
        target["configuration_name"] = config.name
        revisions.append([config.pk, config.recovery_plan_enabled, row.target_ref_id, row.conflict_mode, revision])
    elif operation == "delete_snapshot":
        if row.status not in SNAPSHOT_STATES or row.deleted_at or snapshot_is_protected(snapshot_id=row.pk):
            target["blockers"] = ["snapshot_not_deletable"]
        try:
            validate_repositories_for_workload(organization_id=org_id, repository_ids=[row.repository_id],
                                               workload=RepositoryWorkload.SNAPSHOT_DELETE)
        except ModelValidationError:
            target["blockers"].append("snapshot_repository_not_ready")
        directories = list(BackupSourceSnapshotDirectory.objects.filter(organization_id=org_id, source_snapshot=row)
                           .order_by("pk").values_list("pk", "repository_id", "kopia_snapshot_id", "status"))
        target["impact"] = {"recovery_points": 1, "snapshot_directories": row.directory_count}
        revisions.append([row.repository_id, directories])
    elif operation == "discard_failed_configuration":
        counts, revision = _config_impact(org_id, [row.pk])
        target["impact"] = counts
        has_snapshots = BackupSourceSnapshot.objects.filter(organization_id=org_id, backup_config_id=row.pk).exists()
        if row.status != BackupConfig.Status.PROVISION_FAILED or has_snapshots or Task.objects.filter(
            organization_id=org_id, task_uuid=row.provisioning_task_uuid,
            status__in=(Task.Status.PENDING, Task.Status.RUNNING, Task.Status.WAITING, Task.Status.BLOCKED),
        ).exists():
            target["blockers"] = ["configuration_not_discardable"]
        revisions.append(revision)
    elif operation == "delete_source_tag":
        count, revision = _references(SourceTagAssignment.objects.filter(tag_id=row.pk))
        target["impact"] = {"tag_assignments": count}
        revisions.append(revision)
    elif operation == "delete_notification_channel":
        from apps.alert.models import AlertPolicy

        refs = AlertPolicy.objects.filter(
            Q(notification_channel_ids__contains=[row.pk]) | Q(notification_channel_ids__contains=[str(row.pk)]),
            organization_id=org_id)
        visible_refs = filter_resource_queryset(request, refs, "alert_policy", action="resource.view")
        target["impact"] = {"visible_referencing_alert_rules": visible_refs.count()}
        revisions.append(_references(refs)[1])
    return revisions


def _review(request, draft, *, lock=False):
    choice = draft.selection
    spec = validate_choice(choice)
    operation, ids, force = choice["deletion_operation"], choice["target_ids"], choice["force"]
    rows = _inventory(request, operation).filter(pk__in=ids).distinct()
    # Permission-scoped inventory can join tables or use DISTINCT. Lock only its
    # verified primary keys, in a consistent order, before reading the impact again.
    visible = {str(row.pk): row for row in rows}
    if visible.keys() != set(ids):
        raise NotFound("A selected resource is unavailable.")
    if lock:
        model = rows.model
        if operation == "delete_restore_plan":
            # Follow the console restore editor's configuration-before-plan lock order.
            list(BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                 pk__in={row.backup_config_id for row in visible.values()}).order_by("pk").select_for_update())
        locked = list(model._base_manager.filter(pk__in=ids).order_by("pk").select_for_update())
        if len(locked) != len(ids):
            raise NotFound("A selected resource is unavailable.")
        visible = {str(row.pk): row for row in rows}
        if visible.keys() != set(ids):
            raise NotFound("A selected resource is unavailable.")
    objects = [_action_object(request, spec, pk) if spec.view else visible[pk] for pk in ids]
    targets = [{**_target(row, operation), "blockers": [], "warnings": []} for row in objects]
    revisions = []
    if spec.inventory and not operation.startswith("remove_"):
        revisions = _source_review(request, operation, spec, targets, force, lock=lock)
    elif operation.startswith("remove_"):
        revisions = _node_review(request, operation, targets, force)
    else:
        revisions = [_detail_review(request, operation, item, row, force, ids) for item, row in zip(targets, objects, strict=True)]
    # The console can partially accept rule batches or reset per source. Do not
    # let that policy turn repository or node selections into a different batch.
    partial = operation in {"delete_backup_policy", "delete_file_filter", "reset_agent_backup", "reset_nas_backup"}
    eligible = [item["id"] for item in targets if not item["blockers"]]
    ready = bool(eligible) if partial else len(eligible) == len(targets)
    display = {"organization": request.auth.organization.name, "organization_key": request.auth.organization.key,
               "operation": operation, "mode": "force" if force else "standard", "risk": spec.risk,
               "targets": targets, "target_count": len(targets), "can_submit": ready}
    return display, _digest([display, revisions]), eligible


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _binding(draft, digest):
    return {"draft": str(draft.pk), "version": draft.version, "owner": draft.checklist_owner,
            "review": digest, "operation": OPERATION}


def preview(request, draft):
    wizard.assert_editable(draft)
    display, digest, _ = _review(request, draft)
    result = {"checklist": {"draft_id": str(draft.pk), "version": draft.version, "operation": OPERATION, "display": display}}
    if display["can_submit"]:
        result["confirmation_token"] = signing.dumps(_binding(draft, digest), salt=SALT)
    return result


def _rejected(pk, reason="console_rejected"):
    return {"id": pk, "state": "rejected", "reason": reason}


def _result(pk, response):
    if response.status_code >= 400:
        data = response.data if isinstance(response.data, dict) else {}
        return _rejected(pk, ",".join(_safe_reason_codes(data.get("blockers", []))) or "console_rejected")
    data = response.data if isinstance(response.data, dict) else {}
    if response.status_code == 202:
        task_ref = {key: data[key] for key in ("task_id", "task_uuid") if data.get(key)}
        if not task_ref and data.get("uuid"):
            task_ref["task_uuid"] = data["uuid"]
        return {"id": pk, "state": "submitted" if task_ref else "unknown", **task_ref}
    return {"id": pk, "state": "completed"}


def _execute_detail(request, operation, pk, force):
    spec = SPECS[operation]
    payload = {"force": force, "confirmation": "FORCE DELETE" if force else "DELETE"} if operation == "delete_repository" else {}
    action = "delete" if spec.view is SourceTagDetailView else "destroy"
    try:
        with transaction.atomic():
            return _result(pk, _call(request, spec.view, action, method="DELETE", data=payload, pk=pk))
    except (Http404, NotFound, ModelValidationError, APIException) as exc:
        if isinstance(exc, APIException) and exc.status_code >= 500:
            raise
        return _rejected(pk, str(getattr(exc, "default_code", "console_rejected")))


def _execute(request, draft, wanted, eligible):
    choice = draft.selection
    operation, force, spec = choice["deletion_operation"], choice["force"], SPECS[choice["deletion_operation"]]
    if operation.startswith("deregister_"):
        ids = _source_ids(spec, wanted)
        response = _call(request, BackupSelectableBulkDeleteView, "post", method="POST", data={
            "ids": ids, "force": force, "confirmation": "FORCE DEREGISTER" if force else "DEREGISTER",
            "idempotency_key": f"wizard-deletion:{draft.pk}",
        })
        result = _batch_tasks(wanted, ids, response.data.get("tasks", []))
    elif operation.startswith("reset_"):
        ids = _source_ids(spec, eligible)
        response = _call(request, BackupConfigViewSet, "reset", method="POST", data={"source_ids": ids, "confirmation": "RESET"})
        result = _batch_tasks(wanted, _source_ids(spec, wanted), response.data.get("results", []))
    elif operation.startswith("remove_"):
        result = []
        for pk in wanted:
            response = _call(request, NodeOperationBatchStartView, "post", method="POST", data={
                "kind": "remove", "node_ids": [int(pk)], "force": force,
            })
            if not response.data.get("started"):
                result.append(_rejected(pk, "node_removal_rejected"))
                continue
            row = response.data["started"][0]
            result.append({"id": pk, "state": "submitted" if row.get("task_id") else "completed",
                           **({"node_task_id": str(row["task_id"])} if row.get("task_id") else {}),
                           **({"residue": True} if row.get("cleanup_complete") is False or row.get("retained_resources") else {})})
    elif operation in {"delete_backup_policy", "delete_file_filter", "delete_alert_policy", "delete_notification_channel"} and len(wanted) > 1:
        ids = [pk if operation == "delete_alert_policy" else int(pk) for pk in eligible]
        data = _call(request, spec.view, "bulk_delete", method="POST", data={"ids": ids}).data
        deleted = {str(pk) for pk in data["deleted"]}
        result = [{"id": pk, "state": "completed"} if pk in deleted else _rejected(
            pk, "rule_in_use" if pk not in eligible else "console_rejected") for pk in wanted]
    elif operation == "delete_restore_plan":
        result = _execute_restore_plan_removal(request, wanted)
    else:
        result = [_execute_detail(request, operation, pk, force) for pk in wanted]
    return result


def _execute_restore_plan_removal(request, wanted):
    org_id = request.auth.organization_id
    configs = BackupConfig.objects.filter(organization_id=org_id, recovery_plan_enabled=True, pk__in=(
        RestorePlan.objects.filter(organization_id=org_id, pk__in=wanted).values("backup_config_id")
    )).order_by("pk")
    for config in configs:
        if not RestorePlan.objects.filter(organization_id=org_id, backup_config_id=config.pk).exclude(pk__in=wanted).exists():
            response = _call(request, BackupConfigViewSet, "partial_update", method="PATCH", pk=config.pk,
                             data={"recovery_plan_enabled": False})
            if response.status_code >= 400:
                raise wizard.DraftConflict("A recovery plan configuration changed. Review the deletion again.")
    results = [_execute_detail(request, "delete_restore_plan", pk, False) for pk in wanted]
    if any(item["state"] != "completed" for item in results):
        raise wizard.DraftConflict("A recovery plan changed. No mappings were deleted; review the deletion again.")
    return results


def _batch_tasks(wanted, ids, tasks):
    by_source = {row["source_id"]: row for row in tasks}
    result = []
    for pk, source_id in zip(wanted, ids, strict=True):
        item = by_source.get(source_id, {})
        if item.get("task_uuid"):
            result.append({"id": pk, "state": "submitted", "task_uuid": item["task_uuid"], "task_id": item["task_id"]})
        else:
            result.append(_rejected(pk, "source_operation_rejected"))
    return result


def _state(items):
    states = {item["state"] for item in items}
    if states & {"submitted", "pending", "running", "waiting", "blocked"}:
        return "submitted"
    if states == {"completed"} and any(item.get("residue") for item in items):
        return "completed_with_residue"
    if states == {"completed"}:
        return "completed"
    if states & {"unknown"}:
        return "unknown"
    if states & {"completed", "completed_with_residue"}:
        return "partial"
    return "failed"


def receipt(request, draft):
    result = dict(draft.execution_receipt)
    items = [dict(item) for item in result["results"]]
    org_id = request.auth.organization_id
    task_refs = [item["task_uuid"] for item in items if "task_uuid" in item]
    tasks = {str(task.task_uuid): task for task in Task.objects.filter(organization_id=org_id, task_uuid__in=task_refs)}
    node_refs = [item["node_task_id"] for item in items if "node_task_id" in item]
    node_tasks = {str(task.pk): task for task in NodeTask.objects.filter(organization_id=org_id, pk__in=node_refs)}
    for item in items:
        if "task_uuid" in item:
            task = tasks.get(item["task_uuid"])
            if task is None:
                item["state"] = "unknown"
                continue
            payload = task.result_payload or {}
            item["state"] = "completed" if task.status == Task.Status.SUCCESS else task.status
            if task.status == Task.Status.SUCCESS and (
                payload.get("cleanup_complete") is False or payload.get("result") in ("partial_success", "removed_with_residue")
                or payload.get("residue") or payload.get("retained_data") or payload.get("retained_resources")
            ):
                item["residue"] = True
            if task.error_code:
                item["reason"] = task.error_code
        elif "node_task_id" in item:
            task = node_tasks.get(item["node_task_id"])
            if task is None:
                item["state"] = "unknown"
                continue
            # Agent success alone is not proof that post-uninstall removal completed.
            node_exists = Node.objects.filter(organization_id=org_id, pk=item["id"], is_deleted=False).exists()
            if not node_exists:
                item["state"] = "completed"
                item["residue"] = item.get("residue", False) or (task.result or {}).get("cleanup_complete") is False
            elif task.status == NodeTask.Status.SUCCESS:
                item["state"] = "running"
            else:
                item["state"] = task.status
    result.update(results=items, state=_state(items))
    return result


@sensitive_variables("confirmation_token")
@transaction.atomic
def submit(request, draft_id, *, version, confirmation_token, confirmed):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.kind != KIND or version != draft.version or confirmed != OPERATION:
        raise wizard.DraftConflict("The confirmation does not match this deletion draft.")
    if draft.execution_receipt:
        return receipt(request, draft)
    wizard.assert_editable(draft)
    try:
        bound = signing.loads(confirmation_token, salt=SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature as exc:
        raise wizard.DraftConflict("Read and confirm a current deletion checklist.") from exc
    if not isinstance(bound, dict) or bound != _binding(draft, bound.get("review")):
        raise wizard.DraftConflict("The confirmation does not match this deletion draft.")
    display, digest, eligible = _review(request, draft, lock=True)
    if not display["can_submit"] or bound != _binding(draft, digest):
        raise wizard.DraftConflict("Deletion eligibility or impact changed. Review the new checklist and confirm again.")
    try:
        results = _execute(request, draft, draft.selection["target_ids"], eligible)
    except ModelValidationError as exc:
        raise wizard.DraftConflict("The console rejected this deletion. Review its current eligibility.") from exc
    saved = {"draft_id": str(draft.pk), "operation": display["operation"], "mode": display["mode"],
             "state": _state(results), "results": results}
    draft.execution_receipt = saved
    draft.save(update_fields=["execution_receipt"])
    return saved


def capabilities(request):
    operations = {}
    authority = request_authorization(request)
    for operation, spec in SPECS.items():
        if authority is not None and spec.inventory:
            resource = "source_resource" if spec.inventory == "nas" else "node"
            action = "resource.manage" if operation.startswith("reset_") else "resource.delete"
            if not authority.has_action(resource, action):
                continue
        try:
            if spec.view:
                _destroy_view(request, spec, initialize=False)
            elif operation.startswith("remove_"):
                _console(request, NodeOperationBatchStartView, "post", method="POST", initialize=False)
            elif operation.startswith("reset_"):
                _console(request, BackupConfigViewSet, "reset", method="POST", initialize=False)
            else:
                _console(request, BackupSelectableBulkDeleteView, "post", method="POST", initialize=False)
        except (NotFound, Http404):
            continue
        except APIException as exc:
            if exc.status_code in {400, 403, 404}:
                continue
            raise
        operations[operation] = {"bulk": spec.bulk, "force": spec.force, "availability": "target_preflight_required"}
    return operations
