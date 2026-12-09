from django.contrib import admin

from apps.agent_integration.models import IntegrationApiKey


@admin.register(IntegrationApiKey)
class IntegrationApiKeyAdmin(admin.ModelAdmin):
    """Keep credential records out of the automatic Django Admin CRUD."""

    def has_view_permission(self, request, obj=None):
        return False

    has_add_permission = has_view_permission
    has_change_permission = has_view_permission
    has_delete_permission = has_view_permission
