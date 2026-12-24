from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.iam.models import Membership, Organization
from apps.node.models import Node
from apps.protection.models import (
    BackupConfig,
    BackupPolicy,
    BackupSourceSnapshot,
    SnapshotUsageLease,
)
from apps.protection.services.backup_source_snapshot import create_source_snapshot
from apps.protection.services.snapshot_usage import acquire_snapshot_usage
from apps.protection.services.policy_execution import (
    _schedule_fire_key,
    apply_retention_policies,
    cron_matches_now,
    failed_snapshot_delete_candidates_for_config,
    retention_delete_candidates_for_config,
    schedule_matches_now,
)
from apps.storage.repositories.models import Repository


class PolicyExecutionTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="policy-exec@test.local",
            email="policy-exec@test.local",
            password="test-pass",
        )
        self.org = Organization.objects.create(key="policy-exec-org", name="Policy Exec Org")
        Membership.objects.create(user=self.user, organization=self.org, role=Membership.Role.ADMIN)
        self.agent = Node.objects.create(
            organization=self.org,
            name="policy-exec-agent",
            role=Node.Role.AGENT,
            status=Node.Status.ACTIVE, availability=Node.Availability.ONLINE,
        )
        self.repository = Repository.objects.create(
            organization_id=self.org.id,
            name="policy-exec-repo",
            repo_type=Repository.Type.S3,
            status=Repository.Status.CREATED,
            health=Repository.Health.ONLINE,
            s3_platform=Repository.S3Platform.CUSTOM,
            s3_bucket="policy-exec-bucket",
            config={
                "endpoint": "s3.example.internal:9000",
                "region": "cn-test-1",
                "prefix": "kopia/policy",
                "access_key_id": "ak",
                "secret_access_key": "sk",
                "kopia_password": "123456",
                "use_tls": False,
            },
        )
        self.config = BackupConfig.objects.create(
            organization_id=self.org.id,
            name="Policy exec config",
            source_type="agent",
            source_ref_id=self.agent.id,
            repository_id=self.repository.id,
        )
        self.policy = BackupPolicy.objects.create(
            organization_id=self.org.id,
            name="Keep latest only",
            is_active=True,
            schedule={"enabled": True, "cron_expr": "*/5 * * * *"},
            retention={
                "enabled": True,
                "recent_points": 1,
                "hourly_enabled": False,
                "hourly_hours": 1,
                "daily_enabled": False,
                "daily_days": 1,
                "weekly_enabled": False,
                "weekly_weeks": 1,
                "monthly_enabled": False,
                "monthly_months": 1,
                "annual_enabled": False,
                "annual_years": 1,
            },
            throttling={"enabled": False, "unlimited": True, "rate_mbps": 0},
            error_handling={"enabled": False},
        )

    def _snapshot(self, key: str, created_at):
        snapshot = create_source_snapshot(
            organization_id=self.org.id,
            source_type="agent",
            source_ref_id=self.agent.id,
            backup_config_id=self.config.id,
            repository_id=self.repository.id,
            task_id=1,
            task_uuid="00000000-0000-0000-0000-000000000001",
            idempotency_key=key,
            status=BackupSourceSnapshot.Status.AVAILABLE,
            directory_count=1,
        )
        BackupSourceSnapshot.objects.filter(id=snapshot.id).update(
            created_at=created_at,
            started_at=created_at,
            finished_at=created_at,
        )
        snapshot.refresh_from_db()
        return snapshot

    def test_cron_matches_simple_step_expression(self):
        now = datetime(2026, 6, 26, 10, 15, tzinfo=timezone.get_current_timezone())
        self.assertTrue(cron_matches_now("*/5 * * * *", now=now))
        self.assertFalse(cron_matches_now("*/10 * * * *", now=now))

    def test_structured_schedules_use_local_time_and_start_gate(self):
        daily = {
            "enabled": True,
            "mode": "daily",
            "timezone": "Asia/Shanghai",
            "starts_at": "2026-07-31T09:30",
            "time": "09:30",
            "cron_expr": "30 9 * * *",
        }

        self.assertFalse(
            schedule_matches_now(daily, now=datetime(2026, 7, 30, 1, 30, tzinfo=UTC))
        )
        self.assertTrue(
            schedule_matches_now(daily, now=datetime(2026, 7, 31, 1, 30, tzinfo=UTC))
        )
        self.assertFalse(
            schedule_matches_now(daily, now=datetime(2026, 7, 31, 9, 30, tzinfo=UTC))
        )

    def test_weekly_and_month_end_schedules_match_selected_calendar_days(self):
        weekly = {
            "enabled": True,
            "mode": "weekly",
            "timezone": "UTC",
            "starts_at": None,
            "time": "09:15",
            "weekdays": [1, 3, 5],
            "cron_expr": "15 9 * * 1,3,5",
        }
        monthly = {
            "enabled": True,
            "mode": "monthly",
            "timezone": "UTC",
            "starts_at": None,
            "time": "08:00",
            "month_days": [31],
            "month_end": True,
            "cron_expr": "0 8 31 * *",
        }

        self.assertTrue(
            schedule_matches_now(weekly, now=datetime(2026, 7, 31, 9, 15, tzinfo=UTC))
        )
        self.assertFalse(
            schedule_matches_now(weekly, now=datetime(2026, 8, 1, 9, 15, tzinfo=UTC))
        )
        self.assertTrue(
            schedule_matches_now(monthly, now=datetime(2026, 2, 28, 8, 0, tzinfo=UTC))
        )
        self.assertFalse(
            schedule_matches_now(monthly, now=datetime(2026, 2, 27, 8, 0, tzinfo=UTC))
        )

    def test_interval_anchor_and_legacy_cron_remain_compatible(self):
        interval = {
            "enabled": True,
            "mode": "interval",
            "timezone": "Asia/Shanghai",
            "starts_at": "2026-07-31T02:30",
            "interval_unit": "hour",
            "interval_value": 6,
            "cron_expr": "0 */6 * * *",
        }
        legacy = {"enabled": True, "cron_expr": "0 2 * * *"}

        self.assertTrue(
            schedule_matches_now(interval, now=datetime(2026, 7, 31, 0, 30, tzinfo=UTC))
        )
        self.assertFalse(
            schedule_matches_now(interval, now=datetime(2026, 7, 30, 23, 30, tzinfo=UTC))
        )
        self.assertTrue(
            schedule_matches_now(legacy, now=datetime(2026, 7, 31, 2, 0, tzinfo=UTC))
        )
        self.assertFalse(
            schedule_matches_now(legacy, now=datetime(2026, 7, 31, 18, 0, tzinfo=UTC))
        )

    def test_interval_start_seconds_round_up_to_the_next_scheduler_minute(self):
        interval = {
            "enabled": True,
            "mode": "interval",
            "timezone": "UTC",
            "starts_at": "2026-07-31T09:30:30",
            "interval_unit": "hour",
            "interval_value": 1,
            "cron_expr": "0 */1 * * *",
        }

        self.assertFalse(
            schedule_matches_now(interval, now=datetime(2026, 7, 31, 9, 30, 59, tzinfo=UTC))
        )
        self.assertTrue(
            schedule_matches_now(interval, now=datetime(2026, 7, 31, 9, 31, tzinfo=UTC))
        )
        self.assertTrue(
            schedule_matches_now(interval, now=datetime(2026, 7, 31, 10, 31, tzinfo=UTC))
        )

    def test_repeated_dst_wall_minute_uses_one_fire_key(self):
        schedule = {
            "enabled": True,
            "mode": "daily",
            "timezone": "America/New_York",
            "starts_at": None,
            "time": "01:30",
            "cron_expr": "30 1 * * *",
        }
        first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
        repeated = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)

        self.assertTrue(schedule_matches_now(schedule, now=first))
        self.assertTrue(schedule_matches_now(schedule, now=repeated))
        self.assertEqual(
            _schedule_fire_key(schedule, now=first),
            _schedule_fire_key(schedule, now=repeated),
        )

    def test_interval_uses_elapsed_time_across_repeated_dst_hour(self):
        schedule = {
            "enabled": True,
            "mode": "interval",
            "timezone": "America/New_York",
            "starts_at": "2026-11-01T00:30",
            "interval_unit": "hour",
            "interval_value": 1,
            "cron_expr": "0 */1 * * *",
        }
        first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
        repeated = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)

        self.assertTrue(schedule_matches_now(schedule, now=first))
        self.assertTrue(schedule_matches_now(schedule, now=repeated))
        self.assertNotEqual(
            _schedule_fire_key(schedule, now=first),
            _schedule_fire_key(schedule, now=repeated),
        )

    def test_legacy_cron_uses_explicit_timezone_and_preserves_utc_fallback(self):
        schedule = {"enabled": True, "cron_expr": "30 0 * * *"}
        now = datetime(2026, 9, 8, 16, 30, tzinfo=UTC)
        self.assertFalse(schedule_matches_now(schedule, now=now))
        self.assertEqual(_schedule_fire_key(schedule, now=now), "202609081630")
        schedule["timezone"] = "Asia/Shanghai"
        self.assertTrue(schedule_matches_now(schedule, now=now))
        self.assertEqual(_schedule_fire_key(schedule, now=now), "202609090030")

    def test_retention_uses_policy_calendar_boundaries_with_scheduling_disabled(self):
        cases = [
            ("day", "Asia/Shanghai", "2026-09-08T15:30:00+00:00", "2026-09-08T16:30:00+00:00"),
            ("week", "Asia/Shanghai", "2026-09-06T15:30:00+00:00", "2026-09-06T16:30:00+00:00"),
            ("month", "Asia/Shanghai", "2026-08-31T15:30:00+00:00", "2026-08-31T16:30:00+00:00"),
            ("year", "Asia/Shanghai", "2025-12-31T15:30:00+00:00", "2025-12-31T16:30:00+00:00"),
            ("hour", "Asia/Kathmandu", "2026-09-08T16:10:00+00:00", "2026-09-08T16:20:00+00:00"),
        ]
        fields = {"hour": ("hourly", "hours"), "day": ("daily", "days"),
                  "week": ("weekly", "weeks"), "month": ("monthly", "months"),
                  "year": ("annual", "years")}
        for unit, zone, before, after in cases:
            with self.subTest(unit=unit):
                BackupSourceSnapshot.objects.all().delete()
                old = self._snapshot(f"{unit}-before", datetime.fromisoformat(before))
                latest = self._snapshot(f"{unit}-after", datetime.fromisoformat(after))
                prefix, amount = fields[unit]
                self.policy.retention = {"enabled": True, "recent_points": 1,
                                         f"{prefix}_enabled": True, f"{prefix}_{amount}": 2}
                self.policy.schedule = {"enabled": False, "timezone": zone}
                now = latest.finished_at + timedelta(minutes=5)
                with timezone.override("America/Los_Angeles"):
                    self.assertEqual(retention_delete_candidates_for_config(
                        config=self.config, policy=self.policy, now=now), [])
                old.refresh_from_db()
                self.assertEqual(old.finished_at, datetime.fromisoformat(before))
                self.assertIsNone(old.deleted_at)
                for fallback in ({}, {"timezone": "UTC"}, {"timezone": "Invalid/Zone"}):
                    self.policy.schedule = fallback
                    with timezone.override("Asia/Shanghai"):
                        candidates = retention_delete_candidates_for_config(
                            config=self.config, policy=self.policy, now=now)
                    self.assertEqual([snapshot.id for snapshot in candidates], [old.id])

    def test_beginner_retention_uses_disjoint_age_bands_and_calendar_month_cutoff(self):
        now = datetime(2026, 12, 23, 12, tzinfo=UTC)
        self.policy.schedule = {"timezone": "UTC"}
        self.policy.retention = {"enabled": True, "age_bands": True, "recent_points": 10,
                                 "hourly_enabled": True, "hourly_hours": 48,
                                 "daily_enabled": True, "daily_days": 30,
                                 "monthly_enabled": True, "monthly_months": 12}
        for n in range(10):
            self._snapshot(f"recent-{n}", now - timedelta(minutes=n))
        self._snapshot("hourly-at-boundary", now - timedelta(days=2))
        old_daily = self._snapshot("older-daily", now - timedelta(days=2, hours=2))
        self._snapshot("latest-daily", now - timedelta(days=2, hours=1))
        self._snapshot("daily-at-boundary", now - timedelta(days=30))
        old_monthly = self._snapshot("older-monthly", now - timedelta(days=32))
        self._snapshot("latest-monthly", now - timedelta(days=30, hours=1))
        self._snapshot("calendar-year-cutoff", now.replace(year=2025))
        too_old = self._snapshot("before-calendar-cutoff", now.replace(year=2025) - timedelta(minutes=1))
        dropped = retention_delete_candidates_for_config(config=self.config, policy=self.policy, now=now)
        self.assertEqual({row.pk for row in dropped}, {old_daily.pk, old_monthly.pk, too_old.pk})

    def test_retention_dst_window_is_elapsed_time_and_repeated_hour_is_one_bucket(self):
        from zoneinfo import ZoneInfo

        self.policy.schedule = {"enabled": False, "timezone": "America/New_York"}
        self.policy.retention = {"enabled": True, "recent_points": 1,
                                 "hourly_enabled": True, "hourly_hours": 2}
        old = self._snapshot("dst-outside", datetime(2026, 3, 8, 6, 0, tzinfo=UTC))
        kept = self._snapshot("dst-inside", datetime(2026, 3, 8, 6, 45, tzinfo=UTC))
        self._snapshot("dst-latest", datetime(2026, 3, 8, 8, 0, tzinfo=UTC))
        now = datetime(2026, 3, 8, 8, 30, tzinfo=UTC).astimezone(ZoneInfo("America/New_York"))
        candidates = retention_delete_candidates_for_config(config=self.config, policy=self.policy, now=now)
        self.assertEqual([snapshot.id for snapshot in candidates], [old.id])
        self.assertNotIn(kept.id, [snapshot.id for snapshot in candidates])
        BackupSourceSnapshot.objects.all().delete()
        first = self._snapshot("dst-first", datetime(2026, 11, 1, 5, 30, tzinfo=UTC))
        self._snapshot("dst-repeat", datetime(2026, 11, 1, 6, 30, tzinfo=UTC))
        candidates = retention_delete_candidates_for_config(
            config=self.config, policy=self.policy, now=datetime(2026, 11, 1, 6, 45, tzinfo=UTC))
        self.assertEqual([snapshot.id for snapshot in candidates], [first.id])

    def test_retention_candidates_are_logical_snapshots(self):
        now = timezone.now()
        old = self._snapshot("old-logical", now - timedelta(days=3))
        latest = self._snapshot("latest-logical", now - timedelta(hours=1))

        candidates = retention_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
            now=now,
        )

        self.assertEqual([snapshot.id for snapshot in candidates], [old.id])
        self.assertNotIn(latest.id, [snapshot.id for snapshot in candidates])

    def test_retention_candidates_exclude_protected_snapshot(self):
        now = timezone.now()
        old = self._snapshot("protected-old", now - timedelta(days=3))
        self._snapshot("protected-latest", now - timedelta(hours=1))
        acquire_snapshot_usage(
            organization_id=self.org.id,
            snapshot_id=old.id,
            consumer_type=SnapshotUsageLease.ConsumerType.RESTORE,
            consumer_id=101,
        )

        candidates = retention_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
            now=now,
        )

        self.assertEqual(candidates, [])

    def test_protected_snapshot_does_not_consume_recent_point_limit(self):
        now = timezone.now()
        newest = self._snapshot("protected-newest", now - timedelta(hours=1))
        retained = self._snapshot("protected-retained", now - timedelta(days=2))
        expired = self._snapshot("protected-expired", now - timedelta(days=3))
        acquire_snapshot_usage(
            organization_id=self.org.id,
            snapshot_id=newest.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id=102,
        )

        candidates = retention_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
            now=now,
        )

        self.assertEqual([snapshot.id for snapshot in candidates], [expired.id])
        self.assertNotIn(retained.id, [snapshot.id for snapshot in candidates])

    def test_protected_snapshot_does_not_consume_daily_bucket(self):
        now = timezone.now()
        self.policy.retention = {
            "enabled": True,
            "recent_points": 1,
            "daily_enabled": True,
            "daily_days": 7,
        }
        self.policy.save(update_fields=["retention", "updated_at"])
        self._snapshot("daily-newest", now - timedelta(hours=1))
        protected = self._snapshot("daily-protected", now - timedelta(days=2))
        retained = self._snapshot(
            "daily-ordinary",
            now - timedelta(days=2, hours=1),
        )
        acquire_snapshot_usage(
            organization_id=self.org.id,
            snapshot_id=protected.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id=103,
        )

        candidates = retention_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
            now=now,
        )

        self.assertNotIn(protected.id, [snapshot.id for snapshot in candidates])
        self.assertNotIn(retained.id, [snapshot.id for snapshot in candidates])

    @patch("apps.protection.services.policy_execution._policy_configs")
    @patch(
        "apps.protection.services.policy_execution.create_and_queue_snapshot_delete_task"
    )
    def test_retention_schedules_failed_snapshots_before_normal_candidates(
        self, create_delete, policy_configs
    ):
        now = timezone.now()
        failed = self._snapshot("failed-logical", now - timedelta(days=4))
        failed.status = BackupSourceSnapshot.Status.FAILED
        failed.save(update_fields=["status", "updated_at"])
        old = self._snapshot("old-logical-for-order", now - timedelta(days=3))
        self._snapshot("latest-logical-for-order", now - timedelta(hours=1))
        policy_configs.return_value = [(self.config, self.policy)]
        create_delete.return_value.status = "pending"

        result = apply_retention_policies(now=now)

        self.assertEqual(result, {"retention_tasks": 2, "skipped": 0})
        self.assertEqual(
            [call.kwargs["source_snapshot"].id for call in create_delete.call_args_list],
            [failed.id, old.id],
        )

    def test_failed_candidates_exclude_in_flight_and_normal_snapshots(self):
        now = timezone.now()
        failed = self._snapshot("failed-candidate", now - timedelta(days=2))
        failed.status = BackupSourceSnapshot.Status.FAILED
        failed.save(update_fields=["status", "updated_at"])
        creating = self._snapshot("creating-not-candidate", now - timedelta(days=3))
        creating.status = BackupSourceSnapshot.Status.CREATING
        creating.save(update_fields=["status", "updated_at"])
        available = self._snapshot("available-not-failed", now - timedelta(days=4))

        candidates = failed_snapshot_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
        )

        self.assertEqual([snapshot.id for snapshot in candidates], [failed.id])
        self.assertNotIn(creating.id, [snapshot.id for snapshot in candidates])
        self.assertNotIn(available.id, [snapshot.id for snapshot in candidates])

    def test_failed_candidates_exclude_protected_snapshot(self):
        now = timezone.now()
        protected = self._snapshot("failed-protected", now - timedelta(days=3))
        protected.status = BackupSourceSnapshot.Status.FAILED
        protected.save(update_fields=["status", "updated_at"])
        SnapshotUsageLease.objects.create(
            organization_id=self.org.id,
            snapshot_id=protected.id,
            consumer_type=SnapshotUsageLease.ConsumerType.CHAT,
            consumer_id="legacy-active-chat",
        )
        deletable = self._snapshot("failed-deletable", now - timedelta(days=2))
        deletable.status = BackupSourceSnapshot.Status.FAILED
        deletable.save(update_fields=["status", "updated_at"])

        candidates = failed_snapshot_delete_candidates_for_config(
            config=self.config,
            policy=self.policy,
        )

        self.assertEqual([snapshot.id for snapshot in candidates], [deletable.id])
