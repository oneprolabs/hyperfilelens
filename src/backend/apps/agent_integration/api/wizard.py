"""Account-permission endpoints for confirmed operations and scoped planning."""

import re

from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from rest_framework import serializers, status
from rest_framework.parsers import JSONParser
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.agent_integration.api.operations import allowed as operations_allowed
from apps.agent_integration.api.reports import ReportWindowSerializer
from apps.agent_integration.api.views import IntegrationReadView
from apps.agent_integration.services import wizard, wizard_backup, wizard_configuration, wizard_rules, wizard_extended, wizard_host, wizard_restore, wizard_paths, wizard_backup_paths, wizard_source_nas, wizard_repository
from apps.agent_integration.services import wizard_deletion, wizard_navigation
from apps.agent_integration.models import IntegrationOAuthGrant
from apps.agent_integration.services.access import MigrationRequired, drafts_ready
from apps.agent_integration.services.windows_console_installation import COMMAND_FORMAT as WINDOWS_COMMAND_FORMAT


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and set(data) - set(self.fields):
            raise ValidationError({"non_field_errors": ["Unexpected wizard input fields."]})
        return super().to_internal_value(data)


class CandidateQuery(StrictSerializer):
    kind = serializers.ChoiceField(choices=wizard.CANDIDATE_TYPES)
    name = serializers.CharField(required=False, max_length=200)
    source_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    snapshot_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    source_path = serializers.CharField(required=False, max_length=512, trim_whitespace=False)
    window = ReportWindowSerializer(required=False)

    def validate_source_path(self, value):
        return Selection._path(value)

    def validate(self, attrs):
        if "source_path" in attrs and not attrs.get("source_id"):
            raise ValidationError("Select a source before filtering snapshots by directory.")
        kind = attrs["kind"]
        if (kind not in ("snapshot", "restore_snapshot") and "window" in attrs
                or kind not in ("snapshot", "restore_snapshot", "restore_root") and "source_path" in attrs):
            raise ValidationError("Directory and time filters apply only to snapshots.")
        if kind == "restore_snapshot" and ("source_id" not in attrs or "name" in attrs):
            raise ValidationError("Filter one-time restore snapshots by source ID, not name.")
        if kind == "restore_root":
            if "source_id" not in attrs or "snapshot_id" not in attrs or "name" in attrs:
                raise ValidationError("Select both the restore source ID and the exact snapshot ID.")
        elif "snapshot_id" in attrs:
            raise ValidationError("Snapshot ID is only supported when listing one-time restore roots.")
        return attrs


class RestoreMapping(StrictSerializer):
    mapping_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    scope = serializers.ChoiceField(choices=("snapshot", "paths"))
    source_path = serializers.CharField(required=False, max_length=512, trim_whitespace=False)
    target_source_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    target_path = serializers.CharField(max_length=512, trim_whitespace=False)

    def validate(self, attrs):
        wizard.validate_path(attrs["target_path"])
        if attrs["scope"] == "paths":
            if not attrs.get("source_path"):
                raise ValidationError("Select an exact backed-up root for path scope.")
            wizard.validate_path(attrs["source_path"])
        elif "source_path" in attrs:
            raise ValidationError("Whole-snapshot scope must not include a source path.")
        return attrs


