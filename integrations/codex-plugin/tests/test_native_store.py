"""Verify private connection-file storage and connection validation."""

import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_hflctl import hflctl, CODE, KEY, ID, ORIGIN


class StoreTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / ".config" / "hyperfilelens" / ".env"
        self.store = hflctl.EnvStore(self.path)
        self.profile = {"origin": ORIGIN, "key": KEY, "standalone": False}

    def test_default_location_is_independent_of_codex_home(self):
        with patch.dict(os.environ, {"CODEX_HOME": "/another/profile"}):
            self.assertEqual(hflctl.system_store().path, Path.home() / ".config" / "hyperfilelens" / ".env")

    def test_round_trip_and_readiness_check_preserve_active_connection(self):
        self.store.check()
        self.assertFalse(self.path.exists())
        self.store.save(self.profile)
        before = self.path.read_bytes()
        self.store.check()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.load(), self.profile)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        if sys.platform == "win32":
            self.assertIn(b"HFL_API_KEY_DPAPI=", before)
            self.assertNotIn(KEY.encode(), before)
        else:
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
            self.assertIn(b"HFL_API_KEY=" + KEY.encode(), before)

    def test_enrollment_saves_runtime_credential_not_one_time_code(self):
        client = Mock(origin=ORIGIN)
        client.redeem.return_value = KEY
        client.context.return_value = {"key_id": ID}
        args = hflctl.arguments(["connect", "--url", ORIGIN, "--enrollment-stdin", "--key-id", ID])
        result = hflctl.run(args, lambda: self.store, lambda *_: client, stdin=io.StringIO(CODE + "\n"))
        self.assertEqual(result, {"key_id": ID})
        self.assertNotIn(CODE.encode(), self.path.read_bytes())
        self.assertEqual(self.store.load(), self.profile)
        client.context.assert_called_once_with(KEY)

    def test_reconnect_replaces_old_credential_only_after_redeem_and_verification(self):
        self.store.save(self.profile)
        before = self.path.read_bytes()
        args = hflctl.arguments(["connect", "--url", ORIGIN, "--enrollment-stdin", "--key-id", ID])
        client = Mock(origin=ORIGIN)
        new_key = "hfl_api_" + "d" * 64
        client.redeem.side_effect = hflctl.Failure("Enrollment rejected")
        with self.assertRaisesRegex(hflctl.Failure, "Enrollment rejected"):
            hflctl.run(args, lambda: self.store, lambda *_: client, stdin=io.StringIO(CODE + "\n"))
        self.assertTrue(self.path.read_bytes() == before)
        client.redeem.assert_called_once_with(ID, CODE)
        client.context.assert_not_called()

        client.reset_mock()
        client.redeem.side_effect = None
        client.redeem.return_value = new_key
        client.context.side_effect = hflctl.Failure("New connection rejected")
        with self.assertRaisesRegex(hflctl.Failure, "New connection rejected"):
            hflctl.run(args, lambda: self.store, lambda *_: client, stdin=io.StringIO(CODE + "\n"))
        self.assertTrue(self.path.read_bytes() == before)

        client.redeem.assert_called_once_with(ID, CODE)
        client.context.assert_called_once_with(new_key)

        client.reset_mock()
        client.context.side_effect = None
        client.context.return_value = {"key_id": ID}
        hflctl.run(args, lambda: self.store, lambda *_: client, stdin=io.StringIO(CODE + "\n"))
        client.redeem.assert_called_once_with(ID, CODE)
        client.context.assert_called_once_with(new_key)
        self.assertTrue(self.store.load() == dict(self.profile, key=new_key))
        self.assertNotIn(CODE.encode(), self.path.read_bytes())

    def test_compatibility_mode_round_trip_is_origin_bound_and_used_for_later_calls(self):
        profile = dict(self.profile, origin="https://192.0.2.10:11443", allow_unverified_tls=True)
        self.store.save(profile)
        self.assertEqual(self.store.load(), profile)
        client = Mock()
        factory = Mock(return_value=client)
        args = hflctl.arguments(["context", "--json"])
        hflctl.run(args, lambda: self.store, factory)
        factory.assert_called_once_with(profile["origin"], False, allow_unverified_tls=True)
        client.context.assert_called_once_with(KEY)

    def test_failed_replacement_preserves_existing_connection(self):
        self.store.save(self.profile)
        with patch.object(hflctl.os, "replace", side_effect=OSError):
            with self.assertRaises(hflctl.Failure):
                self.store.save(dict(self.profile, key="hfl_api_" + "c" * 64))
        self.assertEqual(self.store.load(), self.profile)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_address_change_does_not_reuse_saved_credential(self):
        self.store.save(self.profile)
        payload = self.path.read_text("ascii").replace("HFL_URL=https://hfl.example.test", "HFL_URL=https://another.example.test")
        self.path.write_text(payload, encoding="ascii")
        with self.assertRaisesRegex(hflctl.Failure, "address does not match"):
            self.store.load()

    def test_rejects_non_connection_content_without_echoing_it(self):
        self.store.save(self.profile)
        for content in ("export HFL_API_KEY=" + KEY, "HFL_URL=$(echo secret)", "X=" + "a" * 8192):
            self.path.write_text(content, encoding="ascii")
            with self.assertRaises(hflctl.Failure) as error:
                self.store.load()
            self.assertNotIn(KEY, str(error.exception))
            self.assertNotIn(content, str(error.exception))

    @unittest.skipIf(sys.platform == "win32", "POSIX file permissions and symlinks")
    def test_refuses_read_and_overwrite_of_links_or_public_files(self):
        self.store.save(self.profile)
        self.path.chmod(0o644)
        for action in (self.store.load, lambda: self.store.save(self.profile)):
            with self.assertRaisesRegex(hflctl.Failure, "private permissions"):
                action()
        self.path.unlink()
        target = self.path.parent / "another-file"
        target.write_bytes(b"untouched")
        self.path.symlink_to(target)
        for action in (self.store.load, lambda: self.store.save(self.profile)):
            with self.assertRaisesRegex(hflctl.Failure, "not a link"):
                action()
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_credential_disposal_does_not_mask_wrong_key(self):
        client, store = Mock(), Mock()
        client.redeem.return_value = KEY
        client.context.return_value = {"key_id": "wrong"}
        args = hflctl.arguments(["connect", "--url", ORIGIN, "--enrollment-stdin", "--key-id", ID])
        with self.assertRaisesRegex(hflctl.Failure, "different API key"):
            hflctl.run(args, lambda: store, lambda *_: client, stdin=io.StringIO(CODE + "\n"))
        store.save.assert_not_called()
