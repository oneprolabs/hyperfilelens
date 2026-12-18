from contextlib import contextmanager, redirect_stdout, redirect_stderr
import hashlib
import http.client
import io
import json
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
import unittest
from unittest.mock import Mock, patch

from test_hflctl import hflctl, ID


ACCESS = "hfl_oauth_at_" + "f" * 64
REFRESH = "hfl_oauth_rt_" + "e" * 64
CODE = "hfl_oauth_code_" + "d" * 64


class Store:
    def __init__(self, value=None):
        self.value = value

    def check(self):
        pass

    @contextmanager
    def locked(self):
        yield

    def load(self):
        return dict(self.value)

    def save(self, value):
        self.value = value


class DesktopOAuthTests(unittest.TestCase):
    def test_oauth_bearer_is_only_sent_to_verified_saas_origin(self):
        transport = Mock()
        for client in (hflctl.Client("https://other.example.test", connection=transport),
                       hflctl.Client(hflctl.SAAS_ORIGIN, connection=transport, allow_unverified_tls=True)):
            with self.assertRaises(hflctl.Failure):
                client.request("context/", ACCESS)
        transport.assert_not_called()

    def test_loopback_requires_matching_state_and_redirects_to_clean_hfl_result(self):
        store = Store()
        client = Mock()
        client.oauth_token.return_value = {"access": ACCESS, "refresh": REFRESH, "expires_at": int(time.time()) + 600}
        client.context.return_value = {"organization": {"key": "company"}}
        captured, errors = {}, []
        worker = None

        def open_browser(url):
            nonlocal worker
            query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            captured.update(query)

            def send():
                try:
                    callback = query["redirect_uri"]
                    with self.assertRaises(HTTPError) as invalid:
                        urlopen(callback + "?" + urlencode({"state": "wrong", "code": CODE}), timeout=3)
                    self.assertEqual(invalid.exception.code, 400)
                    target = urlsplit(callback)
                    connection = http.client.HTTPConnection(target.hostname, target.port, timeout=3)
                    try:
                        connection.request("GET", target.path + "?" + urlencode({
                            "state": query["state"], "code": CODE,
                        }))
                        reply = connection.getresponse()
                        self.assertEqual(reply.status, 303)
                        self.assertEqual(reply.getheader("Location"), hflctl.SAAS_ORIGIN + "/auth/hfl-integration/result?status=received")
                        self.assertEqual(reply.getheader("Referrer-Policy"), "no-referrer")
                        self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                        self.assertEqual(reply.read(), b"")
                    finally:
                        connection.close()
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=send)
            worker.start()
            return True

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = hflctl.saas_login(store, client, open_browser=open_browser, timeout=5)
        worker.join(3)
        self.assertFalse(errors)
        self.assertEqual(result["organization"]["key"], "company")
        self.assertEqual(store.value["refresh"], REFRESH)
        args = client.oauth_token.call_args[1]
        self.assertEqual(args["redirect_uri"], captured["redirect_uri"])
        self.assertEqual(args["code"], CODE)
        self.assertTrue(captured["redirect_uri"].startswith("http://127.0.0.1:"))
        self.assertEqual(captured["code_challenge"], hflctl.base64.urlsafe_b64encode(
            hashlib.sha256(args["code_verifier"].encode()).digest(),
        ).decode().strip("="))
        self.assertNotIn(CODE, out.getvalue() + err.getvalue())

    def test_cancel_redirects_without_exchanging_or_saving_credentials(self):
        store, client, replies = Store({"previous": "connection"}), Mock(), []
        worker = None

        def open_browser(url):
            nonlocal worker
            args = parse_qs(urlsplit(url).query)
            target = urlsplit(args["redirect_uri"][0])

            def cancel():
                connection = http.client.HTTPConnection(target.hostname, target.port, timeout=3)
                try:
                    connection.request("GET", target.path + "?" + urlencode({
                        "state": args["state"][0], "error": "access_denied",
                    }))
                    response = connection.getresponse()
                    replies.append((response.status, response.getheader("Location")))
                finally:
                    connection.close()

            worker = threading.Thread(target=cancel)
            worker.start()
            return True

        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(hflctl.Failure, "cancelled in the browser"):
            hflctl.saas_login(store, client, open_browser=open_browser, timeout=5)
        worker.join(3)
        self.assertEqual(replies, [(303, hflctl.SAAS_ORIGIN + "/auth/hfl-integration/result?status=cancelled")])
        self.assertEqual(store.value, {"previous": "connection"})
        client.oauth_token.assert_not_called()

    def test_saas_does_not_use_standalone_profile(self):
        client = Mock()
        old_store = Mock(side_effect=AssertionError("Standalone profile accessed"))
        store = Store({"access": ACCESS, "refresh": REFRESH, "expires_at": int(time.time()) + 600})
        hflctl.run(hflctl.arguments(["--profile", "saas", "context"]), store_factory=old_store,
                   client_factory=lambda origin: client, saas_store_factory=lambda: store)
        client.context.assert_called_once_with(ACCESS)
        old_store.assert_not_called()

    def test_first_use_status_does_not_launch_browser_or_request_token(self):
        client, store = Mock(), Store()
        client.origin = hflctl.SAAS_ORIGIN
        with patch.object(store, "load", side_effect=hflctl.SaaSLoginRequired("No session")), patch.object(hflctl, "saas_login") as login:
            result = hflctl.run(hflctl.arguments(["--profile", "saas", "auth", "status"]),
                                client_factory=lambda origin: client, saas_store_factory=lambda: store)
        self.assertEqual(result, {"state": "login_required", "instance": hflctl.SAAS_ORIGIN})
        login.assert_not_called()
        client.context.assert_not_called()
        client.oauth_token.assert_not_called()

    def test_status_reports_current_org_and_does_not_turn_transport_failure_into_signin(self):
        client = Mock()
        store = Store({"access": ACCESS, "refresh": REFRESH, "expires_at": int(time.time()) + 600})
        context = {"credential_type": "oauth", "organization": {"key": "company"}}
        client.context.return_value = context
        self.assertEqual(hflctl.saas_status(store, client), {"state": "connected", "connection": context})
        client.context.side_effect = hflctl.Failure("Network unavailable")
        with self.assertRaisesRegex(hflctl.Failure, "Network unavailable"):
            hflctl.saas_status(store, client)

    def test_rejected_refresh_requires_login_but_service_failure_does_not(self):
        connection = Mock()
        response = connection.return_value.getresponse.return_value
        response.status = 400
        response.read.return_value = b'{"error":"invalid_grant"}'
        client = hflctl.Client(hflctl.SAAS_ORIGIN, connection=connection)
        store = Store({"access": ACCESS, "refresh": REFRESH, "expires_at": 0})
        self.assertEqual(hflctl.saas_status(store, client)["state"], "login_required")
        response.status = 503
        with self.assertRaises(hflctl.Failure) as raised:
            hflctl.saas_status(store, client)
        self.assertNotIsInstance(raised.exception, hflctl.SaaSLoginRequired)

    def test_auth_login_can_start_from_a_noninteractive_session(self):
        client, store = Mock(), Store()
        with patch.object(hflctl, "SaaSKeychain", return_value=store) as keychain, \
             patch.object(hflctl, "saas_login", return_value={"organization": {"key": "company"}}) as login, \
             patch.object(hflctl.sys, "stdin", io.StringIO()):
            result = hflctl.run(hflctl.arguments(["--profile", "saas", "auth", "login"]), client_factory=lambda origin: client)
        keychain.assert_called_once_with(allow_interaction=False)
        login.assert_called_once_with(store, client)
        self.assertEqual(result["organization"]["key"], "company")

    def test_failed_tls_preflight_does_not_open_browser_or_change_existing_connection(self):
        client, opener = Mock(), Mock()
        original = {"access": ACCESS, "refresh": REFRESH, "expires_at": 0}
        store = Store(original)
        client.check_oauth_transport.side_effect = hflctl.Failure("Certificate verification failed")
        with self.assertRaisesRegex(hflctl.Failure, "Certificate verification failed"):
            hflctl.saas_login(store, client, open_browser=opener)
        opener.assert_not_called()
        client.oauth_token.assert_not_called()
        self.assertEqual(store.value, original)

    def test_refresh_does_not_remove_local_reviewed_checklists(self):
        store = Store({"access": ACCESS, "refresh": REFRESH, "expires_at": 0, "checklists": {"draft": "kept"}})
        client = Mock()
        client.oauth_token.return_value = {"access": ACCESS, "refresh": REFRESH, "expires_at": int(time.time()) + 600}
        self.assertEqual(hflctl.saas_access(store, client), ACCESS)
        self.assertEqual(store.value["checklists"], {"draft": "kept"})
        self.assertEqual(client.oauth_token.call_args[1], {"grant_type": "refresh_token", "refresh_token": REFRESH})

    def test_checklist_token_stays_private_and_is_bound_to_version_and_action(self):
        local = Store({"access": ACCESS, "refresh": REFRESH, "expires_at": int(time.time()) + 600})
        client = Mock()
        client.wizard.return_value = {"checklist": {"draft_id": ID, "version": 3, "operation": "run_existing_backup"},
                                     "confirmation_token": "private-test-token"}
        checklist = hflctl.arguments(["--profile", "saas", "wizard", "checklist", ID])
        shown = hflctl.saas_wizard(local, client, checklist)
        self.assertNotIn("private-test-token", json.dumps(shown))
        self.assertEqual(local.value["checklists"][ID]["token"], "private-test-token")
        submit = ["--profile", "saas", "wizard", "submit", ID, "--confirmed", "run_existing_backup", "--version"]
        with self.assertRaises(hflctl.Failure):
            hflctl.saas_wizard(local, client, hflctl.arguments(submit + ["2"]))
        self.assertEqual(client.wizard.call_count, 1)
        client.wizard.return_value = {"state": "backup_started"}
        accepted = hflctl.arguments(submit + ["3"])
        self.assertEqual(hflctl.saas_wizard(local, client, accepted), {"state": "backup_started"})
        self.assertEqual(client.wizard.call_args[0][0], ACCESS)
        self.assertIs(client.wizard.call_args[0][1], accepted)
        self.assertEqual(client.wizard.call_args[1]["confirmation_token"], "private-test-token")
        self.assertNotIn(ID, local.value["checklists"])

    def test_saas_windows_manual_routes_to_reviewed_checklist_without_connection(self):
        args = hflctl.arguments(["--profile", "saas", "wizard", "host-route", "--platform", "windows", "--target", "remote"])
        result = hflctl.run(args)
        self.assertEqual(result["next_step"], "review_checklist")
        self.assertTrue(result["requires_checklist_confirmation"])

    def test_market_build_cannot_select_standalone(self):
        with patch.object(hflctl, "MARKET_BUILD", True):
            self.assertEqual(hflctl.arguments(["context"]).profile, "saas")
            with self.assertRaises(hflctl.Failure):
                hflctl.arguments(["--profile", "standalone", "context"])
