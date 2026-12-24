"""Create-only repository enrollment; credentials never enter drafts or checklists."""
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_host
from apps.iam.organization_policy import DIRECT_REPOSITORY_CAPABILITIES, require_organization_capability
from apps.iam.permission_catalog import REPOSITORY_PERMISSION_PREFIXES
from apps.iam.resource_access import record_resource_owner
from apps.storage.repositories.models import Repository
from apps.storage.repositories.serializers import RepositoryWriteSerializer
from apps.storage.selectors.interface import get_effective_storage_provider, list_effective_storage_providers

OPERATION = "create_repository"
COMMON = {"repository_name", "repo_type"}
TYPE_FIELDS = {
    "s3": {"s3_platform", "s3_bucket", "s3_bucket_mode", "s3_endpoint", "s3_region", "s3_prefix", "s3_url_style", "use_tls"},
    "nas": {"nas_protocol", "nas_server", "nas_path", "proxy_id"},
    "proxy_fs": {"proxy_id", "repository_path"},
}

def _s3_bucket_name(now):
    return f"hfl-{now:%Y%m%d%H%M%S}"


def _s3_object_prefix(now):
    month = "ABCDEFGHIJKL"[now.month - 1]
    return f"hfl{now.year % 10}{month}{now:%d%H%M%S}/"


def _s3_provider_display_name(platform):
    platform = str(platform or "").strip().lower()
    if platform == "custom":
        return "S3-Compatible Storage"
    record = get_effective_storage_provider(platform)
    config = record.get("config") if record else None
    return (config or {}).get("display_name") or platform or "S3-Compatible Storage"


def prepare_selection(request, selection, *, previous=None):
    """Generate non-secret defaults once, using the console's naming formats."""
    prepared = dict(selection)
    previous = previous or {}
    kind = prepared.get("repo_type")
    if kind == "nas" and "repository_name" not in prepared:
        host = str(prepared.get("nas_server") or "").strip()
        path = str(prepared.get("nas_path") or "").strip().replace("\\", "/")
        parts = [part for part in path.split("/") if part]
        location = f"{host}/{parts[-1]}" if parts else f"{host}/" if path else host
        if host and prepared.get("nas_protocol"):
            prepared["repository_name"] = f"{prepared['nas_protocol'].upper()}({location})"
    elif kind == "proxy_fs" and "repository_name" not in prepared and prepared.get("proxy_id"):
        if previous.get("repo_type") == kind and previous.get("proxy_id") == prepared["proxy_id"] and previous.get("repository_name"):
            prepared["repository_name"] = previous["repository_name"]
        else:
            proxy = wizard.visible(request, "proxy").filter(pk=prepared["proxy_id"]).first()
            if proxy:
                prepared["repository_name"] = f"{proxy.name}-repo-{timezone.localtime():%Y%m%d%H%M}"
    if kind != "s3":
        return prepared
    now = timezone.localtime()
    same_type = previous.get("repo_type") == "s3"
    prepared.setdefault("s3_bucket_mode", previous.get("s3_bucket_mode", "new") if same_type else "new")
    if "s3_bucket" not in prepared:
        if same_type and previous.get("s3_bucket_mode") == prepared["s3_bucket_mode"] and previous.get("s3_bucket"):
            prepared["s3_bucket"] = previous["s3_bucket"]
        elif prepared["s3_bucket_mode"] == "new":
            prepared["s3_bucket"] = _s3_bucket_name(now)
    if "s3_prefix" not in prepared:
        prepared["s3_prefix"] = previous["s3_prefix"] if same_type and "s3_prefix" in previous else _s3_object_prefix(now)
    prepared.setdefault("s3_url_style", "auto")
    if "repository_name" not in prepared and prepared.get("s3_bucket"):
        prepared["repository_name"] = f"{_s3_provider_display_name(prepared.get('s3_platform'))} ({prepared['s3_bucket']})"
    return prepared


def can(request, kind="repository"):
    return any(type_allowed(request, repo_type) for repo_type in TYPE_FIELDS)


def type_allowed(request, repo_type):
    if repo_type not in TYPE_FIELDS or getattr(request, "hfl_support_readonly", False):
        return False
    if not wizard_host.can_manage(request, REPOSITORY_PERMISSION_PREFIXES[repo_type] + ".manage",
                                  DIRECT_REPOSITORY_CAPABILITIES[repo_type]):
        return False
    if repo_type in ("nas", "proxy_fs"):
        try:
            require_organization_capability(request.auth.organization_id, "proxy_hosts", request=request)
        except PermissionDenied:
            return False
    return True


