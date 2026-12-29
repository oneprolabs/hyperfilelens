"""Preparation only: scoped inventory and server-owned, non-executable drafts."""

from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from pathlib import PurePosixPath, PureWindowsPath
import re

from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Substr
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from apps.agent_integration.models import IntegrationOAuthGrant, IntegrationWizardDraft
from apps.agent_integration.services.access import lock_identity
from apps.iam.resource_access import filter_resource_queryset
from apps.node.models import Node
from apps.protection.models import BackupPolicy, BackupSourceSnapshot, BackupSourceSnapshotDirectory, FileFilterRule
from apps.storage.repositories.models import Repository
from apps.restore.models import RestorePlan
from apps.source.models import SourceResource
from common.extension_spi import get_authz_provider

LIMIT = 25
FILTER_PREVIEW_LIMIT = 512
DRAFT_LIFETIME = timedelta(hours=1)
RESOURCE_TYPES = {
    "proxy": (Node, "node", ("name", "role", "status", "os_name", "availability")),
    "nas": (SourceResource, "source_resource", ("name", "resource_type", "bound_node_id", "status", "availability", "mount_status")),
    "source": (Node, "node", ("name", "status", "os_name", "availability")),
    "configured_source": (Node, "node", ("name", "status", "os_name", "availability", "backup_config_id", "backup_config_status")),
    "repository": (Repository, "repository", ("name", "status", "repo_type", "health")),
    "policy": (BackupPolicy, "backup_policy", ("name", "is_active", "schedule", "retention")),
    "filter": (FileFilterRule, "file_filter_rule", ("name", "is_active", "ignore_cache_directories",
                                                  "current_filesystem_only", "large_file_limit_enabled",
                                                  "large_file_bytes_max")),
    "restore_plan": (RestorePlan, "restore_plan", ("source_ref_id", "source_path", "target_ref_id", "restore_dir", "conflict_mode", "enabled")),
    "snapshot": (BackupSourceSnapshot, "backup_config", ("created_at", "status", "backup_config_id")),
}
CANDIDATE_TYPES = (*RESOURCE_TYPES, "restore_source", "restore_snapshot", "restore_root")


class DraftConflict(APIException):
    status_code = 409
    default_detail = "The draft changed. Reload its current version before continuing."
    default_code = "wizard_draft_conflict"


def is_backup_configuration_selection(selection):
    # Legacy single-path run requests may refer to an existing configuration.
    return ("source_paths" in selection or "configuration_name" in selection or "configuration_language" in selection
            or (selection.get("run_now") is False and {"source_path", "repository_id"} <= selection.keys()))


def visible(request, kind):
    provider = get_authz_provider()
    if provider is not None and not callable(getattr(provider, "visible_resource_refs", None)):
        raise PermissionDenied("Resource visibility is unavailable.")
    model, resource, _ = RESOURCE_TYPES["snapshot" if kind == "restore_snapshot" else kind]
    org_id = request.auth.organization_id
    base = model.objects.filter(organization_id=org_id)
    if kind in ("source", "configured_source"):
        base = base.filter(role=Node.Role.AGENT)
    if kind == "proxy":
        base = base.filter(role=Node.Role.PROXY)
    if kind == "nas":
        base = base.filter(resource_type__in=("nas", "nfs", "cifs"))
    if kind == "configured_source":
        from apps.protection.models import BackupConfig
        configs = filter_resource_queryset(request, BackupConfig.objects.filter(
            organization_id=org_id, source_type="agent", source_ref_id=OuterRef("pk"),
        ), "backup_config", action="resource.view")
        base = base.filter(Exists(configs)).annotate(backup_config_id=Subquery(configs.values("pk")[:1]),
                                                    backup_config_status=Subquery(configs.values("status")[:1]))
    if kind in ("snapshot", "restore_snapshot"):
        # Snapshot visibility follows the owning backup configuration, never the snapshot ID.
        from apps.protection.models import BackupConfig

        configs = filter_resource_queryset(request, BackupConfig.objects.filter(organization_id=org_id),
                                           "backup_config", action="resource.view")
        statuses = [BackupSourceSnapshot.Status.AVAILABLE]
        if kind == "restore_snapshot":
            statuses.append(BackupSourceSnapshot.Status.PARTIAL)
        return base.filter(status__in=statuses, deleted_at__isnull=True,
                           backup_config_id__in=configs.order_by().values("pk"))
    return filter_resource_queryset(request, base, resource, action="resource.view")


