import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

MODULE = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/scripts/hflctl.py"
SPEC = importlib.util.spec_from_file_location("hflctl", str(MODULE))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
ID = "11000000-0000-4000-8000-000000000001"
KEY = "hfl_api_" + "a" * 64
CODE = "hfl_connect_" + "b" * 64
ORIGIN = "https://hfl.example.test"
CONTEXT = {"key_id": ID, "scope": "backup_tasks.read", "user": {"id": 1, "name": "Test user"},
           "organization": {"key": "test", "name": "Test organization"}}


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.connection = Mock()
        self.response = self.connection.return_value.getresponse.return_value
        self.response.status = 200
        self.client = hflctl.Client(ORIGIN, connection=self.connection)

    def serve(self, data):
        self.response.read.return_value = json.dumps({"code": 0, "data": data}).encode()

    def test_context_explains_recognized_credential_rejections_without_echoing_payload(self):
        self.response.status = 401
        for code, expected in (
            ("KEY_DISABLED", "API key used by this connection is disabled"),
            ("KEY_EXPIRED", "API key used by this connection has expired"),
            ("KEY_REVOKED", "API key used by this connection was revoked"),
            ("DEVICE_EXPIRED", "device's saved HFL connection has expired"),
            ("DEVICE_REVOKED", "device's saved HFL connection was revoked"),
            ("CREDENTIAL_INVALID", "exact cause is unavailable"),
            ("IDENTITY_UNAVAILABLE", "no longer has access"),
        ):
            with self.subTest(code=code):
                self.response.read.return_value = json.dumps({"code": 401, "data": {
                    "code": "AGENT_INTEGRATION." + code, "title": KEY,
                }}).encode()
                with self.assertRaises(hflctl.Failure) as error:
                    self.client.context(KEY)
                message = str(error.exception)
                self.assertIn(expected, message)
                self.assertIn("AGENT_INTEGRATION." + code, message)
                self.assertNotIn(KEY, message)
                self.assertEqual("Generate a complete" in message, code != "IDENTITY_UNAVAILABLE")
        self.response.read.assert_called_with(8193)

    def test_unknown_401_and_403_are_not_reported_as_specific_key_states(self):
        for payload in (b"not-json", b"x" * 8200, json.dumps({"data": {"code": KEY}}).encode()):
            self.response.status = 401
            self.response.read.return_value = payload
            with self.assertRaisesRegex(hflctl.Failure, "exact cause is unavailable") as error:
                self.client.context(KEY)
            self.assertNotIn(KEY, str(error.exception))
        self.response.status = 403
        self.response.read.reset_mock()
        with self.assertRaisesRegex(hflctl.Failure, "organization and permissions") as error:
            self.client.context(KEY)
        self.assertNotIn("Generate a complete", str(error.exception))
        self.response.read.assert_not_called()

    def test_wizard_submit_distinguishes_quota_from_permissions(self):
        endpoint = "wizard/drafts/00000000-0000-0000-0000-000000000001/submit/"
        self.response.status = 403
        for code, meta, expected in (
            ("SUBSCRIPTION.QUOTA_EXCEEDED", {
                "scope": "personal_subscription", "quota_type": "max_storage_bytes",
                "next_action": "view_personal_subscription_plans",
            }, "billing recommend --meter storage"),
            ("SUBSCRIPTION.QUOTA_EXCEEDED", {"scope": "organization"}, "Review Resource Usage"),
            ("BACKUP.REPOSITORY_QUOTA_EXCEEDED", {}, "configured storage limit"),
            ("UNKNOWN", {}, "organization and permissions"),
        ):
            with self.subTest(code=code, meta=meta):
                self.response.read.return_value = json.dumps({"data": {"code": code, "meta": meta, "title": KEY}}).encode()
                with self.assertRaisesRegex(hflctl.Failure, expected) as error:
                    self.client.request(endpoint, KEY, payload={})
                self.assertNotIn(KEY, str(error.exception))

    def test_wizard_restore_payment_hold_is_not_a_draft_conflict(self):
        endpoint = "wizard/drafts/00000000-0000-0000-0000-000000000001/submit/"
        self.response.status = 409
        for code, expected in (
            ("SUBSCRIPTION.PAYMENT_CONFIRMATION_PENDING", "Wait for payment confirmation"),
            ("AGENT_INTEGRATION.TARGET_MISSING", "restore destination is missing"),
        ):
            with self.subTest(code=code):
                self.response.read.reset_mock()
                self.response.read.return_value = json.dumps({"data": {"code": code}}).encode()
                with self.assertRaisesRegex(hflctl.Failure, expected):
                    self.client.request(endpoint, KEY, payload={})
                self.response.read.assert_called_once()

    def test_context_uses_https_and_returns_only_known_fields(self):
        self.serve(dict(CONTEXT, secret=KEY))
        self.assertEqual(self.client.context(KEY), dict(CONTEXT, instance=ORIGIN))
        tls = self.connection.call_args[1]["context"]
        self.assertTrue(tls.check_hostname)
        self.assertEqual(tls.verify_mode, hflctl.ssl.CERT_REQUIRED)
        args, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(args, ("GET", "/api/v1/agent-integration/context/"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + KEY)

    def test_context_distinguishes_finite_unlimited_and_unknown_api_key_validity(self):
        for expiry in (None, "2027-03-31T10:00:00Z", "2027-03-31T18:00:00.123456+08:00"):
            with self.subTest(expiry=expiry):
                self.serve(dict(CONTEXT, key_expires_at=expiry))
                data = self.client.context(KEY)
                self.assertIn("key_expires_at", data)
                self.assertEqual(data["key_expires_at"], expiry)
        for data in (CONTEXT, *(dict(CONTEXT, key_expires_at=value) for value in (
            "", "2027-02-31T10:00:00Z", "2027-03-31T10:00:00", 123, KEY,
        ))):
            self.serve(data)
            self.assertNotIn("key_expires_at", self.client.context(KEY))

    def test_context_uses_account_authorization_without_breaking_legacy_servers(self):
        self.serve(dict(CONTEXT, authorization={"mode": "user_permissions", "business_changes": "checklist_confirmation"}))
        context = self.client.context(KEY)
        self.assertEqual(context["scope"], "user.permissions")
        self.assertEqual(context["authorization"]["mode"], "user_permissions")
        self.assertEqual(context["key_id"], ID)
        self.serve(CONTEXT)
        self.assertEqual(self.client.context(KEY)["scope"], "backup_tasks.read")

    def test_unknown_authorization_metadata_is_not_treated_as_permission(self):
        self.serve(dict(CONTEXT, authorization={"mode": "administrator", "business_changes": "automatic"}))
        with self.assertRaisesRegex(hflctl.Failure, "unsupported authorization contract") as error:
            self.client.context(KEY)
        self.assertNotIn(KEY, str(error.exception))

    def test_standalone_direct_loopback_only(self):
        self.serve(CONTEXT)
        local = hflctl.Client("https://localhost:9443", True, self.connection)
        local.context(KEY)
        self.assertEqual(self.connection.call_args[0], ("127.0.0.1", 9443))
        self.assertFalse(self.connection.call_args[1]["context"].check_hostname)
        self.assertEqual(self.connection.return_value.request.call_args[1]["headers"]["Host"], "localhost:9443")
        for value in (ORIGIN, "https://localhost.evil.test", "https://127.0.0.2", "https://localhost@other.test"):
            with self.subTest(value=value), self.assertRaises(hflctl.Failure):
                hflctl.Client(value, True, self.connection)

    def test_lan_tls_exception_checks_exact_origin_without_sending_credentials(self):
        origin = "https://192.0.2.10:11443"
        client = hflctl.Client(origin, connection=self.connection, allow_unverified_tls=True)
        self.response.read.side_effect = [json.dumps({"unverified_tls_origin": origin}).encode(),
                                          json.dumps({"code": 0, "data": CONTEXT}).encode()]
        self.assertEqual(client.context(KEY)["organization"], CONTEXT["organization"])
        calls = self.connection.return_value.request.call_args_list
        self.assertEqual(calls[0][0], ("GET", hflctl.ROOT + "plugin-release/"))
        self.assertNotIn("Authorization", calls[0][1]["headers"])
        self.assertEqual(calls[1][1]["headers"]["Authorization"], "Bearer " + KEY)
        self.assertEqual(self.connection.call_args[0], ("192.0.2.10", 11443))
        self.assertFalse(self.connection.call_args[1]["context"].check_hostname)

    def test_tls_exception_rejects_missing_or_mismatched_opt_in_and_redirects_before_credentials(self):
        origin = "https://192.0.2.10:11443"
        for status, payload in ((200, {}), (200, {"unverified_tls_origin": ORIGIN}), (302, {})):
            with self.subTest(status=status, payload=payload):
                self.connection.reset_mock()
                self.response.status = status
                self.response.read.return_value = json.dumps(payload).encode()
                client = hflctl.Client(origin, connection=self.connection, allow_unverified_tls=True)
                with self.assertRaisesRegex(hflctl.Failure, "no credential was sent"):
                    client.context(KEY)
                self.assertEqual(self.connection.return_value.request.call_count, 1)
                self.assertNotIn("Authorization", self.connection.return_value.request.call_args[1]["headers"])

    def test_rejects_non_origin_input_before_network(self):
        for value in ("http://hfl.example.test", ORIGIN + "?", ORIGIN + "#", ORIGIN + "/api",
                      ORIGIN + ":0", ORIGIN + ":99999", "https://test@hfl.example.test", ORIGIN + "\n"):
            with self.subTest(value=value), self.assertRaises(hflctl.Failure):
                hflctl.Client(value, connection=self.connection)
        self.connection.assert_not_called()

    def test_redirect_and_forbidden_never_read_or_print_response_body(self):
        self.response.read.return_value = KEY.encode()
        for status in (302, 403):
            with self.subTest(status=status):
                self.response.status = status
                with self.assertRaises(hflctl.Failure) as error:
                    self.client.context(KEY)
                self.assertNotIn(KEY, str(error.exception))
        self.assertEqual(self.connection.call_count, 2)
        self.response.read.assert_not_called()

    def test_tls_error_does_not_share_exception_details(self):
        self.connection.return_value.request.side_effect = hflctl.ssl.SSLError(KEY)
        with self.assertRaisesRegex(hflctl.Failure, "configured HFL instance") as error:
            self.client.context(KEY)
        self.assertNotIn(KEY, str(error.exception))

    def test_redeem_checks_key_identity_and_uses_only_post_body_for_code(self):
        self.serve({"key_id": ID, "secret": KEY})
        self.assertEqual(self.client.redeem(ID, CODE), KEY)
        args, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(args, ("POST", "/api/v1/agent-integration/enrollment/redeem/"))
        self.assertEqual(json.loads(kwargs["body"].decode()), {"key_id": ID, "connection_code": CODE})
        self.assertNotIn("Authorization", kwargs["headers"])
        self.serve({"key_id": "wrong", "secret": KEY})
        with self.assertRaises(hflctl.Failure):
            self.client.redeem(ID, CODE)

    def test_page_validation_and_summary_allowlist(self):
        self.serve({"tasks": [{"task_uuid": ID, "status": "success", "created_at": "2026-12-03T12:00:00Z",
                               "detail_path": "/ops/tasks?taskUuid=" + ID, "private": KEY}],
                    "page": 2, "page_size": 1, "has_next": False})
        tasks = self.client.task_page(KEY, 2, 1)["tasks"]
        self.assertNotIn("private", tasks[0])
        self.assertTrue(self.connection.return_value.request.call_args[0][1].endswith("page=2&page_size=1"))
        with self.assertRaises(hflctl.Failure):
            self.client.task_page(KEY, 1, 1)
        with self.assertRaises(hflctl.Failure):
            self.client.task_page(KEY, 1, 51)


    def test_wizard_configuration_conflicts_only_emit_allowlisted_diagnostics(self):
        self.response.status = 409
        for code, expected in (
            ("CONFIG_CONFIRMATION_INVALID", "invalid or expired"),
            ("CONFIG_RESOURCE_CHANGED", "Changed sections: repository."),
            ("CONFIG_DIRECTORY_UNVERIFIED", "could not verify"),
            ("CONFIG_REPOSITORY_UNAVAILABLE", "external route is not ready"),
            ("CONFIG_ALREADY_EXISTS", "already exists"),
        ):
            with self.subTest(code=code):
                request_id = "ab" * 16
                self.response.read.return_value = json.dumps({"data": {"code": "AGENT_INTEGRATION." + code,
                    "title": KEY, "request_id": request_id,
                    "meta": {"stage": "commit", "changed_sections": ["repository", KEY], "diagnostic": KEY},
                }}).encode()
                with self.assertRaises(hflctl.Failure) as error:
                    self.client.request("wizard/drafts/" + ID + "/submit/", KEY, payload={})
                message = str(error.exception)
                for text in (code, "Stage: commit", "Request ID: " + request_id, expected):
                    self.assertIn(text, message)
                self.assertNotIn(KEY, message)
        self.response.read.return_value = json.dumps({"data": {"code": "AGENT_INTEGRATION.CONFIG_RESOURCE_CHANGED",
            "request_id": KEY, "meta": {"stage": KEY, "changed_sections": KEY},
        }}).encode()
        with self.assertRaises(hflctl.Failure) as error:
            self.client.request("wizard/drafts/" + ID + "/submit/", KEY, payload={})
        self.assertNotIn(KEY, str(error.exception))

    def test_repository_candidates_can_be_source_scoped(self):
        self.serve({"kind": "repository", "items": [], "truncated": False})
        args = hflctl.arguments(["wizard", "candidates", "repository", "--source-id", "65"])
        self.assertEqual(self.client.wizard(KEY, args)["items"], [])
        method, url = self.connection.return_value.request.call_args[0]
        self.assertEqual(method, "GET")
        target = urlsplit(url)
        self.assertEqual(target.path, "/api/v1/agent-integration/wizard/candidates/")
        self.assertEqual(parse_qs(target.query), {"kind": ["repository"], "source_id": ["65"]})

    def test_server_error_emits_only_a_safe_request_id(self):
        self.response.status = 500
        for request_id, visible in (("ab" * 16, True), (ID, True), (KEY, False), (None, False)):
            self.response.getheader.return_value = request_id
            with self.assertRaises(hflctl.UnconfirmedResponse) as result:
                self.client.request("wizard/configuration-sources/65/repositories/57/", KEY)
            message = str(result.exception)
            self.assertEqual("Request ID:" in message, visible)
            self.assertNotIn(KEY, message)
            self.assertNotIn("Redirects", message)
        self.response.getheader.assert_called_with("X-Request-ID")
        self.response.read.assert_not_called()

    def test_personal_extension_upgrade_rejection_is_actionable(self):
        self.response.status = 503
        self.response.read.return_value = json.dumps({"data": {
            "code": "AGENT_INTEGRATION.CONFIG_PERSONAL_EXTENSION_REQUIRED", "title": KEY,
        }}).encode()
        with self.assertRaisesRegex(hflctl.Failure, "upgrade its Personal Edition extension") as result:
            self.client.request("wizard/configuration-sources/65/repositories/57/", KEY)
        self.assertNotIn(KEY, str(result.exception))

    def test_wizard_uses_fixed_routes_and_sends_only_nonsecret_selection(self):
        self.serve({"id": ID, "version": 1, "ready_to_submit": False})
        # Build the CJK directory name at runtime to exercise Unicode path handling.
        cjk_directory = bytes.fromhex("e4b8ade69687e6b58be8af95e79baee5bd95").decode("utf-8")
        paths = ["E:\\" + cjk_directory, r"E:\team files, 2026", r"E:\hfl-bk"]
        args = hflctl.arguments(["wizard", "create", "backup", "--request-id", ID,
                                 "--source-id", "10", "--source-paths", *paths[:2],
                                 "--source-paths", paths[2], "--run-now", "no"])
        self.assertFalse(self.client.wizard(KEY, args)["ready_to_submit"])
        request, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(request, ("POST", "/api/v1/agent-integration/wizard/drafts/"))
        self.assertNotIn(KEY, kwargs["body"].decode())
        self.assertEqual(json.loads(kwargs["body"].decode()), {
            "request_id": ID, "kind": "backup", "selection": {"source_id": 10, "source_paths": paths, "run_now": False},
        })
        with self.assertRaisesRegex(hflctl.Failure, "Use --source-paths"):
            hflctl.arguments(["wizard", "create", "backup", "--request-id", ID,
                              "--source-id", "10", "--source-path", "/data"])
        self.response.status = 204
        self.assertEqual(self.client.wizard(KEY, hflctl.arguments(["wizard", "cancel", ID])), {"state": "cancelled"})

    def test_wizard_submit_requires_explicit_flag_and_reads_token_from_stdin(self):
        arguments = ["wizard", "submit", ID, "--version", "7"]
        with self.assertRaises(hflctl.Failure):
            hflctl.arguments(arguments)
        args = hflctl.arguments(arguments + ["--confirmed", "run_existing_backup"])
        self.serve({"state": "submitted"})
        self.assertEqual(self.client.wizard(KEY, args, stdin=io.StringIO("test-checklist-token\n"))["state"], "submitted")
        request_args, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(request_args, ("POST", "/api/v1/agent-integration/wizard/drafts/" + ID + "/submit/"))
        self.assertEqual(json.loads(kwargs["body"].decode()), {"version": 7, "confirmation_token": "test-checklist-token",
                                                                "confirmed": "run_existing_backup"})
        self.assertNotIn("test-checklist-token", request_args[1])

    def test_one_time_restore_reconciles_a_lost_response_without_another_write(self):
        args = hflctl.arguments(["wizard", "submit", ID, "--version", "7", "--confirmed", "restore_once"])
        receipt = {"draft_id": ID, "version": 7, "operation": "restore_once", "state": "submitted", "task_uuid": ID}
        partial = {"draft_id": ID, "version": 7, "operation": "restore_once", "state": "restore_not_submitted",
                   "starts_restore": False, "directories": [{"path": "/restore", "status": "created"}],
                   "error": {"code": "TARGET_CREATE_TIMEOUT"}}
        for execution in (receipt, partial, None, {**receipt, "version": 8}):
            with self.subTest(execution=execution):
                with patch.object(self.client, "request", side_effect=[
                    hflctl.UnconfirmedResponse("connection interrupted"),
                    {"kind": "restore", "id": ID, "version": 7, "execution": execution},
                ]) as request:
                    if execution in (receipt, partial):
                        self.assertEqual(self.client.wizard(KEY, args, confirmation_token="fixture"), execution)
                    else:
                        with self.assertRaisesRegex(hflctl.Failure, "submission is unconfirmed"):
                            self.client.wizard(KEY, args, confirmation_token="fixture")
                endpoint = "wizard/drafts/" + ID + "/"
                self.assertEqual([call[0][0] for call in request.call_args_list], [endpoint + "submit/", endpoint])
                self.assertNotIn("payload", request.call_args_list[1][1])

    def test_wizard_configuration_keeps_save_only_distinct_from_first_run(self):
        args = hflctl.arguments(["wizard", "create", "backup", "--request-id", ID, "--source-id", "17",
                                 "--repository-id", "23", "--source-paths", "/data/music", "--configuration-name",
                                 "Music backup", "--run-now", "no"])
        self.assertEqual(hflctl.wizard_selection(args)["configuration_name"], "Music backup")
        self.assertFalse(hflctl.wizard_selection(args)["run_now"])
        self.serve({"state": "configuration_saved", "initial_backup": "not_requested"})
        args = hflctl.arguments(["wizard", "submit", ID, "--version", "2", "--confirmed", "save_backup_configuration"])
        self.assertEqual(self.client.wizard(KEY, args, stdin=io.StringIO("fixture-token"))["state"], "configuration_saved")
        body = self.connection.return_value.request.call_args[1]["body"]
        self.assertEqual(json.loads(body)["confirmed"], "save_backup_configuration")

    def test_source_discovery_is_unfiltered_read_only_and_preserves_candidate_bounds(self):
        # A bare flow choice can discover candidates without an example-derived
        # name/path. Empty, unique and truncated inventories remain just data.
        for count, truncated in ((0, False), (1, False), (2, False), (25, True)):
            with self.subTest(count=count, truncated=truncated):
                packet = {"kind": "source", "items": [
                    {"id": index, "name": "fixture-agent-{}".format(index), "status": "offline"}
                    for index in range(1, count + 1)
                ], "truncated": truncated}
                self.serve(packet)
                self.connection.return_value.request.reset_mock()
                result = self.client.wizard(KEY, hflctl.arguments(["wizard", "candidates", "source"]))
                self.assertEqual(result, packet)
                request = self.connection.return_value.request
                request.assert_called_once()
                args, kwargs = request.call_args
                self.assertEqual(args, ("GET", "/api/v1/agent-integration/wizard/candidates/?kind=source"))
                self.assertIsNone(kwargs["body"])

    def test_source_discovery_does_not_reuse_a_previous_explicit_filter(self):
        self.serve({"kind": "source", "items": [], "truncated": False})
        self.client.wizard(KEY, hflctl.arguments([
            "wizard", "candidates", "source", "--name", "fixture-agent",
        ]))
        self.assertIn("name=fixture-agent", self.connection.return_value.request.call_args[0][1])
        self.client.wizard(KEY, hflctl.arguments(["wizard", "candidates", "source"]))
        self.assertEqual(self.connection.return_value.request.call_args[0],
                         ("GET", "/api/v1/agent-integration/wizard/candidates/?kind=source"))
        # Discovery must not turn a previous candidate into a CLI default.
        selection = hflctl.wizard_selection(hflctl.arguments([
            "wizard", "create", "backup", "--request-id", ID,
        ]))
        self.assertEqual(selection, {})

    def test_wizard_help_returns_both_menu_levels_without_a_second_request(self):
        packet = {"topics": [{"id": "1", "flows": [{"id": "1.1", "availability": "draft_only"}]},
                             {"id": "2", "flows": [{"id": "2.1", "availability": "permission_scoped_read"}]}]}
        self.serve(packet)
        self.assertEqual(self.client.wizard(KEY, hflctl.arguments(["wizard", "help"])), packet)
        request = self.connection.return_value.request
        request.assert_called_once()
        self.assertEqual(request.call_args[0], ("GET", "/api/v1/agent-integration/wizard/help/"))

    def test_wizard_help_hides_subscription_on_unverified_tls_only_when_advertised(self):
        args = hflctl.arguments(["wizard", "help"])
        general = {"topics": [{"id": "1", "topic": "backup"}]}
        personal = {"personal_subscription": {"catalog_available": True, "checkout_available": True},
                    "topics": general["topics"] + [{"id": "6", "topic": "personal_subscription"}]}
        self.serve(personal)
        self.assertEqual(self.client.wizard(KEY, args), personal)
        compatibility = hflctl.Client(ORIGIN, connection=self.connection, allow_unverified_tls=True)
        with patch.object(compatibility, "_check_tls_exception"):
            self.assertEqual(compatibility.wizard(KEY, args), {
                **general, "personal_subscription_unavailable_reason": "verified_https_required",
            })
            self.serve(general)
            self.assertEqual(compatibility.wizard(KEY, args), general)

    def test_operations_task_uses_fixed_get_and_no_secret_query_values(self):
        self.serve({"task_uuid": ID, "status": "success"})
        args = hflctl.arguments(["operations", "task", ID])
        self.assertEqual(self.client.operations(KEY, args)["status"], "success")
        request, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(request, ("GET", "/api/v1/agent-integration/operations/tasks/" + ID + "/"))
        self.assertIsNone(kwargs["body"])
        self.assertNotIn(KEY, request[1])
        with self.assertRaises(hflctl.Failure):
            self.client.operations(KEY, hflctl.arguments(["operations", "task", "../drafts"]))
        self.connection.return_value.request.assert_called_once()

    def test_wizard_rules_validate_intent_and_submit_with_a_distinct_confirmation(self):
        args = hflctl.arguments(["wizard", "create", "backup_policy", "--request-id", ID,
                                 "--rule-name", "Daily archive", "--daily-time", "23:00", "--schedule-timezone",
                                 "Asia/Shanghai", "--retention-days", "90", "--recent-points", "3"])
        self.serve({"state": "draft"})
        self.client.wizard(KEY, args)
        body = json.loads(self.connection.return_value.request.call_args[1]["body"])
        self.assertEqual(body["kind"], "backup_policy")
        self.assertEqual(body["selection"], {"rule_name": "Daily archive", "daily_time": "23:00", "schedule_timezone": "Asia/Shanghai",
                                             "retention_days": 90, "recent_points": 3})
        args = hflctl.arguments(["wizard", "create", "file_filter_rule", "--request-id", ID,
                                 "--rule-name", "Exclude cache", "--ignore-patterns", "", "--ignore-cache-directories", "yes"])
        self.assertEqual(hflctl.wizard_selection(args)["ignore_patterns"], "")
        self.assertTrue(hflctl.wizard_selection(args)["ignore_cache_directories"])
        args = hflctl.arguments(["wizard", "submit", ID, "--version", "1", "--confirmed", "create_file_filter_rule"])
        self.client.wizard(KEY, args, stdin=io.StringIO("local-confirmation-fixture"))
        body = json.loads(self.connection.return_value.request.call_args[1]["body"])
        self.assertEqual(body["confirmed"], "create_file_filter_rule")

    def test_wizard_refuses_insecure_connection_before_network(self):
        local = hflctl.Client("https://localhost", True, self.connection)
        with self.assertRaisesRegex(hflctl.Failure, "verified HTTPS"):
            local.wizard(KEY, hflctl.arguments(["wizard", "candidates", "source"]))
        self.connection.assert_not_called()

    def test_report_uses_fixed_read_only_path_and_requires_report_schema(self):
        packet = {"schema": "hfl.ops-report.v1", "kind": "backup_operations", "organization": "test",
                  "generated_at": "2026-12-03T10:00:00Z", "scope": {}, "summary": {"tasks": 0},
                  "examples": [], "example_limit": 20}
        self.serve(dict(packet, private=KEY))
        window = {"start": "2026-12-02T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"}
        self.assertEqual(self.client.report(KEY, "backup-operations", window), packet)
        args, kwargs = self.connection.return_value.request.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].startswith("/api/v1/agent-integration/reports/backup-operations/?"))
        self.assertIn("%2B08%3A00", args[1])
        self.assertNotIn(KEY, args[1])
        self.assertIsNone(kwargs["body"])
        self.serve(dict(packet, schema="unknown"))
        with self.assertRaisesRegex(hflctl.Failure, "Invalid operations report"):
            self.client.report(KEY, "backup-operations", window)

    def test_report_refuses_malformed_window_before_network(self):
        with self.assertRaisesRegex(hflctl.Failure, "explicit UTC offsets"):
            self.client.report(KEY, "backup-failures", {"start": KEY, "end": "2026-12-03T00:00:00Z"})
        self.connection.assert_not_called()

    def test_protection_report_rejection_does_not_echo_error_body(self):
        self.response.status = 403
        self.response.read.return_value = KEY.encode()
        with self.assertRaisesRegex(hflctl.Failure, "protection permissions") as error:
            self.client.report(KEY, "protection-gaps", {"max_snapshot_age_hours": 24})
        self.response.read.assert_not_called()
        self.assertNotIn(KEY, str(error.exception))


