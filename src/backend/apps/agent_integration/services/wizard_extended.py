"""Confirmed, idempotent adapters for host enrollment and non-overwriting restores.

Plans contain only non-secret intent. Every submit reauthorizes and rebinds the
current resource revisions before calling the normal domain service.
"""
import hashlib
import json
from types import SimpleNamespace

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import PermissionDenied

from apps.agent_integration.services import wizard, wizard_backup
from apps.agent_integration.services.access import drafts_ready, lock_identity
from apps.iam.permissions_org import IsOrgOperator
from common.errors.app_error import AppError

KINDS = {"restore", "restore_plan", "restore_plan_run", "host", "proxy_host", "source_nas", "backup_paths", "backup_settings", "repository"}
OPERATIONS = ("restore_once", "create_restore_plan", "run_restore_plan", "prepare_host_enrollment", "prepare_proxy_enrollment", "create_source_nas", "update_backup_directories", "update_backup_configuration", "create_repository")
SALT = "hfl.agent_integration.extended_operation.v1"


def restore_subscription_error(exc, *, user_id):
    if isinstance(exc, AppError):
        if exc.code == "SUBSCRIPTION.PAYMENT_CONFIRMATION_PENDING":
            return AppError(code=exc.code, status=409, title="Wait for payment confirmation before retrying the restore.",
                            meta={"next_action": "wait_for_payment_confirmation"})
        if exc.code == "SUBSCRIPTION.RESTORE_WINDOW_ENDED":
            meta = exc.meta or {}
            action = ("view_personal_subscription" if meta.get("scope") == "personal_subscription"
                      and meta.get("user_id") == user_id else "contact_repository_owner")
            return AppError(code=exc.code, status=403, title="The personal backup restore window has ended.",
                            meta={"next_action": action})


def authorized(request, action, resource):
    return drafts_ready(request) and IsOrgOperator().has_permission(request, SimpleNamespace(
        governance_org_action=action, governance_read_action=action, governance_resource_type=resource,
    ))


def adapter(kind):
    from apps.agent_integration.services import wizard_host, wizard_restore, wizard_restore_plan, wizard_backup_paths, wizard_source_nas
    if kind == "repository":
        from apps.agent_integration.services import wizard_repository
        return wizard_repository
    if kind in ("restore_plan", "restore_plan_run"):
        return wizard_restore_plan
    if kind == "source_nas":
        return wizard_source_nas
    if kind in ("backup_paths", "backup_settings"):
        return wizard_backup_paths
    return wizard_host if kind in ("host", "proxy_host") else wizard_restore


def _binding(draft, plan):
    directory_depths = plan.get("directory_depths")
    if draft.kind == "restore" and "directory_roots" in plan:
        # The destination roots remain bound. The depths authorize only the
        # exact missing components beneath each inspected ancestor.
        observations = {"directory_depths", "target_directories", "reused_ancestors", "creates_target_directories"}
        plan = {key: value for key, value in plan.items() if key not in observations}
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    binding = {"id": str(draft.pk), "key": draft.checklist_owner, "device": draft.device_id,
               "version": draft.version, "digest": digest}
    if directory_depths is not None:
        binding["restore_depths"] = directory_depths
    return binding


def _matches_binding(bound, current):
    if "restore_depths" not in current:
        return bound == current
    approved = bound.get("restore_depths")
    depths = current["restore_depths"]
    return (isinstance(approved, list) and len(approved) == len(depths)
            and all(type(old) is int and 0 <= new <= old for new, old in zip(depths, approved, strict=True))
            and {**bound, "restore_depths": depths} == current)


def preview(request, draft):
    wizard.assert_editable(draft)
    handler = adapter(draft.kind)
    if draft.kind in ("restore_plan", "restore_plan_run"):
        return handler.preview(request, draft)
    plan = handler.plan(request, draft)
    return {"checklist": plan, "confirmation_token": signing.dumps(_binding(draft, plan), salt=SALT), "confirmation_required": True}


def receipt(request, draft):
    adapter(draft.kind).check_receipt(request, draft)
    return adapter(draft.kind).receipt(request, draft)


@transaction.atomic
@sensitive_variables("nas_credentials", "repository_credentials", "result")
def submit(request, draft_id, *, version, confirmation_token, confirmed, nas_credentials=None, repository_credentials=None):
    lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.kind not in KINDS - {"restore_plan", "restore_plan_run"} or draft.version != version:
        raise wizard.DraftConflict()
    if nas_credentials is not None and draft.kind != "source_nas":
        raise wizard.DraftConflict("NAS credentials are only accepted when creating a NAS source.")
    if repository_credentials is not None and draft.kind != "repository":
        raise wizard.DraftConflict("Repository credentials are only accepted when adding a repository.")
    handler = adapter(draft.kind)
    if not handler.can(request, draft.kind):
        raise PermissionDenied("The connected account is not authorized for this operation.")
    if draft.execution_receipt:
        if draft.execution_receipt.get("operation") != confirmed:
            raise wizard.DraftConflict("The confirmed operation does not match this draft.")
        return receipt(request, draft)
    wizard.assert_editable(draft)
    plan = handler.plan(request, draft, lock=True)
    if confirmed != plan["operation"]:
        raise wizard.DraftConflict("Confirm the exact operation from the reviewed checklist.")
    try:
        bound = signing.loads(confirmation_token, salt=SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The checklist confirmation is invalid or expired.") from None
    if bound != _binding(draft, plan):
        raise wizard.DraftConflict("The draft or linked resources changed. Review and confirm a new checklist.")
    try:
        # Domain errors must roll back any partial write before returning a conflict.
        with transaction.atomic():
            if draft.kind == "source_nas":
                result = handler.execute(request, draft, plan, credentials=nas_credentials)
            elif draft.kind == "repository":
                result = handler.execute(request, draft, plan, credentials=repository_credentials)
            else:
                result = handler.execute(request, draft, plan)
    except (DjangoValidationError, AppError) as exc:
        subscription_error = restore_subscription_error(exc, user_id=request.user.pk) if draft.kind == "restore" else None
        if subscription_error is not None:
            raise subscription_error from None
        raise wizard.DraftConflict("HFL rejected the operation admission checks; no operation was accepted.") from None
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": version, "operation": confirmed, **result}
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)
