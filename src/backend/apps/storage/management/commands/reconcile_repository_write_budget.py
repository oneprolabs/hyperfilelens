"""Inspect or explicitly recover unconfirmed repository write executions."""

from django.core.management.base import BaseCommand, CommandError

from apps.storage.budget.models import RepositoryWriteExecution
from apps.storage.repositories.models import Repository
from apps.storage.services.internal.repository_write_budget import (
    confirm_no_pending_writes,
    reconcile,
)


class Command(BaseCommand):
    help = (
        "Inspect retained write budgets. Confirmation requires independent proof "
        "that the selected executions and all in-flight storage writes have ended."
    )

    def add_arguments(self, parser):
        parser.add_argument("--repository-id", type=int, required=True)
        parser.add_argument("--execution", action="append", default=[])
        parser.add_argument("--confirm-no-pending-writes", action="store_true")

    def handle(self, *args, **options):
        repository = Repository.objects.filter(pk=options["repository_id"]).first()
        if repository is None:
            raise CommandError("Repository not found.")
        executions = options["execution"]
        confirm = options["confirm_no_pending_writes"]
        if bool(executions) != bool(confirm):
            raise CommandError(
                "Specify both --execution and --confirm-no-pending-writes."
            )
        if confirm:
            try:
                confirm_no_pending_writes(repository, executions)
            except Exception:
                raise CommandError(
                    "The executions could not be confirmed. No capacity was released.",
                ) from None
            try:
                complete = reconcile(repository)
            except Exception:
                raise CommandError(
                    "Physical reconciliation failed. Capacity remains reserved; "
                    "retry the same confirmation command.",
                ) from None
            self.stdout.write(
                "Reconciliation completed."
                if complete
                else "Confirmation recorded. Reconciliation is waiting for other executions.",
            )
            return
        for execution in RepositoryWriteExecution.objects.filter(
            budget__repository=repository,
            accounted_bytes__gt=0,
        ).order_by("created_at"):
            self.stdout.write(
                f"{execution.pk} state={execution.state} "
                f"retained_bytes={execution.accounted_bytes} node_task={execution.node_task_id or '-'}",
            )
        self.stdout.write(
            "Inspection only. Lease expiry, task failure, or stopping an Agent "
            "alone is not proof that in-flight storage writes have ended.",
        )
