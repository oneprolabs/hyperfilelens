"""Repository CLI contracts; no connection or real credentials are accessed."""
import importlib.util
import io
import json
import os
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location("repository_hflctl", str(Path(__file__).resolve().parents[1] /
                         "package/skills/hfl-backup-ops/scripts/hflctl.py"))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)
DRAFT = "11000000-0000-4000-8000-000000000001"


class RepositoryOnboardingCliTests(unittest.TestCase):
    def client(self):
        client = hflctl.Client("https://fixture.example.test")
        client.request = Mock(return_value={"state": "repository_created", "repository_id": 8})
        return client

    def test_type_specific_nonsecret_selections_and_revise(self):
        for fields, expected in ((["--repo-type", "s3", "--s3-platform", "custom", "--s3-bucket", "bucket",
                                   "--s3-bucket-mode", "existing", "--s3-endpoint", "s3.example.test:9000", "--use-tls", "no"],
                                  {"repo_type": "s3", "s3_platform": "custom", "s3_bucket": "bucket", "s3_bucket_mode": "existing",
                                   "s3_endpoint": "s3.example.test:9000", "use_tls": False}),
                                 (["--repo-type", "nas", "--nas-protocol", "nfs", "--nas-server", "nas.example.test", "--nas-path", "/backup", "--proxy-id", "5"],
                                  {"repo_type": "nas", "nas_protocol": "nfs", "nas_server": "nas.example.test", "nas_path": "/backup", "proxy_id": 5}),
                                 (["--repo-type", "proxy_fs", "--repository-path", "/srv/backup", "--proxy-id", "5"],
                                  {"repo_type": "proxy_fs", "repository_path": "/srv/backup", "proxy_id": 5})):
            with self.subTest(kind=expected["repo_type"]):
                args = hflctl.arguments(["wizard", "create", "repository", "--request-id", DRAFT, "--repository-name", "Destination"] + fields)
                self.assertEqual(hflctl.wizard_selection(args), {"repository_name": "Destination", **expected})
                client = self.client()
                client.wizard("fixture-key", args)
                self.assertEqual(client.request.call_args[1]["payload"]["kind"], "repository")
                self.assertEqual(client.request.call_args[1]["payload"]["selection"], {"repository_name": "Destination", **expected})
                revised = hflctl.arguments(["wizard", "revise", DRAFT, "--version", "1", "--repository-name", "Destination"] + fields)
                self.assertEqual(hflctl.wizard_selection(revised), {"repository_name": "Destination", **expected})

    def test_s3_defaults_are_not_sent_in_the_create_or_revise_request(self):
        fields = ["--repo-type", "s3", "--s3-platform", "custom", "--s3-bucket-mode", "existing",
                  "--s3-bucket", "bucket", "--repository-name", "Destination"]
        create = hflctl.arguments(["wizard", "create", "repository", "--request-id", DRAFT] + fields)
        revise = hflctl.arguments(["wizard", "revise", DRAFT, "--version", "1"] + fields)
        for command in (create, revise):
            client = self.client()
            client.wizard("fixture-key", command)
            selection = client.request.call_args[1]["payload"]["selection"]
            self.assertNotIn("s3_prefix", selection)
            self.assertNotIn("s3_url_style", selection)
        minimal = hflctl.arguments(["wizard", "create", "repository", "--request-id", DRAFT,
                                   "--repo-type", "s3", "--s3-platform", "huaweicloud", "--s3-region", "cn-north-9"])
        client = self.client()
        client.wizard("fixture-key", minimal)
        self.assertEqual(client.request.call_args[1]["payload"]["selection"],
                         {"repo_type": "s3", "s3_platform": "huaweicloud", "s3_region": "cn-north-9"})

    def test_repository_options_is_one_read(self):
        client = self.client()
        client.wizard("fixture-key", hflctl.arguments(["wizard", "repository-options"]))
        client.request.assert_called_once_with("wizard/repository-options/", "fixture-key")

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_private_s3_and_smb_credentials_only_transmitted_on_confirmed_submit(self):
        for values in ({"access_key_id": "fixture-access", "secret_access_key": "fixture-secret", "session_token": "fixture-session"},
                       {"smb_username": "fixture-user", "smb_password": "fixture-password", "smb_domain": "fixture-domain"}):
            with tempfile.TemporaryDirectory() as root:
                path = Path(root).resolve() / "credentials.json"
                path.write_text(json.dumps(values))
                path.chmod(0o600)
                args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_repository",
                                        "--repository-credentials-file", str(path)])
                client = self.client()
                result = client.wizard("fixture-key", args, stdin=io.StringIO("private-checklist-token\n"))
                self.assertEqual(client.request.call_args[1]["payload"]["repository_credentials"], values)
                self.assertEqual(client.request.call_args[1]["payload"]["confirmed"], "create_repository")
                self.assertEqual(client.request.call_args[1]["timeout"], 120)
                self.assertNotIn("fixture-secret", str(result))
                self.assertNotIn("fixture-password", str(result))

    def test_repository_credentials_file_cannot_be_used_for_other_operations(self):
        args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_source_nas",
                                "--repository-credentials-file", "/must/not/be/read.json"])
        client = self.client()
        with patch.object(hflctl, "read_private_repository_credentials") as reader:
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", args, stdin=io.StringIO("private-token"))
            reader.assert_not_called()
        client.request.assert_not_called()

    def test_missing_token_or_interactive_stdin_never_reads_credentials_or_sends_request(self):
        client = self.client()
        args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_repository",
                                "--repository-credentials-file", "/must/not/be/read.json"])
        with patch.object(hflctl, "read_private_repository_credentials") as reader:
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", args, stdin=io.StringIO(""))
            stream = Mock()
            stream.isatty.return_value = True
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", args, stdin=stream)
            reader.assert_not_called()
        client.request.assert_not_called()

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_private_input_permissions_symlinks_hardlinks_fifo_size_and_fields(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root).resolve()
            path = base / "credentials.json"
            path.write_text('{"access_key_id":"fixture","secret_access_key":"fixture-secret"}')
            path.chmod(0o644)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_repository_credentials(str(path))
            path.chmod(0o600)
            link = base / "link.json"
            link.symlink_to(path)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_repository_credentials(str(link))
            hard = base / "hard.json"
            os.link(path, hard)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_repository_credentials(str(path))
            hard.unlink()
            fifo = base / "fifo.json"
            os.mkfifo(fifo, mode=0o600)
            with self.assertRaises(hflctl.Failure):
                hflctl.read_private_repository_credentials(str(fifo))
            for raw in ("x" * 8193, "not json", '[]', '{}', '{"password":"never-echo"}',
                        '{"secret_access_key":3}', json.dumps({"access_key_id": "a" * 257})):
                path.write_text(raw)
                with self.assertRaises(hflctl.Failure) as caught:
                    hflctl.read_private_repository_credentials(str(path))
                self.assertNotIn("never-echo", str(caught.exception))

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_template_is_local_empty_private_unique_and_never_reads_a_connection(self):
        for kind, fields in (("s3", {"access_key_id", "secret_access_key", "session_token"}),
                             ("smb", {"smb_username", "smb_password", "smb_domain"})):
            with tempfile.TemporaryDirectory() as root, patch.object(hflctl.Path, "home", return_value=Path(root).resolve()):
                store_factory, client_factory = Mock(side_effect=AssertionError("no connection")), Mock(side_effect=AssertionError("no network"))
                args = hflctl.arguments(["wizard", "repository-credentials-template", "--repo-type", kind, "--draft-id", DRAFT])
                result = hflctl.run(args, store_factory=store_factory, client_factory=client_factory)
                path = Path(result["path"])
                self.assertTrue(path.is_absolute())
                self.assertEqual(path.resolve(), path)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(json.loads(path.read_text()), dict.fromkeys(fields, ""))
                self.assertEqual(result["draft_id"], DRAFT)
                self.assertNotIn("secret_access_key", result.get("values", {}))
                another = hflctl.run(args, store_factory=store_factory, client_factory=client_factory)
                self.assertNotEqual(another["path"], result["path"])
                self.assertTrue(path.exists())
                store_factory.assert_not_called()
                client_factory.assert_not_called()

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_blank_template_or_mixed_credentials_cannot_be_submitted(self):
        with tempfile.TemporaryDirectory() as root, patch.object(hflctl.Path, "home", return_value=Path(root).resolve()):
            template = hflctl.create_repository_credentials_template("s3", draft_id=DRAFT)
            path = Path(template["path"])
            args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_repository",
                                    "--repository-credentials-file", str(path)])
            client = self.client()
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", args, stdin=io.StringIO("token"))
            client.request.assert_not_called()
            self.assertTrue(path.exists())
            for values in ({"access_key_id": "only-one"}, {"smb_username": "only-one"},
                           {"access_key_id": "fixture", "secret_access_key": "fixture-secret", "smb_username": "user"}):
                path.write_text(json.dumps(values))
                with self.assertRaises(hflctl.Failure):
                    hflctl.read_private_repository_credentials(str(path))

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_generated_template_is_removed_only_after_accepted_submission(self):
        with tempfile.TemporaryDirectory() as root, patch.object(hflctl.Path, "home", return_value=Path(root).resolve()):
            template = hflctl.create_repository_credentials_template("s3", draft_id=DRAFT)
            path = Path(template["path"])
            path.write_text(json.dumps({"access_key_id": "fixture-access", "secret_access_key": "fixture-secret", "session_token": ""}))
            args = hflctl.arguments(["wizard", "submit", DRAFT, "--version", "1", "--confirmed", "create_repository",
                                    "--repository-credentials-file", str(path)])
            client = self.client()
            client.request.side_effect = hflctl.Failure("submit timed out")
            with self.assertRaises(hflctl.Failure):
                client.wizard("fixture-key", args, stdin=io.StringIO("token"))
            self.assertTrue(path.exists())
            client.request.side_effect = None
            client.wizard("fixture-key", args, stdin=io.StringIO("token"))
            self.assertFalse(path.exists())
            self.assertNotIn("session_token", client.request.call_args[1]["payload"]["repository_credentials"])
            # An existing user-supplied private file must never be auto-removed.
            other = path.parent / "my-credentials.json"
            other.write_text("private user data")
            other.chmod(0o600)
            hflctl.remove_generated_repository_credentials(str(other))
            self.assertTrue(other.exists())

    @unittest.skipIf(os.name == "nt", "Private repository credential files require POSIX permissions")
    def test_template_rejects_unsafe_configuration_directory(self):
        with tempfile.TemporaryDirectory() as root, patch.object(hflctl.Path, "home", return_value=Path(root).resolve()):
            config = Path(root).resolve() / ".config"
            config.mkdir(mode=0o700)
            directory = config / "hyperfilelens"
            directory.mkdir(mode=0o777)
            directory.chmod(0o777)
            with self.assertRaises(hflctl.Failure):
                hflctl.create_repository_credentials_template("s3")
            self.assertEqual(list(directory.iterdir()), [])
            directory.rmdir()
            directory.symlink_to(config, target_is_directory=True)
            with self.assertRaises(hflctl.Failure):
                hflctl.create_repository_credentials_template("s3")

    def test_native_windows_private_input_is_explicitly_unavailable(self):
        with patch.object(hflctl.os, "name", "nt"):
            with self.assertRaisesRegex(hflctl.Failure, "HFL console"):
                hflctl.read_private_repository_credentials("C:\\private.json")
            with self.assertRaisesRegex(hflctl.Failure, "HFL console"):
                hflctl.create_repository_credentials_template("s3")

    def test_skill_menu_and_safety_contracts(self):
        skill = (Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/SKILL.md").read_text()
        self.assertIn("3.2 Manage backup repositories; 3.3 Manage proxy hosts; 3.4 Manage backup policies; 3.5 Manage file filters", skill)
        self.assertIn("A0 goes directly to the Add backup target repository workflow", skill)
        self.assertIn("manage_backup_repositories.actions.add.availability", skill)
        self.assertNotIn("Repository enrollment remains unavailable", skill)
        for contract in ("wizard repository-options", "wizard create repository", "--confirmed create_repository",
                         "--repository-credentials-file", "repository-credentials-template",
                         "not the computer running hflctl", "No third menu level", "asynchronous", "3.4/3.5"):
            self.assertIn(contract, skill)