def options(request):
    if not can(request):
        raise PermissionDenied("The connected account is not authorized to add repositories.")
    types = [kind for kind in TYPE_FIELDS if type_allowed(request, kind)]
    providers = [{"id": "custom", "name": "S3-Compatible Storage", "regions": []}] if "s3" in types else []
    for provider in list_effective_storage_providers() if "s3" in types else []:
        if provider.get("enabled"):
            providers.append({"id": provider["id"], "name": provider.get("display_name") or provider.get("name", provider["id"]),
                              "regions": [{key: region[key] for key in ("id", "display_name", "region_group", "region_group_en", "external_endpoint", "internal_endpoint", "use_tls", "s3_url_style") if key in region}
                                          for region in provider.get("regions", [])]})
    return {"repository_types": types, "s3_providers": providers, "nas_protocols": ["nfs", "smb"] if "nas" in types else [],
            "local_disk_binding": "proxy", "credentials_input": "private_credentials_file",
            "standard_s3_input": "private_catalog_region_and_credentials" if "s3" in types else None}


def validate_selection(request, selection):
    if not can(request):
        raise PermissionDenied("The connected account is not authorized to add repositories.")
    kind = selection.get("repo_type")
    if kind:
        if not type_allowed(request, kind):
            raise PermissionDenied("This repository type is not available to the connected account.")
        if set(selection) - COMMON - TYPE_FIELDS[kind]:
            raise ValidationError("The selection contains fields for another repository type.")
    if selection.get("proxy_id") and not wizard.visible(request, "proxy").filter(pk=selection["proxy_id"]).exists():
        raise NotFound("The selected proxy host is unavailable.")


def _proxy(request, choice, *, lock=False):
    if not choice.get("proxy_id"):
        raise ValidationError("Explicitly select the proxy hosting this repository; local disk is on that proxy, not this computer.")
    rows = wizard.visible(request, "proxy").filter(pk=choice["proxy_id"])
    proxy = (rows.select_for_update() if lock else rows).first()
    if proxy is None:
        raise NotFound("The selected proxy host is unavailable.")
    if proxy.status != proxy.Status.ACTIVE or proxy.availability != proxy.Availability.ONLINE:
        raise wizard.DraftConflict("The selected proxy host must be active and online.")
    return proxy


def _data(choice):
    kind = choice.get("repo_type")
    if not kind or not choice.get("repository_name"):
        raise ValidationError("Select the repository type and provide its name.")
    data = {"name": choice["repository_name"], "repo_type": kind, "config": {}}
    if kind == "s3":
        for key in ("s3_platform", "s3_bucket", "s3_bucket_mode"):
            if not choice.get(key):
                raise ValidationError("Complete the S3 provider, Bucket and Bucket mode in the prepared draft.")
            data[key] = choice[key]
        data["config"] = {key: choice[field] for key, field in (
            ("endpoint", "s3_endpoint"), ("region", "s3_region"), ("prefix", "s3_prefix"),
            ("s3_url_style", "s3_url_style"), ("use_tls", "use_tls")) if field in choice}
        if choice["s3_platform"] == "custom" and (not choice.get("s3_endpoint") or "use_tls" not in choice):
            raise ValidationError("Provide the custom S3 endpoint and explicitly choose whether to use TLS.")
    elif kind == "nas":
        if any(not choice.get(key) for key in ("nas_protocol", "nas_server", "nas_path")):
            raise ValidationError("Provide the target NAS protocol, server and share/export path.")
        if choice["nas_protocol"] == "nfs" and not choice["nas_path"].startswith("/"):
            raise ValidationError("Use an absolute NFS export path.")
        data.update(nas_protocol=choice["nas_protocol"], bind_node_type="proxy", bind_node_id=choice.get("proxy_id"))
        data["config"] = {"server_address": choice["nas_server"], "share_path": choice["nas_path"]}
    else:
        if not choice.get("repository_path"):
            raise ValidationError("Provide the absolute base directory on the selected proxy.")
        # The current domain creates a managed child beneath a POSIX proxy directory.
        wizard.validate_path(choice["repository_path"])
        if not choice["repository_path"].startswith("/"):
            raise ValidationError("Local-disk repositories require a POSIX directory on the selected proxy.")
        data.update(bind_node_type="proxy", bind_node_id=choice.get("proxy_id"))
        data["config"] = {"proxy_node_base_dir": choice["repository_path"]}
    return data


def _serializer(request, data):
    return RepositoryWriteSerializer(data=data, context={"organization_id": request.auth.organization_id,
                                                        "request": request, "request_action": "create"})


