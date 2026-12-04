"""Instance-level settings APIs for the OSS Admin Console essentials."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.configuration.models import GlobalConfig
from apps.configuration.selectors.interface import get_config, invalidate_config_cache
from apps.configuration.services.interface import delete_global_config
from apps.configuration.services.internal.registry import registry_by_key
from apps.configuration.services.internal.validation import validate_config_key
from apps.iam import conf as iam_conf
from apps.iam.services.turnstile_allowlist import normalize_allowlist
from apps.iam.config import (
    get_login_verification_code_minutes,
    get_password_reset_timeout_minutes,
    get_password_reset_verification_code_minutes,
    get_registration_token_expiry_minutes,
    get_registration_verification_code_minutes,
)
from apps.insight import conf as insight_conf
from apps.instance_settings.permissions import HasPlatformPermission
from apps.instance_settings.services.external_access import (
    configured_external_access_url,
    deployment_external_access_url,
    effective_external_access_url,
    external_access_source,
    has_external_access_runtime_override,
    normalize_external_access_url,
    set_external_access_url,
    suggested_external_access_url,
)
from apps.instance_settings.services.product_website import (
    configured_product_website_url,
    default_product_website_url,
    normalize_product_website_url,
    set_product_website_url,
)
from common.platform_audit import write_platform_audit_log
from common.extension_spi import get_repository_provider
from common.platform_authz import (
    AI_ENGINE_AI_MODELS_MANAGE,
    AI_ENGINE_AI_MODELS_VIEW,
    PLATFORM_AUTHENTICATION_MANAGE,
    PLATFORM_EMAIL_SERVICE_MANAGE,
    PLATFORM_EXTERNAL_ACCESS_MANAGE,
    PLATFORM_RUNTIME_ENVIRONMENT_MANAGE,
)
from apps.lens_bridge import deploy as lens_deploy
from apps.configuration.services import runtime_settings as runtime_settings_svc
from apps.configuration.services.runtime_settings import (
    KEY_AI_AZURE_BASE,
    KEY_AI_LANGFUSE_BASE,
    KEY_AI_LANGFUSE_ENABLED,
    KEY_AI_OPENAI_BASE,
    KEY_EMAIL_BACKEND,
    KEY_EMAIL_FROM,
    KEY_EMAIL_HOST,
    KEY_EMAIL_HOST_USER,
    KEY_EMAIL_PORT,
    KEY_EMAIL_USE_SSL,
    KEY_EMAIL_USE_TLS,
    KEY_IDENTITY_EMAIL_SIGNUP,
    KEY_IDENTITY_ENTERPRISE_REGISTRATION,
    KEY_IDENTITY_PERSONAL_REGISTRATION,
    KEY_IDENTITY_PASSWORD_LOGIN,
    KEY_IDENTITY_EMAIL_CODE_LOGIN,
    KEY_IDENTITY_GOOGLE_CLIENT_ID,
    KEY_IDENTITY_GOOGLE_OAUTH,
    KEY_IDENTITY_OPS_CIDRS,
    KEY_IDENTITY_PLATFORM_OPS,
    KEY_IDENTITY_TURNSTILE_ENABLED,
    KEY_IDENTITY_TURNSTILE_SITE,
    KEY_IDENTITY_TURNSTILE_IP_ALLOWLIST,
    SECRET_KEY_AZURE,
    SECRET_KEY_EMAIL_PASSWORD,
    SECRET_KEY_GEMINI,
    SECRET_KEY_GOOGLE,
    SECRET_KEY_LANGFUSE_PUBLIC,
    SECRET_KEY_LANGFUSE_SECRET,
    SECRET_KEY_OPENAI,
    SECRET_KEY_TURNSTILE,
    SMTP_EMAIL_BACKEND,
    clear_email_runtime_settings,
    clear_identity_runtime_settings,
    email_code_login_enabled,
    email_connection_kwargs,
    email_delivery_configured,
    email_signup_enabled,
    enterprise_registration_enabled,
    gemini_api_key,
    get_source,
    google_client_id,
    google_client_secret,
    google_oauth_enabled,
    has_identity_runtime_override,
    mask_secret,
    openai_api_base,
    openai_api_key,
    password_reset_available,
    personal_registration_enabled,
    password_login_enabled,
    platform_ops_allowed_cidrs,
    platform_ops_enabled,
    secret_configured,
    set_bool,
    set_str_list,
    set_value,
    sync_google_social_app,
    turnstile_enabled,
    turnstile_ip_allowlist,
    turnstile_secret_key,
    turnstile_site_key,
    validate_email_connection_config,
)
from apps.configuration.services.runtime_settings import (
    azure_openai_api_base as runtime_azure_base,
)
from apps.configuration.services.runtime_settings import (
    azure_openai_api_key as runtime_azure_key,
)
from apps.configuration.services.runtime_settings import (
    langfuse_base_url,
    langfuse_enabled,
    langfuse_public_key,
    langfuse_secret_key,
)
from apps.storage import conf as storage_conf
from common.deploy.site import tenant_public_url

logger = logging.getLogger(__name__)


def _audit(request, action: str, details: dict | None = None) -> None:
    write_platform_audit_log(
        request=request,
        action=action,
        target_type="platform_settings",
        target_id=action,
        details=details or {},
    )


def _google_redirect_uri() -> str:
    return f"{tenant_public_url()}/accounts/google/login/callback/"


class PlatformOpsSettingsEmailView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_EMAIL_SERVICE_MANAGE)]

    def get(self, request):
        cfg = email_connection_kwargs()
        return Response(
            {
                "enterprise_identity_enabled": (
                    runtime_settings_svc.enterprise_identity_enabled()
                ),
                "backend": cfg["backend"],
                "host": cfg["host"],
                "port": cfg["port"],
                "use_tls": cfg["use_tls"],
                "use_ssl": cfg["use_ssl"],
                "host_user": cfg["username"],
                "password_configured": bool(cfg["password"]),
                "password_hint": mask_secret(cfg["password"]) if cfg["password"] else "",
                "from_email": cfg["from_email"],
                "delivery_configured": not bool(cfg["configuration_error"]),
                "configuration_error": cfg["configuration_error"],
                "managed_by_deployment": cfg["managed_by_deployment"],
                "has_runtime_override": cfg["has_runtime_override"],
                "source": cfg["source"],
                "sources": {
                    "host": cfg["source"],
                    "from_email": cfg["source"],
                },
            }
        )

    def patch(self, request):
        # SMTP console is an enterprise identity surface (signup / reset / codes).
        if not runtime_settings_svc.enterprise_identity_enabled():
            return Response(
                {
                    "detail": (
                        "Outbound email settings require the platform extension."
                    ),
                    "code": "IDENTITY_EXTENSION_REQUIRED",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        data = request.data or {}
        if bool(data.get("clear_runtime")):
            clear_email_runtime_settings(user=request.user)
            _audit(request, "platform_settings.email.clear_runtime")
            return self.get(request)
        current = email_connection_kwargs()
        try:
            # Console always configures SMTP; Django backend class is not operator-facing.
            candidate = {
                "backend": SMTP_EMAIL_BACKEND,
                "host": str(data.get("host", current["host"]) or ""),
                "port": int(data.get("port", current["port"])),
                "use_tls": bool(data.get("use_tls", current["use_tls"])),
                "use_ssl": bool(data.get("use_ssl", current["use_ssl"])),
                "username": str(data.get("host_user", current["username"]) or ""),
                "password": str(data.get("password", current["password"]) or ""),
                "from_email": str(data.get("from_email", current["from_email"]) or ""),
            }
        except (TypeError, ValueError):
            return Response(
                {"detail": "SMTP port must be an integer between 1 and 65535."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        configuration_error = validate_email_connection_config(candidate)
        if configuration_error:
            return Response(
                {"detail": configuration_error, "code": "EMAIL_CONFIGURATION_INVALID"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        set_value(key=KEY_EMAIL_BACKEND, value=SMTP_EMAIL_BACKEND, user=request.user)
        mapping = {
            "host": KEY_EMAIL_HOST,
            "host_user": KEY_EMAIL_HOST_USER,
            "from_email": KEY_EMAIL_FROM,
        }
        for field, key in mapping.items():
            if field in data:
                set_value(key=key, value=str(data[field] or ""), user=request.user)
        if "port" in data:
            set_value(key=KEY_EMAIL_PORT, value=str(int(data["port"])), user=request.user)
        if "use_tls" in data:
            set_bool(KEY_EMAIL_USE_TLS, bool(data["use_tls"]), user=request.user)
        if "use_ssl" in data:
            set_bool(KEY_EMAIL_USE_SSL, bool(data["use_ssl"]), user=request.user)
        if "password" in data and str(data["password"] or "").strip():
            set_value(key=SECRET_KEY_EMAIL_PASSWORD, secret=str(data["password"]), user=request.user)
        _audit(request, "platform_settings.email.update")
        return self.get(request)


class PlatformOpsSettingsEmailTestView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_EMAIL_SERVICE_MANAGE)]

    def post(self, request):
        if not runtime_settings_svc.enterprise_identity_enabled():
            return Response(
                {
                    "detail": (
                        "Outbound email settings require the platform extension."
                    ),
                    "code": "IDENTITY_EXTENSION_REQUIRED",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        recipient = str((request.data or {}).get("recipient") or request.user.email or "").strip()
        if not recipient:
            return Response({"detail": "recipient is required"}, status=status.HTTP_400_BAD_REQUEST)
        cfg = email_connection_kwargs()
        if cfg["configuration_error"]:
            return Response(
                {
                    "ok": False,
                    "error": "Email delivery is not configured.",
                    "code": "EMAIL_SERVICE_UNAVAILABLE",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        try:
            connection = get_connection(
                backend=cfg["backend"],
                host=cfg["host"] or None,
                port=cfg["port"] or None,
                username=cfg["username"] or None,
                password=cfg["password"] or None,
                use_tls=cfg["use_tls"],
                use_ssl=cfg["use_ssl"],
            )
            EmailMessage(
                subject="HyperFileLens test email",
                body="This is a test email from Admin Console platform settings.",
                from_email=cfg["from_email"],
                to=[recipient],
                connection=connection,
            ).send()
        except Exception as exc:
            logger.warning("platform email test failed: %s", exc, exc_info=True)
            return Response(
                {
                    "ok": False,
                    "error": "Email service is temporarily unavailable.",
                    "code": "EMAIL_SERVICE_UNAVAILABLE",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        _audit(request, "platform_settings.email.test", {"recipient": recipient})
        return Response({"ok": True, "recipient": recipient})


_EE_IDENTITY_PATCH_FIELDS = frozenset(
    {
        "email_signup_enabled",
        "enterprise_registration_enabled",
        "personal_registration_enabled",
        "email_code_login_enabled",
        "google_oauth_enabled",
        "google_client_id",
        "google_client_secret",
        "turnstile_enabled",
        "turnstile_site_key",
        "turnstile_secret_key",
        "turnstile_ip_allowlist",
        "iam",
    }
)

_IDENTITY_IAM_GLOBAL_KEYS = (
    iam_conf.CONFIG_KEY_REGISTRATION_CODE_MINUTES,
    iam_conf.CONFIG_KEY_REGISTRATION_TOKEN_EXPIRY_MINUTES,
    iam_conf.CONFIG_KEY_REGISTRATION_TOKEN_EXPIRY_HOURS,
    iam_conf.CONFIG_KEY_PASSWORD_RESET_CODE_MINUTES,
    iam_conf.CONFIG_KEY_LOGIN_CODE_MINUTES,
    iam_conf.CONFIG_KEY_PASSWORD_RESET_TIMEOUT_MINUTES,
    iam_conf.CONFIG_KEY_PASSWORD_RESET_TIMEOUT,
)


def _identity_has_runtime_override() -> bool:
    """Whether Console Runtime overrides exist for identity or IAM timeouts."""
    if has_identity_runtime_override():
        return True
    return GlobalConfig.objects.filter(
        key__in=_IDENTITY_IAM_GLOBAL_KEYS,
        scope=GlobalConfig.Scope.GLOBAL,
        tenant_key="",
        is_active=True,
    ).exists()


def _clear_identity_iam_global_overrides() -> None:
    for key in _IDENTITY_IAM_GLOBAL_KEYS:
        delete_global_config(key=key)


def _identity_patch_requires_extension(data: dict) -> bool:
    """Return whether this PATCH body touches enterprise identity settings.

    An empty ``iam`` object is ignored so Community clients can still update
    Admin Console / CIDR controls without triggering the extension gate.
    """
    for field in _EE_IDENTITY_PATCH_FIELDS:
        if field not in data:
            continue
        if field == "iam":
            iam = data.get("iam")
            if isinstance(iam, dict) and iam:
                return True
            continue
        return True
    return False


class PlatformOpsSettingsIdentityView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_AUTHENTICATION_MANAGE)]

    def get(self, request):
        identity_enabled = runtime_settings_svc.enterprise_identity_enabled()
        return Response(
            {
                "enterprise_identity_enabled": identity_enabled,
                "email_signup_enabled": email_signup_enabled(),
                "enterprise_registration_enabled": enterprise_registration_enabled(),
                "personal_registration_enabled": personal_registration_enabled(),
                "password_login_enabled": password_login_enabled(),
                "email_code_login_enabled": email_code_login_enabled(),
                "platform_ops_enabled": platform_ops_enabled(),
                "platform_ops_allowed_cidrs": platform_ops_allowed_cidrs(),
                "platform_ops_source": get_source(
                    KEY_IDENTITY_PLATFORM_OPS,
                    env_name="HFL_PLATFORM_OPS_ENABLED",
                    settings_attr="HFL_PLATFORM_OPS_ENABLED",
                ),
                "turnstile_enabled": turnstile_enabled() if identity_enabled else False,
                "turnstile_source": get_source(
                    KEY_IDENTITY_TURNSTILE_ENABLED,
                    env_name="TURNSTILE_ENABLED",
                    settings_attr="TURNSTILE_ENABLED",
                ) if identity_enabled else "extension",
                "turnstile_site_key": turnstile_site_key() if identity_enabled else "",
                "turnstile_ip_allowlist": turnstile_ip_allowlist(),
                "turnstile_secret_configured": (
                    secret_configured(
                        SECRET_KEY_TURNSTILE,
                        env_name="TURNSTILE_SECRET_KEY",
                        settings_attr="TURNSTILE_SECRET_KEY",
                    )
                    if identity_enabled
                    else False
                ),
                "google_client_id": google_client_id() if identity_enabled else "",
                "google_client_secret_configured": (
                    secret_configured(
                        SECRET_KEY_GOOGLE,
                        env_name="GOOGLE_CLIENT_SECRET",
                        settings_attr="GOOGLE_CLIENT_SECRET",
                    )
                    if identity_enabled
                    else False
                ),
                "google_oauth_enabled": google_oauth_enabled(),
                "google_oauth_redirect_uri": _google_redirect_uri(),
                "has_runtime_override": _identity_has_runtime_override(),
                "iam": {
                    "registration_verification_code_minutes": get_registration_verification_code_minutes(),
                    "registration_token_expiry_minutes": get_registration_token_expiry_minutes(),
                    "password_reset_verification_code_minutes": get_password_reset_verification_code_minutes(),
                    "login_verification_code_minutes": get_login_verification_code_minutes(),
                    "password_reset_timeout_minutes": get_password_reset_timeout_minutes(),
                },
            }
        )

    @transaction.atomic
    def patch(self, request):
        data = request.data or {}
        if bool(data.get("clear_runtime")):
            clear_identity_runtime_settings(user=request.user)
            _clear_identity_iam_global_overrides()
            sync_google_social_app()
            _audit(request, "platform_settings.identity.clear_runtime")
            return self.get(request)
        if _identity_patch_requires_extension(data):
            if not runtime_settings_svc.enterprise_identity_enabled():
                return Response(
                    {
                        "detail": (
                            "Self-serve identity settings require the platform extension."
                        ),
                        "code": "IDENTITY_EXTENSION_REQUIRED",
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
        # Validate prospective credentials before writes. Empty secret retains
        # the saved key; missing keys never silently disable an enabled policy.
        if "turnstile_enabled" in data and not isinstance(data["turnstile_enabled"], bool):
            return Response(
                {"detail": "turnstile_enabled must be a boolean."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        for field in ("turnstile_site_key", "turnstile_secret_key"):
            if field in data and data[field] is not None and not isinstance(data[field], str):
                return Response(
                    {"detail": f"{field} must be a string."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if {"turnstile_enabled", "turnstile_site_key", "turnstile_secret_key"}.intersection(data):
            enabled = data.get("turnstile_enabled", turnstile_enabled())
            if enabled:
                site = (
                    str(data["turnstile_site_key"] or "").strip()
                    if "turnstile_site_key" in data else turnstile_site_key()
                )
                secret = str(data.get("turnstile_secret_key") or "").strip() or turnstile_secret_key()
                if not site or not secret:
                    return Response(
                        {
                            "detail": "Configure both Site Key and Secret Key before enabling Cloudflare Turnstile.",
                            "code": "TURNSTILE_KEYS_REQUIRED",
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
        allowlist = None
        if "turnstile_ip_allowlist" in data:
            try:
                allowlist = normalize_allowlist(data["turnstile_ip_allowlist"])
            except ValueError as exc:
                return Response(
                    {"detail": str(exc), "turnstile_ip_allowlist": [str(exc)]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if "platform_ops_enabled" in data:
            # Deployment may set the initial value; Console Runtime may still
            # override. Disabling requires an explicit confirmation token.
            if platform_ops_enabled() and not bool(data["platform_ops_enabled"]):
                if str(data.get("confirm_disable") or "") != "DISABLE":
                    return Response(
                        {
                            "detail": "Type DISABLE to confirm turning off Admin Console access.",
                            "code": "PLATFORM_OPS_DISABLE_CONFIRMATION_REQUIRED",
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
        sign_in_fields = {
            "password_login_enabled",
            "email_code_login_enabled",
            "google_oauth_enabled",
            "google_client_id",
            "google_client_secret",
        }
        for field in (
            "password_login_enabled",
            "email_code_login_enabled",
            "google_oauth_enabled",
        ):
            if field in data and not isinstance(data[field], bool):
                return Response(
                    {"detail": f"{field} must be a boolean."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if sign_in_fields.intersection(data) and not data.get(
            "password_login_enabled", password_login_enabled()
        ):
            identity_enabled = runtime_settings_svc.enterprise_identity_enabled()
            email_code_available = bool(
                identity_enabled
                and data.get("email_code_login_enabled", email_code_login_enabled())
                and email_delivery_configured()
            )
            prospective_google_id = (
                str(data["google_client_id"] or "").strip()
                if "google_client_id" in data else google_client_id()
            )
            # An empty submitted secret preserves the installed secret.
            prospective_google_secret = (
                str(data.get("google_client_secret") or "").strip()
                or google_client_secret()
            )
            google_available = bool(
                identity_enabled
                and data.get("google_oauth_enabled", google_oauth_enabled())
                and prospective_google_id
                and prospective_google_secret
            )
            if not (email_code_available or google_available):
                return Response(
                    {
                        "detail": (
                            "Keep Password Sign-In enabled until another "
                            "tenant sign-in method is configured."
                        ),
                        "code": "TENANT_SIGN_IN_METHOD_REQUIRED",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        bool_map = {
            "email_signup_enabled": KEY_IDENTITY_EMAIL_SIGNUP,
            "enterprise_registration_enabled": KEY_IDENTITY_ENTERPRISE_REGISTRATION,
            "personal_registration_enabled": KEY_IDENTITY_PERSONAL_REGISTRATION,
            "password_login_enabled": KEY_IDENTITY_PASSWORD_LOGIN,
            "email_code_login_enabled": KEY_IDENTITY_EMAIL_CODE_LOGIN,
            "google_oauth_enabled": KEY_IDENTITY_GOOGLE_OAUTH,
            "turnstile_enabled": KEY_IDENTITY_TURNSTILE_ENABLED,
            "platform_ops_enabled": KEY_IDENTITY_PLATFORM_OPS,
        }
        for field, key in bool_map.items():
            if field in data:
                set_bool(key, bool(data[field]), user=request.user)
        if "platform_ops_allowed_cidrs" in data:
            cidrs = data["platform_ops_allowed_cidrs"]
            if isinstance(cidrs, str):
                cidrs = [part.strip() for part in cidrs.split(",") if part.strip()]
            set_str_list(KEY_IDENTITY_OPS_CIDRS, list(cidrs or []), user=request.user)
        if "turnstile_site_key" in data:
            set_value(key=KEY_IDENTITY_TURNSTILE_SITE, value=str(data["turnstile_site_key"] or ""), user=request.user)
        if allowlist is not None:
            set_str_list(
                KEY_IDENTITY_TURNSTILE_IP_ALLOWLIST, allowlist, user=request.user,
            )
        if "turnstile_secret_key" in data and str(data["turnstile_secret_key"] or "").strip():
            set_value(key=SECRET_KEY_TURNSTILE, secret=str(data["turnstile_secret_key"]), user=request.user)
        if "google_client_id" in data:
            set_value(key=KEY_IDENTITY_GOOGLE_CLIENT_ID, value=str(data["google_client_id"] or ""), user=request.user)
        if "google_client_secret" in data and str(data["google_client_secret"] or "").strip():
            set_value(key=SECRET_KEY_GOOGLE, secret=str(data["google_client_secret"]), user=request.user)

        iam = data.get("iam") or {}
        if isinstance(iam, dict):
            self._patch_iam_global(iam, user=request.user)

        sync_google_social_app()
        _audit(request, "platform_settings.identity.update")
        return self.get(request)

    def _patch_iam_global(self, iam: dict, *, user) -> None:
        specs = {
            "registration_verification_code_minutes": (
                iam_conf.CONFIG_KEY_REGISTRATION_CODE_MINUTES,
                GlobalConfig.ValueType.NUMBER,
                iam_conf.DEFAULT_REGISTRATION_VERIFICATION_CODE_MINUTES,
            ),
            "registration_token_expiry_minutes": (
                iam_conf.CONFIG_KEY_REGISTRATION_TOKEN_EXPIRY_MINUTES,
                GlobalConfig.ValueType.NUMBER,
                iam_conf.DEFAULT_REGISTRATION_TOKEN_EXPIRY_MINUTES,
            ),
            "password_reset_verification_code_minutes": (
                iam_conf.CONFIG_KEY_PASSWORD_RESET_CODE_MINUTES,
                GlobalConfig.ValueType.NUMBER,
                iam_conf.DEFAULT_PASSWORD_RESET_VERIFICATION_CODE_MINUTES,
            ),
            "login_verification_code_minutes": (
                iam_conf.CONFIG_KEY_LOGIN_CODE_MINUTES,
                GlobalConfig.ValueType.NUMBER,
                iam_conf.DEFAULT_LOGIN_VERIFICATION_CODE_MINUTES,
            ),
            "password_reset_timeout_minutes": (
                iam_conf.CONFIG_KEY_PASSWORD_RESET_TIMEOUT_MINUTES,
                GlobalConfig.ValueType.NUMBER,
                iam_conf.DEFAULT_PASSWORD_RESET_TIMEOUT_MINUTES,
            ),
        }
        for field, (key, value_type, default) in specs.items():
            if field not in iam:
                continue
            value = iam[field]
            validate_config_key(key)
            registry = registry_by_key().get(key)
            GlobalConfig.objects.update_or_create(
                key=key,
                scope=GlobalConfig.Scope.GLOBAL,
                tenant_key="",
                defaults={
                    "value": value,
                    "value_type": value_type,
                    "category": registry.category if registry else "iam",
                    "description": registry.description if registry else "",
                    "is_active": True,
                    "updated_by": user,
                    "created_by": user,
                },
            )
            invalidate_config_cache(key=key, tenant_key="", scope="global")
            # Drop legacy unit keys so resolution stays on the minutes rows.
            if field == "registration_token_expiry_minutes":
                delete_global_config(key=iam_conf.CONFIG_KEY_REGISTRATION_TOKEN_EXPIRY_HOURS)
            elif field == "password_reset_timeout_minutes":
                delete_global_config(key=iam_conf.CONFIG_KEY_PASSWORD_RESET_TIMEOUT)


class PlatformOpsSettingsAiView(APIView):
    def get_permissions(self):
        action = (
            AI_ENGINE_AI_MODELS_VIEW
            if self.request.method in {"GET", "HEAD", "OPTIONS"}
            else AI_ENGINE_AI_MODELS_MANAGE
        )
        return [HasPlatformPermission.for_actions(action)()]

    def get(self, request):
        return Response(
            {
                "openai_api_key_configured": bool(openai_api_key()),
                "openai_api_key_hint": mask_secret(openai_api_key() or ""),
                "openai_api_base": openai_api_base(),
                "azure_openai_api_key_configured": bool(runtime_azure_key()),
                "azure_openai_api_key_hint": mask_secret(runtime_azure_key() or ""),
                "azure_openai_api_base": runtime_azure_base() or "",
                "gemini_api_key_configured": bool(gemini_api_key()),
                "gemini_api_key_hint": mask_secret(gemini_api_key() or ""),
                "langfuse_enabled": langfuse_enabled(),
                "langfuse_public_key_configured": bool(langfuse_public_key()),
                "langfuse_secret_key_configured": bool(langfuse_secret_key()),
                "langfuse_base_url": langfuse_base_url(),
                "llm": {
                    "provider": get_config(
                        insight_conf.CONFIG_KEY_LLM_PROVIDER,
                        default=insight_conf.DEFAULT_LLM_PROVIDER,
                    ),
                    "output_language": get_config(
                        insight_conf.CONFIG_KEY_LLM_OUTPUT_LANGUAGE,
                        default=insight_conf.DEFAULT_LLM_OUTPUT_LANGUAGE,
                    ),
                    "openai_model": get_config(
                        insight_conf.CONFIG_KEY_OPENAI_MODEL,
                        default=insight_conf.DEFAULT_OPENAI_MODEL,
                    ),
                },
            }
        )

    def patch(self, request):
        data = request.data or {}
        secret_fields = {
            "openai_api_key": SECRET_KEY_OPENAI,
            "azure_openai_api_key": SECRET_KEY_AZURE,
            "gemini_api_key": SECRET_KEY_GEMINI,
            "langfuse_public_key": SECRET_KEY_LANGFUSE_PUBLIC,
            "langfuse_secret_key": SECRET_KEY_LANGFUSE_SECRET,
        }
        for field, key in secret_fields.items():
            if field in data and str(data[field] or "").strip():
                set_value(key=key, secret=str(data[field]), user=request.user)
        if "openai_api_base" in data:
            set_value(key=KEY_AI_OPENAI_BASE, value=str(data["openai_api_base"] or ""), user=request.user)
        if "azure_openai_api_base" in data:
            set_value(key=KEY_AI_AZURE_BASE, value=str(data["azure_openai_api_base"] or ""), user=request.user)
        if "langfuse_base_url" in data:
            set_value(key=KEY_AI_LANGFUSE_BASE, value=str(data["langfuse_base_url"] or ""), user=request.user)
        if "langfuse_enabled" in data:
            set_bool(KEY_AI_LANGFUSE_ENABLED, bool(data["langfuse_enabled"]), user=request.user)

        llm = data.get("llm") or {}
        if isinstance(llm, dict):
            self._patch_llm_global(llm, user=request.user)

        _audit(request, "platform_settings.ai.update")
        return self.get(request)

    def _patch_llm_global(self, llm: dict, *, user) -> None:
        mapping = {
            "provider": (insight_conf.CONFIG_KEY_LLM_PROVIDER, GlobalConfig.ValueType.STRING),
            "output_language": (insight_conf.CONFIG_KEY_LLM_OUTPUT_LANGUAGE, GlobalConfig.ValueType.STRING),
            "openai_model": (insight_conf.CONFIG_KEY_OPENAI_MODEL, GlobalConfig.ValueType.STRING),
        }
        for field, (key, value_type) in mapping.items():
            if field not in llm:
                continue
            registry = registry_by_key().get(key)
            GlobalConfig.objects.update_or_create(
                key=key,
                scope=GlobalConfig.Scope.GLOBAL,
                tenant_key="",
                defaults={
                    "value": llm[field],
                    "value_type": value_type,
                    "category": registry.category if registry else "insight",
                    "description": registry.description if registry else "",
                    "is_active": True,
                    "updated_by": user,
                    "created_by": user,
                },
            )
            invalidate_config_cache(key=key, tenant_key="", scope="global")


class PlatformOpsSettingsAiTestView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(AI_ENGINE_AI_MODELS_MANAGE)]

    def post(self, request):
        key = openai_api_key() or runtime_azure_key() or gemini_api_key()
        if not key:
            return Response({"ok": False, "error": "No API key configured"}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"ok": True, "message": "API key is configured"})


class PlatformOpsSettingsDefaultsView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_RUNTIME_ENVIRONMENT_MANAGE)]

    def get(self, request):
        retention_default = get_config(storage_conf.CONFIG_KEY_RETENTION, default={})
        filters_default = get_config(storage_conf.CONFIG_KEY_FILTERS, default={})
        return Response(
            {
                "retention_default": retention_default,
                "filters_default": filters_default,
            }
        )

    def patch(self, request):
        data = request.data or {}
        if "retention_default" in data:
            self._upsert_object(storage_conf.CONFIG_KEY_RETENTION, data["retention_default"], user=request.user)
        if "filters_default" in data:
            self._upsert_object(storage_conf.CONFIG_KEY_FILTERS, data["filters_default"], user=request.user)
        _audit(request, "platform_settings.defaults.update")
        return self.get(request)

    def _upsert_object(self, key: str, value, *, user) -> None:
        registry = registry_by_key().get(key)
        GlobalConfig.objects.update_or_create(
            key=key,
            scope=GlobalConfig.Scope.GLOBAL,
            tenant_key="",
            defaults={
                "value": value,
                "value_type": GlobalConfig.ValueType.OBJECT,
                "category": registry.category if registry else "backup",
                "description": registry.description if registry else "",
                "is_active": True,
                "updated_by": user,
                "created_by": user,
            },
        )
        invalidate_config_cache(key=key, tenant_key="", scope="global")


def _connection_compatibility_payload() -> dict:
    if get_repository_provider() is None:
        return {}
    return {
        "aliyun_sts_proxy_compatibility_enabled": (
            runtime_settings_svc.aliyun_sts_proxy_compatibility_enabled()
        ),
    }


def _save_connection_compatibility(request, enabled: bool) -> None:
    """Persist and audit the switch within the caller's settings transaction."""
    from apps.configuration.models.platform_runtime_setting import PlatformRuntimeSetting

    key = runtime_settings_svc.KEY_ALIYUN_STS_PROXY_COMPATIBILITY
    with transaction.atomic():
        PlatformRuntimeSetting.objects.get_or_create(key=key, defaults={"value_text": "false"})
        PlatformRuntimeSetting.objects.select_for_update().get(key=key)
        previous = runtime_settings_svc.aliyun_sts_proxy_compatibility_enabled()
        runtime_settings_svc.set_bool(key, enabled, user=request.user)
        write_platform_audit_log(
            request=request,
            action="platform_settings.compatibility.update",
            target_type="platform_runtime_setting",
            target_id=key,
            details={"previous": previous, "enabled": enabled},
        )


