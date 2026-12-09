"""Bounded, permission-scoped directory metadata reads; never file contents."""
import re
from pathlib import PurePosixPath, PureWindowsPath

from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.agent_integration.services import wizard
from apps.iam.resource_access import assert_resource_access
from apps.source.services.internal.backup_source_directory import (
    BackupSourceDirectoryError, BackupSourceDirectoryForbidden, BackupSourceDirectoryInvalid,
    BackupSourceDirectoryNotFound, BackupSourceDirectoryTimeout, list_backup_source_directories,
)

MAX_QUERIES = 6
MAX_ENTRIES = 100
SECRET = re.compile(r"hfl_(?:api|connect)_[0-9a-f]{64}", re.I)


def absolute_path(value, *, allow_empty=False):
    if allow_empty and value == "":
        return value
    windows = bool(re.match(r"^[A-Za-z]:\\", value))
    path = PureWindowsPath(value) if windows else PurePosixPath(value)
    if (not path.is_absolute() or value.startswith(("//", "\\\\")) or str(path) != value
            or ".." in path.parts or (not windows and "\\" in value)
            or len(value) > 1000 or SECRET.search(value)
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValidationError("Use a canonical absolute local path without credentials; mount roots are allowed.")
    return value


def key(path):
    return str(PureWindowsPath(path)).casefold() if PureWindowsPath(path).drive else path


def _entry(item):
    if not isinstance(item, dict) or item.get("is_dir") is not True:
        return None
    path = item.get("path")
    if not isinstance(path, str):
        return None
    try:
        absolute_path(path)
    except ValidationError:
        return None
    label = str(item.get("label") or item.get("name") or path)[:300]
    if SECRET.search(label) or any(ord(c) < 32 or ord(c) == 127 for c in label):
        label = path
    size = item.get("size")
    modified = str(item.get("mod_time") or "")[:128]
    if SECRET.search(modified) or any(ord(c) < 32 or ord(c) == 127 for c in modified):
        modified = ""
    return {"name": label, "path": path, "path_type": "directory",
            "size_bytes": size if type(size) is int and size >= 0 else None,
            "modified_at": modified,
            "selectable": item.get("selectable", True) is True and item.get("protected") is not True,
            "protected": item.get("protected") is True}


def inventory(request, queries):
    if not 1 <= len(queries) <= MAX_QUERIES:
        raise ValidationError("Request between one and six source/path listings at a time.")
    sources = {}
    seen = set()
    # Authorize the entire batch before contacting any Agent. Never switch identity.
    for query in queries:
        identifier = query["source_id"]
        absolute_path(query["path"], allow_empty=True)
        signature = (identifier, key(query["path"]), query.get("cursor", ""))
        if signature in seen:
            raise ValidationError("Duplicate source/path queries are not needed.")
        seen.add(signature)
        node = wizard.visible(request, "source").filter(pk=identifier).first()
        if node is None:
            raise NotFound("A selected source is unavailable.")
        assert_resource_access(request, "node", identifier, action="resource.view")
        sources[identifier] = node
    results = []
    failures = ((BackupSourceDirectoryNotFound, "PATH_UNAVAILABLE"),
                (BackupSourceDirectoryForbidden, "PATH_FORBIDDEN"),
                (BackupSourceDirectoryTimeout, "AGENT_TIMEOUT"),
                (BackupSourceDirectoryInvalid, "INVALID_PATH"),
                (BackupSourceDirectoryError, "AGENT_ERROR"))
    for query in queries:
        node = sources[query["source_id"]]
        base = {"source_id": node.pk, "source_name": node.name, "requested_path": query["path"]}
        if node.availability != node.Availability.ONLINE or node.status != node.Status.ACTIVE:
            results.append({**base, "state": "unavailable", "code": "SOURCE_NOT_ONLINE"})
            continue
        try:
            data = list_backup_source_directories(
                organization_id=request.auth.organization_id, source_id=f"agent:{node.pk}", path=query["path"],
                wait_timeout_seconds=5, limit=query.get("limit", MAX_ENTRIES), include_files=False,
                include_metadata=True, cursor=query.get("cursor", ""),
            )
        except tuple(kind for kind, _ in failures) as error:
            code = next(code for kind, code in failures if isinstance(error, kind))
            results.append({**base, "state": "unavailable", "code": code})
            continue
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            results.append({**base, "state": "unavailable", "code": "INVALID_RESPONSE"})
            continue
        limit = query.get("limit", MAX_ENTRIES)
        entries = [row for item in data["entries"][:limit] if (row := _entry(item)) is not None]
        root = _entry(data.get("root"))
        cursor = str(data.get("next_cursor") or "")
        if len(cursor) > 2048 or SECRET.search(cursor) or any(ord(c) < 32 for c in cursor):
            cursor = ""
        observed_path = data.get("path") if isinstance(data.get("path"), str) else query["path"]
        try:
            absolute_path(observed_path, allow_empty=True)
        except ValidationError:
            observed_path = query["path"]
        results.append({**base, "state": "listed", "path": observed_path,
                        "root": root, "entries": entries,
                        "has_more": bool(data.get("has_more")) or len(data["entries"]) > limit,
                        "next_cursor": cursor, "cached": data.get("cached") is True,
                        "observation": "recent_recorded_inventory" if data.get("cached") is True else "agent_directory_listing",
                        "filtered_entry_count": min(limit, len(data["entries"])) - len(entries)})
    return {"results": results, "observed_at": timezone.now().isoformat(), "read_only": True,
            "coverage": "Requested directories and returned pages only; not a recursive scan or business-value guarantee.",
            "file_contents_read": False, "configuration_changed": False, "starts_backup": False,
            "analysis_limits": "Directory size zero is not proof of no data. Recommendations require user selection."}
