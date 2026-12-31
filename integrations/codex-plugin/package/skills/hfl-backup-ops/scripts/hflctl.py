"""One-shot scoped HyperFileLens client for the installed Codex Skill."""

import argparse
import base64
import ctypes as C
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv6Address
import json
import os
from pathlib import Path
import platform as host_platform
import re
import secrets
import select
import shlex
import socket
import subprocess
import ssl
import stat
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = "/api/v1/agent-integration/"
SUBSCRIPTION_UPGRADE = "/api/v1/subscription/personal/plugin-upgrade/"
FORMAT = "skill-cli-v1"
KEY = re.compile(r"hfl_api_[0-9a-f]{64}")
CODE = re.compile(r"hfl_connect_[0-9a-f]{64}")
OAUTH_ACCESS = re.compile(r"hfl_oauth_at_[0-9a-f]{64}")
OAUTH_REFRESH = re.compile(r"hfl_oauth_rt_[0-9a-f]{64}")
OAUTH_CODE = re.compile(r"hfl_oauth_code_[0-9a-f]{64}")
SECRET = re.compile(r"hfl_(?:api|connect|oauth_(?:at|rt|code))_[0-9a-f]{64}", re.IGNORECASE)
WINDOWS_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?:$|[^\\/])")
WINDOWS_PATH_SEARCH_MAX_DIRECTORIES = 128
WINDOWS_PATH_SEARCH_MAX_PAGES = 8
SAAS_ORIGIN = "https://app.hyperfilelens.com"
MARKET_BUILD = False
PREVIEW_CA = None
SAAS_CLIENT = "hyperfilelens-chatgpt-desktop"
SAAS_SCOPE = "hfl.integration.read hfl.integration.write"
SAAS_RESULT_PATH = "/auth/hfl-integration/result"
DELETION_OPERATIONS = (
    "deregister_agent", "deregister_nas", "remove_agent", "remove_proxy", "delete_repository",
    "delete_backup_policy", "delete_file_filter", "delete_snapshot", "reset_agent_backup", "reset_nas_backup",
    "discard_failed_configuration", "delete_restore_plan", "delete_source_tag", "delete_alert_policy",
    "delete_notification_channel",
)

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
HOST = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?\Z")
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_RESPONSE = 1024 * 1024
REPORT_SCHEMA = "hfl.ops-report.v1"
REPORT_KINDS = {
    "backup-operations": "backup_operations",
    "backup-failures": "backup_failures",
    "protection-gaps": "protection_gaps",
}


REPORT_DATETIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})")


class Failure(Exception):
    """A diagnostic safe to print without including user or server input."""


class UnconfirmedResponse(Failure):
    """The request did not return a definitive HFL response."""


class InvalidConfigurationConfirmation(Failure):
    """A definitive rejection of a backup configuration confirmation token."""


class SaaSLoginRequired(Failure):
    """Missing or definitively rejected SaaS authorization, not a network failure."""


SHELL_DAMAGED_WINDOWS_PATH = (
    "Use a canonical absolute Windows path such as C:\\ or E:\\folder. When invoking hflctl "
    "from a shell, quote Windows paths so backslashes survive: use single quotes on "
    "macOS/Linux or double quotes in PowerShell. Values such as C: or E:folder have lost "
    "their drive separator."
)


def validate_wizard_path_arguments(args):
    values = []
    for name in ("path", "source_path", "target_path", "repository_path"):
        value = getattr(args, name, None)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, list):
            values.extend(item for item in value if isinstance(item, str))
    for name in ("add_paths", "remove_paths"):
        values.extend(item for item in (getattr(args, name, None) or []) if isinstance(item, str))
    for mapping in getattr(args, "mappings", None) or []:
        if isinstance(mapping, dict):
            values.extend(mapping.get(name) for name in ("source_path", "target_path")
                          if isinstance(mapping.get(name), str))
    if any(WINDOWS_DRIVE_RELATIVE.match(value) for value in values):
        raise Failure(SHELL_DAMAGED_WINDOWS_PATH)


RECONNECT = "Generate a complete installation and connection prompt in HFL and use it to reconnect in a local agent session."
AUTH_FAILURES = {
    "KEY_DISABLED": "The HFL API key used by this connection is disabled. Select another active API key, or have the key enabled, then reconnect.",
    "KEY_EXPIRED": "The HFL API key used by this connection has expired. Select or create an active API key, then reconnect.",
    "KEY_REVOKED": "The HFL API key used by this connection was revoked. Select or create an active API key, then reconnect.",
    "DEVICE_EXPIRED": "This device's saved HFL connection has expired. Reconnect using an active HFL API key.",
    "DEVICE_REVOKED": "This device's saved HFL connection was revoked. Reconnect using an active HFL API key.",
    "CREDENTIAL_INVALID": "HFL no longer recognizes this device's saved connection. The exact cause is unavailable; check the selected API key in HFL.",
}


def response_problem(response):
    # The error body is untrusted. Only callers' allowlisted codes may reach
    # stderr; never print error titles, diagnostics, paths or other raw fields.
    try:
        limit = 8192
        raw = response.read(limit + 1)
        envelope = json.loads(raw.decode("utf-8")) if len(raw) <= limit else None
        data = envelope.get("data") if isinstance(envelope, dict) else None
        if isinstance(data, dict) and isinstance(data.get("code"), str):
            return data
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        pass
    return {}


def integration_error_code(response, *, problem=None):
    code = (response_problem(response) if problem is None else problem).get("code", "")
    prefix = "AGENT_INTEGRATION."
    return code[len(prefix):] if code.startswith(prefix) else None


def request_id_suffix(value):
    if isinstance(value, str) and (re.fullmatch(r"[a-fA-F0-9]{32}", value) or UUID.fullmatch(value)):
        return " Request ID: {}.".format(value)
    return ""


def unauthorized_failure(response):
    code = integration_error_code(response)
    if code == "IDENTITY_UNAVAILABLE":
        return Failure("[AGENT_INTEGRATION.IDENTITY_UNAVAILABLE] The connected HFL user or organization no longer has access. Ask an administrator to check account and organization membership before reconnecting.")
    if code in AUTH_FAILURES:
        return Failure("[AGENT_INTEGRATION.{}] {} {}".format(code, AUTH_FAILURES[code], RECONNECT))
    return Failure("HFL no longer accepts this device's saved connection (HTTP 401). The exact cause is unavailable; check that the selected HFL API key is active. " + RECONNECT)


DESTINATION_FAILURES = {
    "RESTORE_REPOSITORY_ADMISSION_FAILED": "Repository admission failed; no restore was submitted.",
    "TARGET_UNAVAILABLE": "The target Agent must be active and online.",
    "TARGET_CHECK_TIMEOUT": "HFL timed out checking a restore destination; directory existence is unverified.",
    "TARGET_ACCESS_DENIED": "The target Agent cannot access or create the requested directory.",
    "TARGET_PATH_PROTECTED": "Select a directory outside protected paths.",
    "TARGET_UNVERIFIED": "The Agent could not verify a restore destination; do not assume it is missing.",
    "TARGET_NOT_DIRECTORY": "A restore destination or its parent is not a directory.",
    "TARGET_MISSING": "A restore destination is missing; review a new configuration checklist before creating it.",
    "TARGET_PARENT_MISSING": "The parent directory is missing; select an existing parent.",
    "TARGET_AGENT_UPGRADE_REQUIRED": "The Agent is too old to create this restore directory; upgrade it or reuse an existing directory.",
    "TARGET_NAME_INVALID": "Use a valid folder name for the target Agent's operating system.",
    "TARGET_PATH_PLATFORM_MISMATCH": "Use an absolute path for the target Agent's operating system.",
    "TARGET_CREATE_FAILED": "The Agent could not create the restore directory; the plan was not saved.",
    "TARGET_MISSING_AFTER_CREATE": "The restore directory could not be verified after creation; the plan was not saved.",
}


CONFIGURATION_FAILURES = {
    "CONFIG_CONFIRMATION_INVALID": "The confirmation is invalid or expired. Inspect the draft, then review a fresh checklist.",
    "CONFIG_RESOURCE_CHANGED": "A reviewed setting or linked resource changed. Review and confirm a fresh checklist.",
    "CONFIG_DIRECTORY_VERIFICATION_TIMEOUT": "Directory verification did not finish in time. No configuration was created.",
    "CONFIG_DIRECTORY_UNVERIFIED": "The Agent could not verify the selected directory. Check the exact path and Agent access.",
    "CONFIG_REPOSITORY_UNAVAILABLE": "The selected repository is not eligible or its external route is not ready. Inspect the repository before proceeding.",
    "CONFIG_PERSONAL_EXTENSION_REQUIRED": "HFL must upgrade its Personal Edition extension before verifying backup configuration targets.",
    "CONFIG_ALREADY_EXISTS": "A backup configuration already exists for this Agent. Check its current configuration in flow 1.4; do not create a duplicate.",
    "CONFIG_SOURCE_UNAVAILABLE": "The selected Agent is unavailable. Verify it is active and online.",
    "CONFIG_SELECTION_INCOMPLETE": "The draft is missing a required backup configuration selection. Check the source, directory, repository and run intent.",
    "CONFIG_DRAFT_UNAVAILABLE": "The draft is closed, expired, or already used. Inspect its receipt before preparing another draft.",
    "CONFIG_SAVE_REJECTED": "HFL rejected saving the configuration. Inspect the draft receipt and use the request ID to diagnose failure.",
}


def wizard_conflict(response, *, problem=None):
    problem = response_problem(response) if problem is None else problem
    code = integration_error_code(response, problem=problem)
    if code in CONFIGURATION_FAILURES:
        message = "[AGENT_INTEGRATION.{}] {}".format(code, CONFIGURATION_FAILURES[code])
        meta = problem.get("meta")
        if isinstance(meta, dict):
            stage = meta.get("stage")
            if stage in ("checklist", "confirmation", "directory_probe", "commit"):
                message += " Stage: {}.".format(stage)
            directory = meta.get("directory")
            if (code in ("CONFIG_DIRECTORY_UNVERIFIED", "CONFIG_DIRECTORY_VERIFICATION_TIMEOUT")
                    and isinstance(directory, str) and 1 <= len(directory) <= 512
                    and not SECRET.search(directory) and all(ord(c) >= 32 and ord(c) != 127 for c in directory)):
                message += " Directory: {}.".format(directory)
            changed = meta.get("changed_sections")
            if isinstance(changed, list):
                sections = [name for name in ("configuration", "source", "repository", "policy", "filter") if name in changed]
                if sections:
                    message += " Changed sections: {}.".format(", ".join(sections))
        message += request_id_suffix(problem.get("request_id"))
        return (InvalidConfigurationConfirmation if code == "CONFIG_CONFIRMATION_INVALID" else Failure)(message)
    if code in DESTINATION_FAILURES:
        message = "[AGENT_INTEGRATION.{}] {}".format(code, DESTINATION_FAILURES[code])
        errors = problem.get("errors")
        if isinstance(errors, list):
            for error in errors:
                if not isinstance(error, dict) or error.get("field") not in ("target_path", "source_path"):
                    continue
                path = error.get("message")
                if (isinstance(path, str) and 0 < len(path) <= 1000 and path.isprintable()
                        and (path.startswith("/") or re.match(r"^[A-Za-z]:\\", path)) and not SECRET.search(path)):
                    label = "Source path" if error["field"] == "source_path" else "Target directory"
                    message += " {}: {}.".format(label, path)
        return Failure(message)
    return Failure("The HFL draft changed, expired, or cannot be created; reload its current state.")


def wizard_backup_quota_failure(problem):
    code = problem.get("code")
    meta = problem.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if code == "SUBSCRIPTION.QUOTA_EXCEEDED":
        if (meta.get("scope") == "personal_subscription" and meta.get("quota_type") == "max_storage_bytes"
                and meta.get("next_action") == "view_personal_subscription_plans"):
            message = "Your personal backup storage is full. Check current upgrade options with hflctl billing recommend --meter storage."
        else:
            message = "A storage quota blocked this backup. Review Resource Usage or ask the administrator which limit was reached."
    elif code == "BACKUP.REPOSITORY_QUOTA_EXCEEDED":
        message = "The repository reached its configured storage limit. Review repository settings or free space before retrying."
    elif code == "SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE":
        message = "HFL could not verify storage usage. Review Resource Usage or retry later."
    elif code == "SUBSCRIPTION.RECOVERY_ONLY":
        message = ("Your subscription is in recovery. Open Account > Subscription before retrying the backup."
                   if meta.get("next_action") == "view_personal_subscription" else
                   "The repository owner's subscription is in recovery. Do not retry the backup until the owner reviews their subscription.")
    elif code == "SUBSCRIPTION.RESTORE_WINDOW_ENDED":
        message = ("The restore window has ended. Open Account > Subscription before retrying."
                   if meta.get("next_action") == "view_personal_subscription" else
                   "The restore window has ended. Ask the repository owner to review their subscription before retrying.")
    elif code == "SUBSCRIPTION.PAYMENT_CONFIRMATION_PENDING":
        message = "Restores are paused. Wait for payment confirmation before retrying."
    else:
        return None
    return Failure("[{}] {}".format(code, message))


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def address(value, standalone):
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
        if (
            any(ord(ch) <= 32 or ord(ch) >= 127 for ch in value)
            or any(ch in value for ch in "?#@%\\")
            or parsed.scheme != "https"
            or not host
            or not (HOST.fullmatch(host) or ":" in host and parsed.netloc.startswith("["))
            or parsed.path not in ("", "/")
            or port == 0
        ):
            raise ValueError
        authority = "[{}]".format(host) if ":" in host else host
        if port is not None:
            authority += ":{}".format(port)
        if parsed.netloc.lower() != authority:
            raise ValueError
    except (ValueError, TypeError):
        raise Failure("Enter a bare HTTPS origin for the HFL instance.") from None
    if standalone and host not in LOOPBACK:
        raise Failure("Standalone mode is only available for localhost, 127.0.0.1 or [::1].")
    origin_authority = authority.rsplit(":", 1)[0] if port == 443 else authority
    return "https://" + origin_authority, host, port, authority


