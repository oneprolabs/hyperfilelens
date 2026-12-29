from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alert.models import AlertRecord
from apps.iam.models import Membership, Organization
from apps.iam.organization_policy import OrganizationPolicy
from common.extension_spi import get_authz_provider


class AlertOverviewTests(TestCase):
    url = "/api/v1/alerts/records/"

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="alert-overview")
        cls.org = Organization.objects.create(key="alert-overview", name="Alert Overview")
        other = Organization.objects.create(key="other-overview", name="Other Overview")
        Membership.objects.create(user=cls.user, organization=cls.org)
        now = timezone.now()
        for i, (status, severity) in enumerate(
            (("firing", "warning"), ("acknowledged", "critical"), ("firing", "info"), ("resolved", "critical")),
        ):
            AlertRecord.objects.create(
                organization=cls.org, type="task", title="Matching alert", message="Example",
                status=status, severity=severity, fingerprint=f"match-{i}",
                current_value="23.45", metadata={"fields": ["fixture"]},
                first_triggered_at=now - timedelta(minutes=1), last_triggered_at=now - timedelta(seconds=i),
                resolved_at=now if status == "resolved" else None,
            )
        AlertRecord.objects.create(
            organization=other, title="Matching alert", type="task", status="firing",
            severity="warning", fingerprint="outside-org",
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.headers = {"HTTP_X_ORG_KEY": self.org.key}

    def get_combined(self, params, *, personal=True):
        # Toggle the product boundary only. The real tenant queryset, SQL,
        # model converters and pagination still run.
        with patch(
            "apps.alert.api.views.record.resolve_organization_policy",
            return_value=OrganizationPolicy(mode="personal" if personal else "standard"),
        ):
            return self.client.get(self.url, {**params, "include_stats": "true"}, **self.headers)

    def test_combined_preserves_filtered_page_and_unfiltered_status_counters(self):
        scope = {"search": "Matching", "type": "task"}
        params = {**scope, "status": "firing", "page_size": 1}
        for page in (1, 2):
            with self.subTest(page=page):
                old_list = self.client.get(self.url, {**params, "page": page}, **self.headers)
                old_stats = self.client.get(self.url + "stats/", scope, **self.headers)
                combined = self.get_combined({**params, "page": page})
                self.assertEqual(combined.status_code, 200)
                self.assertEqual(combined.data["results"], old_list.data["results"])
                self.assertEqual(combined.data["count"], 2)
                self.assertEqual(combined.data["stats"], old_stats.data)
                self.assertEqual(combined.data["stats"]["total"], 4)
                self.assertEqual(combined.data["stats"]["critical"], 1)
                for link in ("next", "previous"):
                    old_url, new_url = old_list.data[link], combined.data[link]
                    if old_url is None:
                        self.assertIsNone(new_url)
                    else:
                        actual = parse_qs(urlparse(new_url).query)
                        self.assertEqual(actual.pop("include_stats"), ["true"])
                        self.assertEqual(actual, parse_qs(urlparse(old_url).query))

    def test_empty_filtered_page_still_returns_stats_and_invalid_page_is_404(self):
        first = self.get_combined({"status": "pending"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["results"], [])
        self.assertEqual(first.data["count"], 0)
        self.assertEqual(first.data["stats"]["total"], 4)
        self.assertEqual(self.get_combined({"status": "pending", "page": 2}).status_code, 404)
        empty = self.get_combined({"search": "nothing-matches"})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.data["stats"]["total"], 0)

    def test_unopted_list_and_standard_organization_do_not_add_stats(self):
        self.assertNotIn("stats", self.client.get(self.url, {}, **self.headers).data)
        self.assertNotIn("stats", self.get_combined({}, personal=False).data)

    def test_timestamp_ties_have_stable_page_boundaries(self):
        records = AlertRecord.objects.filter(organization=self.org)
        stamp = timezone.now()
        records.update(last_triggered_at=stamp, created_at=stamp)
        expected = [str(pk) for pk in records.order_by("-pk").values_list("pk", flat=True)]
        ids = []
        for page in (1, 2, 3, 4):
            response = self.get_combined({"page_size": 1, "page": page})
            self.assertEqual(response.status_code, 200)
            ids.append(response.data["results"][0]["id"])
        self.assertEqual(ids, expected)

    def test_special_pagination_keeps_legacy_behavior(self):
        for params in ({"limit": "0"}, {"limit": "-1"}, {"page": "last"}, {"page": "invalid"}):
            with self.subTest(params=params):
                legacy = self.client.get(self.url, params, **self.headers)
                combined = self.get_combined(params)
                self.assertEqual(combined.status_code, legacy.status_code)
                if legacy.status_code == 404:
                    self.assertEqual(combined.data["data"]["error_code"], legacy.data["data"]["error_code"])
                    self.assertEqual(combined.data["data"]["meta"], legacy.data["data"]["meta"])
                else:
                    self.assertEqual(combined.data, legacy.data)


class PersonalAlertOverviewTests(TestCase):
    @skipUnless(get_authz_provider() is not None, "requires the Personal authorization provider")
    def test_combined_list_and_counts_follow_live_personal_ownership(self):
        from apps.lens_bridge.models import (
            LensGatewayLink, LensKnowledgeSource, LensSessionLink, LensWorkspaceBinding,
        )
        from apps.membership.models import InstallationOrganizations, ResourceOwner
        from apps.membership.services.role_seeding import restore_default_organization_roles
        from apps.node.models import Node
        from apps.restore.models import RestoreRecord
        from apps.task.models import Task, TaskResource

        user = get_user_model().objects.create_user(username="personal-overview")
        other = get_user_model().objects.create_user(username="other-personal-overview")
        personal = Organization.objects.create(key="personal-overview", name="Personal Overview")
        team = Organization.objects.create(key="team-overview", name="Team Overview")
        InstallationOrganizations.objects.create(default_organization=team, personal_organization=personal)
        restore_default_organization_roles(organization=personal)
        Membership.objects.create(organization=personal, user=user, role="operator", resource_scope="own")
        client = APIClient()
        client.force_authenticate(user)

        def make_alert(owner, status):
            node = Node.objects.create(organization=personal, name=f"Host {owner.id}", role="agent")
            grant = ResourceOwner.objects.create(
                organization=personal, resource_type="node", resource_id=node.pk, owner=owner,
            )
            task = Task.objects.create(organization_id=personal.pk, task_type=Task.Type.SOURCE_UNREGISTER)
            TaskResource.objects.create(
                task=task, resource_type="backup_source", resource_subtype="agent", resource_id=node.pk,
            )
            alert = AlertRecord.objects.create(
                organization=personal, type="task", resource_type="task", resource_id=str(task.task_uuid),
                status=status, severity="critical", title=f"Alert {owner.id}", fingerprint=f"task-{task.pk}",
            )
            return alert, grant

        alert, grant = make_alert(user, "firing")
        make_alert(other, "resolved")
        # A task bound to the caller's own host is still private when it
        # belongs to a different user's Chat workspace.
        gateway = Node.objects.create(organization=personal, name="Gateway", role="gateway")
        link = LensGatewayLink.objects.create(organization=personal, gateway=gateway, scope="organization")
        source = LensKnowledgeSource.objects.create(
            organization=personal, gateway=gateway, gateway_link=link, name="Private data", source_path="/private",
        )
        workspace = LensWorkspaceBinding.objects.create(
            organization=personal, knowledge_source=source, gateway_link=link, workspace_kind="gateway_local",
            execution_organization_id=personal.pk, execution_node_id=gateway.pk,
            workspace_root="/data", identity_status="not_applicable",
        )
        LensSessionLink.objects.create(
            organization=personal, hfl_user=other, gateway_link=link, knowledge_source=source,
        )
        task = Task.objects.create(organization_id=personal.pk, task_type=Task.Type.INSIGHT_WORKSPACE_RESTORE)
        TaskResource.objects.create(
            task=task, resource_type="backup_source", resource_subtype="agent", resource_id=grant.resource_id,
            is_primary=True,
        )
        RestoreRecord.objects.create(
            organization_id=personal.pk, requesting_organization_id=personal.pk,
            target_execution_organization_id=personal.pk, target_execution_node_id=gateway.pk,
            purpose=RestoreRecord.Purpose.LENS_WORKSPACE, workspace_binding_id=workspace.pk,
            restore_uid="personal-overview-chat", idempotency_key="personal-overview-chat",
            source_mode="manual", source_type="agent", source_ref_id=grant.resource_id, source_snapshot_id=1,
            target_type="agent", target_ref_id=gateway.pk, task_id=task.pk, task_uuid=task.task_uuid,
        )
        AlertRecord.objects.create(
            organization=personal, title="Private Chat alert", type="task", resource_type="task",
            resource_id=str(task.pk), status="firing", severity="critical", fingerprint="private-chat",
        )
        AlertRecord.objects.create(
            organization=team, title="Other tenant", type="task", status="firing", severity="critical",
            fingerprint="other-tenant",
        )
        url = AlertOverviewTests.url
        headers = {"HTTP_X_ORG_KEY": personal.key}
        for expected_ids in ([str(alert.pk)], []):
            with self.subTest(expected_ids=expected_ids):
                combined = client.get(url, {"include_stats": "true"}, **headers)
                legacy = client.get(url, **headers)
                stats = client.get(url + "stats/", **headers)
                self.assertEqual(combined.status_code, 200, combined.data)
                self.assertEqual(combined.data["stats"], stats.data)
                self.assertEqual(combined.data["stats"]["critical"], len(expected_ids))
                self.assertEqual(combined.data["count"], len(expected_ids))
                self.assertEqual(combined.data["results"], legacy.data["results"])
                self.assertEqual([row["id"] for row in combined.data["results"]], expected_ids)
            if grant.pk:
                grant.delete()
