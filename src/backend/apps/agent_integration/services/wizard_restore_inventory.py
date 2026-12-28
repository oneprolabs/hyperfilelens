"""Read-only inventories for the one-time Agent restore workflow."""

from django.db.models import Count
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_restore
from apps.protection.models import BackupSourceSnapshotDirectory
from apps.source.constants import PipelineStep
from apps.source.services.internal.backup_selectable import list_backup_selectable_sources
from apps.source.services.internal.step3_configurations import configuration_source_ids, visible_configurations


def _scope(request):
    if not wizard_restore.can(request, "restore"):
        raise PermissionDenied("The connected account is not authorized for one-time restore.")
    return visible_configurations(request, request.auth.organization_id)


def _sources(request, config_scope, *, name=None, source_id=None):
    org_id = request.auth.organization_id
    step3_ids = configuration_source_ids(org_id, config_scope)["agent"]
    # Step 3 can also show NAS and configuration-only display context. The
    # one-time plugin restore supports Agent sources and requires node access.
    sources = wizard.visible(request, "source").filter(pk__in=step3_ids)
    if name is not None:
        sources = sources.filter(name__iexact=name)
    if source_id is not None:
        sources = sources.filter(pk=source_id)
    return list_backup_selectable_sources(
        organization_id=org_id, page=1, page_size=wizard.LIMIT,
        pipeline_step=PipelineStep.READY, source_type="host", config_scope=config_scope,
        allowed_source_ids={"agent": sources.values_list("pk", flat=True), "nas": []},
    )


def sources(request, *, name=None, source_id=None):
    rows, total = _sources(request, _scope(request), name=name, source_id=source_id)
    return {"kind": "restore_source", "items": [
        {"id": row["ref_id"], **{key: row[key] for key in ("name", "status", "availability", "os_name") if key in row}}
        for row in rows
    ], "truncated": total > wizard.LIMIT}


def _snapshots(request, source_id):
    config_scope = _scope(request).filter(source_type="agent", source_ref_id=source_id)
    rows, _ = _sources(request, config_scope, source_id=source_id)
    if not rows:
        raise NotFound("The selected Agent is not available in the configured restore source list.")
    return wizard.visible(request, "restore_snapshot").filter(
        source_type="agent", source_ref_id=source_id, backup_config_id__in=config_scope.values("pk"),
    )


def snapshots(request, *, source_id, source_path=None, window=None):
    queryset = _snapshots(request, source_id)
    return wizard.snapshot_candidates(queryset, org_id=request.auth.organization_id, kind="restore_snapshot",
                                      source_path=source_path, window=window)


def roots(request, *, source_id, snapshot_id, source_path=None):
    snapshot = _snapshots(request, source_id).filter(pk=snapshot_id).first()
    if snapshot is None:
        raise NotFound("The selected recovery point is not available for this source.")

    available = snapshot.directories.filter(
        organization_id=request.auth.organization_id,
        status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
    )
    # The existing restore checklist requires an unambiguous root. Check for
    # duplicates before repository scoping so a hidden duplicate is not offered.
    duplicates = available.order_by().values("source_path").annotate(matches=Count("pk")).filter(matches__gt=1)
    visible_repositories = wizard.visible(request, "repository").order_by().values("pk")
    eligible = available.filter(backup_config_id=snapshot.backup_config_id, repository_id__in=visible_repositories,
                                kopia_snapshot_id__isnull=False).exclude(kopia_snapshot_id="")
    eligible = eligible.exclude(source_path__in=duplicates.values("source_path"))
    if source_path is not None:
        eligible = eligible.filter(source_path=source_path)
    rows = list(eligible.order_by("source_path", "pk").values("id", "source_path", "path_type")[:wizard.LIMIT + 1])
    items = []
    for row in rows[:wizard.LIMIT]:
        # Apply the same path admissibility as the eventual restore selection.
        if len(row["source_path"]) > 512:
            continue
        try:
            wizard.validate_path(row["source_path"])
        except ValidationError:
            continue
        items.append(row)
    return {"kind": "restore_root", "items": items, "truncated": len(rows) > wizard.LIMIT}
