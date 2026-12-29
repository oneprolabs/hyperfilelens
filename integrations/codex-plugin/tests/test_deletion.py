"""The deletion client prepares and reconciles reviewed drafts, never raw deletes."""

import io
from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch

from test_hflctl import hflctl as cli, ID as UUID


class DeletionCliTests(unittest.TestCase):
    def setUp(self):
        self.client = cli.Client("https://hfl.example.test")
        self.client.request = Mock()

    def test_candidate_read_and_typed_draft(self):
        self.client.wizard("fixture", cli.arguments(["wizard", "deletion-candidates", "delete_backup_policy", "--name", "Nightly"]))
        self.client.request.assert_called_once_with("wizard/deletion-candidates/", "fixture", {
            "operation": "delete_backup_policy", "offset": 0, "name": "Nightly",
        })
        self.client.request.reset_mock()
        self.client.wizard("fixture", cli.arguments([
            "wizard", "create", "deletion", "--request-id", UUID, "--deletion-operation", "delete_backup_policy",
            "--target-id", "7", "--target-id", "8",
        ]))
        self.client.request.assert_called_once_with("wizard/drafts/", "fixture", payload={
            "request_id": UUID, "kind": "deletion", "selection": {
                "deletion_operation": "delete_backup_policy", "target_ids": ["7", "8"], "force": False,
            },
        })

    def test_submit_is_not_repeated_after_unknown_response(self):
        args = cli.arguments(["wizard", "submit", UUID, "--version", "1", "--confirmed", "execute_deletion"])
        result = {"draft_id": UUID, "state": "submitted"}
        self.client.request.side_effect = [cli.UnconfirmedResponse("fixture timeout"), {"execution": result}]
        self.assertEqual(self.client.wizard("fixture", args, stdin=io.StringIO("review-token")), result)
        self.assertEqual(self.client.request.call_count, 2)
        self.assertEqual(self.client.request.call_args_list[0][0][0], f"wizard/drafts/{UUID}/submit/")
        self.assertEqual(self.client.request.call_args_list[1][0][0], f"wizard/drafts/{UUID}/")

    def test_requires_private_token_and_exact_id(self):
        args = cli.arguments(["wizard", "submit", UUID, "--version", "1", "--confirmed", "execute_deletion"])
        with self.assertRaises(cli.Failure):
            self.client.wizard("fixture", args, stdin=io.StringIO(""))
        args = cli.arguments(["wizard", "create", "deletion", "--request-id", UUID, "--deletion-operation",
                              "delete_repository", "--target-id", "*"])
        with self.assertRaises(cli.Failure):
            self.client.wizard("fixture", args)
        self.client.request.assert_not_called()

    def test_saas_blocked_checklist_removes_cached_confirmation(self):
        store = MagicMock()
        connection = {"access": "fixture", "checklists": {UUID: {"expires_at": 9999999999, "token": "old"}}}
        checklist = {"checklist": {"draft_id": UUID, "operation": "execute_deletion", "version": 1,
                                   "display": {"can_submit": False}}}
        self.client.request.return_value = checklist
        with patch.object(cli, "saas_access_locked", return_value=connection):
            result = cli.saas_wizard(store, self.client, cli.arguments(["wizard", "checklist", UUID]))
        self.assertEqual(result, checklist)
        self.assertEqual(connection["checklists"], {})
        store.save.assert_called_once_with(connection)

    def test_skill_routes_removal_without_reintroducing_generic_menu(self):
        skill = (Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        self.assertIn("1.5 Deregister a backup source", skill)
        self.assertIn("3.1 Manage backup sources", skill)
        self.assertIn("3.3 Manage proxy hosts", skill)
        self.assertIn("`remove_proxy`", skill)
        self.assertIn("Never interpret a legacy `find_repository` entry as proxy management", skill)
        self.assertIn("Ask for **one explicit confirmation after this review**", skill)
        self.assertNotIn("3.6", skill)
