"""Internal at-rest storage; this module does not authorize console requests."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.agent_integration.models import IntegrationApiKey, IntegrationApiKeySecret

FORMAT_VERSION = 1
NONCE_SIZE = 12
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_RUNTIME_KEY = re.compile(rb"hfl_api_[a-f0-9]{64}")


class IntegrationSecretUnavailable(Exception):
    """No valid or accessible secret is available for this key."""


@sensitive_variables()
def _load_keyring() -> tuple[str, dict[str, bytes]]:
    # Read on demand so an atomic file replacement can activate a new version.
    path = settings.HFL_INTEGRATION_KEYRING_FILE
    if not path:
        raise IntegrationSecretUnavailable(
            "Integration key encryption is not configured."
        )
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        active, entries = data["active"], data["keys"]
        if (
            not isinstance(active, str)
            or not isinstance(entries, dict)
            or active not in entries
        ):
            raise ValueError
        keys = {}
        for version, value in entries.items():
            if not _VERSION.fullmatch(version) or not isinstance(value, str):
                raise ValueError
            material = base64.b64decode(value, validate=True)
            if len(material) != 32:
                raise ValueError
            keys[version] = material
        if len(set(keys.values())) != len(keys):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise IntegrationSecretUnavailable(
            "Integration key encryption is misconfigured."
        ) from None
    return active, keys


def _associated_data(key: IntegrationApiKey, key_version: str) -> bytes:
    return json.dumps(
        [
            "hfl.integration_api_key",
            FORMAT_VERSION,
            key_version,
            str(key.organization_id),
            str(key.user_id),
            str(key.pk),
        ],
        separators=(",", ":"),
    ).encode("ascii")


def _active_key(key_id) -> IntegrationApiKey:
    key = IntegrationApiKey.objects.select_for_update().filter(pk=key_id).first()
    if (
        key is None
        or key.revoked_at is not None
        or key.disabled_at is not None
        or (key.expires_at is not None and key.expires_at <= timezone.now())
    ):
        raise IntegrationSecretUnavailable("The integration key is unavailable.")
    return key


def _matches_verifier(key: IntegrationApiKey, value: bytes) -> bool:
    return bool(_RUNTIME_KEY.fullmatch(value)) and hmac.compare_digest(
        hashlib.sha256(value).hexdigest(),
        key.key_digest,
    )


@sensitive_variables("value", "plaintext", "keys")
@transaction.atomic
def store_secret(key: IntegrationApiKey, value: str) -> None:
    """Attach a verified original once; never replace or change a key's verifier."""
    key = _active_key(key.pk)
    plaintext = value.encode("utf-8")
    if not _matches_verifier(key, plaintext):
        raise IntegrationSecretUnavailable(
            "The original does not match the integration key."
        )
    if IntegrationApiKeySecret.objects.filter(api_key=key).exists():
        raise IntegrationSecretUnavailable(
            "An encrypted secret is already stored for this key."
        )
    version, keys = _load_keyring()
    nonce = secrets.token_bytes(NONCE_SIZE)
    ciphertext = AESGCM(keys[version]).encrypt(
        nonce, plaintext, _associated_data(key, version)
    )
    IntegrationApiKeySecret.objects.create(
        api_key=key,
        ciphertext=ciphertext,
        nonce=nonce,
        key_version=version,
        format_version=FORMAT_VERSION,
    )


@sensitive_variables("value", "keys", "material")
@transaction.atomic
def load_secret(key: IntegrationApiKey) -> str:
    """Read only after the caller has checked identity, ownership, and access."""
    key = _active_key(key.pk)
    row = IntegrationApiKeySecret.objects.filter(api_key=key).first()
    if row is None:
        raise IntegrationSecretUnavailable(
            "No encrypted secret is available for this key."
        )
    _, keys = _load_keyring()
    return _decrypt_secret(row, keys).decode("ascii")


@sensitive_variables("value", "keys", "material")
def _decrypt_secret(row: IntegrationApiKeySecret, keys: dict[str, bytes]) -> bytes:
    if row.format_version != FORMAT_VERSION or len(row.nonce) != NONCE_SIZE:
        raise IntegrationSecretUnavailable("Unsupported integration key secret format.")
    key = row.api_key
    material = keys.get(row.key_version)
    if material is None:
        raise IntegrationSecretUnavailable(
            "The integration key encryption version is unavailable."
        )
    try:
        value = AESGCM(material).decrypt(
            bytes(row.nonce),
            bytes(row.ciphertext),
            _associated_data(key, row.key_version),
        )
    except (InvalidTag, ValueError):
        raise IntegrationSecretUnavailable(
            "The integration key secret could not be decrypted."
        ) from None
    if not _matches_verifier(key, value):
        raise IntegrationSecretUnavailable(
            "The integration key secret does not match the verifier."
        )
    return value
