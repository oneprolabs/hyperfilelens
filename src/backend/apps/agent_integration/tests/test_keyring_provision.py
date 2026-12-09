import base64
import hashlib
import json
import secrets
import stat
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.agent_integration.models import IntegrationApiKey, IntegrationApiKeySecret
from apps.agent_integration.services.secret_storage import load_secret, store_secret
from apps.iam.models import Organization


class PrepareIntegrationKeyringTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "integration_api_keyring.json"
        self.enterContext(
            override_settings(HFL_INTEGRATION_KEYRING_FILE=str(self.path))
        )

    def prep(self, **options):
        output = StringIO()
        call_command("prepare_integration_keyring", stdout=output, **options)
        self.assertEqual(output.getvalue(), "Integration keyring is ready.\n")

    def store_key(self):
        self.prep()
        owner = get_user_model().objects.create_user(
            username="keyring-test@example.test"
        )
        org = Organization.objects.create(key="keyring-test", name="Keyring test")
        value = f"hfl_api_{secrets.token_hex(32)}"
        key = IntegrationApiKey.objects.create(
            user=owner,
            organization=org,
            name="Fixture",
            key_digest=hashlib.sha256(value.encode("ascii")).hexdigest(),
        )
        store_secret(key, value)
        return key, value

    def test_fresh_install_before_table_exists(self):
        with mock.patch(
            "apps.agent_integration.management.commands.prepare_integration_keyring.connection.introspection.table_names",
            return_value=[],
        ):
            self.prep()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        ring = json.loads(self.path.read_bytes())
        self.assertEqual(ring["active"], "v1")
        self.assertEqual(len(base64.b64decode(ring["keys"]["v1"])), 32)

    def test_upgrade_and_restart_reuse_the_file_and_the_same_key(self):
        key, value = self.store_key()
        original = self.path.read_bytes()
        self.prep()
        with self.assertNumQueries(0):
            self.prep(check_only=True)
        self.assertTrue(self.path.read_bytes() == original)
        self.assertTrue(load_secret(key) == value)

    def test_missing_file_with_existing_ciphertext_never_generates_another_key(self):
        self.store_key()
        self.path.unlink()
        with self.assertRaisesRegex(CommandError, "Restore the original"):
            self.prep()
        self.assertFalse(self.path.exists())
        self.assertEqual(IntegrationApiKeySecret.objects.count(), 1)

    def test_replacement_material_under_the_same_version_is_detected_even_for_disabled_keys(
        self,
    ):
        key, _ = self.store_key()
        IntegrationApiKey.objects.filter(pk=key.pk).update(disabled_at=timezone.now())
        bad = json.dumps(
            {
                "active": "v1",
                "keys": {
                    "v1": base64.b64encode(secrets.token_bytes(32)).decode("ascii")
                },
            }
        ).encode("utf-8")
        self.path.write_bytes(bad)
        with self.assertRaisesRegex(CommandError, "does not match stored keys"):
            self.prep()
        self.assertTrue(self.path.read_bytes() == bad)

    def test_regular_api_start_does_not_create_or_modify_the_file(self):
        with self.assertRaisesRegex(CommandError, "missing"):
            self.prep(check_only=True)
        self.assertFalse(self.path.exists())
        self.prep()
        self.path.chmod(0o644)
        with self.assertRaisesRegex(CommandError, "owner-only"):
            self.prep(check_only=True)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)
        self.path.chmod(0o600)
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(CommandError, "invalid"):
            self.prep()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{")
