import base64
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from apps.agent_integration.models import IntegrationApiKey
from apps.agent_integration.services.enrollment import issue_enrollment
from apps.agent_integration.services.secret_storage import store_secret
from apps.iam.models import Membership, Organization


class ConcurrentEnrollmentTests(TransactionTestCase):
    def test_only_one_concurrent_redemption_returns_the_runtime_key(self):
        directory = self.enterContext(TemporaryDirectory())
        keyring = Path(directory) / "keyring.json"
        keyring.write_text(
            json.dumps(
                {
                    "active": "v1",
                    "keys": {
                        "v1": base64.b64encode(secrets.token_bytes(32)).decode("ascii")
                    },
                }
            ),
            encoding="utf-8",
        )
        self.enterContext(override_settings(HFL_INTEGRATION_KEYRING_FILE=str(keyring)))
        owner = get_user_model().objects.create_user(
            username="enrollment-race@example.test"
        )
        org = Organization.objects.create(name="Enrollment race", key="enrollment-race")
        Membership.objects.create(
            user=owner, organization=org, role=Membership.Role.OWNER
        )
        value = "hfl_api_" + secrets.token_hex(32)
        key = IntegrationApiKey.objects.create(
            user=owner,
            organization=org,
            name="Race test",
            key_digest=hashlib.sha256(value.encode("ascii")).hexdigest(),
        )
        store_secret(key, value)
        code = issue_enrollment(key)["connection_code"]
        barrier = Barrier(2)

        def attempt():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                response = APIClient().post(
                    "/api/v1/agent-integration/enrollment/redeem/",
                    {"key_id": str(key.pk), "connection_code": code},
                    format="json",
                    secure=True,
                )
                return response.status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(attempt) for _ in range(2)]
            self.assertEqual(
                sorted(attempt.result(timeout=15) for attempt in attempts), [200, 403]
            )
