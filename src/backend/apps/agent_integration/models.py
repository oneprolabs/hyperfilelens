import uuid

from django.conf import settings
from django.db import models


class IntegrationApiKey(models.Model):
    """A verifier for one user's permission-scoped access to one HFL organization."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    organization = models.ForeignKey("iam.Organization", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    key_digest = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "organization"], name="integration_key_owner_idx")]


class IntegrationApiKeySecret(models.Model):
    """Recoverable material kept outside the normal key authentication query."""

    allow_admin_autoregistration = False

    api_key = models.OneToOneField(
        IntegrationApiKey,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="encrypted_secret",
    )
    ciphertext = models.BinaryField(editable=False)
    nonce = models.BinaryField(max_length=12, editable=False)
    key_version = models.CharField(max_length=32, editable=False)
    format_version = models.PositiveSmallIntegerField(default=1, editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["key_version", "nonce"], name="integration_secret_unique_nonce",
            ),
        ]


class IntegrationKeyEnrollment(models.Model):
    """A short-lived, single-use verifier; never usable as a runtime credential."""

    allow_admin_autoregistration = False

    api_key = models.OneToOneField(
        IntegrationApiKey, on_delete=models.CASCADE, primary_key=True, related_name="enrollment",
    )
    code_digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()


class IntegrationDeviceCredential(models.Model):
    """An expiring runtime credential issued to a device, not the API key original."""

    allow_admin_autoregistration = False

    api_key = models.ForeignKey(IntegrationApiKey, on_delete=models.CASCADE, related_name="device_credentials")
    credential_digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class IntegrationRevokedDevice(models.Model):
    """Temporary verifier of a revoked device, used only to explain a rejection."""

    allow_admin_autoregistration = False

    api_key = models.ForeignKey(IntegrationApiKey, on_delete=models.CASCADE)
    credential_digest = models.CharField(max_length=64, primary_key=True, editable=False)
    forget_after = models.DateTimeField(db_index=True)

    class Meta:
        default_permissions = ()


class IntegrationOAuthGrant(models.Model):
    """Stable owner of one desktop authorization, independent of token rotation."""

    allow_admin_autoregistration = False
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    organization = models.ForeignKey("iam.Organization", on_delete=models.CASCADE)
    client_id = models.CharField(max_length=64)
    scopes = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True)

    @property
    def name(self):
        return "HyperFileLens for ChatGPT"

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=["user", "organization"], name="integration_oauth_owner_idx")]


class IntegrationOAuthRequest(models.Model):
    """Short-lived authorization transaction. No recoverable authorization code."""

    allow_admin_autoregistration = False
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client_id = models.CharField(max_length=64)
    redirect_uri = models.CharField(max_length=128)
    challenge = models.CharField(max_length=43)
    state = models.CharField(max_length=128)
    scopes = models.JSONField(default=list)
    expires_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True)
    code_digest = models.CharField(max_length=64, unique=True, null=True)
    consumed_at = models.DateTimeField(null=True)
    grant = models.ForeignKey(IntegrationOAuthGrant, on_delete=models.CASCADE, null=True)

    class Meta:
        default_permissions = ()


class IntegrationOAuthToken(models.Model):
    """Digest-only token pair. Retain spent refresh verifiers for reuse detection."""

    allow_admin_autoregistration = False
    grant = models.ForeignKey(IntegrationOAuthGrant, on_delete=models.CASCADE)
    access_digest = models.CharField(max_length=64, unique=True)
    refresh_digest = models.CharField(max_length=64, unique=True)
    access_expires_at = models.DateTimeField()
    rotated_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()


class IntegrationWizardDraft(models.Model):
    """Short-lived planning data owned by an API key and optional legacy device."""

    allow_admin_autoregistration = False

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    api_key = models.ForeignKey(IntegrationApiKey, on_delete=models.CASCADE, related_name="wizard_drafts", null=True, blank=True)
    device = models.ForeignKey(IntegrationDeviceCredential, on_delete=models.CASCADE, related_name="wizard_drafts", null=True, blank=True)
    oauth_grant = models.ForeignKey(IntegrationOAuthGrant, on_delete=models.CASCADE, null=True, blank=True)
    request_id = models.UUIDField()
    kind = models.CharField(max_length=16)
    selection = models.JSONField(default=dict)
    version = models.PositiveIntegerField(default=1)
    expires_at = models.DateTimeField(db_index=True)
    execution_receipt = models.JSONField(default=dict)
    cancelled_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["device", "request_id"], name="integration_wizard_unique_request"),
            models.UniqueConstraint(fields=["api_key", "request_id"], condition=models.Q(device__isnull=True),
                                    name="integration_wizard_key_request"),
            models.CheckConstraint(condition=(models.Q(oauth_grant__isnull=True) & (models.Q(api_key__isnull=False) | models.Q(device__isnull=False)))
                                   | models.Q(oauth_grant__isnull=False, api_key__isnull=True, device__isnull=True),
                                   name="integration_wizard_has_owner"),
            models.UniqueConstraint(fields=["oauth_grant", "request_id"], name="integration_wizard_oauth_request"),
        ]

    @property
    def owner_key_id(self):
        # A rolling-upgrade worker may still create a device-only draft.
        return self.api_key_id if self.api_key_id is not None else self.device.api_key_id

    @property
    def checklist_owner(self):
        # Preserve exact legacy signed payloads. OAuth owners cannot collide with keys.
        return f"oauth:{self.oauth_grant_id}" if self.oauth_grant_id else str(self.owner_key_id)
