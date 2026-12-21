import re

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.iam.org_context import require_org
from apps.iam.resource_access import (
    filter_resource_queryset,
    filter_task_queryset,
    visible_resource_refs,
)
from apps.iam.permissions_org import IsOrgAuthorizedMember, IsOrgOperator, IsOrgStaffReader
from common.extension_spi import get_authz_provider
from apps.node.models import Node
from apps.source.constants import PipelineStep
from apps.source.constants import ResourceType
from apps.source.models import SourceResource
from common.errors import AppError
from apps.source.services.internal.backup_source_directory import (
    BackupSourceDirectoryError,
    BackupSourceDirectoryCreateFailed,
    BackupSourceDirectoryForbidden,
    BackupSourceDirectoryInvalid,
    BackupSourceDirectoryNotFound,
    BackupSourceDirectoryTimeout,
    BackupSourceDirectoryUnsupported,
    DEFAULT_DIRECTORY_LIMIT,
    create_backup_source_directory,
    get_backup_source_path_info,
    list_backup_source_directories,
)
from apps.source.services.internal.backup_selectable import (
    fetch_backup_selectable_by_ids,
    list_backup_selectable_sources,
)
from apps.source.services.internal.backup_source_delete import (
    BackupSourceDeleteFailed,
    preflight_delete_backup_sources,
    queue_delete_backup_sources,
)
from apps.source.services.internal.backup_source_revert import (
    preflight_revert_backup_sources,
    revert_backup_sources,
)
from apps.protection.api.execution_access import assert_source_cleanup
from apps.source.services.internal.source_pipeline import (
    set_pipeline_steps,
)
from apps.source.services.internal.selectable_ids import parse_selectable_id
from apps.source.services.internal.source_unregister_submission import SourceUnregisterSubmissionTiming
from apps.task.models import Task
from apps.source.services.internal.step3_configurations import configuration_source_ids, visible_configurations
from apps.source.models import SourceTag, SourceTagAssignment


def _query_bool(value: object) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _agent_path_access_error_code(exc: Exception) -> str:
    """Preserve explicit access reasons; do not infer scope from legacy text."""
    error_code = getattr(exc, "agent_error_code", "")
    if error_code in {
        "PATH_OUTSIDE_USER_HOME",
        "PATH_READ_PERMISSION_DENIED",
        "PATH_PERMISSION_DENIED",
    }:
        return f"AGENT.{error_code}"
    if error_code:
        return ""
    # Compatibility for older Agents that only returned a human-readable error.
    message = str(exc).strip().lower()
    denied = any(
        marker in message
        for marker in (
            "permission denied",
            "access denied",
            "access is denied",
        )
    )
    return "AGENT.PATH_PERMISSION_DENIED" if denied else ""


def _agent_path_protected(exc: Exception) -> bool:
    return getattr(exc, "agent_error_code", "") == "AGENT_PATH_FORBIDDEN"


def _optional_query_bool(params, name: str) -> bool | None:
    if name not in params or str(params.get(name) or "").strip() == "":
        return None
    value = str(params.get(name) or "").strip().lower()
    if value not in {"1", "true", "yes", "y", "on", "0", "false", "no", "n", "off"}:
        raise ValidationError({name: "Must be a boolean value."})
    return _query_bool(value)


