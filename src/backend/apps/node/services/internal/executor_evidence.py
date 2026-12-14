from django.db.models import Q

from apps.node.models import NodeTask


_UNSUCCESSFUL_TERMINAL = (NodeTask.Status.CANCELED, NodeTask.Status.FAILED, NodeTask.Status.TIMEOUT)
AGENT_RESTART_INTERRUPTION = "agent restarted before task completed"
EXECUTOR_EXIT_SOURCES = ("agent_executor", "agent_host_reboot")
EXECUTOR_EXIT_RESULT = Q(result__executor_finished=True, result__completion_source__in=EXECUTOR_EXIT_SOURCES)
RESTORE_EXECUTOR_STOPPED = (
    Q(status=NodeTask.Status.SUCCESS)
    | Q(
        status__in=_UNSUCCESSFUL_TERMINAL,
        delivery_attempt_count=0, dispatched_at__isnull=True, accepted_at__isnull=True,
    )
    | (Q(status__in=_UNSUCCESSFUL_TERMINAL) & EXECUTOR_EXIT_RESULT)
)


def has_executor_exit_result(result: dict) -> bool:
    return result.get("executor_finished") is True and result.get("completion_source") in EXECUTOR_EXIT_SOURCES


def restore_executor_stopped(task: NodeTask) -> bool:
    return task.status == NodeTask.Status.SUCCESS or (
        task.status in _UNSUCCESSFUL_TERMINAL
        and (
            has_executor_exit_result(task.result or {})
            or (task.delivery_attempt_count == 0 and task.dispatched_at is None and task.accepted_at is None)
        )
    )


def restart_exit_unconfirmed(task: NodeTask) -> bool:
    return (
        task.status == NodeTask.Status.FAILED
        and task.last_error == AGENT_RESTART_INTERRUPTION
        and not has_executor_exit_result(task.result or {})
    )
