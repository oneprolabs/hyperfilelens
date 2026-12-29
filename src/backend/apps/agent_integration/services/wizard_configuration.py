"""Create one confirmed backup configuration from existing resources."""

import json
from time import monotonic

from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.agent_integration.services import wizard, wizard_backup
from apps.agent_integration.services.access import drafts_ready
from apps.iam.backup_repository_selection import new_backup_repository_choices, validate_backup_repository_choice
from apps.iam.permissions_org import IsOrgOperator
from apps.iam.query_authorization import request_authorization
from apps.iam.resource_access import assert_resource_access
from apps.protection.api.execution_access import assert_backup_config_execution, assert_scheduled_config_write
from apps.protection.models import BackupConfig
from apps.protection.services.backup_config import _validate_directories
from apps.protection.services.backup_task import start_backup_tasks
from apps.protection.services.user_backup_config import create_user_backup_config
from apps.source.services.internal.backup_source_directory import BackupSourceDirectoryError, get_backup_source_path_info
from apps.storage.repositories.models import Credential, Repository
from apps.storage.services.internal.repository_endpoints import repository_data_endpoint
from apps.storage.services.internal.repository_workload import (
    RepositoryWorkload,
    validate_repositories_for_workload,
)
from common.errors.app_error import AppError
from common.extension_spi import get_authz_provider

MAX_SOURCE_PATHS = 100
DIRECTORY_PROBE_BUDGET_SECONDS = 100
DIRECTORY_PROBE_TIMEOUT_SECONDS = 8
SAVE = "save_backup_configuration"
SAVE_AND_RUN = "create_and_run_backup"
MANAGE = "protection.backup_configurations.manage"
SUPPORTED_REPOSITORY_TYPES = (Repository.Type.S3,)
TOKEN_SALT = "hfl.agent_integration.create_backup_configuration.v2"
# Accepted for older clients and existing drafts, but not used to name configs.
LEGACY_CONFIGURATION_LANGUAGES = ("en", "zh-hans", "es")
REVIEW_SECTIONS = ("source", "repository", "policy", "filter")


class ConfigurationConflict(AppError):
    """Safe, actionable conflicts; never return raw validation or Agent output."""

    def __init__(self, reason, stage, title, *, changed_sections=(), directory=None):
        meta = {"stage": stage}
        if changed_sections:
            meta["changed_sections"] = list(changed_sections)
        if directory is not None:
            meta["directory"] = directory
        super().__init__(code=f"AGENT_INTEGRATION.{reason}", status=409, title=title, meta=meta)

    def audit_metadata(self, draft_id):
        details = {key: value for key, value in self.meta.items() if key != "directory"}
        return {"draft_id": str(draft_id), "reason_code": self.code, **details}


def _configuration_name(choice, source):
    if "configuration_name" in choice:  # Preserve existing named drafts and older clients.
        return choice["configuration_name"]
    # Same template as the console; the wizard creates one source group at a time.
    limit = BackupConfig._meta.get_field("name").max_length
    return f"Backup-01-{source.name}"[:limit].rstrip()


def validate_configuration_directories(paths):
    try:
        validated = _validate_directories([{"path": path, "path_type": "directory"} for path in paths])
    except DjangoValidationError as exc:
        raise ValidationError("Source directories must not duplicate or overlap each other.") from exc
    if [row["path"] for row in validated] != paths:
        raise ValidationError("Use exact source directories supported by the backup configuration.")


def _existing_configuration(organization_id, source_id):
    return BackupConfig.objects.filter(organization_id=organization_id, source_type="agent", source_ref_id=source_id).exists()


def _already_configured(stage):
    return ConfigurationConflict("CONFIG_ALREADY_EXISTS", stage,
        "This Agent already has a backup configuration. Review it in flow 1.4 instead of creating another.")


def _repository_unavailable(stage):
    return ConfigurationConflict("CONFIG_REPOSITORY_UNAVAILABLE", stage,
        "The selected S3 repository is not eligible for this backup source or its external route is not ready.")


