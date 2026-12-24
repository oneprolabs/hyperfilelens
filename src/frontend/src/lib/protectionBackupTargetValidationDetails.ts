import type { ComposerTranslation } from 'vue-i18n'

import type { ErrorDetailsPayload } from './errors/details'
import type { BackupTargetValidationResult } from './protectionBackupTargetValidationApi'

type ValidationFailureDetailsInput = {
  result: BackupTargetValidationResult
  sourceName: string
  t: ComposerTranslation
  hasTranslation?: (key: string) => boolean
  title?: string
  validationKind?: 'backup' | 'restore'
}

function validationFailureTitle(input: ValidationFailureDetailsInput): string {
  return input.title || input.t('protection.backupsPage.targetValidationFailedTitle')
}

function validationRetryStep(input: ValidationFailureDetailsInput): string {
  return input.t(
    input.validationKind === 'restore'
      ? 'protection.backupsPage.targetValidationRestoreRetryStep'
      : 'protection.backupsPage.targetValidationRetryStep',
  )
}

const proxyRepositoryCodes = new Set([
  'PROXY_REPOSITORY_SERVER_ADDRESS_MISSING',
  'PROXY_REPOSITORY_SERVER_START_FAILED',
  'PROXY_REPOSITORY_SERVER_PORT_EXHAUSTED',
  'PROXY_REPOSITORY_SERVER_UNREACHABLE',
  'PROXY_REPOSITORY_SERVER_CONNECTION_FAILED',
])
const s3ClockSkewCode = 'S3_CLOCK_SKEW'
const agentClockSkewCode = 'AGENT_CLOCK_SKEW'
const managedStorageAgentCapabilitiesUnverified = 'MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED'
const managedStorageAgentUpgradeRequired = 'AGENT_UPGRADE_REQUIRED'
const storageRequestTimeRejectedCode = 'S3_REQUEST_TIME_REJECTED'
const lifetimeOutOfRangeCode = 'REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE'
const managedStorageKeys: Readonly<Record<string, string>> = {
  AGENT_TIME_REFERENCE_UNVERIFIED: 'timeUnverified',
  REPOSITORY_CREDENTIAL_EXPIRED: 'credentialsExpired',
  REPOSITORY_CREDENTIAL_EXPIRING: 'credentialsExpiring',
  REPOSITORY_EXECUTION_LEASE_EXPIRED: 'leaseExpired',
  REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED: 'notAuthorized',
  [storageRequestTimeRejectedCode]: 'storageTimeRejected',
  MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED: 'unknown',
}

export function isManagedStorageValidationFailure(result?: BackupTargetValidationResult): boolean {
  return result?.status === 'failed' && result.details?.stage === 'managed_storage_credentials'
}

const mountHelperRemediations = new Set([
  'install_nas_mount_helper',
  'repair_nas_mount_helper',
])
const nasWriteFailureCodes = new Set([
  'NAS_MOUNT_READ_ONLY',
  'NAS_REPOSITORY_READ_ONLY',
  'NAS_MOUNT_SOURCE_MISMATCH',
  'NAS_WRITE_PERMISSION_DENIED',
  'NAS_REPOSITORY_WRITE_DENIED',
])
const repositoryOwnershipFailureCode = 'REPOSITORY_OWNERSHIP_INVALID'

function isS3RepositoryOwnershipFailure(result: BackupTargetValidationResult): boolean {
  return result.code === repositoryOwnershipFailureCode
    && String(result.details?.repository_type || '').trim().toLowerCase() === 's3'
}

function mountHelperNodeLabel(
  details: NonNullable<BackupTargetValidationResult['details']>,
  t: ComposerTranslation,
): string {
  const name = String(details.execution_node_name || '').trim()
  const address = String(details.execution_node_address || '').trim()
  if (name && address) return `${name} (${address})`
  return name || address || t('protection.backupsPage.targetValidationMountHelperNodeFallback')
}