def plan(request, draft, *, lock=False):
    choice = draft.selection
    validate_selection(request, choice)
    data = _data(choice)
    if lock:
        # Serialize plugin name admission across keys, in the same order as the domain quota lock.
        type(request.auth.organization).objects.select_for_update().get(pk=request.auth.organization_id)
    # Validate all normal domain parameters without collecting credentials before
    # confirmation. These placeholders are never saved or used for a connection.
    if data["repo_type"] == "s3":
        data["credential_payload"] = {"access_key_id": "private-input", "secret_access_key": "private-input"}
    elif data.get("nas_protocol") == "smb":
        data["credential_payload"] = {"smb_username": "private-input", "smb_password": "private-input"}
    proxy = _proxy(request, choice, lock=lock) if data["repo_type"] != "s3" else None
    if Repository.objects.filter(organization_id=request.auth.organization_id, name=data["name"]).exists():
        raise wizard.DraftConflict("The repository name is already in use. No repository will be replaced.")
    form = _serializer(request, data)
    form.is_valid(raise_exception=True)
    public = {key: value for key, value in form.validated_data.items() if key != "credential_payload"}
    public["config"] = {key: value for key, value in public["config"].items()
                        if key not in ("access_key_id", "smb_username", "smb_domain")}
    return {"operation": OPERATION, "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "instance": request.build_absolute_uri("/").rstrip("/"),
            "repository": public,
            "proxy": ({"id": proxy.pk, "name": proxy.name, "status": proxy.status, "availability": proxy.availability,
                       "installation_id": proxy.installation_id} if proxy else None),
            "authentication": ("s3_private_credentials" if data["repo_type"] == "s3" else
                               "smb_private_credentials" if data.get("nas_protocol") == "smb" else "none"),
            "connection_check": "S3 live credential/empty-prefix preflight after confirmation" if data["repo_type"] == "s3" else "proxy admission followed by asynchronous connection check",
            "initialization": "queued_after_confirmation; receipt does not prove readiness or reachability",
            "directory_creation": "HFL-managed child directory beneath selected base" if data["repo_type"] == "proxy_fs" else
                                  "NAS mount and repository initialization" if data["repo_type"] == "nas" else "not_applicable",
            "creates_bucket": data.get("s3_bucket_mode") == "new", "overwrites_existing_data": False,
            "creates_backup_configuration": False, "starts_backup": False}


@sensitive_variables("credentials", "data", "form")
def execute(request, draft, plan, *, credentials=None):
    credentials = credentials or {}
    auth = plan["authentication"]
    fields = ({"access_key_id", "secret_access_key", "session_token"} if auth == "s3_private_credentials" else
              {"smb_username", "smb_password", "smb_domain"} if auth == "smb_private_credentials" else set())
    required = fields - {"session_token", "smb_domain"}
    if set(credentials) - fields or any(not credentials.get(key) for key in required):
        raise ValidationError("Supply the required repository credentials using private credentials-file input only.")
    data = _data(draft.selection)
    data["credential_payload"] = credentials
    form = _serializer(request, data)
    form.is_valid(raise_exception=True)
    # Use the same create-only service, location claims, encrypted credentials,
    # quota checks and asynchronous initialization as the console. No generic API.
    row = form.save()
    record_resource_owner(organization_id=row.organization_id, resource_type="repository",
                          resource_id=row.pk, owner_id=request.user.pk)
    return {"state": "repository_created", "repository_id": row.pk, "creates_backup_configuration": False,
            "starts_backup": False, **({"uses_session_token": bool(credentials.get("session_token"))}
                                       if row.repo_type == Repository.Type.S3 else {})}


def _row(request, draft):
    if not can(request):
        raise PermissionDenied("The connected account is no longer authorized to manage repositories.")
    row = wizard.visible(request, "repository").filter(pk=draft.execution_receipt["repository_id"]).first()
    if row is None:
        raise NotFound("The created repository is unavailable.")
    if not type_allowed(request, row.repo_type):
        raise PermissionDenied("The connected account is no longer authorized for this repository type.")
    return row


def check_receipt(request, draft):
    _row(request, draft)


def receipt(request, draft):
    row = _row(request, draft)
    return {**draft.execution_receipt, "repository_name": row.name, "repo_type": row.repo_type,
            "status": row.status, "health": row.health,
            **({"provider": row.s3_platform, "bucket": row.s3_bucket, "region": row.config.get("region"),
                "prefix": row.config.get("prefix")} if row.repo_type == Repository.Type.S3 else {}),
            "next_step": "Check asynchronous initialization before using this repository. No backup has started."}
