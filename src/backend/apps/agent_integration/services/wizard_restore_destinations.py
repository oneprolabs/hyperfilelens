"""Read and provision exact restore destinations using the console's source services."""
from pathlib import PurePosixPath, PureWindowsPath

from rest_framework.exceptions import PermissionDenied

from apps.agent_integration.services import wizard
from apps.iam.permissions_org import IsOrgAuthorizedMember, IsOrgOperator
from apps.iam.resource_access import assert_resource_access
from apps.node.models import Node
from apps.node.services.capabilities import node_supports_capability
from apps.source.services.internal.backup_source_directory import (
    RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY,
    BackupSourceDirectoryCreateFailed,
    BackupSourceDirectoryError,
    BackupSourceDirectoryForbidden,
    BackupSourceDirectoryInvalid,
    BackupSourceDirectoryNotFound,
    BackupSourceDirectoryTimeout,
    create_backup_source_directory,
    get_backup_source_path_info,
    validate_restore_directory_name,
)
from common.extension_spi import get_authz_provider


class DestinationConflict(wizard.DraftConflict):
    def __init__(self, code, item, message):
        self.reason = code
        self.destination = item
        self.message = message
        super().__init__({"error_code": "AGENT_INTEGRATION." + code, "target_path": item["path"], "detail": message})


def _path(value):
    return PureWindowsPath(value) if PureWindowsPath(value).drive else PurePosixPath(value)


def destinations(plan):
    return list({(m["target"]["id"], _path(m["target_path"])): {
        "target": {key: m["target"][key] for key in ("id", "name")}, "path": m["target_path"],
    } for m in plan["mappings"]}.values())


def _target(request, item):
    target = wizard.visible(request, "source").filter(pk=item["target"]["id"], is_deleted=False).first()
    if target is None or target.status != Node.Status.ACTIVE or target.availability != Node.Availability.ONLINE:
        raise DestinationConflict("TARGET_UNAVAILABLE", item, "The target Agent must be active and online.")
    return target


def _inspect(request, item, path, *, enforce_protected_paths=False):
    try:
        found = get_backup_source_path_info(organization_id=request.auth.organization_id,
            source_id=f"agent:{item['target']['id']}", path=path, include_metadata=False, restore_target=True,
            **({"enforce_protected_paths": True} if enforce_protected_paths else {}))
    except BackupSourceDirectoryError as exc:
        if exc.agent_error_code == "PATH_NOT_FOUND":
            return False
        raise _probe_conflict(item, exc) from None
    except (BackupSourceDirectoryTimeout, BackupSourceDirectoryForbidden,
            BackupSourceDirectoryInvalid, BackupSourceDirectoryNotFound) as exc:
        raise _probe_conflict(item, exc) from None
    if not found.get("exists") or _path(found.get("path") or "") != _path(path):
        raise DestinationConflict("TARGET_UNVERIFIED", item, "The Agent did not verify the requested path.")
    if found.get("is_dir") is not True:
        raise DestinationConflict("TARGET_NOT_DIRECTORY", item, "The requested path is not a directory.")
    return True


def _probe_conflict(item, exc):
    if isinstance(exc, BackupSourceDirectoryTimeout):
        return DestinationConflict("TARGET_CHECK_TIMEOUT", item, "Directory verification timed out.")
    if getattr(exc, "agent_error_code", "") == "AGENT_PATH_FORBIDDEN":
        return DestinationConflict("TARGET_PATH_PROTECTED", item, "Select a directory outside protected paths.")
    if (isinstance(exc, BackupSourceDirectoryForbidden) or
            getattr(exc, "agent_error_code", "") in ("PATH_PERMISSION_DENIED", "PATH_READ_PERMISSION_DENIED")):
        return DestinationConflict("TARGET_ACCESS_DENIED", item, "The Agent cannot access this directory.")
    return DestinationConflict("TARGET_UNVERIFIED", item, "The Agent could not verify the directory. Select a valid, accessible target.")


