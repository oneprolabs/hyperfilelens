"""Source-Agent and proxy enrollment using HFL's existing bootstrap renderer.

The capability is absent from checklists, receipts and audit events. Only the
owning client may reveal a short-lived installation command or export a private
installer. The integration server itself never opens a remote session.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import windows_console_installation, wizard
from apps.agent_integration.services.access import drafts_ready
from apps.iam.organization_policy import require_organization_capability
from apps.iam.permissions_org import IsOrgOperator
from apps.iam.query_authorization import request_authorization
from apps.node.api.serializers.node_token import NodeTokenCreateSerializer
from apps.node.api.views.bootstrap import _template_values
from apps.node.api.views.bootstrap_templates import (
    BOOTSTRAP_LINUX, BOOTSTRAP_MACOS, BOOTSTRAP_WINDOWS, render_bootstrap_script,
)
from apps.node.models import NodeToken
from apps.node.services.internal.enrollment_installation import command_revision, installation_origin
from common.deploy.site import enrollment_tls_verify
from common.extension_spi import get_authz_provider

ACTION = "protection.source_hosts.manage"
WINDOWS_MANUAL_OPERATION = "issue_windows_manual_command"
LINUX_ONBOARDING_OPERATION = "prepare_linux_onboarding"
TEMPLATES = {"linux": BOOTSTRAP_LINUX, "macos": BOOTSTRAP_MACOS, "windows": BOOTSTRAP_WINDOWS}


def can_manage(request, action, capability=None):
    if not drafts_ready(request):
        return False
    if capability:
        try:
            require_organization_capability(request.auth.organization_id, capability, request=request)
        except PermissionDenied:
            return False
    provider = get_authz_provider()
    if provider is None:
        return IsOrgOperator().has_permission(request, None)
    context = request_authorization(request, fresh=True)
    if context is not None:
        return bool(context.has_org_action(action))
    check = getattr(provider, "has_org_action", None)
    return bool(callable(check) and check(request.user, request.auth.organization.key, action))


def can(request, kind="host"):
    if kind == "proxy_host":
        return can_manage(request, "protection.proxy_hosts.manage", "proxy_hosts")
    return can_manage(request, ACTION)


def _role(draft):
    return "proxy" if draft.kind == "proxy_host" else "agent"


def plan(request, draft, *, lock=False):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is not authorized to enroll this host role.")
    parent = None
    if draft.kind == "proxy_host" and draft.selection.get("return_draft_id"):
        parent = wizard.get(request, draft.selection["return_draft_id"])
        wizard.assert_editable(parent)
        if parent.kind != "source_nas" or parent.selection.get("proxy_choice") != "new":
            raise wizard.DraftConflict("The return draft must be a NAS source awaiting a new proxy host.")
    platform = draft.selection.get("platform")
    name = draft.selection.get("host_name")
    if platform not in TEMPLATES or (draft.kind == "proxy_host" and not name):
        raise ValidationError("Provide the target operating system; a proxy also requires a host label.")
    method = draft.selection.get("deployment_method", "manual")
    remote = {k: draft.selection[k] for k in ("remote_host", "remote_user", "remote_port") if k in draft.selection}
    if method == "ssh":
        if not remote.get("remote_host") or not remote.get("remote_user"):
            raise ValidationError("Remote installation requires an explicitly selected SSH host and account.")
        remote.setdefault("remote_port", 22)
    elif remote:
        raise ValidationError("Remote connection fields apply only to authorized SSH deployment.")
    # Check the shipped installer exists before authorizing enrollment issuance.
    from apps.node.api.views.bootstrap_templates import resolve_bootstrap_template_path
    try:
        template = resolve_bootstrap_template_path(TEMPLATES[platform])
        import hashlib
        revision = hashlib.sha256(template.read_bytes()).hexdigest()
    except FileNotFoundError:
        raise wizard.DraftConflict("The HFL host installer is not published for this platform.") from None
    result = {"operation": "prepare_proxy_enrollment" if draft.kind == "proxy_host" else "prepare_host_enrollment", "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "host_name": name, "platform": platform,
            "role": _role(draft), "installation_mode": "system" if draft.kind == "proxy_host" else "auto", "installer_revision": revision,
            "instance": request.build_absolute_uri("/").rstrip("/"), "verify_tls": enrollment_tls_verify(),
            "command_revision": command_revision(), "installation_origin": installation_origin(request),
            "execution": "export private installer; run on the intended host under the caller's identity",
            "automatic_sudo": False, "registers_immediately": False, "starts_backup": False,
            "next_step": "After installation, select the enrolled Agent and confirm a separate backup configuration."}
    if draft.kind == "host":
        result.update(host_name_source="label" if name else "reported_hostname",
                      deployment={"method": method, **remote},
                      remote_authentication="existing_keys_only" if method == "ssh" else "not_applicable",
                      host_key_verification="strict" if method == "ssh" else "not_applicable",
                      execution="copy installation command" if method == "manual" else
                                "install on the current local machine" if method == "local" else
                                "install over the explicitly authorized SSH connection",
                      execution_policy="child_process_bypass" if platform == "windows" else "unchanged")
    if draft.kind == "proxy_host":
        result.update(requires_administrator=True, starts_nas_creation=False,
                      next_step="After registration, resume the NAS draft if present; otherwise finish proxy onboarding.")
        if parent:
            result.update(return_draft_id=str(parent.pk), return_draft_version=parent.version, return_flow="1.2")
    return result


def execute(request, draft, plan):
    data = {"role": plan["role"], "note": plan["host_name"] or ""}
    if draft.kind == "proxy_host":
        require_organization_capability(request.auth.organization_id, "proxy_hosts", request=request)
        data.update(installation_mode="system", installation_mode_policy="fixed")
    else:
        data.update(installation_mode_policy="auto", target_platform=plan["platform"])
    serializer = NodeTokenCreateSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    token = serializer.save(organization=request.auth.organization, created_by=request.user)
    if plan.get("operation") == LINUX_ONBOARDING_OPERATION:
        token.expires_at = min(token.expires_at, timezone.now() + timedelta(minutes=15))
        token.save(update_fields=["expires_at"])
    return {"state": "enrollment_prepared", "enrollment_id": token.pk, "platform": plan["platform"],
            "expires_at": token.expires_at.isoformat(), "starts_backup": False,
            "installer_revision": plan["installer_revision"], "instance": plan["instance"], "deployment": plan.get("deployment", {"method": "manual"}),
            "command_revision": plan["command_revision"], "verify_tls": plan["verify_tls"],
            "installation_origin": plan["installation_origin"]}


def issue_windows_manual_command(request, *, request_id, host_name=None):
    return _issue_direct_command(request, request_id, "windows", WINDOWS_MANUAL_OPERATION, host_name)


def prepare_linux_onboarding(request, *, request_id):
    # The manual command and local SSH path share the same enrollment and receipt.
    # The cloud/server never receives an SSH host, account or credential here.
    return _issue_direct_command(request, request_id, "linux", LINUX_ONBOARDING_OPERATION)


@transaction.atomic
@sensitive_variables("result")
def _issue_direct_command(request, request_id, platform, operation, host_name=None):
    """Issue one scoped enrollment, without registering or installing a host."""
    if not can(request):
        raise PermissionDenied("The connected account is not authorized to enroll source hosts.")
    selection = {"platform": platform, "deployment_method": "manual"}
    if host_name:
        selection["host_name"] = host_name
    draft = wizard.create(request, request_id=request_id, kind="host", selection=selection)
    draft = wizard.get(request, draft.pk, lock=True)
    if draft.version != 1 or draft.kind != "host" or draft.selection != selection:
        raise wizard.DraftConflict("The host enrollment request changed.")
    if draft.execution_receipt:
        if draft.execution_receipt.get("operation") != operation:
            raise wizard.DraftConflict("The request ID belongs to another enrollment operation.")
    else:
        wizard.assert_editable(draft)
        command_plan = plan(request, draft)
        command_plan["operation"] = operation
        if operation == WINDOWS_MANUAL_OPERATION:
            command_plan["command_revision"] = windows_console_installation.command_revision()
        prepared = execute(request, draft, command_plan)
        draft.execution_receipt = {"draft_id": str(draft.pk), "version": draft.version,
                                   "operation": operation, **prepared}
        draft.save(update_fields=["execution_receipt"])
    result = install_command(request, draft)
    return {**result, "state": "enrollment_prepared", "installation_executed": False,
            "enrollment_id": draft.execution_receipt["enrollment_id"]}


def _token(request, draft):
    if not can(request, draft.kind):
        raise PermissionDenied("The connected account is no longer authorized to enroll this host role.")
    token = NodeToken.objects.filter(pk=draft.execution_receipt.get("enrollment_id"),
                organization_id=request.auth.organization_id, created_by_id=request.user.pk, role=_role(draft)).first()
    if token is None:
        raise NotFound("Host enrollment is unavailable.")
    return token


def check_receipt(request, draft):
    _token(request, draft)


def receipt(request, draft):
    token = _token(request, draft)
    data = dict(draft.execution_receipt)
    ids = token.issued_credentials.filter(is_active=True).values_list("node_id", flat=True)
    field = "proxies" if draft.kind == "proxy_host" else "sources"
    data[field] = list(wizard.visible(request, "proxy" if draft.kind == "proxy_host" else "source")
                       .filter(pk__in=ids).values("id", "name", "availability"))
    if draft.kind == "proxy_host":
        data.update(role="proxy", starts_nas_creation=False)
        if draft.selection.get("return_draft_id"):
            data.update(return_draft_id=draft.selection["return_draft_id"], return_flow="1.2")
    data["enrollment_status"] = ("registered" if data[field] else "revoked" if not token.is_active
                                else "expired" if token.expires_at <= timezone.now() else "awaiting_installation")
    return data


@sensitive_variables("token")
def _install_token(request, draft):
    token = _token(request, draft)
    if not token.is_active or token.expires_at <= timezone.now() or token.used_at:
        raise wizard.DraftConflict("This host enrollment is expired, revoked or already used; prepare a new confirmed enrollment.")
    if draft.kind == "host" and token.issued_credentials.exists():
        raise wizard.DraftConflict("This enrollment already registered a host; inspect its receipt instead of reinstalling.")
    platform = draft.execution_receipt["platform"]
    origin = request.build_absolute_uri("/").rstrip("/")
    from apps.node.api.views.bootstrap_templates import resolve_bootstrap_template_path
    import hashlib
    revision = hashlib.sha256(resolve_bootstrap_template_path(TEMPLATES[platform]).read_bytes()).hexdigest()
    if revision != draft.execution_receipt.get("installer_revision") or origin != draft.execution_receipt.get("instance"):
        raise wizard.DraftConflict("The installer or instance changed; prepare a new confirmed enrollment.")
    if ("verify_tls" in draft.execution_receipt
            and draft.execution_receipt["verify_tls"] != enrollment_tls_verify()):
        raise wizard.DraftConflict("The TLS policy changed; prepare a new confirmed enrollment.")
    if "installation_origin" in draft.execution_receipt:
        origin = installation_origin(request)
        if origin != draft.execution_receipt["installation_origin"]:
            raise wizard.DraftConflict("The public installation origin changed; prepare a new confirmed enrollment.")
    return token, platform, origin


@sensitive_variables("token", "result")
def install_command(request, draft):
    from apps.node.services.internal.enrollment_installation import installation
    token, platform, origin = _install_token(request, draft)
    direct_windows = draft.execution_receipt.get("operation") == WINDOWS_MANUAL_OPERATION
    revision = windows_console_installation.command_revision() if direct_windows else command_revision()
    if draft.execution_receipt.get("command_revision") != revision:
        raise wizard.DraftConflict("The installation command changed; request a new enrollment.")
    result = (windows_console_installation.installation(token, origin) if direct_windows else
              installation(token, platform, origin))
    result.update(draft_id=str(draft.pk), deployment=draft.execution_receipt.get("deployment", {"method": "manual"}),
                  installation_mode="system" if draft.kind == "proxy_host" else "auto")
    return result


@sensitive_variables("token", "script")
def installer(request, draft):
    token, platform, origin = _install_token(request, draft)
    script = render_bootstrap_script(TEMPLATES[platform], _template_values(
        token.transport_key, _role(draft), token.token, origin, "system" if draft.kind == "proxy_host" else "auto",
    ))
    return {"filename": TEMPLATES[platform], "script": script, "sensitive": True, "platform": platform}
