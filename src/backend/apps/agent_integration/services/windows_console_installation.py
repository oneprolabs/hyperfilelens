"""Legacy console command for direct manual Windows Source Agent handoff only.

Match the browser's buildEnrollmentInstallCommand/buildWindowsEnrollmentInstallCommand
from e2d00eb8. Do not use this renderer for local or SSH execution. The console
continues to use its own existing builder without depending on the integration.
"""

import hashlib
from ipaddress import IPv6Address
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit

from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import ValidationError

from apps.instance_settings.services.external_access import normalize_external_access_url
from common.deploy.site import enrollment_tls_verify

COMMAND_FORMAT = "console_powershell"


def command_revision() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _console_origin(origin: str) -> str:
    try:
        parsed = urlsplit(normalize_external_access_url(origin))
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not host:
            raise ValueError
        if ":" in host:
            host = f"[{IPv6Address(host).compressed}]"
        elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
            raise ValueError
        return f"https://{host}" + (f":{parsed.port}" if parsed.port else "")
    except ValueError:
        raise ValidationError("Installation commands require a bare HTTPS HFL origin.") from None


@sensitive_variables("token", "query", "url", "body", "command")
def installation(token, origin: str) -> dict:
    if token.role != "agent" or token.target_platform != "windows":
        raise ValidationError("Select a Windows Source Agent enrollment.")
    origin = _console_origin(origin)
    verify_tls = enrollment_tls_verify()
    query = urlencode({"type": "windows", "org": token.transport_key, "role": "agent",
                       "token": token.token, "api_base": origin})
    url = origin + "/api/v1/node/enrollment/bootstrap?" + query
    path = "[System.IO.Path]::Combine([System.IO.Path]::GetTempPath(),'hfl-bootstrap.ps1')"
    body = ["[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12"]
    if not verify_tls:
        body += [
            "Write-Warning 'TLS certificate verification is disabled. Use only on a trusted private network.'",
            "[Net.ServicePointManager]::ServerCertificateValidationCallback={[bool]1}",
        ]
    body += [f"(New-Object Net.WebClient).DownloadFile('{url}',{path})", f"& ({path})"]
    command = 'powershell -NoProfile -ExecutionPolicy Bypass -Command "' + ";".join(body) + '"'
    instructions = [
        "Open PowerShell on the intended Windows host under the approved installation account and run the command.",
        "Use administrator privileges only when system-wide access is intended; the command does not elevate automatically.",
        "The execution-policy override applies to the child PowerShell process, not the machine or domain.",
    ]
    if not verify_tls:
        instructions.append("TLS verification is disabled in the child PowerShell process; use only on a trusted private network.")
    return {"command": command, "command_format": COMMAND_FORMAT, "platform": "windows", "terminal": "PowerShell",
            "expires_at": token.expires_at.isoformat(), "verify_tls": verify_tls,
            "tls_scope": "verified" if verify_tls else "child_process",
            "instance": origin, "sensitive": True, "instructions": instructions,
            "starts_backup": False, "registration_requires_verification": True,
            "execution_policy": "child_process_bypass"}