def _assert_create(request, target_id):
    # Match the console endpoint's organization and target resource authorization.
    gate = IsOrgAuthorizedMember() if get_authz_provider() is not None else IsOrgOperator()
    if not gate.has_permission(request, None):
        raise PermissionDenied("The connected account cannot create directories on target Agents.")
    assert_resource_access(request, "node", target_id, action="resources.manage")


def authorize_creations(request, items, mask):
    for index, item in enumerate(items):
        if mask & (1 << index):
            _assert_create(request, item["target"]["id"])


def _check_platform(node, item, path):
    os_name = node.os_name.lower()
    windows = isinstance(path, PureWindowsPath)
    if (("windows" in os_name and not windows)
            or (any(name in os_name for name in ("linux", "darwin", "macos")) and windows)):
        raise DestinationConflict("TARGET_PATH_PLATFORM_MISMATCH", item, "Use an absolute path for the target Agent's OS.")


def _check_name(item, path):
    try:
        validate_restore_directory_name(path.name, windows=isinstance(path, PureWindowsPath))
    except BackupSourceDirectoryInvalid:
        raise DestinationConflict("TARGET_NAME_INVALID", item, "Select a valid folder name.") from None


def _inspect_hierarchy_level(request, level, path, *, enforce_protected_paths=True):
    try:
        return _inspect(request, level, str(path), enforce_protected_paths=enforce_protected_paths)
    except DestinationConflict as exc:
        if exc.reason == "TARGET_UNVERIFIED":
            # An OS can return an unclassified error for a child of a file.
            # Diagnose the ancestor without interpreting the child as absent.
            for parent in path.parents:
                try:
                    if _inspect(request, {**level, "path": str(parent)}, str(parent),
                                enforce_protected_paths=enforce_protected_paths):
                        break
                except DestinationConflict as parent_error:
                    if parent_error.reason != "TARGET_UNVERIFIED":
                        raise parent_error from None
        raise


def hierarchy(request, items, *, allow_create, enforce_protected_paths=True):
    """Read each destination up to an existing ancestor, without issuing any mkdir."""
    inspected = {}
    depths, ancestors = [], []
    for item in items:
        node = _target(request, item)
        path = _path(item["path"])
        _check_platform(node, item, path)
        depth = 0
        while True:
            level = {**item, "path": str(path)}
            key = (node.pk, path)
            if key not in inspected:
                inspected[key] = _inspect_hierarchy_level(
                    request, level, path, enforce_protected_paths=enforce_protected_paths,
                )
            if inspected[key]:
                depths.append(depth)
                ancestors.append({**level, "destination": item["path"]})
                break
            if not allow_create:
                raise DestinationConflict("TARGET_MISSING", level, "Select an existing target directory or allow creation in a new checklist.")
            if path == path.parent:
                raise DestinationConflict("TARGET_PARENT_MISSING", level, "No existing ancestor directory could be verified.")
            _check_name(level, path)
            depth += 1
            path = path.parent
        if depth:
            _assert_create(request, node.pk)
            if not node_supports_capability(node, RESTORE_TARGET_DIRECTORY_CREATE_CAPABILITY):
                raise DestinationConflict("TARGET_AGENT_UPGRADE_REQUIRED", item, "The target Agent is too old to create this directory.")
    return depths, ancestors


def creation_steps(items, depths):
    """Expand reviewed per-root depths into unique, parent-first directory actions."""
    steps = {}
    for item, depth in zip(items, depths, strict=True):
        path = _path(item["path"])
        missing = [path, *path.parents][:depth] if depth else []
        for level in reversed(missing):
            steps.setdefault((item["target"]["id"], level), {**item, "path": str(level)})
    return steps