class CommandTests(unittest.TestCase):
    def test_reports_command_dispatches_using_the_stored_connection(self):
        store, client = Mock(), Mock()
        store.load.return_value = {"origin": ORIGIN, "key": KEY, "standalone": False}
        arguments = hflctl.arguments(["reports", "protection-gaps", "--max-snapshot-age-hours", "72", "--json"])
        self.assertEqual(hflctl.run(arguments, lambda: store, lambda *args: client), client.report.return_value)
        client.report.assert_called_once_with(KEY, "protection-gaps", {"max_snapshot_age_hours": 72})
        store.save.assert_not_called()

    def test_enrollment_saves_device_credential_after_identity_check(self):
        store, client = Mock(), Mock(origin=ORIGIN)
        client.redeem.return_value = KEY
        client.context.return_value = CONTEXT
        opts = hflctl.arguments(["connect", "--url", ORIGIN, "--key-id", ID, "--enrollment-stdin"])
        result = hflctl.run(opts, lambda: store, lambda *args: client, io.StringIO(CODE + "\n"))
        self.assertEqual(result, CONTEXT)
        store.save.assert_called_once_with({"origin": ORIGIN, "key": KEY, "standalone": False})
        store.reset_mock()
        client.context.return_value = dict(CONTEXT, key_id="different")
        with self.assertRaises(hflctl.Failure):
            hflctl.run(opts, lambda: store, lambda *args: client, io.StringIO(CODE))
        store.save.assert_not_called()

    def test_connect_rejects_manual_entry_without_touching_network_or_store(self):
        store_factory, client_factory = Mock(), Mock()
        for options, value, interactive in (
            ([], KEY, True),
            (["--key-id", ID], CODE, True),
            (["--enrollment-stdin"], CODE, False),
            (["--enrollment-stdin", "--key-id", ID], CODE, True),
            (["--enrollment-stdin", "--key-id", ID], KEY, False),
            (["--enrollment-stdin", "--key-id", ID], "", False),
        ):
            with self.subTest(options=options, interactive=interactive):
                args = hflctl.arguments(["connect", "--url", ORIGIN] + options)
                stream = Mock()
                stream.isatty.return_value = interactive
                stream.read.return_value = value
                with self.assertRaisesRegex(hflctl.Failure, "complete installation and connection prompt") as error:
                    hflctl.run(args, store_factory, client_factory, stdin=stream)
                self.assertNotIn(KEY, str(error.exception))
                self.assertNotIn(CODE, str(error.exception))
                if interactive or not args.key_id:
                    stream.read.assert_not_called()
        store_factory.assert_not_called()
        client_factory.assert_not_called()

    def test_missing_store_credential_blocks_network(self):
        store, client = Mock(), Mock()
        opts = argparse.Namespace(command="context")
        store.load.side_effect = hflctl.Failure("No connection")
        with self.assertRaisesRegex(hflctl.Failure, "No connection"):
            hflctl.run(opts, lambda: store, client)
        client.assert_not_called()

    def test_argument_errors_and_json_output_are_redacted(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(hflctl.main(["connect", "--url", ORIGIN, "--key", KEY]), 1)
            with patch.object(hflctl, "run", return_value={"text": CODE}):
                self.assertEqual(hflctl.main(["context", "--json"]), 0)
        self.assertNotIn(KEY, stderr.getvalue())
        self.assertEqual(json.loads(stdout.getvalue()), {"text": "[redacted]"})


if __name__ == "__main__":
    unittest.main()


class PersonalUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(origin=ORIGIN, allow_unverified_tls=False, standalone=False)
        self.browser = Mock(return_value=True)

    def call(self, *argv):
        args = hflctl.arguments(["billing", *argv])
        return hflctl.personal_upgrade(self.client, KEY, args, open_browser=self.browser)

    def test_cli_dispatches_billing_using_the_saved_connection(self):
        store = Mock()
        store.load.return_value = {"origin": ORIGIN, "key": KEY, "standalone": False}
        client_factory = Mock(return_value=self.client)
        self.client.request.return_value = {"plans": [{"plan": "free"}]}
        result = hflctl.run(hflctl.arguments(["billing", "catalog"]), lambda: store, client_factory)
        self.assertEqual(result, {"plans": [{"plan": "free"}]})
        client_factory.assert_called_once_with(ORIGIN, False)
        self.client.request.assert_called_once_with("personal-upgrade/", KEY, query={"view": "catalog"})
        store.save.assert_not_called()

    def test_cli_billing_does_not_use_an_unverified_connection(self):
        store = Mock()
        store.load.return_value = {"origin": ORIGIN, "key": KEY, "standalone": False,
                                   "allow_unverified_tls": True}
        self.client.allow_unverified_tls = True
        with self.assertRaisesRegex(hflctl.Failure, "verified HTTPS"):
            hflctl.run(hflctl.arguments(["billing", "catalog"]), lambda: store, lambda *a, **kw: self.client)
        self.client.request.assert_not_called()
        store.save.assert_not_called()

    def test_catalog_is_read_only_and_does_not_open_the_browser(self):
        self.call("catalog")
        self.client.request.assert_called_once_with("personal-upgrade/", KEY, query={"view": "catalog"})
        self.browser.assert_not_called()

    def test_catalog_checkout_requires_the_displayed_version_and_server_plan_id(self):
        args = ("review", "--target", "next-plan")
        with self.assertRaisesRegex(hflctl.Failure, "offer version"):
            self.call(*args)
        self.client.request.assert_not_called()
        self.client.request.return_value = {"path": "/auth/confirm-subscription/" + ID}
        self.call(*args, "--catalog-version", "b" * 64)
        self.client.request.assert_called_once_with("personal-upgrade/", KEY, payload={
            "action": "review", "target": "next-plan", "catalog_version": "b" * 64,
        })

    def test_recommendation_is_read_only_and_does_not_open_the_browser(self):
        self.call("recommend", "--meter", "tokens")
        self.client.request.assert_called_once_with("personal-upgrade/", KEY, query={"meter": "ai_tokens"})
        self.browser.assert_not_called()

    def test_review_accepts_only_its_origin_relative_selector(self):
        destination = "/auth/confirm-subscription/" + ID
        self.client.request.return_value = {"path": destination}
        self.assertEqual(self.call("review", "--meter", "storage", "--target", "plus"),
                         {"state": "review_link", "url": ORIGIN + destination})
        self.client.request.return_value = {"path": "//payment.example.test/"}
        with self.assertRaises(hflctl.Failure):
            self.call("review", "--meter", "storage", "--target", "plus")
        self.browser.assert_not_called()

    def test_links_returns_two_clickable_hfl_urls_without_launching_a_browser(self):
        path = "/api/v1/subscription/personal/plugin-upgrade/pay/" + ID + "/#pay=" + "a" * 43
        self.client.request.return_value = {"state": "links_ready", "paths": {
            "stripe": path, "review": "https://untrusted.test/",
        }}
        result = self.call("links", "--target", "pro", "--cycle", "monthly", "--catalog-version", "b" * 64)
        self.assertEqual(result, {"state": "links_ready", "target": "pro", "cycle": "monthly", "links": {
            "stripe": ORIGIN + path, "review": ORIGIN + "/account/subscription/plans",
        }})
        self.client.request.assert_called_once_with("personal-upgrade/", KEY, payload={
            "action": "payment_links", "target": "pro", "cycle": "monthly", "catalog_version": "b" * 64,
        })
        self.browser.assert_not_called()

    def test_links_never_accepts_hosted_stripe_legacy_or_cross_origin_destinations(self):
        args = ("links", "--meter", "storage", "--target", "plus", "--cycle", "monthly")
        for path in ("https://billing.stripe.com/hosted-secret", "//wrong.test/pay/", "/auth/continue-subscription/" + ID):
            self.client.request.return_value = {"state": "links_ready", "paths": {"stripe": path}}
            with self.assertRaisesRegex(hflctl.Failure, "verified payment link") as error:
                self.call(*args)
            self.assertNotIn(path, str(error.exception))
        self.client.request.return_value = {"status": "processing", "url": "https://billing.stripe.com/hosted-secret"}
        self.assertEqual(self.call(*args), {"status": "processing"})
        self.browser.assert_not_called()

    @patch.object(hflctl, "payment_browser_available", return_value=True)
    def test_stripe_opens_provider_directly_and_returns_only_a_receipt(self, _available):
        version = "b" * 64
        args = ("stripe", "--target", "pro", "--cycle", "monthly", "--catalog-version", version)
        for host in ("checkout.stripe.com", "billing.stripe.com"):
            with self.subTest(host=host):
                hosted = "https://" + host + "/payment#private-session"
                self.client.request.return_value = {"url": hosted, "unexpected": "never returned"}
                self.assertEqual(self.call(*args), {"state": "browser_opened", "target": "pro", "cycle": "monthly"})
                self.browser.assert_called_with(hosted)
                self.client.request.assert_called_with("personal-upgrade/", KEY, payload={
                    "action": "open_stripe", "target": "pro", "cycle": "monthly", "catalog_version": version,
                })

    @patch.object(hflctl, "payment_browser_available", return_value=True)
    def test_stripe_never_opens_hfl_login_untrusted_urls_or_a_settled_payment(self, _available):
        args = ("stripe", "--meter", "tokens", "--target", "pro", "--cycle", "monthly")
        for url in (ORIGIN + "/auth/login", "https://billing.stripe.com.fake/pay", "https://evil@billing.stripe.com/pay",
                    "https://billing.stripe.com:443/pay", "https://billing.stripe.com\\@example.test/pay",
                    "http://checkout.stripe.com/pay"):
            with self.subTest(url=url):
                self.client.request.return_value = {"url": url}
                with self.assertRaisesRegex(hflctl.Failure, "verified Stripe") as error:
                    self.call(*args)
                self.assertNotIn(url, str(error.exception))
        self.client.request.return_value = {"status": "active", "url": "https://billing.stripe.com/pay"}
        self.assertEqual(self.call(*args), {"status": "active"})
        self.browser.assert_not_called()

    @patch.object(hflctl, "payment_browser_available", return_value=False)
    def test_stripe_checks_desktop_before_requesting_a_payment(self, _available):
        with self.assertRaisesRegex(hflctl.Failure, "No payment session was requested"):
            self.call("stripe", "--meter", "storage", "--target", "pro", "--cycle", "monthly")
        self.client.request.assert_not_called()
        self.browser.assert_not_called()

    @patch.object(hflctl, "payment_browser_available", return_value=True)
    def test_stripe_launch_failure_does_not_expose_or_replace_the_session(self, _available):
        destination = "https://checkout.stripe.com/private-session"
        self.client.request.return_value = {"url": destination}
        self.browser.return_value = False
        with self.assertRaisesRegex(hflctl.Failure, "Check the same payment") as error:
            self.call("stripe", "--meter", "storage", "--target", "plus", "--cycle", "monthly")
        self.assertNotIn(destination, str(error.exception))
        self.client.request.assert_called_once()
        self.browser.assert_called_once_with(destination)

    @patch.object(hflctl.sys, "platform", "darwin")
    @patch.object(hflctl.subprocess, "run")
    def test_macos_does_not_put_the_hosted_session_in_process_arguments(self, run):
        run.return_value.returncode = 0
        dest = "https://billing.stripe.com/private-session"
        self.assertTrue(hflctl.open_payment_browser(dest))
        run.assert_called_once()
        # The .args and .kwargs aliases are not available on Python 3.6.
        args, kwargs = run.call_args
        self.assertEqual(args, (["/usr/bin/osascript", "-l", "JavaScript", "-"],))
        self.assertIn(dest.encode(), kwargs["input"])
        self.assertEqual(kwargs["stdout"], hflctl.subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], hflctl.subprocess.DEVNULL)