def _repository_destination_digest(repository, *, lock, stage):
    try:
        repository_data_endpoint(repository.config)
        validate_repositories_for_workload(organization_id=repository.organization_id,
            repository_ids=[repository.pk], workload=RepositoryWorkload.BACKUP_WRITE)
    except (DjangoValidationError, AppError, ValueError):
        raise _repository_unavailable(stage) from None
    credential_revision = None
    if repository.credential_id:
        credentials = Credential.objects.filter(pk=repository.credential_id, organization_id=repository.organization_id)
        if lock:
            credentials = credentials.select_for_update()
        credential_revision = credentials.values_list("updated_at", flat=True).first()
        if credential_revision is None:
            raise _repository_unavailable(stage)
    # Compare the real write target, not the repository's telemetry timestamp.
    # Legacy config may contain credentials: only the keyed digest leaves here.
    destination = {"identity": str(repository.repository_uuid), "platform": repository.s3_platform,
                   "bucket": repository.s3_bucket, "bucket_mode": repository.s3_bucket_mode,
                   "config": repository.config, "credential_id": repository.credential_id,
                   "credential_revision": credential_revision.isoformat() if credential_revision else None}
    return _digest("repository-destination", destination)



def can_configure(request):
    if not drafts_ready(request):
        return False
    provider = get_authz_provider()
    if provider is None:
        return IsOrgOperator().has_permission(request, None)
    context = request_authorization(request, fresh=True)
    if context is not None:
        return bool(context.has_org_action(MANAGE))
    gate = getattr(provider, "has_org_action", None)
    return bool(callable(gate) and gate(request.user, request.auth.organization.key, MANAGE))


def describe_source(request, source_id):
    """Choose create/edit only from an authoritative, scoped read, never a 404 guess."""
    source = wizard.visible(request, "source").filter(pk=source_id).first()
    if source is None:
        raise NotFound("The selected source is unavailable.")
    if _existing_configuration(request.auth.organization_id, source_id):
        # A hidden configuration or linked resource must fail, not be described
        # as an unconfigured source that the caller can overwrite.
        return {"mode": "edit", "flow": "1.4", **wizard_backup.describe(request, source_id)}
    return {"mode": "create", "flow": "1.4", "source": {"id": source.pk, "name": source.name,
            "status": source.status, "availability": source.availability, "os_name": source.os_name},
            "backup_config": None, "starts_backup": False, "recorded_status_only": True}


def _assert_configure(request):
    if not can_configure(request):
        raise PermissionDenied("The connected account is not authorized to create backup configurations.")


def _visible_repositories(request):
    return wizard.visible(request, "repository").filter(repo_type__in=SUPPORTED_REPOSITORY_TYPES)


def _repository_choices(request, source_id):
    return new_backup_repository_choices(request, _visible_repositories(request), source_ref=f"agent:{source_id}")


def _repository_for_source(request, source_id, repository_id, *, stage, lock=False, require_online=False):
    if lock:
        choices, owner_id = _visible_repositories(request), None
    else:
        choices, owner_id = _repository_choices(request, source_id)
    repository = wizard_backup._one(choices.filter(pk=repository_id), lock=lock)
    if not repository or repository.status != repository.Status.CREATED:
        raise _repository_unavailable(stage)
    if require_online and repository.health != Repository.Health.ONLINE:
        raise _repository_unavailable(stage)
    binding = _repository_destination_digest(repository, lock=lock, stage=stage)
    if lock:
        try:
            owner_id = validate_backup_repository_choice(request, {
                "source_type": "agent", "source_ref_id": source_id, "repository_id": repository.pk,
                "repository_endpoint_type": BackupConfig.RepositoryEndpointType.EXTERNAL,
            })
        except ValidationError:
            raise _repository_unavailable(stage) from None
    if owner_id is not None:
        # Even a transfer that leaves this binding eligible changes who will own the configuration.
        binding = _digest("personal-repository-binding", {"destination": binding, "owner_id": owner_id})
    return repository, binding, owner_id


def _assert_new_source(request, source_id):
    _assert_configure(request)
    source = wizard.visible(request, "source").filter(pk=source_id).first()
    if not source or source.availability != source.Availability.ONLINE or source.status != source.Status.ACTIVE:
        raise ConfigurationConflict("CONFIG_SOURCE_UNAVAILABLE", "checklist", "The selected Agent must be active and online.")
    if _existing_configuration(request.auth.organization_id, source.pk):
        raise _already_configured("checklist")


def repository_candidates(request, source_id):
    _assert_new_source(request, source_id)
    choices, _ = _repository_choices(request, source_id)
    return choices