class Selection(StrictSerializer):
    deletion_operation = serializers.ChoiceField(choices=tuple(wizard_deletion.SPECS), required=False)
    target_ids = serializers.ListField(child=serializers.CharField(max_length=36), allow_empty=False,
                                      max_length=wizard_deletion.MAX_TARGETS, required=False)
    force = serializers.BooleanField(required=False)
    repository_name = serializers.CharField(required=False, max_length=200)
    repo_type = serializers.ChoiceField(required=False, choices=("s3", "nas", "proxy_fs"))
    s3_platform = serializers.CharField(required=False, max_length=64)
    s3_bucket = serializers.CharField(required=False, max_length=255)
    s3_bucket_mode = serializers.ChoiceField(required=False, choices=("new", "existing"))
    s3_endpoint = serializers.RegexField(r"\A(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::[0-9]{1,5})?\Z", required=False, max_length=255)
    s3_region = serializers.CharField(required=False, max_length=128)
    s3_prefix = serializers.CharField(required=False, max_length=512, allow_blank=True)
    s3_url_style = serializers.ChoiceField(required=False, choices=("auto", "path", "virtual_hosted"))
    use_tls = serializers.BooleanField(required=False)
    repository_path = serializers.CharField(required=False, max_length=1000, trim_whitespace=False)

    def validate_s3_endpoint(self, value):
        if ":" in value and not 1 <= int(value.rsplit(":", 1)[1]) <= 65535:
            raise ValidationError("Use a valid S3 endpoint port.")
        return value

    def validate_repository_path(self, value):
        return wizard.validate_path(value)

    def validate_repository_name(self, value):
        return self.validate_configuration_name(value)

    def validate_s3_prefix(self, value):
        self.validate_configuration_name(value)
        if ".." in value.replace("\\", "/").split("/"):
            raise ValidationError("Use an object prefix without parent-directory traversal.")
        return value

    validate_s3_platform = validate_repository_name
    validate_s3_bucket = validate_repository_name
    validate_s3_region = validate_repository_name
    scope = serializers.ChoiceField(required=False, choices=("snapshot", "paths"))
    # Accept the old plugin flag without persisting a snapshot policy.
    snapshot_policy = serializers.ChoiceField(required=False, choices=("latest",))
    plan_enabled = serializers.BooleanField(required=False)
    create_missing_target_directories = serializers.BooleanField(required=False)
    mappings = RestoreMapping(many=True, required=False, allow_empty=False, max_length=20)
    source_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    repository_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    policy_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    filter_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    snapshot_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    configuration_name = serializers.CharField(required=False, max_length=200)
    configuration_language = serializers.ChoiceField(required=False, choices=wizard_configuration.LEGACY_CONFIGURATION_LANGUAGES)
    source_path = serializers.CharField(required=False, max_length=512, trim_whitespace=False)
    source_paths = serializers.ListField(child=serializers.CharField(max_length=512, trim_whitespace=False),
                                         required=False, allow_empty=False, max_length=wizard_configuration.MAX_SOURCE_PATHS)
    target_path = serializers.CharField(required=False, max_length=512, trim_whitespace=False)
    beginner = serializers.BooleanField(required=False)
    run_now = serializers.BooleanField(required=False)
    clear_policy = serializers.BooleanField(required=False)
    clear_filter = serializers.BooleanField(required=False)
    continue_backup = serializers.BooleanField(required=False)
    add_paths = serializers.ListField(child=serializers.CharField(max_length=1000, trim_whitespace=False), required=False, max_length=12)
    remove_paths = serializers.ListField(child=serializers.CharField(max_length=1000, trim_whitespace=False), required=False, max_length=50)
    target_source_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    plan_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    rule_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    is_active = serializers.BooleanField(required=False)
    host_name = serializers.CharField(required=False, max_length=200)
    platform = serializers.ChoiceField(required=False, choices=("linux", "macos", "windows"))
    return_draft_id = serializers.RegexField(r"\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", required=False)
    proxy_draft_id = serializers.RegexField(r"\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", required=False)
    proxy_choice = serializers.ChoiceField(required=False, choices=("existing", "new"))
    proxy_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    source_name = serializers.CharField(required=False, max_length=200)
    nas_protocol = serializers.ChoiceField(required=False, choices=("nfs", "smb"))
    nas_server = serializers.RegexField(r"\A[A-Za-z0-9\[][A-Za-z0-9.:\[\]-]{0,252}\Z", required=False)
    nas_path = serializers.CharField(required=False, max_length=512, trim_whitespace=False)

    deployment_method = serializers.ChoiceField(required=False, choices=("manual", "local", "ssh"))
    remote_host = serializers.RegexField(r"\A[A-Za-z0-9][A-Za-z0-9.:-]{0,252}\Z", required=False)
    remote_user = serializers.RegexField(r"\A[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\Z", required=False)
    remote_port = serializers.IntegerField(required=False, min_value=1, max_value=65535)

    policy_preset = serializers.ChoiceField(choices=tuple(wizard_rules.POLICY_PRESETS), required=False)
    rule_name = serializers.CharField(required=False, max_length=128)
    daily_time = serializers.RegexField(r"\A(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z", required=False)
    schedule_timezone = serializers.RegexField(r"\A[A-Za-z0-9_+/-]+\Z", max_length=64, required=False)
    retention_days = serializers.IntegerField(required=False, min_value=1, max_value=3650)
    recent_points = serializers.IntegerField(required=False, min_value=1, max_value=10000)
    ignore_patterns = serializers.CharField(required=False, max_length=4096, allow_blank=True, trim_whitespace=False)
    ignore_cache_directories = serializers.BooleanField(required=False)
    current_filesystem_only = serializers.BooleanField(required=False)
    large_file_bytes_max = serializers.IntegerField(required=False, min_value=0, max_value=2**53 - 1)

    def validate_source_name(self, value):
        return self.validate_configuration_name(value)

    def validate_nas_path(self, value):
        value = self.validate_configuration_name(value)
        if any(part == ".." for part in value.replace("\\", "/").split("/")):
            raise ValidationError("Use a NAS path without parent-directory traversal.")
        return value

    def validate_add_paths(self, values):
        return [wizard_paths.absolute_path(value) for value in values]

    def validate_remove_paths(self, values):
        return [wizard_paths.absolute_path(value) for value in values]

    def validate_host_name(self, value):
        return self.validate_configuration_name(value)

    def validate_rule_name(self, value):
        return self.validate_configuration_name(value)

    def validate_ignore_patterns(self, value):
        if re.search(r"hfl_(?:api|connect)_[a-f0-9]{64}", value, re.I) or any(
            ord(c) < 32 and c not in "\r\n\t" or ord(c) == 127 for c in value
        ):
            raise ValidationError("Filter patterns must not contain credentials or control characters.")
        return value

    @staticmethod
    def _path(value):
        return wizard.validate_path(value)

    def validate_configuration_name(self, value):
        if any(ord(c) < 32 or ord(c) == 127 for c in value) or re.search(r"hfl_(?:api|connect)_[a-f0-9]{64}", value, re.I):
            raise ValidationError("Use a configuration name without control characters or credentials.")
        return value

    def validate_source_path(self, value):
        return self._path(value)

    def validate_source_paths(self, values):
        paths = [self._path(value) for value in values]
        wizard_configuration.validate_configuration_directories(paths)
        return paths

    def validate_target_path(self, value):
        return self._path(value)