class Client:
    def __init__(self, origin, standalone=False, connection=http.client.HTTPSConnection, allow_unverified_tls=False):
        if standalone and allow_unverified_tls:
            raise Failure("Choose only one HFL certificate mode.")
        self.origin, self.host, self.port, self.authority = address(origin, standalone)
        self.standalone = standalone
        self.connection = connection
        self.allow_unverified_tls = allow_unverified_tls
        self._exception_checked = False

    def _connection(self, timeout=15):
        target = "127.0.0.1" if self.standalone and self.host == "localhost" else self.host
        if self.standalone or self.allow_unverified_tls:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls.check_hostname = False
            tls.verify_mode = ssl.CERT_NONE
        else:
            # Optional CA applies only to a separately built loopback preview.
            ca = PREVIEW_CA if self.origin == SAAS_ORIGIN and self.host in LOOPBACK else None
            tls = ssl.create_default_context(cadata=ca) if ca else ssl.create_default_context()
        return self.connection(target, self.port, timeout=timeout, context=tls)

    def _check_tls_exception(self):
        # Fetch the deployment policy without a credential before using the
        # persisted exception. This is opt-out enforcement, not TLS identity.
        if not self.allow_unverified_tls or self._exception_checked:
            return
        try:
            conn = self._connection()
            try:
                conn.request("GET", ROOT + "plugin-release/", headers={"Host": self.authority})
                response = conn.getresponse()
                if response.status != 200:
                    raise ValueError
                raw = response.read(16385)
                manifest = json.loads(raw.decode("utf-8")) if len(raw) <= 16384 else None
                if not isinstance(manifest, dict) or manifest.get("unverified_tls_origin") != self.origin:
                    raise ValueError
            finally:
                conn.close()
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            raise Failure("HFL has not enabled HTTPS compatibility for this exact origin; no credential was sent.") from None
        self._exception_checked = True

    def request(self, endpoint, key=None, query=None, payload=None, method=None, timeout=None):
        method = method or ("POST" if payload is not None else "GET")
        path = (SUBSCRIPTION_UPGRADE if endpoint == "personal-upgrade/" else ROOT + endpoint)
        path += "?" + urlencode(query) if query else ""
        headers = {"Accept": "application/json", "Host": self.authority}
        if key is not None:
            if not (matches(KEY, key) or (matches(OAUTH_ACCESS, key) and self.origin == SAAS_ORIGIN
                                          and not self.standalone and not self.allow_unverified_tls)):
                raise Failure("Invalid HFL credential format or origin.")
            headers["Authorization"] = "Bearer " + key
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        self._check_tls_exception()
        try:
            conn = self._connection() if timeout is None else self._connection(timeout=timeout)
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                status = response.status
                if status == 204 and method == "DELETE" and endpoint.startswith("wizard/drafts/"):
                    return {"state": "cancelled"}
                if status != 200:
                    if endpoint == "personal-upgrade/" and status in (404, 409, 503):
                        raise Failure("Personal upgrade options are unavailable or have changed (HTTP {}). Refresh the catalog or quota and check payment status before retrying.".format(status))
                    if endpoint == "enrollment/redeem/":
                        raise Failure("HFL could not redeem the connection code (HTTP {}); generate a new prompt if needed.".format(status))
                    if endpoint == "wizard/windows-install-command/" and status == 409:
                        raise Failure("HFL could not issue this Windows enrollment (HTTP 409); inspect any existing enrollment before requesting a new one.")
                    if endpoint == "wizard/windows-install-command/" and status == 404:
                        raise Failure("This HFL instance does not provide direct Windows installation commands (HTTP 404); use the HFL console or upgrade the instance.")
                    unavailable = response_problem(response) if status == 503 and endpoint.startswith("wizard/") else None
                    if unavailable and integration_error_code(response, problem=unavailable) == "CONFIG_PERSONAL_EXTENSION_REQUIRED":
                        raise wizard_conflict(response, problem=unavailable)
                    if status in (403, 409, 503) and endpoint.startswith("wizard/drafts/") and endpoint.endswith("/submit/"):
                        body = response_problem(response) if unavailable is None else unavailable
                        quota_failure = wizard_backup_quota_failure(body)
                        if quota_failure is not None:
                            raise quota_failure
                        if status == 409:
                            raise wizard_conflict(response, problem=body)
                    if status == 400 and endpoint.startswith("wizard/"):
                        problem = response_problem(response)
                        errors = problem.get("errors")
                        if isinstance(errors, list):
                            for error in errors:
                                if not isinstance(error, dict):
                                    continue
                                field, detail = error.get("field"), error.get("message")
                                if field == "target_source_id" and detail == "One recovery run requires a single target Agent.":
                                    raise Failure(detail)
                                if field == "snapshot_id" and detail in (
                                    "Choose a snapshot when running the saved plan.",
                                    "Select a compatible snapshot for this run.",
                                    "The selected snapshot is unavailable. Choose another recovery point.",
                                    "The selected snapshot does not cover all plan paths.",
                                    "The selected snapshot has no usable backup roots.",
                                ):
                                    raise Failure("snapshot_id: " + detail)
                    if status == 409 and endpoint.startswith("wizard/"):
                        raise wizard_conflict(response)
                    if status == 404 and endpoint.startswith("wizard/"):
                        raise Failure("The HFL draft or resource is unavailable, or this HFL version does not support wizard preparation.")
                    if status == 404 and endpoint.startswith("reports/"):
                        raise Failure("This HFL version does not serve the requested operations report.")
                    if status == 403 and endpoint == "reports/protection-gaps/":
                        raise Failure("HFL denied the protection gaps report; check the account's protection permissions.")
                    if status == 401:
                        if matches(OAUTH_ACCESS, key):
                            raise SaaSLoginRequired("HFL SaaS rejected the saved authorization. Sign in to HyperFileLens again.")
                        raise unauthorized_failure(response)
                    if status == 403:
                        raise Failure("HFL denied access for the current connection (HTTP 403). Check the organization and permissions for this operation. This response does not identify an expired or disabled key.")
                    if status >= 500:
                        raise UnconfirmedResponse("HFL request failed (HTTP {}).{}".format(
                            status, request_id_suffix(response.getheader("X-Request-ID"))))
                    raise Failure("HFL request failed (HTTP {}). Redirects are not followed.".format(status))
                restore_submission = payload is not None and endpoint.endswith("/submit/") and payload.get(
                    "confirmed") in ("restore_once", "create_restore_plan", "run_restore_plan")
                path_list_draft = payload is not None and any(
                    field in payload.get("selection", {}) for field in ("source_paths", "mappings"))
                limit = (16384 if endpoint in ("wizard/windows-install-command/", "wizard/linux-onboarding/") else
                         8192 if payload is not None and not restore_submission and not path_list_draft
                         and endpoint != "wizard/path-inventory/" else MAX_RESPONSE)
                raw = response.read(limit + 1)
            finally:
                conn.close()
        except (OSError, ValueError, http.client.HTTPException):
            raise UnconfirmedResponse("Could not reach the configured HFL instance over HTTPS.") from None
        try:
            envelope = json.loads(raw.decode("utf-8")) if len(raw) <= limit else None
            if not isinstance(envelope, dict) or type(envelope.get("code")) is not int or envelope["code"] != 0:
                raise ValueError
            if not isinstance(envelope.get("data"), dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise UnconfirmedResponse("Invalid response from HFL.") from None
        return envelope["data"]

    def redeem(self, key_id, code):
        if not matches(UUID, key_id) or not matches(CODE, code):
            raise Failure("Invalid HFL connection code or public key ID.")
        data = self.request("enrollment/redeem/", payload={"key_id": key_id, "connection_code": code})
        if data.get("key_id") != key_id or not matches(KEY, data.get("secret")):
            raise Failure("Invalid connection response from HFL.")
        return data["secret"]

    def context(self, key):
        data = self.request("context/", key)
        user, org = data.get("user"), data.get("organization")
        oauth = matches(OAUTH_ACCESS, key)
        identity_field = "authorization_id" if oauth else "key_id"
        if (
            not matches(UUID, data.get(identity_field)) or data.get("scope") not in ("backup_tasks.read", "user.permissions")
            or not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] < 1
            or not isinstance(user.get("name"), str) or not isinstance(org, dict)
            or not isinstance(org.get("key"), str) or not org["key"] or not isinstance(org.get("name"), str)
        ):
            raise Failure("HFL did not return an authorized integration identity.")
        result = {identity_field: data[identity_field], "scope": data["scope"], "instance": self.origin,
                  "user": {"id": user["id"], "name": user["name"]},
                  "organization": {"key": org["key"], "name": org["name"]}}
        # Omitted means unknown (older instance); only an explicit null means no expiry.
        if not oauth and "key_expires_at" in data:
            expiry = data["key_expires_at"]
            if expiry is None:
                result["key_expires_at"] = None
            elif matches(REPORT_DATETIME, expiry):
                # strptime with an unpunctuated offset supports Python 3.6.
                normalized = expiry[:-1] + "+0000" if expiry.endswith("Z") else expiry[:-3] + expiry[-2:]
                fmt = "%Y-%m-%dT%H:%M:%S.%f%z" if "." in normalized else "%Y-%m-%dT%H:%M:%S%z"
                try:
                    datetime.strptime(normalized, fmt)
                except ValueError:
                    pass
                else:
                    result["key_expires_at"] = expiry
        authorization = data.get("authorization")
        if authorization is not None:
            if (not isinstance(authorization, dict) or authorization.get("mode") != "user_permissions"
                    or authorization.get("business_changes") != "checklist_confirmation"):
                raise Failure("HFL returned an unsupported authorization contract.")
            result["scope"] = "user.permissions"
            result["authorization"] = {"mode": "user_permissions", "business_changes": "checklist_confirmation"}
        if oauth:
            scopes = data.get("oauth_scopes")
            if (data.get("credential_type") != "oauth" or not isinstance(scopes, list)
                    or "hfl.integration.read" not in scopes or any(scope not in (*SAAS_SCOPE.split(), "hfl.integration.subscription_review") for scope in scopes)):
                raise Failure("HFL returned an unsupported SaaS authorization contract.")
            result.update({"credential_type": "oauth", "oauth_scopes": scopes})
        return result

    def check_oauth_transport(self):
        if self.origin != SAAS_ORIGIN or self.standalone or self.allow_unverified_tls:
            raise Failure("SaaS authorization requires the configured trusted HTTPS origin.")
        conn = self._connection(timeout=10)
        try:
            conn.connect()
        except ssl.CertificateError:
            raise Failure("HFL SaaS HTTPS certificate verification failed. Use a trusted certificate; the browser was not opened.") from None
        except (OSError, http.client.HTTPException):
            raise Failure("Could not reach HFL SaaS over HTTPS. The browser was not opened.") from None
        finally:
            conn.close()

    def oauth_token(self, **params):
        if self.origin != SAAS_ORIGIN or self.standalone or self.allow_unverified_tls:
            raise Failure("SaaS authorization requires the configured trusted HTTPS origin.")
        conn = self._connection()
        try:
            body = urlencode(dict(params, client_id=SAAS_CLIENT)).encode("ascii")
            conn.request("POST", ROOT + "oauth/token/", body=body, headers={
                "Host": self.authority, "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded",
            })
            response = conn.getresponse()
            if response.status != 200:
                if response.status == 400 and params.get("grant_type") == "refresh_token":
                    rejected = response.read(8193)
                    problem = json.loads(rejected) if len(rejected) <= 8192 else None
                    if isinstance(problem, dict) and problem.get("error") == "invalid_grant":
                        raise SaaSLoginRequired("The saved HFL SaaS authorization expired or was revoked. Sign in again.")
                raise Failure("HFL did not grant or refresh SaaS access. Check the service or retry.")
            raw = response.read(8193)
            data = json.loads(raw) if len(raw) <= 8192 else None
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            raise Failure("Could not receive a valid HFL SaaS token response over HTTPS.") from None
        finally:
            conn.close()
        if (not isinstance(data, dict) or data.get("token_type") != "Bearer"
                or not matches(OAUTH_ACCESS, data.get("access_token")) or not matches(OAUTH_REFRESH, data.get("refresh_token"))
                or type(data.get("expires_in")) is not int or not 1 <= data["expires_in"] <= 600):
            raise Failure("HFL did not return a valid short-lived SaaS token.")
        return {"access": data["access_token"], "refresh": data["refresh_token"],
                "expires_at": int(time.time()) + data["expires_in"]}

    def task_page(self, key, page, page_size):
        if not 1 <= page <= 1000 or not 1 <= page_size <= 50:
            raise Failure("Page must be 1–1000 and page size 1–50.")
        data = self.request("backup-tasks/", key, {"page": page, "page_size": page_size})
        tasks = data.get("tasks")
        if (
            type(data.get("page")) is not int or data["page"] != page
            or type(data.get("page_size")) is not int or data["page_size"] != page_size
            or type(data.get("has_next")) is not bool or not isinstance(tasks, list) or len(tasks) > page_size
        ):
            raise Failure("Invalid task page returned by HFL.")
        fields = ("task_uuid", "status", "created_at", "started_at", "finished_at", "detail_path")
        result = []
        for task in tasks:
            if (
                not isinstance(task, dict) or not matches(UUID, task.get("task_uuid"))
                or not all(isinstance(task.get(field), str) for field in ("status", "created_at", "detail_path"))
                or any(task.get(field) is not None and not isinstance(task[field], str) for field in ("started_at", "finished_at"))
            ):
                raise Failure("Invalid task summary returned by HFL.")
            result.append({field: task.get(field) for field in fields})
        return {"tasks": result, "page": page, "page_size": page_size, "has_next": data["has_next"]}


    def report(self, key, kind, query):
        if kind not in REPORT_KINDS:
            raise Failure("Unsupported HFL operations report.")
        if kind != "protection-gaps" and any(not matches(REPORT_DATETIME, query.get(field)) for field in ("start", "end")):
            raise Failure("Use RFC 3339 timestamps with explicit UTC offsets for the report window.")
        data = self.request("reports/" + kind + "/", key, query)
        if (
            data.get("schema") != REPORT_SCHEMA or data.get("kind") != REPORT_KINDS[kind]
            or not isinstance(data.get("organization"), str) or not data["organization"]
            or not isinstance(data.get("generated_at"), str) or not isinstance(data.get("scope"), dict)
            or not isinstance(data.get("summary"), dict) or not isinstance(data.get("examples"), list)
            or type(data.get("example_limit")) is not int or not 1 <= data["example_limit"] <= 20
            or len(data["examples"]) > data["example_limit"]
            or any(not isinstance(example, dict) for example in data["examples"])
        ):
            raise Failure("Invalid operations report returned by HFL.")
        return {field: data[field] for field in (
            "schema", "kind", "organization", "generated_at", "scope", "summary", "examples", "example_limit",
        )}


    def operations(self, key, args):
        if self.standalone:
            raise Failure("Operation reads require a verified HTTPS connection; reconnect without standalone mode.")
        if args.operations_action == "tasks" and args.kind in ("backup", "restore"):
            return self.request("operations/tasks/", key, {"kind": args.kind})
        if args.operations_action == "task" and matches(UUID, args.task_id):
            return self.request("operations/tasks/" + args.task_id + "/", key)
        if args.operations_action == "health" and args.kind in ("source", "repository", "alerts"):
            return self.request("operations/health/", key, {"kind": args.kind})
        if args.operations_action == "audit" and all(matches(REPORT_DATETIME, value) for value in (args.start, args.end)):
            return self.request("operations/audit/", key, {"start": args.start, "end": args.end})
        raise Failure("Provide a valid task UUID, health kind, or audit window with explicit UTC offsets.")

    def directory_inventory(self, key, queries):
        return self.request("wizard/path-inventory/", key, payload={"queries": queries}, timeout=60)

    def _path_inventory_result(self, key, source_id, path, *, cursor=""):
        data = self.directory_inventory(key, [
            {"source_id": source_id, "path": path, "limit": 100, "cursor": cursor},
        ])
        results = data.get("results")
        if not isinstance(results, list) or len(results) != 1:
            raise Failure("HFL did not return the requested directory listing.")
        result = results[0]
        if (not isinstance(result, dict) or result.get("source_id") != source_id
                or result.get("requested_path") != path
                or result.get("state") not in ("listed", "unavailable")
                or (result["state"] == "listed" and not isinstance(result.get("entries"), list))):
            raise Failure("HFL did not return the requested directory listing.")
        return result

    def _complete_path_inventory(self, key, source_id, path):
        entries = []
        cursor = ""
        for _ in range(WINDOWS_PATH_SEARCH_MAX_PAGES):
            result = self._path_inventory_result(key, source_id, path, cursor=cursor)
            if result["state"] != "listed":
                return result, False
            entries.extend(result["entries"])
            if not result.get("has_more"):
                return dict(result, entries=entries), True
            next_cursor = result.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                return result, False
            cursor = next_cursor
        return result, False

    def recover_windows_drive_path(self, key, source_id, damaged_path):
        drive = damaged_path[0].upper() + ":\\"
        suffix = damaged_path[2:].casefold()
        if not suffix:
            root, complete = self._complete_path_inventory(key, source_id, drive)
            if complete and root["state"] == "listed":
                return drive
            return None

        root, complete = self._complete_path_inventory(key, source_id, drive)
        if not complete or root["state"] != "listed":
            return None
        pending = []
        for entry in root["entries"]:
            if (isinstance(entry, dict) and entry.get("path_type") == "directory"
                    and entry.get("selectable") is True and entry.get("protected") is not True
                    and isinstance(entry.get("path"), str) and isinstance(entry.get("name"), str)
                    and entry["name"]):
                flattened = entry["name"].casefold()
                if suffix.startswith(flattened):
                    pending.append((entry["path"], flattened, 1))

        candidates = set()
        inspected = 1
        while pending:
            path, flattened, depth = pending.pop()
            if flattened == suffix:
                candidates.add(path)
                if len(candidates) > 1:
                    return None
                continue
            if depth >= 16:
                return None
            inspected += 1
            if inspected > WINDOWS_PATH_SEARCH_MAX_DIRECTORIES:
                return None
            listing, complete = self._complete_path_inventory(key, source_id, path)
            if not complete or listing["state"] != "listed":
                return None
            for entry in listing["entries"]:
                if (not isinstance(entry, dict) or entry.get("path_type") != "directory"
                        or entry.get("selectable") is not True or entry.get("protected") is True
                        or not isinstance(entry.get("path"), str) or not isinstance(entry.get("name"), str)
                        or not entry["name"]):
                    continue
                child_flattened = flattened + entry["name"].casefold()
                if suffix.startswith(child_flattened):
                    pending.append((entry["path"], child_flattened, depth + 1))
        if len(candidates) != 1:
            return None
        return candidates.pop()

    def directory_inventory_with_path_recovery(self, key, queries):
        damaged = [query for query in queries if WINDOWS_DRIVE_RELATIVE.match(query["path"])]
        if not damaged:
            return self.directory_inventory(key, queries)
        if (len(queries) != 1 or len(damaged) != 1 or queries[0].get("cursor")
                or not 0 < queries[0]["source_id"] < 2**63):
            raise Failure(SHELL_DAMAGED_WINDOWS_PATH)
        query = queries[0]
        resolved = self.recover_windows_drive_path(key, query["source_id"], query["path"])
        if resolved is None:
            raise Failure(SHELL_DAMAGED_WINDOWS_PATH)
        confirmed = self.directory_inventory(key, [{**query, "path": resolved}])
        results = confirmed.get("results")
        root = None
        if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict):
            root = results[0].get("root")
        if (not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict)
                or results[0].get("state") != "listed" or results[0].get("requested_path") != resolved
                or not isinstance(root, dict) or root.get("path") != resolved
                or root.get("selectable") is not True or root.get("protected") is True):
            raise Failure("The recovered Windows path could not be confirmed by the Agent. Re-enter the exact path with shell quoting.")
        confirmed["path_recovery"] = {"status": "resolved", "submitted_path": query["path"],
                                      "resolved_path": resolved,
                                      "confirmation": "agent_directory_listing"}
        return confirmed

    def configuration_directories(self, key, source_id):
        def listing(path):
            data = self.directory_inventory(key, [
                {"source_id": source_id, "path": path, "limit": 100, "cursor": ""},
            ])
            results = data.get("results")
            if not isinstance(results, list) or len(results) != 1:
                raise Failure("HFL did not return the requested directory listing.")
            result = results[0]
            if (not isinstance(result, dict) or result.get("source_id") != source_id
                    or result.get("requested_path") != path
                    or result.get("state") not in ("listed", "unavailable")
                    or (result["state"] == "listed" and not isinstance(result.get("entries"), list))):
                raise Failure("HFL did not return the requested directory listing.")
            return result

        def selectable_directory(row):
            return (isinstance(row, dict) and row.get("path_type") == "directory"
                    and row.get("selectable") is True and row.get("protected") is not True)

        result = listing("")
        if result["state"] != "listed":
            return result
        entries = result["entries"]
        root = result.get("root")
        # The console's top level can be a mount list, not a listing of /.
        # Expand the returned POSIX filesystem root, but leave Windows drives as choices.
        if any(selectable_directory(row) and row.get("path") == "/" for row in entries):
            result = listing("/")
        # A current-user POSIX Agent initially exposes a virtual Home item.
        elif not entries and not result.get("has_more") and selectable_directory(root):
            path = root.get("path")
            if isinstance(path, str) and path.startswith("/") and path == result.get("path"):
                result = listing(path)
        if result["state"] == "listed":
            result = dict(result, entries=[row for row in result["entries"]
                                          if selectable_directory(row) and row.get("path") != "/"])
        return result

    def wizard(self, key, args, stdin=None, confirmation_token=None):
        if self.standalone:
            raise Failure("Wizard preparation requires a verified HTTPS connection; reconnect without standalone mode.")
        operation = args.wizard_action
        if operation != "paths":
            validate_wizard_path_arguments(args)
        if operation == "help":
            data = self.request("wizard/help/", key)
            capability = data.get("personal_subscription")
            if (self.allow_unverified_tls and isinstance(capability, dict)
                    and capability.get("catalog_available") is True):
                data.pop("personal_subscription")
                data["personal_subscription_unavailable_reason"] = "verified_https_required"
                topics = data.get("topics")
                if isinstance(topics, list):
                    data["topics"] = [topic for topic in topics if not isinstance(topic, dict)
                                      or topic.get("topic") != "personal_subscription"]
            return data
        if operation == "repository-options":
            return self.request("wizard/repository-options/", key)
        if operation in ("s3-quick-input", "s3-quick-create"):
            return quick_s3(self, key, args)
        if operation == "policy-preset":
            return create_beginner_policy(self, key, args)
        if operation == "save-reviewed":
            return save_reviewed_configuration(self, key, args)
        if operation == "configuration-repository":
            if any(not 0 < number < 2**63 for number in (args.source_id, args.repository_id)):
                raise Failure("Select positive source and repository IDs.")
            return self.request("wizard/configuration-sources/{}/repositories/{}/".format(
                args.source_id, args.repository_id), key)
        if operation in ("linux-onboarding", "linux-ssh-install"):
            if matches(OAUTH_ACCESS, key):
                raise Failure("Use the reviewed host enrollment workflow for HFL SaaS.")
            if operation == "linux-onboarding":
                return prepare_linux_onboarding(self, key, args)
            if not matches(UUID, args.draft_id):
                raise Failure("Use the Linux onboarding draft UUID.")
            if not args.start_installation:
                raise Failure("Start Linux SSH installation only after the user explicitly selects it.")
            return install_linux_over_ssh(self, key, args.draft_id)
        if operation == "windows-install-command":
            if matches(OAUTH_ACCESS, key):
                raise Failure("SaaS host onboarding requires a reviewed checklist. Create a Windows manual host draft instead.")
            if not args.show_sensitive_command:
                raise Failure("Use --show-sensitive-command only to deliver the requested Windows command privately to its user.")
            if not matches(UUID, args.request_id):
                raise Failure("Use a UUID request ID and reuse it for the same Windows enrollment request.")
            payload = {"request_id": args.request_id, "command_format": "console_powershell"}
            if args.host_name is not None:
                payload["host_name"] = args.host_name
            result = self.request("wizard/windows-install-command/", key, payload=payload)
            if (result.get("command_format") != "console_powershell" or result.get("platform") != "windows"
                    or result.get("deployment") != {"method": "manual"}
                    or result.get("installation_executed") is not False or result.get("starts_backup") is not False
                    or result.get("state") != "enrollment_prepared" or result.get("sensitive") is not True
                    or not matches(UUID, result.get("draft_id")) or not isinstance(result.get("command"), str)
                    or not result["command"].strip()):
                raise Failure("HFL did not return a usable Windows installation command. Reuse the same request ID to inspect the outcome.")
            return result
        if operation == "restore-plan-snapshots":
            if not 0 < args.source_id < 2**63 or not 1 <= args.page < 2**31 or not 1 <= args.page_size <= 25:
                raise Failure("Select a valid source ID, positive page and page size of 1–25.")
            return self.request("wizard/restore-sources/{}/snapshots/".format(args.source_id), key,
                                {"page": args.page, "page_size": args.page_size})
        if operation in ("backup-source", "restore-source", "configuration-source"):
            if not 0 < args.source_id < 2**63:
                raise Failure("Select a positive backup source ID.")
            resource = {"restore-source": "restore-sources", "backup-source": "backup-sources",
                        "configuration-source": "configuration-sources"}[operation]
            result = self.request("wizard/{}/{}/".format(resource, args.source_id), key)
            if operation == "configuration-source" and args.browse_directories and result.get("mode") == "create":
                source = result.get("source")
                if not isinstance(source, dict) or source.get("id") != args.source_id:
                    raise Failure("HFL did not return the requested configuration source.")
                if source.get("availability") == "online" and source.get("status") == "active":
                    result = dict(result, directory_inventory=self.configuration_directories(key, args.source_id))
            return result
        if operation == "paths":
            identifiers = args.source_id
            paths = args.path if args.path is not None else [""]
            if (not 1 <= len(identifiers) * len(paths) <= 6 or not 1 <= args.limit <= 100
                    or any(not 0 < identifier < 2**63 for identifier in identifiers)):
                raise Failure("Choose at most six source/path queries and 1-100 entries per query.")
            if args.cursor and len(identifiers) * len(paths) != 1:
                raise Failure("Use a returned cursor only with its single source/path query.")
            queries = [{"source_id": identifier, "path": path, "limit": args.limit, "cursor": args.cursor}
                       for identifier in identifiers for path in paths]
            if any(SECRET.search(query["path"]) or SECRET.search(query["cursor"]) for query in queries):
                raise Failure("Do not put credentials in directory requests.")
            return self.directory_inventory_with_path_recovery(key, queries)
        if operation == "deletion-candidates":
            query = {"operation": args.operation, "offset": args.offset}
            if args.name is not None:
                if SECRET.search(args.name):
                    raise Failure("Do not put credentials in resource searches.")
                query["name"] = args.name
            return self.request("wizard/deletion-candidates/", key, query)
        if operation == "candidates":
            if args.kind == "restore_snapshot" and (args.source_id is None or args.name is not None):
                raise Failure("Select a configured restore source ID before listing one-time restore snapshots.")
            if args.kind == "restore_root":
                if args.source_id is None or args.snapshot_id is None or args.name is not None or args.start is not None or args.end is not None:
                    raise Failure("Select both a restore source ID and an exact snapshot ID to list backed-up roots.")
            elif args.snapshot_id is not None:
                raise Failure("Snapshot ID is only supported when listing one-time restore roots.")
            query = {"kind": args.kind}
            if args.name is not None:
                query["name"] = args.name
            if args.source_id is not None:
                query["source_id"] = args.source_id
            if args.snapshot_id is not None:
                query["snapshot_id"] = args.snapshot_id
            if args.source_path is not None:
                query["source_path"] = args.source_path
            if args.start is not None or args.end is not None:
                if not all(matches(REPORT_DATETIME, value) for value in (args.start, args.end)):
                    raise Failure("Supply both snapshot time bounds with explicit UTC offsets.")
                query.update(start=args.start, end=args.end)
            return self.request("wizard/candidates/", key, query)
        if operation == "create":
            if len(getattr(args, "mappings", None) or []) > 20:
                raise Failure("Review at most 20 mappings in one source recovery plan.")
            if args.kind in ("backup_paths", "backup_settings") and (len(args.add_paths or []) > 12 or len(args.remove_paths or []) > 50):
                raise Failure("Review at most 12 added and 50 removed paths in one change.")
            if not matches(UUID, args.request_id):
                raise Failure("Use a UUID request ID and reuse it for the same create request.")
            return self.request("wizard/drafts/", key, payload={
                "request_id": args.request_id, "kind": args.kind, "selection": wizard_selection(args),
            })
        if operation not in ("show", "revise", "cancel", "checklist", "submit", "export-host", "install-command", "install-host") or not matches(UUID, args.draft_id):
            raise Failure("Use a valid wizard draft UUID.")
        endpoint = "wizard/drafts/" + args.draft_id + "/"
        if operation == "export-host":
            return export_host_installer(self, key, endpoint, args.output)
        if operation == "install-command":
            if matches(OAUTH_ACCESS, key):
                raise Failure("Use wizard export-host to deliver the SaaS host installer through a private local file.")
            if not args.show_sensitive_command:
                raise Failure("Use --show-sensitive-command only to deliver the confirmed enrollment command privately to its user.")
            return self.request(endpoint + "host-install-command/", key)
        if operation == "install-host":
            if not args.confirmed_installation:
                raise Failure("Explicit approval of the exact installation target and effects is required.")
            result = install_host(self, key, endpoint, args.draft_id)
            if matches(OAUTH_ACCESS, key) and "manual_installation" in result:
                result.pop("manual_installation")
                result["next_step"] = "Use wizard export-host to deliver the installer through a private local file."
            return result
        if operation == "show":
            result = self.request(endpoint, key)
            receipt = result.get("execution", {})
            if (os.name == "posix" and receipt.get("operation") == LINUX_ONBOARDING_OPERATION
                    and receipt.get("enrollment_status") in ("registered", "expired", "revoked")):
                try:
                    discard_linux_ssh_config(args.draft_id)
                except Failure:
                    result["local_ssh_config_cleanup"] = "remove_the_private_input_file_locally"
            return result
        if operation == "checklist":
            return self.request(endpoint + "checklist/", key, timeout=120)
        if operation == "submit":
            credential_file = getattr(args, "nas_credentials_file", None)
            if credential_file and args.confirmed != "create_source_nas":
                raise Failure("A NAS credentials file is only accepted for confirmed NAS source creation.")
            repository_file = getattr(args, "repository_credentials_file", None)
            if repository_file and args.confirmed != "create_repository":
                raise Failure("A repository credentials file is only accepted for confirmed repository creation.")
            token = confirmation_token
            if token is None:
                stream = sys.stdin if stdin is None else stdin
                if stream.isatty():
                    raise Failure("Pass the checklist confirmation token through private noninteractive stdin.")
                token = stream.read(1026).strip()
            if not token or len(token) > 1024:
                raise Failure("Missing or invalid checklist confirmation token.")
            payload = {"version": args.version, "confirmation_token": token, "confirmed": args.confirmed}
            if credential_file:
                payload["nas_credentials"] = read_private_nas_credentials(credential_file)
            if repository_file:
                payload["repository_credentials"] = read_private_repository_credentials(repository_file)
            if args.confirmed == "restore_once":
                try:
                    return self.request(endpoint + "submit/", key, payload=payload, timeout=120)
                except UnconfirmedResponse:
                    return self._reconcile_restore_once(key, endpoint, args)
            if args.confirmed == "execute_deletion":
                try:
                    return self.request(endpoint + "submit/", key, payload=payload, timeout=120)
                except UnconfirmedResponse:
                    try:
                        result = self.request(endpoint, key).get("execution")
                    except Failure:
                        result = None
                    if isinstance(result, dict) and result.get("draft_id") == args.draft_id:
                        return result
                    raise Failure("Deletion outcome is unknown. Check the same draft with wizard show; no deletion was retried.") from None
            if args.confirmed in ("create_repository", "update_backup_directories", "update_backup_configuration", "create_restore_plan", "run_restore_plan",
                                  "save_backup_configuration", "create_and_run_backup"):
                result = self.request(endpoint + "submit/", key, payload=payload, timeout=120)
            else:
                result = self.request(endpoint + "submit/", key, payload=payload)
            if repository_file and result.get("state") == "repository_created":
                remove_generated_repository_credentials(repository_file)
            return result
        if operation == "cancel":
            return self.request(endpoint, key, method="DELETE")
        return self.request(endpoint, key, payload={"version": args.version, "selection": wizard_selection(args)}, method="PATCH")


    def _reconcile_restore_once(self, key, endpoint, args):
        try:
            draft = self.request(endpoint, key)
        except Failure:
            draft = {}
        receipt = draft.get("execution")
        if (draft.get("kind") == "restore" and isinstance(receipt, dict)
                and receipt.get("draft_id") == args.draft_id and receipt.get("version") == args.version
                and receipt.get("operation") == "restore_once"):
            if receipt.get("state") == "submitted" and matches(UUID, receipt.get("task_uuid")):
                return receipt
            if (receipt.get("state") == "restore_not_submitted" and receipt.get("starts_restore") is False
                    and isinstance(receipt.get("directories"), list) and isinstance(receipt.get("error"), dict)):
                return receipt
        raise Failure("Restore submission is unconfirmed. Check the same draft with wizard show before retrying. No write was retried.")