export function managedClockEstimateTranslationKey(result: BackupTargetValidationResult): string | undefined {
  if (!isManagedStorageValidationFailure(result)
    || (result.code !== lifetimeOutOfRangeCode && result.code !== storageRequestTimeRejectedCode)) return
  const offset = result.details?.clock_offset_estimate_seconds
  if (typeof offset !== 'number' || !Number.isInteger(offset) || Math.abs(offset) < 5 || Math.abs(offset) > 86400) return
  return `protection.backupsPage.targetValidationManaged.${offset > 0 ? 'clockEstimateAhead' : 'clockEstimateBehind'}`
}

function managedClockEstimate({ result, t, hasTranslation }: ValidationFailureDetailsInput): string | undefined {
  const key = managedClockEstimateTranslationKey(result)
  const offset = result.details?.clock_offset_estimate_seconds
  if (!key || offset === undefined || (hasTranslation && !hasTranslation(key))) return
  return t(key, { node: mountHelperNodeLabel(result.details || {}, t), seconds: Math.abs(offset) })
}

function managedStorageAgentUpgradeCopyKeys(validationKind?: 'backup' | 'restore') {
  const restore = validationKind === 'restore'
  return {
    summary: restore
      ? 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestore'
      : 'protection.backupsPage.targetValidationManagedAgentUpgradeRequired',
    issue: restore
      ? 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestoreIssue'
      : 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredIssue',
    action: restore
      ? 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestoreAction'
      : 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredAction',
    retry: restore
      ? 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestoreRetry'
      : 'protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRetry',
  }
}

export function backupTargetValidationFailureSummary({
  result,
  sourceName,
  t,
  hasTranslation,
  validationKind,
}: ValidationFailureDetailsInput): string {
  if (result.code === managedStorageAgentCapabilitiesUnverified) {
    return t('protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverified')
  }
  if (result.code === managedStorageAgentUpgradeRequired) {
    return t(managedStorageAgentUpgradeCopyKeys(validationKind).summary)
  }
  if (result.code === agentClockSkewCode && result.details) {
    const { clock_offset_seconds: offset, clock_limit_seconds: limit } = result.details
    if (typeof offset === 'number' && typeof limit === 'number' && Math.abs(offset) >= limit && limit > 0) {
      return t(offset > 0
        ? 'protection.backupsPage.targetValidationAgentClockAhead'
        : 'protection.backupsPage.targetValidationAgentClockBehind', {
        node: mountHelperNodeLabel(result.details, t), seconds: Math.abs(offset), limit,
      })
    }
  }
  if (isManagedStorageValidationFailure(result)) {
    const estimate = managedClockEstimate({ result, sourceName, t, hasTranslation })
    if (estimate) return estimate
    if (result.code === lifetimeOutOfRangeCode) {
      return t('protection.backupsPage.targetValidationManaged.lifetimeOutOfRange', {
        node: mountHelperNodeLabel(result.details || {}, t),
      })
    }
    const key = managedStorageKeys[result.code || '']
    return key
      ? t(`protection.backupsPage.targetValidationManaged.${key}`)
      : result.message || t('protection.backupsPage.targetValidationFailedSummary')
  }
  if (result.code === s3ClockSkewCode) {
    return t('protection.backupsPage.targetValidationClockSkewSummary')
  }
  if (isS3RepositoryOwnershipFailure(result)) {
    return result.details?.ownership_error === 'marker_missing'
      ? t('protection.backupsPage.targetValidationS3OwnershipSummary')
      : t('protection.backupsPage.targetValidationS3OwnershipInvalidSummary')
  }
  if (proxyRepositoryCodes.has(String(result.code || ''))) {
    return t('protection.backupsPage.targetValidationProxySummary', { source: sourceName })
  }
  return t('protection.backupsPage.targetValidationFailedSummary')
}

