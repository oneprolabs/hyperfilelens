#!/usr/bin/env python3
"""Apply deployment-specific public URL and runtime feature settings to HFL .env."""

import argparse
import os
import pathlib
import re
import stat
import tempfile
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import SplitResult, urlsplit, urlunsplit


PERSONAL_BILLING_FLAGS = {
    "HFL_PERSONAL_BILLING_ENABLED",
    "HFL_PERSONAL_BILLING_SCHEDULE_YEARLY",
    "HFL_PERSONAL_BILLING_DOWNGRADE",
    "HFL_PERSONAL_BILLING_LIVE_RENEWAL",
    "HFL_PERSONAL_BILLING_NEW_PURCHASES",
}
PERSONAL_BILLING_ORIGIN = "HFL_PERSONAL_BILLING_ORIGIN"
STRIPE_PRICE_KEYS = tuple(
    f"HFL_STRIPE_PRICE_{plan}_{cycle}" for plan in ("PLUS", "PRO") for cycle in ("MONTHLY", "YEARLY")
)
STRIPE_HOST_ENV_DIR = pathlib.Path("/etc/hyperfilelens/stripe-live")
STRIPE_HOST_ENV_FILE = STRIPE_HOST_ENV_DIR / "stripe-live.env"
STRIPE_HOST_ENV_TEMPLATE = STRIPE_HOST_ENV_DIR / "stripe-live.env.example"
STRIPE_CONTAINER_ENV_FILE = pathlib.Path("/run/hfl-stripe/stripe-live.env")
STRIPE_LIVE_PATTERNS = {
    "HFL_STRIPE_ACCOUNT_ID": r"acct_[A-Za-z0-9]+",
    "HFL_STRIPE_PORTAL_CONFIGURATION": r"bpc_[A-Za-z0-9]+",
    **{name: r"price_[A-Za-z0-9]+" for name in STRIPE_PRICE_KEYS},
}
STRIPE_HOST_SECRET_PATTERNS = {
    "HFL_STRIPE_SECRET_KEY": r"rk_live_[A-Za-z0-9_]+",
    "HFL_STRIPE_WEBHOOK_SECRET": r"whsec_[A-Za-z0-9_]+",
}
STRIPE_HOST_CONFIG_PATTERNS = {
    **STRIPE_LIVE_PATTERNS,
    **STRIPE_HOST_SECRET_PATTERNS,
    "HFL_PERSONAL_BILLING_ENABLED": r"[01]",
    "HFL_PERSONAL_BILLING_NEW_PURCHASES": r"[01]",
}
STRIPE_TEST_HOST_CONFIG_PATTERNS = {
    **STRIPE_LIVE_PATTERNS,
    "HFL_STRIPE_SECRET_KEY": r"(?:sk|rk)_test_[A-Za-z0-9_]+",
    "HFL_STRIPE_WEBHOOK_SECRET": r"whsec_[A-Za-z0-9_]+",
    "HFL_PERSONAL_BILLING_ENABLED": r"[01]",
    "HFL_PERSONAL_BILLING_NEW_PURCHASES": r"[01]",
}
STRIPE_HOST_CONFIGS = {
    "test": {
        "directory": pathlib.Path("/etc/hyperfilelens/stripe-test"),
        "filename": "stripe-test.env",
        "container_file": pathlib.Path("/run/hfl-stripe/stripe-test.env"),
        "label": "Stripe Sandbox",
        "patterns": STRIPE_TEST_HOST_CONFIG_PATTERNS,
    },
    "prod": {
        "directory": STRIPE_HOST_ENV_DIR,
        "filename": "stripe-live.env",
        "container_file": STRIPE_CONTAINER_ENV_FILE,
        "label": "Stripe Live",
        "patterns": STRIPE_HOST_CONFIG_PATTERNS,
    },
}
STRIPE_HOST_CONFIG_FLAG = "HFL_STRIPE_HOST_CONFIG"

