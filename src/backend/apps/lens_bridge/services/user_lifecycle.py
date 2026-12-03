"""Fence account deletion against Chat creation and unfinished resource cleanup."""

from collections.abc import Iterable

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from rest_framework.exceptions import ValidationError

CHAT_CLEANUP_REQUIRED = (
    "This user has Chat resources that have not been cleaned up. "
    "Clean up their Chats before deleting the account. "
    "You can disable the account in the meantime."
)


class UserChatCleanupRequired(ProtectedError):
    """An account still owns resources needed by the asynchronous teardown."""

    def __init__(self) -> None:
        super().__init__(CHAT_CLEANUP_REQUIRED, set())


def pending_chat_cleanup_q() -> Q:
    """Visibility and a terminal label alone are not cleanup evidence."""
    return (
        ~Q(lifecycle_status="deleted")
        | ~Q(cleanup_status__in=("none", "complete"))
        | Q(knowledge_source_id__isnull=False)
        | Q(sl_session_uuid__isnull=False)
        | Q(sl_assistant_uuid__isnull=False)
        | Q(capacity_reservation_status="reserved")
        | Q(active_run_uuid__isnull=False)
    )


def lock_chat_user(*, user_id: int, using: str = "default") -> AbstractBaseUser:
    """Call inside an atomic block, before taking Chat/resource locks."""
    user = (
        get_user_model()._base_manager.using(using).select_for_update()
        .filter(pk=user_id).first()
    )
    if user is None or not user.is_active:
        raise ValidationError({"user": "This account is no longer active."})
    return user


def users_pending_chat_cleanup(
    user_ids: Iterable[int], *, using: str = "default",
) -> set[int]:
    """Batch advisory and mutation checks, including hidden/incomplete cleanup.

    A creator is not necessarily the consumer. Only session users, durable
    billing identities and Chat-owned Assistant owners are used here.
    """
    from apps.lens_bridge.models import (
        LensAssistantLink, LensSessionLink, LensWorkspaceBinding,
    )

    ids = set(user_ids)
    if not ids:
        return set()
    pending = set(
        LensSessionLink.all_objects.using(using).filter(hfl_user_id__in=ids)
        .filter(pending_chat_cleanup_q()).values_list("hfl_user_id", flat=True).distinct()
    )
    # Legacy session ownership is already covered above. Avoid joining every
    # sibling Chat to each workspace when calculating a page of user hints.
    pending.update(
        LensWorkspaceBinding.all_objects.using(using)
        .filter(billing_user_id__in=ids)
        .exclude(state="deleted", knowledge_source__lifecycle_status="deleted")
        .values_list("billing_user_id", flat=True).distinct()
    )
    pending.update(
        LensAssistantLink.all_objects.using(using)
        .filter(lifecycle_owner="chat", owner_user_id__in=ids)
        .filter(
            Q(is_deleted=False)
            | (
                Q(knowledge_source__isnull=False)
                & ~Q(knowledge_source__lifecycle_status="deleted")
            )
        ).values_list("owner_user_id", flat=True).distinct()
    )
    return pending


def assert_user_chat_cleanup_complete(
    *, user_id: int, using: str = "default",
) -> None:
    if user_id in users_pending_chat_cleanup([user_id], using=using):
        raise UserChatCleanupRequired()


def protect_user_chat_resources(sender, instance, using, **kwargs) -> None:
    """ORM deletion fence; never enqueue work or call a remote service here.

    The collector may have enumerated cascades before acquiring this lock.
    Rechecking live resources under the same lock as admission closes that race.
    """
    sender._base_manager.using(using).select_for_update().get(pk=instance.pk)
    assert_user_chat_cleanup_complete(user_id=instance.pk, using=using)
