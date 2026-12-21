from django.db import models
from django.utils import timezone


class SourceUnregisterDispatch(models.Model):
    """Durable handoff for a newly accepted source deregistration."""

    task = models.OneToOneField(
        "task.Task", on_delete=models.CASCADE, primary_key=True,
        related_name="source_unregister_dispatch",
    )
    next_attempt_at = models.DateTimeField(default=timezone.now, db_index=True)
