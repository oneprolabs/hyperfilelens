import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta, timezone as datetime_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.agent_integration.models import IntegrationApiKey, IntegrationApiKeySecret, IntegrationDeviceCredential, IntegrationKeyEnrollment, IntegrationRevokedDevice
from apps.agent_integration.services.secret_storage import load_secret
from apps.audit.models import AuditLog
from apps.iam.constants import SUPPORT_SESSION_KEY
from apps.iam.models import Membership, Organization
from apps.protection.models import BackupConfig, BackupPolicy, BackupSourceSnapshot
from apps.task.models import Task, TaskResource, TaskStep
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/"


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class IntegrationKeyTests(APITestCase):
    def setUp(self):
        # Host and Enterprise may reuse the same Redis instance across test databases.
        default_cache = {**settings.CACHES["default"], "KEY_PREFIX": f"integration-tests-{secrets.token_hex(12)}"}
        self.enterContext(override_settings(CACHES={**settings.CACHES, "default": default_cache}))
        users = get_user_model().objects
        self.password = " " + secrets.token_urlsafe(18) + " "
        self.user = users.create_user(username="integration-test@example.test", email="integration-test@example.test")
        self.user.set_password(self.password)
        self.user.save(update_fields=["password"])
        self.other = users.create_user(username="other-integration@example.test", email="other-integration@example.test")
        self.org = Organization.objects.create(name="Test Organization", key="integration-test")
        self.foreign_org = Organization.objects.create(name="Other Organization", key="integration-other")
        self.member = Membership.objects.create(user=self.user, organization=self.org, role=Membership.Role.OWNER)
        Membership.objects.create(user=self.other, organization=self.org, role=Membership.Role.OPERATOR)
        self.console = APIClient()
        self.console.force_authenticate(self.user)
        self.org_header = {"HTTP_X_ORG_KEY": self.org.key}
        directory = self.enterContext(TemporaryDirectory())
        keyring = Path(directory) / "keyring.json"
        keyring.write_text(json.dumps({
            "active": "v1", "keys": {"v1": base64.b64encode(secrets.token_bytes(32)).decode("ascii")},
        }), encoding="utf-8")
        self.enterContext(override_settings(HFL_INTEGRATION_KEYRING_FILE=str(keyring)))
        self.runtime = APIClient()

    def create_key(self, **fields):
        response = self.console.post(
            BASE + "keys/", {"name": "Test integration", **fields}, format="json", **self.org_header,
        )
        self.assertEqual(response.status_code, 201, response.data)
        data = response.json()["data"]
        key = IntegrationApiKey.objects.get(pk=data["id"])
        self.raw_key = load_secret(key)
        self.digest = key.key_digest
        self.assertEqual(self.digest, hashlib.sha256(self.raw_key.encode("ascii")).hexdigest())
        self.runtime.credentials(HTTP_AUTHORIZATION=f"Bearer {self.raw_key}")
        self.assertNotIn(self.digest, str(data))
        self.assertTrue(self.raw_key not in str(data))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return data["id"]

    def web_client(self, user=None, *, login_age=0):
        web = APIClient(enforce_csrf_checks=True)
        refresh = RefreshToken.for_user(user or self.user)
        refresh["auth_time"] = int(timezone.now().timestamp()) - login_age
        web.cookies["access_token"] = str(refresh.access_token)
        self.assertEqual(web.get(BASE + "keys/", secure=True, **self.org_header).status_code, 200)
        return web

    def reveal(self, web, key_id, *, data=None, **headers):
        return web.post(
            BASE + f"keys/{key_id}/reveal/",
            {"password": self.password} if data is None else data, format="json", secure=True,
            HTTP_X_CSRFTOKEN=web.cookies[settings.CSRF_COOKIE_NAME].value,
            HTTP_ORIGIN="https://testserver", **{**self.org_header, **headers},
        )

    def issue(self, web, key_id, data=None):
        return web.post(
            BASE + f"keys/{key_id}/enrollment/",
            {} if data is None else data, format="json", secure=True,
            HTTP_X_CSRFTOKEN=web.cookies[settings.CSRF_COOKIE_NAME].value,
            HTTP_ORIGIN="https://testserver", **self.org_header,
        )

    def redeem(self, key_id, code, *, secure=True):
        return APIClient().post(
            BASE + "enrollment/redeem/", {"key_id": key_id, "connection_code": code}, format="json", secure=secure,
        )

    def test_key_audit_is_owner_and_tenant_scoped_to_lifecycle_events(self):
        key_id = self.create_key()
        another_id = self.create_key(name="Another key")
        for action, resource_id, organization, user, result in (
            ("key_disabled", key_id, self.org, self.user, "failure"),
            ("context_read", key_id, self.org, self.user, "success"),
            ("backup_tasks_read", key_id, self.org, self.user, "failure"),
            ("future_read", key_id, self.org, self.user, "success"),
            ("key_enabled", another_id, self.org, self.user, "success"),
            ("key_enabled", key_id, self.foreign_org, self.user, "success"),
            ("key_enabled", key_id, self.org, self.other, "success"),
        ):
            AuditLog.objects.create(
                organization=organization, user=user, action=f"agent_integration.{action}",
                resource_type="integration_api_key", resource_id=resource_id, result=result,
                request_id=f"fixture-{action}", metadata={"fixture": "not part of the drawer projection"},
            )
        path = BASE + f"keys/{key_id}/audit-logs/"
        response = self.console.get(path, {"resource_id": another_id}, **self.org_header)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["count"], 2)
        self.assertEqual([row["action"] for row in data["results"]], [
            "agent_integration.key_disabled", "agent_integration.key_created",
        ])
        self.assertEqual(set(data["results"][0]), {"id", "action", "result", "created_at", "request_id"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")

        response = self.console.get(path, {
            "action": "agent_integration.key_disabled", "result": "failure", "request_id": "fixture-key_disabled",
        }, **self.org_header)
        self.assertEqual(response.json()["data"]["count"], 1)
        self.assertEqual(self.console.get(path, {"action": "agent_integration.context_read"}, **self.org_header).status_code, 400)
        self.assertTrue(AuditLog.objects.filter(resource_id=key_id, action="agent_integration.context_read").exists())

        owner_other_org = Membership.objects.create(user=self.user, organization=self.foreign_org, role=Membership.Role.OWNER)
        self.assertEqual(self.console.get(path, HTTP_X_ORG_KEY=owner_other_org.organization.key).status_code, 404)
        other_console = APIClient()
        other_console.force_authenticate(self.other)
        self.assertEqual(other_console.get(path, **self.org_header).status_code, 404)
        self.assertEqual(self.runtime.get(path, **self.org_header).status_code, 401)

    def test_key_audit_filters_by_validated_time_bounds(self):
        key_id = self.create_key()
        path = BASE + f"keys/{key_id}/audit-logs/"
        events = []
        for timestamp in ("2026-12-03T00:59:59Z", "2026-12-03T01:00:00Z", "2026-12-03T02:00:00Z", "2026-12-03T02:00:01Z"):
            event = AuditLog.objects.create(
                organization=self.org, user=self.user, resource_type="integration_api_key",
                resource_id=key_id, action="agent_integration.key_enabled", result="success",
            )
            AuditLog.objects.filter(pk=event.pk).update(created_at=datetime.fromisoformat(timestamp))
            events.append(event.pk)
        bounds = {"start_date": "2026-12-03T09:00:00+08:00", "end_date": "2026-12-03T10:00:00+08:00"}
        response = self.console.get(path, {**bounds, "action": "agent_integration.key_enabled"}, **self.org_header)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([event["id"] for event in response.json()["data"]["results"]], events[1:3][::-1])
        with mock.patch("apps.audit.selectors.internal.audit_query.timezone.now", return_value=datetime.fromisoformat("2026-12-03T02:00:00Z")):
            preset = self.console.get(path, {"time_range": "1h", "action": "agent_integration.key_enabled"}, **self.org_header)
        self.assertEqual(preset.status_code, 200)
        self.assertEqual([event["id"] for event in preset.json()["data"]["results"]], events[1:][::-1])
        for invalid in (
            {"time_range": "unknown"},
            {**bounds, "time_range": "1h"},
            {"start_date": "invalid", "end_date": bounds["end_date"]},
            {"start_date": bounds["end_date"], "end_date": bounds["start_date"]},
            {"start_date": bounds["start_date"]},
        ):
            self.assertEqual(self.console.get(path, invalid, **self.org_header).status_code, 400)

    def test_key_audit_detail_is_scoped_and_projects_only_safe_fields(self):
        key_id = self.create_key()
        another_id = self.create_key(name="Another key")
        path = BASE + f"keys/{key_id}/audit-logs/"

        def make_event(**fields):
            defaults = {
                "organization": self.org, "user": self.user,
                "resource_type": "integration_api_key", "resource_id": key_id,
                "action": "agent_integration.enrollment_issued", "result": "success",
                "request_id": "detail-fixture", "request_method": "POST",
                "request_path": "/api/v1/agent-integration/keys/{key_id}/enrollment/",
                "metadata": {"http_status": 201, "private": "not returned"},
                "request_body": {"private": "not returned"},
            }
            return AuditLog.objects.create(**{**defaults, **fields})

        event = make_event()
        response = self.console.get(f"{path}{event.id}/", **self.org_header)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        fields = response.json()["data"]
        self.assertEqual(set(fields), {
            "id", "created_at", "action", "result", "request_id", "request_method", "request_path", "http_status", "error_code",
        })
        self.assertEqual(fields["http_status"], 201)
        self.assertEqual(fields["request_path"], event.request_path)
        for other in (
            make_event(resource_id=another_id), make_event(organization=self.foreign_org),
            make_event(user=self.other), make_event(action="agent_integration.context_read"),
            make_event(resource_type="unrelated"),
        ):
            self.assertEqual(self.console.get(f"{path}{other.id}/", **self.org_header).status_code, 404)
        self.assertEqual(self.runtime.get(f"{path}{event.id}/", **self.org_header).status_code, 401)
        self.console.force_authenticate(self.other)
        self.assertEqual(self.console.get(f"{path}{event.id}/", **self.org_header).status_code, 404)

    def test_enrollment_without_password_redeems_the_original_key_once(self):
        another_key_id = self.create_key(name="Another key")
        key_id = self.create_key()
        web = self.web_client(login_age=3600)
        self.assertEqual(web.post(
            BASE + f"keys/{key_id}/enrollment/", secure=True,
            HTTP_ORIGIN="https://testserver", **self.org_header,
        ).status_code, 403)
        self.assertEqual(self.issue(self.web_client(self.other), key_id).status_code, 404)
        issued_at = timezone.now()
        with (
            mock.patch("apps.agent_integration.services.enrollment.timezone.now", return_value=issued_at),
            mock.patch.object(get_user_model(), "check_password", side_effect=AssertionError("Enrollment must not verify passwords")),
        ):
            issued = self.issue(web, key_id)
        self.assertEqual(issued.status_code, 201)
        self.assertEqual(issued.headers["Cache-Control"], "no-store")
        grant = issued.json()["data"]
        self.assertEqual(set(grant), {"connection_code", "expires_at"})
        code = grant["connection_code"]
        stored = IntegrationKeyEnrollment.objects.get(api_key_id=key_id)
        self.assertEqual(stored.expires_at, issued_at + timedelta(minutes=30))
        self.assertEqual(datetime.fromisoformat(grant["expires_at"]), stored.expires_at)
        self.assertEqual(self.redeem(another_key_id, code).status_code, 403)
        self.assertEqual(self.redeem(key_id, code, secure=False).status_code, 403)
        temporary = APIClient(HTTP_AUTHORIZATION=f"Bearer {code}")
        self.assertEqual(temporary.get(BASE + "context/").status_code, 401)

        # Failed decryption issues no key and does not consume the token.
        with override_settings(HFL_INTEGRATION_KEYRING_FILE=""):
            unavailable = self.redeem(key_id, code)
        self.assertEqual(unavailable.status_code, 503)
        self.assertNotIn("secret", unavailable.json()["data"])
        stored.refresh_from_db()
        self.assertIsNone(stored.consumed_at)

        redeemed = self.redeem(key_id, code)
        self.assertEqual(redeemed.status_code, 200)
        self.assertEqual(redeemed.headers["Cache-Control"], "no-store")
        self.assertEqual(redeemed.json()["data"]["key_id"], key_id)
        self.assertTrue(redeemed.json()["data"]["secret"] == self.raw_key)
        self.assertFalse(IntegrationDeviceCredential.objects.exists())
        self.assertEqual(self.redeem(key_id, code).status_code, 403)
        self.assertEqual(self.runtime.get(BASE + "context/").json()["data"]["key_id"], key_id)
        self.assertEqual(self.runtime.get(BASE + "backup-tasks/").status_code, 200)
        with override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS=[key_id]):
            self.assertEqual(self.runtime.get(BASE + "wizard/candidates/", {"kind": "source"}, secure=True).status_code, 200)
        self.assertEqual(self.reveal(web, key_id, data={}).status_code, 400)
        events = AuditLog.objects.filter(resource_id=key_id, action__startswith="agent_integration.enrollment_")
        self.assertEqual(sorted(e.metadata["http_status"] for e in events), [200, 201, 503])
        self.assertTrue(all(not e.request_body and not e.request_query for e in events))
        self.assertTrue(all(code not in str(e.metadata) and self.raw_key not in str(e.metadata) for e in events))

    def test_enrollment_keeps_console_session_csrf_and_ownership_checks(self):
        key_id = self.create_key()
        path = BASE + f"keys/{key_id}/enrollment/"
        web = self.web_client()
        self.assertIn(APIClient().post(path, {}, format="json", secure=True).status_code, (401, 403))
        self.assertEqual(web.post(path, {}, format="json", secure=True, HTTP_ORIGIN="https://testserver", **self.org_header).status_code, 403)
        self.assertEqual(self.issue(self.web_client(self.other), key_id).status_code, 404)
        csrf = web.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertIn(web.post(path, {}, format="json", secure=True, HTTP_X_CSRFTOKEN=csrf,
                               HTTP_ORIGIN="https://testserver", HTTP_X_ORG_KEY=self.foreign_org.key).status_code, (403, 404))
        self.assertEqual(web.post(path, {}, format="json", HTTP_X_CSRFTOKEN=csrf, **self.org_header).status_code, 403)
        self.assertIn(self.runtime.post(path, {}, format="json", secure=True, **self.org_header).status_code, (401, 403))
        header = APIClient()
        header.credentials(HTTP_AUTHORIZATION=f"Bearer {web.cookies['access_token'].value}")
        self.assertEqual(header.post(path, {}, format="json", secure=True, **self.org_header).status_code, 403)
        support = self.web_client()
        session = support.session
        session[SUPPORT_SESSION_KEY] = self.org.key
        session.save()
        self.assertEqual(self.issue(support, key_id).status_code, 403)
        self.assertFalse(IntegrationKeyEnrollment.objects.exists())

    def test_passwordless_account_can_issue_enrollment_but_still_cannot_reveal_key(self):
        key_id = self.create_key()
        self.user.set_unusable_password()
        self.user.save(update_fields=["password"])
        web = self.web_client()
        self.assertEqual(self.issue(web, key_id).status_code, 201)
        response = self.reveal(web, key_id)
        self.assertEqual(response.status_code, 403)
        self.assertIn("INTEGRATION.REVEAL_PASSWORD_UNAVAILABLE", str(response.data))

    @mock.patch("apps.agent_integration.services.reveal_verification.time", return_value=1_700_000_000)
    def test_enrollment_retains_its_own_rate_limit_without_consuming_password_attempts(self, _clock):
        first = self.create_key()
        second = self.create_key(name="Second integration")
        web = self.web_client()
        for _ in range(10):
            self.assertEqual(self.issue(web, first).status_code, 201)
        blocked = self.issue(web, second)
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
        self.assertEqual(self.reveal(web, first).status_code, 200)

    def test_device_credentials_expire_and_parent_disable_revokes_them(self):
        key_id = self.create_key()
        path = BASE + f"keys/{key_id}/"
        # Previously enrolled devices must remain usable until expiry or revocation.
        def legacy_device(expires_at):
            credential = "hfl_api_" + secrets.token_hex(32)
            IntegrationDeviceCredential.objects.create(
                api_key_id=key_id, expires_at=expires_at,
                credential_digest=hashlib.sha256(credential.encode("ascii")).hexdigest(),
            )
            return APIClient(HTTP_AUTHORIZATION=f"Bearer {credential}")

        expires = timezone.now() + timedelta(days=15)
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=expires)
        first = legacy_device(expires)
        self.assertEqual(IntegrationDeviceCredential.objects.get(api_key_id=key_id).expires_at, expires)
        IntegrationDeviceCredential.objects.filter(api_key_id=key_id).update(expires_at=timezone.now())
        expired = first.get(BASE + "context/")
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json()["data"]["code"], "AGENT_INTEGRATION.DEVICE_EXPIRED")
        second = legacy_device(expires)
        self.assertEqual(second.get(BASE + "context/").status_code, 200)
        for operation, reason in (("disable", "KEY_DISABLED"), ("enable", "DEVICE_REVOKED")):
            self.assertEqual(self.console.patch(path, {"operation": operation}, format="json", **self.org_header).status_code, 204)
            rejected = second.get(BASE + "context/")
            self.assertEqual(rejected.status_code, 401)
            self.assertTrue(rejected.headers["WWW-Authenticate"].startswith("Bearer"))
            self.assertEqual(rejected.json()["data"]["code"], f"AGENT_INTEGRATION.{reason}")
        self.assertFalse(IntegrationDeviceCredential.objects.filter(api_key_id=key_id).exists())
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 200)
        self.assertEqual(self.console.delete(path, **self.org_header).status_code, 204)
        self.assertEqual(second.get(BASE + "context/").json()["data"]["code"], "AGENT_INTEGRATION.KEY_REVOKED")
        IntegrationRevokedDevice.objects.filter(api_key_id=key_id).update(forget_after=timezone.now())
        self.assertEqual(second.get(BASE + "context/").json()["data"]["code"], "AGENT_INTEGRATION.CREDENTIAL_INVALID")

    def test_expired_parent_key_and_lost_membership_report_distinct_reasons(self):
        key_id = self.create_key()
        code = self.issue(self.web_client(), key_id).json()["data"]["connection_code"]
        credential = self.redeem(key_id, code).json()["data"]["secret"]
        client = APIClient(HTTP_AUTHORIZATION=f"Bearer {credential}")
        self.assertEqual(client.get(BASE + "context/").status_code, 200)
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        response = client.get(BASE + "context/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["data"]["code"], "AGENT_INTEGRATION.IDENTITY_UNAVAILABLE")
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=timezone.now())
        response = client.get(BASE + "context/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["data"]["code"], "AGENT_INTEGRATION.KEY_EXPIRED")

    def test_old_pending_codes_are_not_accepted_by_new_flow(self):
        key_id = self.create_key()
        for prefix in ("", "hfl-device-enrollment-v1:"):
            with self.subTest(prefix=prefix):
                code = "hfl_connect_" + secrets.token_hex(32)
                IntegrationKeyEnrollment.objects.update_or_create(
                    api_key_id=key_id, defaults={
                        "expires_at": timezone.now() + timedelta(minutes=3),
                        "code_digest": hashlib.sha256((prefix + code).encode("ascii")).hexdigest(),
                    },
                )
                self.assertEqual(self.redeem(key_id, code).status_code, 403)
        self.assertFalse(IntegrationDeviceCredential.objects.exists())

    def test_enrollment_deadline_does_not_outlast_the_api_key(self):
        key_id = self.create_key()
        expires_at = timezone.now() + timedelta(minutes=7)
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=expires_at)

        response = self.issue(self.web_client(), key_id)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(datetime.fromisoformat(response.json()["data"]["expires_at"]), expires_at)
        self.assertEqual(IntegrationKeyEnrollment.objects.get(api_key_id=key_id).expires_at, expires_at)

    def test_expired_replaced_and_disabled_enrollments_never_redeem(self):
        key_id = self.create_key()
        web = self.web_client()
        def issue_code():
            response = self.issue(web, key_id)
            self.assertEqual(response.status_code, 201)
            return response.json()["data"]["connection_code"]

        replaced = issue_code()
        expired = issue_code()
        self.assertEqual(self.redeem(key_id, replaced).status_code, 403)
        IntegrationKeyEnrollment.objects.filter(api_key_id=key_id).update(expires_at=timezone.now())
        self.assertEqual(self.redeem(key_id, expired).status_code, 403)
        disabled = issue_code()
        path = BASE + f"keys/{key_id}/"
        for operation in ("disable", "enable"):
            self.assertEqual(self.console.patch(path, {"operation": operation}, format="json", **self.org_header).status_code, 204)
            self.assertEqual(self.redeem(key_id, disabled).status_code, 403)
        removed = issue_code()
        self.assertEqual(self.console.delete(path, **self.org_header).status_code, 204)
        self.assertEqual(self.redeem(key_id, removed).status_code, 403)

    def test_enrollment_requires_current_membership(self):
        key_id = self.create_key()
        code = self.issue(self.web_client(), key_id).json()["data"]["connection_code"]
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        self.assertEqual(self.redeem(key_id, code).status_code, 403)

    def test_context_reports_only_the_authenticated_users_key_expiration(self):
        key_id = self.create_key(lifetimeMonths=0)
        response = self.runtime.get(BASE + "context/")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["data"]["key_expires_at"])
        expires_at = timezone.now() + timedelta(days=12)
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=expires_at)
        response = self.runtime.get(BASE + "context/")
        data = response.json()["data"]
        self.assertEqual(data["user"]["name"], self.user.get_username())
        self.assertEqual(datetime.fromisoformat(data["key_expires_at"]), expires_at)
        self.assertNotIn(self.raw_key, response.content.decode())
        self.assertNotIn(self.digest, response.content.decode())
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=timezone.now())
        expired = self.runtime.get(BASE + "context/")
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json()["data"]["code"], "AGENT_INTEGRATION.KEY_EXPIRED")
        self.assertNotIn("key_expires_at", expired.json()["data"])

    def test_read_and_delete_the_same_key(self):
        key_id = self.create_key()
        response = self.runtime.get(BASE + "context/")
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(data["key_id"], key_id)
        self.assertEqual(data["organization"]["key"], self.org.key)
        self.assertEqual(data["user"]["id"], self.user.pk)
        for status in (Task.Status.SUCCESS, Task.Status.RUNNING):
            Task.objects.create(
                organization_id=self.org.pk, task_type=Task.Type.BACKUP, status=status,
                display_name="Not in task summary", request_payload={"private": "not in summary"},
            )
        Task.objects.create(organization_id=self.org.pk, task_type=Task.Type.RESTORE, display_name="Excluded restore")
        Task.objects.create(organization_id=self.foreign_org.pk, task_type=Task.Type.BACKUP, display_name="Excluded tenant")
        page = self.runtime.get(BASE + "backup-tasks/?page_size=1")
        self.assertEqual(page.status_code, 200, page.data)
        self.assertTrue(page.json()["data"]["has_next"])
        self.assertEqual(len(page.json()["data"]["tasks"]), 1)
        last = self.runtime.get(BASE + "backup-tasks/?page_size=1&page=2").json()["data"]
        self.assertFalse(last["has_next"])
        self.assertEqual(set(last["tasks"][0]), {"task_uuid", "status", "created_at", "started_at", "finished_at", "detail_path"})
        self.assertEqual(self.console.delete(BASE + f"keys/{key_id}/", **self.org_header).status_code, 204)
        self.assertEqual(self.runtime.get(BASE + "backup-tasks/").status_code, 401)
        events = AuditLog.objects.filter(resource_id=key_id, organization=self.org)
        self.assertEqual(set(events.values_list("action", flat=True)), {
            "agent_integration.key_created", "agent_integration.context_read",
            "agent_integration.backup_tasks_read", "agent_integration.key_deleted",
        })
        self.assertTrue(events.filter(error_code="ACCESS_401").exists())
        self.assertTrue(all(not e.request_body and not e.request_query for e in events))

    def test_key_cannot_change_tenant_manage_keys_or_write(self):
        key_id = self.create_key()
        self.assertEqual(self.runtime.get(BASE + "backup-tasks/", HTTP_X_ORG_KEY=self.foreign_org.key).status_code, 403)
        self.assertEqual(self.runtime.get(BASE + "context/?org=integration-other").status_code, 403)
        session = self.runtime.session
        session[SUPPORT_SESSION_KEY] = self.org.key
        session.save()
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 403)
        self.runtime.cookies.clear()
        self.assertIn(self.runtime.post(BASE + "backup-tasks/", {}).status_code, (403, 405))
        self.assertIn(self.runtime.get(BASE + "keys/", **self.org_header).status_code, (401, 403))
        self.assertIn(self.runtime.get("/api/v1/tasks/", **self.org_header).status_code, (401, 403))
        self.console.force_authenticate(self.other)
        self.assertEqual(self.console.get(BASE + "keys/", **self.org_header).json()["data"]["keys"], [])
        self.assertEqual(self.console.delete(BASE + f"keys/{key_id}/", **self.org_header).status_code, 404)

    def test_no_digest_auth_and_checks_expiry_or_membership(self):
        key_id = self.create_key()
        digest_client = APIClient()
        digest_client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.digest}")
        self.assertEqual(digest_client.get(BASE + "context/").status_code, 401)
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 401)
        self.member.is_active = True
        self.member.save(update_fields=["is_active"])
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 401)

    def test_task_permission_denial_is_audited(self):
        key_id = self.create_key()
        with mock.patch("apps.agent_integration.api.views.IsOrgReader.has_permission", return_value=False):
            self.assertEqual(self.runtime.get(BASE + "backup-tasks/").status_code, 403)
        self.assertTrue(AuditLog.objects.filter(resource_id=key_id, error_code="ACCESS_403").exists())

    def test_browser_mutations_require_csrf_and_lists_redact(self):
        web = APIClient(enforce_csrf_checks=True)
        web.cookies["access_token"] = str(RefreshToken.for_user(self.user).access_token)
        body = {"name": "Test key"}
        self.assertEqual(web.post(BASE + "keys/", body, format="json", **self.org_header).status_code, 403)
        self.assertEqual(web.get(BASE + "keys/", **self.org_header).status_code, 200)
        csrf = web.cookies[settings.CSRF_COOKIE_NAME].value
        created = web.post(BASE + "keys/", body, format="json", HTTP_X_CSRFTOKEN=csrf, **self.org_header)
        self.assertEqual(created.status_code, 201)
        key = IntegrationApiKey.objects.get(pk=created.json()["data"]["id"])
        digest, value = key.key_digest, load_secret(key)
        listing = web.get(BASE + "keys/", **self.org_header).json()["data"]
        self.assertNotIn(digest, str(listing))
        self.assertTrue(value not in str(listing))

    def report_task(self, state, when, *, org=None, **fields):
        row = Task.objects.create(
            organization_id=(org or self.org).pk, task_type=Task.Type.BACKUP,
            display_name="Report fixture", status=state, **fields,
        )
        Task.objects.filter(pk=row.pk).update(created_at=when)
        return row

    def report_window(self, start, end):
        return {"start": start.isoformat(), "end": end.isoformat()}

    def test_operations_report_has_half_open_window_and_totals_not_limited_by_examples(self):
        key_id = self.create_key()
        now = timezone.now()
        start, end = now - timedelta(hours=4), now - timedelta(hours=1)
        for _ in range(23):
            self.report_task(Task.Status.FAILED, start)
        self.report_task(Task.Status.SUCCESS, end - timedelta(seconds=1))
        self.report_task(Task.Status.SUCCESS, end)
        self.report_task(Task.Status.SUCCESS, start, org=self.foreign_org)
        old_running = self.report_task(Task.Status.RUNNING, start - timedelta(hours=1), started_at=start)
        path = BASE + "reports/backup-operations/"
        response = self.runtime.get(path, self.report_window(start, end))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = response.json()["data"]
        self.assertEqual(data["schema"], "hfl.ops-report.v1")
        self.assertEqual(data["organization"], self.org.key)
        self.assertEqual(data["summary"]["tasks"], 24)
        self.assertEqual(data["summary"]["success_denominator"], 24)
        self.assertEqual(data["summary"]["success_rate_percent"], 4.17)
        self.assertEqual(data["summary"]["status_counts"]["success"], 1)
        self.assertEqual(data["summary"]["current_long_running"], 1)
        self.assertLess(len(data["examples"]), 23)
        self.assertIn(str(old_running.task_uuid), [row["task_uuid"] for row in data["examples"]])
        self.assertTrue(AuditLog.objects.filter(resource_id=key_id, action="agent_integration.backup_operations_report_read").exists())
        self.assertEqual(self.runtime.get(path, self.report_window(start, end), HTTP_X_ORG_KEY=self.foreign_org.key).status_code, 403)
        self.assertIn(self.runtime.post(path, {}).status_code, (403, 405))
        IntegrationApiKey.objects.filter(pk=key_id).update(revoked_at=now)
        self.assertEqual(self.runtime.get(path, self.report_window(start, end)).status_code, 401)

    def test_report_validates_offset_and_bounded_window(self):
        self.create_key()
        endpoint = BASE + "reports/backup-operations/"
        now = timezone.now()
        for params in (
            {"start": now.replace(tzinfo=None).isoformat(), "end": now.isoformat()},
            self.report_window(now - timedelta(days=32), now),
            self.report_window(now, now),
            dict(self.report_window(now - timedelta(hours=1), now), overdue_minutes=0),
        ):
            with self.subTest(params=params):
                self.assertEqual(self.runtime.get(endpoint, params).status_code, 400)
        offset = now.astimezone(datetime_timezone(timedelta(hours=8)))
        empty = self.runtime.get(endpoint, self.report_window(offset - timedelta(hours=1), offset))
        self.assertEqual(empty.status_code, 200)
        self.assertIsNone(empty.json()["data"]["summary"]["success_rate_percent"])

    def test_failure_report_projects_only_verified_diagnostics_and_retry_lineage(self):
        self.create_key()
        now = timezone.now()
        start = now - timedelta(hours=4)
        task = self.report_task(Task.Status.FAILED, start, error_code="CACHE_SPACE_INSUFFICIENT",
                                error_message="private report fixture", request_payload={"value": "do not expose"})
        TaskStep.objects.create(task=task, step_name="kopia_snapshot", step_index=1, status=TaskStep.Status.FAILED)
        self.report_task(Task.Status.SUCCESS, start + timedelta(hours=1), replaces_task=task, finished_at=now)
        unknown = self.report_task(Task.Status.FAILED, start, error_code="CUSTOM_SENSITIVE_DETAIL")
        TaskStep.objects.create(task=unknown, step_name="private arbitrary step", step_index=1, status=TaskStep.Status.FAILED)
        self.report_task(Task.Status.SUCCESS, start, org=self.foreign_org, replaces_task=unknown, finished_at=now)
        self.report_task(Task.Status.TIMEOUT, start)
        response = self.runtime.get(BASE + "reports/backup-failures/", self.report_window(start, now))
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(data["summary"]["failures"], 3)
        self.assertEqual(data["summary"]["by_category"]["storage_capacity"], 1)
        self.assertEqual(data["summary"]["by_category"]["unknown"], 1)
        self.assertEqual(data["summary"]["by_category"]["timeout"], 1)
        rows = {item["task_uuid"]: item for item in data["examples"]}
        self.assertEqual(rows[str(task.task_uuid)]["failed_step"], "kopia_snapshot")
        self.assertTrue(rows[str(task.task_uuid)]["verified_retry_success"])
        self.assertFalse(rows[str(unknown.task_uuid)]["verified_retry_success"])
        self.assertIsNone(rows[str(unknown.task_uuid)]["failed_step"])
        for hidden in ("private report fixture", "do not expose", "CUSTOM_SENSITIVE_DETAIL", "private arbitrary step"):
            self.assertNotIn(hidden, str(data))

    def protection_config(self, index, *, org=None, policy=None):
        return BackupConfig.objects.create(
            organization_id=(org or self.org).pk, name="Protection report fixture", source_type="agent",
            source_ref_id=index, repository_id=11, backup_policy_id=policy.pk if policy else None,
        )

    def test_protection_report_uses_account_permissions_and_does_not_claim_missed_schedule(self):
        key_id = self.create_key()
        now = timezone.now()
        disabled = BackupPolicy.objects.create(organization_id=self.org.pk, name="Disabled policy", is_active=False)
        missing = self.protection_config(1)
        older = self.protection_config(2, policy=disabled)
        self.protection_config(3, org=self.foreign_org)
        for config, org, age, label in [(older, self.org, 48, "old"), (missing, self.foreign_org, 1, "private")]:
            point = BackupSourceSnapshot.objects.create(
                organization_id=org.pk, backup_config_id=config.pk, source_type=config.source_type,
                source_ref_id=config.source_ref_id, repository_id=config.repository_id, task_id=99,
                snapshot_uid=label, idempotency_key=label, status=BackupSourceSnapshot.Status.AVAILABLE,
            )
            BackupSourceSnapshot.objects.filter(pk=point.pk).update(created_at=now - timedelta(hours=age))
        path = BASE + "reports/protection-gaps/"
        self.assertEqual(self.runtime.get(path).status_code, 200)
        with override_settings(HFL_INTEGRATION_PROTECTION_REPORT_KEY_IDS={key_id}):
            response = self.runtime.get(path, {"max_snapshot_age_hours": 24})
            self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(data["scope"]["scheduled_execution_coverage"], "unknown")
        self.assertFalse(data["scope"]["restore_verified"])
        self.assertEqual(data["summary"]["visible_backup_configurations"], 2)
        self.assertEqual(data["summary"]["policy_counts"]["missing"], 1)
        self.assertEqual(data["summary"]["policy_counts"]["disabled"], 1)
        points = {item["backup_config_id"]: item for item in data["examples"]}
        self.assertEqual(points[missing.pk]["recovery_point_state"], "none_visible")
        self.assertEqual(points[older.pk]["recovery_point_state"], "older_than_threshold")
        self.assertNotIn("private", str(data))

    def test_enterprise_protection_report_filters_configs_and_redacts_hidden_policy_state(self):
        if get_authz_provider() is None:
            self.skipTest("Requires the platform extension")
        from apps.membership.models import CustomOrganizationRole, MemberRole, ResourceOwner

        key_id = self.create_key()
        role = CustomOrganizationRole.objects.create(
            organization=self.org, key="protection-report-reader", name="Protection report reader",
            permissions=["protection.backup_configurations.view"],
        )
        MemberRole.objects.filter(organization=self.org, user=self.user).update(role=role.key, resource_scope="own")
        policy = BackupPolicy.objects.create(organization_id=self.org.pk, name="Private policy", is_active=False)
        visible = self.protection_config(1, policy=policy)
        hidden = self.protection_config(2)
        for config, owner in [(visible, self.user), (hidden, self.other)]:
            ResourceOwner.objects.create(organization=self.org, resource_type="backup_config", resource_id=config.pk, owner=owner)
        with override_settings(HFL_INTEGRATION_PROTECTION_REPORT_KEY_IDS={key_id}):
            response = self.runtime.get(BASE + "reports/protection-gaps/")
        self.assertEqual(response.status_code, 200, response.data)
        data = response.json()["data"]
        self.assertEqual(data["summary"]["visible_backup_configurations"], 1)
        self.assertEqual([(item["backup_config_id"], item["policy_state"]) for item in data["examples"]], [(visible.pk, "unknown")])

    def test_enterprise_resource_filter_runs_before_pagination(self):
        if get_authz_provider() is None:
            self.skipTest("Requires the platform extension")
        from apps.membership.models import CustomOrganizationRole, MemberRole, ResourceOwner
        from apps.node.models import Node

        self.create_key()
        role = CustomOrganizationRole.objects.create(
            organization=self.org, key="integration-reader", name="Integration reader",
            permissions=["operations.tasks.view"],
        )
        MemberRole.objects.filter(organization=self.org, user=self.user).update(role=role.key, resource_scope="own")
        visible_task = None
        for owner in (self.user, self.other):
            node = Node.objects.create(organization=self.org, name=f"Host {owner.pk}", role="agent")
            ResourceOwner.objects.create(organization=self.org, resource_type="node", resource_id=node.pk, owner=owner)
            task = Task.objects.create(organization_id=self.org.pk, task_type=Task.Type.BACKUP, display_name="Test backup")
            TaskResource.objects.create(
                task=task, resource_type="backup_source", resource_subtype="agent", resource_id=node.pk, is_primary=True,
            )
            if owner == self.user:
                visible_task = task
        response = self.runtime.get(BASE + "backup-tasks/?page_size=1")
        self.assertEqual(response.status_code, 200, response.data)
        page = response.json()["data"]
        self.assertEqual([task["task_uuid"] for task in page["tasks"]], [str(visible_task.task_uuid)])
        self.assertFalse(page["has_next"])
        now = timezone.now()
        report = self.runtime.get(BASE + "reports/backup-operations/", self.report_window(now - timedelta(minutes=5), now))
        self.assertEqual(report.status_code, 200, report.data)
        self.assertEqual(report.json()["data"]["summary"]["tasks"], 1)
        audit = self.console.get("/api/v1/audits/", {"resource_type": "integration_api_key"}, **self.org_header)
        self.assertEqual(audit.status_code, 403)
        role.permissions = []
        role.save(update_fields=["permissions"])
        self.assertEqual(self.runtime.get(BASE + "backup-tasks/").status_code, 403)

    def test_lifetime_choices_use_calendar_months_and_support_never(self):
        now = datetime(2028, 1, 31, 12, tzinfo=UTC)
        expected = {
            1: datetime(2028, 2, 29, 12, tzinfo=UTC),
            3: datetime(2028, 4, 30, 12, tzinfo=UTC),
            6: datetime(2028, 7, 31, 12, tzinfo=UTC),
            12: datetime(2029, 1, 31, 12, tzinfo=UTC),
            36: datetime(2031, 1, 31, 12, tzinfo=UTC),
            0: None,
        }
        with mock.patch("apps.agent_integration.services.keys.timezone.now", return_value=now):
            for months, expiry in expected.items():
                with self.subTest(months=months):
                    key_id = self.create_key(lifetimeMonths=months)
                    self.assertEqual(IntegrationApiKey.objects.get(pk=key_id).expires_at, expiry)
        bad = self.console.post(BASE + "keys/", {
            "name": "Invalid lifetime", "lifetimeMonths": 2,
        }, format="json", **self.org_header)
        self.assertEqual(bad.status_code, 400)

    def test_custom_expiration_keeps_the_selected_instant(self):
        now = datetime(2028, 1, 31, 12, tzinfo=UTC)
        with mock.patch("apps.agent_integration.services.keys.timezone.now", return_value=now):
            key_id = self.create_key(expiresAt="2028-02-29T18:15:37+08:00")
            default_key_id = self.create_key()
        self.assertEqual(
            IntegrationApiKey.objects.get(pk=key_id).expires_at,
            datetime(2028, 2, 29, 10, 15, 37, tzinfo=UTC),
        )
        self.assertEqual(IntegrationApiKey.objects.get(pk=default_key_id).expires_at, datetime(2028, 2, 29, 12, tzinfo=UTC))

    def test_rejects_ambiguous_or_non_future_custom_expiration(self):
        now = datetime(2028, 1, 31, 12, tzinfo=UTC)
        invalid = [
            {"expiresAt": "2028-01-31T11:59:59Z"},
            {"expiresAt": "2028-01-31T12:00:00Z"},
            {"expiresAt": "2028-02-29T18:15:37"},
            {"expiresAt": "2028-02-29"},
            {"expiresAt": "not a date"},
            {"expiresAt": None},
            {"expiresAt": "2028-02-29T18:15:37Z", "lifetimeMonths": 0},
        ]
        with mock.patch("apps.agent_integration.services.keys.timezone.now", return_value=now):
            for expiry in invalid:
                with self.subTest(expiry=expiry):
                    response = self.console.post(BASE + "keys/", {"name": "Invalid expiry", **expiry}, format="json", **self.org_header)
                    self.assertEqual(response.status_code, 400, response.data)
                    self.assertIn("expires_at", [field["field"] for field in response.json()["data"]["errors"]])
        self.assertFalse(IntegrationApiKey.objects.filter(user=self.user).exists())

    @override_settings(HFL_INTEGRATION_KEY_LIMIT_PER_USER=2)
    def test_limit_counts_disabled_and_expired_keys_across_organizations(self):
        Membership.objects.create(user=self.user, organization=self.foreign_org, role=Membership.Role.OWNER)
        first_id = self.create_key(lifetimeMonths=0)
        second_id = self.create_key(lifetimeMonths=1)
        self.assertEqual(self.console.patch(
            BASE + f"keys/{first_id}/", {"operation": "disable"}, format="json", **self.org_header,
        ).status_code, 204)
        IntegrationApiKey.objects.filter(pk=second_id).update(expires_at=timezone.now() - timedelta(seconds=1))

        foreign = {"HTTP_X_ORG_KEY": self.foreign_org.key}
        payload = self.console.get(BASE + "keys/", **foreign).json()["data"]
        self.assertEqual(payload["keys"], [])
        self.assertEqual(payload["quota"], {"used": 2, "limit": 2})
        rejected = self.console.post(BASE + "keys/", {"name": "Over quota"}, format="json", **foreign)
        self.assertEqual(rejected.status_code, 409)
        problem = rejected.json()["data"]
        self.assertEqual(problem["code"], "AGENT_INTEGRATION.KEY_LIMIT_REACHED")
        self.assertEqual(problem["meta"], {"used": 2, "limit": 2})
        self.assertEqual(IntegrationApiKey.objects.filter(user=self.user).count(), 2)

        self.assertEqual(self.console.delete(BASE + f"keys/{first_id}/", **self.org_header).status_code, 204)
        accepted = self.console.post(BASE + "keys/", {"name": "New organization key"}, format="json", **foreign)
        self.assertEqual(accepted.status_code, 201)
        self.assertEqual(IntegrationApiKey.objects.filter(user=self.user, revoked_at__isnull=True).count(), 2)

        self.console.force_authenticate(self.other)
        other = self.console.post(BASE + "keys/", {"name": "Other user's key"}, format="json", **self.org_header)
        self.assertEqual(other.status_code, 201)
        self.assertEqual(self.console.get(BASE + "keys/", **self.org_header).json()["data"]["quota"], {"used": 1, "limit": 2})

    def test_limit_can_be_set_to_zero_without_invalidating_existing_keys(self):
        key_id = self.create_key()
        with override_settings(HFL_INTEGRATION_KEY_LIMIT_PER_USER=0):
            response = self.console.get(BASE + "keys/", **self.org_header).json()["data"]
            self.assertEqual(response["quota"], {"used": 1, "limit": 0})
            self.assertEqual(response["keys"][0]["id"], key_id)
            self.assertEqual(self.runtime.get(BASE + "context/").status_code, 200)
            rejected = self.console.post(BASE + "keys/", {"name": "Blocked"}, format="json", **self.org_header)
            self.assertEqual(rejected.status_code, 409)

    def test_reuse_disable_enable_delete_and_call_history(self):
        key_id = self.create_key(lifetimeMonths=0)
        path = BASE + f"keys/{key_id}/"
        initial = IntegrationApiKey.objects.get(pk=key_id)

        web = self.web_client()
        self.assertEqual(self.reveal(web, key_id).status_code, 200)
        self.assertEqual(IntegrationApiKey.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.console.patch(path, {"operation": "disable"}, format="json", **self.org_header).status_code, 204)
        self.assertEqual(self.reveal(web, key_id).status_code, 400)
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 401)
        self.assertEqual(self.console.patch(path, {"operation": "enable"}, format="json", **self.org_header).status_code, 204)
        self.assertEqual(self.reveal(web, key_id).status_code, 200)
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 200)
        self.assertEqual(self.runtime.get(BASE + "backup-tasks/?page_size=0").status_code, 400)
        self.assertEqual(self.console.delete(path, **self.org_header).status_code, 204)
        self.assertEqual(self.console.patch(path, {"operation": "enable"}, format="json", **self.org_header).status_code, 404)
        self.assertEqual(self.reveal(web, key_id).status_code, 400)
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 401)
        self.assertEqual(self.console.get(BASE + "keys/", **self.org_header).json()["data"]["keys"], [])
        self.assertEqual(IntegrationApiKey.objects.get(pk=key_id).expires_at, initial.expires_at)
        self.assertFalse(IntegrationApiKeySecret.objects.filter(api_key_id=key_id).exists())

        response = self.console.get("/api/v1/audits/", {
            "resource_type": "integration_api_key", "resource_id": key_id,
        }, **self.org_header)
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.json()["data"]["results"]
        self.assertTrue(rows)
        self.assertEqual({row["resource_id"] for row in rows}, {key_id})
        self.assertIn(("GET", BASE + "context/", 401), {
            (row["request_method"], row["request_path"], row["http_status"]) for row in rows
        })
        self.assertIn(("agent_integration.backup_tasks_read", 400), {
            (row["action"], row["http_status"]) for row in rows
        })
        self.assertNotIn(self.raw_key, str(rows))
        self.assertNotIn(self.digest, str(rows))

    def test_reveal_requires_password_every_time_even_with_a_new_console_session(self):
        key_id = self.create_key()
        with mock.patch("apps.agent_integration.api.views.load_secret", wraps=load_secret) as decrypt:
            fresh = self.web_client()
            missing = self.reveal(fresh, key_id, data={})
            self.assertEqual(missing.status_code, 400)
            self.assertIn("INTEGRATION.REVEAL_PASSWORD_REQUIRED", str(missing.data))
            wrong = self.reveal(fresh, key_id, data={"password": self.password.strip()})
            self.assertEqual(wrong.status_code, 403)
            self.assertIn("INTEGRATION.REVEAL_PASSWORD_INVALID", str(wrong.data))
            decrypt.assert_not_called()

            # No need to log out and back in: correct password works on an old session.
            aged = self.web_client(login_age=3600)
            response = self.reveal(aged, key_id)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertTrue(response.json()["data"]["secret"] == self.raw_key)
            self.assertEqual(self.reveal(aged, key_id, data={}).status_code, 400)
            self.assertEqual(decrypt.call_count, 1)
        rows = AuditLog.objects.filter(resource_id=key_id, action="agent_integration.key_revealed")
        self.assertEqual(sorted(row.metadata["http_status"] for row in rows), [200, 400, 400, 403])
        self.assertTrue(all(not row.request_body and not row.request_query for row in rows))
        self.assertTrue(all(self.raw_key not in str(row.metadata) and self.password not in str(row.metadata) for row in rows))

    def test_reveal_still_requires_csrf_https_cookie_and_owner(self):
        key_id = self.create_key()
        path = BASE + f"keys/{key_id}/reveal/"
        web = self.web_client()
        body = {"password": self.password}
        self.assertEqual(web.post(path, body, format="json", secure=True, HTTP_ORIGIN="https://testserver", **self.org_header).status_code, 403)
        self.assertEqual(self.reveal(self.web_client(self.other), key_id).status_code, 404)
        support = self.web_client()
        session = support.session
        session[SUPPORT_SESSION_KEY] = self.org.key
        session.save()
        self.assertEqual(self.reveal(support, key_id).status_code, 403)
        foreign = self.reveal(web, key_id, HTTP_X_ORG_KEY=self.foreign_org.key)
        self.assertIn(foreign.status_code, (403, 404))
        csrf = web.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(web.post(path, body, format="json", HTTP_X_CSRFTOKEN=csrf, **self.org_header).status_code, 403)
        self.assertIn(self.runtime.post(path, body, format="json", secure=True, **self.org_header).status_code, (401, 403))
        header = APIClient()
        header.credentials(HTTP_AUTHORIZATION=f"Bearer {web.cookies['access_token'].value}")
        self.assertEqual(header.post(path, body, format="json", secure=True, **self.org_header).status_code, 403)

    def test_passwordless_account_cannot_bypass_password_confirmation(self):
        key_id = self.create_key()
        self.user.set_unusable_password()
        self.user.save(update_fields=["password"])
        with mock.patch("apps.agent_integration.api.views.load_secret") as decrypt:
            response = self.reveal(self.web_client(), key_id)
            decrypt.assert_not_called()
        self.assertEqual(response.status_code, 403)
        self.assertIn("INTEGRATION.REVEAL_PASSWORD_UNAVAILABLE", str(response.data))
        self.assertNotIn("secret", response.data)

    @mock.patch("apps.agent_integration.services.reveal_verification.time", return_value=1_700_000_000)
    def test_password_attempt_limit_is_shared_across_owned_keys(self, _clock):
        first = self.create_key()
        second = self.create_key(name="Second integration")
        web = self.web_client()
        for _ in range(5):
            self.assertEqual(self.reveal(web, first, data={"password": "incorrect fixture"}).status_code, 403)
        with mock.patch("apps.agent_integration.api.views.load_secret") as decrypt:
            blocked = self.reveal(web, second)
            decrypt.assert_not_called()
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)

    def test_create_does_not_leave_a_key_if_encryption_is_unavailable(self):
        with override_settings(HFL_INTEGRATION_KEYRING_FILE=""):
            response = self.console.post(BASE + "keys/", {"name": "Must not persist"}, format="json", **self.org_header)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(IntegrationApiKey.objects.exists())
        self.assertFalse(IntegrationApiKeySecret.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="agent_integration.key_created").exists())

    def test_expired_or_legacy_revoked_keys_cannot_be_reenabled(self):
        key_id = self.create_key()
        path = BASE + f"keys/{key_id}/"
        self.console.patch(path, {"operation": "disable"}, format="json", **self.org_header)
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.console.patch(path, {"operation": "enable"}, format="json", **self.org_header).status_code, 400)
        IntegrationApiKey.objects.filter(pk=key_id).update(expires_at=None, revoked_at=timezone.now())
        self.assertEqual(self.console.patch(path, {"operation": "enable"}, format="json", **self.org_header).status_code, 404)
        self.assertEqual(self.runtime.get(BASE + "context/").status_code, 401)
