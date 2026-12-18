import importlib.util
import os
import tempfile
import unittest
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "runtime_config", Path(__file__).resolve().parents[2] / "deploy/installer/apply-runtime-config.py"
)
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)


LIVE = {
    "HFL_STRIPE_ACCOUNT_ID": "acct_fixture",
    "HFL_STRIPE_PORTAL_CONFIGURATION": "bpc_fixture",
    **{name: f"price_{index}" for index, name in enumerate(config.STRIPE_PRICE_KEYS)},
}


class StripeRuntimeConfigTests(unittest.TestCase):
    def host_secret_file(self):
        directory = tempfile.TemporaryDirectory()
        path = Path(directory.name) / "stripe-live.env"
        path.write_text("HFL_STRIPE_SECRET_KEY=rk_live_fixture\nHFL_STRIPE_WEBHOOK_SECRET=whsec_fixture\n")
        os.chmod(path, 0o600)
        return directory, path

    def test_unset_bundle_leaves_installed_credentials_untouched(self):
        self.assertEqual(config.personal_billing_runtime_updates({
            "HFL_DEPLOY_TARGET": "test",
            "HFL_PERSONAL_BILLING_ENABLED": "1",
            "HFL_PERSONAL_BILLING_SCHEDULE_YEARLY": "1",
            **dict.fromkeys(LIVE, ""),
        }), {"HFL_PERSONAL_BILLING_ENABLED": "1", "HFL_PERSONAL_BILLING_SCHEDULE_YEARLY": "1"})

    def test_prod_can_stage_a_complete_live_bundle_while_sales_are_closed(self):
        directory, path = self.host_secret_file()
        self.addCleanup(directory.cleanup)
        settings = {**LIVE, "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0", "HFL_STRIPE_HOST_SECRETS": "1"}
        expected = {**LIVE, "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0", "HFL_STRIPE_ENV_FILE": str(path)}
        self.assertEqual(config.personal_billing_runtime_updates(
            {"HFL_DEPLOY_TARGET": "prod", **settings}, path, require_root_owned_secrets=False
        ), expected)

    def test_test_target_rejects_live_bundle(self):
        with self.assertRaisesRegex(SystemExit, "only be staged for PROD"):
            config.personal_billing_runtime_updates({"HFL_DEPLOY_TARGET": "test", **LIVE})

    def test_rejects_partial_bundle_sandbox_key_and_duplicate_prices(self):
        for invalid in (
            {"HFL_STRIPE_HOST_SECRETS": "0"},
            {config.STRIPE_PRICE_KEYS[0]: LIVE[config.STRIPE_PRICE_KEYS[1]]},
        ):
            directory, path = self.host_secret_file()
            self.addCleanup(directory.cleanup)
            with self.subTest(setting=next(iter(invalid))), self.assertRaises(SystemExit):
                config.personal_billing_runtime_updates(
                    {"HFL_DEPLOY_TARGET": "prod", **LIVE, "HFL_STRIPE_HOST_SECRETS": "1", **invalid},
                    path,
                    require_root_owned_secrets=False,
                )

    def test_rejects_host_secret_file_with_group_permissions(self):
        directory, path = self.host_secret_file()
        self.addCleanup(directory.cleanup)
        os.chmod(path, 0o640)
        with self.assertRaisesRegex(SystemExit, "must not be accessible"):
            config.validate_stripe_host_env_file(path, require_root=False)
