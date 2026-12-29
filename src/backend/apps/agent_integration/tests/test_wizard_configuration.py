import hashlib
import secrets
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.agent_integration.models import IntegrationApiKey, IntegrationDeviceCredential
from apps.audit.models import AuditLog
from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import BackupConfig, BackupPolicy, BackupSourceSnapshot
from apps.storage.repositories.models import Repository
from apps.storage.services.internal.repository_location import (
    mark_repository_location_owned,
    mark_repository_location_ownership_verified,
    reserve_repository_location,
)
from apps.task.models import Task
from common.extension_spi import get_authz_provider

BASE = "/api/v1/agent-integration/wizard/"
PROBE = "apps.agent_integration.services.wizard_configuration.get_backup_source_path_info"
START = "apps.agent_integration.services.wizard_configuration.start_backup_tasks"


class WizardConfigurationTests(APITestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="config-wizard@example.test", email="config-wizard@example.test")
        self.org = Organization.objects.create(name="Configuration wizard", key="configuration-wizard")
        Membership.objects.create(user=user, organization=self.org, role=Membership.Role.OWNER)
        self.key = IntegrationApiKey.objects.create(user=user, organization=self.org, name="Config wizard",
                                                    key_digest=hashlib.sha256(secrets.token_bytes(32)).hexdigest())
        token = "hfl_api_" + secrets.token_hex(32)
        IntegrationDeviceCredential.objects.create(api_key=self.key, credential_digest=hashlib.sha256(token.encode()).hexdigest(),
                                                   expires_at=timezone.now() + timedelta(hours=1))
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + token)
        self.source = Node.objects.create(organization=self.org, name="Test Agent", role=Node.Role.AGENT,
                                          availability=Node.Availability.ONLINE, status=Node.Status.ACTIVE)
        self.repo = Repository.objects.create(
            organization_id=self.org.pk, name="Existing test repository", repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED, health=Repository.Health.ONLINE,
            usage_probe_status=Repository.MetricProbeStatus.SUCCESS, usage_last_success_at=timezone.now(),
            s3_platform=Repository.S3Platform.CUSTOM, s3_bucket="wizard-config-existing-bucket",
            config={"endpoint": "s3.example.test", "region": "test-1", "prefix": "wizard-config-fixture"},
        )
        reserve_repository_location(self.repo)
        mark_repository_location_owned(self.repo)
        mark_repository_location_ownership_verified(self.repo)
        if get_authz_provider() is not None:
            from apps.membership.models import ResourceOwner

            for resource_type, obj in (("node", self.source), ("repository", self.repo)):
                ResourceOwner.objects.create(organization=self.org, resource_type=resource_type, resource_id=obj.pk, owner=user)
        self.probe_result = {"path": "/data/music", "node_id": self.source.pk, "exists": True, "is_dir": True}

    def grants(self, *, create=True, run=False):
        ids = {str(self.key.pk)}
        return override_settings(HFL_INTEGRATION_WIZARD_KEY_IDS=ids,
                                 HFL_INTEGRATION_WIZARD_BACKUP_CONFIG_KEY_IDS=ids if create else set(),
                                 HFL_INTEGRATION_WIZARD_BACKUP_RUN_KEY_IDS=ids if run else set())

    def draft(self, *, run_now=False, legacy_name=True, source_paths=None, **extra):
        naming = {"configuration_name": "Music backup"} if legacy_name else {}
        directories = {"source_path": "/data/music"} if source_paths is None else {"source_paths": source_paths}
        result = self.client.post(BASE + "drafts/", {"request_id": str(uuid.uuid4()), "kind": "backup", "selection": {
            **naming, **directories, "source_id": self.source.pk,
            "repository_id": self.repo.pk, "run_now": run_now, **extra,
        }}, format="json", secure=True)
        self.assertEqual(result.status_code, 200, result.data)
        return BASE + "drafts/" + result.json()["data"]["id"] + "/"

    def confirmation(self, url):
        result = self.client.get(url + "checklist/", secure=True)
        self.assertEqual(result.status_code, 200, result.data)
        data = result.json()["data"]
        return data["checklist"], {"version": data["checklist"]["version"], "confirmed": data["checklist"]["operation"],
                                    "confirmation_token": data["confirmation_token"]}

    def submit(self, url, payload):
        return self.client.post(url + "submit/", payload, format="json", secure=True)

    def test_beginner_no_policy_validates_repository_and_saves_balanced_without_filter(self):
        path = BASE + f"configuration-sources/{self.source.pk}/repositories/{self.repo.pk}/"
        with self.grants(), patch(PROBE, return_value=self.probe_result), patch(START) as run:
            Repository.objects.filter(pk=self.repo.pk).update(health=Repository.Health.OFFLINE)
            not_ready = self.client.get(path, secure=True)
            self.assertEqual(not_ready.status_code, 200, not_ready.data)
            self.assertFalse(not_ready.json()["data"]["ready"])
            self.assertEqual(not_ready.json()["data"]["validation"], "repository_health_not_online")
            Repository.objects.filter(pk=self.repo.pk).update(health=Repository.Health.ONLINE)
            ready = self.client.get(path, secure=True)
            self.assertEqual(ready.status_code, 200, ready.data)
            self.assertFalse(ready.json()["data"]["live_probe_performed"])
            url = self.draft(beginner=True)
            plan, confirm = self.confirmation(url)
            self.assertIsNone(plan["policy"])
            self.assertIsNone(plan["filter"])
            self.assertEqual(plan["compression_level"], "balanced")
            self.assertFalse(plan["scheduled_backup_enabled"])
            response = self.client.get(url + "checklist/", secure=True).json()["data"]
            self.assertEqual(response["review_binding"], self.client.get(url + "checklist/", secure=True)
                             .json()["data"]["review_binding"])
            Repository.objects.filter(pk=self.repo.pk).update(health=Repository.Health.OFFLINE)
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            self.assertFalse(BackupConfig.objects.exists())
            Repository.objects.filter(pk=self.repo.pk).update(health=Repository.Health.ONLINE)
            saved = self.submit(url, confirm)
            self.assertEqual(saved.status_code, 200, saved.data)
            config = BackupConfig.objects.get(pk=saved.json()["data"]["backup_config_id"])
            self.assertIsNone(config.backup_policy_id)
            self.assertIsNone(config.file_filter_rule_id)
            self.assertEqual(config.compression_level, "balanced")
            run.assert_not_called()

    def test_standard_configuration_supports_source_scoped_repository_inventory(self):
        with self.grants():
            response = self.client.get(BASE + "candidates/", {"kind": "repository", "source_id": self.source.pk}, secure=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([item["id"] for item in response.json()["data"]["items"]], [self.repo.pk])

    def test_save_does_not_start_or_modify_an_existing_configuration(self):
        with self.grants(), patch(PROBE, return_value=self.probe_result) as probe, patch(START) as run:
            url = self.draft()
            plan, confirm = self.confirmation(url)
            self.assertEqual(plan["operation"], "save_backup_configuration")
            probe.assert_not_called()
            self.assertFalse(BackupConfig.objects.exists())
            self.assert_conflict(self.submit(url, {**confirm, "confirmation_token": "bogus"}),
                                 "CONFIG_CONFIRMATION_INVALID", "confirmation")
            probe.assert_not_called()
            response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            saved = response.json()["data"]
            self.assertEqual(saved["initial_backup"], "not_requested")
            self.assertEqual(saved["state"], "configuration_saved")
            self.assertEqual(BackupConfig.objects.get(pk=saved["backup_config_id"]).directories.get().path, "/data/music")
            self.assertEqual(self.submit(url, confirm).json()["data"], saved)
            self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], saved)
            self.assertEqual(self.client.get(self.draft() + "checklist/", secure=True).status_code, 409)
            probe.assert_called_once()
            run.assert_not_called()
            self.assertFalse(Task.objects.filter(task_type=Task.Type.BACKUP).exists())

    def test_new_configuration_reviews_probes_and_saves_every_selected_directory(self):
        # Build the CJK directory name at runtime to exercise Unicode path handling.
        cjk_directory = bytes.fromhex("e4b8ade69687e6b58be8af95e79baee5bd95").decode("utf-8")
        paths = ["E:\\" + cjk_directory, r"E:\veeam_license", r"E:\hfl-bk"]
        paths.extend(rf"E:\archive-{index}" for index in range(97))

        def probe(*, path, **_kwargs):
            return {"path": path, "node_id": self.source.pk, "exists": True, "is_dir": True}

        with self.grants(), patch(PROBE, side_effect=probe) as verified, patch(START) as run:
            url = self.draft(source_paths=paths, legacy_name=False)
            plan, confirmation = self.confirmation(url)
            self.assertEqual(plan["directories"], paths)
            verified.assert_not_called()
            saved = self.submit(url, confirmation)
            self.assertEqual(saved.status_code, 200, saved.data)
            config = BackupConfig.objects.get(pk=saved.json()["data"]["backup_config_id"])
            self.assertEqual(list(config.directories.order_by("pk").values_list("path", flat=True)), paths)
            self.assertEqual(self.submit(url, confirmation).json()["data"], saved.json()["data"])
            self.assertEqual(BackupConfig.objects.count(), 1)
            self.assertEqual([call.kwargs["path"] for call in verified.call_args_list], paths)
            run.assert_not_called()

    def test_new_configuration_with_unverified_second_directory_saves_nothing(self):
        paths = ["/data/music", "/data/photos", "/data/video"]
        with self.grants(), patch(PROBE, side_effect=[self.probe_result, None]) as probe, patch(START) as run:
            url = self.draft(source_paths=paths)
            _, confirmation = self.confirmation(url)
            failed = self.submit(url, confirmation)
            self.assert_conflict(failed, "CONFIG_DIRECTORY_UNVERIFIED", "directory_probe", directory=paths[1])
            self.assertEqual([call.kwargs["path"] for call in probe.call_args_list], paths[:2])
            self.assertFalse(BackupConfig.objects.exists())
            run.assert_not_called()

    def test_directory_verification_budget_expires_before_saving(self):
        clock = "apps.agent_integration.services.wizard_configuration.monotonic"
        paths = ["/data/music", "/data/photos"]
        with self.grants(), patch(clock, side_effect=[0, 0, 100]), patch(PROBE, return_value=self.probe_result) as probe:
            url = self.draft(source_paths=paths)
            _, confirmation = self.confirmation(url)
            failed = self.submit(url, confirmation)
            self.assert_conflict(failed, "CONFIG_DIRECTORY_VERIFICATION_TIMEOUT", "directory_probe", directory=paths[1])
            probe.assert_called_once()
            self.assertFalse(BackupConfig.objects.exists())

    def test_directory_list_change_requires_fresh_confirmation(self):
        with self.grants(), patch(PROBE) as probe:
            url = self.draft(source_paths=["/data/music", "/data/photos"])
            _, confirmation = self.confirmation(url)
            revised = self.client.patch(url, {"version": confirmation["version"], "selection": {
                "source_id": self.source.pk, "repository_id": self.repo.pk, "run_now": False,
                "source_paths": ["/data/music", "/data/new-photos"],
            }}, format="json", secure=True)
            self.assertEqual(revised.status_code, 200, revised.data)
            self.assert_conflict(self.submit(url, confirmation), "CONFIG_CONFIRMATION_INVALID", "confirmation")
            probe.assert_not_called()
            self.assertFalse(BackupConfig.objects.exists())

    def test_new_configuration_rejects_invalid_directory_lists(self):
        base = {"source_id": self.source.pk, "repository_id": self.repo.pk, "run_now": False}
        invalid_inputs = (
            {"source_paths": []},
            {"source_paths": [f"/data/source-{index}" for index in range(101)]},
            {"source_paths": "/data"},
            {"source_paths": ["/data", "/data"]},
            {"source_paths": ["/data", "/data/music"]},
            {"source_paths": ["/data"], "source_path": "/data"},
        )
        with self.grants():
            for invalid_input in invalid_inputs:
                with self.subTest(selection=invalid_input):
                    response = self.client.post(BASE + "drafts/", {
                        "request_id": str(uuid.uuid4()), "kind": "backup", "selection": {**base, **invalid_input},
                    }, format="json", secure=True)
                    self.assertEqual(response.status_code, 400, response.data)

    def test_automatic_names_stay_english_and_appear_in_receipt(self):
        with self.grants(run=True), patch(PROBE, return_value=self.probe_result), patch(START) as run:
            for language in (None, "en", "es", "zh-hans"):
                with self.subTest(language=language):
                    naming = {} if language is None else {"configuration_language": language}
                    plan, _ = self.confirmation(self.draft(legacy_name=False, **naming))
                    self.assertEqual(plan["configuration_name"], "Backup-01-Test Agent")
            plan, _ = self.confirmation(self.draft(legacy_name=False, run_now=True, configuration_language="en"))
            self.assertEqual(plan["operation"], "create_and_run_backup")
            url = self.draft(legacy_name=False, configuration_language="zh-hans")
            plan, confirm = self.confirmation(url)
            self.assertEqual(plan["configuration_name"], "Backup-01-Test Agent")
            saved = self.submit(url, confirm)
            self.assertEqual(saved.status_code, 200, saved.data)
            result = saved.json()["data"]
            self.assertEqual(result["configuration_name"], plan["configuration_name"])
            self.assertEqual(BackupConfig.objects.get(pk=result["backup_config_id"]).name, plan["configuration_name"])
            self.assertEqual(self.client.get(url, secure=True).json()["data"]["execution"], result)
            run.assert_not_called()

    def test_heartbeat_and_usage_observations_keep_the_same_confirmation(self):
        def refresh_observations():
            seen = timezone.now() + timedelta(seconds=10)
            Node.objects.filter(pk=self.source.pk).update(updated_at=seen, last_seen_at=seen, availability_updated_at=seen)
            Repository.objects.filter(pk=self.repo.pk).update(updated_at=seen, last_checked_at=seen,
                metrics_last_attempt_at=seen, estimated_usage_bytes=123)

        def probe_and_refresh(**_kwargs):
            refresh_observations()
            return self.probe_result

        with self.grants(), patch(PROBE, side_effect=probe_and_refresh) as probe:
            url = self.draft(legacy_name=False)
            plan, confirm = self.confirmation(url)
            refresh_observations()
            self.assertEqual(self.confirmation(url)[0], plan)
            saved = self.submit(url, confirm)
            self.assertEqual(saved.status_code, 200, saved.data)
            self.assertEqual(saved.json()["data"]["initial_backup"], "not_requested")
            probe.assert_called_once()
            self.assertFalse(Task.objects.filter(task_type=Task.Type.BACKUP).exists())

    def test_real_repository_endpoint_change_is_blocked_without_exposing_values(self):
        def change_endpoint(**_kwargs):
            self.repo.config = {**self.repo.config, "endpoint": "new-private-target.example.test"}
            self.repo.save(update_fields=["config", "updated_at"])
            return self.probe_result

        with self.grants(), patch(PROBE, side_effect=change_endpoint):
            url = self.draft(legacy_name=False)
            plan, confirm = self.confirmation(url)
            self.assertNotIn("s3.example.test", str(plan))
            response = self.submit(url, confirm)
            self.assert_conflict(response, "CONFIG_RESOURCE_CHANGED", "commit", changed_sections=["repository"])
            self.assertNotIn("new-private-target.example.test", str(response.data))
            self.assertFalse(BackupConfig.objects.exists())
            self.assertFalse(self.client.get(url, secure=True).json()["data"].get("execution"))

    def test_policy_schedule_change_invalidates_confirmation_before_probe(self):
        policy = BackupPolicy.objects.create(organization_id=self.org.pk, name="Business schedule",
                                             schedule={"enabled": True, "time": "02:00"})
        if get_authz_provider() is not None:
            from apps.membership.models import ResourceOwner

            ResourceOwner.objects.create(organization=self.org, resource_type="backup_policy",
                                         resource_id=policy.pk, owner=self.key.user)
        with self.grants(run=True), patch(PROBE) as probe:
            url = self.draft(legacy_name=False, policy_id=policy.pk)
            plan, confirm = self.confirmation(url)
            self.assertTrue(plan["scheduled_backup_enabled"])
            policy.schedule = {"enabled": True, "time": "03:00"}
            policy.save(update_fields=["schedule", "updated_at"])
            self.assert_conflict(self.submit(url, confirm), "CONFIG_RESOURCE_CHANGED", "confirmation", changed_sections=["policy"])
            probe.assert_not_called()
            self.assertFalse(BackupConfig.objects.exists())

    def test_reenrollment_requires_new_confirmation_even_for_the_same_source_id(self):
        def reenroll(**_kwargs):
            Node.objects.filter(pk=self.source.pk).update(installation_id="different-installation")
            return self.probe_result

        with self.grants(), patch(PROBE, side_effect=reenroll):
            url = self.draft(legacy_name=False)
            _, confirm = self.confirmation(url)
            self.assert_conflict(self.submit(url, confirm), "CONFIG_RESOURCE_CHANGED", "commit", changed_sections=["source"])
            self.assertFalse(BackupConfig.objects.exists())

    def test_concurrent_configuration_is_preserved_and_reported(self):
        def create_other_configuration(**_kwargs):
            BackupConfig.objects.create(organization_id=self.org.pk, source_type="agent", source_ref_id=self.source.pk,
                                        repository_id=self.repo.pk, name="Already configured")
            return self.probe_result

        with self.grants(), patch(PROBE, side_effect=create_other_configuration):
            url = self.draft(legacy_name=False)
            _, confirm = self.confirmation(url)
            self.assert_conflict(self.submit(url, confirm), "CONFIG_ALREADY_EXISTS", "commit")
            self.assertEqual(BackupConfig.objects.get().name, "Already configured")
            self.assertFalse(Task.objects.filter(task_type=Task.Type.BACKUP).exists())

    def assert_conflict(self, response, reason, stage, **meta):
        self.assertEqual(response.status_code, 409, response.data)
        problem = response.json()["data"]
        code = "AGENT_INTEGRATION." + reason
        self.assertEqual(problem["code"], code)
        self.assertEqual(problem["meta"], {"stage": stage, **meta})
        event = AuditLog.objects.get(request_id=problem["request_id"], metadata__reason_code=code)
        self.assertEqual(event.metadata["stage"], stage)
        self.assertFalse(event.request_body)

    def test_repository_becoming_unavailable_does_not_bypass_live_gate(self):
        def make_repository_unavailable(**_kwargs):
            Repository.objects.filter(pk=self.repo.pk).update(status=Repository.Status.CREATING)
            return self.probe_result

        with self.grants(), patch(PROBE, side_effect=make_repository_unavailable):
            url = self.draft(legacy_name=False)
            _, confirm = self.confirmation(url)
            self.assert_conflict(self.submit(url, confirm), "CONFIG_REPOSITORY_UNAVAILABLE", "commit")
            self.assertFalse(BackupConfig.objects.exists())

    def test_beginner_create_and_run_persists_real_domain_task_and_reuses_receipt(self):
        with self.grants(run=True), patch(PROBE, return_value=self.probe_result) as probe:
            url = self.draft(beginner=True, run_now=True, legacy_name=False, source_paths=["/data/music"])
            plan, confirm = self.confirmation(url)
            self.assertEqual(plan["operation"], "create_and_run_backup")
            self.assertTrue(plan["run_now"])
            self.assertFalse(plan["scheduled_backup_enabled"])
            self.assert_conflict(self.submit(url, {**confirm, "confirmed": "save_backup_configuration"}),
                                 "CONFIG_CONFIRMATION_INVALID", "confirmation")
            probe.assert_not_called()
            self.assertFalse(BackupConfig.objects.exists())
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            saved = response.json()["data"]
            self.assertEqual(saved["initial_backup"], "submitted")
            task = Task.objects.get(task_uuid=saved["task_uuid"])
            self.assertEqual(task.request_payload["backup_config_id"], saved["backup_config_id"])
            self.assertTrue(BackupSourceSnapshot.objects.filter(task_uuid=task.task_uuid).exists())
            self.assertGreaterEqual(len(callbacks), 1)
            self.assertEqual(self.submit(url, confirm).json()["data"]["task_id"], task.pk)
            self.assertEqual(Task.objects.filter(task_type=Task.Type.BACKUP).count(), 1)
            self.assertEqual(BackupConfig.objects.count(), 1)
            probe.assert_called_once()
            logs = AuditLog.objects.filter(action="agent_integration.wizard_backup_configuration_submitted")
            self.assertTrue(logs.filter(metadata__task_uuid=str(task.task_uuid)).exists())
            self.assertTrue(all(not event.request_body for event in logs))

    def test_bad_path_or_changed_repository_stops_before_persistence(self):
        with self.grants(), patch(PROBE) as probe:
            url = self.draft()
            _, confirm = self.confirmation(url)
            probe.return_value = {**self.probe_result, "is_dir": False}
            self.assert_conflict(self.submit(url, confirm), "CONFIG_DIRECTORY_UNVERIFIED", "directory_probe",
                                 directory=self.probe_result["path"])
            self.assertFalse(BackupConfig.objects.exists())

            def probe_then_change(**_kwargs):
                self.repo.name = "Changed after confirmation"
                self.repo.save(update_fields=["name", "updated_at"])
                return self.probe_result

            probe.side_effect = probe_then_change
            self.assertEqual(self.submit(url, confirm).status_code, 409)
            self.assertFalse(BackupConfig.objects.exists())

    def test_initial_run_rejection_preserves_configuration_without_retrying(self):
        with self.grants(run=True), patch(PROBE, return_value=self.probe_result), patch(START) as run:
            run.return_value = {"results": [{"status": "conflict", "task_uuid": str(uuid.uuid4())}]}
            url = self.draft(run_now=True)
            _, confirm = self.confirmation(url)
            response = self.submit(url, confirm)
            self.assertEqual(response.status_code, 200, response.data)
            result = response.json()["data"]
            self.assertEqual(result["state"], "configuration_saved")
            self.assertEqual(result["initial_backup"], "rejected")
            self.assertNotIn("task_uuid", result)
            self.assertEqual(self.submit(url, confirm).json()["data"], result)
            run.assert_called_once()
            self.assertEqual(BackupConfig.objects.count(), 1)

    def test_recovery_rejection_action_requires_affected_owner(self):
        from apps.agent_integration.services.wizard_backup import backup_admission_failure

        meta = {"scope": "personal_subscription", "user_id": 42}
        for actor, expected in ((42, "view_personal_subscription"), (43, "contact_repository_owner")):
            with self.subTest(actor=actor):
                result = backup_admission_failure("SUBSCRIPTION.RECOVERY_ONLY", meta, user_id=actor)
                self.assertEqual(result["next_action"], expected)
                self.assertNotIn("user_id", result)

    def test_account_write_permissions_replace_deployment_opt_in(self):
        from apps.agent_integration.tests.permission_helpers import make_reader

        with self.grants():
            url = self.draft()
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 200)
            self.assertEqual(self.client.get(self.draft(run_now=True) + "checklist/", secure=True).status_code, 200)
            make_reader(self.key.user, self.org)
            self.assertEqual(self.client.get(url + "checklist/", secure=True).status_code, 403)
        self.assertFalse(BackupConfig.objects.exists())
