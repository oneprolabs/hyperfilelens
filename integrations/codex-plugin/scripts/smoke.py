#!/usr/bin/env python3
"""Run the CLI from the actual source archive, outside the checkout."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


SKILL = "skills/hfl-backup-ops/"
LOGO = "assets/hyperfilelens-mark-512.png"
FILES = {"plugin.json", LOGO, SKILL + "SKILL.md", SKILL + "USAGE.md", SKILL + "scripts/hflctl", SKILL + "scripts/hflctl.py"}


def run_check(cli, argument, directory, *arguments):
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(cli), argument] + list(arguments),
        cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    if result.returncode:
        print("hflctl {} failed (exit {})".format(argument, result.returncode), file=sys.stderr)
        if result.stdout:
            print(result.stdout.decode("utf-8", errors="replace").rstrip(), file=sys.stderr)
        raise SystemExit(result.returncode)
    return result.stdout


def smoke(archive, marketplace=False, expected_source=None):
    prefix = "plugins/hyperfilelens/" if marketplace else ""
    names = {prefix + name for name in FILES}
    if marketplace:
        names.add(".agents/plugins/marketplace.json")
    with tempfile.TemporaryDirectory() as directory, tarfile.open(archive, "r:gz") as bundle:
        root = Path(directory)
        seen = set()
        for item in bundle:
            if item.name not in names or item.name in seen or not item.isfile() or not 0 < item.size <= 262144:
                raise ValueError("Unexpected, unsafe or duplicate source package entry")
            if marketplace and item.mode != (0o755 if item.name == prefix + SKILL + "scripts/hflctl" else 0o644):
                raise ValueError("Unexpected source package file mode")
            seen.add(item.name)
            path = root / item.name
            data = bundle.extractfile(item).read()
            if expected_source is not None and item.name != ".agents/plugins/marketplace.json":
                if (expected_source / item.name[len(prefix):]).read_bytes() != data:
                    raise ValueError("Package does not match the release source")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if seen != names:
            raise ValueError("Incomplete source package")
        plugin = json.loads((root / prefix / "plugin.json").read_bytes())
        extensions = plugin.get("extensions", {})
        if extensions:
            try:
                logo = extensions["com.openai"]["interface"]["logo"]
            except (KeyError, TypeError):
                raise ValueError("Invalid OpenAI plugin metadata") from None
            if logo != "./" + LOGO or not (root / prefix / LOGO).is_file():
                raise ValueError("OpenAI plugin logo is missing from the source package")
        root /= prefix
        cli = root / SKILL / "scripts/hflctl.py"
        run_check(cli, "--help", directory)
        result = run_check(cli, "self-test", directory)
        if json.loads(result.decode("utf-8")) != {"format": "skill-cli-v1", "python": list(sys.version_info[:3])}:
            raise ValueError("Unexpected packaged CLI runtime")
        route = json.loads(run_check(cli, "wizard", directory, "host-route", "--platform", "windows", "--target", "remote"))
        if (route.get("selection") != {"platform": "windows", "deployment_method": "manual"}
                or route.get("next_step") != "issue_windows_manual_command"
                or route.get("requires_checklist_confirmation") is not False or route.get("starts_installation") is not False):
            raise ValueError("Unexpected packaged source-host onboarding route")
        for intent, step in (("new", "prepare_new_source"), ("existing", "select_existing_source")):
            route = json.loads(run_check(cli, "wizard", directory, "host-route", "--beginner-remote", intent,
                                         "--platform", "linux"))
            if (route.get("next_step") != step or route.get("target") != "remote"
                    or route.get("platform") != "linux" or route.get("starts_installation") is not False):
                raise ValueError("Unexpected packaged beginner remote-host route")
        run_check(cli, "wizard", directory, "windows-install-command", "--help")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--marketplace", action="store_true")
    args = parser.parse_args()
    smoke(args.archive, marketplace=args.marketplace)
