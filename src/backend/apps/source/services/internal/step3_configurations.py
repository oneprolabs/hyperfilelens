"""Shared authorization boundary for the Step 3 configuration projection."""

from django.db.models import QuerySet
from rest_framework.exceptions import PermissionDenied

from apps.iam.query_authorization import request_authorization
from apps.iam.resource_access import filter_resource_queryset
from apps.node.models import Node
from apps.protection.models import BackupConfig
from apps.source.constants import ResourceType
from apps.source.models import SourceResource


def visible_configurations(request, organization_id: int) -> QuerySet:
    action = "protection.backup_configurations.view"
    context = request_authorization(request)
    if context is not None and not getattr(request, "hfl_support_readonly", False):
        if not context.has_action("backup_config", action):
            raise PermissionDenied("Backup configuration viewing permission is required.")
    return filter_resource_queryset(
        request, BackupConfig.objects.filter(organization_id=organization_id),
        "backup_config", action=action,
    )


def configuration_source_ids(organization_id: int, config_scope: QuerySet) -> dict[str, QuerySet]:
    """Live source references only; configuration access does not revive inventory."""
    return {
        "agent": Node.objects.filter(
            organization_id=organization_id, role=Node.Role.AGENT, is_deleted=False,
            pk__in=config_scope.filter(source_type="agent").values("source_ref_id"),
        ).values_list("pk", flat=True),
        "nas": SourceResource.objects.filter(
            organization_id=organization_id, resource_type=ResourceType.NAS, is_deleted=False,
            pk__in=config_scope.filter(source_type="nas").values("source_ref_id"),
        ).exclude(status="removed").values_list("pk", flat=True),
    }