class PlatformOpsSettingsConnectionCompatibilityView(APIView):
    """Legacy endpoint for outbound compatibility controls under External Access."""

    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_EXTERNAL_ACCESS_MANAGE)]

    def get(self, request):
        if get_repository_provider() is None:
            return Response({"detail": "The platform extension is required."}, status=403)
        return Response({"compatibility": _connection_compatibility_payload()})

    def patch(self, request):
        if get_repository_provider() is None:
            return Response({"detail": "The platform extension is required."}, status=403)
        field = "aliyun_sts_proxy_compatibility_enabled"
        data = request.data
        if not isinstance(data, dict) or set(data) != {field} or not isinstance(data[field], bool):
            return Response(
                {"detail": f"Provide only {field} as a boolean."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        _save_connection_compatibility(request, data[field])
        return self.get(request)


class PlatformOpsSettingsEnvironmentView(APIView):
    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_RUNTIME_ENVIRONMENT_MANAGE)]

    def get(self, request):
        from apps.instance_settings.services.environment_payload import (
            deploy_profile_staff_payload,
            probe_nginx,
            probe_platform_data_gateway,
            probe_web,
            system_health_payload,
        )
        from apps.instance_settings.services.sourcelens_runtime import sourcelens_health_payload

        cfg = email_connection_kwargs()
        identity_enabled = runtime_settings_svc.enterprise_identity_enabled()
        health = system_health_payload()
        lens = sourcelens_health_payload(timeout=2)
        health["sourcelens"] = {
            "status": lens["runtime_monitor"]["status"],
            "configured": bool(lens.get("configured")),
            "reachable": bool(lens.get("reachable")),
            "authenticated": bool(lens.get("authenticated")),
            "business_ready": bool(lens.get("business_ready")),
            "warning": lens.get("warning") or "",
            "base_url": lens.get("base_url") or lens_deploy.lens_base_url(),
            "mode": lens_deploy.sourcelens_mode(),
            "version": lens_deploy.sourcelens_version(),
            "console_url": lens_deploy.sourcelens_console_url(),
            "runtime_monitor": lens["runtime_monitor"],
        }
        health["nginx"] = probe_nginx()
        health["web"] = probe_web()
        gateway_url = (lens_deploy.lens_gateway_base_url() or "").strip()
        gateway = {
            "status": "unknown",
            "configured": bool(gateway_url),
            "reachable": False,
            "base_url": gateway_url,
            "warning": "",
        }
        if gateway_url:
            try:
                import requests
                from urllib.parse import urljoin

                response = requests.get(
                    urljoin(gateway_url.rstrip("/") + "/", "health"),
                    timeout=2,
                )
                gateway["reachable"] = response.status_code == 200
                gateway["status"] = "ok" if gateway["reachable"] else "degraded"
                if not gateway["reachable"]:
                    gateway["warning"] = "Hosted data gateway health check failed."
            except Exception as exc:  # noqa: BLE001 - surface probe failure
                gateway["status"] = "degraded"
                gateway["warning"] = f"Hosted data gateway unreachable ({type(exc).__name__})."
        health["gateway"] = gateway
        data_gateway = probe_platform_data_gateway(
            source_lens_status=lens.get("status", ""),
        )
        data_gateway["endpoint"] = gateway_url
        data_gateway["endpoint_reachable"] = bool(gateway.get("reachable"))
        health["data_gateway"] = data_gateway
        return Response(
            {
                "app_version": deploy_profile_staff_payload().get("app_version"),
                "agent_version": deploy_profile_staff_payload().get("agent_version"),
                "django_debug": deploy_profile_staff_payload().get("django_debug"),
                "edition": os.getenv("HFL_EDITION", "community"),
                "effective": {
                    "tenant_public_url": tenant_public_url(),
                    "email_signup_enabled": email_signup_enabled(),
                    "enterprise_registration_enabled": enterprise_registration_enabled(),
                    "personal_registration_enabled": personal_registration_enabled(),
                    "password_login_enabled": password_login_enabled(),
                    "email_code_login_enabled": email_code_login_enabled(),
                    "password_reset_available": password_reset_available(),
                    "platform_ops_enabled": platform_ops_enabled(),
                    "turnstile_enabled": (
                        turnstile_enabled() if identity_enabled else False
                    ),
                    "google_oauth_enabled": google_oauth_enabled(),
                    "email_host_configured": bool(cfg["host"]),
                    "email_password_configured": bool(cfg["password"]),
                    "openai_configured": bool(openai_api_key()),
                },
                "sources": {
                    "email_signup_enabled": get_source(
                        KEY_IDENTITY_EMAIL_SIGNUP,
                        env_name="HFL_EMAIL_SIGNUP_ENABLED",
                        settings_attr="HFL_EMAIL_SIGNUP_ENABLED",
                    ),
                    "enterprise_registration_enabled": get_source(
                        KEY_IDENTITY_ENTERPRISE_REGISTRATION,
                        env_name="HFL_ENTERPRISE_REGISTRATION_ENABLED",
                        settings_attr="HFL_ENTERPRISE_REGISTRATION_ENABLED",
                    ),
                    "personal_registration_enabled": get_source(
                        KEY_IDENTITY_PERSONAL_REGISTRATION,
                        env_name="HFL_PERSONAL_REGISTRATION_ENABLED",
                        settings_attr="HFL_PERSONAL_REGISTRATION_ENABLED",
                    ),
                    "password_login_enabled": get_source(
                        KEY_IDENTITY_PASSWORD_LOGIN,
                        env_name="HFL_PASSWORD_LOGIN_ENABLED",
                        settings_attr="HFL_PASSWORD_LOGIN_ENABLED",
                    ),
                    "email_code_login_enabled": get_source(
                        KEY_IDENTITY_EMAIL_CODE_LOGIN,
                        env_name="HFL_EMAIL_CODE_LOGIN_ENABLED",
                        settings_attr="HFL_EMAIL_CODE_LOGIN_ENABLED",
                    ),
                    "google_oauth_enabled": get_source(
                        KEY_IDENTITY_GOOGLE_OAUTH,
                        env_name="HFL_GOOGLE_OAUTH_ENABLED",
                        settings_attr="HFL_GOOGLE_OAUTH_ENABLED",
                    ),
                    "turnstile_enabled": get_source(
                        KEY_IDENTITY_TURNSTILE_ENABLED,
                        env_name="TURNSTILE_ENABLED",
                        settings_attr="TURNSTILE_ENABLED",
                    ) if identity_enabled else "extension",
                    "email_host": cfg["source"],
                },
                "health": health,
            }
        )


