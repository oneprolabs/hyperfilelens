import uuid

from django.db import models


class RepositoryWriteBudget(models.Model):
    """A physical baseline, never replaced by an in-flight usage observation."""

    repository = models.OneToOneField(
        "storage.Repository",
        on_delete=models.PROTECT,
        related_name="write_budget",
    )
    epoch = models.PositiveBigIntegerField(default=0)
    baseline_bytes = models.PositiveBigIntegerField(default=0)
    ready = models.BooleanField(default=False)
    reconcile_token = models.UUIDField(null=True, blank=True)
    measured_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "storage_repository_write_budget"


class RepositoryWriteExecution(models.Model):
    """An authorization is charged until an explicit, fenced settlement.

    No TTL releases space. Terminal/unknown executions retain their exposure
    across restarts and later baselines until physical cleanup is proven.
    """

    class State(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Confirmed closed"
        UNCERTAIN = "uncertain", "Outcome uncertain"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    budget = models.ForeignKey(
        RepositoryWriteBudget,
        on_delete=models.PROTECT,
        related_name="executions",
    )
    node_task_id = models.UUIDField(null=True, blank=True, unique=True)
    node_id = models.BigIntegerField(null=True, blank=True)
    runner_id = models.UUIDField(null=True, blank=True)
    token_digest = models.CharField(max_length=64)
    epoch = models.PositiveBigIntegerField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.OPEN)
    authorized_bytes = models.PositiveBigIntegerField(default=0)
    accounted_bytes = models.PositiveBigIntegerField(default=0)
    consumed_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    request_sequence = models.PositiveBigIntegerField(default=0)
    last_minimum_bytes = models.PositiveBigIntegerField(default=0)
    last_control_write = models.BooleanField(default=False)
    last_granted_bytes = models.PositiveBigIntegerField(default=0)
    recovery_finalization_bytes = models.PositiveBigIntegerField(default=0, db_default=0)
    recovery_maintenance = models.BooleanField(default=False, db_default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "storage_repository_write_execution"
        indexes = [
            models.Index(fields=["budget", "state"], name="stor_write_exec_state_idx"),
            models.Index(
                fields=["budget"],
                condition=models.Q(accounted_bytes__gt=0),
                name="stor_write_exec_charged_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(accounted_bytes__lte=models.F("authorized_bytes")),
                name="stor_write_exec_accounted_ck",
            ),
        ]