SELECTION_FIELDS = {
    wizard_deletion.KIND: {"deletion_operation", "target_ids", "force"},
    "repository": wizard_repository.COMMON | set().union(*wizard_repository.TYPE_FIELDS.values()),
    "backup": {"source_id", "repository_id", "policy_id", "filter_id", "source_paths", "source_path", "run_now", "beginner", "configuration_name", "configuration_language"},
    "backup_paths": {"source_id", "add_paths", "remove_paths"},
    "backup_settings": {"source_id", "add_paths", "remove_paths", "policy_id", "filter_id", "clear_policy", "clear_filter", "continue_backup"},
    "restore": {"source_id", "snapshot_id", "source_path", "target_path", "target_source_id", "scope",
                "mappings", "create_missing_target_directories"},
    "restore_plan": {"source_id", "source_path", "target_path", "target_source_id", "scope", "snapshot_policy", "plan_enabled", "create_missing_target_directories", "mappings"},
    "restore_plan_run": {"source_id", "plan_id", "snapshot_id", "create_missing_target_directories"},
    "host": {"host_name", "platform", "deployment_method", "remote_host", "remote_user", "remote_port"},
    "proxy_host": {"host_name", "platform", "return_draft_id"},
    "source_nas": {"source_name", "nas_protocol", "nas_server", "nas_path", "proxy_choice", "proxy_id", "proxy_draft_id"},
    "backup_policy": {"rule_id", "is_active", "rule_name", "daily_time", "schedule_timezone", "retention_days", "recent_points", "policy_preset"},
    "file_filter_rule": {"rule_id", "is_active", "rule_name", "ignore_patterns", "ignore_cache_directories", "current_filesystem_only", "large_file_bytes_max"},
}


def check_kind(kind, selection):
    if kind == wizard_deletion.KIND:
        wizard_deletion.validate_choice(selection)
    if kind == "restore_plan" and "snapshot_id" in selection:
        raise ValidationError({"snapshot_id": "Choose a snapshot when running the saved plan."})
    if set(selection) - SELECTION_FIELDS[kind]:
        raise ValidationError("The selection contains fields for another wizard operation.")
    if {"configuration_name", "configuration_language"} <= selection.keys():
        raise ValidationError("Select automatic naming or provide a legacy name, not both.")
    if {"source_path", "source_paths"} <= selection.keys():
        raise ValidationError("Provide either source_paths or the legacy source_path.")


class CreateDraft(StrictSerializer):
    request_id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=tuple(SELECTION_FIELDS))
    selection = Selection()

    def validate(self, attrs):
        check_kind(attrs["kind"], attrs["selection"])
        return attrs


class ReviseDraft(StrictSerializer):
    version = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    selection = Selection()


class LinuxOnboarding(StrictSerializer):
    request_id = serializers.UUIDField()


class WindowsManualCommand(StrictSerializer):
    request_id = serializers.UUIDField()
    host_name = serializers.CharField(required=False, max_length=200)
    command_format = serializers.ChoiceField(choices=(WINDOWS_COMMAND_FORMAT,), required=False)

    def validate_host_name(self, value):
        return Selection().validate_host_name(value)


