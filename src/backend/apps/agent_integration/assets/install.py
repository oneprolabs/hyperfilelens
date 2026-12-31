"""HFL-hosted Python bootstrap for native Codex sessions."""

import argparse
import getpass
import hashlib
import hmac
import http.client
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import shlex
import ssl
import subprocess
import sys
import tarfile
import tempfile
import warnings
from urllib.parse import urlsplit


BASE = "/api/v1/agent-integration/plugin-release/"
PLUGIN = "plugins/hyperfilelens/"
SKILL = "skills/hfl-backup-ops/"
CLI = SKILL + "scripts/hflctl.py"
FILES = {"plugin.json", SKILL + "SKILL.md", SKILL + "scripts/hflctl", CLI}
GUIDE = SKILL + "USAGE.md"
LOGO = "assets/hyperfilelens-mark-512.png"


def release_files(version):
    return FILES | {GUIDE} if tuple(map(int, version.split("."))) >= (0, 7, 9) else FILES
MARKET = ".agents/plugins/marketplace.json"
PLATFORMS = {"darwin": "macos", "win32": "windows", "linux": "linux"}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Failure(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise Failure("Invalid installation options. Never put a credential in command arguments.")


def native_target():
    target = PLATFORMS.get(sys.platform)
    if target is None:
        raise Failure("This local Codex execution environment is not supported.")
    if target == "linux" and ("microsoft" in platform.release().lower() or os.environ.get("WSL_INTEROP")):
        raise Failure("WSL is not supported. Run Codex natively on an approved platform.")
    if any(os.environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        raise Failure("Run the installer in the local Codex session, not over SSH.")
    if target == "macos":
        # Detect Apple Silicon even if running a translated Python process.
        hardware = subprocess.run(["/usr/sbin/sysctl", "-in", "hw.optional.arm64"],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=5)
        if hardware.returncode != 0 or hardware.stdout.strip() != b"1":
            raise Failure("This release supports Apple Silicon Macs; Intel Macs are not yet supported.")
    return target


def parse_origin(origin, standalone):
    try:
        if not re.fullmatch(r"https://(?:[a-zA-Z0-9][a-zA-Z0-9.-]*|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", origin):
            raise ValueError
        parsed = urlsplit(origin)
        host, port = parsed.hostname, parsed.port
        if port == 0 or not host:
            raise ValueError
    except ValueError:
        raise Failure("Provide a bare HTTPS HFL origin, without a path or credentials.") from None
    if standalone and host not in LOOPBACK:
        raise Failure("Standalone mode is restricted to an HTTPS loopback origin.")
    return parsed.netloc, host, port


def canonical_origin(origin):
    authority, _, port = parse_origin(origin, False)
    return "https://" + (authority.rsplit(":", 1)[0] if port == 443 else authority).lower()


def download(origin, standalone, path, limit, allow_unverified_tls=False):
    authority, host, port = parse_origin(origin, standalone)
    if standalone or allow_unverified_tls:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.check_hostname = False
        tls.verify_mode = ssl.CERT_NONE
    else:
        tls = ssl.create_default_context()
    conn = http.client.HTTPSConnection("127.0.0.1" if standalone and host == "localhost" else host,
                                       port, timeout=20, context=tls)
    try:
        conn.request("GET", BASE + path, headers={"Host": authority})
        response = conn.getresponse()
        if response.status != 200:
            raise Failure("HFL download returned HTTP {}; redirects are not allowed.".format(response.status))
        payload = response.read(limit + 1)
        if not 0 < len(payload) <= limit:
            raise Failure("Unexpected HFL download size.")
        return payload
    finally:
        conn.close()


def path_executable(name):
    # Search absolute entries only. Never execute a program from a project's
    # working directory, including Windows' implicit executable lookup there.
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if not directory.is_absolute() or directory.resolve() == Path.cwd().resolve():
            continue
        candidate = directory / name
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
    return None


def codex_command(target):
    binary = path_executable("codex.exe" if target == "windows" else "codex")
    if binary:
        return [binary]
    if target == "macos":
        for path in (
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        ):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return [path]
    if target == "windows":
        # npm commonly installs a cmd shim. Run the fixed package entrypoint
        # using node directly; do not pass a local path through cmd.exe.
        shim, node = path_executable("codex.cmd"), path_executable("node.exe")
        if shim and node:
            entry = Path(shim).parent / "node_modules/@openai/codex/bin/codex.js"
            if entry.is_file():
                return [node, str(entry)]
    raise Failure("Install a native Codex CLI for this user and add it to the local terminal PATH.")


def call(command, cwd, env=None, failure=None):
    try:
        result = subprocess.run(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure("The local Codex or Python command could not run.") from None
    if result.returncode != 0:
        raise Failure(failure or "The local Codex or Python command failed. Check the local CLI and execution policy.")
    return result.stdout


def extract(payload, root, version):
    expected = {PLUGIN + name for name in release_files(version)} | {MARKET}
    optional_logo = PLUGIN + LOGO
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as bundle:
        for entry in bundle:
            if entry.name not in expected | {optional_logo} or entry.name in seen or not entry.isfile() or not 0 < entry.size <= 262144:
                raise Failure("Unexpected, incomplete or unsafe HFL package content.")
            seen.add(entry.name)
            if entry.name == MARKET:
                continue  # Only the bootstrap controls the marketplace source.
            path = root / entry.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bundle.extractfile(entry).read())
            path.chmod(0o700 if entry.name == PLUGIN + SKILL + "scripts/hflctl" else 0o600)
    if seen not in (expected, expected | {optional_logo}):
        raise Failure("Incomplete HFL plugin archive.")
    metadata = json.loads((root / PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    required = {"$schema", "name", "version", "description"}
    allowed = required | {"author", "extensions"}
    if (not isinstance(metadata, dict) or not required <= set(metadata) or set(metadata) - allowed
            or (metadata["name"], metadata["version"]) != ("hyperfilelens", version)):
        raise Failure("HFL archive metadata does not match the approved release.")
    extensions = metadata.get("extensions", {})
    if extensions:
        try:
            logo = extensions["com.openai"]["interface"]["logo"]
        except (KeyError, TypeError):
            raise Failure("HFL archive metadata does not match the approved release.") from None
        if logo != "./" + LOGO or optional_logo not in seen:
            raise Failure("HFL archive logo is missing from the approved release.")
    elif optional_logo in seen:
        raise Failure("Unexpected HFL archive logo.")


def installed_entry(codex, root, env):
    status = json.loads(call(codex + ["plugin", "list", "--json"], root, env))
    items = [item for item in status["installed"] if item.get("pluginId") == "hyperfilelens@hfl-instance"]
    if len(items) > 1:
        raise Failure("Codex reported multiple HFL plugin installations in this profile.")
    return items[0] if items else None


def matches_install(codex, installed, source, version, root, env):
    files = set(release_files(version))
    if (source / LOGO).is_file():
        files.add(LOGO)
    if not all((installed / name).is_file() and not (installed / name).is_symlink()
               and (installed / name).read_bytes() == (source / name).read_bytes() for name in files):
        return False
    try:
        item = installed_entry(codex, root, env)
        return bool(item and item["version"] == version and item["enabled"] is True and item["installed"] is True
                    and item["source"]["source"] == "local" and Path(item["source"]["path"]).resolve() == source)
    except (Failure, ValueError, KeyError, TypeError, AttributeError):
        return False


def installation_outcome(previous, version, unchanged):
    if unchanged:
        return "already_current"
    if previous is None:
        return "installed"
    if not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", previous):
        return "updated"
    old, new = (tuple(map(int, value.split("."))) for value in (previous, version))
    return "upgraded" if new > old else "rolled_back" if new < old else "reinstalled"


def install(args):
    parse_origin(args.origin, args.standalone)
    target = native_target()
    if args.connect_stdin != (args.key_id is not None) or (args.key_id is not None and not re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", args.key_id,
    )):
        raise Failure("Use --connect-stdin with a public HFL key ID; never pass a code as an argument.")
    version = args.version
    if not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version):
        raise Failure("Invalid approved plugin version.")
    allow_unverified_tls = getattr(args, "allow_unverified_tls", False)
    tls_options = {"allow_unverified_tls": True} if allow_unverified_tls else {}
    manifest = json.loads(download(args.origin, args.standalone, "", 16384, **tls_options))
    if allow_unverified_tls and manifest.get("unverified_tls_origin") != canonical_origin(args.origin):
        raise Failure("HFL has not enabled HTTPS compatibility for this exact origin.")
    filename = "hfl-codex-marketplace-{}-source.tar.gz".format(version)
    if manifest.get("format") != "skill-cli-v1" or manifest.get("installer") != "python-v1" or manifest.get("version") != version:
        raise Failure("HFL release changed. Generate a fresh installation prompt.")
    approved = manifest.get("platforms")
    if args.connect_stdin and manifest.get("installer_enrollment") != "stdin-v1":
        raise Failure("HFL does not advertise automatic enrollment for this installer. Generate a fresh prompt after updating HFL.")
    if not isinstance(approved, list) or target not in approved:
        raise Failure("This HFL release does not support the local Codex platform ({}).".format(target))
    codex = codex_command(target)
    entry = manifest["artifacts"]["source"]
    digest = entry["sha256"]
    if entry["filename"] != filename or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise Failure("Invalid HFL release metadata.")

    home = Path(os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")).expanduser().resolve()
    env = dict(os.environ, CODEX_HOME=str(home))
    store_failure = "Check that ~/.config/hyperfilelens/.env can be written securely by the local user; no HFL credential was requested."
    root = home / "hfl-marketplace"
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".install-lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise Failure("Another HFL installation is using this Codex profile.") from None
    try:
        release = root / "releases" / version / "source"
        record = release / ".verified-sha256"
        if release.exists() or release.is_symlink():
            if release.is_symlink() or not record.is_file() or record.read_text(encoding="ascii").strip() != digest:
                raise Failure("This plugin version differs from the verified local release; request a new version.")
            call([sys.executable, "-I", "-S", str(release / PLUGIN / CLI), "check-store"], root, env, failure=store_failure)
        else:
            payload = download(args.origin, args.standalone, "artifacts/" + filename, 1024 * 1024, **tls_options)
            if not hmac.compare_digest(hashlib.sha256(payload).hexdigest(), digest):
                raise Failure("HFL package checksum mismatch.")
            release.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".stage-", dir=str(release.parent)))
            try:
                extract(payload, staging, version)
                # Run only the verified source, before allowing a connection.
                call([sys.executable, "-I", "-S", str(staging / PLUGIN / CLI), "check-store"], root, env, failure=store_failure)
                (staging / record.name).write_text(digest + "\n", encoding="ascii")
                staging.rename(release)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        source = release / PLUGIN
        active = installed_entry(codex, root, env)
        previous = active.get("version") if active else None
        if previous is not None and not isinstance(previous, str):
            raise Failure("Codex reported an invalid HFL plugin version.")
        index = root / MARKET
        index.parent.mkdir(parents=True, exist_ok=True)
        catalog = {"name": "hfl-instance", "interface": {"displayName": "HyperFileLens"}, "plugins": [{
            "name": "hyperfilelens", "source": {"source": "local", "path": "./" + source.relative_to(root).as_posix()},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        }]}
        updated = lock / "marketplace.json"
        updated.write_text(json.dumps(catalog), encoding="utf-8")
        updated.replace(index)
        call(codex + ["plugin", "marketplace", "add", str(root)], root, env)
        installed = home / "plugins/cache/hfl-instance/hyperfilelens" / version
        unchanged = matches_install(codex, installed, source, version, root, env)
        if not unchanged:
            call(codex + ["plugin", "add", "hyperfilelens@hfl-instance"], root, env)
            if not matches_install(codex, installed, source, version, root, env):
                raise Failure("Codex did not activate the verified HFL release.")
        command = [sys.executable, "-I", "-S", str(installed / CLI)]
        if json.loads(call(command + ["self-test"], root, env)).get("format") != "skill-cli-v1":
            raise Failure("Unexpected installed HFL CLI runtime.")
    finally:
        shutil.rmtree(lock)
    print("HyperFileLens {} installed and verified.".format(version), flush=True)
    print("Installed hflctl:", shell_command(target, command), flush=True)
    if GUIDE in release_files(version):
        print("Installed usage guide:", str(installed / GUIDE), flush=True)
    report_installation(args, command, root, env, version, previous, unchanged)


def report_installation(args, command, root, env, version, previous, unchanged):
    outcome = installation_outcome(previous, version, unchanged)
    # The receipt contains only status and allowlisted metadata, never a credential.
    result = {"version": version, "installation": outcome, "connection": "not_requested"}
    if previous and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", previous):
        result["previous_version"] = previous
    try:
        if args.connect_stdin:
            result["connection"] = "failed"
            result["connection"] = connect_device(args, command, root, env)
            if len(command) > 3 and GUIDE in release_files(version):
                result.update(verify_connection(command, root, env, args.origin, args.key_id))
        else:
            print("No connection was requested. Generate a complete installation and connection prompt in HFL to connect.", flush=True)
    finally:
        print("HFL_INSTALL_RESULT=" + json.dumps(result, sort_keys=True), flush=True)


def connect_device(args, command, root, env):
    # A supplied token explicitly requests verifying and saving the selected key,
    # even if the saved connection still works or a prior installation is retried.
    enrollment = command + ["connect", "--url", args.origin, "--enrollment-stdin", "--key-id", args.key_id]
    if args.standalone:
        enrollment.append("--standalone")
    if getattr(args, "allow_unverified_tls", False):
        enrollment.append("--allow-unverified-tls")
    if sys.stdin is not None and sys.stdin.isatty():
        # Codex can write to an open terminal session after the no-echo prompt.
        # Keep the CLI on its existing pipe-based enrollment contract.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                code = getpass.getpass("HFL_ENROLLMENT_READY: Enter one-time installation token: ")
        except (EOFError, OSError, getpass.GetPassWarning):
            raise Failure("The terminal could not read the installation token without echoing it.") from None
        if not re.fullmatch(r"hfl_connect_[a-f0-9]{64}", code):
            raise Failure("Invalid installation token. Generate a fresh HFL prompt.")
        result = subprocess.run(enrollment, cwd=str(root), env=env, timeout=60,
                                input=(code + "\n").encode("ascii"))
    else:
        # A caller with a pipe can still hand it directly to the verified CLI.
        result = subprocess.run(enrollment, cwd=str(root), env=env, timeout=60)
    if result.returncode != 0:
        raise Failure("Could not connect using the copied prompt. Generate a fresh HFL prompt if the code expired or was used.")
    print("The HFL connection is ready. The verified API key was saved to ~/.config/hyperfilelens/.env.")
    return "connected"


def verify_connection(command, root, env, origin, key_id):
    try:
        identity = json.loads(call(command + ["context", "--json"], root, env))
        organization = identity["organization"]["name"]
        user = identity["user"]["name"]
        instance = canonical_origin(identity["instance"])
        if (instance != canonical_origin(origin) or identity.get("key_id") != key_id
                or not isinstance(organization, str) or not organization
                or not isinstance(user, str) or not user):
            raise ValueError
    except (Failure, ValueError, TypeError, KeyError, AttributeError):
        return {"verification": "context_unverified"}
    metadata = {"organization": organization, "user": user, "instance": instance}
    if "key_expires_at" in identity:
        expiry = identity["key_expires_at"]
        if expiry is None or isinstance(expiry, str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", expiry,
        ):
            metadata["key_expires_at"] = expiry
    if isinstance(identity.get("authorization"), dict) and identity["authorization"].get("mode") == "user_permissions":
        try:
            menu = json.loads(call(command + ["wizard", "help"], root, env))
            topics = menu.get("topics")
            if (not isinstance(topics, list) or not topics
                    or any(not isinstance(topic, dict) or not isinstance(topic.get("flows"), list) for topic in topics)
                    or type(menu.get("operations_ready")) is not bool):
                raise ValueError
        except (Failure, ValueError, AttributeError):
            return {**metadata, "verification": "capabilities_unverified"}
        return {**metadata, "verification": "verified", "authorization": "user_permissions",
                "operations_ready": menu["operations_ready"]}
    try:
        tasks = json.loads(call(command + ["backup", "tasks", "list", "--page", "1", "--page-size", "1", "--json"], root, env))
        if not isinstance(tasks.get("tasks"), list):
            raise ValueError
    except (Failure, ValueError, AttributeError):
        return {**metadata, "verification": "backup_read_unverified"}
    return {**metadata, "verification": "verified"}


def shell_command(target, argv):
    if target == "windows":
        return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv)
    return " ".join(shlex.quote(arg) for arg in argv)


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    tls_mode = parser.add_mutually_exclusive_group()
    tls_mode.add_argument("--standalone", action="store_true")
    tls_mode.add_argument("--allow-unverified-tls", action="store_true")
    parser.add_argument("--key-id", help="Public HFL key ID for noninteractive enrollment.")
    parser.add_argument("--connect-stdin", action="store_true", help="Read the one-time connection code from a pipe or a no-echo terminal prompt.")
    parser.add_argument("origin")
    parser.add_argument("version")
    try:
        if sys.version_info < (3, 6):
            raise Failure("Install a maintained Python 3 interpreter (minimum 3.6); no pip packages are needed.")
        install(parser.parse_args())
    except Failure as error:
        print("HyperFileLens Codex: " + str(error), file=sys.stderr)
        return 1
    except (AttributeError, KeyError, TypeError, ValueError, OSError, http.client.HTTPException, tarfile.TarError,
            EOFError, KeyboardInterrupt, subprocess.TimeoutExpired):
        print("HyperFileLens Codex: Could not securely verify or install the HFL release.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
