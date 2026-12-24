import hashlib
import secrets
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.protection.models import BackupConfig, BackupPolicy, FileFilterRule
from apps.task.models import Task
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/wizard/"
POLICY = {"rule_name": "Daily backup", "daily_time": "23:00", "schedule_timezone": "Asia/Shanghai",
          "retention_days": 90, "recent_points": 3}
FILTER = {"rule_name": "Logs and cache", "ignore_patterns": "*.log\n\n.cache/", "ignore_cache_directories": True}


class WizardRuleTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="wizard-rule@example.test")
        self.org = Organization.objects.create(name="Wizard rules", key="wizard-rules")
        Membership.objects.create(user=self.user, organization=self.org, role=Membership.Role.OWNER)
        self.api_key = "hfl_api_" + secrets.token_hex(32)
        self.key = IntegrationApiKey.objects.create(user=self.user, organization=self.org, name="Rules key", key_digest=self.digest(self.api_key))
        self.device = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=self.digest(self.device),
                                                   expires_at=timezone.now() + timedelta(hours=1))
        self.authenticate(self.device)

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def authenticate(self, value):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + value)

    def grants(self, *, write=True):
        keys = {str(self.key.pk)}
        return override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS=keys, HFL_INTEGRATION_WIZARD_RULE_KEY_IDS=keys if write else set())

    def draft(self, kind, selection):
        return self.client.post(BASE + "drafts/", {"request_id": str(uuid.uuid4()), "kind": kind, "selection": selection},
                                format="json", secure=True)

    def url(self, kind, selection):
        response = self.draft(kind, selection)
        self.assertEqual(response.status_code, 200, response.data)
        return BASE + "drafts/" + response.json()["data"]["id"] + "/"

    def confirmation(self, url):
        response = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        body = response.json()["data"]
        plan = body["checklist"]
        return plan, {"version": plan["version"], "confirmed": plan["operation"], "confirmation_token": body["confirmation_token"]}

    def submit(self, url, payload):
        return self.client.post(url + "submit/", payload, format="json", secure=True)

    def test_beginner_presets_create_advertised_schedule_and_retention(self):
        with self.grants():
            data = self.client.get(BASE + "help/", secure=True).json()["data"]
            flow = next(row for topic in data["topics"] for row in topic["flows"] if row["id"] == "1.4")
            options = flow["beginner_configuration"]
            self.assertEqual(options["without_policy"], "B4")
            self.assertEqual([row["code"] for row in options["policy_presets"]], ["B1", "B2", "B3"])
            for card, cron in zip(options["policy_presets"], ("0 */1 * * *", "0 */6 * * *", "0 2 * * *")):
                payload = {"request_id": str(uuid.uuid4()), "kind": "backup_policy", "selection": {
                    "policy_preset": card["code"], "schedule_timezone": card["schedule"]["timezone"],
                }}
                created = self.client.post(BASE + "drafts/", payload, format="json", secure=True)
                self.assertEqual(created.status_code, 200, created.data)
                data = created.json()["data"]
                url = BASE + f"drafts/{data['id']}/"
                plan, confirm = self.confirmation(url)
                self.assertEqual(plan["rule"]["schedule"]["cron_expr"], cron)
                self.assertEqual(plan["rule"]["schedule"], card["schedule"])
                self.assertEqual(plan["rule"]["retention"], card["retention"])
                self.assertTrue(card["retention"]["age_bands"])
                self.assertEqual(card["retention"]["recent_points"], 10)
                self.assertEqual(card["retention"]["monthly_months"], 12)
                result = self.submit(url, confirm)
                self.assertEqual(result.status_code, 200, result.data)
                self.assertEqual(self.client.post(BASE + "drafts/", payload, format="json", secure=True)
                                 .json()["data"]["state"], "rule_saved")
                persisted = BackupPolicy.objects.get(pk=result.json()["data"]["rule_id"])
                self.assertEqual(persisted.retention, card["retention"])
            self.assertEqual(self.draft("backup_policy", {"policy_preset": "B4", "schedule_timezone": "UTC"}).status_code, 400)
            self.assertEqual(BackupPolicy.objects.count(), 3)
            self.assertFalse(BackupConfig.objects.exists())
            self.assertFalse(Task.objects.exists())

    def test_confirmed_policy_and_filter_are_saved_but_never_attached_or_run(self):
        with self.grants():
            for kind, selection, model in (("backup_policy", POLICY, BackupPolicy), ("file_filter_rule", FILTER, FileFilterRule)):
                with self.subTest(kind=kind):
                    url = self.url(kind, selection)
                    plan, confirm = self.confirmation(url)
                    self.assertFalse(plan["attaches_to_configurations"])
                    self.assertFalse(plan["starts_backup"])
                    self.assertFalse(model.objects.exists())
                    self.assertEqual(self.submit(url, {**confirm, "confirmation_token": "bad"}).status_code, 409)
                    response = self.submit(url, confirm)
                    self.assertEqual(response.status_code, 200, response.data)
                    result = response.json()["data"]
                    self.assertEqual(result["state"], "rule_saved")
                    self.assertEqual(self.submit(url, confirm).json()["data"], result)
                    self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], result)
                    self.assertEqual(self.client.delete(url, secure=True).status_code, 409)
                    rule = model.objects.get(pk=result["rule_id"])
                    self.assertEqual(rule.organization_id, self.org.pk)
                    if kind == "backup_policy":
                        self.assertEqual(rule.schedule["timezone"], "Asia/Shanghai")
                        self.assertEqual(rule.retention["daily_days"], 90)
                    else:
                        self.assertEqual(rule.ignore_patterns, "*.log\n.cache/")
        self.assertFalse(BackupConfig.objects.exists())
        self.assertFalse(Task.objects.exists())
        logs = AuditLog.objects.filter(action="agent_integration.wizard_rule_created", result="success")
        self.assertTrue(logs.exists())
        self.assertTrue(all(not log.request_body and log.metadata.get("rule_id") for log in logs))

    def test_original_key_can_create_with_confirmation_but_not_cross_tenant(self):
        self.authenticate(self.api_key)
        url = self.url("backup_policy", POLICY)
        _, confirm = self.confirmation(url)
        self.assertEqual(self.client.post(url + "submit/", confirm, format="json", secure=True,
                                         HTTP_X_ORG_KEY="different-tenant").status_code, 403)
        self.assertFalse(BackupPolicy.objects.exists())
        self.assertEqual(self.submit(url, confirm).status_code, 200)
        self.assertEqual(BackupPolicy.objects.count(), 1)

    def test_revision_and_duplicate_names_cannot_overwrite_a_rule(self):
        with self.grants():
            url = self.url("file_filter_rule", FILTER)
            _, confirm = self.confirmation(url)
            revised = self.client.patch(url, {"version": 1, "selection": {**FILTER, "ignore_patterns": "*.tmp"}},
                                        format="json", secure=True)
            self.assertEqual(revised.status_code, 200, revised.data)
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            _, confirm = self.confirmation(url)
            existing = FileFilterRule.objects.create(organization_id=self.org.pk, name=FILTER["rule_name"], ignore_patterns="unchanged")
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            existing.refresh_from_db()
            self.assertEqual(existing.ignore_patterns, "unchanged")

    def test_enterprise_rule_rights_are_independent(self):
        if get_authz_provider() is None:
            self.skipTest("Requires Enterprise authorization")
        from apps.membership.models import CustomOrganizationRole, MemberRole

        role = CustomOrganizationRole.objects.create(organization=self.org, key="wizard-filter-writer", name="Filter writer",
                                                      permissions=["protection.file_filters.manage", "protection.file_filters.view"])
        MemberRole.objects.filter(organization=self.org, user=self.user).update(role=role.key, resource_scope="own")
        with self.grants():
            policy = self.url("backup_policy", POLICY)
            self.assertEqual(self.client.get(policy + "checklist/", secure=True).status_code, 403)
            file_filter = self.url("file_filter_rule", FILTER)
            _, confirm = self.confirmation(file_filter)
            self.assertEqual(self.submit(file_filter, confirm).status_code, 200)