def candidates(request, kind, *, name=None, source_id=None, snapshot_id=None, source_path=None, window=None):
    if kind in ("restore_source", "restore_snapshot", "restore_root"):
        from apps.agent_integration.services import wizard_restore_inventory

        if kind == "restore_source":
            return wizard_restore_inventory.sources(request, name=name, source_id=source_id)
        if kind == "restore_root":
            return wizard_restore_inventory.roots(request, source_id=source_id, snapshot_id=snapshot_id, source_path=source_path)
        return wizard_restore_inventory.snapshots(request, source_id=source_id, source_path=source_path, window=window)
    if kind == "repository" and source_id is not None:
        from apps.agent_integration.services import wizard_configuration

        queryset = wizard_configuration.repository_candidates(request, source_id)
    else:
        queryset = visible(request, kind)
    if name is not None:
        if kind == "snapshot":
            raise ValidationError("Filter snapshots by source ID, not name.")
        queryset = queryset.filter(name__iexact=name)
    if source_id is not None and kind == "configured_source":
        queryset = queryset.filter(pk=source_id)
    elif source_id is not None and kind != "repository":
        if kind != "snapshot":
            raise ValidationError("Source ID is not supported for this candidate kind.")
        if not visible(request, "source").filter(pk=source_id).exists():
            raise NotFound("Source is unavailable.")
        queryset = queryset.filter(source_type="agent", source_ref_id=source_id)
    if kind == "snapshot":
        return snapshot_candidates(queryset, org_id=request.auth.organization_id, kind=kind,
                                   source_path=source_path, window=window)
    fields = RESOURCE_TYPES[kind][2]
    if kind == "filter":
        # Only fetch a bounded preview, even for rules created through the web UI.
        queryset = queryset.annotate(pattern_sample=Substr("ignore_patterns", 1, FILTER_PREVIEW_LIMIT + 1))
        fields = (*fields, "pattern_sample")
    result = _candidate_rows(queryset, kind, fields)
    if kind == "filter":
        for item in result["items"]:
            sample = item.pop("pattern_sample")
            truncated = len(sample) > FILTER_PREVIEW_LIMIT
            # Never display a partial pattern as if it were an effective rule.
            if truncated:
                sample = sample[:FILTER_PREVIEW_LIMIT + 1].rpartition("\n")[0]
            item["ignore_patterns_preview"] = sample
            item["ignore_patterns_truncated"] = truncated
    return result


def snapshot_candidates(queryset, *, org_id, kind, source_path=None, window=None):
    if window:
        queryset = queryset.filter(created_at__gte=window["start"], created_at__lt=window["end"])
    if source_path is not None:
        # Only exact configured snapshot roots; no file-content exploration.
        directories = BackupSourceSnapshotDirectory.objects.filter(
            source_snapshot_id=OuterRef("pk"), organization_id=org_id,
            source_path=source_path, status=BackupSourceSnapshotDirectory.Status.AVAILABLE,
        )
        queryset = queryset.filter(Exists(directories))
    return _candidate_rows(queryset, kind, RESOURCE_TYPES["snapshot"][2])


def _candidate_rows(queryset, kind, fields):
    rows = list(queryset.order_by("-created_at", "-pk").values("id", *fields)[:LIMIT + 1])
    return {"kind": kind, "items": rows[:LIMIT], "truncated": len(rows) > LIMIT}


