"""Alert policy model."""

import uuid

from django.db import models

from apps.iam.models import Organization
from common.resource_scope import ResourceScope

from apps.alert.constants import AlertSeverity, AlertType, PolicyScope, ResourceType


class AlertPolicy(models.Model):
    OwnerScope = ResourceScope

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="alert_policies",
        null=True,
        blank=True,
    )
    # Stable identifier for a product-provided rule.  A null value denotes a
    # user-created policy; default rules remain ordinary editable policies.
    default_key = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        db_index=True,
    )
    owner_scope = models.CharField(
        max_length=16,
        choices=ResourceScope.choices,
        default=ResourceScope.ORGANIZATION,
        db_index=True,
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    type = models.CharField(max_length=50, choices=AlertType.choices)
    severity = models.CharField(max_length=50, choices=AlertSeverity.choices)
    enabled = models.BooleanField(default=True, db_index=True)
    resource_type = models.CharField(
        max_length=100,
        choices=ResourceType.choices,
        blank=True,
        default="",
    )
    # Monitoring target selection (all / selected) — not ownership. Ownership is owner_scope.
    scope = models.CharField(
        max_length=50,
        choices=PolicyScope.choices,
        default=PolicyScope.SELECTED,
    )
    resource_ids = models.JSONField(default=list, blank=True)
    trigger_rule = models.JSONField(default=dict)
    recovery_rule = models.JSONField(null=True, blank=True)
    notification_channel_ids = models.JSONField(default=list, blank=True)
    last_evaluated_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_by = models.BigIntegerField(null=True, blank=True)
    # Retain the writer's identity after deletion so execution fails closed.
    # This is an authorization ceiling, not a change of resource ownership.
    execution_author_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "alert_policies"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "enabled"], name="alert_pol_org_en_idx"),
            models.Index(fields=["organization", "type"], name="alert_pol_org_ty_idx"),
            models.Index(fields=["owner_scope", "enabled"], name="alert_pol_owner_en_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "default_key"],
                condition=(
                    models.Q(owner_scope=ResourceScope.ORGANIZATION)
                    & models.Q(default_key__isnull=False)
                ),
                name="alert_pol_org_default_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["default_key"],
                condition=(
                    models.Q(owner_scope=ResourceScope.PLATFORM)
                    & models.Q(default_key__isnull=False)
                ),
                name="alert_pol_platform_default_key_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(owner_scope=ResourceScope.ORGANIZATION, organization__isnull=False)
                    | models.Q(owner_scope=ResourceScope.PLATFORM, organization__isnull=True)
                ),
                name="alert_policy_owner_scope_ck",
            ),
        ]

    def __str__(self) -> str:
        return self.name
