"""Provision and verify the installation-scoped integration keyring."""

import base64
import json
import os
import secrets
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.views.decorators.debug import sensitive_variables

from apps.agent_integration.models import IntegrationApiKeySecret
from apps.agent_integration.services.secret_storage import (
    IntegrationSecretUnavailable,
    _decrypt_secret,
    _load_keyring,
)


def _secret_rows():
    # Run before migrations, including first install or an upgrade from a
    # version that did not have this table. Check the real schema, not history.
    if (
        IntegrationApiKeySecret._meta.db_table
        not in connection.introspection.table_names()
    ):
        return IntegrationApiKeySecret.objects.none()
    return IntegrationApiKeySecret.objects.select_related("api_key")


@sensitive_variables()
def _create_keyring(path: Path) -> None:
    path.parent.chmod(0o700)
    # Publish a complete, private file atomically. Unlike os.replace(), link()
    # cannot overwrite a keyring created by another process during bootstrap.
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8") as temporary:
        json.dump(
            {
                "active": "v1",
                "keys": {
                    "v1": base64.b64encode(secrets.token_bytes(32)).decode("ascii")
                },
            },
            temporary,
        )
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, path)
        except FileExistsError:
            return
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


class Command(BaseCommand):
    help = "Prepare the integration keyring without overwriting existing key material."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--check-only",
            action="store_true",
            help="Check the file without writing or querying the database.",
        )

    @sensitive_variables("keys")
    def handle(self, *, check_only, **options):
        configured = settings.HFL_INTEGRATION_KEYRING_FILE
        if not configured:
            raise CommandError("HFL_INTEGRATION_KEYRING_FILE is not configured.")
        path = Path(configured)
        rows = None if check_only else _secret_rows()
        try:
            try:
                path.lstat()
            except FileNotFoundError:
                if check_only or rows.exists():
                    raise CommandError(
                        "Integration keyring is missing. Restore the original keyring from backup; it was not replaced."
                    ) from None
                _create_keyring(path)

            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode) or stat.S_IMODE(mode) not in {0o400, 0o600}:
                raise CommandError(
                    "Integration keyring must be a regular file with owner-only permissions (0600 or 0400)."
                )
            _, keys = _load_keyring()
            if rows is not None:
                for row in rows.iterator(chunk_size=500):
                    _decrypt_secret(row, keys)
        except (IntegrationSecretUnavailable, OSError):
            raise CommandError(
                "Integration keyring is invalid, inaccessible, or does not match stored keys. "
                "Restore the original keyring or correct its configuration; it was not replaced."
            ) from None
        self.stdout.write("Integration keyring is ready.")
