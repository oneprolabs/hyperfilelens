from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from django.test import TestCase

from apps.alert.models import AlertRecord
from apps.iam.activity_access import _filter_activity_sql
from apps.iam.models import Organization
from apps.task.models import Task


class TaskActivityLookupTests(TestCase):
    def test_task_reference_matching_preserves_existing_visibility(self):
        org = Organization.objects.create(key="activity-lookup", name="Activity Lookup")
        other_org = Organization.objects.create(key="activity-other", name="Other Organization")
        task = Task.objects.create(
            organization_id=org.pk, task_type=Task.Type.BACKUP,
            task_uuid=UUID("ab12cd34-5678-90ab-cdef-1234567890ab"),
        )
        private_task = Task.objects.create(
            organization_id=org.pk, task_type=Task.Type.INSIGHT_WORKSPACE_RESTORE,
        )
        foreign_task = Task.objects.create(
            organization_id=other_org.pk, task_type=Task.Type.BACKUP,
        )
        canonical = str(task.task_uuid)
        visible_refs = (str(task.pk), f"0{task.pk}", canonical)
        hidden_refs = (
            "", "not-a-task", "9223372036854775808", canonical.upper(),
            task.task_uuid.hex, "{" + canonical + "}", canonical + "\n",
            str(private_task.pk), str(private_task.task_uuid),
            str(foreign_task.pk), str(foreign_task.task_uuid),
        )
        AlertRecord.objects.bulk_create([
            AlertRecord(
                organization=org, type="task", resource_type="task",
                resource_id=ref, title="Backup task alert", fingerprint=f"reference-{i}",
            )
            for i, ref in enumerate((*visible_refs, *hidden_refs))
        ])
        unrelated = AlertRecord.objects.create(
            organization=org, type="health", resource_type="node",
            resource_id="not-a-uuid", title="Node alert", fingerprint="unrelated",
        )

        # Supply the enterprise scope at its SPI boundary. The real activity
        # SQL and both task authorization filters still run against PostgreSQL.
        context = Mock()
        context.org = org
        context.user = SimpleNamespace(pk=1)
        context.valid = True
        context.has_action.return_value = True
        context.has_org_action.return_value = True
        context.has_organization_resource_scope.return_value = True
        context.fence_queryset.side_effect = lambda queryset: queryset
        visible = _filter_activity_sql(
            SimpleNamespace(), AlertRecord.objects.all(), context, None, "operations.alerts.view",
        )
        self.assertCountEqual(
            visible.values_list("resource_id", flat=True), [*visible_refs, unrelated.resource_id],
        )
        self.assertEqual(visible.count(), 4)
