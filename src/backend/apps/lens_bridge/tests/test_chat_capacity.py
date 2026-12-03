"""Capacity projections have no writes, infrastructure details or org totals."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from apps.iam.models import Organization
from apps.lens_bridge.models import (
    LensGatewayLink, LensKnowledgeSource, LensSessionLink, LensWorkspaceBinding,
)
from apps.lens_bridge.services.chat_capacity import (
    project_public_capacity, public_capacity_admission_reasons,
)
from apps.lens_bridge.services.public_gateway_capacity import user_public_gateway_usage
from apps.node.models import Node


class ChatCapacityProjectionTests(SimpleTestCase):
    def project(self, constraints, *, used=20, requested=30, complete=True):
        return project_public_capacity(
            usage={"used": used, "status": "complete" if complete else "unknown"},
            constraints=constraints, requested_bytes=requested,
        )

    def test_remaining_is_the_intersection_not_the_smallest_nominal_limit(self):
        for constraints in (
            [(100, 20), (-1, None), (-1, None)],
            [(-1, 20), (1000, 920), (-1, None)],
            [(100, 20), (1000, 500), (2000, 1920)],
        ):
            with self.subTest(constraints=constraints):
                capacity = self.project(constraints)
                self.assertEqual(capacity["used_bytes"], 20)
                self.assertEqual(capacity["remaining_bytes"], 80)
                self.assertEqual(capacity["after_create_bytes"], 50)
                self.assertTrue(capacity["available"])
                self.assertFalse(capacity["unlimited"])
                self.assertEqual(capacity["scope"], "organization_user")
                self.assertEqual(public_capacity_admission_reasons(
                    capacity=capacity, requested_bytes=30,
                ), [])

    def test_only_explicit_unlimited_constraints_produce_unlimited(self):
        for constraints in ([], [(-1, None)], [(-1, None), (-1, 500)]):
            capacity = self.project(constraints, used=None, complete=False)
            self.assertTrue(capacity["available"])
            self.assertTrue(capacity["unlimited"])
            self.assertIsNone(capacity["used_bytes"])
            self.assertIsNone(capacity["remaining_bytes"])
            self.assertIsNone(capacity["after_create_bytes"])

    def test_missing_policy_or_unknown_finite_usage_never_means_unlimited(self):
        for constraints in ([(None, None)], [(100, None)], [(-1, None), (100, None)]):
            capacity = self.project(constraints)
            self.assertFalse(capacity["available"])
            self.assertFalse(capacity["unlimited"])
            self.assertIsNone(capacity["remaining_bytes"])
            self.assertEqual(public_capacity_admission_reasons(
                capacity=capacity, requested_bytes=30,
            ), ["capacity_unavailable"])

    def test_full_overfull_and_zero_capacity_match_growth_admission(self):
        for limit, used in ((100, 100), (100, 150), (0, 0)):
            for requested in (0, 1):
                capacity = self.project([(limit, used)], requested=requested)
                self.assertEqual(capacity["remaining_bytes"], 0)
                self.assertEqual(capacity["after_create_bytes"], 0)
                self.assertEqual(public_capacity_admission_reasons(
                    capacity=capacity, requested_bytes=requested,
                ), ["capacity_exceeded"])

    def test_persistent_attribution_failure_is_distinct_from_transient_metering(self):
        capacity = project_public_capacity(
            usage={"used": None, "status": "unknown", "reason": "workspace_attribution_conflict"},
            constraints=[(100, None)], requested_bytes=1,
        )
        self.assertFalse(capacity["available"])
        self.assertEqual(capacity["unavailable_reason"], "workspace_attribution")
        self.assertEqual(public_capacity_admission_reasons(
            capacity=capacity, requested_bytes=1,
        ), ["capacity_unavailable"])

    def test_exact_fit_is_allowed_but_excess_is_not(self):
        for requested, reasons in ((80, []), (81, ["capacity_exceeded"])):
            capacity = self.project([(100, 20)], requested=requested)
            self.assertEqual(capacity["after_create_bytes"], 0)
            self.assertEqual(public_capacity_admission_reasons(
                capacity=capacity, requested_bytes=requested,
            ), reasons)


class UserPublicGatewayUsageTests(TestCase):
    """The same occupancy meter works without Membership/Quota plugins."""

    def setUp(self):
        self.org = Organization.objects.create(key="capacity-meter", name="Capacity")
        self.user = get_user_model().objects.create_user(username="capacity-user")
        self.other = get_user_model().objects.create_user(username="capacity-other")
        node = Node.objects.create(
            organization=None, scope="platform", name="Public", role="gateway",
        )
        self.link = LensGatewayLink.objects.create(
            organization=None, gateway=node, scope="platform", origin="platform",
        )

    def workspace(self, *, user=None, amount=20, organization=None):
        organization = organization or self.org
        source = LensKnowledgeSource.objects.create(
            organization=organization, name=str(uuid4()), gateway=self.link.gateway,
            gateway_link=self.link, source_path="/data", created_by=user or self.user,
        )
        binding = LensWorkspaceBinding.objects.create(
            organization=organization, knowledge_source=source, gateway_link=self.link,
            execution_node_id=self.link.gateway_id, workspace_kind="managed_restore",
            workspace_root="/data", relative_path=str(uuid4()), state="ready",
            capacity_accounted_bytes=amount, capacity_accounting_status="exact",
        )
        session = LensSessionLink.objects.create(
            organization=organization, hfl_user=user or self.user, gateway_link=self.link,
            knowledge_source=source, lifecycle_status="ready", capacity_reservation_status="released",
        )
        return source, binding, session

    def usage(self):
        return user_public_gateway_usage(organization_id=self.org.pk, user_id=self.user.pk)

    def test_actor_and_organization_isolation_without_an_acl_dependency(self):
        self.workspace()
        self.workspace(user=self.other, amount=40)
        other_org = Organization.objects.create(key="capacity-foreign", name="Other")
        self.workspace(organization=other_org, amount=100)
        self.assertEqual(self.usage()["used"], 20)
        self.assertEqual(user_public_gateway_usage(
            organization_id=self.org.pk, user_id=self.other.pk,
        )["used"], 40)

    def test_same_actor_chats_deduplicate_but_mixed_ownership_is_unknown(self):
        source, _, _ = self.workspace()
        session = LensSessionLink.objects.create(
            organization=self.org, hfl_user=self.user, gateway_link=self.link,
            knowledge_source=source, lifecycle_status="ready",
        )
        self.assertEqual(self.usage()["used"], 20)
        session.hfl_user = self.other
        session.save(update_fields=["hfl_user"])
        self.assertIsNone(self.usage()["used"])
        self.assertEqual(self.usage()["status"], "unknown")

    def test_reservation_and_deleting_workspace_are_not_double_counted(self):
        _, _, session = self.workspace()
        session.lifecycle_status = "deleting"
        session.capacity_reservation_status = "reserved"
        session.capacity_reserved_bytes = 20
        session.save(update_fields=[
            "lifecycle_status", "capacity_reservation_status", "capacity_reserved_bytes",
        ])
        self.assertEqual(self.usage()["used"], 20)

    def test_partial_measurement_is_not_an_exact_zero(self):
        _, binding, _ = self.workspace()
        binding.capacity_accounting_status = "unknown"
        binding.save(update_fields=["capacity_accounting_status"])
        measurement = self.usage()
        self.assertIsNone(measurement["used"])
        self.assertEqual(measurement["known_used"], 20)
        self.assertEqual(measurement["status"], "partial")