def restore_mapping(value):
    try:
        mapping = json.loads(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("Use a non-secret JSON recovery mapping.") from None
    allowed = {"mapping_id", "scope", "source_path", "target_source_id", "target_path"}
    if not isinstance(mapping, dict) or set(mapping) - allowed or SECRET.search(value):
        raise argparse.ArgumentTypeError("Use only non-secret recovery mapping fields.")
    return mapping


def wizard_selection(args):
    deletion = getattr(args, "deletion_operation", None)
    target_ids = getattr(args, "target_ids", None)
    force = getattr(args, "force", False)
    if getattr(args, "kind", None) == "deletion" or deletion or target_ids or force:
        if not deletion or not target_ids or len(target_ids) > 200 or len(target_ids) != len(set(target_ids)):
            raise Failure("Choose a deletion operation and 1-200 distinct, exact target IDs.")
        pattern = UUID if deletion == "delete_alert_policy" else re.compile(r"[1-9][0-9]{0,18}")
        if not all(matches(pattern, target_id) for target_id in target_ids):
            raise Failure("Use the exact IDs returned by the server.")
        return {"deletion_operation": deletion, "target_ids": target_ids, "force": force}
    fields = ("repository_name", "repo_type", "s3_platform", "s3_bucket", "s3_bucket_mode", "s3_endpoint", "s3_region", "s3_prefix", "s3_url_style", "use_tls", "repository_path", "clear_policy", "clear_filter", "continue_backup", "scope", "snapshot_policy", "plan_enabled", "create_missing_target_directories", "mappings", "source_id", "repository_id", "policy_id", "filter_id", "snapshot_id", "source_path", "source_paths", "target_path", "run_now", "beginner", "configuration_name", "configuration_language",
              "rule_name", "daily_time", "schedule_timezone", "retention_days", "recent_points", "ignore_patterns",
              "ignore_cache_directories", "current_filesystem_only", "large_file_bytes_max",
              "target_source_id", "plan_id", "rule_id", "is_active", "host_name", "platform", "add_paths", "remove_paths",
              "return_draft_id", "proxy_draft_id", "proxy_choice", "proxy_id", "source_name", "nas_protocol", "nas_server", "nas_path",
              "deployment_method", "remote_host", "remote_user", "remote_port")
    selection = {field: getattr(args, field) for field in fields if getattr(args, field, None) is not None}
    for field in ("use_tls", "run_now", "beginner", "ignore_cache_directories", "current_filesystem_only", "is_active", "continue_backup", "plan_enabled", "create_missing_target_directories"):
        if field in selection:
            selection[field] = selection[field] == "yes"
    return selection


def read_private_nas_credentials(filename):
    return _read_private_credentials(filename, repository=False)


def read_private_repository_credentials(filename):
    return _read_private_credentials(filename, repository=True)


def create_repository_credentials_template(repository_type, *, draft_id=None):
    if os.name == "nt":
        raise Failure("Private repository credential files on native Windows require the HFL console; no file was created.")
    if repository_type not in ("s3", "smb"):
        raise Failure("Choose s3 or smb for a private repository credentials template.")
    if draft_id is not None and not matches(UUID, draft_id):
        raise Failure("Use a valid wizard draft UUID for the private credentials template.")
    store = EnvStore()
    store._directory(create=True)
    values = (
        {"access_key_id": "", "secret_access_key": "", "session_token": ""}
        if repository_type == "s3" else
        {"smb_username": "", "smb_password": "", "smb_domain": ""}
    )
    fd, name = tempfile.mkstemp(prefix=".hfl-repository-credentials-", suffix=".json", dir=str(store.path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(values, stream, ensure_ascii=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        info = Path(name).lstat()
        store._check_file(info)
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise
    return {
        "state": "repository_credentials_template_created",
        "repository_type": repository_type,
        "path": str(Path(name).resolve()),
        "fields": list(values),
        "private": True,
        "draft_id": draft_id,
        "instructions": "Fill this file locally; never paste credential values into chat or command arguments.",
    }


def remove_generated_repository_credentials(filename):
    if not filename or os.name == "nt":
        return
    path = Path(filename)
    parent = EnvStore().path.parent
    try:
        if path.parent.resolve() != parent.resolve() or not path.name.startswith(".hfl-repository-credentials-"):
            return
        info = path.lstat()
        EnvStore()._check_file(info)
        path.unlink()
    except (OSError, Failure):
        # A failed cleanup must not turn a successful repository submission into a failure.
        return


def _read_private_input(filename, *, suffix):
    """Read a bounded private file without following symlinks or waiting on FIFOs."""
    if os.name == "nt":
        raise Failure("Private credentials-file input on native Windows requires the HFL console; no file was read.")
    path = Path(filename)
    if not path.is_absolute() or path.suffix != suffix or path.resolve() != path or not path.parent.is_dir():
        raise Failure("Choose an absolute, non-symlink private credentials JSON file.")
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise Failure("The credentials directory must belong to the current user and not be writable by others.")
    fd = None
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 8192):
            raise Failure("The credentials file must be a private, single-link 0600/0400 file of at most 8 KiB.")
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise Failure("The credentials file exceeds the private input limit.")
        return raw
    finally:
        if fd is not None:
            os.close(fd)


def _read_private_credentials(filename, *, repository):
    try:
        raw = _read_private_input(filename, suffix=".json")
        values = json.loads(raw.decode("utf-8"))
        if repository:
            allowed = {"access_key_id", "secret_access_key", "session_token", "smb_username", "smb_password", "smb_domain"}
            if (not isinstance(values, dict) or not values or set(values) - allowed
                    or not all(isinstance(value, str) and len(value) <= (4096 if key in {"secret_access_key", "session_token", "smb_password"} else 256)
                               for key, value in values.items())):
                raise Failure("Use only S3 or SMB credential fields in the private repository credentials file.")
            s3 = {"access_key_id", "secret_access_key", "session_token"}
            smb = {"smb_username", "smb_password", "smb_domain"}
            required = ("access_key_id", "secret_access_key") if set(values) <= s3 else ("smb_username", "smb_password")
            if not (set(values) <= s3 or set(values) <= smb) or any(not values.get(key, "").strip() for key in required):
                raise Failure("Fill the required S3 or SMB credentials locally before submitting; do not paste them into chat.")
            # Empty optional template fields must be omitted (session_token is
            # optional, but the API rejects an explicitly blank token).
            return {key: value for key, value in values.items() if key not in {"session_token", "smb_domain"} or value}
        if (not isinstance(values, dict) or set(values) - {"username", "password", "domain"}
                or not all(isinstance(value, str) for value in values.values())
                or not values.get("username") or not values.get("password")
                or len(values["username"]) > 256 or len(values["password"]) > 4096 or len(values.get("domain", "")) > 256):
            raise Failure("Use only username, password and optional domain in the private NAS credentials file.")
        return values
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise Failure("The private credentials file could not be safely read; no content was printed.") from None


def _wizard_endpoint(draft_id):
    if not matches(UUID, draft_id):
        raise Failure("Use a valid HFL draft UUID.")
    return "wizard/drafts/{}/".format(draft_id)


def _read_wizard_checklist(client, key, draft_id, version, operation):
    result = client.request(_wizard_endpoint(draft_id) + "checklist/", key, timeout=120)
    plan = result.get("checklist")
    token = result.get("confirmation_token")
    if (not isinstance(plan, dict) or plan.get("draft_id") != draft_id or plan.get("version") != version
            or plan.get("operation") != operation or not isinstance(token, str) or not 1 <= len(token) <= 1024):
        raise Failure("HFL did not return the exact requested checklist. Nothing was submitted.")
    return result, plan, token


def save_reviewed_configuration(client, key, args):
    if not (args.save_configuration or args.save_and_run) or not matches(re.compile(r"[0-9a-f]{64}"), args.review_binding):
        raise Failure("Save only after explicit approval of the exact backup configuration checklist.")
    endpoint = _wizard_endpoint(args.draft_id)
    run_now = args.save_and_run
    operation = "create_and_run_backup" if run_now else "save_backup_configuration"
    receipt_states = ("configuration_saved", "submitted") if run_now else ("configuration_saved",)

    def resumable():
        draft = client.request(endpoint, key)
        if draft.get("kind") != "backup" or draft.get("id") != args.draft_id or draft.get("version") != args.version:
            raise Failure("The approved backup configuration draft changed. Review a fresh checklist.")
        receipt = draft.get("execution")
        if (isinstance(receipt, dict) and receipt.get("operation") == operation
                and receipt.get("state") in receipt_states and receipt.get("draft_id") == args.draft_id):
            return receipt
        if draft.get("state") != "draft" or receipt:
            raise Failure("The draft no longer permits a new save; inspect its current state.")
        return None

    for attempt in range(2):
        receipt = resumable()
        if receipt:
            return receipt
        result, plan, token = _read_wizard_checklist(client, key, args.draft_id, args.version, operation)
        if (result.get("review_binding") != args.review_binding or plan.get("run_now") is not run_now):
            raise Failure("The reviewed configuration or linked resources changed. Review a fresh checklist.")
        try:
            return client.request(endpoint + "submit/", key, payload={
                "version": args.version, "confirmed": operation, "confirmation_token": token,
            }, timeout=120)
        except InvalidConfigurationConfirmation:
            if attempt:
                raise
    raise AssertionError("Unreachable save retry state")


def _prepare_once(client, key, request_id, kind, selection, operation, state):
    if not matches(UUID, request_id):
        raise Failure("Use one UUID request ID for this operation, including receipt checks.")
    draft = client.request("wizard/drafts/", key, payload={"request_id": request_id, "kind": kind, "selection": selection})
    draft_id = draft.get("id")
    endpoint = _wizard_endpoint(draft_id)
    if draft.get("kind") != kind or draft.get("version") != 1 or draft.get("state") not in ("draft", state):
        raise Failure("The selected operation no longer has a usable draft.")
    if draft["state"] == state:
        receipt = client.request(endpoint, key).get("execution")
        if (not isinstance(receipt, dict) or receipt.get("operation") != operation or receipt.get("state") != state
                or receipt.get("draft_id") != draft_id):
            raise Failure("HFL did not return the expected durable receipt. Nothing was resubmitted.")
        return endpoint, receipt, None, None
    _, plan, token = _read_wizard_checklist(client, key, draft_id, 1, operation)
    return endpoint, None, plan, token


def create_beginner_policy(client, key, args):
    if not args.create_policy:
        raise Failure("Use preset creation only after the user selects a displayed policy for creation.")
    help_data = client.request("wizard/help/", key)
    choices = [preset for topic in help_data.get("topics", []) for flow in topic.get("flows", [])
               if flow.get("id") == "1.4" and flow.get("create") == "confirmable"
               for preset in flow.get("beginner_configuration", {}).get("policy_presets", [])
               if preset.get("code") == args.preset and preset.get("schedule", {}).get("timezone") == args.timezone
               and preset.get("revision") == args.preset_revision]
    if len(choices) != 1:
        raise Failure("The selected policy preset or timezone is no longer offered. Refresh the policy options.")
    selection = {"policy_preset": args.preset, "schedule_timezone": args.timezone}
    endpoint, receipt, plan, token = _prepare_once(client, key, args.request_id, "backup_policy", selection,
                                                   "create_backup_policy", "rule_saved")
    if receipt:
        return receipt
    rule = plan.get("rule", {})
    if (plan.get("policy_preset") != args.preset or plan.get("starts_backup") is not False
            or plan.get("attaches_to_configurations") is not False or rule.get("is_active") is not True
            or any(rule.get(field) != choices[0][field] for field in ("schedule", "retention"))):
        raise Failure("The policy plan no longer matches the displayed preset. Nothing was created.")
    return client.request(endpoint + "submit/", key, payload={
        "version": 1, "confirmation_token": token, "confirmed": "create_backup_policy",
    }, timeout=120)


S3_QUICK_FIELDS = {
    "region": "Copy the region code shown in the provider table.",
    "access_key_id": "Object storage AK (temporary AK when using STS).",
    "secret_access_key": "Object storage SK (matching temporary SK when using STS). Keep it local.",
    "session_token": "Optional. Fill only with the session token matching your temporary AK and SK.",
}


def _quick_s3_store(client, identity, provider, request_id):
    if os.name != "posix" or not matches(UUID, request_id):
        raise Failure("Private quick S3 input requires macOS or Linux and a valid request UUID.")
    context = [client.origin, identity["organization"]["key"], identity["user"]["id"],
               identity.get("key_id") or identity.get("authorization_id"), provider, request_id]
    name = "s3-quick-" + hashlib.sha256(json.dumps(context, sort_keys=True).encode("utf-8")).hexdigest() + ".jsonc"
    return EnvStore(EnvStore().path.parent / name)


def _read_quick_s3_file(path):
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise Failure("Remove duplicate fields from the private S3 input file.")
        return values

    try:
        raw = _read_private_input(path, suffix=".jsonc").decode("utf-8-sig")
        text = "\n".join("" if line.lstrip().startswith("//") else line for line in raw.split("\n"))
        values = json.loads(text, object_pairs_hook=unique)
    except json.JSONDecodeError as exc:
        raise Failure("Fix the private S3 input syntax at line {}, column {}.".format(exc.lineno, exc.colno)) from None
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise Failure("Could not read the private S3 input file. No content was printed.") from None
    if not isinstance(values, dict) or set(values) - set(S3_QUICK_FIELDS):
        raise Failure("Use only the four fields in the private S3 input template.")
    for field in S3_QUICK_FIELDS:
        value = values.get(field, "")
        if (not isinstance(value, str) or len(value) > (128 if field == "region" else 256 if field == "access_key_id" else 4096)
                or (field != "session_token" and not value.strip())
                or (value and not value.strip()) or any(ord(ch) < 32 for ch in value)):
            raise Failure("Correct {} in the private S3 input file.".format(field))
    return values


def quick_s3(client, key, args):
    preparing = args.wizard_action == "s3-quick-input"
    if not preparing and not args.create_repository:
        raise Failure("Use quick creation only after the user explicitly submits the private S3 settings for creation.")
    provider_id = args.provider
    if provider_id == "custom" or not matches(re.compile(r"[a-z0-9][a-z0-9_-]{0,63}"), provider_id):
        raise Failure("Select a standard provider from the current HFL catalog.")
    identity = client.context(key)
    data = client.request("wizard/repository-options/", key)
    providers = [p for p in data.get("s3_providers", []) if p.get("id") == provider_id]
    if (data.get("standard_s3_input") != "private_catalog_region_and_credentials" or len(providers) != 1
            or not providers[0].get("regions")):
        raise Failure("HFL does not offer quick creation for this provider and account. Use the supported repository workflow.")
    provider = providers[0]
    regions = {r["id"]: r for r in provider["regions"] if isinstance(r.get("id"), str)}
    store = _quick_s3_store(client, identity, provider, args.request_id)
    if preparing:
        preset = args.region or ""
        if preset and preset not in regions:
            raise Failure("Use a region from the selected provider's HFL catalog.")
        store._directory(create=True)
        values = dict.fromkeys(S3_QUICK_FIELDS, "")
        values["region"] = preset
        lines = json.dumps(values, ensure_ascii=True, indent=2).split("\n")
        text = "\n".join([lines[0]] + [item for line, comment in zip(lines[1:-1], S3_QUICK_FIELDS.values())
                                        for item in ("  // " + comment, line)] + [lines[-1], ""])
        temp = store._temporary(text.encode("utf-8"))
        try:
            try:
                os.link(temp, store.path)
            except FileExistsError:
                store._check_destination()
        finally:
            os.unlink(temp)
        return {"state": "s3_quick_input_ready", "path": str(store.path), "provider": provider,
                "creates_bucket_on_submission": True, "starts_backup": False}
    store._directory(create=False)
    values = _read_quick_s3_file(store.path)
    region = values.pop("region").strip()
    catalog_region = regions.get(region)
    if catalog_region is None:
        raise Failure("Correct region in the private S3 input file using the selected provider's HFL catalog.")
    selection = {"repo_type": "s3", "s3_platform": provider_id, "s3_bucket_mode": "new", "s3_region": region}
    endpoint, receipt, plan, token = _prepare_once(client, key, args.request_id, "repository", selection,
                                                   "create_repository", "repository_created")
    if not receipt:
        repository = plan.get("repository", {})
        config = repository.get("config", {})
        if (repository.get("repo_type") != "s3" or repository.get("s3_platform") != provider_id
                or repository.get("s3_bucket_mode") != "new" or config.get("region") != region
                or config.get("external_endpoint", config.get("endpoint")) != catalog_region.get("external_endpoint")
                or config.get("use_tls") is not catalog_region.get("use_tls")
                or config.get("s3_url_style") != (catalog_region.get("s3_url_style") or "auto")
                or plan.get("creates_bucket") is not True or plan.get("overwrites_existing_data") is not False
                or plan.get("creates_backup_configuration") is not False or plan.get("starts_backup") is not False):
            raise Failure("HFL changed the catalog target or the reviewed operation. Nothing was submitted.")
        receipt = client.request(endpoint + "submit/", key, payload={
            "version": 1, "confirmed": "create_repository", "confirmation_token": token,
            "repository_credentials": {field: value for field, value in values.items() if value},
        }, timeout=120)
    if (receipt.get("state") == "repository_created" and receipt.get("provider") == provider_id
            and receipt.get("region") == region and receipt.get("starts_backup") is False):
        try:
            store._check_destination()
            store.path.unlink()
        except (OSError, Failure):
            receipt = dict(receipt, local_cleanup="remove_private_input_file_locally")
        return receipt
    raise Failure("HFL did not return a verified creation receipt. Inspect the draft; do not create another repository.")


def export_host_installer(client, key, endpoint, output):
    """Export a secret-bearing bootstrap without putting it on stdout or argv."""
    path = Path(output)
    if (not path.is_absolute() or path.name in ("", ".", "..") or path.parent.resolve() != path.parent
            or not path.parent.is_dir()):
        raise Failure("Choose a new absolute file path inside an existing non-symlink directory.")
    info = path.parent.stat()
    if os.name != "nt" and (info.st_mode & 0o022 or info.st_uid != os.getuid()):
        raise Failure("The installer directory must belong to the current user and not be writable by others.")
    if path.exists() or path.is_symlink():
        raise Failure("The installer output already exists; choose a new private file path.")
    data = client.request(endpoint + "host-installer/", key)
    if (not isinstance(data, dict) or data.get("sensitive") is not True
            or data.get("platform") not in ("linux", "macos", "windows")
            or not isinstance(data.get("script"), str) or not 0 < len(data["script"]) <= 262144):
        raise Failure("Unexpected host installer response.")
    raw = data["script"].encode("utf-8")
    # Windows uses the existing DPAPI store implementation's private ACL helper.
    if os.name == "nt":
        raise Failure("Private installer export on Windows requires the HFL console; no secret was saved.")
    fd = None
    created = False
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        created = True
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        if fd is not None:
            os.close(fd)
        if created:
            path.unlink()
        raise Failure("Could not save the host installer securely; no script was printed.") from None
    return {"exported": str(path), "platform": data["platform"], "mode": "0600",
            "executed": False, "next_step": "Review and run only on the intended host; do not paste the file contents into chat."}


def _installation_binary(name):
    # Do not run binaries from the project or a relative PATH entry.
    for directory in os.get_exec_path():
        path = Path(directory)
        if path.is_absolute() and path.resolve() != Path.cwd().resolve():
            binary = path / (name + ".exe" if os.name == "nt" else name)
            if binary.is_file() and os.access(str(binary), os.X_OK):
                return str(binary)
    return None


def local_host_environment():
    """Read only the caller's OS/session; never probe a target or read credentials."""
    platform = {"darwin": "macos", "win32": "windows", "linux": "linux"}.get(sys.platform)
    remote_session = any(os.environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"))
    wsl = bool(os.environ.get("WSL_INTEROP") or os.environ.get("WSL_DISTRO_NAME"))
    if platform == "linux":
        wsl = wsl or "microsoft" in host_platform.release().lower()
    return platform, bool(platform and not remote_session and not wsl)


def host_route(args):
    """Choose an onboarding default, not an installation or authorization."""
    local_platform, local_supported = local_host_environment()
    result = {"local_platform": local_platform, "local_execution_supported": local_supported,
              "requires_checklist_confirmation": True, "starts_installation": False,
              "starts_backup": False}
    target, platform = args.target, args.platform
    # Decide whether to prepare a new source or look up an existing one before
    # choosing a deployment method. An OS alone never requests an inventory.
    if args.beginner_remote == "existing":
        return dict(result, state="routed", target="remote", platform=platform,
                    next_step="select_existing_source")
    if args.beginner_remote == "new":
        if not platform:
            return dict(result, state="needs_platform", target="remote", required_fields=["platform"])
        return dict(result, state="routed", target="remote", platform=platform,
                    next_step="prepare_new_source")
    if target == "local":
        if not local_supported:
            return dict(result, state="unavailable", reason="unsupported_local_environment")
        if platform and platform != local_platform:
            return dict(result, state="target_platform_mismatch", required_fields=["target_or_platform"])
        platform = local_platform
    elif not platform:
        return dict(result, state="needs_platform", required_fields=["platform"])
    elif target is None:
        if local_platform is not None and platform != local_platform:
            target = "remote"
        elif not args.manual:
            return dict(result, state="needs_target", required_fields=["target"])
    method = "manual" if args.manual else "local" if target == "local" else "ssh" if platform == "linux" else "manual"
    result.update(state="routed", target=target, selection={"platform": platform, "deployment_method": method})
    if method == "ssh":
        result.update(next_step="collect_missing_connection_details_then_checklist",
                      connection_fields=["remote_host", "remote_user", "remote_port"], default_remote_port=22,
                      remote_authentication="existing_keys_only", host_key_verification="strict")
    elif method == "manual" and platform == "windows" and target == "remote":
        result.update(next_step="issue_windows_manual_command", requires_checklist_confirmation=False,
                      connection_fields=[])
    else:
        result.update(next_step="review_checklist", connection_fields=[])
    return result


def _installation_process(platform, remote=False):
    if platform != "windows":
        return ["/bin/bash", "-s"]
    binary = "powershell" if remote else _installation_binary("powershell")
    if not binary:
        return None
    # EncodedCommand contains only this fixed wrapper, never an enrollment token.
    # The sensitive bootstrap enters through stdin, not argv or the environment.
    wrapper = ("$ErrorActionPreference='Stop'; "
               "$d=Join-Path ([IO.Path]::GetTempPath()) ('hfl-'+[guid]::NewGuid().ToString()); "
               "$acl=New-Object Security.AccessControl.DirectorySecurity; "
               "$acl.SetAccessRuleProtection($true,$false); "
               "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User; $acl.SetOwner($sid); "
               "$acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))); "
               "[IO.Directory]::CreateDirectory($d,$acl)|Out-Null; $p=Join-Path $d 'install.ps1'; "
               "try {[IO.File]::WriteAllText($p,[Console]::In.ReadToEnd()); & $p; if(-not $?){exit 1}} "
               "finally {Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue}")
    return [binary, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
            base64.b64encode(wrapper.encode("utf-16-le")).decode("ascii")]


def _valid_ssh_host(host):
    if matches(re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}"), host):
        return not SECRET.search(host)
    if matches(re.compile(r"[0-9A-Fa-f.:]{2,45}"), host) and ":" in host:
        try:
            IPv6Address(host)
            return True
        except ValueError:
            pass
    return False


def _valid_ssh_user(user):
    return matches(re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}"), user) and not SECRET.search(user)


def _valid_ssh_port(port):
    return type(port) is int and 1 <= port <= 65535


def _valid_ssh_target(host, user, port):
    return _valid_ssh_host(host) and _valid_ssh_user(user) and _valid_ssh_port(port)


def _ssh_connection(deployment, *, authentication="existing_key", identity_file=None):
    host, user, port = (deployment.get("remote_host"), deployment.get("remote_user"), deployment.get("remote_port"))
    if not _valid_ssh_target(host, user, port):
        raise Failure("The approved SSH target is invalid.")
    binary = _installation_binary("ssh")
    if not binary:
        return None
    if authentication in ("password", "key_then_password"):
        # Let OpenSSH negotiate on the same verified connection. An exit status
        # cannot distinguish authentication rejection from transport/host-key errors.
        order = "publickey,password" if authentication == "key_then_password" else "password"
        options = ["BatchMode=no", "PasswordAuthentication=yes", "PreferredAuthentications=" + order,
                   "NumberOfPasswordPrompts=1"]
        if authentication == "password":
            options += ["PubkeyAuthentication=no", "IdentityAgent=none"]
    else:
        options = ["BatchMode=yes", "PasswordAuthentication=no"]
    if identity_file is not None:
        options.append("IdentitiesOnly=yes")
    options += ["KbdInteractiveAuthentication=no", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes",
                "ConnectTimeout=10", "ForwardAgent=no", "ControlMaster=no", "PermitLocalCommand=no", "UpdateHostKeys=no"]
    command = [binary, "-F", "NUL" if os.name == "nt" else "/dev/null", "-T", "-x", "-a"]
    for option in options:
        command += ["-o", option]
    if identity_file is not None:
        command += ["-i", identity_file]
    return command + ["-p", str(port), "-l", user, host]


def _installation_attempt_path(draft_id):
    return Path.home() / ".config" / "hyperfilelens" / ("installation-" + draft_id + ".attempt")


def _reserve_installation(draft_id):
    # Non-secret, exclusive marker prevents concurrent/repeated execution after
    # an ambiguous timeout. It never stores script content or capabilities.
    path = _installation_attempt_path(draft_id)
    EnvStore(path)._directory(create=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as stream:
        stream.write("Installation attempted. Inspect the HFL receipt before any retry.\n")
    return True


LINUX_ONBOARDING_OPERATION = "prepare_linux_onboarding"


LINUX_SSH_COMMENTS = {
    "host_ip": "Target Linux host IP address or hostname.",
    "username": "SSH login username.",
    "password": "SSH login password. Leave blank to use only a private key.",
    "private_key_path": "Absolute local private key file path. Leave blank to use only a password.",
    "port": "SSH port. Defaults to 22 when omitted; use a number, not a quoted string.",
}


def linux_ssh_store(draft_id):
    if os.name != "posix" or not matches(UUID, draft_id):
        raise Failure("Private Linux SSH input requires a valid draft on macOS or Linux.")
    path = Path.home() / ".config" / "hyperfilelens" / ("linux-ssh-" + draft_id + ".jsonc")
    legacy = path.with_suffix(".json")
    # Keep a pending legacy draft on its original file, never replace it with a new template.
    if os.path.lexists(legacy):
        if os.path.lexists(path):
            raise Failure("Two local SSH input files exist for this draft. Keep only the intended file. No SSH connection was made.")
        path = legacy
    return EnvStore(path)


def _write_linux_ssh_config(store, values, *, replace=False):
    text = json.dumps(values, ensure_ascii=True, indent=2)
    if store.path.suffix == ".jsonc":
        lines = text.split("\n")
        commented = [lines[0], "  // Fill in a password or private key path. If both are set, the key is tried first."]
        for line in lines[1:-1]:
            field = line.split('"', 2)[1]
            commented.extend(("  // " + LINUX_SSH_COMMENTS[field], line))
        text = "\n".join(commented + [lines[-1]])
    store._directory(create=True)
    if replace:
        store._check_destination()
    temp = store._temporary((text + "\n").encode("utf-8"))
    try:
        if replace:
            os.replace(temp, store.path)
        else:
            # Publish an atomic, owner-only template without clobbering local input on a retry.
            try:
                os.link(temp, store.path)
            except FileExistsError:
                store._check_destination()
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass


def discard_linux_ssh_config(draft_id):
    store = linux_ssh_store(draft_id)
    try:
        store._directory()
        store._check_destination()
        store.path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        raise Failure("Could not remove the private SSH input file; remove it locally.") from None


def linux_ssh_open_command(store, local_platform):
    """Return a shell-quoted local command for opening the private SSH template."""
    if local_platform == "macos":
        return "open -t " + shlex.quote(str(store.path))
    if local_platform == "linux":
        return "xdg-open " + shlex.quote(str(store.path))
    raise Failure("No supported local editor command is available for this SSH input.")


def prepare_linux_onboarding(client, key, args):
    if not args.show_sensitive_command or not matches(UUID, args.request_id):
        raise Failure("Use a request UUID and explicitly request private delivery of the manual Linux command.")
    host, user, port = args.remote_host, args.remote_user, args.remote_port
    if not _valid_ssh_target(host or "host", user or "user", port):
        raise Failure("Only valid non-secret SSH host, account and port values can be prefilled.")
    result = client.request("wizard/linux-onboarding/", key, payload={"request_id": args.request_id})
    draft_id = result.get("draft_id")
    if (not matches(UUID, draft_id) or result.get("platform") != "linux"
            or result.get("deployment") != {"method": "manual"} or result.get("sensitive") is not True
            or result.get("state") != "enrollment_prepared" or result.get("installation_executed") is not False
            or result.get("starts_backup") is not False or not isinstance(result.get("command"), str)
            or not result["command"].strip()):
        raise Failure("HFL did not return a usable Linux enrollment. Reuse the same request ID to inspect the outcome.")
    if args.manual_only:
        return dict(result, ssh={"state": "manual_only_requested"})
    local_platform, local_supported = local_host_environment()
    if local_supported and local_platform in ("macos", "linux"):
        try:
            store = linux_ssh_store(draft_id)
            legacy = store.path.suffix == ".json"
            if legacy:
                store._directory()
                store._check_file(store.path.lstat())
            else:
                _write_linux_ssh_config(store, {"host_ip": host or "", "username": user or "", "password": "",
                                               "private_key_path": "", "port": port})
            # Do not return a path that the client cannot open. Keep filled input
            # intact on retries, and verify the same private-file contract used by
            # the later reader before exposing either local access route.
            store._directory()
            store._check_file(store.path.lstat())
            open_command = linux_ssh_open_command(store, local_platform)
        except (Failure, OSError):
            return dict(result, ssh={"state": "local_config_unavailable"})
        return dict(result, ssh={"state": "ready_for_local_input", "path": str(store.path),
                                 "absolute_path": str(store.path), "open_command": open_command,
                                 "authentication_choices": ["password", "key_file", "existing_key"] if legacy
                                 else ["password", "key_file", "key_then_password"]})
    return dict(result, ssh={"state": "local_environment_unsupported"})


def _ssh_input_failure(message):
    return Failure(message + " No SSH connection was made.")


def _unique_ssh_settings(pairs):
    result = {}
    for field, value in pairs:
        if field in result:
            raise _ssh_input_failure("Remove duplicate fields from the SSH input file.")
        result[field] = value
    return result


def _read_linux_ssh_config(store):
    try:
        store._directory()
        before = store.path.lstat()
        store._check_file(before)
        with os.fdopen(os.open(store.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            opened = os.fstat(stream.fileno())
            store._check_file(opened)
            if not os.path.samestat(before, opened):
                raise OSError
            raw = stream.read(8193)
    except FileNotFoundError:
        raise _ssh_input_failure("The local SSH input file was not found. Open the file from this installation step.") from None
    except (Failure, OSError):
        raise _ssh_input_failure("The SSH input must be an owner-only (0600) regular file in the private HFL directory.") from None
    if len(raw) > 8192:
        raise _ssh_input_failure("The SSH input file is too large. Keep only the template fields and comments.")
    legacy = store.path.suffix == ".json"
    try:
        text = raw.decode("utf-8-sig")
        if not legacy:
            # Only full-line comments are supported. Never strip markers inside values.
            text = "\n".join("" if line.lstrip().startswith("//") else line for line in text.split("\n"))
        values = json.loads(text, object_pairs_hook=_unique_ssh_settings)
    except json.JSONDecodeError as error:
        raise _ssh_input_failure("Invalid JSON in the SSH input file at line {}, column {}.".format(
            error.lineno, error.colno)) from None
    except (ValueError, RecursionError):
        raise _ssh_input_failure("Use a UTF-8 SSH input file with the template fields.") from None
    host_field = "host" if legacy else "host_ip"
    fields = set(LINUX_SSH_COMMENTS)
    if legacy:
        fields.remove("host_ip")
        fields.update(("host", "authentication"))
    if not isinstance(values, dict) or values.keys() - fields:
        raise _ssh_input_failure("Use a single JSON object with only the SSH template fields.")
    if not _valid_ssh_host(values.get(host_field)):
        raise _ssh_input_failure("Enter a host IP address or hostname in {}.".format(host_field))
    if not _valid_ssh_user(values.get("username")):
        raise _ssh_input_failure("Enter a valid SSH login username in username.")
    port = values.get("port", 22)
    if not _valid_ssh_port(port):
        raise _ssh_input_failure("Use an integer from 1 to 65535 for port, or omit it to use 22.")
    password = values.get("password", "")
    try:
        valid_password = (isinstance(password, str) and len(password.encode("utf-8")) <= 4096
                          and not any(c in password for c in "\x00\r\n"))
    except UnicodeError:
        valid_password = False
    if not valid_password:
        raise _ssh_input_failure("Use a single-line string for password or leave it blank.")
    identity = values.get("private_key_path", "")
    if not isinstance(identity, str):
        raise _ssh_input_failure("Use a string for private_key_path or leave it blank.")
    identity_file = None
    if identity:
        try:
            path = Path(identity).expanduser() if legacy else Path(identity)
            if path.is_absolute() and not any(c in identity for c in "\x00\r\n%$") and path.is_file():
                identity_file = str(path)
        except (OSError, ValueError, RuntimeError):
            pass
        if identity_file is None:
            raise _ssh_input_failure("Set private_key_path to the absolute path of an existing local key file.")
    if legacy:
        auth = values.get("authentication")
        if (auth not in ("existing_key", "key_file", "password") or bool(password) != (auth == "password")
                or bool(identity_file) != (auth == "key_file")):
            raise _ssh_input_failure("Match password and private_key_path to authentication in the legacy SSH input.")
    elif identity_file and password:
        auth = "key_then_password"
    elif identity_file or password:
        auth = "key_file" if identity_file else "password"
    else:
        raise _ssh_input_failure("Fill in password or private_key_path; at least one is required.")
    target = {"remote_host": values[host_field], "remote_user": values["username"], "remote_port": port}
    return values, target, auth, identity_file


@contextmanager
def _ssh_environment(password, target):
    env = {key: value for key, value in os.environ.items() if key not in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE")}
    if not password:
        yield env
        return
    # OpenSSH deliberately reads authentication out of band. Only a private socket path,
    # never the password, reaches argv/environment. The socket and helper are owner-only.
    with tempfile.TemporaryDirectory(prefix="hfl-ssh-", dir="/tmp") as folder, socket.socket(socket.AF_UNIX) as listener:
        sockname = str(Path(folder) / "p")
        listener.bind(sockname)
        listener.listen(1)
        listener.settimeout(0.2)
        helper = Path(folder) / "askpass"
        code = ("import socket, sys; s=socket.socket(socket.AF_UNIX); s.settimeout(3); "
                "s.connect(sys.argv[1]); sys.stdout.buffer.write(s.makefile('rb').read(4097))")
        helper_cmd = " ".join(shlex.quote(arg) for arg in (sys.executable, "-I", "-S", "-c", code, sockname))
        # A login password is not an identity-file passphrase or a host-key answer.
        prompt = "{}@{}'s password: ".format(target["remote_user"], target["remote_host"].lower())
        helper.write_text("#!/bin/sh\n[ \"$#\" = 1 ] && [ \"$1\" = " + shlex.quote(prompt) + " ] || exit 1\n"
                          "exec " + helper_cmd + "\n")
        helper.chmod(0o700)
        stopped = threading.Event()

        def serve():
            while not stopped.is_set():
                try:
                    connection, _ = listener.accept()
                except socket.timeout:
                    continue
                with connection:
                    try:
                        connection.settimeout(1)
                        connection.sendall(password.encode("utf-8") + b"\n")
                    except OSError:
                        pass
                return  # One answer per SSH process, never a password loop.

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield dict(env, LC_ALL="C", SSH_ASKPASS=str(helper), SSH_ASKPASS_REQUIRE="force")
        finally:
            stopped.set()
            thread.join()


def _ssh_readiness(stream, ready, mismatch, timeout=20):
    """Read one bounded, framed readiness message without waiting for EOF."""
    deadline = time.monotonic() + timeout
    prefix = b""
    while len(prefix) < len(ready):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            raise subprocess.TimeoutExpired("SSH readiness", timeout)
        chunk = os.read(stream.fileno(), len(ready) - len(prefix))
        if not chunk:
            return "ssh_authentication_host_key_or_connection_failed"
        prefix += chunk
        if not (ready.startswith(prefix) or mismatch.startswith(prefix)):
            return "ssh_authentication_host_key_or_connection_failed"
    if prefix == ready:
        return None
    return "remote_platform_mismatch"


def install_linux_over_ssh(client, key, draft_id):
    platform, supported = local_host_environment()
    if not supported or platform not in ("macos", "linux"):
        raise Failure("Linux SSH onboarding must run from the local macOS or Linux client.")
    endpoint = "wizard/drafts/" + draft_id + "/"
    current = client.request(endpoint, key)
    receipt = current.get("execution", {})
    if (current.get("kind") != "host" or receipt.get("operation") != LINUX_ONBOARDING_OPERATION
            or receipt.get("platform") != "linux" or receipt.get("deployment") != {"method": "manual"}):
        raise Failure("Use the draft from this Linux onboarding screen.")
    status = receipt.get("enrollment_status")
    if status != "awaiting_installation":
        discard_linux_ssh_config(draft_id)
        return {"state": status if status in ("registered", "revoked", "expired") else "enrollment_unavailable",
                "installation_executed": False, "execution": receipt}
    try:
        expires_at = receipt["expires_at"]
        # HFL emits offset-aware ISO timestamps. strptime works in the supported Python 3.6 runtime.
        if not matches(REPORT_DATETIME, expires_at):
            raise ValueError
        normalized = expires_at[:-1] + "+0000" if expires_at.endswith("Z") else expires_at[:-3] + expires_at[-2:]
        fmt = "%Y-%m-%dT%H:%M:%S.%f%z" if "." in normalized else "%Y-%m-%dT%H:%M:%S%z"
        if datetime.strptime(normalized, fmt) <= datetime.now(timezone.utc):
            discard_linux_ssh_config(draft_id)
            return {"state": "expired", "installation_executed": False}
    except (KeyError, TypeError, ValueError):
        raise Failure("HFL did not return a valid Linux enrollment expiry.") from None
    # An outstanding attempt may already have delivered the installer. Do not even authenticate again.
    if _installation_attempt_path(draft_id).exists():
        discard_linux_ssh_config(draft_id)
        return {"state": "installation_outcome_unknown", "installation_executed": False}
    store = linux_ssh_store(draft_id)
    values, target, auth, identity_file = _read_linux_ssh_config(store)
    command = _ssh_connection(target, authentication=auth, identity_file=identity_file)

    def not_started(reason):
        return {"state": "ssh_installation_not_started", "reason": reason, "installation_executed": False}

    if not command:
        return not_started("ssh_client_unavailable")
    password = values.get("password", "")
    if password:
        try:
            # Keep the validated settings but clear temporary password input before network activity.
            _write_linux_ssh_config(store, dict(values, password=""), replace=True)
        except (Failure, OSError):
            raise _ssh_input_failure("Could not clear the private SSH password input.") from None

    # One authenticated connection for the Linux check and subsequent private stdin.
    # No second password attempt or installer payload before the readiness check.
    marker = "hfl-" + secrets.token_hex(16)
    ready, mismatch = (marker + suffix + "\n" for suffix in ("-1", "-0"))
    wrapper = ("if [ \"$(uname -s)\" = Linux ]; then printf '%s\\n' {}; "
               "exec /bin/bash -s >/dev/null 2>&1; fi; printf '%s\\n' {}; exit 1").format(
                   shlex.quote(ready.rstrip("\n")), shlex.quote(mismatch.rstrip("\n")))
    with _ssh_environment(password, target) as env:
        try:
            process = subprocess.Popen(command + [wrapper], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env)
        except OSError:
            return not_started("ssh_connection_unavailable")
        with process:
            try:
                try:
                    reason = _ssh_readiness(process.stdout, ready.encode("ascii"), mismatch.encode("ascii"))
                except (OSError, subprocess.TimeoutExpired):
                    return not_started("ssh_connection_unavailable")
                if reason:
                    return not_started(reason)
                installer = client.request(endpoint + "host-installer/", key)
                script = installer.get("script")
                if (installer.get("platform") != "linux" or installer.get("sensitive") is not True
                        or not isinstance(script, str) or not 0 < len(script) <= 262144):
                    raise Failure("Unexpected Linux installer response; no installation was started.")
                if not _reserve_installation(draft_id):
                    discard_linux_ssh_config(draft_id)
                    return {"state": "installation_outcome_unknown", "installation_executed": False}
                discard_linux_ssh_config(draft_id)
                try:
                    process.communicate(input=script.encode("utf-8"), timeout=600)
                    finished = process.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    finished = False
            finally:
                if process.poll() is None:
                    process.kill()
    try:
        receipt = client.request(endpoint, key).get("execution", {})
    except Failure:
        return {"state": "installation_outcome_unknown", "installation_executed": None}
    registered = receipt.get("enrollment_status") == "registered"
    return {"state": ("registered" if registered else "installation_finished_registration_unverified" if finished
                      else "installation_outcome_unknown"),
            "installation_executed": True if finished else None, "execution": receipt}


def install_host(client, key, endpoint, draft_id):
    """One explicitly approved installation. Never guess targets or retry a write."""
    current = client.request(endpoint, key)
    execution = current.get("execution", {})
    if current.get("kind") != "host" or execution.get("state") != "enrollment_prepared":
        raise Failure("Confirm a Source Agent installation checklist first.")
    if execution.get("operation") == "issue_windows_manual_command":
        raise Failure("This Windows enrollment is for manual execution only; it does not authorize automated installation.")
    if execution.get("enrollment_status") == "registered":
        return {"state": "registered", "installation_executed": False, "execution": execution}
    if execution.get("enrollment_status") != "awaiting_installation":
        raise Failure("This enrollment is not awaiting installation; inspect its receipt.")
    data = client.request(endpoint + "host-install-command/", key)
    platform, deployment = data.get("platform"), data.get("deployment", {})
    if platform not in ("linux", "macos", "windows") or deployment != execution.get("deployment"):
        raise Failure("The installation target changed; review a new checklist.")
    method = deployment.get("method")
    # All failure results are fixed diagnostics, never captured script output.
    def manual(reason, attempted=False):
        return {"state": "manual_installation_required", "reason": reason,
                "installation_executed": attempted, "manual_installation": data,
                "next_step": "Check wizard show before running the command on the intended host; do not automatically retry an installation."}
    if method == "manual":
        return manual("manual_selected")
    if method not in ("local", "ssh"):
        raise Failure("The checklist does not authorize an executable deployment method.")
    command = _installation_process(platform) if method == "local" else None
    if method == "local":
        local_platform, local_supported = local_host_environment()
        if local_platform != platform or not local_supported:
            return manual("local_target_platform_or_environment_mismatch")
        if not command:
            return manual("local_interpreter_unavailable")
    else:
        connection = _ssh_connection(deployment)
        if not connection:
            return manual("ssh_client_unavailable")
        probe = ('powershell -NoProfile -NonInteractive -Command "[Console]::Write(\'Win32NT\')"'
                 if platform == "windows" else "uname -s")
        try:
            check = subprocess.run(connection + [probe], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return manual("ssh_connection_unavailable")
        expected = {"windows": b"Win32NT", "linux": b"Linux", "macos": b"Darwin"}[platform]
        if check.returncode != 0:
            return manual("ssh_authentication_host_key_or_connection_failed")
        if check.stdout.strip() != expected:
            return manual("remote_platform_mismatch")
        if platform == "windows":
            # A Windows target does not require PowerShell on the caller's Mac.
            command = connection + [" ".join(_installation_process(platform, remote=True))]
        else:
            command = connection + ["/bin/bash -s"]
    installer = client.request(endpoint + "host-installer/", key)
    if (installer.get("platform") != platform or installer.get("sensitive") is not True
            or not isinstance(installer.get("script"), str) or not 0 < len(installer["script"]) <= 262144):
        raise Failure("Unexpected host installer response; no installation was executed.")
    if not _reserve_installation(draft_id):
        return {"state": "installation_outcome_unknown", "installation_executed": False,
                "next_step": "An installation was already attempted. Inspect wizard show; do not repeat the installer."}
    try:
        process = subprocess.run(command, input=installer["script"].encode("utf-8"),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        # The installer may have completed remotely even when this caller timed out.
        result = client.request(endpoint, key)
        receipt = result.get("execution", {})
        if receipt.get("enrollment_status") == "registered":
            return {"state": "registered", "installation_executed": True, "execution": receipt}
        return manual("installation_failed_or_timed_out", attempted=True)
    # Always inspect the durable receipt after execution; an exit code is not registration.
    result = client.request(endpoint, key)
    receipt = result.get("execution", {})
    if receipt.get("enrollment_status") == "registered":
        return {"state": "registered", "installation_executed": True, "execution": receipt}
    if process.returncode != 0:
        return manual("installer_exit_failure", attempted=True)
    return {"state": "installation_finished_registration_unverified", "installation_executed": True,
            "execution": receipt, "next_step": "Use wizard show to verify registration and recorded availability; do not reinstall."}


class WindowsBlob(C.Structure):
    _fields_ = [("size", C.c_uint32), ("data", C.c_void_p)]


def windows_protect(value, decrypt=False):
    """Protect a file value with current-user DPAPI, without prompting."""
    try:
        kernel = C.WinDLL("kernel32", use_last_error=True)
        kernel.GetSystemDirectoryW.argtypes = (C.c_wchar_p, C.c_uint32)
        kernel.GetSystemDirectoryW.restype = C.c_uint32
        directory = C.create_unicode_buffer(32768)
        if not 0 < kernel.GetSystemDirectoryW(directory, len(directory)) < len(directory):
            raise OSError
        library = C.WinDLL(os.path.join(directory.value, "crypt32.dll"), use_last_error=True)
        operation = library.CryptUnprotectData if decrypt else library.CryptProtectData
        operation.argtypes = (
            C.POINTER(WindowsBlob), C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p,
            C.c_uint32, C.POINTER(WindowsBlob),
        )
        operation.restype = C.c_int
        no_ui = 0x1  # CRYPTPROTECT_UI_FORBIDDEN; do not use machine-wide protection.
        kernel.LocalFree.argtypes = (C.c_void_p,)
        kernel.LocalFree.restype = C.c_void_p
        buffer = C.create_string_buffer(value)
        source = WindowsBlob(len(value), C.addressof(buffer))
        output = WindowsBlob()
        try:
            if not operation(C.byref(source), None, None, None, None, no_ui, C.byref(output)):
                raise OSError
            if not output.data or not 0 < output.size <= 8192:
                raise OSError
            return C.string_at(output.data, output.size)
        finally:
            C.memset(C.addressof(buffer), 0, len(buffer))
            if output.data:
                C.memset(output.data, 0, output.size)
                kernel.LocalFree(output.data)
    except (OSError, AttributeError):
        raise Failure("Could not protect or read this Windows user's HFL connection file. Reconnect in the same local user session.") from None


class EnvStore:
    """Read a fixed set of connection fields; never source the file in a shell."""

    LIMIT = 8192

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path.home() / ".config" / "hyperfilelens" / ".env"
        self.windows = sys.platform == "win32"

    @staticmethod
    def _is_link(info):
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)

    def _directory(self, create=False):
        directory = self.path.parent
        for path in (directory.parent, directory):
            if create:
                try:
                    path.mkdir(mode=0o700)
                except FileExistsError:
                    pass
            info = path.lstat()
            if self._is_link(info) or not stat.S_ISDIR(info.st_mode):
                raise Failure("The HFL connection directory must not be a link.")
            if not self.windows:
                unsafe = 0o077 if path == directory else 0o022
                if info.st_uid != os.getuid() or info.st_mode & unsafe:
                    raise Failure("The HFL connection directory must be owned by you and private (0700).")

    def _check_file(self, info):
        if self._is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Failure("The HFL .env must be a regular file, not a link.")
        if not self.windows and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise Failure("The HFL .env must be owned by you with private permissions (0600).")

    def _check_destination(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        self._check_file(info)

    def _encode(self, connection):
        origin, _, _, _ = address(connection.get("origin"), connection.get("standalone"))
        key = connection.get("key")
        standalone = connection.get("standalone")
        allow_unverified_tls = connection.get("allow_unverified_tls", False)
        if (not matches(KEY, key) or type(standalone) is not bool or type(allow_unverified_tls) is not bool
                or (standalone and allow_unverified_tls)):
            raise Failure("Invalid HFL connection configuration.")
        mode_line = "HFL_ALLOW_UNVERIFIED_TLS=1\n" if allow_unverified_tls else ""
        if self.windows:
            mode = "unverified" if allow_unverified_tls else str(int(standalone))
            payload = "{}\n{}\n{}".format(origin, mode, key).encode("ascii")
            name, value = "HFL_API_KEY_DPAPI", base64.b64encode(windows_protect(payload)).decode("ascii")
        else:
            name, value = "HFL_API_KEY", key
        return ("HFL_URL={}\nHFL_CREDENTIAL_ORIGIN={}\nHFL_STANDALONE={}\n{}{}={}\n".format(
            origin, origin, int(standalone), mode_line, name, value,
        )).encode("ascii")

    def _decode(self, raw):
        key_field = "HFL_API_KEY_DPAPI" if self.windows else "HFL_API_KEY"
        expected = {"HFL_URL", "HFL_CREDENTIAL_ORIGIN", "HFL_STANDALONE", key_field}
        fields = {}
        for line in raw.decode("ascii").splitlines():
            if not line or line.startswith("#"):
                continue
            name, separator, value = line.partition("=")
            if not separator or name not in expected | {"HFL_ALLOW_UNVERIFIED_TLS"} or name in fields:
                raise ValueError
            fields[name] = value
        exception = fields.pop("HFL_ALLOW_UNVERIFIED_TLS", "0")
        if fields.keys() != expected or fields["HFL_STANDALONE"] not in ("0", "1") or exception not in ("0", "1"):
            raise ValueError
        standalone = fields["HFL_STANDALONE"] == "1"
        allow_unverified_tls = exception == "1"
        if standalone and allow_unverified_tls:
            raise ValueError
        origin, _, _, _ = address(fields["HFL_URL"], standalone)
        if origin != fields["HFL_CREDENTIAL_ORIGIN"]:
            raise Failure("The HFL address does not match the saved credential. Reconnect to the intended instance.")
        key = fields[key_field]
        if self.windows:
            protected = base64.b64decode(key, validate=True)
            saved_origin, saved_mode, key = windows_protect(protected, decrypt=True).decode("ascii").split("\n")
            if (saved_origin, saved_mode) != (origin, "unverified" if allow_unverified_tls else fields["HFL_STANDALONE"]):
                raise Failure("The HFL address or mode does not match the saved credential. Reconnect to the intended instance.")
        if not matches(KEY, key):
            raise ValueError
        profile = {"origin": origin, "key": key, "standalone": standalone}
        if allow_unverified_tls:
            profile["allow_unverified_tls"] = True
        return profile

    def load(self):
        try:
            self._directory()
            before = self.path.lstat()
            self._check_file(before)
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(str(self.path), flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                self._check_file(opened)
                if not os.path.samestat(before, opened):
                    raise OSError
                raw = stream.read(self.LIMIT + 1)
            if len(raw) > self.LIMIT:
                raise ValueError
            return self._decode(raw)
        except FileNotFoundError:
            raise Failure("No connection in ~/.config/hyperfilelens/.env. Generate a new HFL installation prompt and reconnect; legacy credentials were not migrated.") from None
        except (OSError, ValueError):
            raise Failure("Could not read a valid HFL .env. Check its permissions or reconnect.") from None

    def _temporary(self, raw):
        fd, name = tempfile.mkstemp(prefix=".hfl-connection-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "wb") as stream:
                self._check_file(os.fstat(stream.fileno()))
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            os.unlink(name)
            raise
        return name

    def save(self, connection):
        raw = self._encode(connection)
        try:
            self._directory(create=True)
            self._check_destination()
            name = self._temporary(raw)
            try:
                os.replace(name, str(self.path))
            except BaseException:
                os.unlink(name)
                raise
        except OSError:
            raise Failure("Could not write the HFL .env. Check that the private configuration directory is writable.") from None

    def check(self):
        try:
            self._directory(create=True)
            self._check_destination()
            if self.windows:
                probe = b"non-secret HFL configuration check"
                if windows_protect(windows_protect(probe), decrypt=True) != probe:
                    raise OSError
            os.unlink(self._temporary(b"non-secret HFL configuration check\n"))
        except OSError:
            raise Failure("The private HFL configuration directory is not writable.") from None


class SaaSKeychain:
    """macOS Keychain via Security.framework. Secrets never cross argv or stdout."""

    def __init__(self, *, allow_interaction=False):
        if sys.platform != "darwin":
            raise Failure("SaaS OAuth is currently supported on the ChatGPT desktop Mac only.")
        self.service = b"com.hyperfilelens.chatgpt.oauth.v1"
        self.account = SAAS_ORIGIN.encode("ascii")
        try:
            self.security = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
            self.core = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError:
            raise Failure("The macOS Keychain is unavailable.") from None
        u32, ptr, cbytes = C.c_uint32, C.c_void_p, C.c_char_p
        self.security.SecKeychainFindGenericPassword.argtypes = [ptr, u32, cbytes, u32, cbytes, C.POINTER(u32), C.POINTER(ptr), C.POINTER(ptr)]
        self.security.SecKeychainAddGenericPassword.argtypes = [ptr, u32, cbytes, u32, cbytes, u32, cbytes, C.POINTER(ptr)]
        self.security.SecKeychainItemModifyAttributesAndData.argtypes = [ptr, ptr, u32, cbytes]
        self.security.SecKeychainItemFreeContent.argtypes = [ptr, ptr]
        self.security.SecKeychainItemDelete.argtypes = [ptr]
        self.security.SecKeychainSetUserInteractionAllowed.argtypes = [C.c_ubyte]
        if not allow_interaction and self.security.SecKeychainSetUserInteractionAllowed(0):
            raise Failure("Could not configure noninteractive macOS Keychain access.")
        self.core.CFRelease.argtypes = [ptr]
        self.core.CFRelease.restype = None

    def _names(self):
        return (None, len(self.service), self.service, len(self.account), self.account)

    def _find(self, value=False):
        size, data, item = C.c_uint32(), C.c_void_p(), C.c_void_p()
        status = self.security.SecKeychainFindGenericPassword(
            *self._names(), C.byref(size) if value else None, C.byref(data) if value else None, C.byref(item),
        )
        if status == -25300:  # errSecItemNotFound
            return None, None
        if status:
            raise Failure("Could not access the macOS Keychain. Unlock it in the local desktop session.")
        try:
            return item, C.string_at(data, size.value) if value and size.value <= 16384 else None
        finally:
            if data:
                self.security.SecKeychainItemFreeContent(None, data)

    def load(self):
        item, raw = self._find(value=True)
        if item is None:
            raise SaaSLoginRequired("HFL SaaS is not connected. Sign in to HyperFileLens to continue.")
        self.core.CFRelease(item)
        try:
            value = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            value = None
        if (not isinstance(value, dict) or not matches(OAUTH_ACCESS, value.get("access"))
                or not matches(OAUTH_REFRESH, value.get("refresh")) or type(value.get("expires_at")) is not int):
            raise SaaSLoginRequired("The saved SaaS authorization is invalid. Sign in to HyperFileLens again.")
        return value

    def save(self, value):
        raw = json.dumps(value).encode("ascii")
        item, _ = self._find()
        if item is None:
            status = self.security.SecKeychainAddGenericPassword(*self._names(), len(raw), raw, None)
        else:
            try:
                status = self.security.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
            finally:
                self.core.CFRelease(item)
        if status:
            raise Failure("Could not save the SaaS authorization in macOS Keychain.")

    def clear(self):
        item, _ = self._find()
        if item is not None:
            try:
                if self.security.SecKeychainItemDelete(item):
                    raise Failure("Could not clear the SaaS authorization from macOS Keychain.")
            finally:
                self.core.CFRelease(item)

    def check(self):
        with self.locked():
            item, _ = self._find()
            if item is not None:
                self.core.CFRelease(item)

    @contextmanager
    def locked(self):
        # Serializes refresh rotation across independent Skill/terminal processes.
        import fcntl
        helper = EnvStore()
        helper._directory(create=True)
        path = helper.path.parent / ".saas-oauth.lock"
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            helper._check_file(os.fstat(fd))
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def saas_access_locked(store, client):
    value = store.load()
    if value["expires_at"] <= int(time.time()) + 15:
        tokens = client.oauth_token(grant_type="refresh_token", refresh_token=value["refresh"])
        value.update(tokens)
        store.save(value)
    return value


def saas_access(store, client):
    with store.locked():
        return saas_access_locked(store, client)["access"]


def saas_wizard(store, client, args):
    # Hidden checklist material belongs to this Keychain connection, not the LLM.
    with store.locked():
        value = saas_access_locked(store, client)
        now = int(time.time())
        saved = value.get("checklists") or {}
        checklists = {k: v for k, v in saved.items() if v["expires_at"] > now}
        if args.wizard_action == "checklist":
            result = dict(client.wizard(value["access"], args))
            token = result.pop("confirmation_token", None)
            plan = result.get("checklist", {})
            if (plan.get("operation") == "execute_deletion" and plan.get("draft_id") == args.draft_id
                    and plan.get("display", {}).get("can_submit") is False and token is None):
                checklists.pop(args.draft_id, None)
                value["checklists"] = checklists
                store.save(value)
                return result
            if (not isinstance(token, str) or not 1 <= len(token) <= 1024 or plan.get("draft_id") != args.draft_id
                    or not isinstance(plan.get("operation"), str) or type(plan.get("version")) is not int):
                raise Failure("HFL did not return a private, reviewable checklist.")
            checklists[args.draft_id] = {"version": plan["version"], "operation": plan["operation"],
                                         "token": token, "expires_at": now + 600}
            value["checklists"] = dict(sorted(checklists.items(), key=lambda item: item[1]["expires_at"])[-10:])
            store.save(value)
            return result
        confirmation = checklists.get(args.draft_id)
        if not confirmation or confirmation["version"] != args.version or confirmation["operation"] != args.confirmed:
            raise Failure("Review the current checklist and obtain a new explicit confirmation before submitting.")
        result = client.wizard(value["access"], args, confirmation_token=confirmation["token"])
        del checklists[args.draft_id]
        value["checklists"] = checklists
        try:
            store.save(value)
        except Failure:
            # Business already executed. Preserve the server receipt, not a false failure.
            pass
        return result


def open_system_browser(url):
    if sys.platform != "darwin":
        return False
    try:
        return subprocess.run(["/usr/bin/open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def saas_status(store, client):
    try:
        return {"state": "connected", "connection": client.context(saas_access(store, client))}
    except SaaSLoginRequired:
        return {"state": "login_required", "instance": client.origin}


def payment_browser_available():
    if any(os.environ.get(name) for name in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")):
        return False
    if sys.platform == "darwin":
        return os.access("/usr/bin/osascript", os.X_OK)
    if sys.platform == "win32":
        return hasattr(os, "startfile")
    return (sys.platform.startswith("linux") and bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
            and os.access("/usr/bin/xdg-open", os.X_OK))


def open_payment_browser(url):
    try:
        if sys.platform == "win32":
            os.startfile(url)  # ShellExecute via the user's registered HTTPS handler.
            return True
        if sys.platform == "darwin":
            # Keep the hosted session out of shell and process arguments on macOS.
            source = ("ObjC.import('AppKit'); if (!$.NSWorkspace.sharedWorkspace.openURL("
                      "$.NSURL.URLWithString({}))) throw Error('Browser unavailable');".format(json.dumps(url)))
            argv, data = ["/usr/bin/osascript", "-l", "JavaScript", "-"], source.encode("utf-8")
        else:
            argv, data = ["/usr/bin/xdg-open", url], b""
        env = dict(os.environ)
        env.pop("BROWSER", None)
        return subprocess.run(argv, input=data, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def stripe_payment_destination(value):
    if isinstance(value, str) and re.fullmatch(r"[!-~]{1,8192}", value) and "\\" not in value:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme == "https" and parsed.netloc in {"billing.stripe.com", "checkout.stripe.com"}
                    and parsed.path.startswith("/") and len(parsed.path) > 1):
                return value
        except ValueError:
            pass
    raise Failure("HFL did not provide a verified Stripe payment destination. Check payment status before retrying.")


def personal_upgrade(client, key, args, *, open_browser=None):
    """Prepare same-origin payment links without returning Stripe session URLs."""
    if (not client.origin.startswith("https://") or client.allow_unverified_tls or client.standalone):
        raise Failure("Personal subscriptions require a verified HTTPS connection. Use an HFL origin that matches a trusted certificate and reconnect without HTTPS compatibility mode.")
    action = {"stripe": "open_stripe", "links": "payment_links"}.get(args.billing_action, args.billing_action)
    if args.target and not matches(re.compile(r"[a-z][a-z0-9_-]{0,31}"), args.target):
        raise Failure("Select a valid HFL plan returned by the server.")
    if action == "catalog":
        return client.request("personal-upgrade/", key, query={"view": "catalog"})
    meter = {"storage": "max_storage_bytes", "tokens": "ai_tokens"}.get(args.meter)
    if action == "status":
        if not args.target:
            raise Failure("Select the target plan to check its activation status.")
        query = {"status": args.target}
        if meter:
            query["meter"] = meter
        return client.request("personal-upgrade/", key, query=query)
    if action == "recommend":
        if not meter:
            raise Failure("Specify the quota that blocked your operation: storage or tokens.")
        return client.request("personal-upgrade/", key, query={"meter": meter})
    if not args.target or (action in ("payment_links", "open_stripe") and not args.cycle):
        raise Failure("Select the plan and billing cycle before preparing payment.")
    data = {"action": action, "target": args.target}
    if meter:
        data["meter"] = meter
    if not meter or args.catalog_version is not None:
        if not matches(re.compile(r"[0-9a-f]{64}"), args.catalog_version):
            raise Failure("Read the current catalog and pass the exact displayed offer version before continuing.")
        data["catalog_version"] = args.catalog_version
    if args.cycle:
        data["cycle"] = args.cycle
    if action == "open_stripe" and not payment_browser_available():
        raise Failure("Direct Stripe payment requires a local desktop browser. No payment session was requested.")
    response = client.request("personal-upgrade/", key, payload=data)
    if action == "payment_links":
        if response.get("status") in ("active", "processing", "activating", "activationIssue"):
            return {"status": response["status"]}
        paths = response.get("paths")
        stripe = paths.get("stripe") if isinstance(paths, dict) else None
        if (response.get("state") != "links_ready" or not isinstance(stripe, str) or not re.fullmatch(
            r"/api/v1/subscription/personal/plugin-upgrade/pay/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/#pay=[A-Za-z0-9_-]{43}",
            stripe,
        )):
            raise Failure("HFL did not provide a verified payment link. Check the selected offer and the instance's plugin payment support.")
        return {"state": "links_ready", "target": args.target, "cycle": args.cycle, "links": {
            "stripe": client.origin + stripe, "review": client.origin + "/account/subscription/plans",
        }}
    if action == "open_stripe":
        if response.get("status") in ("active", "processing", "activating", "activationIssue", "pending", "expired",
                                       "not_confirmed", "orderExpired", "cancelled", "replaced"):
            return {"status": response["status"]}
        if not (open_browser or open_payment_browser)(stripe_payment_destination(response.get("url"))):
            raise Failure("Could not open Stripe in the local browser. Check the same payment's status before retrying.")
        return {"state": "browser_opened", "target": args.target, "cycle": args.cycle}

    path = response.get("path")
    if not isinstance(path, str) or not re.fullmatch(
        r"/auth/confirm-subscription/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\?cycle=(?:monthly|yearly))?", path,
    ):
        raise Failure("HFL did not provide a valid same-instance subscription link.")
    return {"state": "review_link", "url": client.origin + path}


def saas_login(store, client, open_browser=open_system_browser, *, timeout=240):
    store.check()
    client.check_oauth_transport()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return  # The callback path contains a one-time OAuth authorization code.

        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def do_GET(self):
            try:
                target = urlsplit(self.path)
                params = parse_qs(target.query, keep_blank_values=True) if len(target.query) <= 1024 else {}
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            value = params.get("code", [""])
            correct = (self.headers.get_all("Host") == [authority] and not target.netloc and target.path == "/callback"
                       and len(params) == 2 and len(params.get("state", [])) == 1
                       and secrets.compare_digest(params["state"][0].encode(), state.encode()))
            if correct and len(value) == 1 and matches(OAUTH_CODE, value[0]):
                result["code"] = value[0]
                status = "received"
            elif correct and params.get("error") == ["access_denied"]:
                result["cancelled"] = True
                status = "cancelled"
            else:
                self.send_response(400)
                self.end_headers()
                return
            # Same HFL origin restores the browser's language preference. Never
            # propagate callback parameters or imply that token storage succeeded.
            self.send_response(303)
            self.send_header("Location", SAAS_ORIGIN + SAAS_RESULT_PATH + "?status=" + status)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        authority = "127.0.0.1:" + str(server.server_port)
        redirect = "http://" + authority + "/callback"
        query = urlencode({"client_id": SAAS_CLIENT, "response_type": "code", "scope": SAAS_SCOPE,
                           "redirect_uri": redirect, "state": state,
                           "code_challenge": challenge, "code_challenge_method": "S256"})
        if not open_browser(SAAS_ORIGIN + ROOT + "oauth/authorize/?" + query):
            raise Failure("Could not open the system browser from this session. Try the installed CLI in the local terminal.")
        print("hflctl: Waiting for HyperFileLens authorization in your system browser.", file=sys.stderr, flush=True)
        deadline = time.monotonic() + timeout
        server.timeout = 1
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if result.get("cancelled"):
        raise Failure("SaaS authorization was cancelled in the browser. The previous connection was not changed.")
    if "code" not in result:
        raise Failure("Timed out waiting for SaaS authorization. The previous connection was not changed.")
    profile = client.oauth_token(grant_type="authorization_code", code=result["code"], redirect_uri=redirect,
                                 code_verifier=verifier)
    context = client.context(profile["access"])
    with store.locked():
        store.save(profile)
    return context


def system_store():
    return EnvStore()


class Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise Failure("Invalid command or options. Run hflctl --help; never put credentials in command arguments.")


def arguments(argv):
    parser = Parser(prog="hflctl", description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", choices=("saas",) if MARKET_BUILD else ("standalone", "saas"), default="saas" if MARKET_BUILD else "standalone")
    commands = parser.add_subparsers(dest="command")
    auth = commands.add_parser("auth", allow_abbrev=False, help="Manage the independent SaaS OAuth connection.")
    auth.add_argument("action", choices=("status", "login", "logout"))
    billing = commands.add_parser("billing", allow_abbrev=False, help="Review personal quota upgrades and payment status.")
    billing.add_argument("billing_action", choices=("catalog", "recommend", "links", "review", "stripe", "status"))
    billing.add_argument("--meter", choices=("storage", "tokens"))
    billing.add_argument("--target", help="Select a plan ID returned by the connected instance.")
    billing.add_argument("--catalog-version", help="Use the version of the catalog the user reviewed.")
    billing.add_argument("--cycle", choices=("monthly", "yearly"))
    commands.add_parser("self-test", help="Check the installed CLI and Python version.")
    commands.add_parser("check-store", help="Verify the private HFL connection file location.")
    connect = commands.add_parser("connect", help="Connect using a full HFL installation prompt.", allow_abbrev=False)
    connect.add_argument("--url", required=True)
    tls_mode = connect.add_mutually_exclusive_group()
    tls_mode.add_argument("--standalone", action="store_true", help="Skip certificate verification only for local loopback.")
    tls_mode.add_argument("--allow-unverified-tls", action="store_true", help="Use the opt-in HTTPS exception for this HFL origin.")
    connect.add_argument("--enrollment-stdin", action="store_true", help="Accept the installation token from the verified installer on stdin only.")
    connect.add_argument("--key-id", help="Public HFL key ID for a one-time connection code.")
    commands.add_parser("context", allow_abbrev=False).add_argument("--json", action="store_true")
    backup = commands.add_parser("backup", allow_abbrev=False)
    tasks = backup.add_subparsers(dest="resource").add_parser("tasks", allow_abbrev=False)
    listing = tasks.add_subparsers(dest="operation").add_parser("list", allow_abbrev=False)
    listing.add_argument("--page", type=int, default=1)
    listing.add_argument("--page-size", type=int, default=20)
    listing.add_argument("--json", action="store_true")
    reports = commands.add_parser("reports", allow_abbrev=False)
    report_types = reports.add_subparsers(dest="report_type")
    for kind in REPORT_KINDS:
        report = report_types.add_parser(kind, allow_abbrev=False)
        report.add_argument("--json", action="store_true")
        if kind in ("backup-operations", "backup-failures"):
            report.add_argument("--start", required=True, help="Inclusive RFC 3339 time with offset.")
            report.add_argument("--end", required=True, help="Exclusive RFC 3339 time with offset.")
        if kind == "backup-operations":
            report.add_argument("--overdue-minutes", type=int, default=120)
        if kind == "protection-gaps":
            report.add_argument("--max-snapshot-age-hours", type=int, default=24)
    ops = commands.add_parser("operations", allow_abbrev=False).add_subparsers(dest="operations_action")
    ops.add_parser("tasks", allow_abbrev=False).add_argument("kind", choices=("backup", "restore"))
    ops.add_parser("task", allow_abbrev=False).add_argument("task_id")
    ops.add_parser("health", allow_abbrev=False).add_argument("kind", choices=("source", "repository", "alerts"))
    audit = ops.add_parser("audit", allow_abbrev=False)
    audit.add_argument("--start", required=True)
    audit.add_argument("--end", required=True)
    wizard = commands.add_parser("wizard", allow_abbrev=False)
    actions = wizard.add_subparsers(dest="wizard_action")
    actions.add_parser("help", allow_abbrev=False)
    actions.add_parser("repository-options", allow_abbrev=False)
    for action in ("s3-quick-input", "s3-quick-create"):
        quick = actions.add_parser(action, allow_abbrev=False)
        quick.add_argument("--provider", required=True)
        quick.add_argument("--request-id", required=True)
        if action == "s3-quick-input":
            quick.add_argument("--region")
        else:
            quick.add_argument("--create-repository", action="store_true")
    preset = actions.add_parser("policy-preset", allow_abbrev=False)
    preset.add_argument("--preset", required=True, choices=("B1", "B2", "B3"))
    preset.add_argument("--timezone", required=True)
    preset.add_argument("--preset-revision", required=True)
    preset.add_argument("--request-id", required=True)
    preset.add_argument("--create-policy", action="store_true")
    save = actions.add_parser("save-reviewed", allow_abbrev=False)
    save.add_argument("draft_id")
    save.add_argument("--version", type=int, required=True)
    save.add_argument("--review-binding", required=True)
    save_action = save.add_mutually_exclusive_group()
    save_action.add_argument("--save-configuration", action="store_true")
    save_action.add_argument("--save-and-run", action="store_true")
    repo_check = actions.add_parser("configuration-repository", allow_abbrev=False)
    repo_check.add_argument("source_id", type=int)
    repo_check.add_argument("repository_id", type=int)
    credentials_template = actions.add_parser("repository-credentials-template", allow_abbrev=False,
                                               help="Create a private local S3/SMB credential input template; never prints secrets.")
    credentials_template.add_argument("--repo-type", choices=("s3", "smb"), default="s3")
    credentials_template.add_argument("--draft-id")
    route = actions.add_parser("host-route", allow_abbrev=False,
                               help="Read-only source-host onboarding defaults; no connection or draft is created.")
    route.add_argument("--platform", choices=("linux", "macos", "windows"))
    route_target = route.add_mutually_exclusive_group()
    route_target.add_argument("--target", choices=("local", "remote"))
    route_target.add_argument("--beginner-remote", choices=("new", "existing"),
                              help="Choose the remote beginner branch; does not prepare or list sources itself.")
    route.add_argument("--manual", action="store_true", help="Honor an explicit request for manual installation.")
    restore_source = actions.add_parser("restore-source", allow_abbrev=False)
    restore_source.add_argument("source_id", type=int)
    plan_snapshots = actions.add_parser("restore-plan-snapshots", allow_abbrev=False,
                                        help="List compatible recovery points for an existing source recovery plan.")
    plan_snapshots.add_argument("source_id", type=int)
    plan_snapshots.add_argument("--page", type=int, default=1)
    plan_snapshots.add_argument("--page-size", type=int, default=20)
    source = actions.add_parser("backup-source", allow_abbrev=False)
    source.add_argument("source_id", type=int)
    configuration_source = actions.add_parser("configuration-source", allow_abbrev=False)
    configuration_source.add_argument("source_id", type=int)
    configuration_source.add_argument("--browse-directories", action="store_true",
                                      help="Include the first directory page for an online, unconfigured source.")
    paths = actions.add_parser("paths", allow_abbrev=False)
    paths.add_argument("--source-id", type=int, action="append", required=True)
    paths.add_argument("--path", action="append", help="Exact parent path; repeat for a bounded batch. Omit to list roots.")
    paths.add_argument("--limit", type=int, default=100)
    paths.add_argument("--cursor", default="")
    deletion_candidates = actions.add_parser("deletion-candidates", allow_abbrev=False)
    deletion_candidates.add_argument("operation", choices=DELETION_OPERATIONS)
    deletion_candidates.add_argument("--name", help="Exact visible resource name; do not supply credentials.")
    deletion_candidates.add_argument("--offset", type=int, default=0)
    candidates = actions.add_parser("candidates", allow_abbrev=False)
    candidates.add_argument("kind", choices=("source", "configured_source", "proxy", "nas", "repository", "policy", "filter", "snapshot", "restore_plan",
                                             "restore_source", "restore_snapshot", "restore_root"))
    candidates.add_argument("--name", help="Exact visible resource name; do not supply credentials.")
    candidates.add_argument("--source-id", type=int, help="Source for configuration repository candidates or source-scoped inventory.")
    candidates.add_argument("--snapshot-id", type=int)
    candidates.add_argument("--source-path")
    candidates.add_argument("--start")
    candidates.add_argument("--end")
    linux_setup = actions.add_parser("linux-onboarding", allow_abbrev=False,
                                      help="Prepare a manual command and an optional local SSH config for a new Linux source.")
    linux_setup.add_argument("--request-id", required=True)
    linux_setup.add_argument("--show-sensitive-command", action="store_true")
    linux_setup.add_argument("--manual-only", action="store_true")
    linux_setup.add_argument("--remote-host", help="Optional non-secret SSH host or IP for local prefill.")
    linux_setup.add_argument("--remote-user", help="Optional non-secret SSH account for local prefill.")
    linux_setup.add_argument("--remote-port", type=int, default=22)
    linux_ssh = actions.add_parser("linux-ssh-install", allow_abbrev=False,
                                    help="Use the private local SSH config after an explicit instruction to start installation.")
    linux_ssh.add_argument("draft_id")
    linux_ssh.add_argument("--start-installation", action="store_true")
    linux_discard = actions.add_parser("linux-ssh-discard", allow_abbrev=False,
                                        help="Remove only the private local SSH config; the enrollment is unchanged.")
    linux_discard.add_argument("draft_id")
    windows_command = actions.add_parser("windows-install-command", allow_abbrev=False,
                                         help="Issue a private command for an explicitly selected remote Windows source; never execute it.")
    windows_command.add_argument("--request-id", required=True)
    windows_command.add_argument("--host-name", help="Optional non-secret label selected by the user.")
    windows_command.add_argument("--show-sensitive-command", action="store_true")
    for operation in ("create", "show", "revise", "cancel", "checklist", "submit", "export-host", "install-command", "install-host"):
        draft = actions.add_parser(operation, allow_abbrev=False)
        if operation == "create":
            draft.add_argument("kind", choices=("repository", "backup", "backup_paths", "backup_settings", "restore", "restore_plan", "restore_plan_run", "host", "proxy_host", "source_nas", "backup_policy", "file_filter_rule", "deletion"))
            draft.add_argument("--request-id", required=True)
        else:
            draft.add_argument("draft_id")
        if operation == "install-command":
            draft.add_argument("--show-sensitive-command", action="store_true")
        if operation == "install-host":
            draft.add_argument("--confirmed-installation", action="store_true")
        if operation == "export-host":
            draft.add_argument("--output", required=True, help="New absolute path for the private host installer; never stdout.")
        if operation in ("revise", "submit"):
            draft.add_argument("--version", type=int, required=True)
        if operation == "submit":
            draft.add_argument("--confirmed", choices=("run_existing_backup", "save_backup_configuration", "create_and_run_backup",
                                                   "create_backup_policy", "create_file_filter_rule", "update_backup_policy", "update_file_filter_rule", "execute_deletion",
                                                   "restore_once", "create_restore_plan", "run_restore_plan", "prepare_host_enrollment", "prepare_proxy_enrollment", "create_source_nas", "create_repository", "update_backup_directories", "update_backup_configuration"), required=True)
            draft.add_argument("--repository-credentials-file", help="Private S3/SMB credentials JSON file; never put its contents in chat or arguments.")
            draft.add_argument("--nas-credentials-file", help="Private SMB credentials JSON file; never put its contents in chat or arguments.")
        if operation in ("create", "revise"):
            draft.add_argument("--deletion-operation", choices=DELETION_OPERATIONS)
            draft.add_argument("--target-id", dest="target_ids", action="append")
            draft.add_argument("--force", action="store_true")
            draft.add_argument("--repo-type", choices=("s3", "nas", "proxy_fs"))
            draft.add_argument("--s3-bucket-mode", choices=("new", "existing"))
            draft.add_argument("--s3-url-style", choices=("auto", "path", "virtual_hosted"))
            draft.add_argument("--use-tls", choices=("yes", "no"))
            for field in ("repository-name", "repository-path", "s3-platform", "s3-bucket", "s3-endpoint", "s3-region", "s3-prefix"):
                draft.add_argument("--" + field)
            draft.add_argument("--scope", choices=("snapshot", "paths"))
            draft.add_argument("--snapshot-policy", choices=("latest",), help=argparse.SUPPRESS)
            draft.add_argument("--plan-enabled", choices=("yes", "no"))
            draft.add_argument("--create-missing-target-directories", choices=("yes", "no"))
            draft.add_argument("--mapping", dest="mappings", action="append", type=restore_mapping,
                               help="Non-secret JSON mapping; repeat for multiple paths in ONE source plan.")
            draft.add_argument("--clear-policy", action="store_true", default=None)
            draft.add_argument("--clear-filter", action="store_true", default=None)
            draft.add_argument("--continue-backup", choices=("yes", "no"))
            draft.add_argument("--add-path", dest="add_paths", action="append")
            draft.add_argument("--remove-path", dest="remove_paths", action="append")
            draft.add_argument("--source-paths", nargs="+", action="append",
                               help="Complete directory list for a new backup configuration; pass one argument per directory (up to 100).")
            for field in ("source-id", "repository-id", "policy-id", "filter-id", "snapshot-id",
                          "retention-days", "recent-points", "large-file-bytes-max", "target-source-id", "plan-id", "rule-id", "proxy-id", "remote-port"):
                draft.add_argument("--" + field, type=int)
            draft.add_argument("--configuration-language", choices=("en", "zh-hans", "es"))
            draft.add_argument("--source-path", help="Single source path for restore drafts.")
            for field in ("target-path", "configuration-name", "rule-name", "daily-time", "schedule-timezone", "ignore-patterns", "host-name",
                          "source-name", "nas-server", "nas-path", "return-draft-id", "proxy-draft-id", "remote-host", "remote-user"):
                draft.add_argument("--" + field)
            draft.add_argument("--platform", choices=("linux", "macos", "windows"))
            draft.add_argument("--deployment-method", choices=("manual", "local", "ssh"))
            draft.add_argument("--nas-protocol", choices=("nfs", "smb"))
            draft.add_argument("--proxy-choice", choices=("existing", "new"))
            for field in ("run-now", "beginner", "ignore-cache-directories", "current-filesystem-only", "is-active"):
                draft.add_argument("--" + field, choices=("yes", "no"))
    args = parser.parse_args(argv)
    if getattr(args, "source_paths", None) is not None:
        args.source_paths = [path for group in args.source_paths for path in group]
    if (args.command == "wizard" and getattr(args, "wizard_action", None) == "create"
            and getattr(args, "kind", None) == "backup" and getattr(args, "source_path", None) is not None):
        raise Failure("Use --source-paths with one argument per directory when creating a backup configuration.")
    return args


def run(args, store_factory=system_store, client_factory=Client, stdin=None, saas_store_factory=None):
    saas = getattr(args, "profile", "standalone") == "saas"
    def default_saas_store():
        return SaaSKeychain(allow_interaction=args.command == "auth" and args.action != "status" and sys.stdin.isatty())

    saas_store_factory = saas_store_factory or default_saas_store
    if args.command == "auth":
        if not saas:
            raise Failure("Use hflctl --profile saas auth status, auth login, or auth logout.")
        store = saas_store_factory()
        if args.action == "status":
            return saas_status(store, client_factory(SAAS_ORIGIN))
        if args.action == "logout":
            with store.locked():
                store.clear()
            return {"state": "disconnected", "profile": "saas", "server_revoked": False}
        return saas_login(store, client_factory(SAAS_ORIGIN))
    if args.command == "wizard" and args.wizard_action == "host-route":
        route = host_route(args)
        if saas and route.get("next_step") == "issue_windows_manual_command":
            route["next_step"] = "review_checklist"
            route["requires_checklist_confirmation"] = True
        return route
    if args.command == "self-test":
        return {"format": FORMAT, "python": list(sys.version_info[:3])}
    if args.command == "check-store":
        store = saas_store_factory() if saas else store_factory()
        if hasattr(store, "check"):
            store.check()
        return {"ready": True}
    if args.command not in ("connect", "context", "backup", "reports", "wizard", "operations", "billing") or (
        args.command == "backup" and getattr(args, "operation", None) != "list"
    ) or (args.command == "reports" and args.report_type not in REPORT_KINDS) or (
        args.command == "wizard" and not args.wizard_action
    ) or (args.command == "operations" and not args.operations_action):
        raise Failure("Choose connect, context, backup tasks list, reports, operations, wizard, or billing. See hflctl --help.")
    if args.command == "connect":
        if saas:
            raise Failure("Use hflctl --profile saas auth login; the SaaS profile does not accept enrollment codes.")
        if not args.enrollment_stdin or not matches(UUID, args.key_id):
            raise Failure("Connect using the complete HFL installation prompt; manual API key or code entry is not supported. " + RECONNECT)
        stream = sys.stdin if stdin is None else stdin
        if stream is None or stream.isatty():
            raise Failure("The verified installer must supply the one-time code on noninteractive stdin. " + RECONNECT)
        raw = stream.read(128)
        code = raw.strip()
        if len(raw) >= 128 or not matches(CODE, code):
            raise Failure("Invalid or missing HFL installation token. " + RECONNECT)
        allow_unverified_tls = getattr(args, "allow_unverified_tls", False)
        if allow_unverified_tls and not args.enrollment_stdin:
            raise Failure("Use the HFL installation prompt for HTTPS compatibility; it must supply a one-time code on stdin.")
        tls_options = {"allow_unverified_tls": True} if allow_unverified_tls else {}
        client = client_factory(args.url, args.standalone, **tls_options)
        store = store_factory()
        if isinstance(store, EnvStore):
            store.check()
        key = client.redeem(args.key_id, code)
        identity = client.context(key)
        if identity["key_id"] != args.key_id:
            raise Failure("HFL returned a different API key identity; nothing was saved.")
        store.save({"origin": client.origin, "key": key, "standalone": args.standalone, **tls_options})
        return identity
    if args.command == "wizard" and args.wizard_action == "linux-ssh-discard":
        discard_linux_ssh_config(args.draft_id)
        return {"state": "local_ssh_config_discarded", "enrollment_changed": False}
    if args.command == "wizard" and args.wizard_action == "repository-credentials-template":
        return create_repository_credentials_template(args.repo_type, draft_id=args.draft_id)
    if saas:
        client = client_factory(SAAS_ORIGIN)
        if args.command == "wizard" and args.wizard_action in ("checklist", "submit"):
            return saas_wizard(saas_store_factory(), client, args)
        profile = {"key": saas_access(saas_store_factory(), client)}
    else:
        profile = store_factory().load()
        if not isinstance(profile, dict) or not matches(KEY, profile.get("key")) or type(profile.get("standalone")) is not bool:
            raise Failure("Invalid HFL connection in the local .env. " + RECONNECT)
        allow_unverified_tls = profile.get("allow_unverified_tls", False)
        if type(allow_unverified_tls) is not bool:
            raise Failure("Invalid saved HFL certificate mode. Reconnect from a new HFL prompt.")
        tls_options = {"allow_unverified_tls": True} if allow_unverified_tls else {}
        client = client_factory(profile.get("origin"), profile["standalone"], **tls_options)
    if args.command == "billing":
        return personal_upgrade(client, profile["key"], args)
    if args.command == "context":
        return client.context(profile["key"])
    if args.command == "operations":
        return client.operations(profile["key"], args)
    if args.command == "wizard":
        return client.wizard(profile["key"], args, stdin=stdin)
    if args.command == "reports":
        kind = args.report_type
        query = {} if kind == "protection-gaps" else {"start": args.start, "end": args.end}
        if kind == "backup-operations":
            query["overdue_minutes"] = args.overdue_minutes
        if kind == "protection-gaps":
            query["max_snapshot_age_hours"] = args.max_snapshot_age_hours
        return client.report(profile["key"], kind, query)
    return client.task_page(profile["key"], args.page, args.page_size)


def main(argv=None):
    try:
        result = run(arguments(argv))
        print(SECRET.sub("[redacted]", json.dumps(result, ensure_ascii=True)))
        return 0
    except Failure as error:
        print("hflctl: " + str(error), file=sys.stderr)
    except (OSError, ValueError, EOFError, KeyboardInterrupt, RecursionError):
        print("hflctl: Could not complete the local HFL command safely.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
