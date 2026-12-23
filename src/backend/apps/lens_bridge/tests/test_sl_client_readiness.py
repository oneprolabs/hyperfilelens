"""Tests for SourceLens transport classification and business readiness."""

from unittest.mock import Mock, patch
import threading
import time

import requests
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.lens_bridge.api.views import _lens_error_response
from apps.lens_bridge.services import sl_client
from common.http.exceptions import api_exception_handler


class SourceLensClientReadinessTests(SimpleTestCase):
    def test_tracked_resume_only_decodes_the_matching_restart_required_conflict(self):
        outcome = {
            "task_id": "parent", "original_task_id": "parent", "status": "FAILURE",
            "reason": "EXECUTOR_AND_CHECKPOINT_UNAVAILABLE",
            "restart_required": True, "resumed": False,
        }
        with (
            patch.object(sl_client, "_base_url", return_value="http://lens"),
            patch.object(sl_client, "_auth_headers", return_value={}),
            patch.object(sl_client.requests, "request") as request,
        ):
            def set_conflict(body):
                response = Mock(status_code=409)
                response.json.return_value = {"code": 409, "message": "failed", "data": body}
                request.return_value = response

            set_conflict(outcome)
            self.assertEqual(sl_client.resume_managed_datasource_conversion(
                "datasource", "parent", track_dispatch=True,
            ), outcome)
            with self.assertRaises(sl_client.LensBridgeError):
                sl_client.resume_managed_datasource_conversion("datasource", "parent")
            for body in (
                {"detail": "DATASOURCE_DISABLED"},
                {**outcome, "original_task_id": "another-parent"},
                {**outcome, "resumed": True},
            ):
                with self.subTest(body=body):
                    set_conflict(body)
                    if body.get("detail") == "DATASOURCE_DISABLED":
                        self.assertEqual(
                            sl_client.resume_managed_datasource_conversion(
                                "datasource", "parent", track_dispatch=True,
                            )["reason"],
                            "DATASOURCE_DISABLED",
                        )
                    else:
                        with self.assertRaises(sl_client.LensBridgeError):
                            sl_client.resume_managed_datasource_conversion(
                                "datasource", "parent", track_dispatch=True,
                            )

    def test_exact_conversion_stop_sends_task_id_without_changing_legacy_cancel(self):
        with patch.object(sl_client, "request_json") as request:
            self.assertTrue(sl_client.cancel_managed_datasource_conversion("datasource"))
            request.assert_called_once_with("POST", "/api/lens/admin/datasources/datasource/cancel-conversion/")
            request.reset_mock()
            self.assertTrue(sl_client.cancel_managed_datasource_conversion(
                "datasource", task_id="failed-task", deadline=25.0,
            ))
            request.assert_called_once_with(
                "POST", "/api/lens/admin/datasources/datasource/cancel-conversion/",
                json_body={"task_id": "failed-task"}, deadline=25.0,
            )

    def test_status_deadline_applies_to_login_not_just_business_request(self):
        response = Mock(status_code=200)
        response.json.return_value = {"access": "test", "refresh": "test-refresh"}
        with (
            patch.object(sl_client, "_ensure_credentials"),
            patch.object(sl_client, "_base_url", return_value="http://lens"),
            patch.object(sl_client.requests, "post", return_value=response) as post,
            patch.object(sl_client, "_ADMIN_ACCESS_TOKEN"),
            patch.object(sl_client, "_ADMIN_REFRESH_TOKEN"),
            patch.object(sl_client, "_ADMIN_ACCESS_EXPIRES_AT"),
        ):
            sl_client._login(deadline=time.monotonic() + 0.5)
        self.assertGreater(post.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(post.call_args.kwargs["timeout"], 0.5)

    def test_status_deadline_bounds_wait_for_authentication_lock(self):
        lock = threading.Lock()
        lock.acquire()
        started = time.monotonic()
        try:
            with patch.object(sl_client, "_ADMIN_TOKEN_LOCK", lock):
                with self.assertRaises(sl_client.LensBridgeUnavailable):
                    sl_client._get_admin_access_token(deadline=time.monotonic() + 0.02)
        finally:
            lock.release()
        self.assertLess(time.monotonic() - started, 0.5)

    def test_401_retry_cannot_restart_an_expired_status_budget(self):
        response = Mock(status_code=401)
        with (
            patch.object(sl_client, "_base_url", return_value="http://lens"),
            patch.object(sl_client, "_auth_headers", return_value={}),
            patch.object(sl_client, "_invalidate_access_token"),
            patch.object(sl_client.requests, "request", return_value=response) as request,
            patch.object(sl_client.time, "monotonic", side_effect=[10, 12]),
        ):
            with self.assertRaises(sl_client.LensBridgeUnavailable):
                sl_client.request_json("GET", "/lensnodes/id/", deadline=11)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["timeout"], 1)
        response.close.assert_called_once()

    def test_retryable_status_survives_hfl_api_boundary(self) -> None:
        response = _lens_error_response(sl_client.LensBridgeUnavailable())

        self.assertEqual(response.status_code, 503)

    def test_remote_application_error_remains_bad_gateway(self) -> None:
        error = sl_client.LensBridgeError("not found")
        error.status_code = 404

        response = _lens_error_response(error)

        self.assertEqual(response.status_code, 502)

    def test_source_validation_reason_survives_hfl_problem_details(self) -> None:
        error = sl_client.LensBridgeError(
            "ATTACHMENT_DIMENSIONS_TOO_LARGE"
        )
        error.status_code = 400

        response = api_exception_handler(error, {})

        self.assertIsNotNone(response)
        self.assertEqual(
            response.data["data"]["meta"]["diagnostic"],
            "ATTACHMENT_DIMENSIONS_TOO_LARGE",
        )

    def test_remote_server_error_is_retryable_and_sanitized(self) -> None:
        response = Mock(status_code=503, content=b"provider api_key=must-not-leak")

        with self.assertRaises(sl_client.LensBridgeUnavailable) as raised:
            sl_client._raise_for_response(response)

        self.assertNotIn("must-not-leak", str(raised.exception))

    def test_protected_delete_conflict_is_not_retryable_outage(self) -> None:
        response = Mock(
            status_code=500,
            content=(
                b"ProtectedError: Cannot delete some instances of model "
                b"'DataSource' because they are referenced through protected "
                b"foreign keys: 'AssistantDataSourceBinding.datasource'."
            ),
            text=(
                "ProtectedError: Cannot delete some instances of model "
                "'DataSource' because they are referenced through protected "
                "foreign keys: 'AssistantDataSourceBinding.datasource'."
            ),
        )

        with self.assertRaises(sl_client.LensBridgeError) as raised:
            sl_client._raise_for_response(response)

        self.assertNotIsInstance(raised.exception, sl_client.LensBridgeUnavailable)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("protected references", str(raised.exception))

    def test_remote_rate_limit_is_retryable(self) -> None:
        response = Mock(status_code=429, content=b"rate limited")

        with self.assertRaises(sl_client.LensBridgeUnavailable):
            sl_client._raise_for_response(response)

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_failed_stream_response_is_closed(
        self,
        get,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(status_code=503, content=b"unavailable")
        get.return_value = response

        with self.assertRaises(sl_client.LensBridgeUnavailable):
            sl_client.stream_sse("/api/lens/runs/stream")

        response.close.assert_called_once()

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(
        sl_client.requests,
        "request",
        side_effect=requests.ConnectionError("connection refused"),
    )
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    def test_request_transport_failure_is_retryable_503(
        self,
        _base_url,
        _request,
        _headers,
    ) -> None:
        with self.assertRaises(sl_client.LensBridgeUnavailable) as raised:
            sl_client.request_json("GET", "/api/lens/assistants/")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.default_code, "lens_bridge_unavailable")

    def test_tracked_mutation_auth_outage_proves_the_operation_was_not_sent(self):
        with (
            patch.object(sl_client, "_base_url", return_value="http://sourcelens"),
            patch.object(sl_client, "_auth_headers", side_effect=sl_client.LensBridgeUnavailable),
            patch.object(sl_client.requests, "request") as send,
            self.assertRaises(sl_client.LensBridgeRequestNotSent),
        ):
            sl_client.request_json("POST", "/convert/", track_dispatch=True)
        send.assert_not_called()

    def test_tracked_mutation_distinguishes_connect_timeout_from_read_timeout(self):
        for cause, expected in (
            (requests.ConnectTimeout, sl_client.LensBridgeRequestNotSent),
            (requests.ReadTimeout, sl_client.LensBridgeUnavailable),
        ):
            with (
                self.subTest(cause=cause),
                patch.object(sl_client, "_base_url", return_value="http://sourcelens"),
                patch.object(sl_client, "_auth_headers", return_value={}),
                patch.object(sl_client.requests, "request", side_effect=cause) as send,
                self.assertRaises(expected) as raised,
            ):
                sl_client.request_json("POST", "/convert/", track_dispatch=True)
            # The request context captured both the transport call and the
            # exception; a read timeout remains ambiguous, not unsent.
            self.assertIs(type(raised.exception), expected)
            self.assertIs(send.call_args.kwargs["allow_redirects"], False)

    def test_tracked_mutation_refresh_failure_after_401_is_not_ambiguous(self):
        initial = Mock(status_code=401)
        with (
            patch.object(sl_client, "_base_url", return_value="http://sourcelens"),
            patch.object(sl_client, "_invalidate_access_token"),
            patch.object(sl_client, "_auth_headers", side_effect=[{}, sl_client.LensBridgeUnavailable()]),
            patch.object(sl_client.requests, "request", return_value=initial) as send,
            self.assertRaises(sl_client.LensBridgeRequestNotSent),
        ):
            sl_client.request_json("POST", "/convert/", track_dispatch=True)
        initial.close.assert_called_once()
        send.assert_called_once()

    def test_tracked_mutation_keeps_the_second_request_read_timeout_ambiguous(self):
        for error, expected in (
            (requests.ConnectTimeout(), sl_client.LensBridgeRequestNotSent),
            (requests.ReadTimeout(), sl_client.LensBridgeUnavailable),
        ):
            initial = Mock(status_code=401)
            with (
                self.subTest(error=type(error)),
                patch.object(sl_client, "_base_url", return_value="http://sourcelens"),
                patch.object(sl_client, "_invalidate_access_token"),
                patch.object(sl_client, "_auth_headers", return_value={}),
                patch.object(sl_client.requests, "request", side_effect=[initial, error]) as send,
                self.assertRaises(expected) as raised,
            ):
                sl_client.request_json("POST", "/convert/", track_dispatch=True)
            self.assertIs(type(raised.exception), expected)
            self.assertEqual(send.call_count, 2)

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "post")
    def test_multipart_upload_forwards_the_file_without_copying_it(
        self,
        post,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(status_code=201, content=b"{}")
        response.json.return_value = {"uuid": "attachment-uuid"}
        post.return_value = response
        uploaded = SimpleUploadedFile(
            "report.pdf",
            b"pdf-bytes",
            content_type="application/pdf",
        )
        user = Mock(pk=7)

        result = sl_client.request_multipart(
            "/api/lens/sessions/session-uuid/attachments/",
            uploaded_file=uploaded,
            hfl_user=user,
        )

        self.assertEqual(result["uuid"], "attachment-uuid")
        forwarded = post.call_args.kwargs["files"]["file"]
        self.assertEqual(forwarded[0], "report.pdf")
        self.assertIs(forwarded[1], uploaded)
        self.assertEqual(forwarded[2], "application/pdf")

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "post")
    def test_multipart_upload_preserves_source_validation_reason(
        self,
        post,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(
            status_code=400,
            content=b'{"code":400}',
            text=(
                '{"code":400,"message":"failed",'
                '"data":["ATTACHMENT_DIMENSIONS_TOO_LARGE"]}'
            ),
        )
        response.json.return_value = {
            "code": 400,
            "message": "failed",
            "data": ["ATTACHMENT_DIMENSIONS_TOO_LARGE"],
        }
        post.return_value = response
        uploaded = SimpleUploadedFile(
            "screenshot.png",
            b"image-bytes",
            content_type="image/png",
        )

        with self.assertRaises(sl_client.LensBridgeError) as raised:
            sl_client.request_multipart(
                "/api/lens/sessions/session-uuid/attachments/",
                uploaded_file=uploaded,
                hfl_user=Mock(pk=7),
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(
            str(raised.exception),
            "ATTACHMENT_DIMENSIONS_TOO_LARGE",
        )

    @patch.object(sl_client, "_invalidate_access_token")
    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "post")
    def test_multipart_upload_rewinds_the_file_after_reauthentication(
        self,
        post,
        _base_url,
        _headers,
        invalidate_access_token,
    ) -> None:
        unauthorized = Mock(status_code=401)
        accepted = Mock(status_code=201, content=b"{}")
        accepted.json.return_value = {"uuid": "attachment-uuid"}
        positions = []

        def send(*_args, **kwargs):
            uploaded_file = kwargs["files"]["file"][1]
            positions.append(uploaded_file.tell())
            uploaded_file.read()
            return unauthorized if len(positions) == 1 else accepted

        post.side_effect = send
        uploaded = SimpleUploadedFile(
            "report.pdf",
            b"pdf-bytes",
            content_type="application/pdf",
        )
        user = Mock(pk=7)

        result = sl_client.request_multipart(
            "/api/lens/sessions/session-uuid/attachments/",
            uploaded_file=uploaded,
            hfl_user=user,
        )

        self.assertEqual(result["uuid"], "attachment-uuid")
        self.assertEqual(positions, [0, 0])
        unauthorized.close.assert_called_once()
        invalidate_access_token.assert_called_once_with(user)

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_binary_attachment_is_streamed_and_closed(
        self,
        get,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(
            status_code=200,
            headers={
                "Content-Type": "image/png",
                "Content-Length": "6",
            },
        )
        response.iter_content.return_value = [b"abc", b"def"]
        get.return_value = response
        user = Mock(pk=7)

        upstream = sl_client.stream_binary(
            "/api/lens/attachments/attachment-uuid/",
            hfl_user=user,
        )

        self.assertEqual(upstream.content_type, "image/png")
        self.assertEqual(b"".join(upstream.body), b"abcdef")
        response.close.assert_called_once()
        _headers.assert_called_once_with(
            {
                "Accept": "*/*",
                "Accept-Encoding": "identity",
            },
            hfl_user=user,
        )

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_binary_attachment_omits_encoded_content_length(
        self,
        get,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(
            status_code=200,
            headers={
                "Content-Encoding": "gzip",
                "Content-Length": "99",
            },
        )
        response.iter_content.return_value = iter([b"decoded"])
        get.return_value = response

        upstream = sl_client.stream_binary(
            "/api/lens/attachments/attachment-uuid/",
            hfl_user=Mock(pk=7),
        )

        self.assertEqual(upstream.content_length, "")
        upstream.body.close()

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_binary_attachment_closes_before_iteration_starts(
        self,
        get,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(status_code=200, headers={})
        response.iter_content.return_value = iter([b"abc"])
        get.return_value = response

        upstream = sl_client.stream_binary(
            "/api/lens/attachments/attachment-uuid/",
            hfl_user=Mock(pk=7),
        )
        upstream.body.close()

        response.close.assert_called_once()

    @patch.object(sl_client, "_auth_headers", return_value={})
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_binary_attachment_rejects_public_cache_policy(
        self,
        get,
        _base_url,
        _headers,
    ) -> None:
        response = Mock(
            status_code=200,
            headers={"Cache-Control": "public, max-age=3600"},
        )
        response.iter_content.return_value = iter([])
        get.return_value = response

        upstream = sl_client.stream_binary(
            "/api/lens/attachments/attachment-uuid/",
            hfl_user=Mock(pk=7),
        )

        self.assertEqual(upstream.cache_control, "private, no-store")
        upstream.body.close()

    @patch.object(sl_client.deploy, "lens_bridge_password", return_value="password")
    @patch.object(sl_client.deploy, "lens_bridge_email", return_value="admin@example.test")
    @patch.object(sl_client, "_ensure_credentials")
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "post")
    def test_login_invalid_json_is_retryable_and_sanitized(
        self,
        post,
        _base_url,
        _credentials,
        _email,
        _password,
    ) -> None:
        response = Mock(status_code=200)
        response.json.side_effect = ValueError("provider secret must-not-leak")
        post.return_value = response

        with self.assertRaises(sl_client.LensBridgeUnavailable) as raised:
            sl_client._login()

        self.assertNotIn("must-not-leak", str(raised.exception))

    @patch.object(sl_client, "_login")
    @patch.object(sl_client, "_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "post")
    def test_refresh_invalid_json_reauthenticates(
        self,
        post,
        _base_url,
        login,
    ) -> None:
        response = Mock(status_code=200)
        response.json.side_effect = ValueError("invalid json")
        post.return_value = response

        with patch.object(sl_client, "_ADMIN_REFRESH_TOKEN", "refresh-token"):
            sl_client._refresh_access()

        login.assert_called_once_with()

    @patch.object(sl_client, "request_json", return_value={"results": []})
    @patch.object(sl_client, "_get_admin_access_token", return_value="token")
    @patch.object(sl_client.deploy, "lens_bridge_configured", return_value=True)
    @patch.object(sl_client.deploy, "lens_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_ping_requires_authenticated_business_endpoint(
        self,
        get,
        _base_url,
        _configured,
        _token,
        request_json,
    ) -> None:
        get.return_value = Mock(status_code=200)

        result = sl_client.ping(timeout=3)

        self.assertTrue(result["reachable"])
        self.assertTrue(result["authenticated"])
        self.assertTrue(result["business_ready"])
        self.assertEqual(result["status"], "ready")
        request_json.assert_called_once_with(
            "GET",
            "/api/lens/admin/lensnodes/",
            params={"page": 1, "page_size": 1},
            timeout=3,
        )

    @patch.object(
        sl_client,
        "request_json",
        side_effect=sl_client.LensBridgeUnavailable(),
    )
    @patch.object(sl_client, "_get_admin_access_token", return_value="token")
    @patch.object(sl_client.deploy, "lens_bridge_configured", return_value=True)
    @patch.object(sl_client.deploy, "lens_base_url", return_value="http://sourcelens")
    @patch.object(sl_client.requests, "get")
    def test_ping_reports_degraded_without_blocking_health_endpoint(
        self,
        get,
        _base_url,
        _configured,
        _token,
        _request_json,
    ) -> None:
        get.return_value = Mock(status_code=200)

        result = sl_client.ping(timeout=3)

        self.assertTrue(result["reachable"])
        self.assertFalse(result["business_ready"])
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(
            result["warning"],
            "SourceLens business API is temporarily unavailable.",
        )
