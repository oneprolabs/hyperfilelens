"""Usage presentation only: never changes measurements or authorizes actions."""

from collections.abc import Collection

from apps.iam.organization_policy import OrganizationPolicy


# Counts first, then consumption. Keep one capability mapping for both scopes.
COUNT_METERS = {
    "max_source_hosts": (None, "protection.source_hosts.view"),
    "max_source_nas": ("source_nas", "protection.source_nas.view"),
    "max_proxies": ("proxy_hosts", "protection.proxy_hosts.view"),
    "max_object_storage": ("object_storage", "protection.object_storage_repositories.view"),
    "max_target_nas": ("target_nas", "protection.target_nas_repositories.view"),
    "max_standalone_disk": ("local_disks", "protection.local_disk_repositories.view"),
    "max_protected_sources": (None, "protection.backup_configurations.view"),
    "max_gateways": (None, "insights.private_data_gateways.view"),
    "max_alert_policies": (None, "operations.alert_rules.view"),
}
CONSUMPTION_METERS = (
    "max_storage_bytes", "max_public_gateway_capacity_bytes", "ai_tokens",
)


def usage_display(
    policy: OrganizationPolicy, *, scope: str,
    permissions: Collection[str] = (),
) -> dict:
    """Describe supported cards; permissions belong to the measured subject.

    Organization summary access is authorized by the caller as one grant.
    User inventory requires a view grant, not management or gateway use.
    Consumption history remains readable after operation grants are revoked.
    """
    if scope not in ("organization", "organization_user"):
        raise ValueError("Unsupported usage display scope.")
    organization = scope == "organization"
    keys = ["max_users"] if organization else []
    capabilities = policy.capabilities()
    for key, (capability, permission) in COUNT_METERS.items():
        if key == "max_object_storage" and policy.mode == "personal" and policy.managed_storage:
            capability = "managed_storage"
            permission = "configuration.managed_storage.view"
        if capability and not capabilities[capability]:
            continue
        if organization or permission in permissions:
            keys.append(key)
    keys.extend(CONSUMPTION_METERS)
    return {
        "scope": scope,
        "profile": policy.mode,
        "visible_meter_keys": keys,
    }
