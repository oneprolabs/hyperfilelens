from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.notification.exceptions import ChannelConfigError, WebhookTestError
from apps.notification.services import personal_webhook as relay


class PersonalWebhookTests(SimpleTestCase):
    target = "http://192.168.1.20/notify"

    def test_private_literal_feature_is_opt_in(self):
        with patch.dict("os.environ", {"HFL_ENABLE_PERSONAL_WEBHOOK": "0"}):
            self.assertIsNone(relay.personal_webhook_target("webhook", {"url": self.target}))
        with patch.dict("os.environ", {"HFL_ENABLE_PERSONAL_WEBHOOK": "1"}):
            self.assertEqual(relay.personal_webhook_target("webhook", {"url": self.target}), self.target)
            self.assertIsNone(relay.personal_webhook_target("email", {"url": self.target}))
            for target in ("http://127.0.0.1/notify", "http://169.254.1.1/notify", "https://example.org/", "http://192.168.1.20/#fragment"):
                self.assertIsNone(relay.personal_webhook_target("webhook", {"url": target}))

    def test_draft_of_someone_elses_channel_is_rejected(self):
        request = SimpleNamespace(user=SimpleNamespace(pk=20))
        with (
            patch.dict("os.environ", {"HFL_ENABLE_PERSONAL_WEBHOOK": "1"}),
            patch.object(relay, "resolve_organization_policy", return_value=SimpleNamespace(kind="personal")),
            patch.object(relay, "personal_webhook_owner", return_value=21),
        ):
            with self.assertRaises(ChannelConfigError):
                relay.personal_webhook_for_request(request, 4, "webhook", {"url": self.target}, object())

    def test_agent_resolution_filters_other_owners_and_requires_live_session(self):
        agent = SimpleNamespace(pk=11, availability="online", metadata={"inventory_capabilities_session_id": "current"})
        other = SimpleNamespace(pk=12, availability="online", metadata=agent.metadata)
        with (
            patch.object(relay, "resolve_organization_policy", return_value=SimpleNamespace(kind="personal")),
            patch.object(relay, "get_user_model"),
            patch.object(relay.Membership.objects, "filter"),
            patch.object(relay.Node.objects, "filter") as nodes,
            patch.object(relay, "node_supports_capability", return_value=True),
            patch.object(relay, "get_resource_owner_id", side_effect=lambda **kwargs: kwargs["resource_id"] + 9),
            patch.object(relay, "get_agent_session", return_value="current") as session,
        ):
            nodes.return_value.order_by.return_value = [agent, other]
            self.assertIs(relay.resolve_personal_webhook_agent(4, 20), agent)
            self.assertEqual(nodes.call_args.kwargs["organization_id"], 4)
            session.return_value = "previous"
            with self.assertRaisesMessage(ChannelConfigError, "offline or not ready"):
                relay.resolve_personal_webhook_agent(4, 20)

    def test_send_passes_only_sealed_request_and_fails_without_fallback(self):
        with (
            patch.object(relay, "resolve_personal_webhook_agent", return_value=SimpleNamespace(pk=11)) as agent,
            patch.object(relay.transaction, "get_connection", return_value=SimpleNamespace(in_atomic_block=False)),
            patch.object(relay, "run_agent_task_sync", return_value=SimpleNamespace(ok=True)) as dispatch,
        ):
            relay.send_personal_webhook(organization_id=4, owner_id=20, config={}, target=self.target, payload={"type": "test"}, agent_id=11)
            agent.assert_called_once_with(4, 20, agent_id=11)
            self.assertEqual(dispatch.call_args.kwargs["kind"], relay.COMMAND)
            self.assertEqual(dispatch.call_args.kwargs["persisted_payload"], {})
            self.assertEqual(dispatch.call_args.kwargs["payload"]["url"], self.target)
            dispatch.return_value = Mock(ok=False, timed_out=True)
            with self.assertRaisesMessage(WebhookTestError, "did not confirm delivery"):
                relay.send_personal_webhook(organization_id=4, owner_id=20, config={}, target=self.target, payload={})
            self.assertEqual(dispatch.call_count, 2)
