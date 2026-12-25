import type { StartBackupTaskResultItem } from './protectionBackupTaskApi'
import type { StorageRepository } from './storageRepositoryApi'
import type { ErrorDetailsPayload } from './errors/details'
import { resolveErrorMessageI18n } from './errors/resolver'
import { protectionPages, type ProtectionPermissionCheck } from './protectionAccess'

type Translate = (key: string) => string

export function selectBackupStartFailure(results: StartBackupTaskResultItem[]) {
  const failures = results.filter(item => (item.status === 'failed' || item.status === 'skipped')
    && (item.error_code || item.message))
  return failures.find(item => item.error_code === 'SUBSCRIPTION.QUOTA_EXCEEDED'
    || item.error_code === 'SUBSCRIPTION.RECOVERY_ONLY') ?? failures[0]
}

const validationErrorLocaleKeys: Record<string, string> = {
  AGENT_UPGRADE_REQUIRED: 'protection.backupsPage.provisionStatusUpgradeRequired',
  NAS_REPOSITORY_READ_ONLY: 'protection.backupsPage.provisionStatusReadOnly',
  NAS_REPOSITORY_WRITE_DENIED: 'protection.backupsPage.provisionStatusWriteDenied',
  NAS_MOUNT_SOURCE_MISMATCH: 'protection.backupsPage.provisionStatusMountMismatch',
  REPOSITORY_OWNERSHIP_INVALID: 'protection.backupsPage.provisionStatusOwnershipConflict',
  AGENT_PROTOCOL_INVALID: 'protection.backupsPage.provisionStatusOwnershipConflict',
  BACKUP_REPOSITORY_UNREACHABLE: 'protection.backupsPage.backupRepositoryUnreachable',
  BACKUP_REPOSITORY_CHECK_TIMEOUT: 'protection.backupsPage.backupRepositoryCheckTimeout',
  BACKUP_REPOSITORY_CHECK_UNAVAILABLE: 'protection.backupsPage.backupRepositoryCheckUnavailable',
  'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE': 'errors.codes.subscriptionQuotaUsageUnavailable',
}

export function backupStartResultMessage(
  result: Pick<StartBackupTaskResultItem, 'error_code' | 'message' | 'error_meta'>,
  t: Translate,
) {
  if (result.error_code === 'SUBSCRIPTION.QUOTA_EXCEEDED') {
    return resolveErrorMessageI18n({
      status: 403, errorCode: result.error_code, meta: result.error_meta,
    }, t)
  }
  const key = validationErrorLocaleKeys[String(result.error_code || '').trim()]
  return key ? t(key) : result.message
}

export function backupQuotaUsageDetails(
  result: Pick<StartBackupTaskResultItem, 'error_meta'>,
  repositories: StorageRepository[],
  t: Translate,
  usesPlatformSupport = false,
): ErrorDetailsPayload {
  const escalation = t(usesPlatformSupport
    ? 'platformSupport.storageEscalation' : 'repositoriesPage.quotaUsageContactAdmin')
  if (result.error_meta?.scope === 'organization_user' || result.error_meta?.scope === 'personal_subscription') {
    const summary = t('repositoriesPage.quotaUsageOrganizationUser')
    return {
      title: summary, summary, severity: 'warning',
      errorCode: 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE',
      reasons: [], resolutions: [escalation],
      entities: [],
    }
  }
  const instance = result.error_meta?.scope === 'instance'
  const organization = result.error_meta?.scope === 'organization'
  const ids = new Set(result.error_meta?.blocking_repository_ids || [])
  const visible = organization ? repositories.filter((repository) => ids.has(repository.id)) : []
  const summary = t(instance
    ? 'repositoriesPage.quotaUsageInstance'
    : organization
      ? 'repositoriesPage.quotaUsageOrganization'
      : 'repositoriesPage.quotaUsageUnknownScope')
  return {
    title: summary,
    summary,
    severity: 'warning',
    errorCode: 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE',
    reasons: [t('repositoriesPage.quotaUsageTargetNotEnough')],
    resolutions: [
      ...(visible.length
        ? [
            'repositoriesPage.quotaUsageRepositoryRecovery',
            'repositoriesPage.quotaUsageRefreshStep',
            'repositoriesPage.quotaUsageTroubleshootStep',
            'repositoriesPage.quotaUsageRetryStep',
          ].map(t)
        : [escalation]),
      ...(visible.length < ids.size || result.error_meta?.blocking_repositories_truncated
        ? [escalation]
        : []),
    ].filter((value, index, values) => values.indexOf(value) === index),
    entities: visible.map((repository) => ({
      id: repository.id,
      name: repository.name,
      type: 'repository',
      repositoryTab: repository.repo_type,
    })),
  }
}

export function quotaUsageRepositoryLocation(
  has: ProtectionPermissionCheck, org: string, repository?: Pick<StorageRepository, 'id' | 'repo_type'>,
) {
  const path = '/node/repositories'
  const entry = protectionPages.find(page => page.to.startsWith(`${path}?tab=`)
    && (!repository || page.to === `${path}?tab=${repository.repo_type}`)
    && has(page.permission, false, page.capability))
  if (!entry) return undefined
  return { path, query: {
    tab: entry.to.split('=')[1],
    ...(org ? { org } : {}),
    ...(repository ? { focus: String(repository.id) } : {}),
  } }
}