def review(request, items, *, allow_create, approved=None, enforce_protected_paths=False):
    """Inspect destinations and return a parent-first creation review.

    ``approved`` remains a bit mask over the user-facing destination roots. A
    root bit authorizes every missing component below that root; the concrete
    creation steps are derived from the fresh hierarchy inspection and are
    always executed in parent-to-child order.
    """
    # A previously reviewed/reused root is not allowed to silently become a
    # creation authorization. Check unapproved roots first so a later missing
    # parent does not mask the intended TARGET_MISSING conflict.
    if approved is not None:
        for index, item in enumerate(items):
            if approved & (1 << index):
                continue
            node = _target(request, item)
            path = _path(item["path"])
            _check_platform(node, item, path)
            if not _inspect(request, item, str(path), enforce_protected_paths=enforce_protected_paths):
                raise DestinationConflict(
                    "TARGET_MISSING", item,
                    "The directory is missing. Review a new checklist before creating it.",
                )
    depths, ancestors = hierarchy(
        request, items, allow_create=allow_create,
        enforce_protected_paths=enforce_protected_paths,
    )
    mask = 0
    for index, depth in enumerate(depths):
        if not depth:
            continue
        if approved is not None and not approved & (1 << index):
            raise DestinationConflict(
                "TARGET_MISSING", items[index],
                "The destination changed and now requires directory creation approval.",
            )
        mask |= 1 << index
    steps = list(creation_steps(items, depths).values())
    actions = [
        {**item, "action": "reuse"}
        for item, depth in zip(items, depths, strict=True) if not depth
    ]
    actions.extend({**step, "action": "create"} for step in steps)
    return {"depths": depths, "ancestors": ancestors, "mask": mask, "actions": actions}


def checks(request, items, *, allow_create, approved=None):
    """Fully check every destination before issuing any mkdir. Return missing bits."""
    return review(request, items, allow_create=allow_create, approved=approved)["mask"]


def create(request, item, outcome, *, enforce_protected_paths=False):
    """Record even irreversible or uncertain outcomes before the final read-back."""
    target = item["target"]["id"]
    path = _path(item["path"])
    _assert_create(request, target)
    try:
        result = create_backup_source_directory(organization_id=request.auth.organization_id,
            source_id=f"agent:{target}", parent_path=str(path.parent), name=path.name,
            **({"enforce_protected_paths": True} if enforce_protected_paths else {}))
    except BackupSourceDirectoryTimeout:
        outcome["status"] = "creation_unconfirmed"
        raise DestinationConflict("TARGET_CREATE_TIMEOUT", item, "Directory creation timed out; check the target before retrying.") from None
    except BackupSourceDirectoryCreateFailed as exc:
        if exc.agent_error_code != "PATH_ALREADY_EXISTS":
            outcome["status"] = "failed" if exc.agent_error_code else "creation_unconfirmed"
            if exc.agent_error_code == "PATH_PARENT_NOT_FOUND":
                raise DestinationConflict("TARGET_PARENT_MISSING", item, "The parent directory no longer exists.") from None
            if exc.agent_error_code == "PATH_PERMISSION_DENIED":
                raise DestinationConflict("TARGET_ACCESS_DENIED", item, "The Agent cannot create the requested directory.") from None
            if exc.agent_error_code == "AGENT_PATH_FORBIDDEN":
                raise DestinationConflict("TARGET_PATH_PROTECTED", item, "Select a directory outside protected paths.") from None
            if exc.agent_error_code == "PATH_PARENT_INVALID":
                raise DestinationConflict("TARGET_NOT_DIRECTORY", {**item, "path": str(path.parent)},
                                          "The parent path is not a directory.") from None
            raise DestinationConflict("TARGET_CREATE_FAILED", item, "The Agent could not create the target directory.") from None
        outcome["status"] = "reused"
    except (BackupSourceDirectoryError, BackupSourceDirectoryForbidden,
            BackupSourceDirectoryInvalid, BackupSourceDirectoryNotFound) as exc:
        raise _probe_conflict(item, exc) from None
    else:
        outcome.update(status="created", task_id=result.get("task_id"))
    if not _inspect(request, item, str(path), enforce_protected_paths=enforce_protected_paths):
        raise DestinationConflict("TARGET_MISSING_AFTER_CREATE", item, "The target directory could not be verified after creation.")
    outcome["verified"] = True
