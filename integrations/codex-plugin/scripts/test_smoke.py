"""Regression coverage for quiet package checks and actionable failures."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from smoke import run_check


class SmokeOutputTests(unittest.TestCase):
    def test_success_does_not_print_cli_help(self):
        with tempfile.TemporaryDirectory() as directory:
            cli = Path(directory) / "fixture.py"
            cli.write_text('print("usage: fixture")\n', encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = run_check(cli, "--help", directory)
        self.assertEqual(result, b"usage: fixture\n")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_failure_preserves_exit_status_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            cli = Path(directory) / "fixture.py"
            cli.write_text('import sys\nprint("fixture diagnostic", file=sys.stderr)\nsys.exit(7)\n', encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                run_check(cli, "self-test", directory)
        self.assertEqual(error.exception.code, 7)
        self.assertIn("hflctl self-test failed (exit 7)", stderr.getvalue())
        self.assertIn("fixture diagnostic", stderr.getvalue())
