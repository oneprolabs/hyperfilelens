"""Account-wide limits for key password verification and installation token issuance."""

from time import time

from django.core.cache import cache

ATTEMPT_LIMIT = 5
ATTEMPT_WINDOW_SECONDS = 5 * 60


def reserve_reveal_attempt(user_id: int) -> int:
    """Reserve a password attempt; return seconds to wait if the limit is reached."""
    return _reserve_attempt("password", user_id, ATTEMPT_LIMIT)


def reserve_enrollment_issue(user_id: int) -> int:
    """Bound installation token issuance separately from password attempts."""
    return _reserve_attempt("enrollment", user_id, 10)


def _reserve_attempt(purpose: str, user_id: int, limit: int) -> int:
    now = int(time())
    window, elapsed = divmod(now, ATTEMPT_WINDOW_SECONDS)
    remaining = ATTEMPT_WINDOW_SECONDS - elapsed
    key = f"integration_key_reveal:{purpose}:{user_id}:{window}"
    # Keep the old bucket for an extra window so its counter cannot expire
    # between add() and incr() when a request arrives at the boundary.
    if cache.add(key, 1, timeout=2 * ATTEMPT_WINDOW_SECONDS):
        return 0
    try:
        count = cache.incr(key)
    except ValueError:
        # An evicted or unavailable counter must not permit an uncounted guess.
        return remaining
    return remaining if count > limit else 0
