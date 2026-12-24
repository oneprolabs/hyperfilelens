"""Confirmed rule creation and revision-bound edits with linked-resource checks."""

import hashlib
import json

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_backup, wizard_extended
from apps.agent_integration.services.access import drafts_ready
from apps.iam.permissions_org import IsOrgOperator
from apps.iam.query_authorization import request_authorization
from apps.iam.resource_access import record_resource_owner, assert_resource_access, filter_resource_queryset
from apps.protection import services as protection
from apps.protection.models import BackupPolicy, FileFilterRule, BackupConfig
from apps.protection.api.execution_access import assert_scheduled_policy_write, assert_backup_config_execution
from apps.protection.services.interface import normalize_ignore_patterns, normalize_retention, normalize_schedule
from common.extension_spi import get_authz_provider

RULE_KINDS = {
    "backup_policy": ("create_backup_policy", "protection.backup_policies.manage", BackupPolicy),
    "file_filter_rule": ("create_file_filter_rule", "protection.file_filters.manage", FileFilterRule),
}
OPERATIONS = tuple(spec[0] for spec in RULE_KINDS.values()) + ("update_backup_policy", "update_file_filter_rule")
SALT = "hfl.agent_integration.create_backup_rule.v1"


# Stable beginner choices; B4 is deliberately not a rule preset.
POLICY_PRESETS = {
    "B1": ("Hourly", 1, 48),
    "B2": ("Every six hours", 6, 0),
    "B3": ("Daily at 02:00", 0, 0),
}


def _preset_values(code, zone):
    _, hours, hourly_retention = POLICY_PRESETS[code]
    schedule = normalize_schedule({"enabled": True, "timezone": zone,
        **({"mode": "interval", "interval_unit": "hour", "interval_value": hours} if hours else
           {"mode": "daily", "time": "02:00"})})
    retention = normalize_retention({"enabled": True, "age_bands": True, "recent_points": 10,
        "hourly_enabled": bool(hourly_retention), "hourly_hours": hourly_retention,
        "daily_enabled": True, "daily_days": 30, "weekly_enabled": False,
        "monthly_enabled": True, "monthly_months": 12, "annual_enabled": False})
    return {"schedule": schedule, "retention": retention}


