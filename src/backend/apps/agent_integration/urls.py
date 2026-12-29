from django.urls import path

from apps.agent_integration.api import oauth

from apps.agent_integration.api.distribution import plugin_artifact, plugin_installer, plugin_release
from apps.agent_integration.api.operations import OperationsAuditView, OperationsHealthView, OperationsTaskListView, OperationsTaskView
from apps.agent_integration.api.reports import BackupFailuresReportView, BackupOperationsReportView, ProtectionGapsReportView
from apps.agent_integration.api.views import (
    BackupTasksView, ConsoleKeyAuditDetailView, ConsoleKeyAuditView, ConsoleKeyEnrollmentView, ConsoleKeyRevealView, ConsoleKeysView, ContextView, EnrollmentRedeemView,
)

from apps.agent_integration.api.wizard import (
    WizardCandidatesView, WizardDeletionCandidatesView, WizardChecklistView, WizardDraftDetailView, WizardDraftView, WizardHelpView, WizardSubmitView, WizardHostInstallerView, WizardHostInstallCommandView, WizardBackupSourceView, WizardConfigurationSourceView, WizardPathInventoryView,
)

from apps.agent_integration.api.wizard import WizardConfigurationRepositoryView, WizardRestoreSourceView, WizardRestorePlanSnapshotsView, WizardWindowsManualCommandView, WizardLinuxOnboardingView, WizardRepositoryOptionsView

urlpatterns = [
    path("oauth/authorize/", oauth.authorize, name="integration-oauth-authorize"),
    path("oauth/token/", oauth.token, name="integration-oauth-token"),
    path("oauth/consent/<uuid:request_id>/", oauth.ConsentView.as_view(), name="integration-oauth-consent"),
    path("oauth/grants/", oauth.GrantsView.as_view(http_method_names=["get", "options"]), name="integration-oauth-grants"),
    path("oauth/grants/revoke/", oauth.GrantsView.as_view(http_method_names=["post", "options"]), name="integration-oauth-bulk-revoke"),
    path("oauth/grants/<uuid:grant_id>/", oauth.GrantsView.as_view(http_method_names=["delete", "options"]), name="integration-oauth-revoke"),
    path("plugin-release/", plugin_release, name="integration-plugin-release"),
    path("plugin-release/install.sh", plugin_installer, name="integration-plugin-installer"),
    path("plugin-release/install.py", plugin_installer, {"extension": "py"}, name="integration-plugin-python-installer"),
    path("plugin-release/artifacts/<str:filename>", plugin_artifact, name="integration-plugin-artifact"),
    path("keys/", ConsoleKeysView.as_view(http_method_names=["get", "post", "options"]), name="integration-keys"),
    path("keys/<uuid:key_id>/", ConsoleKeysView.as_view(http_method_names=["patch", "delete", "options"]), name="integration-key"),
    path("keys/<uuid:key_id>/audit-logs/", ConsoleKeyAuditView.as_view(), name="integration-key-audit"),
    path("keys/<uuid:key_id>/audit-logs/<int:event_id>/", ConsoleKeyAuditDetailView.as_view(), name="integration-key-audit-detail"),
    path("keys/<uuid:key_id>/reveal/", ConsoleKeyRevealView.as_view(), name="integration-key-reveal"),
    path("keys/<uuid:key_id>/enrollment/", ConsoleKeyEnrollmentView.as_view(), name="integration-key-enrollment"),
    path("enrollment/redeem/", EnrollmentRedeemView.as_view(), name="integration-enrollment-redeem"),
    path("context/", ContextView.as_view(), name="integration-context"),
    path("backup-tasks/", BackupTasksView.as_view(), name="integration-backup-tasks"),
    path("reports/backup-operations/", BackupOperationsReportView.as_view(), name="integration-report-backup-operations"),
    path("reports/backup-failures/", BackupFailuresReportView.as_view(), name="integration-report-backup-failures"),
    path("reports/protection-gaps/", ProtectionGapsReportView.as_view(), name="integration-report-protection-gaps"),
    path("wizard/configuration-sources/<int:source_id>/", WizardConfigurationSourceView.as_view(), name="integration-configuration-source"),
    path("wizard/configuration-sources/<int:source_id>/repositories/<int:repository_id>/", WizardConfigurationRepositoryView.as_view(), name="integration-configuration-repository"),
    path("wizard/backup-sources/<int:source_id>/", WizardBackupSourceView.as_view(), name="integration-backup-source"),
    path("wizard/path-inventory/", WizardPathInventoryView.as_view(), name="integration-path-inventory"),
    path("wizard/restore-sources/<int:source_id>/snapshots/", WizardRestorePlanSnapshotsView.as_view(),
         name="integration-restore-plan-snapshots"),
    path("wizard/restore-sources/<int:source_id>/", WizardRestoreSourceView.as_view(), name="integration-restore-source"),
    path("wizard/repository-options/", WizardRepositoryOptionsView.as_view(), name="integration-repository-options"),
    path("wizard/deletion-candidates/", WizardDeletionCandidatesView.as_view(), name="integration-deletion-candidates"),
    path("wizard/candidates/", WizardCandidatesView.as_view(), name="integration-wizard-candidates"),
    path("wizard/drafts/", WizardDraftView.as_view(), name="integration-wizard-drafts"),
    path("wizard/drafts/<uuid:draft_id>/", WizardDraftDetailView.as_view(), name="integration-wizard-draft"),
    path("wizard/help/", WizardHelpView.as_view(), name="integration-wizard-help"),
    path("wizard/linux-onboarding/", WizardLinuxOnboardingView.as_view(), name="integration-linux-onboarding"),
    path("wizard/windows-install-command/", WizardWindowsManualCommandView.as_view(), name="integration-windows-manual-command"),
    path("wizard/drafts/<uuid:draft_id>/checklist/", WizardChecklistView.as_view(), name="integration-wizard-checklist"),
    path("wizard/drafts/<uuid:draft_id>/submit/", WizardSubmitView.as_view(), name="integration-wizard-submit"),
    path("wizard/drafts/<uuid:draft_id>/host-installer/", WizardHostInstallerView.as_view(), name="integration-host-installer"),
    path("wizard/drafts/<uuid:draft_id>/host-install-command/", WizardHostInstallCommandView.as_view(), name="integration-host-install-command"),
    path("operations/tasks/", OperationsTaskListView.as_view(), name="integration-operations-tasks"),
    path("operations/tasks/<uuid:task_id>/", OperationsTaskView.as_view(), name="integration-operations-task"),
    path("operations/health/", OperationsHealthView.as_view(), name="integration-operations-health"),
    path("operations/audit/", OperationsAuditView.as_view(), name="integration-operations-audit"),
]