def _optional_positive_int(params, name: str) -> int | None:
    value = str(params.get(name) or "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValidationError({name: "Must be a positive integer."}) from exc
    if parsed <= 0:
        raise ValidationError({name: "Must be a positive integer."})
    return parsed


def _optional_positive_int_list(params, name: str, *, maximum: int = 50) -> list[int]:
    raw = str(params.get(name) or "").strip()
    if not raw:
        return []
    values = raw.split(",")
    if len(values) > maximum:
        raise ValidationError({name: f"Select at most {maximum} values."})
    parsed = []
    for value in values:
        try:
            item = int(value.strip())
        except ValueError as exc:
            raise ValidationError({name: "Must contain positive integers."}) from exc
        if item <= 0:
            raise ValidationError({name: "Must contain positive integers."})
        parsed.append(item)
    if len(set(parsed)) != len(parsed):
        raise ValidationError({name: "Values must be unique."})
    return parsed


def _optional_choice(params, name: str, choices: set[str]) -> str | None:
    value = str(params.get(name) or "").strip().lower()
    if not value:
        return None
    if value not in choices:
        raise ValidationError({name: f"Must be one of: {', '.join(sorted(choices))}."})
    return value


def _optional_text(params, name: str, *, max_length: int = 255) -> str | None:
    value = str(params.get(name) or "").strip()
    if not value:
        return None
    if len(value) > max_length:
        raise ValidationError({name: f"Must be at most {max_length} characters."})
    return value


def _selectable_refs(ids: list[str]) -> list[tuple[str, int]]:
    refs = []
    for value in ids:
        parsed = parse_selectable_id(value)
        if parsed is None:
            continue
        kind, resource_id = parsed
        if kind in {"agent", "proxy"}:
            refs.append(("node", resource_id))
        elif kind == "nas":
            refs.append(("source_resource", resource_id))
    return refs


def _assert_selectable_access(request, ids: list[str], *, action: str) -> None:
    refs = _selectable_refs(ids)
    allowed = visible_resource_refs(request, refs, action=action)
    if allowed is None:
        return
    if set(refs) != allowed:
        from rest_framework.exceptions import PermissionDenied

        raise PermissionDenied(
            "You do not have access to one or more selected resources."
        )


def _filter_selectable_results(request, results: list[dict], *, configuration_scope: bool = False) -> list[dict]:
    if configuration_scope:
        # A configuration grants its source's display context, not inventory,
        # mount settings, tags, or global counts of other configurations.
        refs = _selectable_refs([str(row["id"]) for row in results])
        inventory_refs = visible_resource_refs(request, refs, action="resource.view")
        inventory_ids = None if inventory_refs is None else {
            f"{'agent' if kind == 'node' else 'nas'}:{pk}" for kind, pk in inventory_refs
        }
        inventory_rows = [row for row in results if inventory_ids is None or row["id"] in inventory_ids]
        _filter_selectable_results(request, inventory_rows)
        inventory_ids = {row["id"] for row in inventory_rows}
        repository_refs = list({
            ("repository", int(repo["repository_id"]))
            for row in results for repo in row.get("backup_configs", {}).get("repos_preview", [])
        })
        visible_repositories = visible_resource_refs(request, repository_refs, action="resource.view")
        fields = {
            "id", "kind", "ref_id", "type", "name", "hostname", "node_name",
            "node_ip", "status", "availability", "protocol", "registered_at",
            "pipeline_step", "backup_configs", "runtime", "policies", "filters",
        }
        for row in results:
            if row["id"] not in inventory_ids:
                for key in list(row):
                    if key not in fields:
                        del row[key]
                row["tags"] = []
            for repo in row.get("backup_configs", {}).get("repos_preview", []):
                if visible_repositories is not None and ("repository", repo["repository_id"]) not in visible_repositories:
                    for key in ("used_bytes", "capacity_bytes", "last_checked_at", "health"):
                        repo.pop(key, None)
        return results
    ids = [str(row.get("id") or "") for row in results]
    refs = _selectable_refs(ids)
    allowed = visible_resource_refs(request, refs, action="resource.view")
    if allowed is not None:
        allowed_ids = {
            f"agent:{resource_id}" if resource_type == "node" else f"nas:{resource_id}"
            for resource_type, resource_id in allowed
            if resource_type in {"node", "source_resource"}
        }
        results = [row for row in results if str(row.get("id") or "") in allowed_ids]
    by_id = {str(row["id"]): row for row in results}
    for row in results:
        row["tags"] = []
    kinds = {"agent": [], "nas": []}
    for source_id in by_id:
        parsed = parse_selectable_id(source_id)
        if parsed and parsed[0] in kinds:
            kinds[parsed[0]].append(parsed[1])
    if not any(kinds.values()):
        return results
    from django.db.models import Q

    assignments = SourceTagAssignment.objects.filter(
        organization_id=require_org(request).id,
        tag__organization_id=require_org(request).id,
        tag_id__in=filter_resource_queryset(request, SourceTag.objects.all(), "source_tag", action="resource.view").values("pk"),
    ).filter(
        Q(source_kind="agent", ref_id__in=kinds["agent"])
        | Q(source_kind="nas", ref_id__in=kinds["nas"])
    ).select_related("tag").order_by("tag__name", "tag_id")
    for assignment in assignments:
        by_id[f"{assignment.source_kind}:{assignment.ref_id}"]["tags"].append(
            {
                "id": assignment.tag_id,
                "name": assignment.tag.name,
                "description": assignment.tag.description,
                "color": assignment.tag.color,
            }
        )
    return results


class ScopedSelectableView(APIView):
    """Let Group grants reach the existing per-reference checks, not old role gates."""

    def get_permissions(self):
        if get_authz_provider() is not None:
            return [IsAuthenticated(), IsOrgAuthorizedMember()]
        return super().get_permissions()


class BackupSelectableListView(ScopedSelectableView):
    """Source inventory, or a Step 3 projection of authorized configurations.

    Configuration scope never grants access to Source inventory or writes.
    Its distinct sources are authorized in SQL before count and pagination;
    expansions are restricted to the same configuration queryset.
    """

    permission_classes = [IsAuthenticated, IsOrgStaffReader]

    def get(self, request):
        org = require_org(request)
        from apps.iam.query_authorization import request_authorization

        context = request_authorization(request)
        configuration_scope = _optional_choice(
            request.query_params, "scope", {"backup_configurations"},
        ) == "backup_configurations"
        config_scope = None
        if configuration_scope:
            config_scope = visible_configurations(request, org.id)
            if request.query_params.get("step", "3") != "3":
                raise ValidationError({"step": "Configuration scope supports only step 3."})
        if context is not None and not getattr(request, "hfl_support_readonly", False):
            if not configuration_scope and not (
                context.has_action("node", "protection.source_hosts.view")
                or context.has_action("source_resource", "protection.source_nas.view")
            ):
                from rest_framework.exceptions import PermissionDenied

                raise PermissionDenied("Source viewing permission is required.")
        ids_param = (request.query_params.get("ids") or "").strip()
        expand = (request.query_params.get("expand") or "").strip() or None
        if ids_param:
            ids = [value.strip() for value in ids_param.split(",") if value.strip()]
            if config_scope is not None:
                refs = [ref for value in ids if (ref := parse_selectable_id(value))]
                allowed = set()
                for kind, query in configuration_source_ids(org.id, config_scope).items():
                    requested = [pk for source_kind, pk in refs if source_kind == kind]
                    allowed.update((kind, pk) for pk in query.filter(pk__in=requested))
                ids = [value for value in ids if parse_selectable_id(value) in allowed]
            results = fetch_backup_selectable_by_ids(
                organization_id=org.id, ids=ids, expand=expand, config_scope=config_scope,
            )
            results = _filter_selectable_results(request, results, configuration_scope=configuration_scope)
            return Response({"count": len(results), "results": results})

        page_raw = (request.query_params.get("page") or "1").strip()
        page_size_raw = (request.query_params.get("page_size") or "10").strip()
        search = _optional_text(request.query_params, "search")
        search_field = _optional_choice(
            request.query_params,
            "search_field",
            {"source_name", "source_hostname", "source_ip"},
        )
        source_name = _optional_text(request.query_params, "source_name")
        source_hostname = _optional_text(request.query_params, "source_hostname")
        source_ip = _optional_text(request.query_params, "source_ip", max_length=64)
        status_filter = _optional_text(request.query_params, "status", max_length=32)
        source_status = _optional_choice(
            request.query_params,
            "source_status",
            {
                "active",
                "error",
                "inactive",
                "offline",
                "online",
                "reconnecting",
                "remove_failed",
                "removing",
            },
        )
        availability = _optional_choice(
            request.query_params, "availability", {"online", "offline"}
        )
        running_task = _optional_choice(
            request.query_params, "running_task", {"backup", "restore"}
        )
        backup_running = _optional_query_bool(request.query_params, "backup_running")
        restore_running = _optional_query_bool(request.query_params, "restore_running")
        backup_task_status = _optional_choice(
            request.query_params,
            "backup_task_status",
            {"success", "failed", "running", "none"},
        )
        restore_task_status = _optional_choice(
            request.query_params,
            "restore_task_status",
            {"success", "failed", "running", "none"},
        )
        backup_policy_id = _optional_positive_int(
            request.query_params, "backup_policy_id"
        )
        file_filter_rule_id = _optional_positive_int(
            request.query_params, "file_filter_rule_id"
        )
        repository_id = _optional_positive_int(request.query_params, "repository_id")
        tag_id = _optional_positive_int(request.query_params, "tag_id")
        tag_ids = _optional_positive_int_list(request.query_params, "tag_ids")
        if tag_id is not None and tag_ids:
            raise ValidationError({"tag_ids": "Use either tag_id or tag_ids, not both."})
        if tag_id is not None:
            tag_ids = [tag_id]
        untagged = _optional_query_bool(request.query_params, "untagged") is True
        if configuration_scope and (tag_ids or untagged) and context is not None:
            if not getattr(request, "hfl_support_readonly", False) and not (
                context.has_action("node", "protection.source_hosts.view")
                or context.has_action("source_resource", "protection.source_nas.view")
            ):
                from rest_framework.exceptions import PermissionDenied

                raise PermissionDenied("Source viewing permission is required for tag filters.")
        visible_tags = filter_resource_queryset(request, SourceTag.objects.filter(organization=org), "source_tag", action="resource.view")
        if tag_ids and visible_tags.filter(id__in=tag_ids).count() != len(tag_ids):
            raise ValidationError({"tag_ids": "Unknown tag."})
        visible_tag_sources = None
        if (tag_ids or untagged) and context is None:
            tagged_rows = list(SourceTagAssignment.objects.filter(
                organization_id=org.id,
                tag_id__in=tag_ids if tag_ids else [],
                source_kind__in=("agent", "nas"),
            ).values_list("source_kind", "ref_id"))
            candidate_sources = set(tagged_rows)
            if untagged:
                all_tagged = set(SourceTagAssignment.objects.filter(
                    organization_id=org.id,
                    source_kind__in=("agent", "nas"),
                ).values_list("source_kind", "ref_id"))
                agent_ids = Node.objects.filter(
                    organization_id=org.id,
                    role=Node.Role.AGENT,
                    is_deleted=False,
                ).values_list("id", flat=True)
                nas_ids = SourceResource.objects.filter(
                    organization_id=org.id,
                    resource_type=ResourceType.NAS,
                    is_deleted=False,
                ).values_list("id", flat=True)
                candidate_sources |= {
                    ("agent", ref_id) for ref_id in agent_ids
                    if ("agent", ref_id) not in all_tagged
                }
                candidate_sources |= {
                    ("nas", ref_id) for ref_id in nas_ids
                    if ("nas", ref_id) not in all_tagged
                }
            refs = [
                ("node" if kind == "agent" else "source_resource", ref_id)
                for kind, ref_id in candidate_sources
            ]
            allowed = visible_resource_refs(request, refs)
            if allowed is not None:
                visible_tag_sources = {
                    "agent": [ref for kind, ref in allowed if kind == "node"],
                    "nas": [ref for kind, ref in allowed if kind == "source_resource"],
                }
        source_type = _optional_choice(request.query_params, "type", {"host", "nas"})
        exclude_param = (request.query_params.get("exclude") or "").strip()
        exclude_ids = [
            value.strip() for value in exclude_param.split(",") if value.strip()
        ]
        step_raw = (request.query_params.get("step") or "").strip()
        pipeline_step: int | None = None
        if step_raw:
            try:
                parsed_step = int(step_raw)
            except ValueError as exc:
                raise ValidationError({"step": "Must be 1, 2, or 3."}) from exc
            if parsed_step not in PipelineStep.VALID:
                raise ValidationError({"step": "Must be 1, 2, or 3."})
            pipeline_step = parsed_step
        if configuration_scope:
            pipeline_step = PipelineStep.READY

        try:
            page = max(1, int(page_raw))
        except ValueError:
            page = 1
        try:
            page_size = max(1, min(int(page_size_raw), 100))
        except ValueError:
            page_size = 10

        # SQL subqueries apply authorization before count and pagination in
        # both pipeline and legacy backends, including tag-filtered requests.
        if configuration_scope:
            visible_tag_sources = configuration_source_ids(org.id, config_scope)
            if tag_ids or untagged:
                # A tag predicate may only inspect Source metadata the actor
                # can read. Intersect both scopes in SQL before pagination.
                visible_tag_sources = {
                    "agent": filter_resource_queryset(
                        request, Node.objects.filter(pk__in=visible_tag_sources["agent"]),
                        "node", action="resource.view",
                    ).values_list("pk", flat=True),
                    "nas": filter_resource_queryset(
                        request, SourceResource.objects.filter(pk__in=visible_tag_sources["nas"]),
                        "source_resource", action="resource.view",
                    ).values_list("pk", flat=True),
                }
        elif context is not None and not getattr(request, "hfl_support_readonly", False):
            visible_tag_sources = {
                "agent": context.filter_queryset(
                    Node.objects.filter(role=Node.Role.AGENT), "node", action="resource.view",
                ).values_list("pk", flat=True),
                "nas": context.filter_queryset(
                    SourceResource.objects.filter(resource_type=ResourceType.NAS),
                    "source_resource", action="resource.view",
                ).values_list("pk", flat=True),
            }
        results, total = list_backup_selectable_sources(
            organization_id=org.id,
            page=page,
            page_size=page_size,
            search=search,
            search_field=search_field,
            source_name=source_name,
            source_hostname=source_hostname,
            source_ip=source_ip,
            status=status_filter,
            source_status=source_status,
            availability=availability,
            source_type=source_type,
            exclude_ids=exclude_ids if pipeline_step is None else None,
            pipeline_step=pipeline_step,
            running_task=running_task,
            backup_running=backup_running,
            restore_running=restore_running,
            backup_task_status=backup_task_status,
            restore_task_status=restore_task_status,
            backup_policy_id=backup_policy_id,
            file_filter_rule_id=file_filter_rule_id,
            repository_id=repository_id,
            tag_id=None,
            tag_ids=tag_ids,
            untagged=untagged,
            allowed_source_ids=visible_tag_sources,
            visible_tag_ids=visible_tags.values("pk"),
            expand=expand,
            config_scope=config_scope,
        )
        results = _filter_selectable_results(request, results, configuration_scope=configuration_scope)
        return Response(
            {"page": page, "page_size": page_size, "count": total, "results": results}
        )


class BackupSelectablePipelineView(ScopedSelectableView):
    """Advance real backup-selectable sources through protection wizard steps."""

    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        ids_raw = request.data.get("ids")
        if not isinstance(ids_raw, list):
            return Response(
                {"detail": "ids must be a list of agent:/nas: keys."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ids = [str(value).strip() for value in ids_raw if str(value).strip()]
        if not ids:
            return Response(
                {"detail": "ids must not be empty."}, status=status.HTTP_400_BAD_REQUEST
            )
        _assert_selectable_access(request, ids, action="resources.manage")

        try:
            step = int(request.data.get("step"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "step must be 1, 2, or 3."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if step not in PipelineStep.VALID:
            return Response(
                {"detail": "step must be 1, 2, or 3."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            updated = set_pipeline_steps(organization_id=org.id, ids=ids, step=step)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({"updated": updated, "step": step})


class BackupSelectablePipelineRevertView(ScopedSelectableView):
    """Revert real backup-selectable sources to an earlier protection wizard step."""

    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        ids_raw = request.data.get("ids")
        if not isinstance(ids_raw, list):
            return Response(
                {"detail": "ids must be a list of agent:/nas: keys."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ids = [str(value).strip() for value in ids_raw if str(value).strip()]
        if not ids:
            return Response(
                {"detail": "ids must not be empty."}, status=status.HTTP_400_BAD_REQUEST
            )
        _assert_selectable_access(request, ids, action="resources.manage")

        try:
            target_step = int(request.data.get("target_step"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "target_step must be 1 or 2."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if target_step not in (PipelineStep.SOURCE_POOL, PipelineStep.CONFIG):
            return Response(
                {"detail": "target_step must be 1 or 2."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if target_step == PipelineStep.CONFIG:
            assert_source_cleanup(request, ids)
        try:
            force = _query_bool(request.data.get("force"))
            updated = revert_backup_sources(
                org=org,
                ids=ids,
                target_step=target_step,
                force=force,
                user=request.user,
            )
        except BackupSourceDeleteFailed as exc:
            return Response(
                {
                    "detail": exc.message,
                    "reasons": [reason.as_dict() for reason in exc.reasons],
                    "hint": exc.hint,
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(updated)


class BackupSelectableDeletePreflightView(ScopedSelectableView):
    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        ids = _parse_id_list(request.data.get("ids"))
        if ids is None:
            return Response(
                {"detail": "ids must be a list of agent:/nas: keys."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        _assert_selectable_access(request, ids, action="resource.delete")
        assert_source_cleanup(request, ids, source_action="resource.delete")
        return Response(
            preflight_delete_backup_sources(
                organization_id=org.id,
                ids=ids,
                force=_query_bool(request.data.get("force")),
            )
        )


class BackupSelectableBulkDeleteView(ScopedSelectableView):
    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        ids = _parse_id_list(request.data.get("ids"))
        if ids is None:
            return Response(
                {"detail": "ids must be a list of agent:/nas: keys."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        timing = SourceUnregisterSubmissionTiming()
        try:
            return self._submit(request, org, ids, timing)
        finally:
            timing.log_if_slow(source_count=len(ids))

    def _submit(self, request, org, ids, timing):
        with timing.measure("authorization"):
            _assert_selectable_access(request, ids, action="resource.delete")
            assert_source_cleanup(request, ids, source_action="resource.delete")
        force = _query_bool(request.data.get("force"))
        confirmation_keyword = "FORCE DEREGISTER" if force else "DEREGISTER"
        if request.data.get("confirmation") != confirmation_keyword:
            return Response(
                {
                    "confirmation": (
                        f"Type {confirmation_keyword} exactly to confirm deregistration."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = queue_delete_backup_sources(
                org=org,
                ids=ids,
                force=force,
                user=request.user,
                timing=timing,
                idempotency_key=str(
                    request.headers.get("Idempotency-Key")
                    or request.data.get("idempotency_key")
                    or ""
                )[:96],
            )
        except BackupSourceDeleteFailed as exc:
            return Response(
                {
                    "detail": exc.message,
                    "reasons": [reason.as_dict() for reason in exc.reasons],
                    "hint": exc.hint,
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        return Response(result, status=status.HTTP_202_ACCEPTED)


class BackupSelectableDeleteReceiptView(ScopedSelectableView):
    """Read the caller's receipts without authorizing a new resource mutation."""

    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        key = request.data.get("idempotency_key")
        raw_ids = request.data.get("ids")
        ids = _parse_id_list(raw_ids) if isinstance(raw_ids, list) and len(raw_ids) <= 500 else None
        if not isinstance(key, str) or not re.fullmatch(r"source-unregister:[a-z0-9-]{1,64}", key):
            raise ValidationError({"idempotency_key": "Invalid deregistration request identifier."})
        if not ids or any(
            not re.fullmatch(r"(?:agent|nas):[0-9]{1,19}", source_id) for source_id in ids
        ):
            raise ValidationError({"ids": "Provide up to 500 valid backup source identifiers."})

        by_key = {f"{key}:{source_id}": source_id for source_id in ids}
        tasks = filter_task_queryset(
            request,
            Task.objects.filter(
                organization_id=org.id,
                task_type=Task.Type.SOURCE_UNREGISTER,
                idempotency_key__in=by_key,
                request_payload__user_id=request.user.pk,
            ),
        ).values_list("idempotency_key", "task_uuid", "status")
        return Response({
            "tasks": [
                {"source_id": by_key[task_key], "task_uuid": str(task_uuid), "status": task_status}
                for task_key, task_uuid, task_status in tasks
            ],
        })


class BackupSelectableRevertPreflightView(ScopedSelectableView):
    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        ids = _parse_id_list(request.data.get("ids"))
        if ids is None:
            return Response(
                {"detail": "ids must be a list of agent:/nas: keys."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        _assert_selectable_access(request, ids, action="resources.manage")
        try:
            target_step = int(request.data.get("target_step"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "target_step must be 1 or 2."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if target_step not in (PipelineStep.SOURCE_POOL, PipelineStep.CONFIG):
            return Response(
                {"detail": "target_step must be 1 or 2."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if target_step == PipelineStep.CONFIG:
            assert_source_cleanup(request, ids)
        return Response(
            preflight_revert_backup_sources(
                organization_id=org.id,
                ids=ids,
                target_step=target_step,
            )
        )


def _parse_id_list(raw) -> list[str] | None:
    if not isinstance(raw, list):
        return None
    ids = [str(value).strip() for value in raw if str(value).strip()]
    return ids if ids else None


class BackupSelectableDirectoryView(ScopedSelectableView):
    """Browse a backup-selectable source directory through the Agent/Proxy WSS task channel."""

    permission_classes = [IsAuthenticated, IsOrgStaffReader]

    def get(self, request):
        org = require_org(request)
        source_id = (
            request.query_params.get("source_id")
            or request.query_params.get("id")
            or ""
        ).strip()
        if not source_id:
            return Response(
                {"detail": "source_id is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        # Directory browsing is a source-resource operation.  Do not use the
        # organization inventory permission here: Personal Members can browse
        # their own Host through ``protection.source_hosts.view`` without
        # receiving Configuration > Organization Resources access.
        _assert_selectable_access(request, [source_id], action="resource.view")

        path = (request.query_params.get("path") or "").strip()
        try:
            timeout = int(request.query_params.get("timeout", "30"))
        except (TypeError, ValueError):
            timeout = 30
        timeout = max(3, min(timeout, 60))

        try:
            limit = int(request.query_params.get("limit", str(DEFAULT_DIRECTORY_LIMIT)))
        except (TypeError, ValueError):
            limit = DEFAULT_DIRECTORY_LIMIT
        limit = max(1, min(limit, 1000))
        cursor = str(request.query_params.get("cursor") or "").strip()
        include_metadata_param = request.query_params.get("include_metadata")
        include_metadata = (
            None
            if include_metadata_param is None
            else _query_bool(include_metadata_param)
        )
        restore_target = _query_bool(request.query_params.get("restore_target"))

        try:
            result = list_backup_source_directories(
                organization_id=org.id,
                source_id=source_id,
                path=path,
                wait_timeout_seconds=timeout,
                limit=limit,
                include_files=_query_bool(request.query_params.get("include_files")),
                include_metadata=include_metadata,
                cursor=cursor,
                restore_target=restore_target,
            )
        except BackupSourceDirectoryNotFound as exc:
            raise AppError(
                code="RESOURCE.NOT_FOUND",
                status=status.HTTP_404_NOT_FOUND,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryForbidden as exc:
            raise AppError(
                code="AUTH.FORBIDDEN",
                status=status.HTTP_403_FORBIDDEN,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryInvalid as exc:
            raise ValidationError({"source_id": str(exc)}) from exc
        except BackupSourceDirectoryTimeout as exc:
            raise AppError(
                code="AGENT.TIMEOUT",
                status=status.HTTP_504_GATEWAY_TIMEOUT,
                retryable=True,
                diagnostic=str(exc),
                meta={"source_id": source_id},
            ) from exc
        except BackupSourceDirectoryUnsupported as exc:
            raise AppError(
                code="AGENT.VERSION_TOO_OLD",
                status=status.HTTP_426_UPGRADE_REQUIRED,
                diagnostic=str(exc),
                meta={"source_id": source_id},
            ) from exc
        except BackupSourceDirectoryError as exc:
            if _agent_path_protected(exc):
                raise AppError(
                    code="AGENT.PATH_PROTECTED",
                    status=status.HTTP_400_BAD_REQUEST,
                    diagnostic=str(exc),
                    meta={"source_id": source_id, "path": path},
                ) from exc
            if access_code := _agent_path_access_error_code(exc):
                raise AppError(
                    code=access_code,
                    status=status.HTTP_403_FORBIDDEN,
                    diagnostic=str(exc),
                    meta={"source_id": source_id, "path": path},
                ) from exc
            raise AppError(
                code="AGENT.EXPLORER_LIST_FAILED",
                status=status.HTTP_502_BAD_GATEWAY,
                retryable=True,
                diagnostic=str(exc),
                meta={"source_id": source_id},
            ) from exc

        return Response(result)


class BackupSelectableDirectoryCreateView(ScopedSelectableView):
    """Create one child directory on the selected restore target."""

    permission_classes = [IsAuthenticated, IsOrgOperator]

    def post(self, request):
        org = require_org(request)
        source_id = str(request.data.get("source_id") or "").strip()
        parent_path = str(request.data.get("parent_path") or "").strip()
        name = str(request.data.get("name") or "")
        if not source_id:
            raise ValidationError({"source_id": "source_id is required."})
        if not parent_path:
            raise ValidationError({"parent_path": "Select a parent directory."})
        _assert_selectable_access(request, [source_id], action="resources.manage")
        try:
            result = create_backup_source_directory(
                organization_id=org.id,
                source_id=source_id,
                parent_path=parent_path,
                name=name,
            )
        except BackupSourceDirectoryNotFound as exc:
            raise AppError(
                code="RESOURCE.NOT_FOUND",
                status=status.HTTP_404_NOT_FOUND,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryForbidden as exc:
            raise AppError(
                code="AUTH.FORBIDDEN",
                status=status.HTTP_403_FORBIDDEN,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryInvalid as exc:
            raise ValidationError({"name": str(exc)}) from exc
        except BackupSourceDirectoryTimeout as exc:
            raise AppError(
                code="AGENT.TIMEOUT",
                status=status.HTTP_504_GATEWAY_TIMEOUT,
                retryable=True,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryUnsupported as exc:
            raise AppError(
                code="AGENT.VERSION_TOO_OLD",
                status=status.HTTP_426_UPGRADE_REQUIRED,
                diagnostic=str(exc),
                meta={"source_id": source_id},
            ) from exc
        except BackupSourceDirectoryCreateFailed as exc:
            error_code = exc.agent_error_code
            if error_code == "PATH_ALREADY_EXISTS":
                code, http_status = "DIRECTORY.ALREADY_EXISTS", status.HTTP_409_CONFLICT
            elif error_code == "PATH_PERMISSION_DENIED":
                code, http_status = "AGENT.PATH_PERMISSION_DENIED", status.HTTP_403_FORBIDDEN
            elif error_code == "PATH_OUTSIDE_USER_HOME":
                code, http_status = "AGENT.PATH_OUTSIDE_USER_HOME", status.HTTP_403_FORBIDDEN
            elif error_code == "PATH_READ_PERMISSION_DENIED":
                code, http_status = "AGENT.PATH_READ_PERMISSION_DENIED", status.HTTP_403_FORBIDDEN
            elif error_code == "AGENT_PATH_FORBIDDEN":
                code, http_status = "AGENT.PATH_PROTECTED", status.HTTP_400_BAD_REQUEST
            elif error_code in {"PATH_PARENT_NOT_FOUND", "PATH_PARENT_INVALID", "PATH_INVALID"}:
                code, http_status = "DIRECTORY.PARENT_INVALID", status.HTTP_400_BAD_REQUEST
            else:
                code, http_status = "DIRECTORY.CREATE_FAILED", status.HTTP_502_BAD_GATEWAY
            raise AppError(
                code=code,
                status=http_status,
                diagnostic=str(exc),
                meta={"source_id": source_id, "parent_path": parent_path},
            ) from exc
        return Response(result, status=status.HTTP_201_CREATED)


class BackupSelectablePathInfoView(ScopedSelectableView):
    """Validate a manually entered backup source path and identify file/folder type."""

    permission_classes = [IsAuthenticated, IsOrgStaffReader]

    def get(self, request):
        org = require_org(request)
        source_id = (
            request.query_params.get("source_id")
            or request.query_params.get("id")
            or ""
        ).strip()
        if not source_id:
            return Response(
                {"detail": "source_id is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        # Keep manual path validation consistent with directory browsing and
        # the source list: it is governed by the selected Host/NAS view grant,
        # not by the separate organization resource-inventory permission.
        _assert_selectable_access(request, [source_id], action="resource.view")

        path = (request.query_params.get("path") or "").strip()
        if not path:
            return Response(
                {"detail": "path is required."}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            timeout = int(request.query_params.get("timeout", "30"))
        except (TypeError, ValueError):
            timeout = 30
        timeout = max(3, min(timeout, 60))
        include_metadata_param = request.query_params.get("include_metadata")
        include_metadata = (
            None
            if include_metadata_param is None
            else _query_bool(include_metadata_param)
        )
        restore_target = _query_bool(request.query_params.get("restore_target"))

        try:
            result = get_backup_source_path_info(
                organization_id=org.id,
                source_id=source_id,
                path=path,
                wait_timeout_seconds=timeout,
                include_metadata=include_metadata,
                restore_target=restore_target,
            )
        except BackupSourceDirectoryNotFound as exc:
            raise AppError(
                code="RESOURCE.NOT_FOUND",
                status=status.HTTP_404_NOT_FOUND,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryForbidden as exc:
            raise AppError(
                code="AUTH.FORBIDDEN",
                status=status.HTTP_403_FORBIDDEN,
                diagnostic=str(exc),
            ) from exc
        except BackupSourceDirectoryInvalid as exc:
            raise ValidationError({"source_id": str(exc)}) from exc
        except BackupSourceDirectoryTimeout as exc:
            raise AppError(
                code="AGENT.TIMEOUT",
                status=status.HTTP_504_GATEWAY_TIMEOUT,
                retryable=True,
                diagnostic=str(exc),
                meta={"source_id": source_id, "path": path},
            ) from exc
        except BackupSourceDirectoryError as exc:
            if _agent_path_protected(exc):
                raise AppError(
                    code="AGENT.PATH_PROTECTED",
                    status=status.HTTP_400_BAD_REQUEST,
                    diagnostic=str(exc),
                    meta={"source_id": source_id, "path": path},
                ) from exc
            if access_code := _agent_path_access_error_code(exc):
                raise AppError(
                    code=access_code,
                    status=status.HTTP_403_FORBIDDEN,
                    diagnostic=str(exc),
                    meta={"source_id": source_id, "path": path},
                ) from exc
            raise AppError(
                code="AGENT.PATH_VALIDATE_FAILED",
                status=status.HTTP_502_BAD_GATEWAY,
                retryable=True,
                diagnostic=str(exc),
                meta={"source_id": source_id, "path": path},
            ) from exc

        return Response(result)
