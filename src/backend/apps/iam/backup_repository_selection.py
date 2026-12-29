"""Optional Personal target-selection boundary, never an execution gate."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext

from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from apps.iam.org_context import require_org
from apps.iam.organization_policy import resolve_organization_policy
from common.errors.app_error import AppError
from common.extension_spi import get_authz_provider


def filter_backup_repository_choices(request, queryset):
    if not request.query_params.get("backup_target_selection"):
        return queryset
    if resolve_organization_policy(require_org(request).pk, request=request).mode != "personal":
        return queryset
    hook = getattr(get_authz_provider(), "filter_backup_repository_choices", None)
    if not callable(hook):
        raise PermissionDenied("Personal backup repository selection is unavailable.")
    return hook(request=request, queryset=queryset)


def new_backup_repository_choices(request, queryset, *, source_ref: str):
    """Inspect a new target binding without write locks or a live storage probe."""
    if resolve_organization_policy(require_org(request).pk, request=request).mode != "personal":
        return queryset, None
    hook = getattr(get_authz_provider(), "new_backup_repository_choices", None)
    if not callable(hook):
        raise AppError(
            code="AGENT_INTEGRATION.CONFIG_PERSONAL_EXTENSION_REQUIRED", status=503,
            title="The Personal Edition extension must be upgraded to validate integration backup targets.",
        )
    choices, owner_id = hook(request=request, queryset=queryset, source_ref=source_ref)
    if type(owner_id) is not int or owner_id <= 0:
        raise PermissionDenied("Personal backup configuration ownership is unavailable.")
    return choices, owner_id


def _source_changed(data: dict, config) -> bool:
    return config is not None and (
        str(data.get("source_type", config.source_type)).strip().lower() != config.source_type
        or data.get("source_ref_id", config.source_ref_id) != config.source_ref_id
    )


@contextmanager
def backup_repository_update_guard(request, data: dict, config) -> Iterator[None]:
    """Keep Personal rebind validation and the write under the same row locks."""
    scope: AbstractContextManager[None] = nullcontext()
    if _source_changed(data, config) and resolve_organization_policy(
        require_org(request).pk, request=request,
    ).mode == "personal":
        scope = transaction.atomic()
    with scope:
        validate_backup_repository_choice(request, data, config)
        yield


def validate_backup_repository_choice(request, data: dict, config=None) -> int | None:
    """Validate new source/target bindings, leaving unchanged history inert."""
    repository_id = data.get("repository_id", config.repository_id if config is not None else None)
    if repository_id is None or (
        config is not None and repository_id == config.repository_id and not _source_changed(data, config)
    ):
        return
    if resolve_organization_policy(require_org(request).pk, request=request).mode != "personal":
        return
    hook = getattr(get_authz_provider(), "validate_backup_repository_choice", None)
    if not callable(hook):
        raise PermissionDenied("Personal backup repository selection is unavailable.")
    owner_id = hook(request=request, repository_id=repository_id, config=config, data=data)
    if type(owner_id) is not int or owner_id <= 0:
        raise PermissionDenied("Personal backup configuration ownership is unavailable.")
    return owner_id
