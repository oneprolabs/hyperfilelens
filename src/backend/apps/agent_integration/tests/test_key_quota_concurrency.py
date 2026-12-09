from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings

from apps.agent_integration.models import IntegrationApiKey
from apps.agent_integration.services.keys import create_key
from apps.iam.models import Organization
from common.errors.app_error import AppError


@override_settings(HFL_INTEGRATION_KEY_LIMIT_PER_USER=1)
class ConcurrentKeyQuotaTests(TransactionTestCase):
    @patch("apps.agent_integration.services.keys.record_event")
    @patch("apps.agent_integration.services.keys.store_secret")
    def test_parallel_creates_in_different_organizations_share_the_last_slot(self, store_secret, record_event):
        owner = get_user_model().objects.create_user(username="quota-race@example.test")
        orgs = [Organization.objects.create(name=f"Quota {i}", key=f"quota-{i}") for i in range(2)]
        barrier = Barrier(2)

        def attempt(org):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                create_key(SimpleNamespace(user=owner), org, name="Race test", lifetime_months=0)
                return 201
            except AppError as exc:
                self.assertEqual(exc.code, "AGENT_INTEGRATION.KEY_LIMIT_REACHED")
                return exc.status
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(attempt, org) for org in orgs]
            self.assertEqual(sorted(attempt.result(timeout=15) for attempt in attempts), [201, 409])
        self.assertEqual(IntegrationApiKey.objects.filter(user=owner).count(), 1)
        store_secret.assert_called_once()
        record_event.assert_called_once()
