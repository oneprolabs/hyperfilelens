"""The additive migration preserves only provable historical consumers."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class WorkspaceBillingMigrationTests(TransactionTestCase):
    def test_forward_migration_backfills_exclusive_owner_without_guessing_creator(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        old_targets = [
            target for target in latest if target[0] != "lens_bridge"
        ] + [("lens_bridge", "0052_usage_provider_error_state")]
        # Always restore the complete schema, even when an assertion fails.
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(old_targets)
        historical = executor.loader.project_state(old_targets).apps
        Binding = historical.get_model("lens_bridge", "LensWorkspaceBinding")
        Organization = historical.get_model("iam", "Organization")
        LensGatewayLink = historical.get_model("lens_bridge", "LensGatewayLink")
        LensKnowledgeSource = historical.get_model("lens_bridge", "LensKnowledgeSource")
        LensSessionLink = historical.get_model("lens_bridge", "LensSessionLink")
        Node = historical.get_model("node", "Node")

        org = Organization.objects.create(key="billing-migration", name="Migration")
        user = get_user_model().objects.create_user(username="billing-migration")
        other = get_user_model().objects.create_user(username="billing-migration-other")
        node = Node.objects.create(
            organization=None, scope="platform", name="Public", role="gateway",
            transport_namespace="system",
        )
        gateway = LensGatewayLink.objects.create(
            organization=None, gateway=node, scope="platform", origin="platform",
        )

        ids = []
        for index, consumers in enumerate(([user], [user, other], [])):
            source = LensKnowledgeSource.objects.create(
                organization=org, gateway=node, gateway_link=gateway,
                name=f"source-{index}", source_path="/data", created_by=other,
            )
            binding = Binding.objects.create(
                organization_id=org.pk, knowledge_source_id=source.pk,
                gateway_link_id=gateway.pk, execution_node_id=node.pk,
                workspace_kind="managed_restore", workspace_root="/data",
                relative_path=f"source-{index}", state="ready",
            )
            ids.append(binding.pk)
            for consumer in consumers:
                LensSessionLink.objects.create(
                    organization=org, hfl_user=consumer, knowledge_source=source,
                )
        MigrationExecutor(connection).migrate(latest)
        from apps.lens_bridge.models import LensWorkspaceBinding

        self.assertEqual(list(
            LensWorkspaceBinding.all_objects.filter(pk__in=ids)
            .order_by("pk").values_list("billing_user_id", flat=True)
        ), [user.pk, None, None])
