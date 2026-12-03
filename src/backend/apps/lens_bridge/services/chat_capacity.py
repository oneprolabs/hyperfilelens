"""Read-only, user-facing Chat capacity projections, never reservations."""

from collections.abc import Sequence


def project_public_capacity(
    *,
    usage: dict,
    constraints: Sequence[tuple[int | None, int | None]],
    requested_bytes: int,
) -> dict:
    """Intersect product ceilings without returning organization/pool totals.

    A constraint is (limit, used). A negative limit is explicitly unlimited;
    None means unavailable. Incomplete usage only blocks a finite ceiling.
    The caller must still recheck and reserve inside the consuming transaction.
    """
    remaining: list[int] = []
    available = True
    for limit, used in constraints:
        if limit is None or (limit >= 0 and used is None):
            available = False
        elif limit >= 0:
            remaining.append(max(0, limit - used))
    remaining_bytes = min(remaining) if available and remaining else None
    result = {
        "applicable": True,
        "scope": "organization_user",
        "used_bytes": usage["used"],
        "usage_incomplete": usage["status"] != "complete",
        "available": available,
        "unlimited": available and not remaining,
        "remaining_bytes": remaining_bytes,
        "after_create_bytes": (
            max(0, remaining_bytes - requested_bytes)
            if remaining_bytes is not None else None
        ),
    }
    if not available and usage.get("reason") == "workspace_attribution_conflict":
        result["unavailable_reason"] = "workspace_attribution"
    return result


def public_capacity_admission_reasons(
    *, capacity: dict, requested_bytes: int,
) -> list[str]:
    """Match growth admission, including zero-byte creation at a full limit."""
    if not capacity.get("available"):
        return ["capacity_unavailable"]
    remaining = capacity["remaining_bytes"]
    if remaining is not None and (
        requested_bytes > remaining or (requested_bytes == 0 and remaining == 0)
    ):
        return ["capacity_exceeded"]
    return []
