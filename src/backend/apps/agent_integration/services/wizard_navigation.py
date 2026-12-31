"""Permission-scoped navigation; operation endpoints remain authoritative."""

from types import SimpleNamespace

from apps.agent_integration.models import IntegrationOAuthGrant
from apps.agent_integration.services.oauth import WRITE_SCOPE
from apps.iam.organization_policy import resolve_organization_policy
from apps.iam.permission_catalog import resource_permission
from apps.iam.query_authorization import request_authorization
from common.extension_spi import get_authz_provider, get_quota_provider


READ = "permission_scoped_read"
CONFIRM = "confirmable"
DENIED = "permission_denied"


def availability(allowed):
    return CONFIRM if allowed else DENIED


def personal_subscription(request):
    """Optional extension navigation; do not fetch catalog or prices in help."""
    if not request.is_secure() or getattr(request, "hfl_support_readonly", False):
        return None
    describe = getattr(get_quota_provider(), "personal_subscription_navigation", None)
    if not callable(describe):
        return None
    return describe(request.auth.organization_id, allow_checkout=subscription_checkout_scope(request.auth))


def subscription_checkout_scope(credential):
    return not isinstance(credential, IntegrationOAuthGrant) or WRITE_SCOPE in credential.scopes


def resource_flows(request, *, source_add, proxy_add, repository_types, policy_create, policy_edit,
                   filter_create, filter_edit, deletions):
    """Describe shortcuts and available sub-actions without listing resources."""
    authority = request_authorization(request)
    provider = get_authz_provider()
    org = request.auth.organization
    product = resolve_organization_policy(org.pk, request=request)

    def granted(kind, permission):
        if permission is None or not product.allows_permission(permission):
            return False
        if getattr(request, "hfl_support_readonly", False):
            return permission.endswith(".view")
        if authority is not None:
            return authority.has_action(kind, permission)
        if provider is None:
            return True
        return provider.has_org_action(request.user, org.key, permission)

    def permitted(kind, action, **subtype):
        return granted(kind, resource_permission(kind, action, SimpleNamespace(**subtype)))

    def find(*kinds):
        candidates = [candidate for candidate, allowed in kinds if allowed]
        return {"availability": READ if candidates else DENIED, "candidate_kinds": candidates}

    def delete(*operations):
        available = [operation for operation, allowed in operations if allowed and operation in deletions]
        return {"availability": availability(available), "operations": available}

    def management(identifier, flow, actions, **details):
        states = {action["availability"] for action in actions.values()}
        return {"id": identifier, "flow": flow,
                "availability": READ if READ in states else availability(CONFIRM in states),
                "actions": actions, **details}

    deregister = delete(
        ("deregister_agent", permitted("node", "delete", role="agent")),
        ("deregister_nas", permitted("source_resource", "delete", resource_type="nas")),
    )
    add_repository = availability(CONFIRM in repository_types.values())
    resources = [
        management("3.1", "manage_backup_sources", {
            "find": find(("source", permitted("node", "view", role="agent")),
                         ("nas", permitted("source_resource", "view", resource_type="nas"))),
            "add": {"availability": availability(source_add), "shortcut": "1.2"},
            "deregister": deregister,
        }),
        management("3.2", "manage_backup_repositories", {
            "find": find(("repository", any(permitted("repository", "view", repo_type=kind)
                                             for kind in repository_types))),
            "add": {"availability": add_repository, "operation": "add_repository"},
            "delete": delete(("delete_repository", granted("repository", "protection.backup_data.delete")
                              and any(permitted("repository", "delete", repo_type=kind) for kind in repository_types))),
        }, repository_types=repository_types, options="repository-options", credentials_input="private_credentials_file",
            starts_backup=False),
        management("3.3", "manage_proxy_hosts", {
            "find": find(("proxy", permitted("node", "view", role="proxy"))),
            "add": {"availability": availability(proxy_add), "shortcut": "1.3"},
            "remove": delete(("remove_proxy", permitted("node", "delete", role="proxy"))),
        }),
    ]
    for identifier, flow, kind, candidate, operation, create, edit in (
        ("3.4", "manage_backup_policy", "backup_policy", "policy", "delete_backup_policy", policy_create, policy_edit),
        ("3.5", "manage_file_filter", "file_filter_rule", "filter", "delete_file_filter", filter_create, filter_edit),
    ):
        create_state = CONFIRM if create else "unavailable"
        edit_state = availability(edit)
        resources.append(management(identifier, flow, {
            "find": find((candidate, permitted(kind, "view"))),
            "create": {"availability": create_state},
            "edit": {"availability": edit_state},
            "delete": delete((operation, permitted(kind, "delete"))),
        }, create=create_state, edit=edit_state))
    shortcut = {"id": "1.5", "flow": "deregister_backup_source", **deregister}
    return shortcut, resources
