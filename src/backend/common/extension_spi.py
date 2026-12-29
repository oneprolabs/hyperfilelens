"""Host SPI registry for extension (plugin) providers.

Plugins register implementations; Host business code only calls getters.
Dependency: plugin → Host only.
"""

from __future__ import annotations

from typing import Any, Protocol, Sequence


class RegistrationUnavailableError(RuntimeError):
    """Raised when an extension-backed registration mode is not ready."""


class AuthzProvider(Protocol):
    """Org + platform authorization (typically one commercial plugin)."""

    def initialize_installation_organizations(
        self, *, user: Any, default_organization: Any | None = None,
    ) -> None:
        """Optional explicit bootstrap hook; never called by registration."""
        ...

    def preferred_installation_organization(self, user: Any) -> str | None:
        """Optional default for the installation identity, not a membership grant."""
        ...

    def organization_mode(self, *, organization_id: int) -> str:
        """Compatibility alias for the unified organization's product mode."""
        ...

    def organization_policy(self, *, organization_id: int) -> Any:
        """Optional organization identity and product policy, never an RBAC grant."""
        ...

    def shared_chat_gateway_ids(self, *, user: Any, organization: Any) -> Any:
        """Optional authorized, published private Node IDs for Personal Auto Chat."""
        ...

    def is_org_member(self, user: Any, org_key: str) -> bool: ...

    def get_org_role(self, user: Any, org_key: str) -> str | None:
        """Return authoritative role for user in org, or None if not a member."""
        ...

    def has_org_role(self, user: Any, org_key: str, roles: Sequence[str]) -> bool:
        """True when user's org role is one of ``roles``."""
        ...

    def has_org_action(self, user: Any, org_key: str, action: str) -> bool:
        """True when the user's organization role grants ``action``."""
        ...

    def resource_scope_for_role(self, user: Any, org_key: str) -> str | None:
        """Return organization-assignment scope, not a union of Group scopes."""
        ...

    def stored_member_resource_scope(self, *, user_id: int, organization_id: int) -> str | None:
        """Read assignment scope for display, including dormant memberships."""
        ...

    def stored_member_resource_scopes(
        self, refs: Sequence[tuple[int, int]],
    ) -> dict[tuple[int, int], str]:
        """Batch display-only scopes keyed by (user_id, organization_id)."""
        ...

    def visible_resource_refs(
        self,
        user: Any,
        org_key: str,
        refs: Sequence[tuple[str, int]],
        *,
        action: str = "resources.view",
    ) -> set[tuple[str, int]]:
        """Filter resource references the user may access."""
        ...

    def authorization_context(self, user: Any, org_key: str) -> Any:
        """Optional live query adapter; Host discovers it via callable checks.

        Contexts must never be shared across requests. Query predicates and
        individual checks must implement identical resource authorization.
        An installation administrator may have a valid context without a
        tenant Role or Membership. ``authority_source`` distinguishes that
        identity from an actual organization Owner; it must not create either
        affiliation or an Owner assignment as a side effect.
        An optional ``filter_task_resource_queryset`` context hook may
        authorize task reads through retained source identities with current
        grants. It must not widen live resource queries or write permissions.
        """
        ...

    def monitorable_resource_refs(
        self, org_key: str, refs: Sequence[tuple[str, int]],
    ) -> set[tuple[str, int]]:
        """Optional live monitoring/product fence, NOT a user authorization grant.

        Host applies this only after establishing tenant-bound read-only support
        authority. Missing adapters deny monitoring for support sessions.
        """
        ...

    def can_evaluate_alert_target(
        self, policy: Any, resource_type: str, resource_id: Any, *,
        audit_log_id: int | None = None,
    ) -> bool:
        """Optional live scope; deletion evidence must match a persisted audit."""
        ...

    def can_deliver_alert(
        self, alert: Any, *, channel_id: int | None = None,
        recipient_user_id: int | None = None,
    ) -> bool:
        """Optional raw-content authorization at actual send/retry time."""
        ...

    def authorized_alert_channels(self, policy: Any, channel_ids: Sequence[int]) -> list[int]:
        """Optional current-owner channel scope for tenant rule delivery."""
        ...

    def authorized_alert_resource_ids(self, policy: Any) -> list[str]:
        """Optional current-owner targets for All, without UI-picker truncation."""
        ...

    def filter_deleted_alert_records(self, queryset: Any, context: Any, *, action: str) -> Any:
        """Optional SQL history scope using verified deletion evidence."""
        ...

    def validate_resource_name(
        self, *, organization_id: int, resource_type: str,
        resource_id: int, name: str,
    ) -> None:
        """Optional owner-local name validation under the governance lock."""
        ...

    def record_resource_owner(
        self,
        *,
        organization_id: int,
        resource_type: str,
        resource_id: int,
        owner_id: int | None,
        created_by_id: int | None = None,
    ) -> None:
        """Record the resource Owner and, when provided, its actual creator."""
        ...

    def get_resource_owner_id(
        self,
        *,
        organization_id: int,
        resource_type: str,
        resource_id: int,
    ) -> int | None:
        """Return the recorded owner for a resource, when one exists."""
        ...

    def resource_owner_labels(
        self, *, organization_id: int, resource_type: str, resource_ids: Sequence[int],
    ) -> dict[int, str]:
        """Optional batch labels for resources the caller has already authorized."""
        ...

    def filter_backup_repository_choices(self, *, request: Any, queryset: Any) -> Any:
        """Optional Personal selector scope; general inventory is unchanged."""
        ...

    def new_backup_repository_choices(
        self, *, request: Any, queryset: Any, source_ref: str,
    ) -> tuple[Any, int | None]:
        """Read-only Personal target choices and canonical Owner for a new binding."""
        ...

    def validate_backup_repository_choice(
        self, *, request: Any, repository_id: int, config: Any = None, data: Any = None,
    ) -> int:
        """Validate a new binding and return its canonical configuration Owner."""
        ...

    def sync_member_role(
        self, *, user_id: int, organization_id: int, role: str | None,
        resource_scope: str | None = None,
    ) -> None:
        """Upsert an assignment; omitted scope preserves it, new rows default own."""
        ...

    def count_active_owners(
        self, organization: Any, *, exclude_user_id: int | None = None
    ) -> int:
        """Count owner-authority rows for an organization."""
        ...

    def resolve_owner_email(self, organization: Any) -> str | None:
        """Email of the primary org owner, if any."""
        ...

    def peek_stored_role(
        self, *, user_id: int, organization_id: int
    ) -> str | None:
        """Return stored plugin role even when affiliation is inactive (display)."""
        ...

    def get_platform_role(self, user: Any) -> str | None:
        """Platform Console role key, or None when user has no platform access."""
        ...

    def has_platform_permission(self, user: Any, action: str) -> bool:
        """True when ``user`` may perform platform action ``action``."""
        ...

    def list_platform_permissions(self, user: Any) -> Sequence[str]:
        """Actions granted to ``user`` for deploy-profile / UI gating."""
        ...

    def ensure_platform_role(self, user: Any, role: str) -> None:
        """Idempotently assign a platform role (bootstrap / seed paths)."""
        ...