class WizardView(IntegrationReadView):
    parser_classes = [JSONParser]
    draft_schema_required = False

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not request.is_secure():
            raise PermissionDenied("Integration operations require HTTPS.")
        if self.draft_schema_required and not drafts_ready(request):
            raise MigrationRequired()


class WizardCandidatesView(WizardView):
    audit_action = "wizard_candidates_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/candidates/"

    def get(self, request):
        params = request.query_params.dict()
        window = {field: params.pop(field) for field in ("start", "end") if field in params}
        if window:
            params["window"] = window
        query = CandidateQuery(data=params)
        query.is_valid(raise_exception=True)
        return Response(wizard.candidates(request, **query.validated_data))


class WizardDraftView(WizardView):
    draft_schema_required = True
    http_method_names = ["post", "options"]
    audit_action = "wizard_draft_prepared"
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/"

    def post(self, request):
        form = CreateDraft(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(wizard.serialize(wizard.create(request, **form.validated_data)), status=status.HTTP_200_OK)


class WizardDraftDetailView(WizardView):
    draft_schema_required = True
    http_method_names = ["get", "head", "patch", "delete", "options"]
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/{draft_id}/"

    def initial(self, request, *args, **kwargs):
        self.audit_action = {"PATCH": "wizard_draft_revised", "DELETE": "wizard_draft_cancelled"}.get(request.method, "wizard_draft_read")
        super().initial(request, *args, **kwargs)

    def get(self, request, draft_id):
        draft = wizard.get(request, draft_id)
        data = wizard.serialize(draft)
        if data["state"] == "draft":
            wizard.validate_selection(request, draft.kind, draft.selection)
        if draft.execution_receipt:
            if draft.kind == wizard_deletion.KIND:
                data["execution"] = wizard_deletion.receipt(request, draft)
                data["state"] = data["execution"]["state"]
            elif draft.kind in wizard_extended.KINDS:
                data["execution"] = wizard_extended.receipt(request, draft)
            elif draft.kind in wizard_rules.RULE_KINDS:
                allowed = (wizard_rules.can_edit(request, draft.kind) if draft.selection.get("rule_id")
                           else wizard_rules.can_create(request, draft.kind))
                if allowed:
                    data["execution"] = wizard_rules.receipt(request, draft)
            elif "operation" in draft.execution_receipt:
                if wizard_configuration.can_configure(request):
                    data["execution"] = wizard_configuration.receipt(request, draft)
            elif wizard_backup.can_run(request):
                data["execution"] = wizard_backup.receipt(request, draft)
        return Response(data)

    def patch(self, request, draft_id):
        form = ReviseDraft(data=request.data)
        form.is_valid(raise_exception=True)
        check_kind(wizard.get(request, draft_id).kind, form.validated_data["selection"])
        return Response(wizard.serialize(wizard.revise(request, draft_id, **form.validated_data)))

    def delete(self, request, draft_id):
        wizard.cancel(request, draft_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WizardHelpView(WizardView):
    audit_action = "wizard_help_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/help/"

    def get(self, request):
        run = wizard_backup.can_run(request)
        configure = wizard_configuration.can_configure(request)
        policy = wizard_rules.can_create(request, "backup_policy")
        file_filter = wizard_rules.can_create(request, "file_filter_rule")
        operations = operations_allowed(request)
        detail = operations_allowed(request, action="operations.tasks.view")
        audit = operations_allowed(request, action="operations.audit_logs.view")
        ready = drafts_ready(request)
        deletions = wizard_deletion.capabilities(request) if ready else {}
        host_add = wizard_host.can(request)
        nas_add = wizard_source_nas.can(request)
        proxy_add = wizard_host.can(request, "proxy_host")
        deregister, resources = wizard_navigation.resource_flows(
            request, source_add=host_add or nas_add, proxy_add=proxy_add,
            repository_types={kind: wizard_navigation.availability(wizard_repository.type_allowed(request, kind))
                              for kind in wizard_repository.TYPE_FIELDS},
            policy_create=policy, policy_edit=wizard_rules.can_edit(request, "backup_policy"),
            filter_create=file_filter, filter_edit=wizard_rules.can_edit(request, "file_filter_rule"),
            deletions=deletions,
        )
        data = {"authorization": "user_permissions", "operations_ready": ready, "navigation_version": 2, "topics": [
            {"id": "1", "topic": "backup", "flows": [
                {"id": "1.1", "flow": "backup_existing", "title": "Run a backup of an already configured backup source",
                 "availability": "confirmable" if run else "draft_only", "scope": "all_configured_paths",
                 "source_candidates": "configured_source", "configuration_read": "backup-source",
                 "directory_inventory": "permission_scoped_read",
                 "directory_changes": "confirmable" if wizard_backup_paths.can(request) else "permission_denied",
                 "configuration_changes_flow": "1.4", "configuration_changes_optional": True},
                {"id": "1.2", "flow": "add_backup_source", "availability": "confirmable" if (host_add or nas_add) else "permission_denied",
                 "source_types": {"source_host": "confirmable" if host_add else "permission_denied",
                                  "source_nas": "confirmable" if nas_add else "permission_denied"},
                 "proxy_choices": ["existing", "new"], "new_proxy_flow": "1.3",
                 "installation": "command_or_authorized_execution", "deployment_methods": ["manual", "local", "ssh"],
                 "remote_authentication": "existing_keys_only", "backup_configuration": "separate_confirmation",
                 "deployment_routing": {"local": "local", "remote": {"linux": "ssh", "macos": "manual", "windows": "manual"},
                                        "explicit_manual": "manual", "same_platform_target": "ask",
                                        "method_selection_required": False},
                 "manual_command_delivery": "same_turn_after_checklist_confirmation",
                 "linux_remote_onboarding": ("manual_and_private_ssh" if not isinstance(request.auth, IntegrationOAuthGrant)
                                             else "checklist_required") if host_add else "permission_denied",
                 "windows_remote_manual_command_format": WINDOWS_COMMAND_FORMAT,
                 "windows_remote_manual_command": ("checklist_required" if isinstance(request.auth, IntegrationOAuthGrant)
                                                   else "same_turn_on_explicit_selection") if host_add else "permission_denied"},
                {"id": "1.3", "flow": "add_proxy_host", "availability": "confirmable" if proxy_add else "permission_denied",
                 "kind": "proxy_host", "installation": "private_installer_handoff", "nas_creation": "separate_confirmation"},
                {"id": "1.4", "flow": "configure_backup", "title": "Create or edit a backup configuration",
                 "availability": "confirmable" if configure or wizard_backup_paths.can(request) else "draft_only",
                 "create": "confirmable" if configure else "permission_denied",
                 "edit": "confirmable" if wizard_backup_paths.can(request) else "permission_denied",
                 "configuration_read": "configuration-source", "edit_kind": "backup_settings",
                 "create_repository_types": list(wizard_configuration.SUPPORTED_REPOSITORY_TYPES),
                 "source_scoped_repository_candidates": True,
                 "beginner_configuration": {"policy_presets": wizard_rules.beginner_presets(request) if configure else [],
                                            "without_policy": "B4", "compression": "balanced", "file_filter": None,
                                            "save": "review_binding",
                                            "save_and_run": "confirmable" if configure and run else "permission_denied"},
                 "automatic_name": True, "configuration_languages": ["en"],
                 "multiple_source_paths": {"field": "source_paths", "max_items": wizard_configuration.MAX_SOURCE_PATHS},
                 "editable_fields": ["directories", "policy_association", "filter_association"],
                 "shared_rule_edits": {"policy": "3.4", "filter": "3.5"},
                 "backup_after_edit": "fresh_checklist_and_confirmation", "source_types": ["source_host"]},
                deregister,
            ]},
            {"id": "2", "topic": "restore", "flows": [
                {"id": "2.1", "flow": "find_snapshot", "availability": "permission_scoped_read"},
                {"id": "2.2", "flow": "restore_once", "availability": "confirmable" if wizard_restore.can(request, "restore") else "permission_denied",
                 "source_candidates": "restore_source", "snapshot_candidates": "restore_snapshot", "root_candidates": "restore_root",
                 "scopes": ["snapshot", "paths"], "multiple_mappings": True,
                 "directory_creation": "opt_in_when_missing_and_confirmed", "nested_target_directories": True},
                {"id": "2.3", "flow": "restore_plan", "availability": "confirmable" if wizard_restore.can(request, "restore_plan") else "permission_denied",
                 "unit": "one_plan_per_source", "scopes": ["snapshot", "paths"], "recommended_scope": "snapshot",
                 "multiple_mappings": True, "snapshot_selection": "at_execution", "configuration_read": "restore-source",
                 "starts_restore": False, "creates_target_directories": True, "directory_creation": "opt_in_when_missing_and_confirmed",
                 "destination_checks": "live", "plan_status": True},
                {"id": "2.4", "flow": "run_restore_plan", "availability": "confirmable" if wizard_restore.can(request, "restore_plan_run") else "permission_denied",
                 "unit": "one_plan_per_source", "whole_snapshot": True,
                 "multiple_destination_groups": "same_target_agent", "snapshot_selection": "explicit",
                 "snapshot_candidates": "restore-plan-snapshots"},
            ]},
            {"id": "3", "topic": "resources_and_policies", "flows": resources},
            {"id": "4", "topic": "operations", "flows": [
                {"id": "4.1", "flow": "backup_task_status", "availability": "permission_scoped_read",
                 "restore_task_status": "permission_scoped_read" if detail else "unavailable"},
                {"id": "4.2", "flow": "diagnose_task", "availability": "permission_scoped_read" if detail else "unavailable"},
                {"id": "4.3", "flow": "check_health", "availability": "permission_scoped_read" if operations else "unavailable",
                 "alerts": "permission_scoped_read" if operations_allowed(request, action="operations.alerts.view") else "unavailable"},
            ]},
            {"id": "5", "topic": "reports", "flows": [
                {"id": "5.1", "flow": "backup_reports", "availability": "permission_scoped_read"},
                {"id": "5.2", "flow": "failure_reports", "availability": "permission_scoped_read"},
                {"id": "5.3", "flow": "protection_gaps", "availability": "permission_scoped_read"
                 if operations else "unavailable"},
                {"id": "5.4", "flow": "wizard_write_audit", "availability": "permission_scoped_read" if audit else "unavailable"},
            ]},
        ], "credential_templates": "unavailable",
            "destructive_operations": "review_and_confirm" if deletions else "unavailable",
            "deletion_operations": deletions,
        }
        if capability := wizard_navigation.personal_subscription(request):
            data["personal_subscription"] = capability
            flows = [
                {"id": "6.1", "flow": "view_personal_plan_catalog", "availability": "permission_scoped_read"},
                {"id": "6.2", "flow": "start_personal_upgrade", "availability":
                 "confirmable" if capability["checkout_available"] else "unavailable"},
                {"id": "6.3", "flow": "check_personal_upgrade_status", "availability": "permission_scoped_read"},
            ]
            data["topics"].append({"id": "6", "topic": "personal_subscription", "flows": flows})
        return Response(data)


class WizardChecklistView(WizardView):
    draft_schema_required = True
    audit_action = "wizard_checklist_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/{draft_id}/checklist/"

    def get(self, request, draft_id):
        draft = wizard.get(request, draft_id)
        if draft.kind == wizard_deletion.KIND:
            return Response(wizard_deletion.preview(request, draft))
        if draft.kind in wizard_extended.KINDS:
            return Response(wizard_extended.preview(request, draft))
        if draft.kind in wizard_rules.RULE_KINDS:
            return Response(wizard_rules.preview(request, draft))
        if draft.kind == "backup" and wizard.is_backup_configuration_selection(draft.selection):
            try:
                return Response(wizard_configuration.preview(request, draft))
            except wizard_configuration.ConfigurationConflict as exc:
                request.integration_audit_metadata = exc.audit_metadata(draft_id)
                raise
        return Response(wizard_backup.preview(request, draft_id))


class NasCredentials(StrictSerializer):
    username = serializers.CharField(max_length=256)
    password = serializers.CharField(max_length=4096, trim_whitespace=False)
    domain = serializers.CharField(max_length=256, required=False, allow_blank=True)


class RepositoryCredentials(StrictSerializer):
    access_key_id = serializers.CharField(required=False, max_length=256)
    secret_access_key = serializers.CharField(required=False, max_length=4096, trim_whitespace=False)
    session_token = serializers.CharField(required=False, max_length=4096, trim_whitespace=False)
    smb_username = serializers.CharField(required=False, max_length=256)
    smb_password = serializers.CharField(required=False, max_length=4096, trim_whitespace=False)
    smb_domain = serializers.CharField(required=False, max_length=256, allow_blank=True)


class ConfirmBackup(StrictSerializer):
    version = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    confirmation_token = serializers.CharField(max_length=1024)
    confirmed = serializers.ChoiceField(choices=("run_existing_backup", "save_backup_configuration", "create_and_run_backup", wizard_deletion.OPERATION, *wizard_rules.OPERATIONS, *wizard_extended.OPERATIONS))
    nas_credentials = NasCredentials(required=False, write_only=True)
    repository_credentials = RepositoryCredentials(required=False, write_only=True)

    def validate(self, attrs):
        if "nas_credentials" in attrs and attrs["confirmed"] != "create_source_nas":
            raise ValidationError("NAS credentials are only accepted by NAS source creation.")
        if "repository_credentials" in attrs and attrs["confirmed"] != "create_repository":
            raise ValidationError("Repository credentials are only accepted by repository creation.")
        return attrs


@method_decorator(sensitive_post_parameters("nas_credentials", "repository_credentials", "confirmation_token"), name="dispatch")
class WizardSubmitView(WizardView):
    draft_schema_required = True
    http_method_names = ["post", "options"]
    audit_action = "wizard_backup_submitted"
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/{draft_id}/submit/"

    @sensitive_variables("data", "form")
    def post(self, request, draft_id):
        form = ConfirmBackup(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        if data["confirmed"] == wizard_deletion.OPERATION:
            self.audit_action = "wizard_deletion_submitted"
            result = wizard_deletion.submit(request, draft_id, **data)
            request.integration_audit_metadata = {
                "draft_id": str(draft_id), "operation": result["operation"], "mode": result["mode"],
                "state": result["state"], "results": result["results"],
            }
            return Response(result)
        if data["confirmed"] in ("update_backup_directories", "update_backup_configuration"):
            self.audit_action = "wizard_operation_submitted"
            result = wizard_backup_paths.submit(request, draft_id, **data)
        elif data["confirmed"] in ("create_restore_plan", "run_restore_plan"):
            from apps.agent_integration.services import wizard_restore_plan
            self.audit_action = "wizard_operation_submitted"
            result = wizard_restore_plan.submit(request, draft_id, **data)
        elif data["confirmed"] == "restore_once":
            self.audit_action = "wizard_operation_submitted"
            result = wizard_restore.submit(request, draft_id, **data)
        elif data["confirmed"] in wizard_extended.OPERATIONS:
            self.audit_action = "wizard_operation_submitted"
            result = wizard_extended.submit(request, draft_id, **data)
        elif data["confirmed"] == "run_existing_backup":
            result = wizard_backup.submit(request, draft_id, version=data["version"], confirmation_token=data["confirmation_token"])
        elif data["confirmed"] in wizard_rules.OPERATIONS:
            self.audit_action = "wizard_rule_created"
            result = wizard_rules.submit(request, draft_id, **data)
        else:
            self.audit_action = "wizard_backup_configuration_submitted"
            try:
                result = wizard_configuration.submit(request, draft_id, **data)
            except wizard_configuration.ConfigurationConflict as exc:
                request.integration_audit_metadata = exc.audit_metadata(draft_id)
                raise
        request.integration_audit_metadata = {field: result[field] for field in ("draft_id", "backup_config_id", "task_uuid", "source_id", "rule_id", "restore_plan_id", "mapping_ids", "mapping_count", "plan_count", "restore_record_id", "enrollment_id", "source_resource_id", "proxy_id", "repository_id", "operation", "state", "plan_status", "creates_target_directories") if field in result}
        return Response(result)


class WizardHostInstallerView(WizardView):
    draft_schema_required = True
    audit_action = "wizard_host_installer_exported"
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/{draft_id}/host-installer/"

    def get(self, request, draft_id):
        draft = wizard.get(request, draft_id)
        if draft.kind not in ("host", "proxy_host") or not draft.execution_receipt:
            raise ValidationError("Confirm the host enrollment checklist before exporting an installer.")
        if draft.execution_receipt.get("operation") == wizard_host.WINDOWS_MANUAL_OPERATION:
            raise ValidationError("This enrollment authorizes delivery of the Windows installation command only.")
        return Response(wizard_host.installer(request, draft))


class WizardWindowsManualCommandView(WizardView):
    draft_schema_required = True
    http_method_names = ["post", "options"]
    audit_action = "wizard_windows_manual_command_issued"
    audit_endpoint = "/api/v1/agent-integration/wizard/windows-install-command/"

    @sensitive_variables("result")
    def post(self, request):
        if isinstance(request.auth, IntegrationOAuthGrant):
            raise PermissionDenied("Review and confirm a host enrollment checklist for SaaS Windows onboarding.")
        form = WindowsManualCommand(data=request.data)
        form.is_valid(raise_exception=True)
        result = wizard_host.issue_windows_manual_command(
            request, request_id=form.validated_data["request_id"], host_name=form.validated_data.get("host_name"),
        )
        request.integration_audit_metadata = {field: result[field] for field in ("draft_id", "enrollment_id", "state")}
        return Response(result)


class WizardLinuxOnboardingView(WizardView):
    draft_schema_required = True
    http_method_names = ["post", "options"]
    audit_action = "wizard_linux_onboarding_prepared"
    audit_endpoint = "/api/v1/agent-integration/wizard/linux-onboarding/"

    @sensitive_variables("result")
    def post(self, request):
        if isinstance(request.auth, IntegrationOAuthGrant):
            raise PermissionDenied("Review and confirm a host enrollment checklist for SaaS Linux onboarding.")
        form = LinuxOnboarding(data=request.data)
        form.is_valid(raise_exception=True)
        result = wizard_host.prepare_linux_onboarding(request, request_id=form.validated_data["request_id"])
        request.integration_audit_metadata = {field: result[field] for field in ("draft_id", "enrollment_id", "state")}
        return Response(result, headers={"Cache-Control": "no-store"})


class WizardHostInstallCommandView(WizardView):
    draft_schema_required = True
    audit_action = "wizard_host_install_command_revealed"
    audit_endpoint = "/api/v1/agent-integration/wizard/drafts/{draft_id}/host-install-command/"

    @sensitive_variables("result")
    def get(self, request, draft_id):
        draft = wizard.get(request, draft_id)
        if draft.kind not in ("host", "proxy_host") or not draft.execution_receipt:
            raise ValidationError("Confirm the host enrollment checklist before obtaining installation instructions.")
        result = wizard_host.install_command(request, draft)
        # Sensitive response is deliberately absent from integration audit metadata.
        return Response(result)


class WizardConfigurationSourceView(WizardView):
    audit_action = "wizard_configuration_source_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/configuration-sources/{source_id}/"

    def get(self, request, source_id):
        return Response(wizard_configuration.describe_source(request, source_id))


class WizardConfigurationRepositoryView(WizardView):
    audit_action = "wizard_configuration_repository_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/configuration-sources/{source_id}/repositories/{repository_id}/"

    def get(self, request, source_id, repository_id):
        return Response(wizard_configuration.repository_preflight(request, source_id, repository_id))


class WizardBackupSourceView(WizardView):
    audit_action = "wizard_backup_source_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/backup-sources/{source_id}/"

    def get(self, request, source_id):
        return Response(wizard_backup.describe(request, source_id))


class PathInventoryQuery(StrictSerializer):
    source_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    path = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000, trim_whitespace=False)
    limit = serializers.IntegerField(required=False, default=100, min_value=1, max_value=100)
    cursor = serializers.CharField(required=False, default="", allow_blank=True, max_length=2048, trim_whitespace=False)

    def validate_path(self, value):
        return wizard_paths.absolute_path(value, allow_empty=True)

    def validate_cursor(self, value):
        if wizard_paths.SECRET.search(value) or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValidationError("Use the opaque cursor returned by this source listing.")
        return value


class PathInventoryBatch(StrictSerializer):
    queries = serializers.ListField(child=PathInventoryQuery(), min_length=1, max_length=wizard_paths.MAX_QUERIES)


class WizardPathInventoryView(WizardView):
    http_method_names = ["post", "options"]
    audit_action = "wizard_path_inventory_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/path-inventory/"

    def post(self, request):
        form = PathInventoryBatch(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(wizard_paths.inventory(request, form.validated_data["queries"]))


class WizardRestoreSourceView(WizardView):
    audit_action = "wizard_restore_source_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/restore-sources/{source_id}/"

    def get(self, request, source_id):
        from apps.agent_integration.services.wizard_restore_plan import source_state
        return Response(source_state(request, source_id))


class RestorePlanSnapshotPage(StrictSerializer):
    page = serializers.IntegerField(min_value=1, max_value=2**31 - 1, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=25, default=20)


class WizardRestorePlanSnapshotsView(WizardView):
    audit_action = "wizard_restore_plan_snapshots_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/restore-sources/{source_id}/snapshots/"

    def get(self, request, source_id):
        from apps.agent_integration.services.wizard_restore_plan import snapshot_candidates
        form = RestorePlanSnapshotPage(data=request.query_params)
        form.is_valid(raise_exception=True)
        return Response(snapshot_candidates(request, source_id, **form.validated_data))


class WizardRepositoryOptionsView(WizardView):
    draft_schema_required = True
    audit_action = "wizard_repository_options_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/repository-options/"

    def get(self, request):
        return Response(wizard_repository.options(request))


class DeletionCandidates(StrictSerializer):
    operation = serializers.ChoiceField(choices=tuple(wizard_deletion.SPECS))
    name = serializers.CharField(required=False, max_length=200)
    offset = serializers.IntegerField(required=False, min_value=0, max_value=1000000)


class WizardDeletionCandidatesView(WizardView):
    draft_schema_required = True
    audit_action = "wizard_deletion_candidates_read"
    audit_endpoint = "/api/v1/agent-integration/wizard/deletion-candidates/"

    def get(self, request):
        form = DeletionCandidates(data=request.query_params)
        form.is_valid(raise_exception=True)
        return Response(wizard_deletion.candidates(request, **form.validated_data))
