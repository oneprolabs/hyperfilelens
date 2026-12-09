"""Confirmed NAS-source creation, with reusable proxy onboarding and no secret drafts."""
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_host
from apps.iam.organization_policy import require_organization_capability
from apps.source import services as source_services
from apps.source.models import SourceResource

ACTION = "protection.source_nas.manage"


def can(request, kind="source_nas"):
    try:
        require_organization_capability(request.auth.organization_id, "proxy_hosts", request=request)
    except PermissionDenied:
        return False
    return wizard_host.can_manage(request, ACTION, "source_nas")


def _proxy(request, draft, *, lock=False):
    choice = draft.selection
    if choice.get("proxy_choice") not in ("existing", "new"):
        raise ValidationError("Choose an existing proxy host or explicitly add a new proxy host using flow 1.3.")
    if choice.get("proxy_choice") == "existing" and choice.get("proxy_draft_id"):
        raise ValidationError("An existing-proxy choice cannot include a new-proxy enrollment draft.")
    if not choice.get("proxy_id"):
        raise wizard.DraftConflict("Select the proxy host; a new proxy must finish registration before NAS creation.")
    rows = wizard.visible(request, "proxy").filter(pk=choice["proxy_id"])
    if lock:
        rows = rows.select_for_update()
    proxy = rows.first()
    if proxy is None:
        raise NotFound("The selected proxy host is unavailable.")
    if proxy.status != proxy.Status.ACTIVE or proxy.availability != proxy.Availability.ONLINE:
        raise wizard.DraftConflict("The selected proxy host must be active and online.")
    if choice["proxy_choice"] == "new":
        if not choice.get("proxy_draft_id"):
            raise wizard.DraftConflict("Resume the proxy enrollment draft from flow 1.3 before creating this NAS.")
        enrollment = wizard.get(request, choice["proxy_draft_id"])
        if enrollment.kind != "proxy_host" or enrollment.selection.get("return_draft_id") != str(draft.pk):
            raise wizard.DraftConflict("The proxy enrollment does not return to this NAS draft.")
        if not enrollment.execution_receipt:
            raise wizard.DraftConflict("The proxy enrollment has not been confirmed.")
        result = wizard_host.receipt(request, enrollment)
        if result["enrollment_status"] != "registered" or proxy.pk not in [row["id"] for row in result["proxies"]]:
            raise wizard.DraftConflict("Wait for the new proxy host to register, then explicitly select it.")
    return proxy


def plan(request, draft, *, lock=False):
    if not can(request):
        raise PermissionDenied("The connected account is not authorized to add a NAS source.")
    require_organization_capability(request.auth.organization_id, "proxy_hosts", request=request)
    choice = draft.selection
    if any(not choice.get(field) for field in ("source_name", "nas_protocol", "nas_server", "nas_path")):
        raise ValidationError("Provide the NAS name, protocol, server, and export path or share name.")
    if choice["nas_protocol"] == "nfs" and not choice["nas_path"].startswith("/"):
        raise ValidationError("Provide an absolute NFS export path.")
    if choice["nas_protocol"] == "smb" and (choice["nas_path"].startswith(("/", "\\")) or ":" in choice["nas_path"]):
        raise ValidationError("Provide the SMB share name, not a URL or a server-prefixed path.")
    if SourceResource.all_objects.filter(organization_id=request.auth.organization_id, name=choice["source_name"]).exists():
        # Do not invoke the normal create service's legacy soft-deleted-name cleanup.
        raise wizard.DraftConflict("This NAS name is already in use; choose a new name. No source will be replaced or deleted.")
    proxy = _proxy(request, draft, lock=lock)
    return {
        "operation": "create_source_nas", "draft_id": str(draft.pk), "version": draft.version,
        "organization": request.auth.organization.key,
        "instance": request.build_absolute_uri("/").rstrip("/"),
        "source_name": choice["source_name"], "nas_protocol": choice["nas_protocol"],
        "nas_server": choice["nas_server"], "nas_path": choice["nas_path"],
        "proxy_choice": choice["proxy_choice"],
        "proxy": {"id": proxy.pk, "name": proxy.name, "role": proxy.role,
                  "installation_id": proxy.installation_id, "status": proxy.status, "availability": proxy.availability},
        "proxy_draft_id": choice.get("proxy_draft_id"),
        "authentication": "private_credentials_file" if choice["nas_protocol"] == "smb" else "none",
        "creates_backup_configuration": False, "starts_backup": False,
        "connection_check": "queued_after_commit; creation does not prove NAS reachability",
    }


@sensitive_variables("credentials", "data")
def execute(request, draft, plan, *, credentials=None):
    credentials = credentials or {}
    if plan["nas_protocol"] == "smb":
        if not credentials.get("username") or not credentials.get("password"):
            raise ValidationError("Supply SMB credentials through the CLI's private credentials-file input, not a draft or conversation.")
    elif credentials:
        raise ValidationError("NFS source creation does not accept SMB credentials.")
    config = {"protocol": plan["nas_protocol"], "server": plan["nas_server"]}
    config["share" if plan["nas_protocol"] == "smb" else "export_path"] = plan["nas_path"]
    try:
        data = source_services.create_source_resource(
            organization=request.auth.organization, user=request.user, name=plan["source_name"],
            resource_type="nas", config=config, credentials=credentials, bound_node_id=plan["proxy"]["id"],
        )
    except ValueError:
        raise wizard.DraftConflict("The NAS source could not be created; review its name, binding and current resource state.") from None
    return {"state": "source_created", "source_resource_id": data.pk, "proxy_id": data.bound_node_id,
            "creates_backup_configuration": False, "starts_backup": False}


def _source(request, draft):
    if not can(request):
        raise PermissionDenied("The connected account is no longer authorized to manage NAS sources.")
    rows = wizard.visible(request, "nas").filter(pk=draft.execution_receipt.get("source_resource_id"))
    source = rows.first()
    if source is None:
        raise NotFound("The created NAS source is unavailable.")
    if not wizard.visible(request, "proxy").filter(pk=source.bound_node_id).exists():
        raise NotFound("The NAS proxy binding is unavailable.")
    return source


def check_receipt(request, draft):
    _source(request, draft)


def receipt(request, draft):
    source = _source(request, draft)
    return {**draft.execution_receipt, "source_name": source.name, "status": source.status,
            "availability": source.availability, "mount_status": source.mount_status,
            "connection_test_status": source.connection_test_status,
            "proxy_id": source.bound_node_id,
            "binding_status": "bound" if source.bound_node_id == draft.execution_receipt["proxy_id"] else "changed",
            "next_step": "NAS creation and binding are complete; verify connection status before configuring backup. No backup has started."}
