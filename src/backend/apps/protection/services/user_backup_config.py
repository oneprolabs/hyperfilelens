"""Shared creation side effects for interactive backup configuration creation."""

from django.db import transaction

from apps.iam.resource_access import record_resource_owner
from apps.protection.models import BackupConfig
from apps.protection.services import backup_config
from apps.protection.services.directory_size_estimate import backup_config_needs_directory_estimate_refresh
from apps.protection.tasks.directory_size_estimate import refresh_backup_config_directory_estimates_task
from apps.protection.tasks.repository_policy import sync_backup_config_repository_policy_task


def queue_directory_estimate_precache(config):
    if backup_config_needs_directory_estimate_refresh(config):
        transaction.on_commit(lambda: refresh_backup_config_directory_estimates_task.delay(config_id=config.pk))


@transaction.atomic
def create_user_backup_config(*, organization_id, user_id, data, owner_id=None):
    config = backup_config.create_backup_config(organization_id=organization_id, data=data)
    record_resource_owner(
        organization_id=organization_id, resource_type="backup_config", resource_id=config.pk,
        owner_id=owner_id if owner_id is not None else user_id,
        **({"created_by_id": user_id} if owner_id is not None else {}),
    )
    if config.status == BackupConfig.Status.ACTIVE:
        transaction.on_commit(lambda: sync_backup_config_repository_policy_task.delay(config_id=config.pk))
        queue_directory_estimate_precache(config)
    return config
