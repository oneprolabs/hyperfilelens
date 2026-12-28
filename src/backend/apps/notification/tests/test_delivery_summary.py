from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from apps.iam.models import Membership, Organization
from apps.notification.models import NotificationChannel, NotificationLog


class DeliverySummaryTests(APITestCase):
    def test_summary_uses_one_log_query_and_preserves_default_stats(self) -> None:
        user = get_user_model().objects.create_user(username="delivery-summary-tester")
        org = Organization.objects.create(key="delivery-org", name="Delivery organization")
        Membership.objects.create(user=user, organization=org, role=Membership.Role.ADMIN)
        self.client.force_authenticate(user=user)
        first = NotificationChannel.objects.create(
            organization=org, name="First", channel_type="email",
        )
        second = NotificationChannel.objects.create(
            organization=org, name="Second", channel_type="email",
        )
        other_org = Organization.objects.create(key="other-delivery-org", name="Other organization")
        hidden = NotificationChannel.objects.create(
            organization=other_org, name="Hidden", channel_type="email",
        )
        NotificationLog.objects.create(organization=org, channel=first, status="success")
        failure = NotificationLog.objects.create(organization=org, channel=first, status="failed")
        NotificationLog.objects.create(organization=org, channel=second, status="success")
        NotificationLog.objects.create(organization=other_org, channel=hidden, status="failed")

        url = "/api/v1/notifications/logs/stats/"
        headers = {"HTTP_X_ORG_KEY": org.key}
        expected = {"total": 3, "success": 2, "failed": 1, "success_rate": 66.67}
        with CaptureQueriesContext(connection) as queries:
            summary = self.client.get(url, {"projection": "summary"}, **headers)
        self.assertEqual(summary.status_code, 200, summary.data)
        self.assertEqual(summary.data, expected)
        log_queries = [query["sql"] for query in queries if 'FROM "notification_logs"' in query["sql"]]
        self.assertEqual(len(log_queries), 1)

        default = self.client.get(url, **headers)
        self.assertEqual(default.status_code, 200, default.data)
        self.assertEqual({key: default.data[key] for key in expected}, expected)
        self.assertEqual(default.data["channels"], 2)
        self.assertEqual([row["id"] for row in default.data["recent_failed"]], [str(failure.pk)])

        filtered = self.client.get(url, {"projection": "summary", "channel_id": first.pk}, **headers)
        self.assertEqual(filtered.data, {"total": 2, "success": 1, "failed": 1, "success_rate": 50.0})
        empty = self.client.get(url, {"projection": "summary", "channel_id": hidden.pk}, **headers)
        self.assertEqual(empty.data, {"total": 0, "success": 0, "failed": 0, "success_rate": 0})
