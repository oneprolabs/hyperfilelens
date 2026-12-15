"""Public failure guidance for the backup wizard's managed S3 probe."""

from apps.storage.services.internal.repository_provider import MANAGED_CREDENTIAL_MODE

MANAGED_TARGET_CLOCK_LIMIT_SECONDS = 120
AGENT_CLOCK_SKEW = "AGENT_CLOCK_SKEW"
LIFETIME_OUT_OF_RANGE = "REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE"
CLOCK_ESTIMATE_FIELD = "clock_offset_estimate_seconds"
MAX_CLOCK_ESTIMATE_SECONDS = 24 * 60 * 60
S3_REQUEST_TIME_REJECTED = "S3_REQUEST_TIME_REJECTED"
UNKNOWN_CREDENTIAL_FAILURE = "MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED"

# Keep these classifications independent of unstructured Agent diagnostics.
_GUIDANCE = {
    "AGENT_TIME_REFERENCE_UNVERIFIED": (
        "Control-plane time could not be verified. Validation did not continue.",
        "Retry validation. If it fails again, ask an administrator to check how controller time is verified "
        "and whether the Agent and controller versions are compatible.",
    ),
    LIFETIME_OUT_OF_RANGE: (
        "A time check stopped validation before connecting to the backup repository. "
        "This does not confirm that the host clock is out of sync.",
        "Check the system time on {node}. If it is out of sync, synchronize it and retry validation "
        "without changing the repository. If the time is correct and validation still fails, "
        "copy the error details and contact an administrator.",
    ),
    "REPOSITORY_CREDENTIAL_EXPIRED": (
        "The temporary storage credentials have expired.",
        "Retry validation to have the system request fresh credentials.",
    ),
    "REPOSITORY_CREDENTIAL_EXPIRING": (
        "The remaining credential or execution lease lifetime is too short.",
        "Retry validation to have the system request fresh credentials.",
    ),
    "REPOSITORY_EXECUTION_LEASE_EXPIRED": (
        "This validation is no longer valid.",
        "Retry validation to start a new task and check authorization again.",
    ),
    "REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED": (
        "The control plane did not authorize this validation.",
        "Ask an administrator to check your account's repository permissions and the execution Agent's authorization.",
    ),
    S3_REQUEST_TIME_REJECTED: (
        "Object storage rejected the request time.",
        "Check time synchronization on {node}. If it is out of sync, correct it and retry validation. "
        "Otherwise, ask the storage administrator to check the object storage clock and its request time limits.",
    ),
    UNKNOWN_CREDENTIAL_FAILURE: (
        "Managed storage credential validation failed. The cause could not be confirmed.",
        "Retry validation. If it fails again, give the task ID to an administrator to check "
        "the Agent version and credential issuance service.",
    ),
    "USER_BACKUP_STORAGE_LIMIT_REACHED": (
        "The repository owner's backup storage limit has been reached.",
        "Review Resource Usage or contact your administrator.",
    ),
    "AGENT.TIMEOUT": (
        "Managed storage validation timed out.",
        "Retry validation. If it fails again, give the task ID to an administrator.",
    ),
    "AGENT.CANCELLED": (
        "Managed storage validation was cancelled.",
        "Start a new validation to continue.",
    ),
}

# Compatibility with an explicit S3 service response reported by older Agents.
S3_CLOCK_SKEW_MARKERS = (
    "requesttimetooskewed",
    "the difference between the request time and the server's time is too large",
    "request time is too skewed",
)


def is_managed_backup_validation_task(task):
    payload = getattr(task, "payload", None)
    if not isinstance(payload, dict):
        return False
    repository = payload.get("repository")
    return (
        getattr(task, "kind", None) == "repo.status"
        and getattr(task, "correlation_type", None) == "protection.target_validation"
        and payload.get("probe") == "backup_target_validation"
        and isinstance(repository, dict)
        and repository.get("type") == "s3"
        and repository.get("credential_mode") == MANAGED_CREDENTIAL_MODE
    )


def s3_clock_skew_failure(result, message):
    candidates = [message]
    for command in (result, result.get("repository_connect")):
        if isinstance(command, dict):
            candidates.extend(command.get(key) for key in ("stderr", "stderr_tail", "stdout", "stdout_tail"))
    return any(marker in str(value or "").lower() for value in candidates for marker in S3_CLOCK_SKEW_MARKERS)


def managed_storage_ownership_failure(result, message):
    return result.get("error_code") == "REPOSITORY_OWNERSHIP_INVALID" and not s3_clock_skew_failure(result, message)


def managed_storage_failure(result, *, node_name="", status="failed", message=""):
    """Return only whitelisted public text and bounded metadata from the task."""
    code = result.get("error_code")
    node = node_name or "the execution Agent"
    details = {"stage": "managed_storage_credentials", "execution_node_name": node_name}
    if status == "timeout":
        code = "AGENT.TIMEOUT"
    elif status in {"canceled", "cancelled"}:
        code = "AGENT.CANCELLED"
    elif code == AGENT_CLOCK_SKEW:
        offset = result.get("clock_offset_seconds")
        limit = result.get("clock_limit_seconds")
        if (
            type(offset) is int and type(limit) is int
            and limit == MANAGED_TARGET_CLOCK_LIMIT_SECONDS
            and limit <= abs(offset) <= 9_223_372_036
        ):
            direction = "ahead of" if offset > 0 else "behind"
            summary = (
                f"{node_name or 'The execution Agent'} is at least {abs(offset)} seconds {direction} the control plane. "
                f"Validation stopped. The time difference must be less than {limit} seconds."
            )
            details.update(clock_offset_seconds=offset, clock_limit_seconds=limit)
            return code, summary, f"Synchronize the system time on {node}, then retry validation.", details
        code = "AGENT_TIME_REFERENCE_UNVERIFIED"
    elif (not code or code == "REPOSITORY_OWNERSHIP_INVALID") and s3_clock_skew_failure(result, message):
        code = S3_REQUEST_TIME_REJECTED
    if not isinstance(code, str) or code not in _GUIDANCE:
        code = UNKNOWN_CREDENTIAL_FAILURE
    summary, suggestion = _GUIDANCE[code]
    estimate = result.get(CLOCK_ESTIMATE_FIELD)
    if (
        code in {LIFETIME_OUT_OF_RANGE, S3_REQUEST_TIME_REJECTED}
        and code == result.get("error_code")
        and type(estimate) is int and 5 <= abs(estimate) <= MAX_CLOCK_ESTIMATE_SECONDS
    ):
        details[CLOCK_ESTIMATE_FIELD] = estimate
        direction = "ahead of" if estimate > 0 else "behind"
        executor = node_name or "The execution Agent"
        summary = (
            f"{executor} appears to be about {abs(estimate)} seconds {direction} the control plane. "
            + ("Object storage rejected the request time." if code == S3_REQUEST_TIME_REJECTED
               else "Validation stopped before connecting to the repository.")
        )
    return code, summary, suggestion.format(node=node), details