RUNTIME_KEYS = {
    *PERSONAL_BILLING_FLAGS,
    PERSONAL_BILLING_ORIGIN,
    "HFL_EMAIL_SIGNUP_ENABLED",
    "HFL_EMAIL_CODE_LOGIN_ENABLED",
    "HFL_GOOGLE_OAUTH_ENABLED",
    "HFL_INTEGRATION_OAUTH_ENABLED",
    "HFL_WEBSITE_GA_MEASUREMENT_ID",
    "HFL_TENANT_GA_MEASUREMENT_ID",
    "HFL_INSECURE_TLS",
    "HFL_PLATFORM_GATEWAY_AUTO_DEPLOY",
    "HFL_DEPLOY_TARGET",
    STRIPE_HOST_CONFIG_FLAG,
    "SENTRY_ENABLED",
    "SENTRY_BACKEND_DSN",
    "SENTRY_FRONTEND_DSN",
    "SENTRY_ENVIRONMENT",
    "SENTRY_TRACES_SAMPLE_RATE",
    "TURNSTILE_ENABLED",
    "TURNSTILE_SITE_KEY",
    "TURNSTILE_SECRET_KEY",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "SMTP_SECURITY",
    "EMAIL_FROM",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
}
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
GOOGLE_CLIENT_ID_PATTERN = re.compile(
    r"^[0-9]+-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$"
)
GA4_MEASUREMENT_ID_PATTERN = re.compile(r"^G-[A-Z0-9]+$")
SENTRY_ENVIRONMENT_PATTERN = re.compile(
    r"^hfl-(test|community|preprod|production)$"
)
CONFIG_PLACEHOLDER_PATTERN = re.compile(r"REPLACE|TODO|CHANGEME|PLACEHOLDER", re.IGNORECASE)


def warn(message: str) -> None:
    print(f"[runtime-config] WARNING: {message}")


def info(message: str) -> None:
    print(f"[runtime-config] INFO: {message}")


def require_regular_file(path: pathlib.Path, label: str) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError as exc:
        raise SystemExit(f"{label} does not exist: {path}") from exc
    if not stat.S_ISREG(mode) or path.is_symlink():
        raise SystemExit(f"{label} must be a regular file, not a symlink: {path}")


def parse_public_origin(value: str) -> Optional[SplitResult]:
    try:
        candidate = urlsplit(value)
        candidate.port
    except ValueError:
        return None
    if (
        candidate.scheme not in {"http", "https"}
        or not candidate.hostname
        or candidate.username
        or candidate.password
        or candidate.query
        or candidate.fragment
        or candidate.path not in {"", "/"}
        or re.search(r"\s", candidate.netloc)
    ):
        return None
    return candidate


def host_for_url(value: str) -> str:
    if ":" in value and not value.startswith("["):
        return f"[{value}]"
    return value


def comma_values(value: str, exclude_wildcard: bool = False) -> List[str]:
    items = []
    for item in value.split(","):
        item = item.strip()
        if item and not (exclude_wildcard and item == "*") and item not in items:
            items.append(item)
    return items


def append_unique(items: List[str], *values: str) -> None:
    for value in values:
        if value and value not in items:
            items.append(value)


def read_runtime_values(
    path: Optional[pathlib.Path], *, fix_permissions: bool = True
) -> Dict[str, str]:
    if path is None:
        return {}
    require_regular_file(path, "runtime environment file")
    if fix_permissions:
        os.chmod(str(path), 0o600)
    values = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line or raw_line.startswith("#"):
            continue
        key, separator, value = raw_line.partition("=")
        if not separator or key not in RUNTIME_KEYS or re.search(r"[\r\n]", value):
            warn(f"ignoring invalid staged runtime key {key!r}")
            continue
        values[key] = value
    return values