function backupTargetValidationFailureDetailsBase({
  result,
  sourceName,
  t,
  title,
  validationKind,
  hasTranslation,
}: ValidationFailureDetailsInput): ErrorDetailsPayload {
  const input = { result, sourceName, t, title, validationKind, hasTranslation }
  if (result.code === managedStorageAgentCapabilitiesUnverified) {
    return {
      title: validationFailureTitle(input),
      summary: backupTargetValidationFailureSummary(input),
      errorCode: result.code,
      issue: t('protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedIssue'),
      resolutions: [
        t('protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedRetry'),
        t('protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedKeep'),
      ],
    }
  }
  if (result.code === managedStorageAgentUpgradeRequired) {
    const copy = managedStorageAgentUpgradeCopyKeys(validationKind)
    return {
      title: validationFailureTitle(input),
      summary: backupTargetValidationFailureSummary(input),
      errorCode: result.code,
      issue: t(copy.issue),
      resolutions: [
        t(copy.action),
        t(copy.retry),
      ],
    }
  }

  const message = String(result.message || '').trim()
    || t('protection.backupsPage.targetValidationFailedFallback')

  if (isManagedStorageValidationFailure(result)) {
    const node = mountHelperNodeLabel(result.details || {}, t)
    const estimate = managedClockEstimate(input)
    if (result.code === lifetimeOutOfRangeCode || estimate) {
      const scope = 'protection.backupsPage.targetValidationManaged'
      const storageRejected = result.code === storageRequestTimeRejectedCode
      return {
        title: title || t(`${scope}.lifetimeOutOfRangeTitle`),
        summary: t(`${scope}.${storageRejected ? 'storageTimeRejected' : 'lifetimeOutOfRangeSummary'}`),
        issue: estimate || t(`${scope}.lifetimeOutOfRangeIssue`),
        resolutions: [
          t(`${scope}.lifetimeOutOfRangeAction`, { node }),
          t(`${scope}.lifetimeOutOfRangeRetry`, { retryLabel: t(`${scope}.retry`) }),
          t(`${scope}.${storageRejected ? 'clockEstimateStorageSupport' : 'lifetimeOutOfRangeSupport'}`, {
            copyLabel: t('feedback.errorDetails.copy'),
          }),
        ],
        // Keep the unchanged error code and task ID in Technical Details and
        // the copied diagnostic, rather than in the header or reasons list.
        rawDetail: {
          task_id: result.task_id,
          status: result.status,
          error_code: result.code,
          stage: result.details?.stage,
          execution_node_name: result.details?.execution_node_name,
          ...(estimate ? { clock_offset_estimate_seconds: result.details?.clock_offset_estimate_seconds } : {}),
        },
      }
    }
    const summary = backupTargetValidationFailureSummary(input)
    const key = managedStorageKeys[result.code || '']
    const taskId = result.task_id
    const resolutions = result.code === agentClockSkewCode
      ? [t('protection.backupsPage.targetValidationClockSkewSynchronize', { source: node })]
      : key ? [t(`protection.backupsPage.targetValidationManaged.${key}Action`, { node })] : []
    if (!resolutions.length || result.code === agentClockSkewCode || result.code === storageRequestTimeRejectedCode) {
      resolutions.push(validationRetryStep(input))
    }
    return {
      title: taskId ? t('ops.task.detailTitle') : validationFailureTitle(input),
      summary,
      errorCode: result.code || undefined,
      issue: summary,
      reasons: taskId ? [t('protection.backupsPage.targetValidationManaged.taskId', { taskId })] : undefined,
      resolutions,
      // This snapshot belongs to a NodeTask, not an Operations Task. Keep its
      // ID visible/copyable without generating an invalid Operations link.
      rawDetail: { task_id: taskId, status: result.status, error_code: result.code, ...result.details },
    }
  }

  if (result.code === s3ClockSkewCode) {
    return {
      title: t('protection.backupsPage.targetValidationClockSkewTitle'),
      summary: backupTargetValidationFailureSummary({ result, sourceName, t }),
      errorCode: result.code,
      issue: t('protection.backupsPage.targetValidationClockSkewIssue', { source: sourceName }),
      reasons: [
        t('protection.backupsPage.targetValidationClockSkewReason'),
      ],
      resolutions: [
        t('protection.backupsPage.targetValidationClockSkewCorrectTime', { source: sourceName }),
        t('protection.backupsPage.targetValidationClockSkewSynchronize', { source: sourceName }),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...result.details,
      },
    }
  }

  if (isS3RepositoryOwnershipFailure(result)) {
    return {
      title: t('protection.backupsPage.targetValidationS3OwnershipTitle'),
      summary: backupTargetValidationFailureSummary({ result, sourceName, t }),
      errorCode: result.code,
      issue: result.details?.ownership_error === 'marker_missing'
        ? t('protection.backupsPage.targetValidationS3OwnershipIssue')
        : t('protection.backupsPage.targetValidationS3OwnershipInvalidIssue'),
      reasons: [t('protection.backupsPage.targetValidationS3OwnershipReason')],
      resolutions: [
        t('protection.backupsPage.targetValidationS3OwnershipVerify'),
        t('protection.backupsPage.targetValidationS3OwnershipRepair'),
        t('protection.backupsPage.targetValidationS3OwnershipDataRemoved'),
        t('protection.backupsPage.targetValidationS3OwnershipDoNotModify'),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...result.details,
        agent_message: message,
      },
    }
  }

  const mountDetails = result.details || {}
  const mountRemediation = String(mountDetails.remediation || '')
  const dependency = String(mountDetails.dependency || '').trim()
  const helper = String(mountDetails.helper || '').trim()
  const missingCifsUtils = result.code === 'NAS_MOUNT_FAILED'
    && /cifs-utils.*(not installed|missing)|missing.*mount\.cifs/i.test(message)
  if (missingCifsUtils) {
    const fallbackNode = t('protection.backupsPage.targetValidationMountHelperNodeFallback')
    const node = mountHelperNodeLabel(mountDetails, t) === fallbackNode
      ? sourceName
      : mountHelperNodeLabel(mountDetails, t)
    return {
      title: validationFailureTitle({ result, sourceName, t, title }),
      summary: backupTargetValidationFailureSummary({ result, sourceName, t }),
      errorCode: result.code,
      issue: t('protection.backupsPage.targetValidationCifsMissingIssue', { node }),
      reasons: [t('protection.backupsPage.targetValidationCifsMissingReason', { node })],
      resolutions: [
        t('protection.backupsPage.targetValidationCifsMissingInstall', { node }),
        t('protection.backupsPage.targetValidationCifsMissingVerify', { node }),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...mountDetails,
        execution_node: node,
        dependency: 'cifs-utils',
        helper: 'mount.cifs',
        agent_message: message,
      },
    }
  }
  if (
    result.code === 'NAS_MOUNT_FAILED'
    && mountHelperRemediations.has(mountRemediation)
    && dependency
    && helper
  ) {
    const node = mountHelperNodeLabel(mountDetails, t)
    const repair = mountRemediation === 'repair_nas_mount_helper'
    return {
      title: validationFailureTitle({ result, sourceName, t, title }),
      summary: backupTargetValidationFailureSummary({ result, sourceName, t }),
      errorCode: result.code,
      issue: message,
      reasons: [message],
      resolutions: [
        repair
          ? t('protection.backupsPage.targetValidationMountHelperRepair', { node, dependency })
          : t('protection.backupsPage.targetValidationMountHelperInstall', { node, dependency }),
        repair
          ? t('protection.backupsPage.targetValidationMountHelperVerifyUsable', { helper })
          : t('protection.backupsPage.targetValidationMountHelperVerifyAvailable', { helper }),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...mountDetails,
        agent_message: message,
      },
    }
  }

  if (nasWriteFailureCodes.has(String(result.code || ''))) {
    const node = mountHelperNodeLabel(mountDetails, t)
    const sourceMismatch = result.code === 'NAS_MOUNT_SOURCE_MISMATCH'
    return {
      title: validationFailureTitle({ result, sourceName, t, title }),
      summary: t('protection.backupsPage.targetValidationNasWriteSummary'),
      errorCode: result.code || undefined,
      issue: message,
      reasons: [message],
      resolutions: [
        sourceMismatch
          ? t('protection.backupsPage.targetValidationNasVerifySource', { node })
          : t('protection.backupsPage.targetValidationNasGrantWrite', { node }),
        t('protection.backupsPage.targetValidationNasRetryRemount'),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...mountDetails,
        agent_message: message,
      },
    }
  }

  if (result.code === 'SMB_CHARSET_UNAVAILABLE') {
    const node = mountHelperNodeLabel(mountDetails, t)
    const osName = String(mountDetails.execution_node_os_name || '').trim()
    const osFamily = String(mountDetails.os_family || '').trim().toLowerCase()
    const distro = `${osName} ${String(mountDetails.os_version || '')}`.toLowerCase()
    const debian = osFamily === 'linux' && /(ubuntu|debian)/.test(distro)
    const rhel = osFamily === 'linux' && /(rhel|red hat|centos|rocky|alma|fedora)/.test(distro)
    const install = debian
      ? t('protection.backupsPage.targetValidationSmbCharsetInstallDebian', { node })
      : rhel
        ? t('protection.backupsPage.targetValidationSmbCharsetInstallRhel', { node })
        : t('protection.backupsPage.targetValidationSmbCharsetInstallGeneric', { node })
    return {
      title: validationFailureTitle({ result, sourceName, t, title }),
      summary: t('protection.backupsPage.targetValidationSmbCharsetSummary'),
      errorCode: result.code,
      issue: t('protection.backupsPage.targetValidationSmbCharsetIssue', {
        node,
        charset: String(mountDetails.charset || 'utf8'),
        module: String(mountDetails.module || 'nls_utf8'),
        kernel: String(mountDetails.kernel || t('protection.backupsPage.targetValidationSmbCharsetRunningKernel')),
      }),
      reasons: [t('protection.backupsPage.targetValidationSmbCharsetReason')],
      resolutions: [
        install,
        t('protection.backupsPage.targetValidationSmbCharsetLoad', { node }),
        t('protection.backupsPage.targetValidationSmbCharsetVerify', { node }),
        validationRetryStep(input),
      ],
      rawDetail: { source: sourceName, error_code: result.code, ...mountDetails, agent_message: message },
    }
  }

  if (result.code === repositoryOwnershipFailureCode) {
    return {
      title: validationFailureTitle({ result, sourceName, t, title }),
      summary: t('protection.backupsPage.targetValidationNasOwnershipSummary'),
      errorCode: result.code,
      issue: message,
      reasons: [message],
      resolutions: [
        t('protection.backupsPage.targetValidationNasOwnershipRepair'),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...mountDetails,
        agent_message: message,
      },
    }
  }

  if (proxyRepositoryCodes.has(String(result.code || ''))) {
    const details = result.details || {}
    const summary = backupTargetValidationFailureSummary({ result, sourceName, t })
    const proxy = details.proxy_name || t('protection.backupsPage.targetValidationProxyFallback')
    const endpoint = details.endpoint || details.proxy_address || '—'
    const portRange = details.port_range || '51515-52014'
    const addressMissing = result.code === 'PROXY_REPOSITORY_SERVER_ADDRESS_MISSING'
    const portExhausted = result.code === 'PROXY_REPOSITORY_SERVER_PORT_EXHAUSTED'
    const unreachable = result.code === 'PROXY_REPOSITORY_SERVER_UNREACHABLE'
    return {
      title: t('protection.backupsPage.targetValidationProxyTitle'),
      summary,
      errorCode: result.code || undefined,
      issue: addressMissing
        ? t('protection.backupsPage.targetValidationProxyAddressMissingIssue', { proxy })
        : unreachable
          ? t('protection.backupsPage.targetValidationProxyUnreachableIssue', { source: sourceName, endpoint })
          : message,
      reasons: [
        addressMissing
          ? t('protection.backupsPage.targetValidationProxyAddressMissingReason')
          : portExhausted
            ? t('protection.backupsPage.targetValidationProxyPortExhaustedReason', { portRange })
            : unreachable
              ? t('protection.backupsPage.targetValidationProxyNetworkReason', { endpoint })
              : message,
      ],
      resolutions: [
        t('protection.backupsPage.targetValidationProxyCheckAddress', { proxy }),
        t('protection.backupsPage.targetValidationProxyEditAddress', { proxy }),
        t('protection.backupsPage.targetValidationProxyCheckNetwork', { source: sourceName, endpoint }),
        t('protection.backupsPage.targetValidationProxyAllowPorts', { portRange }),
        validationRetryStep(input),
      ],
      rawDetail: {
        source: sourceName,
        error_code: result.code,
        ...details,
        diagnostic: message,
      },
    }
  }

  const node = mountHelperNodeLabel(result.details || {}, t) === t('protection.backupsPage.targetValidationMountHelperNodeFallback')
    ? sourceName
    : mountHelperNodeLabel(result.details || {}, t)
  return {
    title: validationFailureTitle({ result, sourceName, t, title }),
    summary: backupTargetValidationFailureSummary({ result, sourceName, t }),
    errorCode: result.code || undefined,
    issue: t('protection.backupsPage.targetValidationUnknownIssue', { node, message }),
    reasons: [t('protection.backupsPage.targetValidationUnknownReason', { node })],
    resolutions: [
      t('protection.backupsPage.targetValidationUnknownCheckAgent', { node }),
      t('protection.backupsPage.targetValidationUnknownCheckRepository', { node }),
      t('protection.backupsPage.targetValidationUnknownResolve', { node }),
      validationRetryStep(input),
    ],
    rawDetail: {
      source: sourceName,
      error_code: result.code,
      ...result.details,
      execution_node: node,
      agent_message: message,
    },
  }
}