class QuotaProvider(Protocol):
    """Quota enforcement and EffectiveQuota surface (commercial plugin).

    Community (no provider): Host facade is a no-op / informational defaults.
    Enterprise: hard checks + limits/validate/activate hooks.
    """

    def check_quota(
        self, organization: Any, resource_type: str, additional: int = 1
    ) -> Any:
        """Deny new consumption; positive checks run inside the consuming transaction."""
        ...

    def check_user_quota(
        self, organization: Any, user_id: int | None, resource_type: str, additional: int = 0,
    ) -> Any:
        """User growth admission inside the consuming transaction."""
        ...

    def check_repository_user_quota(self, repository: Any) -> Any:
        """Charge target storage ownership, not the caller's administrator role."""
        ...

    def repository_write_budget_pool(self, repository: Any) -> dict | None:
        """Optional finite Owner pool: limit_bytes and authoritative repository_ids."""
        ...

    def get_limits(self, organization: Any) -> dict[str, int]:
        """Authoritative org limits map for UI / gateway select caps."""
        ...

    def chat_capacity_preview(
        self, organization: Any, user_id: int, requested_bytes: int,
    ) -> dict:
        """Read-only user capacity intersected with org and instance ceilings.

        Return no organization or instance usage totals. Hosts discover this
        hook with getattr; an older installed provider is unavailable, not an
        implicit user-level Unlimited grant.
        """
        ...

    def organization_usage_display(self, organization: Any) -> dict:
        """Optional presentation metadata and supported inventory; not a grant.

        Hosts discover this hook with getattr for compatibility with adapters
        that do not supply product-specific usage presentation.
        """
        ...

    def get_instance_limit(self, quota_key: str) -> int:
        """Return the active instance entitlement for one quota meter."""
        ...

    def validate_quota(
        self, organization: Any, quota_type: str, amount: int = 1
    ) -> dict:
        """Soft preview: is_valid, limit/used, enforcement_enabled, message."""
        ...

    def on_license_activated(self, organization: Any, license_obj: Any) -> None:
        """Preserve organization policy while switching instance entitlement."""
        ...

    def on_organization_created(self, organization: Any) -> None:
        """Initialize extension-owned policy for a newly created organization."""
        ...

    def feature_enabled(self, feature_key: str) -> bool:
        """Return whether the instance entitlement grants an Enterprise feature."""
        ...

    def list_enabled_features(self) -> Sequence[str]:
        """Stable feature keys for deploy-profile UI gating."""
        ...

    def record_usage_event(self, organization: Any, **event: Any) -> Any:
        """Persist an idempotent enterprise usage measurement when supported."""
        ...