def validate_selection(request, kind, selection):
    if kind == "repository":
        from apps.agent_integration.services import wizard_repository
        return wizard_repository.validate_selection(request, selection)
    if kind == "proxy_host":
        if selection.get("return_draft_id"):
            parent = get(request, selection["return_draft_id"])
            assert_editable(parent)
            if parent.kind != "source_nas" or parent.selection.get("proxy_choice") != "new":
                raise ValidationError("Only a NAS draft awaiting a new proxy can be resumed.")
        return
    if kind == "source_nas":
        if selection.get("proxy_id") and not visible(request, "proxy").filter(pk=selection["proxy_id"]).exists():
            raise NotFound("The selected proxy is unavailable.")
        if selection.get("proxy_draft_id") and get(request, selection["proxy_draft_id"]).kind != "proxy_host":
            raise ValidationError("Select a proxy-host enrollment draft.")
        return
    if kind == "deletion":
        from apps.agent_integration.services import wizard_deletion

        wizard_deletion.validate_choice(selection)
        return
    if kind in ("backup_policy", "file_filter_rule", "host", "restore_plan_run"):
        return
    if kind in ("backup_paths", "backup_settings"):
        if selection.get("source_id") and not visible(request, "source").filter(pk=selection["source_id"]).exists():
            raise NotFound("The selected source is unavailable.")
        if kind == "backup_settings":
            for resource in ("policy", "filter"):
                if resource + "_id" in selection and not visible(request, resource).filter(pk=selection[resource + "_id"]).exists():
                    raise NotFound("A selected rule is unavailable.")
        return
    fields = ("source", "repository", "policy", "filter") if kind == "backup" else ("source", "snapshot")
    for resource in fields:
        resource_id = selection.get(f"{resource}_id")
        visibility = "restore_snapshot" if kind == "restore" and resource == "snapshot" else resource
        if resource_id is not None and not visible(request, visibility).filter(pk=resource_id).exists():
            raise NotFound("A selected resource is no longer available.")
    if kind in ("restore", "restore_plan") and all(field in selection for field in ("source_id", "snapshot_id")):
        visibility = "restore_snapshot" if kind == "restore" else "snapshot"
        if not visible(request, visibility).filter(pk=selection["snapshot_id"], source_type="agent",
                                                     source_ref_id=selection["source_id"]).exists():
            raise ValidationError("Select the snapshot's original source Agent and a separate restore directory.")


def _owned(request):
    if isinstance(request.auth, IntegrationOAuthGrant):
        return IntegrationWizardDraft.objects.filter(oauth_grant=request.auth)
    device_id = getattr(request, "integration_device_id", None)
    rows = IntegrationWizardDraft.objects.filter(device_id=device_id)
    ownership = Q(api_key_id=request.auth.pk)
    if device_id is not None:
        ownership |= Q(api_key__isnull=True, device__api_key_id=request.auth.pk)
    return rows.filter(ownership)


def assert_editable(draft):
    if draft.execution_receipt:
        raise DraftConflict("This draft already completed a write and cannot be changed or cancelled.")
    if draft.cancelled_at or draft.expires_at <= timezone.now():
        raise DraftConflict("This draft is cancelled or has expired.")


def serialize(draft):
    state = (draft.execution_receipt["state"] if draft.execution_receipt else "cancelled" if draft.cancelled_at else
             "expired" if draft.expires_at <= timezone.now() else "draft")
    return {"id": str(draft.pk), "kind": draft.kind, "version": draft.version,
            "selection": draft.selection if state == "draft" else {}, "expires_at": draft.expires_at.isoformat(),
            "state": state, "ready_to_submit": False}


def get(request, draft_id, *, lock=False):
    queryset = _owned(request)
    if lock:
        queryset = queryset.select_for_update()
    draft = queryset.filter(pk=draft_id).first()
    if draft is None:
        raise NotFound("Draft not found.")
    return draft