class PlatformOpsSettingsIntegrationsView(APIView):
    """Show deployment-managed service connections in Runtime Environment."""

    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_RUNTIME_ENVIRONMENT_MANAGE)]

    def get(self, request):
        from apps.instance_settings.services.sourcelens_runtime import sourcelens_health_payload

        health = sourcelens_health_payload(timeout=3)
        checked_at = health["runtime_monitor"]["checked_at"]
        return Response(
            {
                "integrations": [
                    {
                        "key": "sourcelens",
                        "name": "SourceLens",
                        "category": "AI and data services",
                        "mode": lens_deploy.sourcelens_mode(),
                        "version": lens_deploy.sourcelens_version(),
                        "base_url": lens_deploy.lens_base_url(),
                        "gateway_base_url": lens_deploy.lens_gateway_base_url(),
                        "console_url": lens_deploy.sourcelens_console_url(),
                        "configured": bool(health.get("configured")),
                        "reachable": bool(health.get("reachable")),
                        "authenticated": bool(health.get("authenticated")),
                        "business_ready": bool(health.get("business_ready")),
                        "status": health["runtime_monitor"]["status"],
                        "warning": health.get("warning", ""),
                        "managed_by": "deployment",
                        "checked_at": checked_at,
                        "runtime_monitor": health["runtime_monitor"],
                    }
                ]
            }
        )