export function backupTargetValidationFailureDetails(
  input: ValidationFailureDetailsInput,
): ErrorDetailsPayload {
  const details = backupTargetValidationFailureDetailsBase(input)
  const contract = input.result.error_details
  if (
    !contract
    || isManagedStorageValidationFailure(input.result)
    || input.result.code === managedStorageAgentUpgradeRequired
  ) {
    return details
  }
  const contractMetadata = {
    errorCode: contract.error_code || details.errorCode,
    taskUuid: input.result.task_id || contract.task_uuid || details.taskUuid,
    failedStep: isS3RepositoryOwnershipFailure(input.result)
      ? input.t('protection.backupsPage.targetValidationOwnershipStep')
      : contract.failed_step || details.failedStep,
    severity: contract.severity,
    cleanupResidue: contract.cleanup_complete === false
      ? {
          hasResidue: true,
          retainedResources: contract.retained_resources,
          failures: contract.cleanup_failures?.map((item) => (
            typeof item === 'string' ? item : JSON.stringify(item)
          )),
        }
      : details.cleanupResidue,
    rawDetail: {
      ...(details.rawDetail && typeof details.rawDetail === 'object'
        ? details.rawDetail
        : {}),
      task_id: input.result.task_id,
      error_details: contract,
    },
  }
  if (isS3RepositoryOwnershipFailure(input.result)) {
    return { ...details, ...contractMetadata }
  }
  return {
    ...details,
    summary: contract.summary || details.summary,
    ...contractMetadata,
    reasons: contract.reasons?.map((item) => item.detail) || details.reasons,
    resolutions: contract.suggestions?.map((item) => item.detail) || details.resolutions,
  }
}
