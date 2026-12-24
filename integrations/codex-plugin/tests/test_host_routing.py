"""Read-only deployment defaults; no hosts, profiles or enrollment are touched."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "package/skills/hfl-backup-ops/scripts/hflctl.py"
SPEC = importlib.util.spec_from_file_location("route_hflctl", str(MODULE))
hflctl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hflctl)


class HostRoutingTests(unittest.TestCase):
    def route(self, *arguments, runtime="darwin", environment=None, release="test-native"):
        # Even an existing connected profile must remain unread by this command.
        store = Mock(side_effect=AssertionError("Routing must not open a credential store"))
        client = Mock(side_effect=AssertionError("Routing must not contact HFL"))
        with patch.object(hflctl.sys, "platform", runtime), \
                patch.dict(hflctl.os.environ, environment or {}, clear=True), \
                patch.object(hflctl.host_platform, "release", return_value=release), \
                patch.object(hflctl.subprocess, "run") as process:
            result = hflctl.run(hflctl.arguments(["wizard", "host-route"] + list(arguments)),
                                 store_factory=store, client_factory=client)
        process.assert_not_called()
        store.assert_not_called()
        client.assert_not_called()
        self.assertIs(result["starts_installation"], False)
        self.assertIs(result["starts_backup"], False)
        return result

    def test_beginner_remote_new_prepares_source_without_inventory_or_target_question(self):
        for runtime, platform in (("darwin", "linux"), ("linux", "linux"), ("win32", "windows"), ("darwin", "macos")):
            with self.subTest(runtime=runtime, platform=platform):
                result = self.route("--beginner-remote", "new", "--platform", platform, runtime=runtime)
                self.assertEqual((result["state"], result["target"], result["platform"]), ("routed", "remote", platform))
                self.assertEqual(result["next_step"], "prepare_new_source")
                self.assertNotIn("selection", result)

    def test_beginner_bare_option_two_only_needs_platform(self):
        result = self.route("--beginner-remote", "new")
        self.assertEqual(result["state"], "needs_platform")
        self.assertEqual(result["required_fields"], ["platform"])
        self.assertNotIn("next_step", result)

    def test_beginner_existing_source_can_filter_by_os_without_enrollment(self):
        for platform in (None, "linux"):
            with self.subTest(platform=platform):
                arguments = ["--platform", platform] if platform else []
                result = self.route("--beginner-remote", "existing", *arguments)
                self.assertEqual(result["state"], "routed")
                self.assertEqual(result["next_step"], "select_existing_source")
                self.assertEqual(result["platform"], platform)
                self.assertNotIn("selection", result)

    def test_current_machine_detects_os_without_a_method_question(self):
        for runtime, platform in (("darwin", "macos"), ("linux", "linux"), ("win32", "windows")):
            with self.subTest(platform=platform):
                result = self.route("--target", "local", runtime=runtime)
                self.assertEqual(result["selection"], {"platform": platform, "deployment_method": "local"})
                self.assertEqual(result["next_step"], "review_checklist")
                self.assertTrue(result["requires_checklist_confirmation"])
                self.assertEqual(result["connection_fields"], [])

    def test_different_os_defaults_to_remote_without_location_or_method_questions(self):
        cases = (("darwin", "windows", "manual"), ("linux", "macos", "manual"),
                 ("win32", "macos", "manual"), ("darwin", "linux", "ssh"))
        for runtime, platform, method in cases:
            with self.subTest(runtime=runtime, platform=platform):
                result = self.route("--platform", platform, runtime=runtime)
                self.assertEqual(result["state"], "routed")
                self.assertEqual(result["target"], "remote")
                self.assertEqual(result["selection"], {"platform": platform, "deployment_method": method})

    def test_remote_macos_and_windows_need_no_ip_login_or_label(self):
        for platform in ("macos", "windows"):
            with self.subTest(platform=platform):
                result = self.route("--target", "remote", "--platform", platform)
                self.assertEqual(result["selection"], {"platform": platform, "deployment_method": "manual"})
                self.assertEqual(result["connection_fields"], [])
                self.assertEqual(result["next_step"], "issue_windows_manual_command" if platform == "windows" else "review_checklist")
                self.assertIs(result["requires_checklist_confirmation"], platform != "windows")
                for field in ("host_name", "remote_host", "remote_user", "source_path"):
                    self.assertNotIn(field, result["selection"])

    def test_remote_linux_requires_connection_details_and_confirmation_not_a_probe(self):
        result = self.route("--target", "remote", "--platform", "linux")
        self.assertEqual(result["selection"]["deployment_method"], "ssh")
        self.assertEqual(result["next_step"], "collect_missing_connection_details_then_checklist")
        self.assertTrue(result["requires_checklist_confirmation"])
        self.assertEqual(result["connection_fields"], ["remote_host", "remote_user", "remote_port"])
        self.assertEqual(result["default_remote_port"], 22)
        self.assertEqual(result["remote_authentication"], "existing_keys_only")
        self.assertEqual(result["host_key_verification"], "strict")

    def test_same_os_requires_target_clarification_without_defaulting_local(self):
        for runtime, platform in (("darwin", "macos"), ("linux", "linux"), ("win32", "windows")):
            with self.subTest(platform=platform):
                result = self.route("--platform", platform, runtime=runtime)
                self.assertEqual(result["state"], "needs_target")
                self.assertEqual(result["required_fields"], ["target"])
                self.assertNotIn("selection", result)
                self.assertNotIn("next_step", result)

    def test_explicit_manual_choice_is_honored_even_on_the_current_os(self):
        for runtime, platform in (("darwin", "macos"), ("linux", "linux"), ("win32", "windows")):
            for location in ([], ["--target", "local"], ["--target", "remote"]):
                with self.subTest(platform=platform, location=location):
                    result = self.route("--platform", platform, "--manual", *location, runtime=runtime)
                    self.assertEqual(result["selection"], {"platform": platform, "deployment_method": "manual"})
                    self.assertEqual(result["connection_fields"], [])

    def test_explicit_manual_windows_from_mac_uses_direct_route(self):
        result = self.route("--platform", "windows", "--manual")
        self.assertEqual(result["target"], "remote")
        self.assertEqual(result["next_step"], "issue_windows_manual_command")

    def test_explicit_local_os_conflict_is_never_retargeted(self):
        result = self.route("--target", "local", "--platform", "windows", runtime="darwin")
        self.assertEqual(result["state"], "target_platform_mismatch")
        self.assertNotIn("selection", result)

    def test_unknown_os_is_collected_without_guessing_or_creating_a_draft(self):
        for arguments in ([], ["--target", "remote"], ["--manual"]):
            with self.subTest(arguments=arguments):
                result = self.route(*arguments)
                self.assertEqual(result["state"], "needs_platform")
                self.assertNotIn("selection", result)

    def test_remote_shell_and_wsl_cannot_be_selected_as_native_local(self):
        for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "WSL_INTEROP", "WSL_DISTRO_NAME"):
            with self.subTest(name=name):
                result = self.route("--target", "local", environment={name: "private-session-fixture"})
                self.assertEqual(result["state"], "unavailable")
                self.assertFalse(result["local_execution_supported"])
                self.assertNotIn("selection", result)
                self.assertNotIn("private-session-fixture", json.dumps(result))
        result = self.route("--target", "local", runtime="linux", release="5.15-microsoft-standard-WSL2")
        self.assertEqual(result["reason"], "unsupported_local_environment")

    def test_unsupported_runtime_cannot_be_assumed_to_be_the_target(self):
        result = self.route("--target", "local", runtime="unsupported")
        self.assertEqual(result["state"], "unavailable")
        result = self.route("--platform", "windows", runtime="unsupported")
        self.assertEqual(result["state"], "needs_target")
        result = self.route("--target", "remote", "--platform", "windows", runtime="unsupported")
        self.assertEqual(result["selection"]["deployment_method"], "manual")


if __name__ == "__main__":
    unittest.main()