@transaction.atomic
def create(request, *, request_id, kind, selection):
    # Serialize create/retry under the key, preserving optional legacy-device isolation.
    raw_selection = dict(selection)
    if kind == "backup_policy" and "policy_preset" in raw_selection:
        from apps.agent_integration.services import wizard_rules
        raw_selection = wizard_rules.prepare_preset_selection(raw_selection, request_id)
    key, device = lock_identity(request)
    existing = _owned(request).filter(request_id=request_id).first()
    if existing is not None:
        expected = raw_selection
        if kind == "repository":
            # A retry may intentionally omit UI-generated values. Reuse the durable
            # values from the first draft rather than generating a new timestamp.
            expected = dict(raw_selection)
            for field in ("repository_name", "s3_bucket", "s3_bucket_mode", "s3_prefix", "s3_url_style"):
                if field not in expected and field in existing.selection:
                    expected[field] = existing.selection[field]
        if existing.kind != kind or existing.version != 1 or existing.selection != expected:
            raise DraftConflict("The draft request ID has already been used.")
        return existing
    selection = raw_selection
    if kind == "repository":
        from apps.agent_integration.services import wizard_repository
        selection = wizard_repository.prepare_selection(request, selection)
    now = timezone.now()
    _owned(request).filter(expires_at__lte=now).exclude(selection={}).update(selection={})
    if _owned(request).filter(expires_at__gt=now, cancelled_at__isnull=True).count() >= 10:
        raise DraftConflict("Cancel an active draft or wait for it to expire before creating another.")
    validate_selection(request, kind, selection)
    deadlines = [now + DRAFT_LIFETIME]
    if key.expires_at is not None:
        deadlines.append(key.expires_at)
    if device is not None:
        deadlines.append(device.expires_at)
    deadline = min(deadlines)
    owner = {"oauth_grant": key} if isinstance(key, IntegrationOAuthGrant) else {"api_key": key, "device": device}
    return IntegrationWizardDraft.objects.create(**owner, request_id=request_id, kind=kind,
                                                 selection=selection, expires_at=deadline)


def _restore_lock_id(draft_id):
    digest = sha256(f"hfl:wizard:restore:{draft_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def restore_execution_lock(draft_id):
    """Serialize one restore draft without enclosing synchronous Agent I/O in a transaction."""
    lock_id = _restore_lock_id(draft_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [lock_id])
        if not cursor.fetchone()[0]:
            raise DraftConflict("Restore submission is already in progress. Check this draft before retrying.")
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_id])
        except DatabaseError:
            # A broken database session releases the lock when closed.
            connection.close()


def _assert_restore_idle(draft):
    if draft.kind == "restore":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [_restore_lock_id(draft.pk)])
            if not cursor.fetchone()[0]:
                raise DraftConflict("Restore submission is already in progress. Check this draft before editing or cancelling.")


@transaction.atomic
def revise(request, draft_id, *, version, selection):
    draft = get(request, draft_id, lock=True)
    _assert_restore_idle(draft)
    assert_editable(draft)
    if draft.version != version:
        raise DraftConflict()
    if draft.kind == "backup_policy" and ("policy_preset" in selection or "policy_preset" in draft.selection):
        raise DraftConflict("Select a new preset instead of revising a beginner preset draft.")
    if draft.kind == "repository":
        from apps.agent_integration.services import wizard_repository
        selection = wizard_repository.prepare_selection(request, selection, previous=draft.selection)
    validate_selection(request, draft.kind, selection)
    draft.selection = selection
    draft.version += 1
    draft.save(update_fields=["selection", "version"])
    return draft


@transaction.atomic
def cancel(request, draft_id):
    draft = get(request, draft_id, lock=True)
    _assert_restore_idle(draft)
    if draft.execution_receipt:
        raise DraftConflict("Cancelling a draft cannot undo a completed write.")
    if not draft.cancelled_at:
        draft.cancelled_at = timezone.now()
        draft.selection = {}
        draft.version += 1
        draft.save(update_fields=["cancelled_at", "selection", "version"])
    return draft


def validate_path(value):
    windows = bool(re.match(r"^[A-Za-z]:\\", value))
    path = PureWindowsPath(value) if windows else PurePosixPath(value)
    if ((not windows and (not value.startswith("/") or value.startswith("//") or "\\" in value))
            or len(path.parts) < 2 or str(path) != value or ".." in path.parts
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or re.search(r"hfl_(?:api|connect)_[0-9a-f]{64}", value, re.IGNORECASE)):
        raise ValidationError("Use a canonical, non-root absolute POSIX or drive-qualified Windows path without credentials.")
    return value
