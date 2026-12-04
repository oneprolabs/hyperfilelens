"""Tenant alert configuration boundaries, using the shared authorization SPI."""

from typing import Any

from apps.alert.constants import ResourceType
from apps.iam.query_authorization import request_authorization
from apps.iam.permission_catalog import NODE_MONITOR_PERMISSIONS
from common.extension_spi import get_authz_provider


def alert_target_action(resource_type: str, alert_type: str = "health") -> str:
    """Node metrics and health require monitoring, not business-resource View."""
    roles = {
        ResourceType.AGENT_PROXY: "agent",
        ResourceType.SYNC_PROXY: "proxy",
        ResourceType.GATEWAY: "gateway",
    }
    if alert_type in {"metric", "health", "availability"} and resource_type in roles:
        return NODE_MONITOR_PERMISSIONS[roles[resource_type]]
    return "resource.view"


def can_restore_default_rules(request: Any) -> bool:
    """Restoring organization defaults is not an own/Group-scoped operation."""
    if getattr(request, "hfl_support_readonly", False):
        return False
    if get_authz_provider() is None:
        return True
    authority = request_authorization(request)
    return bool(
        authority
        and authority.valid
        and authority.has_org_action("operations.alert_rules.manage")
        and authority.has_organization_resource_scope()
    )


def tenant_alert_resource_types(request: Any, alert_type: str = "health") -> list[str]:
    """Advertise only targets the caller can authorize, never infer by Role name."""
    if get_authz_provider() is None:
        return list(ResourceType.values)
    authority = request_authorization(request)
    if authority is None or not authority.valid:
        return []
    types = []
    for resource_type, kind, action in (
        (ResourceType.AGENT_PROXY, "node", "protection.source_hosts.view"),
        (ResourceType.SYNC_PROXY, "node", "protection.proxy_hosts.view"),
        (ResourceType.GATEWAY, "node", "insights.private_data_gateways.view"),
        (ResourceType.SOURCE_RESOURCE, "source_resource", "resource.view"),
        (ResourceType.BACKUP_REPOSITORY, "repository", "resource.view"),
        (ResourceType.TARGET_STORAGE, "repository", "resource.view"),
    ):
        monitoring_action = alert_target_action(resource_type, alert_type)
        if monitoring_action != "resource.view":
            action = monitoring_action
        if authority.has_action(kind, action):
            types.append(resource_type)
    if (
        authority.has_org_action("operations.tasks.view")
        or authority.groups_for("operations.tasks.view")
    ):
        types.append(ResourceType.TASK)
    if authority.has_organization_resource_scope():
        types.extend((ResourceType.SYSTEM, ResourceType.SYSTEM_SERVICE, ResourceType.AI_MODEL))
        if authority.has_org_action("configuration.members.view"):
            types.append(ResourceType.USER)
    return types
