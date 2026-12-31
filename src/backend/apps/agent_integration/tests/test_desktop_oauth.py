import base64
import hashlib
import secrets
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationOAuthGrant, IntegrationOAuthRequest, IntegrationOAuthToken
from apps.agent_integration.services import oauth
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization

BASE = "/api/v1/agent-integration/"
REDIRECT = "http://127.0.0.1:56421/callback"


@override_settings(HFL_INTEGRATION_OAUTH_ENABLED=True)
class DesktopOAuthTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="desktop-oauth@example.test")
        self.personal = Organization.objects.create(key="desktop-personal", name="Personal")
        self.company = Organization.objects.create(key="desktop-company", name="Company")
        self.other = Organization.objects.create(key="desktop-other", name="Other")
        for organization in (self.personal, self.company):
            Membership.objects.create(user=self.user, organization=organization, role=Membership.Role.OWNER)
        self.browser = APIClient()
        self.browser.force_authenticate(self.user)
        self.verifier = secrets.token_urlsafe(48)
        self.challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
        self.state = secrets.token_urlsafe(32)
        # Avoid cross-test and cross-suite public-endpoint rate-limit coupling.
        self.address = "10.99.{}.{}".format(secrets.randbelow(254) + 1, secrets.randbelow(254) + 1)

    def start(self, **values):
        return self.client.get(BASE + "oauth/authorize/", {
            "client_id": oauth.CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT,
            "scope": " ".join(sorted(oauth.SCOPES)), "state": self.state, "code_challenge": self.challenge,
            "code_challenge_method": "S256", **values,
        }, secure=True, REMOTE_ADDR=self.address)

    def consent(self, **values):
        response = self.start(**values)
        self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(urlsplit(response["Location"]).path, "/auth/hfl-integration")
        ident = parse_qs(urlsplit(response["Location"]).query)["id"][0]
        return BASE + f"oauth/consent/{ident}/"

    def approve(self, endpoint, organization):
        res = self.browser.post(endpoint, {"allow": True, "organization": organization.key}, format="json", secure=True,
                                HTTP_X_ORG_KEY=self.personal.key)
        self.assertEqual(res.status_code, 200, res.content)
        callback = urlsplit(res.json()["data"]["callback"])
        self.assertEqual(callback._replace(query="").geturl(), REDIRECT)
        params = parse_qs(callback.query)
        self.assertEqual(params["state"], [self.state])
        self.assertNotIn("access_token", params)
        return params["code"][0]

    def token(self, **values):
        data = urlencode({"client_id": oauth.CLIENT_ID, **values})
        return self.client.post(BASE + "oauth/token/", data=data, content_type="application/x-www-form-urlencoded",
                                secure=True, REMOTE_ADDR=self.address)

    def exchange(self, code, **values):
        return self.token(**{"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                             "code_verifier": self.verifier, **values})

    def connect(self, org=None, **values):
        response = self.exchange(self.approve(self.consent(**values), org or self.company))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        return response.json()

    def runtime(self, tokens):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer " + tokens["access_token"])
        return client

    def context(self, client):
        return client.get(BASE + "context/", secure=True)

    def test_explicit_company_consent_does_not_follow_browser_organization(self):
        endpoint = self.consent()
        options = self.browser.get(endpoint, secure=True, HTTP_X_ORG_KEY=self.personal.key).json()["data"]["organizations"]
        self.assertEqual([option["key"] for option in options], [self.company.key, self.personal.key])
        denied = self.browser.post(endpoint, {"allow": True, "organization": self.other.key}, format="json", secure=True)
        self.assertEqual(denied.status_code, 403)
        tokens = self.exchange(self.approve(endpoint, self.company)).json()
        runtime = self.runtime(tokens)
        data = self.context(runtime).json()["data"]
        self.assertEqual(data["organization"]["key"], self.company.key)
        self.assertEqual(data["credential_type"], "oauth")
        self.assertNotIn("key_id", data)
        self.assertNotIn("key_expires_at", data)
        self.assertEqual(runtime.get(BASE + "context/?org=" + self.personal.key, secure=True).status_code, 403)
        self.assertEqual(runtime.get(BASE + "context/", HTTP_X_ORG_KEY=self.personal.key, secure=True).status_code, 403)
        self.browser.get(endpoint, secure=True, HTTP_X_ORG_KEY=self.personal.key)
        self.assertEqual(self.context(runtime).json()["data"]["organization"]["key"], self.company.key)
        self.assertTrue(AuditLog.objects.filter(resource_type="integration_oauth_grant", resource_id=data["authorization_id"]).exists())
        self.assertNotIn(tokens["access_token"], str(list(AuditLog.objects.values_list("metadata", flat=True))))

    def test_pkce_redirect_and_replay_are_rejected(self):
        for target in ("https://evil.example/callback", "http://localhost:1234/callback", REDIRECT + "?extra=1"):
            self.assertEqual(self.start(redirect_uri=target).status_code, 400)
        self.assertEqual(self.start(code_challenge_method="plain").status_code, 400)
        code = self.approve(self.consent(), self.company)
        self.assertEqual(self.exchange(code, code_verifier=secrets.token_urlsafe(48)).status_code, 400)
        self.assertEqual(self.exchange(code, redirect_uri="http://127.0.0.1:56422/callback").status_code, 400)
        self.assertEqual(self.exchange(code).status_code, 200)
        self.assertEqual(self.exchange(code).status_code, 400)
        self.assertFalse(IntegrationOAuthRequest.objects.filter(code_digest=code).exists())

    def test_cancel_and_revoked_membership_do_not_issue_codes(self):
        endpoint = self.consent()
        cancelled = self.browser.post(endpoint, {"allow": False}, format="json", secure=True)
        params = parse_qs(urlsplit(cancelled.json()["data"]["callback"]).query)
        self.assertEqual(params, {"state": [self.state], "error": ["access_denied"]})
        self.assertFalse(IntegrationOAuthGrant.objects.exists())
        endpoint = self.consent()
        Membership.objects.filter(user=self.user, organization=self.company).update(is_active=False)
        self.assertEqual(self.browser.post(endpoint, {"allow": True, "organization": self.company.key},
                                           format="json", secure=True).status_code, 403)

    def test_refresh_rotation_keeps_stable_owner_and_reuse_revokes(self):
        tokens = self.connect()
        before = self.context(self.runtime(tokens)).json()["data"]
        refresh = dict(grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        successor = self.token(**refresh).json()
        self.assertNotEqual(successor["refresh_token"], tokens["refresh_token"])
        self.assertEqual(self.context(self.runtime(successor)).json()["data"]["authorization_id"], before["authorization_id"])
        self.assertEqual(self.token(**refresh).status_code, 400)
        self.assertEqual(self.context(self.runtime(successor)).status_code, 401)
        self.assertFalse(IntegrationOAuthToken.objects.filter(refresh_digest=tokens["refresh_token"]).exists())

    def test_draft_owner_scope_and_revocation(self):
        tokens = self.connect()
        auth = self.runtime(tokens)
        route = BASE + "wizard/drafts/"
        payload = {"request_id": str(uuid.uuid4()), "kind": "backup", "selection": {}}
        response = auth.post(route, payload, secure=True, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        draft = response.json()["data"]
        detail = route + draft["id"] + "/"
        other = self.runtime(self.connect(self.personal))
        self.assertEqual(other.get(detail, secure=True).status_code, 404)
        new_auth = self.runtime(self.connect())
        self.assertEqual(new_auth.get(detail, secure=True).status_code, 404)
        refresh = self.token(grant_type="refresh_token", refresh_token=tokens["refresh_token"]).json()
        refreshed = self.runtime(refresh)
        self.assertEqual(refreshed.get(detail, secure=True).status_code, 200)
        self.assertEqual(refreshed.post(route, payload, secure=True, format="json").json()["data"]["id"], draft["id"])
        readonly = self.runtime(self.connect(scope=oauth.READ_SCOPE))
        self.assertEqual(self.context(readonly).status_code, 200)
        self.assertEqual(readonly.post(route, payload, secure=True, format="json").status_code, 403)
        grant = self.context(refreshed).json()["data"]["authorization_id"]
        self.assertEqual(self.browser.delete(BASE + f"oauth/grants/{grant}/", secure=True).status_code, 204)
        self.assertEqual(refreshed.get(detail, secure=True).status_code, 401)

    def test_disabled_oauth_does_not_disable_standalone(self):
        tokens = self.connect()
        key = "hfl_api_" + secrets.token_hex(32)
        IntegrationApiKey.objects.create(user=self.user, organization=self.company, key_digest=oauth.digest(key), name="Legacy")
        old = self.runtime({"access_token": key})
        with self.settings(HFL_INTEGRATION_OAUTH_ENABLED=False):
            self.assertEqual(self.start().status_code, 503)
            self.assertEqual(self.context(self.runtime(tokens)).status_code, 401)
            self.assertEqual(self.context(old).json()["data"]["organization"]["key"], self.company.key)

    def test_browser_consent_post_checks_csrf(self):
        endpoint = self.consent()
        client = APIClient(enforce_csrf_checks=True)
        client.force_authenticate(self.user)
        self.assertEqual(client.post(endpoint, {"allow": True, "organization": self.company.key},
                                     format="json", secure=True).status_code, 403)
        self.assertFalse(IntegrationOAuthGrant.objects.exists())


@override_settings(HFL_INTEGRATION_OAUTH_ENABLED=True)
class DesktopOAuthWriteTests(APITestCase):
    def setUp(self):
        from apps.agent_integration.tests.test_wizard_extended import ExtendedWizardTests
        from django.utils import timezone

        ExtendedWizardTests.setUp(self)
        now = timezone.now()
        self.grant = IntegrationOAuthGrant.objects.create(user=self.user, organization=self.org, client_id=oauth.CLIENT_ID,
                                                          scopes=sorted(oauth.SCOPES), expires_at=now + oauth.GRANT_LIFETIME)
        self.tokens = oauth.issue_pair(self.grant, now)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.tokens["access_token"])

    def draft_and_review(self, kind, selection):
        response = self.client.post(BASE + "wizard/drafts/", {"kind": kind, "request_id": str(uuid.uuid4()),
                                                           "selection": selection}, format="json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        url = BASE + "wizard/drafts/" + response.json()["data"]["id"] + "/"
        review = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(review.status_code, 200, review.content)
        data = review.json()["data"]
        return url, {"version": data["checklist"]["version"], "confirmed": data["checklist"]["operation"],
                     "confirmation_token": data["confirmation_token"]}

    def test_oauth_backup_submit_requires_signed_checklist_and_is_idempotent_after_refresh(self):
        from unittest.mock import patch

        with patch("apps.agent_integration.services.wizard_backup.start_backup_tasks", return_value={"results": [
            {"task_id": 99, "task_uuid": str(uuid.uuid4()), "status": "created"},
        ]}) as start:
            url, confirmed = self.draft_and_review("backup", {"source_id": self.agent.pk, "run_now": True})
            self.assertEqual(self.client.post(url + "submit/", {**confirmed, "confirmation_token": "forged"},
                                             format="json", secure=True).status_code, 409)
            start.assert_not_called()
            refreshed = oauth.issue_pair(self.grant, self.grant.created_at)
            self.client.credentials(HTTP_AUTHORIZATION="Bearer " + refreshed["access_token"])
            result = self.client.post(url + "submit/", confirmed, format="json", secure=True)
            self.assertEqual(result.status_code, 200, result.content)
            retry = self.client.post(url + "submit/", confirmed, format="json", secure=True)
            self.assertEqual(retry.json(), result.json())
            start.assert_called_once()

    def test_oauth_can_confirm_non_overwriting_restore(self):
        from unittest.mock import patch

        from apps.restore.models import RestoreRecord

        url, confirmed = self.draft_and_review("restore", self.selection)
        with patch("apps.agent_integration.services.wizard_restore.validate_restore_targets", return_value={"status": "success"}):
            result = self.client.post(url + "submit/", confirmed, format="json", secure=True)
        self.assertEqual(result.status_code, 200, result.content)
        record = RestoreRecord.objects.get(pk=result.json()["data"]["restore_record_id"])
        self.assertEqual(record.conflict_mode, "skip")

    def test_oauth_can_confirm_configuration_change(self):
        url, confirmed = self.draft_and_review("backup_paths", {"source_id": self.agent.pk, "remove_paths": [],
                                                              "add_paths": ["/business"]})
        from unittest.mock import patch
        from apps.protection.models import BackupConfigDirectory

        probe = "apps.agent_integration.services.wizard_backup_paths.get_backup_source_path_info"
        with patch(probe, return_value={"exists": True, "path_type": "directory", "path": "/business", "node_id": self.agent.pk}):
            result = self.client.post(url + "submit/", confirmed, format="json", secure=True)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertTrue(BackupConfigDirectory.objects.filter(backup_config=self.config, path="/business").exists())

    def test_oauth_linux_onboarding_preserves_the_reviewed_route(self):
        help_response = self.client.get(BASE + "wizard/help/", secure=True)
        self.assertEqual(help_response.status_code, 200, help_response.data)
        flow = help_response.json()["data"]["topics"][0]["flows"][1]
        self.assertEqual(flow["linux_remote_onboarding"], "checklist_required")
        response = self.client.post(BASE + "wizard/linux-onboarding/", {"request_id": str(uuid.uuid4())},
                                    secure=True, format="json")
        self.assertEqual(response.status_code, 403)

    def test_oauth_windows_manual_uses_reviewed_enrollment_route(self):
        response = self.client.post(BASE + "wizard/windows-install-command/", {"request_id": str(uuid.uuid4()),
                                    "command_format": "console_powershell"}, secure=True, format="json")
        self.assertEqual(response.status_code, 403)
        url, confirmed = self.draft_and_review("host", {"platform": "windows", "deployment_method": "manual"})
        result = self.client.post(url + "submit/", confirmed, format="json", secure=True)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["data"]["state"], "enrollment_prepared")
