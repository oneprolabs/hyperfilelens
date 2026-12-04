"""Tasks list, cards and legacy outcome links must use the same scoped query."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.iam.models import Organization
from apps.task.models import Task, TaskResource
from apps.task.tests import test_api as fixtures


class TaskListQueryTests(TestCase):
    setUp = fixtures.TaskApiTests.setUp
    _headers = fixtures.TaskApiTests._headers

    def task(self, **values):
        return Task.objects.create(
            organization_id=self.org.pk,
            **{"task_type": "repository_operation", "display_name": "Quick maintenance",
               "status": "failed", **values},
        )

    def listing(self, **params):
        response = self.client.get(
            "/api/v1/tasks/", {"include_stats": "true", **params}, **self._headers(),
        )
        self.assertEqual(response.status_code, 200, response.data)
        payload = response.data["data"]
        self.assertEqual(payload["pagination"]["total"], payload["stats"]["total"])
        self.assertEqual(sum(payload["stats"]["by_status"].values()), payload["stats"]["total"])
        separate = self.client.get("/api/v1/tasks/statistics/", params, **self._headers())
        self.assertEqual(separate.status_code, 200, separate.data)
        self.assertEqual(separate.data, payload["stats"])
        return payload

    def test_replacement_chain_folds_in_list_and_all_statistics(self):
        original = self.task()
        replacement = self.task(replaces_task=original, status="success")
        payload = self.listing(page_size=1)
        self.assertEqual(payload["stats"]["total"], 1)
        self.assertEqual(payload["list"][0]["task_uuid"], str(replacement.task_uuid))
        self.assertEqual(payload["stats"]["failed"], 0)

    def test_explicit_outcomes_uuid_and_finished_windows_keep_old_execution(self):
        now = timezone.now()
        old = self.task(finished_at=now - timedelta(hours=2))
        self.task(replaces_task=old, status="success", finished_at=now)
        for params in (
            {"status": "failed"},
            {"search": str(old.task_uuid)},
            {"task_uuids": str(old.task_uuid)},
            {"finished_after": (now - timedelta(hours=3)).isoformat(),
             "finished_before": (now - timedelta(hours=1)).isoformat(),
             "terminal_only": "true"},
        ):
            with self.subTest(params=params):
                payload = self.listing(**params)
                self.assertEqual(payload["stats"]["total"], 1)
                self.assertEqual(payload["list"][0]["task_uuid"], str(old.task_uuid))

    def test_activity_window_includes_long_running_completed_and_queued_tasks(self):
        now = timezone.now()
        start = now - timedelta(hours=24)
        running = self.task(task_type="backup", status="running", started_at=now - timedelta(days=3))
        completed = self.task(task_type="backup", status="success", started_at=now - timedelta(days=2),
                              finished_at=now - timedelta(hours=1))
        queued = self.task(task_type="backup", status="pending")
        old = self.task(task_type="backup", status="success", started_at=now - timedelta(days=4),
                        finished_at=now - timedelta(days=2))
        Task.objects.filter(pk__in=[running.pk, completed.pk, old.pk]).update(
            created_at=now - timedelta(days=4),
        )
        payload = self.listing(active_after=start.isoformat(),
                               active_before=(now + timedelta(seconds=1)).isoformat())
        self.assertEqual({row["id"] for row in payload["list"]},
                         {running.pk, completed.pk, queued.pk})

    def test_start_and_end_ordering_match_displayed_times_with_null_ends_last(self):
        now = timezone.now()
        early = self.task(started_at=now - timedelta(hours=3), finished_at=now - timedelta(hours=2))
        late = self.task(started_at=now - timedelta(hours=1), finished_at=now)
        pending = self.task(status="pending")
        for ordering, expected in (
            ("started_at", [early.pk, late.pk, pending.pk]),
            ("-started_at", [pending.pk, late.pk, early.pk]),
            ("finished_at", [early.pk, late.pk, pending.pk]),
            ("-finished_at", [late.pk, early.pk, pending.pk]),
        ):
            with self.subTest(ordering=ordering):
                self.assertEqual([r["id"] for r in self.listing(ordering=ordering)["list"]], expected)

    def test_all_statuses_and_empty_pages_have_matching_totals(self):
        self.assertEqual(self.listing()["stats"]["total"], 0)
        for value in Task.Status.values:
            self.task(task_type="backup", status=value)
        payload = self.listing(page_size=1)
        self.assertEqual(payload["stats"]["total"], 8)
        self.assertEqual(payload["stats"]["waiting"], 1)
        self.assertEqual(payload["stats"]["blocked"], 1)
        self.assertEqual(len(payload["list"]), 1)

    def test_resource_joins_do_not_double_count_statistics(self):
        task = self.task()
        for ref in (101, 102):
            TaskResource.objects.create(task=task, resource_type="host", resource_id=ref)
        self.assertEqual(self.listing(resource_type="host")["stats"]["total"], 1)

    def test_other_organizations_are_excluded_from_inline_statistics(self):
        other = Organization.objects.create(key="tasks-hidden", name="Other")
        Task.objects.create(organization_id=other.pk, task_type="backup", display_name="Hidden")
        self.assertEqual(self.listing()["stats"]["total"], 0)

    def test_statistics_remain_opt_in_for_existing_list_consumers(self):
        response = self.client.get("/api/v1/tasks/", **self._headers())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("stats", response.data["data"])
