"""Non-database checks for temporary credential handling on the Host."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.core.exceptions import ValidationError

from apps.storage.services.internal.kopia_cli import _environment
from apps.storage.services.internal.repository_provider import managed_repository_provider
from apps.storage.services.internal.repository_secrets import build_repository_runtime_payload
from apps.storage.services.internal.repository_secrets import (
    build_secret_payload, sanitize_repository_config, scrub_secrets,
)


class TemporaryCredentialHandlingTests(SimpleTestCase):
    def test_session_tokens_are_not_public_configuration(self):
        config = sanitize_repository_config({
            "bucket": "test-bucket", "session_token": "test-session-token",
            "secret_access_key": "test-secret",
        })
        self.assertEqual(config, {"bucket": "test-bucket"})
        value = scrub_secrets({
            "session_token": "test-session-token",
            "securitytoken": "test-huawei-token",
            "credential_lease": {"token": "test-execution-capability"},
            "detail": "session_token=test-session-token securitytoken=test-huawei-token",
        })
        self.assertNotIn("test-session-token", str(value))
        self.assertNotIn("test-huawei-token", str(value))
        self.assertNotIn("test-execution-capability", str(value))

    def test_session_token_is_encrypted_secret_material_and_reaches_runtime_payload(self):
        payload = build_secret_payload(repository_type="s3", config={},
                                       credential_payload={"secret_access_key": "sk", "session_token": "sts"})
        self.assertEqual(payload["session_token"], "sts")
        self.assertNotIn("session_token", sanitize_repository_config({"session_token": "sts"}))

    def test_runtime_payload_forwards_sts_session_token(self):
        repository = SimpleNamespace(id=71, repo_type="s3", status="created", s3_bucket="fixture",
                                     s3_platform="custom", config={"endpoint": "s3.fixture.test"})
        with (
            patch("apps.storage.services.internal.repository_secrets.resolve_repository_secrets",
                  return_value={"secret_access_key": "sk", "session_token": "sts", "kopia_password": "kp"}),
            patch("apps.storage.services.internal.repository_ownership.ownership_payload_for_node", return_value={}),
            patch("apps.storage.services.internal.repository_provider.managed_repository_provider", return_value=None),
        ):
            payload = build_repository_runtime_payload(repository=repository)
        self.assertEqual(payload["session_token"], "sts")
        self.assertNotIn("session_token", payload["ownership"])

    def test_kopia_does_not_inherit_another_repository_session(self):
        repository = SimpleNamespace(config={"access_key_id": "test-access"})
        with (
            patch.dict("os.environ", {
                "AWS_SESSION_TOKEN": "unrelated-session",
                "KOPIA_S3_CREDENTIALS_FILE": "/unrelated/identity.json",
            }),
            patch(
                "apps.storage.services.internal.kopia_cli.resolve_repository_secrets",
                return_value={"secret_access_key": "test-secret", "kopia_password": "test-password"},
            ),
        ):
            env = _environment(repository)
        self.assertEqual(env["AWS_SESSION_TOKEN"], "")
        self.assertEqual(env["AWS_SECRET_ACCESS_KEY"], "test-secret")
        self.assertNotIn("KOPIA_S3_CREDENTIALS_FILE", env)

    def test_unsupported_managed_credential_mode_never_falls_back_to_legacy(self):
        with self.assertRaises(ValidationError):
            managed_repository_provider(SimpleNamespace(config={"credential_mode": "unknown-mode"}))
