from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.alert.models import AlertRecord
from apps.iam.models import Organization
from apps.notification.models import NotificationChannel, NotificationLog
from apps.notification.models import UserNotification


class NotificationScopeTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            key="notification-scope-org",
            name="Notification Scope",
        )
        self.request = SimpleNamespace(hfl_support_readonly=False)

    @staticmethod
    def provider():
        return object()

    def test_empty_delivery_logs_skip_derived_authorization(self):
        from apps.iam.notification_access import filter_notification_logs

        with (
            patch(
                "apps.iam.notification_access.get_authz_provider",
                return_value=self.provider(),
            ),
            patch("apps.iam.notification_access.request_authorization") as authorize,
            patch("apps.iam.notification_access.filter_activity_queryset") as activity,
            patch("apps.iam.notification_access.filter_queryset_by_resource_field") as resources,
        ):
            result = filter_notification_logs(
                self.request,
                NotificationLog.objects.filter(organization=self.org),
            )

        self.assertEqual(result.count(), 0)
        authorize.assert_not_called()
        activity.assert_not_called()
        resources.assert_not_called()

    def test_empty_inbox_skips_alert_and_node_authorization(self):
        from apps.iam.notification_inbox_access import filter_user_notification_queryset

        with (
            patch(
                "apps.iam.notification_inbox_access.get_repository_provider",
                return_value=object(),
            ),
            patch(
                "apps.iam.notification_inbox_access.get_authz_provider",
                return_value=self.provider(),
            ),
            patch("apps.iam.notification_inbox_access.filter_activity_queryset") as activity,
            patch("apps.iam.notification_inbox_access.filter_resource_queryset") as resources,
        ):
            result = filter_user_notification_queryset(
                self.request,
                UserNotification.objects.filter(
                    organization=self.org,
                    user_id=-1,
                ),
            )

        self.assertEqual(result.count(), 0)
        activity.assert_not_called()
        resources.assert_not_called()

    def test_inbox_authorization_only_receives_referenced_sources(self):
        from apps.iam.notification_inbox_access import filter_user_notification_queryset

        user = get_user_model().objects.create_user(username="inbox-scope-user")
        visible = AlertRecord.objects.create(
            organization=self.org,
            type="event",
            severity="warning",
            status="firing",
            title="Referenced alert",
            fingerprint="inbox-referenced-alert",
        )
        hidden = AlertRecord.objects.create(
            organization=self.org,
            type="event",
            severity="critical",
            status="firing",
            title="Unreferenced alert",
            fingerprint="inbox-unreferenced-alert",
        )
        UserNotification.objects.create(
            user=user,
            organization=self.org,
            event_type="alert.firing",
            source_type="alert",
            source_id=str(visible.pk),
            title="Referenced alert",
        )
        UserNotification.objects.create(
            user=user,
            organization=self.org,
            event_type="alert.legacy",
            source_type="alert",
            source_id="not-a-uuid",
            title="Malformed legacy alert",
        )
        seen = {}

        def capture_alerts(_request, queryset, *, action, **kwargs):
            seen["ids"] = set(queryset.values_list("pk", flat=True))
            seen["action"] = action
            seen["kwargs"] = kwargs
            return queryset

        with (
            patch(
                "apps.iam.notification_inbox_access.get_repository_provider",
                return_value=object(),
            ),
            patch(
                "apps.iam.notification_inbox_access.get_authz_provider",
                return_value=self.provider(),
            ),
            patch(
                "apps.iam.notification_inbox_access.filter_activity_queryset",
                side_effect=capture_alerts,
            ),
            patch(
                "apps.iam.notification_inbox_access.filter_resource_queryset",
                side_effect=lambda _request, queryset, *_args, **_kwargs: queryset,
            ) as resources,
        ):
            result = filter_user_notification_queryset(
                self.request,
                UserNotification.objects.filter(
                    organization=self.org,
                    user=user,
                ),
            )

        self.assertEqual(result.count(), 1)
        self.assertEqual(seen["ids"], {visible.pk})
        self.assertEqual(seen["action"], "operations.alerts.view")
        self.assertEqual(seen["kwargs"], {})
        resources.assert_not_called()
        self.assertNotIn(hidden.pk, seen["ids"])

    def test_delivery_authorization_only_receives_referenced_alerts(self):
        from apps.iam.notification_access import filter_notification_logs

        channel = NotificationChannel.objects.create(
            organization=self.org,
            name="Scope channel",
            channel_type="webhook",
        )
        alert = AlertRecord.objects.create(
            organization=self.org,
            type="event",
            severity="warning",
            status="firing",
            title="Referenced alert",
            fingerprint="referenced-alert",
        )
        hidden = AlertRecord.objects.create(
            organization=self.org,
            type="event",
            severity="critical",
            status="firing",
            title="Unreferenced alert",
            fingerprint="unreferenced-alert",
        )
        NotificationLog.objects.create(
            organization=self.org,
            channel=channel,
            alert_record_id=alert.pk,
            status="success",
        )
        context = SimpleNamespace(
            org=self.org,
            valid=True,
            fence_queryset=lambda queryset: queryset,
            has_org_action=lambda action: False,
            has_organization_resource_scope=lambda: False,
        )
        seen = {}

        def capture_alerts(_request, queryset, *, action, **kwargs):
            seen["ids"] = set(queryset.values_list("pk", flat=True))
            seen["action"] = action
            seen["kwargs"] = kwargs
            return queryset

        with (
            patch(
                "apps.iam.notification_access.get_authz_provider",
                return_value=self.provider(),
            ),
            patch(
                "apps.iam.notification_access.request_authorization",
                return_value=context,
            ),
            patch(
                "apps.iam.notification_access.filter_activity_queryset",
                side_effect=capture_alerts,
            ),
            patch(
                "apps.iam.notification_access.filter_queryset_by_resource_field",
                side_effect=lambda _request, queryset, *_args, **_kwargs: queryset,
            ),
        ):
            result = filter_notification_logs(
                self.request,
                NotificationLog.objects.filter(organization=self.org),
            )

        self.assertEqual(result.count(), 1)
        self.assertEqual(seen["ids"], {alert.pk})
        self.assertEqual(seen["action"], "operations.notification_records.view")
        self.assertEqual(seen["kwargs"], {})
        self.assertNotIn(hidden.pk, seen["ids"])
