import base64
import hashlib
import json
import secrets
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.agent_integration.models import IntegrationApiKey, IntegrationApiKeySecret
from apps.agent_integration.services.secret_storage import (
    IntegrationSecretUnavailable,
    load_secret,
    store_secret,
)
from apps.iam.models import Organization


class IntegrationApiKeySecretTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(
            username="secret-storage@example.test"
        )
        cls.org = Organization.objects.create(
            name="Secret Storage Test", key="secret-storage-test"
        )

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.keyring = Path(directory) / "keyring.json"
        self.enterContext(
            override_settings(HFL_INTEGRATION_KEYRING_FILE=str(self.keyring))
        )
        self.v1 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        self.v2 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        self.write_keyring("v1", v1=self.v1)
        self.key, self.value = self.new_key()

    def write_keyring(self, active, **keys):
        self.keyring.write_text(
            json.dumps({"active": active, "keys": keys}), encoding="utf-8"
        )

    def new_key(self):
        value = "hfl_api_" + secrets.token_hex(32)
        return IntegrationApiKey.objects.create(
            name="Storage test",
            user=self.owner,
            organization=self.org,
            key_digest=hashlib.sha256(value.encode("ascii")).hexdigest(),
        ), value

    def test_secret_records_are_not_registered_with_automatic_admin_crud(self):
        self.assertFalse(admin.site.is_registered(IntegrationApiKeySecret))

    def test_round_trip_preserves_the_verifier_and_does_not_store_plaintext(self):
        with self.assertRaises(IntegrationSecretUnavailable):
            load_secret(self.key)
        store_secret(self.key, self.value)
        row = IntegrationApiKeySecret.objects.get(api_key=self.key)
        self.assertEqual(row.key_version, "v1")
        self.assertEqual(row.format_version, 1)
        self.assertEqual(len(row.nonce), 12)
        self.assertEqual(len(row.ciphertext), len(self.value) + 16)
        self.assertNotIn(self.value.encode("ascii"), bytes(row.ciphertext))
        self.assertTrue(load_secret(self.key) == self.value)
        self.key.refresh_from_db()
        self.assertEqual(
            self.key.key_digest, hashlib.sha256(self.value.encode("ascii")).hexdigest()
        )
        with self.assertRaises(IntegrationSecretUnavailable):
            store_secret(self.key, self.value)

    def test_wrong_original_cannot_be_attached(self):
        _, different_value = self.new_key()
        with self.assertRaises(IntegrationSecretUnavailable):
            store_secret(self.key, different_value)
        self.assertFalse(
            IntegrationApiKeySecret.objects.filter(api_key=self.key).exists()
        )

    def test_missing_invalid_and_missing_version_configuration_fail_closed(self):
        with override_settings(
            HFL_INTEGRATION_KEYRING_FILE="", SECRET_KEY="fixture-django-setting"
        ):
            with self.assertRaises(IntegrationSecretUnavailable):
                store_secret(self.key, self.value)
        self.write_keyring(
            "v1", v1=base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        )
        with self.assertRaises(IntegrationSecretUnavailable):
            store_secret(self.key, self.value)
        self.assertFalse(
            IntegrationApiKeySecret.objects.filter(api_key=self.key).exists()
        )
        self.write_keyring("v1", v1=self.v1)
        store_secret(self.key, self.value)
        self.write_keyring("v2", v2=self.v2)
        with self.assertRaises(IntegrationSecretUnavailable):
            load_secret(self.key)

    def test_ciphertext_integrity_and_binding_to_the_key_record(self):
        store_secret(self.key, self.value)
        rows = IntegrationApiKeySecret.objects.filter(api_key=self.key)
        row = rows.get()
        original = bytes(row.ciphertext)
        rows.update(ciphertext=bytes([original[0] ^ 1]) + original[1:])
        with self.assertRaisesRegex(
            IntegrationSecretUnavailable, "could not be decrypted"
        ):
            load_secret(self.key)
        other_key, _ = self.new_key()
        rows.update(api_key=other_key, ciphertext=original)
        with self.assertRaisesRegex(
            IntegrationSecretUnavailable, "could not be decrypted"
        ):
            load_secret(other_key)

    def test_rotation_uses_the_active_version_but_reads_an_older_version(self):
        store_secret(self.key, self.value)
        self.write_keyring("v2", v1=self.v1, v2=self.v2)
        other_key, other_value = self.new_key()
        store_secret(other_key, other_value)
        self.assertEqual(
            IntegrationApiKeySecret.objects.get(api_key=other_key).key_version, "v2"
        )
        self.assertTrue(load_secret(self.key) == self.value)
        self.assertTrue(load_secret(other_key) == other_value)

    def test_nonce_cannot_be_reused_for_the_same_stored_version(self):
        store_secret(self.key, self.value)
        row = IntegrationApiKeySecret.objects.get(api_key=self.key)
        other_key, _ = self.new_key()
        with self.assertRaises(IntegrityError), transaction.atomic():
            IntegrationApiKeySecret.objects.create(
                api_key=other_key,
                nonce=row.nonce,
                ciphertext=row.ciphertext,
                key_version=row.key_version,
            )

    def test_inactive_keys_cannot_store_or_load_a_secret(self):
        store_secret(self.key, self.value)
        for condition in ("disabled_at", "expires_at", "revoked_at"):
            with self.subTest(condition=condition):
                queryset = IntegrationApiKey.objects.filter(pk=self.key.pk)
                queryset.update(**{condition: timezone.now() - timedelta(seconds=1)})
                with self.assertRaises(IntegrationSecretUnavailable):
                    load_secret(self.key)
                with self.assertRaises(IntegrationSecretUnavailable):
                    store_secret(self.key, self.value)
                queryset.update(**{condition: None})