def repository_preflight(request, source_id, repository_id):
    repository = repository_candidates(request, source_id).filter(pk=repository_id).first()
    if not repository:
        raise _repository_unavailable("checklist")
    if repository.status != repository.Status.CREATED:
        return {"source_id": source_id, "repository_id": repository.pk, "repository_name": repository.name,
                "status": repository.status, "health": repository.health, "ready": False,
                "validation": "initialization_pending", "live_probe_performed": False, "starts_backup": False}
    if repository.health != Repository.Health.ONLINE:
        return {"source_id": source_id, "repository_id": repository.pk, "repository_name": repository.name,
                "status": repository.status, "health": repository.health, "ready": False,
                "validation": "repository_health_not_online", "live_probe_performed": False, "starts_backup": False}
    _repository_destination_digest(repository, lock=False, stage="checklist")
    return {"source_id": source_id, "repository_id": repository.pk, "repository_name": repository.name,
            "status": repository.status, "health": repository.health, "ready": True,
            "validation": "server_backup_admission", "live_probe_performed": False, "starts_backup": False}


def _plan(request, draft, *, stage, lock=False):
    try:
        wizard.assert_editable(draft)
    except wizard.DraftConflict:
        raise ConfigurationConflict("CONFIG_DRAFT_UNAVAILABLE", stage,
            "The backup configuration draft has expired, closed, or already completed.") from None
    choice = draft.selection
    paths = choice.get("source_paths") or ([choice["source_path"]] if "source_path" in choice else [])
    if (draft.kind != "backup" or not wizard.is_backup_configuration_selection(choice)
            or not {"source_id", "repository_id", "run_now"} <= choice.keys() or not paths):
        raise ConfigurationConflict("CONFIG_SELECTION_INCOMPLETE", stage,
            "Select an Agent, exact source directory, repository and whether to run immediately.")
    source = wizard_backup._one(wizard.visible(request, "source").filter(pk=choice["source_id"]), lock=lock)
    if not source or source.availability != source.Availability.ONLINE or source.status != source.Status.ACTIVE:
        raise ConfigurationConflict("CONFIG_SOURCE_UNAVAILABLE", stage, "The selected Agent must be active and online.")
    if _existing_configuration(request.auth.organization_id, source.pk):
        raise _already_configured(stage)
    beginner = choice.get("beginner") is True
    if beginner and "filter_id" in choice:
        raise ConfigurationConflict("CONFIG_SELECTION_INCOMPLETE", stage,
            "Beginner configuration uses no custom file filter.")
    repository, repository_binding, owner_id = _repository_for_source(
        request, source.pk, choice["repository_id"], stage=stage, lock=lock, require_online=beginner)
    rules = {}
    for kind, fields in (
        ("policy", ("schedule", "retention", "throttling", "error_handling")),
        ("filter", ("ignore_patterns", "ignore_cache_directories", "large_file_limit_enabled",
                    "large_file_bytes_max", "current_filesystem_only")),
    ):
        identifier = choice.get(kind + "_id")
        if identifier is None:
            rules[kind] = None
            continue
        row = wizard_backup._one(wizard.visible(request, kind).filter(pk=identifier), lock=lock)
        if not row or not row.is_active:
            raise ConfigurationConflict("CONFIG_RESOURCE_CHANGED", stage,
                "A selected policy or filter is inactive or unavailable.", changed_sections=(kind,))
        rules[kind] = {"id": row.pk, "name": row.name,
                       **{field: getattr(row, field) for field in fields}}
    policy = rules["policy"]
    scheduled = bool(policy and (policy["schedule"] or {}).get("enabled", False))
    if scheduled or choice["run_now"]:
        wizard_backup._assert_run(request)
        assert_resource_access(request, "node", source.pk, action=wizard_backup.ACTION)
        assert_resource_access(request, "repository", repository.pk, action=wizard_backup.ACTION)
    payload = {
        "name": _configuration_name(choice, source), "source_type": "agent", "source_ref_id": source.pk,
        "repository_id": repository.pk, "repository_endpoint_type": BackupConfig.RepositoryEndpointType.EXTERNAL,
        "compression_level": BackupConfig.CompressionLevel.BALANCED,
        "backup_policy_id": choice.get("policy_id"),
        "file_filter_rule_id": choice.get("filter_id"),
        "directories": [{"path": path, "path_type": "directory"} for path in paths],
    }
    assert_scheduled_config_write(request, payload)
    plan = {
        "operation": SAVE_AND_RUN if choice["run_now"] else SAVE,
        "draft_id": str(draft.pk), "version": draft.version, "organization": request.auth.organization.key,
        "configuration_name": payload["name"],
        "source": {"id": source.pk, "name": source.name, "identity_revision": wizard_backup.source_identity(source)},
        "repository": {"id": repository.pk, "name": repository.name,
                       "endpoint_type": payload["repository_endpoint_type"]},
        "directories": paths, **rules,
        "run_now": choice["run_now"], "scheduled_backup_enabled": scheduled, "beginner": beginner,
        "compression_level": payload["compression_level"],
        "source_check": "agent_directory_probe_after_confirmation_before_create", "filter_preview": "not_performed",
        "modifies_existing_resources": False,
    }
    payload["_owner_id"] = owner_id
    return plan, payload, repository_binding


