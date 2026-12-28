"""Exercise private setup, selection and save without a live HFL connection."""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/scripts/hflctl.py"
SPEC = importlib.util.spec_from_file_location("beginner_hflctl", str(MODULE))
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
DRAFT = "11000000-0000-4000-8000-000000000035"
REQUEST = "11000000-0000-4000-8000-000000000029"
ENDPOINT = "wizard/drafts/" + DRAFT + "/"
REVIEW = "a" * 64
IDENTITY = {"organization": {"key": "fixture"}, "user": {"id": 42}, "key_id": REQUEST}
PROVIDER = {"id": "huawei", "regions": [{"id": "cn-north-1", "display_name": "CN North-Beijing1",
    "external_endpoint": "obs.fixture.test", "use_tls": True, "s3_url_style": "path"}]}
OPTIONS = {"s3_providers": [PROVIDER], "standard_s3_input": "private_catalog_region_and_credentials"}


class BeginnerConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.client = cli.Client("https://hfl.example.test")
        self.client.context = Mock(return_value=IDENTITY)
        self.client.request = Mock()

    def wizard(self, *args):
        return self.client.wizard("fixture-token", cli.arguments(["wizard", *args]))

    def test_no_policy_draft_omits_policy_and_filter_and_never_runs(self):
        args = cli.arguments(["wizard", "create", "backup", "--source-id", "53", "--source-paths", "/data",
                              "--repository-id", "3", "--run-now", "no", "--beginner", "yes", "--request-id", REQUEST])
        self.assertEqual(cli.wizard_selection(args), {"source_id": 53, "source_paths": ["/data"], "repository_id": 3,
                                                     "run_now": False, "beginner": True})

    def test_reviewed_save_retries_only_definitive_token_rejection(self):
        draft = {"kind": "backup", "id": DRAFT, "version": 1, "state": "draft"}
        operation = "save_backup_configuration"
        checklist = {"draft_id": DRAFT, "version": 1, "operation": operation, "run_now": False}
        review = {"checklist": checklist, "confirmation_token": "private-token-one", "review_binding": REVIEW}
        self.client.request.side_effect = [draft, review, cli.InvalidConfigurationConfirmation("rejected"),
                                           draft, {**review, "confirmation_token": "private-token-two"},
                                           {"state": "configuration_saved"}]
        args = ("save-reviewed", DRAFT, "--version", "1", "--review-binding", REVIEW, "--save-configuration")
        self.assertEqual(self.wizard(*args)["state"], "configuration_saved")
        submits = [row for row in self.client.request.call_args_list if row[0][0].endswith("/submit/")]
        self.assertEqual([row[1]["payload"]["confirmation_token"] for row in submits],
                         ["private-token-one", "private-token-two"])
        for response, expected in (({"review_binding": "other"}, 0), (None, 1)):
            self.client.request.reset_mock()
            self.client.request.side_effect = [draft, {**review, **(response or {})}, cli.Failure("timeout")]
            with self.assertRaises(cli.Failure):
                self.wizard(*args)
            self.assertEqual(sum(row[0][0].endswith("/submit/") for row in self.client.request.call_args_list), expected)

    def test_reviewed_save_and_run_submits_once_and_replays_task(self):
        operation = "create_and_run_backup"
        draft = {"kind": "backup", "id": DRAFT, "version": 1, "state": "draft"}
        checklist = {"draft_id": DRAFT, "version": 1, "operation": operation, "run_now": True}
        review = {"checklist": checklist, "confirmation_token": "private-token", "review_binding": REVIEW}
        receipt = {"draft_id": DRAFT, "operation": operation, "state": "submitted", "task_id": 2}
        args = ("save-reviewed", DRAFT, "--version", "1", "--review-binding", REVIEW)

        self.client.request.side_effect = [draft, review]
        with self.assertRaises(cli.Failure):
            self.wizard(*args, "--save-configuration")
        self.assertEqual(self.client.request.call_count, 2)

        self.client.request.reset_mock()
        self.client.request.side_effect = [draft, review, receipt, {**draft, "execution": receipt}]
        self.assertEqual(self.wizard(*args, "--save-and-run"), receipt)
        self.assertEqual(self.wizard(*args, "--save-and-run"), receipt)
        submits = [row for row in self.client.request.call_args_list if row[0][0].endswith("/submit/")]
        self.assertEqual(len(submits), 1)
        self.assertEqual(submits[0][1]["payload"], {
            "version": 1, "confirmed": operation, "confirmation_token": "private-token",
        })

    def test_policy_creation_requires_exact_preset_revision_and_explicit_action(self):
        preset = {"code": "B1", "revision": REVIEW, "schedule": {"timezone": "UTC"}, "retention": {"recent_points": 10}}
        action = ("policy-preset", "--preset", "B1", "--timezone", "UTC", "--request-id", REQUEST,
                  "--preset-revision", REVIEW)
        help_data = {"topics": [{"flows": [{"id": "1.4", "create": "confirmable",
                    "beginner_configuration": {"policy_presets": [preset]}}]}]}
        draft = {"kind": "backup_policy", "id": DRAFT, "version": 1, "state": "draft"}
        checklist = {"draft_id": DRAFT, "version": 1, "operation": "create_backup_policy", "policy_preset": "B1",
                     "starts_backup": False, "attaches_to_configurations": False,
                     "rule": {**preset, "is_active": True}}
        with self.assertRaises(cli.Failure):
            self.wizard(*action)
        self.client.request.assert_not_called()
        self.client.request.side_effect = [help_data, draft, {"checklist": checklist, "confirmation_token": "private"},
                                           {"rule_id": 7, "state": "rule_saved"}]
        self.assertEqual(self.wizard(*action, "--create-policy")["rule_id"], 7)
        self.assertEqual(self.client.request.call_args_list[1][1]["payload"]["selection"],
                         {"policy_preset": "B1", "schedule_timezone": "UTC"})

    @unittest.skipUnless(os.name == "posix", "Private S3 files require POSIX")
    def test_s3_private_input_and_explicit_submission_use_sts_without_drafting_secrets(self):
        with TemporaryDirectory() as tmp:
            private = Path(tmp).resolve()
            with patch.object(cli.Path, "home", return_value=private):
                action = ("--provider", "huawei", "--request-id", REQUEST)
                self.client.request.return_value = OPTIONS
                result = self.wizard("s3-quick-input", *action, "--region", "cn-north-1")
                file = Path(result["path"])
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                self.assertIn('"region": "cn-north-1"', file.read_text())
                values = {"region": "cn-north-1", "access_key_id": "fixture-ak", "secret_access_key": "fixture-sk",
                          "session_token": "fixture-sts"}
                file.write_text("// Do not print credentials\n" + json.dumps(values))
                self.wizard("s3-quick-input", *action)
                self.assertIn("fixture-sk", file.read_text())
                draft = {"kind": "repository", "id": DRAFT, "version": 1, "state": "draft"}
                checklist = {"draft_id": DRAFT, "version": 1, "operation": "create_repository", "creates_bucket": True,
                             "overwrites_existing_data": False, "starts_backup": False, "creates_backup_configuration": False,
                             "repository": {"repo_type": "s3", "s3_platform": "huawei", "s3_bucket_mode": "new",
                                 "config": {"region": "cn-north-1", "endpoint": "obs.fixture.test", "use_tls": True,
                                            "s3_url_style": "path"}}}
                receipt = {"state": "repository_created", "provider": "huawei", "region": "cn-north-1",
                           "starts_backup": False, "uses_session_token": True}
                self.client.request.reset_mock()
                with self.assertRaises(cli.Failure):
                    self.wizard("s3-quick-create", *action)
                self.client.request.assert_not_called()
                self.client.request.side_effect = [OPTIONS, draft, {"checklist": checklist, "confirmation_token": "private"}, receipt]
                returned = self.wizard("s3-quick-create", *action, "--create-repository")
                self.assertEqual(returned, receipt)
                self.assertFalse(file.exists())
                draft_payload = self.client.request.call_args_list[1][1]["payload"]
                self.assertEqual(draft_payload["selection"], {"repo_type": "s3", "s3_platform": "huawei",
                                                             "s3_bucket_mode": "new", "s3_region": "cn-north-1"})
                submit = self.client.request.call_args[1]["payload"]
                self.assertEqual(submit["repository_credentials"], {k: v for k, v in values.items() if k != "region"})
                self.assertNotIn("fixture-sts", str(returned))