def beginner_presets(request):
    if not can_create(request, "backup_policy"):
        return []
    # Use a server-validated, explicit timezone; never derive it from chat language.
    zone = timezone.get_default_timezone_name()
    result = []
    for code, (name, _, _) in POLICY_PRESETS.items():
        card = {"code": code, "name": name, **_preset_values(code, zone)}
        revision = hashlib.sha256(json.dumps(card, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result.append({**card, "revision": revision})
    return result


def prepare_preset_selection(selection, request_id):
    code = selection["policy_preset"]
    if set(selection) != {"policy_preset", "schedule_timezone"} or code not in POLICY_PRESETS:
        raise ValidationError("Select only an available beginner preset and the displayed timezone.")
    return {**selection, "rule_name": f"HFL {POLICY_PRESETS[code][0]} ({str(request_id)})"}


def can_create(request, kind):
    if not drafts_ready(request):
        return False
    provider = get_authz_provider()
    if provider is None:
        return IsOrgOperator().has_permission(request, None)
    _, action, _ = RULE_KINDS[kind]
    context = request_authorization(request, fresh=True)
    if context is not None:
        return bool(context.has_org_action(action))
    check = getattr(provider, "has_org_action", None)
    return bool(callable(check) and check(request.user, request.auth.organization.key, action))


def can_edit(request, kind):
    _, action, _ = RULE_KINDS[kind]
    return wizard_extended.authorized(request, action, kind)


def _require(request, kind, *, editing=False):
    if not (can_edit(request, kind) if editing else can_create(request, kind)):
        raise PermissionDenied("The connected account is not authorized to create this rule.")


def _rule(kind, selection):
    if not selection.get("rule_name"):
        raise ValidationError("Provide a name for the new dedicated rule.")
    common = {"name": selection["rule_name"], "is_active": selection.get("is_active", True)}
    if kind == "file_filter_rule":
        if "ignore_patterns" not in selection:
            raise ValidationError("Provide the exclusion patterns, or explicitly select an empty pattern list.")
        size = selection.get("large_file_bytes_max", 0)
        return {**common, "ignore_patterns": normalize_ignore_patterns(selection["ignore_patterns"]),
                "ignore_cache_directories": selection.get("ignore_cache_directories", False),
                "current_filesystem_only": selection.get("current_filesystem_only", False),
                "large_file_limit_enabled": size > 0, "large_file_bytes_max": size}
    if "policy_preset" in selection:
        try:
            return {**common, **_preset_values(selection["policy_preset"], selection["schedule_timezone"]),
                    "throttling": {}, "error_handling": {}}
        except (DjangoValidationError, KeyError):
            raise ValidationError("Select an available preset and a valid IANA timezone.") from None
    required = ("daily_time", "schedule_timezone", "retention_days", "recent_points")
    if any(field not in selection for field in required):
        raise ValidationError("Provide an explicit daily time, timezone, daily retention and minimum recent recovery point count.")
    try:
        schedule = normalize_schedule({"mode": "daily", "time": selection["daily_time"],
                                       "timezone": selection["schedule_timezone"], "enabled": True})
        retention = normalize_retention({"enabled": True, "recent_points": selection["recent_points"],
                                         "daily_enabled": True, "daily_days": selection["retention_days"],
                                         "hourly_enabled": False, "weekly_enabled": False,
                                         "monthly_enabled": False, "annual_enabled": False})
    except DjangoValidationError:
        raise ValidationError("Use a valid daily time, IANA timezone and retention values.") from None
    return {**common, "schedule": schedule, "retention": retention, "throttling": {}, "error_handling": {}}


def _plan(request, draft, *, lock=False):
    wizard.assert_editable(draft)
    if draft.kind not in RULE_KINDS:
        raise wizard.DraftConflict("This draft does not create a backup rule.")
    if draft.selection.get("rule_id"):
        try:
            return _edit_plan(request, draft, lock=lock)
        except DjangoValidationError:
            raise ValidationError("Use valid schedule, timezone and rule settings.") from None
    operation, _, model = RULE_KINDS[draft.kind]
    rule = _rule(draft.kind, draft.selection)
    if model.objects.filter(organization_id=request.auth.organization_id, name=rule["name"]).exists():
        raise wizard.DraftConflict("This rule name is already in use. Reuse the existing rule or choose a different name.")
    return {"operation": operation, "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "rule": rule,
            **({"policy_preset": draft.selection["policy_preset"]} if "policy_preset" in draft.selection else {}),
            "attaches_to_configurations": False, "starts_backup": False,
            "filter_preview": "not_performed" if draft.kind == "file_filter_rule" else "not_applicable"}


def _binding(draft, plan):
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"id": str(draft.pk), "key": draft.checklist_owner, "device": draft.device_id, "version": draft.version, "digest": digest}


def preview(request, draft):
    _require(request, draft.kind, editing=bool(draft.selection.get("rule_id")))
    plan = _plan(request, draft)
    return {"checklist": plan, "confirmation_token": signing.dumps(_binding(draft, plan), salt=SALT),
            "confirmation_required": True}


def receipt(request, draft):
    result = draft.execution_receipt
    kind = "policy" if draft.kind == "backup_policy" else "filter"
    if not wizard.visible(request, kind).filter(pk=result["rule_id"]).exists():
        raise PermissionDenied("The saved rule is no longer visible.")
    if draft.selection.get("rule_id"):
        assert_resource_access(request, draft.kind, result["rule_id"], action=RULE_KINDS[draft.kind][1])
    return result


@transaction.atomic
def submit(request, draft_id, *, version, confirmation_token, confirmed):
    wizard_backup._lock_identity(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.kind not in RULE_KINDS or _operation(draft) != confirmed or draft.version != version:
        raise wizard.DraftConflict("The confirmation does not match the rule draft and version.")
    _require(request, draft.kind, editing=bool(draft.selection.get("rule_id")))
    if draft.execution_receipt:
        return receipt(request, draft)
    plan = _plan(request, draft, lock=True)
    try:
        bound = signing.loads(confirmation_token, salt=SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise wizard.DraftConflict("The rule checklist confirmation is invalid or expired.") from None
    if bound != _binding(draft, plan):
        raise wizard.DraftConflict("The rule checklist changed. Review and confirm a new checklist.")
    if draft.selection.get("rule_id"):
        kind = "policy" if draft.kind == "backup_policy" else "filter"
        row = wizard.visible(request, kind).select_for_update().get(pk=draft.selection["rule_id"])
        try:
            with transaction.atomic():
                if draft.kind == "backup_policy":
                    rule = protection.update_backup_policy(policy=row, data=plan["rule"])
                else:
                    rule = protection.update_file_filter_rule(rule=row, data=plan["rule"])
        except DjangoValidationError:
            raise wizard.DraftConflict("HFL rejected the rule update; review the settings and name.") from None
        draft.execution_receipt = {"draft_id": str(draft.pk), "version": version, "operation": confirmed,
                                   "rule_id": rule.pk, "state": "rule_updated"}
        draft.save(update_fields=["execution_receipt"])
        return receipt(request, draft)
    factory, resource = ((protection.create_backup_policy, "backup_policy") if draft.kind == "backup_policy"
                         else (protection.create_file_filter_rule, "file_filter_rule"))
    try:
        rule = factory(organization_id=request.auth.organization_id, data=plan["rule"])
    except DjangoValidationError:
        raise wizard.DraftConflict("HFL rejected the new rule. Review the rule settings and name.") from None
    record_resource_owner(organization_id=request.auth.organization_id, resource_type=resource,
                          resource_id=rule.pk, owner_id=request.user.pk)
    draft.execution_receipt = {"draft_id": str(draft.pk), "version": version, "operation": confirmed,
                               "rule_id": rule.pk, "state": "rule_saved"}
    draft.save(update_fields=["execution_receipt"])
    return draft.execution_receipt


def _operation(draft):
    return (("update_backup_policy" if draft.kind == "backup_policy" else "update_file_filter_rule")
            if draft.selection.get("rule_id") else RULE_KINDS[draft.kind][0])


def _edit_plan(request, draft, *, lock=False):
    kind = "policy" if draft.kind == "backup_policy" else "filter"
    rows = wizard.visible(request, kind).filter(pk=draft.selection["rule_id"])
    row = (rows.select_for_update() if lock else rows).first()
    if row is None:
        raise wizard.DraftConflict("The selected rule is unavailable.")
    assert_resource_access(request, draft.kind, row.pk, action=RULE_KINDS[draft.kind][1])
    fields = (("name", "is_active", "schedule", "retention", "throttling", "error_handling")
              if kind == "policy" else ("name", "is_active", "ignore_patterns", "ignore_cache_directories",
                                        "current_filesystem_only", "large_file_limit_enabled", "large_file_bytes_max"))
    before = {field: getattr(row, field) for field in fields}
    after = dict(before)
    choice = draft.selection
    if "rule_name" in choice:
        after["name"] = choice["rule_name"]
    if "is_active" in choice:
        after["is_active"] = choice["is_active"]
    if kind == "policy":
        schedule = dict(row.schedule or {})
        if "daily_time" in choice or "schedule_timezone" in choice:
            if schedule.get("mode") not in (None, "daily") and not all(k in choice for k in ("daily_time", "schedule_timezone")):
                raise ValidationError("Provide both the daily time and timezone when converting a non-daily schedule.")
            schedule.update({"mode": "daily", "time": choice.get("daily_time", schedule.get("time")),
                             "timezone": choice.get("schedule_timezone", schedule.get("timezone")), "enabled": True})
            after["schedule"] = normalize_schedule(schedule)
        retention = dict(row.retention or {})
        if "retention_days" in choice:
            retention.update(enabled=True, daily_enabled=True, daily_days=choice["retention_days"])
        if "recent_points" in choice:
            retention.update(enabled=True, recent_points=choice["recent_points"])
        if {"retention_days", "recent_points"} & choice.keys():
            after["retention"] = normalize_retention(retention)
    else:
        for field in ("ignore_patterns", "ignore_cache_directories", "current_filesystem_only"):
            if field in choice:
                after[field] = normalize_ignore_patterns(choice[field]) if field == "ignore_patterns" else choice[field]
        if "large_file_bytes_max" in choice:
            after.update(large_file_bytes_max=choice["large_file_bytes_max"], large_file_limit_enabled=choice["large_file_bytes_max"] > 0)
    if before == after:
        raise ValidationError("Provide at least one actual rule change.")
    duplicate = RULE_KINDS[draft.kind][2].objects.filter(organization_id=request.auth.organization_id, name=after["name"]).exclude(pk=row.pk)
    if duplicate.exists():
        raise wizard.DraftConflict("The rule name is already in use.")
    linked = BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                **({"backup_policy_id": row.pk} if kind == "policy" else {"file_filter_rule_id": row.pk}))
    all_ids = list(linked.order_by("pk").values_list("pk", flat=True)[:101])
    permitted = set(filter_resource_queryset(request, linked, "backup_config", action="protection.backup_configurations.manage").values_list("pk", flat=True))
    if len(all_ids) > 100 or set(all_ids) - permitted:
        raise PermissionDenied("This shared rule affects configurations outside the permitted editable scope or checklist limit.")
    if lock:
        list(linked.select_for_update().order_by("pk"))
    for config_id in all_ids:
        # A shared-rule edit may change the next scheduled job's behavior.
        assert_backup_config_execution(request, config_id)
    if kind == "policy":
        assert_scheduled_policy_write(request, row, after)
    return {"operation": _operation(draft), "draft_id": str(draft.pk), "version": draft.version,
            "organization": request.auth.organization.key, "rule_id": row.pk,
            "revision": row.updated_at.isoformat(), "before": before, "rule": after,
            "affected_configurations": [{"id": config.pk, "name": config.name, "revision": config.updated_at.isoformat()} for config in linked.order_by("pk")],
            "attaches_to_configurations": False, "starts_backup": False,
            "scheduled_effect": "Future jobs using this shared rule will use the updated values.",
            "retention_effect": "Changed retention can expire recovery points during normal retention runs; this request deletes no snapshots.",
            "filter_preview": "not_performed" if kind == "filter" else "not_applicable"}
