"""Serve the deployment's approved, credential-free Codex release."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from django.views.decorators.http import require_safe

VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
SHA256 = re.compile(r"[a-f0-9]{64}")
FORMAT = "skill-cli-v1"
MAX_MANIFEST_BYTES = 16_384
# Platforms accepted by the HFL-hosted native Codex bootstrap.
SUPPORTED_PLATFORMS = ("macos", "windows")
ORIGIN = re.compile(r"https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?")


def _canonical_origin(value):
    if not ORIGIN.fullmatch(value):
        return None
    try:
        port = urlsplit(value).port
    except ValueError:
        return None
    if port == 0:
        return None
    return value.lower().removesuffix(":443")


def _release_file(root, filename):
    candidate = root / filename
    if candidate.is_symlink() or not candidate.is_file():
        raise Http404("Codex release is not available.")
    return candidate


def _approved_release():
    root = Path(settings.HFL_CODEX_RELEASE_DIR)
    try:
        with _release_file(root, "manifest.json").open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError
        manifest = json.loads(raw)
        version = manifest["version"]
        items = manifest["artifacts"]
        if (
            manifest.get("format") != FORMAT
            or manifest.get("enrollment") != "stdin-v1"
            or not VERSION.fullmatch(version)
            or tuple(map(int, version.split("."))) < (0, 2, 0)
            or not isinstance(items, dict)
            or set(items) not in ({"source"}, {"source", "skill_cli"})
        ):
            raise ValueError
        artifacts = {}
        for name, entry in items.items():
            filename = (f"hfl-codex-marketplace-{version}-source.tar.gz" if name == "source"
                        else f"hfl-skill-cli-{version}.tar.gz")
            digest = entry["sha256"]
            if entry["filename"] != filename or not SHA256.fullmatch(digest):
                raise ValueError
            _release_file(root, filename)
            artifacts[name] = {"filename": filename, "sha256": digest}
        approved = {
            "version": version,
            "format": FORMAT,
            "enrollment": "stdin-v1",
            "platforms": list(SUPPORTED_PLATFORMS),
            "artifacts": artifacts,
        }
        if tuple(map(int, version.split("."))) >= (0, 3, 0):
            approved["installer"] = "python-v1"
            approved["installer_enrollment"] = "stdin-v1"
        return root, approved
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Http404("Codex release is not available.") from exc


@require_safe
def plugin_release(request):
    _, manifest = _approved_release()
    if (
        request.is_secure() and not settings.HFL_AGENT_VERIFY_TLS
        and tuple(map(int, manifest["version"].split("."))) >= (0, 7, 9)
    ):
        origin = _canonical_origin("https://" + request.get_host())
        configured = settings.HFL_AGENT_UNVERIFIED_TLS_ORIGIN
        if origin and (not configured or _canonical_origin(configured) == origin):
            manifest["unverified_tls_origin"] = origin
    if request.is_secure() and settings.HFL_INTEGRATION_OAUTH_ENABLED:
        manifest["desktop_oauth_enabled"] = True
    response = JsonResponse(manifest)
    response["Cache-Control"] = "no-store"
    return response


@require_safe
def plugin_artifact(_request, filename):
    root, manifest = _approved_release()
    if not any(entry["filename"] == filename for entry in manifest["artifacts"].values()):
        raise Http404("Codex release is not available.")
    try:
        stream = _release_file(root, filename).open("rb")
    except OSError as exc:
        raise Http404("Codex release is not available.") from exc
    response = FileResponse(stream, content_type="application/gzip", as_attachment=True, filename=filename)
    response["Cache-Control"] = "no-store"
    return response


@require_safe
def plugin_installer(_request, extension="sh"):
    _, manifest = _approved_release()
    if extension not in {"sh", "py"} or (extension == "py" and manifest.get("installer") != "python-v1"):
        raise Http404("Codex installer is not available.")
    script = Path(__file__).resolve().parents[1] / "assets" / f"install.{extension}"
    response = FileResponse(
        script.open("rb"), content_type="text/plain; charset=utf-8", as_attachment=True, filename=f"hfl-codex-install.{extension}",
    )
    response["Cache-Control"] = "no-store"
    return response