class RepositoryProvider(Protocol):
    """Optional credential/lifecycle adapter; never changes ordinary repositories."""

    def manages(self, repository: Any) -> bool: ...

    def measure_physical_usage(self, repository: Any) -> int:
        """Measure the managed namespace using Controller-only scoped credentials."""
        ...

    def retained_usage_repository_ids(self) -> Any:
        """IDs of retained namespaces requiring read-only capacity measurement."""
        ...

    def authorize_initialization_retry(self, request: Any, repository: Any) -> None: ...

    def filter_initialization_notifications(self, request: Any, queryset: Any) -> Any: ...

    def initialize(self, repository: Any, *, recovery: bool) -> None: ...

    def check(self, repository: Any) -> None: ...

    def exclude_managed(self, queryset: Any) -> Any: ...

    def runtime_payload(self, repository: Any, payload: dict) -> dict: ...

    def delivery_payload(self, task: Any, payload: dict) -> dict: ...

    def bind_task_authority(self, task: Any, authority: Any) -> None: ...

    def cleanup(self, repository_task: Any) -> dict: ...

    def maintenance_execution(self, repository_task: Any, execution_token: Any) -> Any: ...

    def verify_maintenance_ownership(self, repository: Any) -> None: ...

    def orphan_reconciliation_execution(self, repository_task: Any) -> Any: ...

    def verify_orphan_ownership(self, repository: Any) -> None: ...

    def bind_orphan_delete_attempt(self, repository_task: Any, attempt: Any) -> None: ...

    def command_environment(self, repository: Any, *, args: Any = None) -> Any:
        """Context manager yielding a private, renewable Kopia credential file."""
        ...


class RegistrationProvider(Protocol):
    """Optional extension-owned self-service registration capabilities."""

    def registration_options(self) -> dict[str, Any]:
        """Return public availability flags for the registration page."""
        ...

    def provision_personal_registration(self, user: Any) -> Any:
        """Join the installation Personal organization and provision resources."""
        ...


_authz_provider: AuthzProvider | None = None
_quota_provider: QuotaProvider | None = None
_repository_provider: RepositoryProvider | None = None
_registration_provider: RegistrationProvider | None = None


def register_repository_provider(provider: RepositoryProvider | None) -> None:
    global _repository_provider
    if provider is not None and _repository_provider is not None:
        raise RuntimeError("RepositoryProvider already registered (singleton slot)")
    _repository_provider = provider


def get_repository_provider() -> RepositoryProvider | None:
    return _repository_provider


def register_registration_provider(provider: RegistrationProvider | None) -> None:
    global _registration_provider
    if provider is not None and _registration_provider is not None:
        raise RuntimeError("RegistrationProvider already registered (singleton slot)")
    _registration_provider = provider


def get_registration_provider() -> RegistrationProvider | None:
    return _registration_provider


def register_authz_provider(provider: AuthzProvider | None) -> None:
    global _authz_provider
    if provider is not None and _authz_provider is not None:
        raise RuntimeError("AuthzProvider already registered (singleton slot)")
    _authz_provider = provider


def register_quota_provider(provider: QuotaProvider | None) -> None:
    global _quota_provider
    if provider is not None and _quota_provider is not None:
        raise RuntimeError("QuotaProvider already registered (singleton slot)")
    _quota_provider = provider


def get_authz_provider() -> AuthzProvider | None:
    return _authz_provider


def get_quota_provider() -> QuotaProvider | None:
    return _quota_provider


def clear_providers_for_tests() -> tuple[
    AuthzProvider | None,
    QuotaProvider | None,
    RepositoryProvider | None,
    RegistrationProvider | None,
]:
    """Test helper: clear singleton slots; return previous providers for restore."""
    global _authz_provider, _quota_provider, _repository_provider, _registration_provider
    previous = (
        _authz_provider,
        _quota_provider,
        _repository_provider,
        _registration_provider,
    )
    _authz_provider = None
    _quota_provider = None
    _repository_provider = None
    _registration_provider = None
    return previous


def restore_providers_for_tests(
    previous: tuple[
        AuthzProvider | None,
        QuotaProvider | None,
        RepositoryProvider | None,
        RegistrationProvider | None,
    ],
) -> None:
    """Test helper: restore providers saved by ``clear_providers_for_tests``."""
    global _authz_provider, _quota_provider, _repository_provider, _registration_provider
    _authz_provider, _quota_provider, _repository_provider, _registration_provider = previous
