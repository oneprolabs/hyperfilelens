"""Exercise the beginner directory handoff with scoped, mocked HFL reads."""
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, call

SKILL = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops"
SPEC = importlib.util.spec_from_file_location("directory_hflctl", str(SKILL / "scripts/hflctl.py"))
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
SOURCE_ID = 52
SOURCE_ROUTE = "wizard/configuration-sources/52/"
DIRECTORY_ROUTE = "wizard/path-inventory/"
KEY = "hfl_api_" + "a" * 64


def source(mode="create", availability="online", status="active", identifier=SOURCE_ID):
    return {"mode": mode, "source": {"id": identifier, "availability": availability, "status": status}}


def directory(path, selectable=True):
    return {"path": path, "path_type": "directory", "selectable": selectable, "protected": not selectable}


def page(requested, entries=(), **fields):
    result = {"source_id": SOURCE_ID, "requested_path": requested, "state": "listed", "entries": list(entries)}
    result.update(fields)
    return {"results": [result], "read_only": True, "starts_backup": False}


def directory_call(path):
    return call(DIRECTORY_ROUTE, KEY, payload={"queries": [
        {"source_id": SOURCE_ID, "path": path, "limit": 100, "cursor": ""},
    ]}, timeout=60)


class BeginnerDirectoriesTests(unittest.TestCase):
    def setUp(self):
        self.client = cli.Client("https://hfl.example.test")
        self.client.request = Mock()

    def open_configuration(self, *options):
        args = cli.arguments(["wizard", "configuration-source", str(SOURCE_ID), *options])
        return self.client.wizard(KEY, args)

    def test_browse_expands_posix_mount_root_to_show_actual_directories(self):
        directories = page("/", [directory("/home"), directory("/srv"), directory("/root")],
                           has_more=True, next_cursor="directory-page-fixture")
        self.client.request.side_effect = [source(), page("", [directory("/"), directory("/data")], cached=True),
                                           directories]
        result = self.open_configuration("--browse-directories")
        self.assertEqual(result["directory_inventory"], directories["results"][0])
        self.assertEqual(self.client.request.call_args_list, [call(SOURCE_ROUTE, KEY),
                                                             directory_call(""), directory_call("/")])

    def test_virtual_home_expands_once_but_windows_drives_are_not_scanned(self):
        home = "/Users/fixture"
        for initial, follow_up in (
            (page("", path=home, root=directory(home)), page(home, [directory(home + "/Documents")])),
            (page("", [directory("C:\\"), directory("D:\\")]), None),
        ):
            with self.subTest(initial=initial):
                self.client.request.reset_mock()
                replies = [source(), initial] + ([follow_up] if follow_up else [])
                self.client.request.side_effect = replies
                result = self.open_configuration("--browse-directories")
                self.assertEqual(result["directory_inventory"], replies[-1]["results"][0])
                expected_calls = [call(SOURCE_ROUTE, KEY), directory_call("")]
                if follow_up:
                    expected_calls.append(directory_call(home))
                self.assertEqual(self.client.request.call_args_list, expected_calls)

    def test_unselectable_roots_never_expand_or_appear_as_backup_choices(self):
        protected = page("", [directory("/", selectable=False), directory("/protected", selectable=False),
                              directory("/data")], has_more=True, next_cursor="fixture-cursor")
        self.client.request.side_effect = [source(), protected]
        inventory = self.open_configuration("--browse-directories")["directory_inventory"]
        self.assertEqual(inventory["entries"], [directory("/data")])
        self.assertTrue(inventory["has_more"])
        self.assertEqual(inventory["next_cursor"], "fixture-cursor")
        self.assertEqual(self.client.request.call_args_list, [call(SOURCE_ROUTE, KEY), directory_call("")])

    def test_existing_offline_and_inactive_sources_do_not_browse(self):
        for result in (source(mode="edit"), source(availability="offline"), source(status="upgrading")):
            with self.subTest(result=result):
                self.client.request.reset_mock()
                self.client.request.return_value = result
                self.assertEqual(self.open_configuration("--browse-directories"), result)
                self.client.request.assert_called_once_with(SOURCE_ROUTE, KEY)

    def test_explicit_path_can_skip_default_discovery_and_check_only_the_exact_path(self):
        path = "/root/backup_dir"
        self.client.request.side_effect = [source(), page(path, root=directory(path))]
        self.assertNotIn("directory_inventory", self.open_configuration())
        args = cli.arguments(["wizard", "paths", "--source-id", str(SOURCE_ID), "--path", path])
        self.assertEqual(self.client.wizard(KEY, args)["results"][0]["root"], directory(path))
        self.assertEqual(self.client.request.call_args_list, [call(SOURCE_ROUTE, KEY), directory_call(path)])

    def test_structured_unavailability_is_not_a_successful_empty_page(self):
        unavailable = {"source_id": SOURCE_ID, "requested_path": "", "state": "unavailable", "code": "AGENT_TIMEOUT"}
        self.client.request.side_effect = [source(), {"results": [unavailable]}]
        self.assertEqual(self.open_configuration("--browse-directories")["directory_inventory"], unavailable)
        self.assertEqual(self.client.request.call_args_list, [call(SOURCE_ROUTE, KEY), directory_call("")])

    def test_failed_configuration_read_and_mismatched_source_stop_before_browsing(self):
        for response in (cli.Failure("HTTP 403"), source(identifier=99)):
            with self.subTest(response=response):
                self.client.request.reset_mock()
                self.client.request.side_effect = [response]
                with self.assertRaises(cli.Failure):
                    self.open_configuration("--browse-directories")
                self.client.request.assert_called_once_with(SOURCE_ROUTE, KEY)

    def test_unexpected_inventory_context_cannot_trigger_a_follow_up_read(self):
        for fields in ({"source_id": 99}, {"requested_path": "/different"}):
            with self.subTest(fields=fields):
                self.client.request.reset_mock()
                self.client.request.side_effect = [source(), page("", [directory("/")], **fields)]
                with self.assertRaises(cli.Failure):
                    self.open_configuration("--browse-directories")
                self.assertEqual(self.client.request.call_args_list, [call(SOURCE_ROUTE, KEY), directory_call("")])

    def test_directory_post_can_read_a_page_larger_than_the_mutation_response_limit(self):
        client = cli.Client("https://hfl.example.test")
        client._connection = Mock()
        data = page("", [directory("/" + "nested/" * 12 + str(index)) for index in range(100)])
        wire_data = json.dumps({"code": 0, "data": data}).encode()
        self.assertGreater(len(wire_data), 8192)
        response = io.BytesIO(wire_data)
        response.status = 200
        client._connection.return_value.getresponse.return_value = response
        args = cli.arguments(["wizard", "paths", "--source-id", str(SOURCE_ID)])
        self.assertEqual(client.wizard(KEY, args), data)
        client._connection.return_value.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