def _digest(section, value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return salted_hmac(f"{TOKEN_SALT}.{section}", encoded, algorithm="sha256").hexdigest()


def _binding(draft, plan, repository_binding):
    sections = {key: plan[key] for key in REVIEW_SECTIONS}
    sections["configuration"] = {key: value for key, value in plan.items() if key not in REVIEW_SECTIONS}
    sections["repository"] = {"display": sections["repository"], "destination": repository_binding}
    checks = {key: _digest(key, value) for key, value in sections.items()}
    return {"id": str(draft.pk), "key": draft.checklist_owner, "device": draft.device_id,
            "version": draft.version, "checks": checks}


def preview(request, draft):
    _assert_configure(request)
    plan, _, repository_binding = _plan(request, draft, stage="checklist")
    bound = _binding(draft, plan, repository_binding)
    token = signing.dumps(bound, salt=TOKEN_SALT, compress=True)
    return {"checklist": plan, "confirmation_token": token, "confirmation_required": True,
            "review_binding": _digest("review-binding", bound)}


def _invalid_confirmation(stage):
    return ConfigurationConflict("CONFIG_CONFIRMATION_INVALID", stage,
        "The backup configuration confirmation is invalid or expired. Review a fresh checklist.")


def _confirm(draft, plan, repository_binding, *, bound, version, confirmed, stage):
    expected = _binding(draft, plan, repository_binding)
    if (not isinstance(bound, dict) or set(bound) != set(expected) or draft.version != version
            or confirmed != plan["operation"] or any(bound[key] != expected[key] for key in expected if key != "checks")
            or not isinstance(bound.get("checks"), dict) or set(bound["checks"]) != set(expected["checks"])):
        raise _invalid_confirmation(stage)
    changed = tuple(key for key, digest in expected["checks"].items() if bound["checks"][key] != digest)
    if changed:
        raise ConfigurationConflict("CONFIG_RESOURCE_CHANGED", stage,
            "The reviewed backup configuration or a linked resource changed. Review a fresh checklist.",
            changed_sections=changed)


def _probe(*, org_id, source_id, path, wait_timeout_seconds):
    # The synchronous Agent request must commit its NodeTask before waiting.
    # This function runs outside the configuration write transaction.
    try:
        result = get_backup_source_path_info(organization_id=org_id, source_id=f"agent:{source_id}", path=path,
                                              wait_timeout_seconds=wait_timeout_seconds, include_metadata=False)
    except (BackupSourceDirectoryError, LookupError, OSError, DjangoValidationError, AppError):
        raise ConfigurationConflict("CONFIG_DIRECTORY_UNVERIFIED", "directory_probe",
            "The Agent could not verify the selected directory. No configuration was created.", directory=path) from None
    if (not isinstance(result, dict) or result.get("exists") is not True or result.get("is_dir") is not True
            or result.get("node_id") != source_id or result.get("path") != path):
        raise ConfigurationConflict("CONFIG_DIRECTORY_UNVERIFIED", "directory_probe",
            "The Agent did not verify the exact directory. No configuration was created.", directory=path)


def receipt(request, draft):
    result = draft.execution_receipt
    if not result or "operation" not in result or not _visible_config(request, result["backup_config_id"]):
        raise PermissionDenied("The saved configuration is no longer visible.")
    return wizard_backup.receipt(request, draft)


def _visible_config(request, config_id):
    from apps.iam.resource_access import filter_resource_queryset

    return filter_resource_queryset(request, BackupConfig.objects.filter(organization_id=request.auth.organization_id,
                                                                         pk=config_id), "backup_config", action="resource.view").exists()


def _replay(request, draft, version, confirmed):
    if draft.version != version or draft.execution_receipt.get("operation") != confirmed:
        raise ConfigurationConflict("CONFIG_DRAFT_UNAVAILABLE", "confirmation",
            "A different operation already completed for this draft.")
    return receipt(request, draft)


def submit(request, draft_id, *, version, confirmation_token, confirmed):
    _assert_configure(request)
    draft = wizard.get(request, draft_id)
    if draft.execution_receipt:
        return _replay(request, draft, version, confirmed)
    try:
        bound = signing.loads(confirmation_token, salt=TOKEN_SALT, max_age=wizard_backup.TOKEN_MAX_AGE)
    except signing.BadSignature:
        raise _invalid_confirmation("confirmation") from None
    plan, _, repository_binding = _plan(request, draft, stage="confirmation")
    _confirm(draft, plan, repository_binding, bound=bound, version=version, confirmed=confirmed, stage="confirmation")
    # Keep the synchronous probes within the CLI submit timeout, leaving time for the save.
    deadline = monotonic() + DIRECTORY_PROBE_BUDGET_SECONDS
    for path in plan["directories"]:
        remaining = int(deadline - monotonic())
        if remaining < 1:
            raise ConfigurationConflict("CONFIG_DIRECTORY_VERIFICATION_TIMEOUT", "directory_probe",
                "Directory verification did not finish in time. No configuration was created.", directory=path)
        _probe(org_id=request.auth.organization_id, source_id=plan["source"]["id"], path=path,
               wait_timeout_seconds=min(remaining, DIRECTORY_PROBE_TIMEOUT_SECONDS))
    return _commit(request, draft_id, version=version, confirmed=confirmed, bound=bound)


class _InitialRunRejected(Exception):
    def __init__(self, failure):
        self.failure = failure


def _start_once(request, draft, config):
    rejection = {"initial_backup": "rejected", "next_action": "review_and_confirm_a_run_only_draft"}
    try:
        with transaction.atomic():
            wizard_backup._assert_run(request)
            assert_backup_config_execution(request, config.pk)
            data = start_backup_tasks(organization_id=request.auth.organization_id, backup_config_ids=[config.pk],
                                      requested_by_id=request.user.pk, trigger_type="manual",
                                      idempotency_key=f"wizard-config:{draft.pk}:{draft.version}")
            row = data["results"][0] if len(data["results"]) == 1 else {}
            if row.get("status") != "created" or not row.get("task_uuid"):
                raise _InitialRunRejected(wizard_backup.backup_admission_failure(
                    row.get("error_code"), row.get("error_meta"), user_id=request.user.pk,
                ))
            return {"task_id": row["task_id"], "task_uuid": row["task_uuid"], "state": "submitted", "initial_backup": "submitted"}
    except AppError as exc:
        return {**rejection, **wizard_backup.backup_admission_failure(exc.code, exc.meta, user_id=request.user.pk)}
    except _InitialRunRejected as exc:
        return {**rejection, **exc.failure}
    except (DjangoValidationError, PermissionDenied):
        return rejection


@transaction.atomic
def _commit(request, draft_id, *, version, confirmed, bound):
    wizard_backup._lock_identity(request)
    _assert_configure(request)
    draft = wizard.get(request, draft_id, lock=True)
    if draft.execution_receipt:
        return _replay(request, draft, version, confirmed)
    plan, payload, repository_binding = _plan(request, draft, stage="commit", lock=True)
    _confirm(draft, plan, repository_binding, bound=bound, version=version, confirmed=confirmed, stage="commit")
    try:
        owner_id = payload.pop("_owner_id", None)
        config = create_user_backup_config(organization_id=request.auth.organization_id, user_id=request.user.pk,
                                           owner_id=owner_id, data=payload)
    except IntegrityError:
        if _existing_configuration(request.auth.organization_id, payload["source_ref_id"]):
            raise _already_configured("commit") from None
        raise
    except (DjangoValidationError, AppError) as exc:
        if _existing_configuration(request.auth.organization_id, payload["source_ref_id"]):
            raise _already_configured("commit") from None
        if {"repository_id", "repository_endpoint_type"} & getattr(exc, "message_dict", {}).keys():
            raise _repository_unavailable("commit") from None
        raise ConfigurationConflict("CONFIG_SAVE_REJECTED", "commit",
            "HFL rejected saving the configuration. Review the configuration prerequisites with the request ID.") from None
    result = {"draft_id": str(draft.pk), "version": version, "operation": confirmed, "backup_config_id": config.pk,
              "configuration_name": config.name, "state": "configuration_saved", "initial_backup": "not_requested"}
    if plan["run_now"]:
        result.update(_start_once(request, draft, config))
    draft.execution_receipt = result
    draft.save(update_fields=["execution_receipt"])
    return receipt(request, draft)
