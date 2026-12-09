"""Shared, short-lived enrollment commands for console and agent integration.

Only an authorized capability reveal may call this renderer. Commands are
sensitive output, never checklist/receipt/audit metadata. Download requests do
not follow redirects; insecure TLS is restricted to the enrollment origin.
"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import re
import shlex
from urllib.parse import urlencode, urlsplit

from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import ValidationError

from common.deploy.site import enrollment_tls_verify
from apps.instance_settings.services.external_access import configured_external_access_url

PLATFORMS = ("linux", "macos", "windows")


def installation_origin(request) -> str:
    """Honor the same runtime public-origin override used by the console."""
    return (configured_external_access_url() or request.build_absolute_uri("/")).rstrip("/")


def command_revision() -> str:
    """Invalidate reviewed deployments when their command renderer changes."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _ps(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@sensitive_variables("token", "url", "body", "command")
def installation(token, platform: str, origin: str) -> dict:
    try:
        parsed = urlsplit(origin)
        if parsed.port == 0:
            raise ValueError
    except ValueError:
        raise ValidationError("Installation commands require a valid HTTPS HFL origin.") from None
    if (not re.fullmatch(r"https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?/?", origin)
            or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or any(c in origin for c in "\r\n\"'`$\\")):
        raise ValidationError("Installation commands require a bare HTTPS HFL origin.")
    origin = origin.rstrip("/")
    if platform not in PLATFORMS or (token.target_platform and token.target_platform != platform):
        raise ValidationError("Select the enrollment's target operating system.")
    if not token.is_active or token.used_at or not token.expires_at or token.expires_at <= timezone.now():
        raise ValidationError("This enrollment is expired, revoked or used; prepare a new enrollment.")
    verify_tls = enrollment_tls_verify()
    url = origin + "/api/v1/node/enrollment/bootstrap?" + urlencode({
        "type": platform, "org": token.transport_key, "role": token.role,
        "token": token.token, "api_base": origin,
    })
    system = token.installation_mode_policy != "auto" and token.installation_mode not in ("user", "user_continuous")
    if platform == "windows":
        # Per-request callback, not ServicePointManager's process-global switch.
        body = [
            "$ErrorActionPreference='Stop'",
            "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12",
            "$d=Join-Path ([IO.Path]::GetTempPath()) ('hfl-'+[guid]::NewGuid().ToString())",
            "$acl=New-Object Security.AccessControl.DirectorySecurity",
            "$acl.SetAccessRuleProtection($true,$false)",
            "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User",
            "$acl.SetOwner($sid)",
            "$acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))",
            "[IO.Directory]::CreateDirectory($d,$acl)|Out-Null", "$p=Join-Path $d 'install.ps1'",
            "$r=[Net.HttpWebRequest]::Create(" + _ps(url) + ")",
            "$r.AllowAutoRedirect=$false", "$r.Timeout=30000",
        ]
        if not verify_tls:
            body += [
                "Write-Warning 'TLS verification is disabled only for this HFL enrollment request.'",
                "Add-Type -TypeDefinition 'using System; using System.Net; public static class HflEnrollmentTls { "
                "public static void Trust(HttpWebRequest r) { var origin=r.RequestUri.GetLeftPart(UriPartial.Authority); "
                "r.ServerCertificateValidationCallback=(sender,cert,chain,errors)=> sender is HttpWebRequest && "
                "((HttpWebRequest)sender).RequestUri.GetLeftPart(UriPartial.Authority)==origin; }}'",
                "[HflEnrollmentTls]::Trust($r)",
            ]
        body += [
            "try {$s=$r.GetResponse(); try {if([int]$s.StatusCode -ne 200){throw 'Expected HTTP 200'}; "
            "$f=[IO.File]::Open($p,[IO.FileMode]::CreateNew); try {$s.GetResponseStream().CopyTo($f)} "
            "finally {$f.Dispose()}} finally {$s.Dispose()}; & $p; if(-not $?){exit 1}} "
            "finally {Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue}",
        ]
        # EncodedCommand avoids expansion of $variables by the caller's PowerShell.
        command = "powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand " + base64.b64encode(
            ";".join(body).encode("utf-16-le")).decode("ascii")
        terminal = "PowerShell"
        instructions = [
            "Log in to the intended Windows host and open PowerShell under the approved installation account.",
            "Run the command below. It uses an execution-policy override only in its child PowerShell process; it does not change the machine policy.",
            "Use an administrator account only if system-wide access is intended and explicitly approved. Do not disable security software or domain policy.",
        ]
    else:
        curl = "curl --proto '=https' --tlsv1.2 --fail --silent --show-error --connect-timeout 20 --max-time 120"
        if not verify_tls:
            curl += " --insecure"
        shell = "sudo bash" if system else "bash"
        body = ("set -e; umask 077; d=$(mktemp -d); trap 'rm -rf -- \"$d\"' EXIT; "
                + "status=$(" + curl + ' --output "$d/install.sh" --write-out \'%{http_code}\' '
                + shlex.quote(url) + '); [ "$status" = 200 ]; ' + shell + ' "$d/install.sh"')
        command = "bash -c " + shlex.quote(body)
        terminal = "Terminal (bash and curl)"
        instructions = [
            "Open a terminal on the intended host under the approved installation account and run the command below.",
            "This infrastructure enrollment requires approved sudo access." if system else
            "Automatic Source Agent installation preserves the caller's identity; it does not silently use sudo.",
        ]
    return {"command": command, "platform": platform, "terminal": terminal,
            "expires_at": token.expires_at.isoformat(), "verify_tls": verify_tls,
            "instance": origin, "sensitive": True, "instructions": instructions,
            "starts_backup": False, "registration_requires_verification": True,
            "execution_policy": "child_process_bypass" if platform == "windows" else "unchanged"}