class PlatformOpsSettingsExternalAccessView(APIView):
    """Save External Access addresses and supported compatibility settings together."""

    permission_classes = [HasPlatformPermission.for_actions(PLATFORM_EXTERNAL_ACCESS_MANAGE)]

    def get(self, request):
        return Response(
            {
                "external_access_url": configured_external_access_url(),
                "effective_url": effective_external_access_url(),
                "default_external_access_url": deployment_external_access_url(),
                "source": external_access_source(),
                "has_runtime_override": has_external_access_runtime_override(),
                "suggested_url": suggested_external_access_url(request),
                "product_website_url": configured_product_website_url(),
                "default_product_website_url": default_product_website_url(request),
                "editable": True,
                "compatibility": _connection_compatibility_payload(),
            }
        )

    def patch(self, request):
        data = request.data
        if not isinstance(data, Mapping):
            return Response(
                {
                    "detail": "Request body must be a JSON object.",
                    "code": "EXTERNAL_ACCESS_REQUEST_INVALID",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        compatibility_field = "aliyun_sts_proxy_compatibility_enabled"
        address_fields = {"external_access_url", "product_website_url"}
        if not (address_fields | {compatibility_field}).intersection(data):
            return Response(
                {
                    "detail": "external_access_url is required.",
                    "code": "EXTERNAL_ACCESS_URL_REQUIRED",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if compatibility_field in data:
            if get_repository_provider() is None:
                return Response({"detail": "The platform extension is required."}, status=403)
            if not isinstance(data[compatibility_field], bool):
                return Response(
                    {"detail": f"{compatibility_field} must be a boolean."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        # Validate all submitted fields before changing any settings. The
        # external-access empty/null semantics stay independent of Website.
        try:
            if "external_access_url" in data and data["external_access_url"] is not None:
                normalize_external_access_url(data["external_access_url"])
        except ValueError as exc:
            return Response(
                {"detail": str(exc), "code": "EXTERNAL_ACCESS_URL_INVALID"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if "product_website_url" in data and data["product_website_url"] is not None:
                normalize_product_website_url(data["product_website_url"])
        except ValueError as exc:
            return Response(
                {"detail": str(exc), "code": "PRODUCT_WEBSITE_URL_INVALID"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                value = configured_external_access_url()
                if "external_access_url" in data:
                    value = set_external_access_url(
                        data["external_access_url"] or "",
                        user=request.user,
                        clear=data["external_access_url"] is None,
                    )
                if "product_website_url" in data:
                    set_product_website_url(data["product_website_url"], user=request.user)
                if compatibility_field in data:
                    _save_connection_compatibility(request, data[compatibility_field])
                if address_fields.intersection(data):
                    _audit(
                        request,
                        "platform_settings.external_access.update",
                        {
                            "configured": bool(value),
                            **(
                                {"product_website_configured": bool(configured_product_website_url())}
                                if "product_website_url" in data else {}
                            ),
                        },
                    )
        except ValueError as exc:
            return Response(
                {"detail": str(exc), "code": "EXTERNAL_ACCESS_URL_INVALID"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return self.get(request)


# Stable aliases (prefer these in new code)
InstanceSettingsEmailView = PlatformOpsSettingsEmailView
InstanceSettingsEmailTestView = PlatformOpsSettingsEmailTestView
InstanceSettingsIdentityView = PlatformOpsSettingsIdentityView
InstanceSettingsAiView = PlatformOpsSettingsAiView
InstanceSettingsAiTestView = PlatformOpsSettingsAiTestView
InstanceSettingsDefaultsView = PlatformOpsSettingsDefaultsView
InstanceSettingsEnvironmentView = PlatformOpsSettingsEnvironmentView
InstanceSettingsExternalAccessView = PlatformOpsSettingsExternalAccessView