def ensure_stripe_host_env_template(
    path: pathlib.Path = STRIPE_HOST_ENV_TEMPLATE, require_root: bool = True,
    *, active_file: Optional[pathlib.Path] = None,
    patterns: Optional[Dict[str, str]] = None,
    label: str = "Stripe Live",
    validate_only: bool = False,
) -> None:
    active_file = active_file or path.parent / "stripe-live.env"
    patterns = patterns or STRIPE_HOST_CONFIG_PATTERNS
    parent = path.parent
    if parent.is_symlink():
        raise SystemExit(f"{label} host configuration directory must not be a symlink")
    if not parent.exists():
        if validate_only:
            return
        parent.mkdir(mode=0o700, parents=True)
    parent_stat = parent.lstat()
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise SystemExit(f"{label} host configuration directory must be a real directory")
    if require_root and parent_stat.st_uid != 0:
        raise SystemExit(f"{label} host configuration directory must be root-owned")
    if stat.S_IMODE(parent_stat.st_mode) & 0o022:
        raise SystemExit(f"{label} host configuration directory must not be writable by group or others")
    if path.exists() or path.is_symlink():
        require_regular_file(path, f"{label} host configuration template")
        file_stat = path.stat()
        if require_root and file_stat.st_uid != 0:
            raise SystemExit(f"{label} host configuration template must be root-owned")
        if stat.S_IMODE(file_stat.st_mode) & 0o077:
            raise SystemExit(f"{label} host configuration template must not be accessible by group or others")
    elif not validate_only:
        template = (
            f"# Fill every value, save as {active_file.name}, then verify the {label} configuration.\n"
            "# New purchases start disabled; set to 1 only after validating this environment.\n"
            "# This template is not loaded by HyperFileLens.\n"
            + "\n".join(
                f"{name}={'0' if name in {'HFL_PERSONAL_BILLING_ENABLED', 'HFL_PERSONAL_BILLING_NEW_PURCHASES'} else ''}"
                for name in patterns
            )
            + "\n"
        )
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return ensure_stripe_host_env_template(
                path, require_root, active_file=active_file, patterns=patterns,
                label=label, validate_only=validate_only,
            )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(template)
            stream.flush()
            os.fsync(stream.fileno())

    if active_file.exists() or active_file.is_symlink():
        require_regular_file(active_file, f"{label} host configuration file")
        active_stat = active_file.stat()
        if require_root and active_stat.st_uid != 0:
            raise SystemExit(f"{label} host configuration file must be root-owned")
        if stat.S_IMODE(active_stat.st_mode) & 0o077:
            raise SystemExit(f"{label} host configuration file must not be accessible by group or others")
    elif not validate_only:
        blank_config = "\n".join(
            f"{name}={'0' if name in {'HFL_PERSONAL_BILLING_ENABLED', 'HFL_PERSONAL_BILLING_NEW_PURCHASES'} else ''}"
            for name in patterns
        ) + "\n"
        try:
            descriptor = os.open(active_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return ensure_stripe_host_env_template(
                path, require_root, active_file=active_file, patterns=patterns,
                label=label, validate_only=validate_only,
            )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(blank_config)
            stream.flush()
            os.fsync(stream.fileno())


def validate_stripe_host_env_file(
    path: pathlib.Path, require_root: bool = True,
    patterns: Optional[Dict[str, str]] = None, label: str = "Stripe Live",
) -> Dict[str, str]:
    patterns = patterns or STRIPE_HOST_CONFIG_PATTERNS
    require_regular_file(path, f"{label} host secret file")
    file_stat = path.stat()
    parent_stat = path.parent.lstat()
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise SystemExit(f"{label} host secret directory must be a real directory")
    if require_root and (file_stat.st_uid != 0 or parent_stat.st_uid != 0):
        raise SystemExit(f"{label} host secret file and directory must be root-owned")
    if stat.S_IMODE(file_stat.st_mode) & 0o077:
        raise SystemExit(f"{label} host secret file must not be accessible by group or others")
    if stat.S_IMODE(parent_stat.st_mode) & 0o022:
        raise SystemExit(f"{label} host secret directory must not be writable by group or others")
    parsed = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in patterns or key in parsed:
            raise SystemExit(f"{label} host configuration contains an unknown or duplicate setting")
        if CONFIG_PLACEHOLDER_PATTERN.search(value) or not re.fullmatch(
            patterns[key], value
        ):
            raise SystemExit(f"{label} host configuration has an invalid or incomplete {key} value")
        parsed[key] = value
    if set(parsed) != set(patterns):
        raise SystemExit(f"{label} host configuration must contain all required settings")
    if len({parsed[name] for name in STRIPE_PRICE_KEYS}) != len(STRIPE_PRICE_KEYS):
        raise SystemExit(f"{label} Price IDs must be distinct")
    return parsed


def preserve_legacy_billing_enabled(
    path: pathlib.Path, legacy_value: str, require_root: bool = True
) -> None:
    require_regular_file(path, "Stripe host configuration file")
    file_stat = path.stat()
    if require_root and file_stat.st_uid != 0:
        raise SystemExit("Stripe host configuration file must be root-owned")
    if stat.S_IMODE(file_stat.st_mode) & 0o077:
        raise SystemExit("Stripe host configuration file must not be accessible by group or others")
    content = path.read_text(encoding="utf-8")
    if any(line.partition("=")[0] == "HFL_PERSONAL_BILLING_ENABLED" for line in content.splitlines()):
        return
    value = legacy_value if legacy_value in {"0", "1"} else "0"
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.write(descriptor, f"HFL_PERSONAL_BILLING_ENABLED={value}\n".encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def personal_billing_runtime_updates(
    values: Dict[str, str], stripe_host_env_file: Optional[pathlib.Path] = None,
    require_root_owned_secrets: bool = True, *, validate_only: bool = False,
) -> Dict[str, str]:
    updates = {}
    for name in sorted(PERSONAL_BILLING_FLAGS):
        value = values.get(name, "")
        if value in {"0", "1"}:
            updates[name] = value
        elif value:
            raise SystemExit(f"{name} must be 0 or 1")
    value = values.get(PERSONAL_BILLING_ORIGIN, "")
    if value:
        origin = parse_public_origin(value)
        if not origin or origin.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", origin.netloc):
            raise SystemExit(f"{PERSONAL_BILLING_ORIGIN} must be a plain HTTPS origin")
        updates[PERSONAL_BILLING_ORIGIN] = urlunsplit((origin.scheme, origin.netloc, "", "", ""))
    deploy_target = values.get("HFL_DEPLOY_TARGET", "").strip()
    host_config = values.get(STRIPE_HOST_CONFIG_FLAG, "").strip() or "0"
    if host_config not in {"0", "1"}:
        raise SystemExit(f"{STRIPE_HOST_CONFIG_FLAG} must be 0 or 1")
    if deploy_target in STRIPE_HOST_CONFIGS:
        host_config_spec = STRIPE_HOST_CONFIGS[deploy_target]
        host_file = stripe_host_env_file or (
            host_config_spec["directory"] / host_config_spec["filename"]
        )
        if host_config == "1":
            if not validate_only or host_file.exists() or host_file.is_symlink():
                require_regular_file(host_file, f"{host_config_spec['label']} host configuration file")
                file_stat = host_file.stat()
                parent_stat = host_file.parent.lstat()
                if require_root_owned_secrets and (file_stat.st_uid != 0 or parent_stat.st_uid != 0):
                    raise SystemExit(
                        f"{host_config_spec['label']} host configuration file and directory must be root-owned"
                    )
                if stat.S_IMODE(file_stat.st_mode) & 0o077 or stat.S_IMODE(parent_stat.st_mode) & 0o022:
                    raise SystemExit(
                        f"{host_config_spec['label']} host configuration file or directory permissions are insecure"
                    )
            updates["HFL_STRIPE_ENV_FILE"] = str(host_config_spec["container_file"])
            updates["HFL_STRIPE_HOST_CONFIG_DIR"] = str(host_file.parent)
        else:
            updates["HFL_PERSONAL_BILLING_ENABLED"] = "0"
            updates["HFL_PERSONAL_BILLING_NEW_PURCHASES"] = "0"
            updates["HFL_STRIPE_ENV_FILE"] = "/dev/null"
            updates["HFL_STRIPE_HOST_CONFIG_DIR"] = "./" + str(
                pathlib.Path("data") / pathlib.Path(host_config_spec["filename"]).stem
            )
    elif host_config == "1":
        raise SystemExit("Host-managed Stripe configuration can only be enabled for TEST or PROD")
    return updates


def smtp_runtime_updates(values: Dict[str, str]) -> Dict[str, str]:
    """Validate staged SMTP inputs and return Docker Compose environment updates."""
    names = (
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "SMTP_SECURITY",
        "EMAIL_FROM",
    )
    present = [name for name in names if values.get(name, "") != ""]
    if not present:
        warn("SMTP deployment configuration is empty; preserving installed email settings")
        return {}
    missing = [name for name in names if values.get(name, "") == ""]
    if missing:
        warn(
            "partial SMTP deployment configuration; preserving installed email "
            "settings (missing: " + ", ".join(missing) + ")"
        )
        return {}

    host = values["SMTP_HOST"].strip()
    username = values["SMTP_USERNAME"].strip()
    password = values["SMTP_PASSWORD"]
    security = values["SMTP_SECURITY"].strip().lower()
    from_email = values["EMAIL_FROM"].strip()
    if not host or re.search(r"\s", host):
        warn("invalid SMTP host; preserving installed email settings")
        return {}
    if not username or re.search(r"[\r\n]", username):
        warn("invalid SMTP username; preserving installed email settings")
        return {}
    if not password or re.search(r"[\x00\r\n]", password):
        warn("invalid SMTP password; preserving installed email settings")
        return {}
    if not from_email or re.search(r"[\r\n]", from_email):
        warn("invalid sender identity; preserving installed email settings")
        return {}
    try:
        port = int(values["SMTP_PORT"])
    except ValueError:
        warn("invalid SMTP port; preserving installed email settings")
        return {}
    if port < 1 or port > 65535:
        warn("SMTP port is outside 1-65535; preserving installed email settings")
        return {}
    if security not in {"ssl", "starttls", "none"}:
        warn("invalid SMTP security mode; preserving installed email settings")
        return {}

    return {
        "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "EMAIL_HOST": host,
        "EMAIL_PORT": str(port),
        "EMAIL_HOST_USER": username,
        "EMAIL_HOST_PASSWORD": password,
        "EMAIL_USE_TLS": "true" if security == "starttls" else "false",
        "EMAIL_USE_SSL": "true" if security == "ssl" else "false",
        "DEFAULT_FROM_EMAIL": from_email,
    }


def google_runtime_updates(values: Dict[str, str]) -> Dict[str, str]:
    """Apply Google OAuth as one optional group, preserving installed values on errors."""
    enabled = values.get("HFL_GOOGLE_OAUTH_ENABLED", "").strip().lower()
    client_id = values.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = values.get("GOOGLE_CLIENT_SECRET", "")
    if enabled not in {"true", "false"}:
        warn("invalid Google OAuth enabled value; preserving installed Google settings")
        return {}
    if enabled == "false":
        return {"HFL_GOOGLE_OAUTH_ENABLED": "false"}
    if not GOOGLE_CLIENT_ID_PATTERN.fullmatch(client_id):
        warn("invalid Google OAuth client ID; preserving installed Google settings")
        return {}
    if not client_secret or re.search(r"[\x00\r\n]", client_secret):
        warn("invalid Google OAuth client secret; preserving installed Google settings")
        return {}
    return {
        "HFL_GOOGLE_OAUTH_ENABLED": "true",
        "GOOGLE_CLIENT_ID": client_id,
        "GOOGLE_CLIENT_SECRET": client_secret,
    }


def analytics_runtime_updates(
    values: Dict[str, str],
) -> Tuple[Dict[str, str], Set[str]]:
    """Validate independently managed Website and Tenant GA4 data streams."""
    updates: Dict[str, str] = {}
    removals: Set[str] = set()
    for surface, name in (
        ("Website", "HFL_WEBSITE_GA_MEASUREMENT_ID"),
        ("Tenant", "HFL_TENANT_GA_MEASUREMENT_ID"),
    ):
        if name not in values:
            continue
        measurement_id = values.get(name, "").strip()
        if measurement_id and GA4_MEASUREMENT_ID_PATTERN.fullmatch(measurement_id):
            updates[name] = measurement_id
        else:
            removals.add(name)
            if measurement_id:
                warn(
                    f"invalid {surface} GA4 measurement ID; "
                    f"{surface} analytics is disabled"
                )
    return updates, removals


def valid_sentry_dsn(value: str) -> bool:
    """Return whether a staged value is a structurally valid Sentry DSN."""
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        return False
    project_id = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return bool(
        parsed.scheme in {"http", "https"}
        and parsed.hostname
        and parsed.username
        and not parsed.query
        and not parsed.fragment
        and project_id.isdigit()
        and not re.search(r"[\x00\r\n\s]", value)
    )


def valid_frontend_sentry_dsn(value: str) -> bool:
    """Return whether a DSN is safe to expose in browser runtime config."""
    if not valid_sentry_dsn(value):
        return False
    return urlsplit(value).password is None


def sentry_runtime_updates(
    values: Dict[str, str],
) -> Tuple[Dict[str, str], Set[str]]:
    """Validate managed Sentry settings without blocking deployment."""
    enabled = values.get("SENTRY_ENABLED", "").strip().lower()
    if enabled not in {"true", "false"}:
        warn("invalid Sentry enabled value; preserving installed Sentry settings")
        return {}, set()

    updates = {"SENTRY_ENABLED": enabled}
    removals: Set[str] = set()
    if enabled == "false":
        removals.update({"SENTRY_BACKEND_DSN", "SENTRY_FRONTEND_DSN"})
        return updates, removals

    environment = values.get("SENTRY_ENVIRONMENT", "").strip()
    if not SENTRY_ENVIRONMENT_PATTERN.fullmatch(environment):
        warn("invalid Sentry environment; Sentry is disabled")
        updates["SENTRY_ENABLED"] = "false"
        removals.update({"SENTRY_BACKEND_DSN", "SENTRY_FRONTEND_DSN"})
        return updates, removals
    updates["SENTRY_ENVIRONMENT"] = environment

    raw_rate = values.get("SENTRY_TRACES_SAMPLE_RATE", "").strip()
    try:
        rate = float(raw_rate)
    except ValueError:
        rate = -1.0
    if not 0.0 <= rate <= 1.0:
        warn("invalid Sentry trace sample rate; using 0")
        rate = 0.0
    updates["SENTRY_TRACES_SAMPLE_RATE"] = f"{rate:g}"

    valid_dsn_count = 0
    for name in ("SENTRY_BACKEND_DSN", "SENTRY_FRONTEND_DSN"):
        dsn = values.get(name, "").strip()
        validator = valid_frontend_sentry_dsn if name == "SENTRY_FRONTEND_DSN" else valid_sentry_dsn
        if validator(dsn):
            updates[name] = dsn
            valid_dsn_count += 1
        else:
            removals.add(name)
            warn(f"invalid or missing {name}; that Sentry surface is disabled")
    if valid_dsn_count == 0:
        updates["SENTRY_ENABLED"] = "false"
    return updates, removals


def turnstile_runtime_updates(values: Dict[str, str]) -> Dict[str, str]:
    """Apply Turnstile atomically without replacing usable installed credentials."""
    enabled = values.get("TURNSTILE_ENABLED", "").strip().lower()
    site_key = values.get("TURNSTILE_SITE_KEY", "").strip()
    secret_key = values.get("TURNSTILE_SECRET_KEY", "")
    if enabled not in {"true", "false"}:
        warn("invalid Turnstile enabled value; preserving installed settings")
        return {}

    credentials_present = bool(site_key or secret_key)
    credentials_valid = bool(
        KEY_PATTERN.fullmatch(site_key)
        and secret_key
        and KEY_PATTERN.fullmatch(secret_key)
    )
    if enabled == "false" and not credentials_present:
        return {"TURNSTILE_ENABLED": "false"}
    if not credentials_valid:
        warn("incomplete or malformed Turnstile credentials; preserving installed settings")
        return (
            {"TURNSTILE_ENABLED": "false"}
            if enabled == "false"
            else {}
        )
    return {
        "TURNSTILE_ENABLED": enabled,
        "TURNSTILE_SITE_KEY": site_key,
        "TURNSTILE_SECRET_KEY": secret_key,
    }


def compose_env_value(value: str) -> str:
    """Quote values that must remain literal through Docker Compose interpolation."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "$$")
    )
    return f'"{escaped}"'


def atomic_write(path: pathlib.Path, lines: List[str]) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary = pathlib.Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(str(temporary), str(path))
        os.chmod(str(path), 0o600)
    finally:
        if temporary.exists():
            temporary.unlink()


def apply_configuration(
    env_path: pathlib.Path,
    direct_host: str,
    public_url: str,
    admin_public_url: str,
    runtime_path: Optional[pathlib.Path],
    stripe_host_env_file: Optional[pathlib.Path] = None,
    stripe_host_env_template: Optional[pathlib.Path] = None,
    require_root_owned_stripe_config: bool = True,
    validate_only: bool = False,
) -> None:
    require_regular_file(env_path, "environment file")
    lines = env_path.read_text(encoding="utf-8").splitlines()
    current = {}
    for line in lines:
        key, separator, value = line.partition("=")
        if separator:
            current[key] = value

    updates: Dict[str, str] = {}
    # Always purge the retired single-stream key. Its value is never read or
    # migrated, including standalone installs without a staged runtime file.
    removals: Set[str] = {"HFL_" + "GA_MEASUREMENT_ID", "HFL_DEPLOYMENT_MODE"}
    runtime_values = read_runtime_values(runtime_path, fix_permissions=not validate_only)
    if runtime_path is not None:
        deploy_target = runtime_values.get("HFL_DEPLOY_TARGET", "").strip()
        host_config = runtime_values.get(STRIPE_HOST_CONFIG_FLAG, "").strip() or "0"
        host_config_spec = STRIPE_HOST_CONFIGS.get(deploy_target)
        if host_config_spec and deploy_target == "prod":
            removals.update(STRIPE_HOST_CONFIG_PATTERNS)
            removals.add("HFL_STRIPE_HOST_SECRETS")
            removals.add("HFL_STRIPE_HOST_CONFIG_DIR")
        elif host_config_spec:
            removals.update(host_config_spec["patterns"])
            removals.add("HFL_STRIPE_HOST_CONFIG_DIR")
        if host_config_spec and host_config == "1":
            stripe_host_env_file = stripe_host_env_file or (
                host_config_spec["directory"] / host_config_spec["filename"]
            )
            stripe_host_env_template = stripe_host_env_template or (
                host_config_spec["directory"] / (host_config_spec["filename"] + ".example")
            )
            ensure_stripe_host_env_template(
                stripe_host_env_template,
                require_root_owned_stripe_config,
                active_file=stripe_host_env_file,
                patterns=host_config_spec["patterns"],
                label=host_config_spec["label"],
                validate_only=validate_only,
            )
            if not validate_only:
                preserve_legacy_billing_enabled(
                    stripe_host_env_template, "0", require_root_owned_stripe_config
                )
                preserve_legacy_billing_enabled(
                    stripe_host_env_file,
                    current.get("HFL_PERSONAL_BILLING_ENABLED", ""),
                    require_root_owned_stripe_config,
                )
        signup_enabled = runtime_values.get("HFL_EMAIL_SIGNUP_ENABLED", "").lower()
        if signup_enabled in {"true", "false"}:
            updates["HFL_EMAIL_SIGNUP_ENABLED"] = signup_enabled
        else:
            warn("invalid email sign-up value; preserving installed sign-up setting")
        email_code_login_enabled = runtime_values.get(
            "HFL_EMAIL_CODE_LOGIN_ENABLED", ""
        ).lower()
        if email_code_login_enabled in {"true", "false"}:
            updates["HFL_EMAIL_CODE_LOGIN_ENABLED"] = email_code_login_enabled
        else:
            warn(
                "invalid email-code login value; preserving installed email-code login setting"
            )
        if "HFL_INSECURE_TLS" in runtime_values:
            insecure_tls = runtime_values["HFL_INSECURE_TLS"]
            if insecure_tls not in {"0", "1"}:
                raise SystemExit("HFL_INSECURE_TLS must be 0 or 1")
            updates["HFL_INSECURE_TLS"] = insecure_tls
        updates.update(smtp_runtime_updates(runtime_values))
        updates.update(personal_billing_runtime_updates(
            runtime_values, stripe_host_env_file, require_root_owned_stripe_config,
            validate_only=validate_only,
        ))
        if deploy_target in STRIPE_HOST_CONFIGS and host_config == "1":
            updates.pop("HFL_PERSONAL_BILLING_ENABLED", None)
            updates.pop("HFL_PERSONAL_BILLING_NEW_PURCHASES", None)
        updates.update(google_runtime_updates(runtime_values))
        if "HFL_INTEGRATION_OAUTH_ENABLED" in runtime_values:
            integration_oauth = runtime_values["HFL_INTEGRATION_OAUTH_ENABLED"].strip().lower()
            if integration_oauth not in {"true", "false"}:
                raise SystemExit("HFL_INTEGRATION_OAUTH_ENABLED must be true or false")
            if runtime_values.get("HFL_DEPLOY_TARGET", "").strip() in {"test", "prod"}:
                updates["HFL_INTEGRATION_OAUTH_ENABLED"] = integration_oauth
            else:
                warn("Ignoring integration OAuth setting outside the SaaS deployment targets")
        sentry_updates, sentry_removals = sentry_runtime_updates(runtime_values)
        updates.update(sentry_updates)
        removals.update(sentry_removals)
        removals.update(
            {
                "SENTRY_DSN",
                "SENTRY_RELEASE",
                "SENTRY_PROFILES_SAMPLE_RATE",
                "SENTRY_SEND_DEFAULT_PII",
            }
        )
        analytics_updates, analytics_removals = analytics_runtime_updates(
            runtime_values
        )
        updates.update(analytics_updates)
        removals.update(analytics_removals)
        gateway_enabled = runtime_values.get(
            "HFL_PLATFORM_GATEWAY_AUTO_DEPLOY", ""
        ).lower()
        if gateway_enabled in {"true", "false"}:
            updates["HFL_PLATFORM_GATEWAY_AUTO_DEPLOY"] = gateway_enabled
        else:
            warn(
                "invalid platform Gateway auto-deploy value; preserving installed value"
            )

        updates.update(turnstile_runtime_updates(runtime_values))
        deploy_target = runtime_values.get("HFL_DEPLOY_TARGET", "").strip()
        if deploy_target in {"test", "community", "preprod", "prod"}:
            updates["HFL_DEPLOY_TARGET"] = deploy_target
        else:
            warn("invalid deployment target; preserving installed deployment target")

    direct_host = direct_host.strip()
    if direct_host and (
        re.search(r"\s", direct_host) or re.search(r"[/@?#]", direct_host)
    ):
        warn("invalid direct host; preserving installed direct-host configuration")
        direct_host = ""
    direct_allowed_host = direct_host.strip("[]")
    direct_url_host = host_for_url(direct_host)
    community_install = current.get("HFL_EDITION", "").strip().lower() == "community"
    allowed_hosts = (
        ["*"]
        if community_install
        else comma_values(
            current.get("DJANGO_ALLOWED_HOSTS", ""), exclude_wildcard=True
        )
    )
    csrf_origins = comma_values(current.get("CSRF_TRUSTED_ORIGINS", ""))
    cors_origins = comma_values(current.get("CORS_ALLOWED_ORIGINS", ""))
    if not community_install:
        append_unique(allowed_hosts, "localhost", "127.0.0.1", direct_allowed_host)
    append_unique(
        csrf_origins,
        "https://localhost:11443",
        "https://127.0.0.1:11443",
        f"https://{direct_url_host}:11443" if direct_url_host else "",
    )
    append_unique(
        cors_origins,
        "https://localhost:11443",
        "https://127.0.0.1:11443",
        f"https://{direct_url_host}:11443" if direct_url_host else "",
    )
    public_url = public_url.strip()
    if public_url:
        parsed = parse_public_origin(public_url)
        if parsed:
            public_origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
            if not community_install:
                append_unique(allowed_hosts, parsed.hostname or "")
            append_unique(csrf_origins, public_origin)
            append_unique(cors_origins, public_origin)
            updates.update(
                {
                    "FRONTEND_URL": public_origin,
                    "LENS_GATEWAY_BASE_URL": f"{public_origin}/sourcelens",
                }
            )
        else:
            warn(
                f"invalid public URL {public_url!r}; preserving installed URL configuration"
            )
    else:
        if os.environ.get("HFL_ONLINE_CHILD") == "1":
            info(
                "public URL was not specified; existing URL configuration remains unchanged"
            )
        else:
            warn("public URL is empty; preserving installed URL configuration")

    admin_public_url = admin_public_url.strip()
    if admin_public_url:
        parsed = parse_public_origin(admin_public_url)
        if parsed:
            admin_origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
            if not community_install:
                append_unique(allowed_hosts, parsed.hostname or "")
            append_unique(csrf_origins, admin_origin)
            append_unique(cors_origins, admin_origin)
            updates["HFL_ADMIN_PUBLIC_URL"] = admin_origin
        else:
            warn(
                f"invalid Admin Console public URL {admin_public_url!r}; "
                "preserving installed Admin Console URL"
            )

    updates["DJANGO_ALLOWED_HOSTS"] = ",".join(allowed_hosts)
    updates["CSRF_TRUSTED_ORIGINS"] = ",".join(csrf_origins)
    updates["CORS_ALLOWED_ORIGINS"] = ",".join(cors_origins)

    if validate_only:
        print("[runtime-config] Runtime configuration is valid")
        return

    updated = []
    seen = set()
    for line in lines:
        key = line.split("=", 1)[0] if "=" in line else ""
        if key in removals:
            continue
        if key in updates:
            value = updates[key]
            if key in {
                "EMAIL_HOST_PASSWORD",
                "GOOGLE_CLIENT_SECRET",
                "SENTRY_BACKEND_DSN",
                "SENTRY_FRONTEND_DSN",
            }:
                value = compose_env_value(value)
            updated.append(f"{key}={value}")
            seen.add(key)
        else:
            updated.append(line)
    for key, value in updates.items():
        if key not in seen:
            if key in {
                "EMAIL_HOST_PASSWORD",
                "GOOGLE_CLIENT_SECRET",
                "SENTRY_BACKEND_DSN",
                "SENTRY_FRONTEND_DSN",
            }:
                value = compose_env_value(value)
            updated.append(f"{key}={value}")
    atomic_write(env_path, updated)
    print("[runtime-config] Applied deployment configuration before service startup")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True, type=pathlib.Path)
    parser.add_argument("--direct-host", default="")
    parser.add_argument("--public-url", default="")
    parser.add_argument("--admin-public-url", default="")
    parser.add_argument("--runtime-env-file", type=pathlib.Path)
    parser.add_argument("--validate-only", action="store_true")
    arguments = parser.parse_args()
    apply_configuration(
        arguments.env_file,
        arguments.direct_host,
        arguments.public_url,
        arguments.admin_public_url,
        arguments.runtime_env_file,
        validate_only=arguments.validate_only,
    )


if __name__ == "__main__":
    main()
