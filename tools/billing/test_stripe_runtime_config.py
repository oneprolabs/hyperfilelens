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
    "HFL_STRIPE_SECRET_KEY": "rk_live_fixture",
    "HFL_STRIPE_WEBHOOK_SECRET": "whsec_fixture",
    "HFL_PERSONAL_BILLING_ENABLED": "0",
    "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
}
TEST = {
    **LIVE,
    "HFL_STRIPE_SECRET_KEY": "sk_test_fixture",
}


class StripeRuntimeConfigTests(unittest.TestCase):
    def host_config_file(self, overrides=None):
        directory = tempfile.TemporaryDirectory()
        path = Path(directory.name) / "stripe-live.env"
        values = {**LIVE, **(overrides or {})}
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
        os.chmod(path, 0o600)
        return directory, path

    def test_prod_without_host_config_stays_disabled_and_uses_no_stripe_file(self):
        values = {
            "HFL_DEPLOY_TARGET": "prod",
            "HFL_PERSONAL_BILLING_ENABLED": "0",
            "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
            "HFL_STRIPE_HOST_CONFIG": "0",
        }
        self.assertEqual(
            config.personal_billing_runtime_updates(values),
            {
                "HFL_PERSONAL_BILLING_ENABLED": "0",
                "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
                "HFL_STRIPE_ENV_FILE": "/dev/null",
                "HFL_STRIPE_HOST_CONFIG_DIR": "./data/stripe-live",
            },
        )

    def test_prod_host_config_keeps_billing_switches_out_of_runtime_env(self):
        directory, path = self.host_config_file()
        self.addCleanup(directory.cleanup)
        values = {
            "HFL_DEPLOY_TARGET": "prod",
            "HFL_STRIPE_HOST_CONFIG": "1",
        }
        expected = {
            "HFL_STRIPE_ENV_FILE": str(config.STRIPE_CONTAINER_ENV_FILE),
            "HFL_STRIPE_HOST_CONFIG_DIR": str(path.parent),
        }
        self.assertEqual(
            config.personal_billing_runtime_updates(values, path, require_root_owned_secrets=False),
            expected,
        )

    def test_prod_without_host_config_forces_billing_closed(self):
        values = {
            "HFL_DEPLOY_TARGET": "prod",
            "HFL_PERSONAL_BILLING_ENABLED": "1",
            "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
            "HFL_STRIPE_HOST_CONFIG": "0",
        }
        self.assertEqual(
            config.personal_billing_runtime_updates(values),
            {
                "HFL_PERSONAL_BILLING_ENABLED": "0",
                "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
                "HFL_STRIPE_ENV_FILE": "/dev/null",
                "HFL_STRIPE_HOST_CONFIG_DIR": "./data/stripe-live",
            },
        )

    def test_test_can_load_a_sandbox_host_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            host_dir = Path(temporary) / "stripe-test"
            host_dir.mkdir(mode=0o700)
            path = host_dir / "stripe-test.env"
            path.write_text("".join(f"{key}={value}\n" for key, value in TEST.items()))
            os.chmod(path, 0o600)
            values = {
                "HFL_DEPLOY_TARGET": "test",
                "HFL_STRIPE_HOST_CONFIG": "1",
            }
            self.assertEqual(
                config.personal_billing_runtime_updates(
                    values, path, require_root_owned_secrets=False
                ),
                {
                    "HFL_STRIPE_ENV_FILE": "/run/hfl-stripe/stripe-test.env",
                    "HFL_STRIPE_HOST_CONFIG_DIR": str(host_dir),
                },
            )
            self.assertEqual(
                config.validate_stripe_host_env_file(
                    path, require_root=False,
                    patterns=config.STRIPE_TEST_HOST_CONFIG_PATTERNS,
                    label="Stripe Sandbox",
                )["HFL_STRIPE_SECRET_KEY"],
                "sk_test_fixture",
            )

    def test_test_rejects_live_key_in_sandbox_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            host_dir = Path(temporary) / "stripe-test"
            host_dir.mkdir(mode=0o700)
            path = host_dir / "stripe-test.env"
            values = {**TEST, "HFL_STRIPE_SECRET_KEY": "rk_live_fixture"}
            path.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
            os.chmod(path, 0o600)
            with self.assertRaisesRegex(SystemExit, "HFL_STRIPE_SECRET_KEY"):
                config.validate_stripe_host_env_file(
                    path, require_root=False,
                    patterns=config.STRIPE_TEST_HOST_CONFIG_PATTERNS,
                    label="Stripe Sandbox",
                )

    def test_test_upgrade_creates_private_sandbox_file_without_overwriting_env_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = root / ".env"
            runtime_path = root / "runtime.env"
            host_dir = root / "stripe-test"
            active_file = host_dir / "stripe-test.env"
            template_file = host_dir / "stripe-test.env.example"
            original = "HFL_STRIPE_SECRET_KEY=sk_test_old\nHFL_STRIPE_PRICE_PLUS_MONTHLY=price_old\n"
            env_path.write_text(original)
            runtime_path.write_text(
                "HFL_DEPLOY_TARGET=test\n"
                "HFL_PERSONAL_BILLING_ENABLED=1\n"
                "HFL_STRIPE_HOST_CONFIG=1\n"
            )
            args = (
                env_path, "", "https://test.example.com", "", runtime_path,
                active_file, template_file,
            )
            config.apply_configuration(*args, require_root_owned_stripe_config=False, validate_only=True)
            self.assertFalse(host_dir.exists())

            config.apply_configuration(*args, require_root_owned_stripe_config=False)
            self.assertNotIn("HFL_STRIPE_SECRET_KEY=", env_path.read_text())
            self.assertNotIn("HFL_STRIPE_PRICE_PLUS_MONTHLY=", env_path.read_text())
            self.assertIn("HFL_STRIPE_ENV_FILE=/run/hfl-stripe/stripe-test.env\n", env_path.read_text())
            self.assertEqual(active_file.stat().st_mode & 0o777, 0o600)
            self.assertIn("HFL_PERSONAL_BILLING_ENABLED=0\n", active_file.read_text())
            self.assertIn("HFL_PERSONAL_BILLING_NEW_PURCHASES=0\n", active_file.read_text())
            self.assertIn("HFL_STRIPE_SECRET_KEY=\n", template_file.read_text())


    def test_empty_host_config_flag_defaults_to_disabled_for_test(self):
        self.assertEqual(
            config.personal_billing_runtime_updates(
                {"HFL_DEPLOY_TARGET": "test", "HFL_STRIPE_HOST_CONFIG": ""}
            ),
            {
                "HFL_PERSONAL_BILLING_ENABLED": "0",
                "HFL_PERSONAL_BILLING_NEW_PURCHASES": "0",
                "HFL_STRIPE_ENV_FILE": "/dev/null",
                "HFL_STRIPE_HOST_CONFIG_DIR": "./data/stripe-test",
            },
        )

    def test_validation_only_rejects_invalid_config_without_changing_env(self):
        with tempfile.TemporaryDirectory() as temporary:
            env_path = Path(temporary) / ".env"
            runtime_path = Path(temporary) / "runtime.env"
            original = "HFL_DEPLOY_TARGET=test\nHFL_INSECURE_TLS=0\n"
            env_path.write_text(original)
            runtime_path.write_text(
                "HFL_DEPLOY_TARGET=test\nHFL_STRIPE_HOST_CONFIG=invalid\n"
            )

            with self.assertRaisesRegex(SystemExit, "HFL_STRIPE_HOST_CONFIG must be 0 or 1"):
                config.apply_configuration(
                    env_path, "", "", "", runtime_path, validate_only=True
                )

            self.assertEqual(env_path.read_text(), original)

    def test_valid_test_config_preflight_does_not_change_env(self):
        with tempfile.TemporaryDirectory() as temporary:
            env_path = Path(temporary) / ".env"
            runtime_path = Path(temporary) / "runtime.env"
            original = "HFL_DEPLOY_TARGET=test\nHFL_INSECURE_TLS=0\n"
            env_path.write_text(original)
            runtime_path.write_text(
                "HFL_DEPLOY_TARGET=test\nHFL_STRIPE_HOST_CONFIG=\nHFL_INSECURE_TLS=0\n"
            )

            config.apply_configuration(
                env_path, "", "", "", runtime_path, validate_only=True
            )

            self.assertEqual(env_path.read_text(), original)

    def test_upgrade_validates_runtime_before_stopping_services(self):
        installer = (
            Path(__file__).resolve().parents[2] / "deploy/installer/install.sh"
        ).read_text()
        upgrade = installer.split("cmd_upgrade() {", 1)[1]
        self.assertLess(
            upgrade.index('runtime_helper="$(runtime_configuration_helper_from_source "${src_root}")"'),
            upgrade.index("compose_in_root stop scheduler"),
        )
        self.assertIn('validate_runtime_configuration "${runtime_helper}"', upgrade)

    def test_template_is_created_blank_and_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "stripe-live.env.example"
            config.ensure_stripe_host_env_template(path, require_root=False)
            first_content = path.read_text()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("HFL_STRIPE_ACCOUNT_ID=\n", first_content)
            self.assertIn("HFL_STRIPE_SECRET_KEY=\n", first_content)
            self.assertIn("HFL_PERSONAL_BILLING_NEW_PURCHASES=0\n", first_content)
            self.assertNotIn("rk_live_", first_content)
            path.write_text("operator changes are not overwritten\n")
            os.chmod(path, 0o600)
            config.ensure_stripe_host_env_template(path, require_root=False)
            self.assertEqual(path.read_text(), "operator changes are not overwritten\n")

    def test_template_mode_is_private(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "stripe-live.env.example"
            path.write_text("HFL_STRIPE_SECRET_KEY=\n")
            os.chmod(path, 0o644)
            with self.assertRaisesRegex(SystemExit, "must not be accessible"):
                config.ensure_stripe_host_env_template(path, require_root=False)

    def test_host_config_rejects_blank_or_placeholder_values(self):
        for invalid in (
            {"HFL_STRIPE_ACCOUNT_ID": ""},
            {"HFL_STRIPE_SECRET_KEY": "rk_live_REPLACE_ME"},
            {"HFL_STRIPE_WEBHOOK_SECRET": "whsec_REPLACE_ME"},
        ):
            directory, path = self.host_config_file(invalid)
            self.addCleanup(directory.cleanup)
            with self.subTest(setting=next(iter(invalid))), self.assertRaisesRegex(SystemExit, "invalid or incomplete"):
                config.validate_stripe_host_env_file(path, require_root=False)

    def test_host_config_rejects_unknown_duplicate_and_non_distinct_prices(self):
        directory, path = self.host_config_file()
        self.addCleanup(directory.cleanup)
        with path.open("a") as stream:
            stream.write("EXTRA_SETTING=value\n")
        with self.assertRaisesRegex(SystemExit, "unknown or duplicate"):
            config.validate_stripe_host_env_file(path, require_root=False)

        directory, path = self.host_config_file()
        self.addCleanup(directory.cleanup)
        with path.open("a") as stream:
            stream.write("HFL_STRIPE_ACCOUNT_ID=acct_duplicate\n")
        with self.assertRaisesRegex(SystemExit, "unknown or duplicate"):
            config.validate_stripe_host_env_file(path, require_root=False)

        directory, path = self.host_config_file({config.STRIPE_PRICE_KEYS[0]: "price_1"})
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(SystemExit, "must be distinct"):
            config.validate_stripe_host_env_file(path, require_root=False)

        directory, path = self.host_config_file({"HFL_PERSONAL_BILLING_NEW_PURCHASES": "true"})
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(SystemExit, "invalid or incomplete HFL_PERSONAL_BILLING_NEW_PURCHASES"):
            config.validate_stripe_host_env_file(path, require_root=False)

    def test_host_config_rejects_insecure_permissions(self):
        directory, path = self.host_config_file()
        self.addCleanup(directory.cleanup)
        os.chmod(path, 0o640)
        with self.assertRaisesRegex(SystemExit, "must not be accessible"):
            config.validate_stripe_host_env_file(path, require_root=False)

    def test_prod_apply_removes_stripe_values_from_generic_env(self):
        directory, host_config = self.host_config_file()
        self.addCleanup(directory.cleanup)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = root / ".env"
            runtime_path = root / "runtime.env"
            template_path = root / "stripe-live.env.example"
            old_values = {**LIVE, "HFL_STRIPE_HOST_SECRETS": "1"}
            env_path.write_text("\n".join(f"{key}={value}" for key, value in old_values.items()) + "\n")
            runtime_path.write_text(
                "HFL_DEPLOY_TARGET=prod\n"
                "HFL_PERSONAL_BILLING_ENABLED=0\n"
                "HFL_PERSONAL_BILLING_NEW_PURCHASES=0\n"
                "HFL_STRIPE_HOST_CONFIG=1\n"
            )
            config.apply_configuration(
                env_path,
                "",
                "https://app.example.com",
                "",
                runtime_path,
                host_config,
                template_path,
                require_root_owned_stripe_config=False,
            )
            stored = env_path.read_text()
            self.assertIn(f"HFL_STRIPE_ENV_FILE={config.STRIPE_CONTAINER_ENV_FILE}\n", stored)
            self.assertIn(f"HFL_STRIPE_HOST_CONFIG_DIR={host_config.parent}\n", stored)
            self.assertNotIn("HFL_STRIPE_ACCOUNT_ID=", stored)
            self.assertNotIn("HFL_STRIPE_SECRET_KEY=", stored)
            self.assertNotIn("HFL_STRIPE_HOST_SECRETS=", stored)
            self.assertTrue(template_path.is_file())

    def test_initial_prod_upgrade_preflight_and_apply_without_opening_sales(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = root / ".env"
            runtime_path = root / "runtime.env"
            host_dir = root / "stripe-live"
            template_path = host_dir / "stripe-live.env.example"
            active_file = host_dir / "stripe-live.env"
            original = (
                "HFL_STRIPE_ACCOUNT_ID=acct_old\n"
                "HFL_STRIPE_SECRET_KEY=rk_live_old\n"
                "HFL_STRIPE_ENV_FILE=/etc/hyperfilelens/stripe-live.env\n"
            )
            env_path.write_text(original)
            runtime_path.write_text(
                "HFL_DEPLOY_TARGET=prod\n"
                "HFL_PERSONAL_BILLING_ENABLED=1\n"
                "HFL_PERSONAL_BILLING_NEW_PURCHASES=0\n"
                "HFL_STRIPE_HOST_CONFIG=1\n"
            )
            args = (
                env_path,
                "",
                "https://app.example.com",
                "",
                runtime_path,
                active_file,
                template_path,
            )
            config.apply_configuration(*args, require_root_owned_stripe_config=False, validate_only=True)
            self.assertFalse(host_dir.exists())
            self.assertEqual(env_path.read_text(), original)
            self.assertEqual(runtime_path.stat().st_mode & 0o777, 0o644)

            config.apply_configuration(*args, require_root_owned_stripe_config=False)
            stored = env_path.read_text()
            self.assertIn(f"HFL_STRIPE_ENV_FILE={config.STRIPE_CONTAINER_ENV_FILE}\n", stored)
            self.assertIn(f"HFL_STRIPE_HOST_CONFIG_DIR={host_dir}\n", stored)
            self.assertNotIn("HFL_STRIPE_ACCOUNT_ID=", stored)
            self.assertNotIn("HFL_STRIPE_SECRET_KEY=", stored)
            self.assertNotIn("HFL_PERSONAL_BILLING_ENABLED=", stored)
            self.assertNotIn("HFL_PERSONAL_BILLING_NEW_PURCHASES=", stored)
            self.assertNotIn("rk_live_", template_path.read_text())
            self.assertTrue(active_file.is_file())
            self.assertEqual(active_file.stat().st_mode & 0o777, 0o600)
            self.assertIn("HFL_STRIPE_SECRET_KEY=\n", active_file.read_text())
            self.assertIn("HFL_PERSONAL_BILLING_ENABLED=0\n", active_file.read_text())
            self.assertIn("HFL_PERSONAL_BILLING_NEW_PURCHASES=0\n", active_file.read_text())

            active_file.chmod(0o644)
            with self.assertRaisesRegex(SystemExit, "must not be accessible"):
                config.apply_configuration(
                    *args, require_root_owned_stripe_config=False, validate_only=True
                )
            self.assertEqual(env_path.read_text(), stored)

    def test_upgrade_preserves_legacy_enable_switch_without_overwriting_host_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = root / ".env"
            runtime_path = root / "runtime.env"
            host_dir = root / "stripe-live"
            host_dir.mkdir(mode=0o700)
            active_file = host_dir / "stripe-live.env"
            original_host = "HFL_STRIPE_SECRET_KEY=rk_live_fixture\nHFL_PERSONAL_BILLING_NEW_PURCHASES=0\n"
            active_file.write_text(original_host)
            os.chmod(active_file, 0o600)
            env_path.write_text("HFL_PERSONAL_BILLING_ENABLED=1\nHFL_STRIPE_ACCOUNT_ID=acct_old\n")
            runtime_path.write_text("HFL_DEPLOY_TARGET=prod\nHFL_STRIPE_HOST_CONFIG=1\n")

            config.apply_configuration(
                env_path,
                "",
                "https://app.example.com",
                "",
                runtime_path,
                active_file,
                host_dir / "stripe-live.env.example",
                require_root_owned_stripe_config=False,
            )

            saved = active_file.read_text()
            self.assertIn(original_host, saved)
            self.assertIn("HFL_PERSONAL_BILLING_ENABLED=1\n", saved)
            self.assertIn("HFL_PERSONAL_BILLING_ENABLED=0\n", (host_dir / "stripe-live.env.example").read_text())
            self.assertNotIn("HFL_PERSONAL_BILLING_ENABLED=", env_path.read_text())


if __name__ == "__main__":
    unittest.main()
