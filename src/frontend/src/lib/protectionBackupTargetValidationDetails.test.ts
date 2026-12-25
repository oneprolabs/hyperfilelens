import { describe, expect, it } from 'vitest'
import { createI18n, type ComposerTranslation } from 'vue-i18n'
import { en } from '../locales/en'
import zh from '../../../../language-packs/packs/zh-hans/frontend/messages.json'
import es from '../../../../language-packs/packs/es/frontend/messages.json'

import {
  backupTargetValidationFailureDetails,
  backupTargetValidationFailureSummary,
} from './protectionBackupTargetValidationDetails'
import type { BackupTargetValidationResult } from './protectionBackupTargetValidationApi'
import { errorDetailsCopyText } from './errors/details'

const messages: Record<string, string> = {
  'protection.backupsPage.targetValidationFailedSummary': 'Connection validation failed.',
  'protection.backupsPage.targetValidationFailedFallback': 'No diagnostic was returned.',
  'protection.backupsPage.targetValidationFailedTitle': 'Backup target validation failed',
  'protection.backupsPage.targetValidationGenericResolution': 'Check settings on {source}.',
  'protection.backupsPage.targetValidationUnknownIssue': 'The Agent on {node} could not access the repository: {message}',
  'protection.backupsPage.targetValidationUnknownReason': 'The Agent on {node} returned no specific category.',
  'protection.backupsPage.targetValidationUnknownCheckAgent': 'Inspect Agent logs on {node}.',
  'protection.backupsPage.targetValidationUnknownCheckRepository': 'Verify repository connectivity and credentials from {node}.',
  'protection.backupsPage.targetValidationUnknownResolve': 'Correct the reported problem on {node}.',
  'protection.backupsPage.targetValidationMountHelperNodeFallback': 'the node running the Agent',
  'protection.backupsPage.targetValidationMountHelperInstall': "On {node}, install {dependency} using the operating system's package manager.",
  'protection.backupsPage.targetValidationMountHelperRepair': "On {node}, repair or reinstall {dependency} using the operating system's package manager.",
  'protection.backupsPage.targetValidationMountHelperVerifyAvailable': 'Verify that {helper} is available and executable.',
  'protection.backupsPage.targetValidationMountHelperVerifyUsable': 'Verify that {helper} starts successfully.',
  'protection.backupsPage.targetValidationCifsMissingIssue': '{node} cannot mount the SMB repository because cifs-utils is not installed.',
  'protection.backupsPage.targetValidationCifsMissingReason': 'The cifs-utils package on {node} provides the mount.cifs helper required to access SMB repositories.',
  'protection.backupsPage.targetValidationCifsMissingInstall': 'On {node}, install cifs-utils. Ubuntu/Debian: sudo apt update && sudo apt install -y cifs-utils. RHEL/CentOS/Rocky/AlmaLinux: sudo dnf install -y cifs-utils.',
  'protection.backupsPage.targetValidationCifsMissingVerify': 'On {node}, run command -v mount.cifs and confirm it returns an executable path.',
  'protection.backupsPage.targetValidationRestoreRetryStep': 'After correcting the problem on the indicated execution node, return to Restore Targets and retry validation.',
  'protection.backupsPage.targetValidationNasWriteSummary': 'The NAS target is not writable.',
  'protection.backupsPage.targetValidationNasGrantWrite': 'Grant write access for {node}.',
  'protection.backupsPage.targetValidationNasVerifySource': 'Verify the NAS target on {node}.',
  'protection.backupsPage.targetValidationNasRetryRemount': 'Retry to refresh the mount.',
  'protection.backupsPage.targetValidationNasOwnershipSummary': 'The NAS repository location is not ready.',
  'protection.backupsPage.targetValidationNasOwnershipRepair': 'Complete or repair repository initialization.',
  'protection.backupsPage.targetValidationS3OwnershipTitle': 'S3 repository ownership could not be verified',
  'protection.backupsPage.targetValidationS3OwnershipSummary': 'The S3 repository ownership record is missing.',
  'protection.backupsPage.targetValidationS3OwnershipIssue': 'The HyperFileLens ownership marker for this S3 bucket and prefix is missing from object storage.',
  'protection.backupsPage.targetValidationS3OwnershipReason': 'HyperFileLens uses this marker to prevent the repository from being connected to the wrong bucket or prefix.',
  'protection.backupsPage.targetValidationS3OwnershipVerify': 'Verify that the bucket, prefix, endpoint, and credentials refer to the original repository.',
  'protection.backupsPage.targetValidationS3OwnershipRepair': 'Ask your administrator to check object versions or backups. Retrying does not recreate the marker.',
  'protection.backupsPage.targetValidationS3OwnershipDataRemoved': 'If data cannot be recovered, assign a new repository in an empty location.',
  'protection.backupsPage.targetValidationS3OwnershipInvalidSummary': 'S3 repository ownership could not be verified.',
  'protection.backupsPage.targetValidationS3OwnershipInvalidIssue': 'Verify the original location with an administrator.',
  'protection.backupsPage.targetValidationOwnershipStep': 'Repository ownership verification',
  'protection.backupsPage.targetValidationS3OwnershipDoNotModify': 'Do not manually create the marker or modify Kopia repository objects.',
  'protection.backupsPage.targetValidationSmbCharsetSummary': 'SMB UTF-8 support is unavailable on the host.',
  'protection.backupsPage.targetValidationSmbCharsetIssue': '{node} cannot mount this SMB share because {charset} requires the {module} kernel module, which is unavailable for the running kernel {kernel}.',
  'protection.backupsPage.targetValidationSmbCharsetReason': 'The host is missing the operating-system kernel module required to handle UTF-8 SMB filenames.',
  'protection.backupsPage.targetValidationSmbCharsetInstallDebian': 'On {node}, install linux-modules-extra-$(uname -r) using apt-get.',
  'protection.backupsPage.targetValidationSmbCharsetInstallRhel': 'On {node}, install kernel-modules-extra-$(uname -r) using dnf (or yum on older systems).',
  'protection.backupsPage.targetValidationSmbCharsetInstallGeneric': 'On {node}, install the Linux package that provides the nls_utf8 module for the running kernel.',
  'protection.backupsPage.targetValidationSmbCharsetLoad': 'On {node}, run: sudo modprobe nls_utf8.',
  'protection.backupsPage.targetValidationSmbCharsetVerify': 'On {node}, verify the module with modinfo nls_utf8 and lsmod | grep nls_utf8.',
  'protection.backupsPage.targetValidationSmbCharsetRunningKernel': 'the running kernel',
  'protection.backupsPage.targetValidationClockSkewSummary': 'Source host time is out of sync.',
  'protection.backupsPage.targetValidationClockSkewTitle': 'Source host time differs from S3.',
  'protection.backupsPage.targetValidationClockSkewIssue': '{source} differs too much from S3.',
  'protection.backupsPage.targetValidationClockSkewReason': 'S3 rejected the signed request timestamp.',
  'protection.backupsPage.targetValidationClockSkewCorrectTime': 'Correct date, time, and time zone on {source}.',
  'protection.backupsPage.targetValidationClockSkewSynchronize': 'Synchronize {source} with NTP or Windows Time.',
  'protection.backupsPage.targetValidationAgentClockAhead': '{node} is at least {seconds} seconds ahead of the control plane. The time difference must be less than {limit} seconds.',
  'protection.backupsPage.targetValidationAgentClockBehind': '{node} is at least {seconds} seconds behind the control plane. The time difference must be less than {limit} seconds.',
  'protection.backupsPage.targetValidationProxySummary': 'Proxy validation failed for {source}.',
  'protection.backupsPage.targetValidationProxyTitle': 'Proxy Repository Server connection failed',
  'protection.backupsPage.targetValidationProxyFallback': 'the selected Proxy Host',
  'protection.backupsPage.targetValidationProxyAddressMissingIssue': '{proxy} has no reachable address.',
  'protection.backupsPage.targetValidationProxyUnreachableIssue': '{source} could not connect to {endpoint}.',
  'protection.backupsPage.targetValidationProxyAddressMissingReason': 'No automatic or custom address is available.',
  'protection.backupsPage.targetValidationProxyPortExhaustedReason': 'No port is free in {portRange}.',
  'protection.backupsPage.targetValidationProxyNetworkReason': '{endpoint} is unreachable.',
  'protection.backupsPage.targetValidationProxyCheckAddress': 'Check the address for {proxy}.',
  'protection.backupsPage.targetValidationProxyEditAddress': 'Edit the address for {proxy}.',
  'protection.backupsPage.targetValidationProxyCheckNetwork': 'Test {source} to {endpoint}.',
  'protection.backupsPage.targetValidationProxyAllowPorts': 'Allow {portRange}.',
  'protection.backupsPage.targetValidationRetryStep': 'Retry validation.',
}

const t = ((key: string, params?: Record<string, unknown>) => {
  let value = messages[key] || key
  for (const [name, replacement] of Object.entries(params || {})) {
    value = value.replaceAll(`{${name}}`, String(replacement))
  }
  return value
}) as ComposerTranslation

describe('backup target validation failure details', () => {
  it.each([
    ['en', en],
    ['zh-hans', zh],
    ['es', es],
  ] as const)('localizes an unverified Agent capability in %s without generic network guidance', (locale, catalog) => {
    const translator = createI18n({ legacy: false, locale, messages: { en, 'zh-hans': zh, es } }).global.t
    const expected = catalog.protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverified
    const code = 'MANAGED_STORAGE_AGENT_CAPABILITIES_UNVERIFIED'
    const input = {
      result: { key: 'source-row', status: 'failed', code, message: 'Backend fallback' },
      sourceName: 'Source Host',
      t: translator,
    } satisfies Parameters<typeof backupTargetValidationFailureSummary>[0]

    const details = backupTargetValidationFailureDetails(input)
    expect(backupTargetValidationFailureSummary(input)).toBe(expected)
    expect(details).toMatchObject({
      summary: expected,
      errorCode: code,
      issue: catalog.protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedIssue,
    })
    expect(details.resolutions).toEqual([
      catalog.protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedRetry,
      catalog.protection.backupsPage.targetValidationManagedAgentCapabilitiesUnverifiedKeep,
    ])
    const retryCopy = [
      backupTargetValidationFailureSummary(input),
      details.issue,
      details.resolutions?.[0],
    ].join(' ')
    expect(retryCopy.toLowerCase()).not.toContain('upgrade')
    expect(retryCopy.toLowerCase()).not.toContain('connection validation')
    expect(retryCopy).not.toContain(catalog.protection.backupsPage.btnNext)
  })

  it.each([
    ['en', en],
    ['zh-hans', zh],
    ['es', es],
  ] as const)('localizes a confirmed Agent upgrade requirement in %s without generic connection guidance', (locale, catalog) => {
    const translator = createI18n({ legacy: false, locale, messages: { en, 'zh-hans': zh, es } }).global.t
    const expected = catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequired
    const code = 'AGENT_UPGRADE_REQUIRED'
    const input = {
      result: {
        key: 'source-row',
        status: 'failed',
        code,
        message: 'The execution Agent must be upgraded to use Managed Storage.',
        error_details: {
          version: 1,
          task_uuid: 'upgrade-task',
          severity: 'error',
          outcome: 'failed',
          error_code: code,
          summary: 'Connection validation failed.',
          reasons: [{ code, detail: 'generic contract summary' }],
          suggestions: [{ code: 'check_network', detail: 'Verify repository connectivity and credentials.' }],
        },
      },
      sourceName: 'Source Host',
      t: translator,
    } satisfies Parameters<typeof backupTargetValidationFailureSummary>[0]

    const details = backupTargetValidationFailureDetails(input)
    expect(backupTargetValidationFailureSummary(input)).toBe(expected)
    expect(details).toMatchObject({
      summary: expected,
      errorCode: code,
      issue: catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredIssue,
    })
    expect(details.resolutions).toEqual([
      catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredAction,
      catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRetry,
    ])
    const visible = [
      backupTargetValidationFailureSummary(input),
      details.issue,
      ...(details.resolutions || []),
    ].join(' ')
    expect(visible).toContain(catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredAction)
    expect(visible).not.toContain(catalog.protection.backupsPage.targetValidationFailedSummary)
    expect(visible).not.toContain(catalog.protection.backupsPage.btnNext)
    expect(visible).not.toContain('Verify repository connectivity and credentials.')
    expect(visible).not.toContain(catalog.protection.backupsPage.targetValidationUnknownCheckAgent)
  })

  it.each([
    ['en', en],
    ['zh-hans', zh],
    ['es', es],
  ] as const)('uses restore-target upgrade guidance in %s', (locale, catalog) => {
    const translator = createI18n({ legacy: false, locale, messages: { en, 'zh-hans': zh, es } }).global.t
    const input = {
      result: {
        key: 'restore-row',
        status: 'failed' as const,
        code: 'AGENT_UPGRADE_REQUIRED',
        message: 'The execution Agent must be upgraded to use Managed Storage.',
      },
      sourceName: 'Restore Host',
      t: translator,
      validationKind: 'restore' as const,
    }
    expect(backupTargetValidationFailureSummary(input))
      .toBe(catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestore)
    expect(backupTargetValidationFailureDetails(input).issue)
      .toBe(catalog.protection.backupsPage.targetValidationManagedAgentUpgradeRequiredRestoreIssue)
  })

  it('uses repository authorization guidance from the server for an existing Agent denial', () => {
    const details = backupTargetValidationFailureDetails({
      result: {
        key: 'host:agent:42', status: 'failed', code: 'AGENT_TASK_FAILED',
        message: 'temporary storage credential authorization failed',
        task_id: 'validation-task',
        error_details: {
          version: 1, task_uuid: 'validation-task', severity: 'error', outcome: 'failed',
          error_code: 'REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED',
          summary: 'Temporary storage credential authorization failed.',
          reasons: [{
            code: 'REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED',
            detail: 'temporary storage credential authorization failed',
          }],
          suggestions: [{
            code: 'review_repository_authorization',
            detail: 'Retry validation. If the issue persists, contact your administrator to check the task and managed repository authorization.',
          }],
        },
      },
      sourceName: 'agent-a', t,
    })
    expect(details.errorCode).toBe('REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED')
    expect(details.summary).toBe('Temporary storage credential authorization failed.')
    expect(details.taskUuid).toBe('validation-task')
    expect(details.resolutions).toHaveLength(1)
    expect(details.resolutions[0]).toContain('managed repository authorization')
    expect(details.resolutions.join(' ')).not.toContain('NAS')
    expect(details.resolutions.join(' ')).not.toContain('share permissions')
  })

  it('identifies the execution node when cifs-utils is missing from an unstructured NAS error', () => {
    const details = backupTargetValidationFailureDetails({
      result: {
        key: 'restore:agent:52', status: 'failed', code: 'NAS_MOUNT_FAILED',
        message: 'mount SMB share: cifs-utils is not installed (missing mount.cifs helper)',
      },
      sourceName: 'hfl-agent3 (100.92.164.55)', title: 'Restore target validation failed',
      validationKind: 'restore', t,
    })
    expect(details.issue).toContain('hfl-agent3 (100.92.164.55)')
    expect(details.issue).toContain('cifs-utils is not installed')
    expect(details.resolutions[0]).toContain('install cifs-utils')
    expect(details.resolutions[1]).toContain('mount.cifs')
    expect(details.resolutions[2]).toContain('Restore Targets')
    expect(details.rawDetail).toMatchObject({
      execution_node: 'hfl-agent3 (100.92.164.55)', dependency: 'cifs-utils', helper: 'mount.cifs',
    })
  })
  it('allows restore validation to reuse the structured guidance with its own title', () => {
    const details = backupTargetValidationFailureDetails({
      result: {
        key: 'restore:agent:52',
        status: 'failed',
        code: 'NAS_MOUNT_FAILED',
        message: 'cifs-utils is not installed',
        details: {
          remediation: 'install_nas_mount_helper',
          dependency: 'cifs-utils',
          helper: 'mount.cifs',
          execution_node_name: 'hfl-agent2',
          execution_node_address: '100.95.174.36',
        },
      },
      sourceName: 'hfl-agent2 (100.95.174.36)',
      title: 'Restore target validation failed',
      validationKind: 'restore',
      t,
    })

    expect(details.title).toBe('Restore target validation failed')
    expect(details.issue).toContain('hfl-agent2 (100.95.174.36)')
    expect(details.resolutions[0]).toContain('install cifs-utils')
    expect(details.resolutions[1]).toContain('mount.cifs')
  })

  it('explains S3 clock skew and how to synchronize the source host', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52',
      status: 'failed',
      code: 'S3_CLOCK_SKEW',
      message: 'Safe backend clock-skew guidance.',
      details: {
        stage: 'repository_connect',
        remediation: 'synchronize_source_time',
      },
    }

    expect(backupTargetValidationFailureSummary({
      result,
      sourceName: 'cnw2016stdx64',
      t,
    })).toBe('Source host time is out of sync.')

    const details = backupTargetValidationFailureDetails({
      result,
      sourceName: 'cnw2016stdx64',
      t,
    })
    expect(details.title).toBe('Source host time differs from S3.')
    expect(details.issue).toBe('cnw2016stdx64 differs too much from S3.')
    expect(details.reasons).toEqual(['S3 rejected the signed request timestamp.'])
    expect(details.resolutions).toContain('Correct date, time, and time zone on cnw2016stdx64.')
    expect(details.resolutions).toContain('Synchronize cnw2016stdx64 with NTP or Windows Time.')
    expect(details.rawDetail).toMatchObject({
      source: 'cnw2016stdx64',
      error_code: 'S3_CLOCK_SKEW',
      stage: 'repository_connect',
      remediation: 'synchronize_source_time',
    })
  })

  it('guides the actual execution Agent to synchronize when control-plane skew blocks validation', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code: 'AGENT_CLOCK_SKEW',
      message: 'proxy-1 is at least 125 seconds behind the control plane. The time difference must be less than 120 seconds.',
      details: {
        stage: 'managed_storage_credentials', execution_node_name: 'proxy-1',
        clock_offset_seconds: -125, clock_limit_seconds: 120,
      },
    }
    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-1', t })
    expect(details.summary).toBe(result.message)
    expect(details.issue).toBe(result.message)
    expect(details.resolutions).toContain('Synchronize proxy-1 with NTP or Windows Time.')
    expect(details.resolutions?.join(' ')).not.toContain('source-1')
    const localized = createI18n({ legacy: false, locale: 'zh-hans', messages: { 'zh-hans': zh } })
    expect(backupTargetValidationFailureSummary({ result, sourceName: 'source-1', t: localized.global.t }))
      .toBe(zh.protection.backupsPage.targetValidationAgentClockBehind
        .replace('{node}', 'proxy-1').replace('{seconds}', '125').replace('{limit}', '120'))
  })

  it('does not suggest clock or NAS changes for genuine credential expiration', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code: 'REPOSITORY_CREDENTIAL_EXPIRED',
      message: 'The temporary storage credentials have expired. Retry to request fresh credentials.',
      details: { stage: 'managed_storage_credentials' },
    }
    const translator = createI18n({ legacy: false, locale: 'en', messages: { en } }).global.t
    const localized = backupTargetValidationFailureDetails({ result, sourceName: 'source-1', t: translator })
    expect(localized.issue).toBe('The temporary storage credentials have expired.')
    expect(localized.resolutions).toEqual(['Retry validation to have the system request fresh credentials.'])
  })

  it('guides the actual executor to retry after an explicit storage time rejection without guessing an offset', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code: 'S3_REQUEST_TIME_REJECTED',
      message: 'Object storage rejected the request time.',
      details: { stage: 'managed_storage_credentials', execution_node_name: 'execution-proxy' },
    }
    const translate = createI18n({ legacy: false, locale: 'en', messages: { en } }).global.t
    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-1', t: translate })
    expect(details.summary).toBe(result.message)
    expect(details.resolutions?.[0]).toContain('execution-proxy')
    expect(details.resolutions?.[1]).toContain('retry the backup target validation')
    expect(JSON.stringify(details)).not.toMatch(/120 seconds|source-1|NAS/)
  })

  it.each([['en', en], ['zh-hans', zh], ['es', es]] as const)(
    'shows plain-language time guidance in %s and keeps technical diagnostics copyable',
    (locale, catalog) => {
      const result: BackupTargetValidationResult = {
        key: 'host:agent:52', status: 'failed', code: 'REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE',
        message: 'Unexpected credential or lease lifetime', task_id: 'validation-task-id',
        details: { stage: 'managed_storage_credentials', execution_node_name: 'execution-proxy' },
      }
      const t = createI18n({ legacy: false, locale, messages: { [locale]: catalog } }).global.t
      const input = { result, sourceName: 'source-1', t }
      const copy = catalog.protection.backupsPage.targetValidationManaged
      const row = backupTargetValidationFailureSummary(input)
      const details = backupTargetValidationFailureDetails(input)
      expect(row).toBe(copy.lifetimeOutOfRange.replace('{node}', 'execution-proxy'))
      expect(details.title).toBe(copy.lifetimeOutOfRangeTitle)
      expect(details.summary).toBe(copy.lifetimeOutOfRangeSummary)
      expect(details.issue).toBe(copy.lifetimeOutOfRangeIssue)
      expect(details.resolutions).toEqual([
        copy.lifetimeOutOfRangeAction.replace('{node}', 'execution-proxy'),
        copy.lifetimeOutOfRangeRetry.replace('{retryLabel}', copy.retry),
        copy.lifetimeOutOfRangeSupport.replace('{copyLabel}', catalog.feedback.errorDetails.copy),
      ])
      expect(details.errorCode).toBeUndefined()
      expect(details.reasons).toBeUndefined()
      expect(details.taskUuid).toBeUndefined()
      expect([row, details.title, details.summary, details.issue, ...details.resolutions!].join(' '))
        .not.toMatch(/credential|lease|120|source-1|NAS|validation-task-id/i)
      expect(errorDetailsCopyText(details)).toContain(result.code)
      expect(errorDetailsCopyText(details)).toContain(result.task_id)
    },
  )

  it.each([
    ['REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE', -91, 'clockEstimateBehind', 'lifetimeOutOfRangeSummary'],
    ['REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE', 91, 'clockEstimateAhead', 'lifetimeOutOfRangeSummary'],
    ['REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE', 3600, 'clockEstimateAhead', 'lifetimeOutOfRangeSummary'],
    ['S3_REQUEST_TIME_REJECTED', 91, 'clockEstimateAhead', 'storageTimeRejected'],
  ] as const)('shows a localized clock estimate for %s (%s seconds)', (code, estimate, key, summaryKey) => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code, message: 'Original server prose', task_id: 'validation-task-id',
      details: { stage: 'managed_storage_credentials', execution_node_name: 'execution-proxy', clock_offset_estimate_seconds: estimate },
    }
    for (const [locale, catalog] of [['en', en], ['zh-hans', zh], ['es', es]] as const) {
      const t = createI18n({ legacy: false, locale, messages: { [locale]: catalog } }).global.t
      const copy = catalog.protection.backupsPage.targetValidationManaged
      const input = { result, sourceName: 'source-1', t }
      const expected = copy[key].replace('{node}', 'execution-proxy').replace('{seconds}', String(Math.abs(estimate)))
      expect(backupTargetValidationFailureSummary(input)).toBe(expected)
      const details = backupTargetValidationFailureDetails(input)
      expect(details.summary).toBe(copy[summaryKey])
      expect(details.issue).toBe(expected)
      expect(details.resolutions?.[1]).toContain(copy.retry)
      expect(details.errorCode).toBeUndefined()
      expect([details.title, details.summary, details.issue, ...details.resolutions!].join(' '))
        .not.toMatch(/120|Original server prose|source-1/)
      expect(details.rawDetail).toMatchObject({ clock_offset_estimate_seconds: estimate, error_code: code })
    }
  })

  it('does not mix English into a Chinese drawer when its installed catalog predates the clock estimate', () => {
    const managed = { ...zh.protection.backupsPage.targetValidationManaged }
    const staleKeys = managed as Partial<typeof managed>
    delete staleKeys.clockEstimateBehind
    const stale = { ...zh, protection: { ...zh.protection, backupsPage: {
      ...zh.protection.backupsPage, targetValidationManaged: staleKeys,
    } } }
    const composer = createI18n({ legacy: false, locale: 'zh-hans', fallbackLocale: 'en', messages: { en, 'zh-hans': stale } }).global
    const input = {
      result: {
        key: 'host:agent:52', status: 'failed' as const, code: 'REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE',
        message: 'hfl-agent3 appears to be about 91 seconds behind the control plane.',
        details: { stage: 'managed_storage_credentials', execution_node_name: 'hfl-agent3', clock_offset_estimate_seconds: -91 },
      },
      sourceName: 'source-1', t: composer.t, hasTranslation: (key: string) => composer.te(key, composer.locale.value),
    }
    expect(backupTargetValidationFailureSummary(input))
      .toBe(zh.protection.backupsPage.targetValidationManaged.lifetimeOutOfRange.replace('{node}', 'hfl-agent3'))
    expect(backupTargetValidationFailureDetails(input).issue)
      .toBe(zh.protection.backupsPage.targetValidationManaged.lifetimeOutOfRangeIssue)
    composer.setLocaleMessage('zh-hans', zh)
    expect(backupTargetValidationFailureDetails(input).issue)
      .toBe(zh.protection.backupsPage.targetValidationManaged.clockEstimateBehind.replace('{node}', 'hfl-agent3').replace('{seconds}', '91'))
  })

  it('ignores an out-of-bounds estimate and does not present it on unrelated failures', () => {
    const t = createI18n({ legacy: false, locale: 'en', messages: { en } }).global.t
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code: 'REPOSITORY_CREDENTIAL_LIFETIME_OUT_OF_RANGE', message: '',
      details: { stage: 'managed_storage_credentials', execution_node_name: 'hfl-agent3', clock_offset_estimate_seconds: 100000 },
    }
    const input = { result, sourceName: 'source-1', t }
    expect(backupTargetValidationFailureSummary(input)).toBe('Validation could not continue. Check the system time on hfl-agent3.')
    const unauthorized = { ...result, code: 'REPOSITORY_CREDENTIAL_AUTHORIZATION_FAILED',
      details: { ...result.details, clock_offset_estimate_seconds: -91 } }
    expect(backupTargetValidationFailureSummary({ ...input, result: unauthorized }))
      .toBe(en.protection.backupsPage.targetValidationManaged.notAuthorized)
  })

  it('shows the managed validation task and ignores stale NAS suggestions in both languages', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52', status: 'failed', code: 'MANAGED_STORAGE_CREDENTIAL_VALIDATION_FAILED',
      message: 'Managed storage credential validation failed. The cause could not be confirmed.',
      task_id: 'validation-task-id', details: { stage: 'managed_storage_credentials' },
      error_details: {
        version: 1, severity: 'error', outcome: 'failed', task_uuid: 'validation-task-id',
        summary: 'Repository operation failed.', reasons: [],
        error_code: 'AGENT.TASK_FAILED',
        suggestions: [{ code: 'review_mount', detail: 'Check the NAS address and retry.' }],
      },
    }
    for (const [locale, pack] of [['en', en], ['zh-hans', zh]] as const) {
      const translate = createI18n({ legacy: false, locale, messages: { [locale]: pack } }).global.t
      const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-1', t: translate })
      expect(details.errorCode).toBe(result.code)
      expect(details.reasons?.[0]).toContain('validation-task-id')
      expect(details.taskUuid).toBeUndefined()
      expect(JSON.stringify(details)).not.toContain('NAS')
      expect(details.summary).toBe(pack.protection.backupsPage.targetValidationManaged.unknown)
    }
  })

  it('explains a missing Proxy Repository Server address and how to configure it', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:52',
      status: 'failed',
      code: 'PROXY_REPOSITORY_SERVER_ADDRESS_MISSING',
      message: 'No address is available.',
      details: {
        proxy_name: 'proxy-ubuntu-33',
        address_source: 'unavailable',
        port_range: '51515-52014',
      },
    }

    expect(backupTargetValidationFailureSummary({ result, sourceName: 'cnw2016stdx64', t }))
      .toBe('Proxy validation failed for cnw2016stdx64.')

    const details = backupTargetValidationFailureDetails({
      result,
      sourceName: 'cnw2016stdx64',
      t,
    })
    expect(details.errorCode).toBe('PROXY_REPOSITORY_SERVER_ADDRESS_MISSING')
    expect(details.issue).toContain('proxy-ubuntu-33')
    expect(details.reasons).toEqual(['No automatic or custom address is available.'])
    expect(details.resolutions).toContain('Edit the address for proxy-ubuntu-33.')
    expect(details.resolutions).toContain('Allow 51515-52014.')
    expect(details.rawDetail).toMatchObject({
      source: 'cnw2016stdx64',
      proxy_name: 'proxy-ubuntu-33',
      address_source: 'unavailable',
    })
  })

  it('distinguishes source-to-Proxy network failures from TLS or authentication failures', () => {
    const unreachable: BackupTargetValidationResult = {
      key: 'host:agent:52',
      status: 'failed',
      code: 'PROXY_REPOSITORY_SERVER_UNREACHABLE',
      message: 'dial tcp: i/o timeout',
      details: {
        proxy_name: 'proxy-ubuntu-33',
        endpoint: 'https://192.168.10.33:51515',
        port_range: '51515-52014',
      },
    }
    const connection = {
      ...unreachable,
      code: 'PROXY_REPOSITORY_SERVER_CONNECTION_FAILED',
      message: 'TLS certificate fingerprint mismatch',
    } satisfies BackupTargetValidationResult

    const networkDetails = backupTargetValidationFailureDetails({
      result: unreachable,
      sourceName: 'cnw2016stdx64',
      t,
    })
    expect(networkDetails.issue).toContain('https://192.168.10.33:51515')
    expect(networkDetails.reasons).toEqual(['https://192.168.10.33:51515 is unreachable.'])

    const connectionDetails = backupTargetValidationFailureDetails({
      result: connection,
      sourceName: 'cnw2016stdx64',
      t,
    })
    expect(connectionDetails.issue).toBe('TLS certificate fingerprint mismatch')
    expect(connectionDetails.reasons).toEqual(['TLS certificate fingerprint mismatch'])
  })

  it('identifies the execution node and actionable checks for an unknown failure', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'NAS_MOUNT_FAILED',
      message: 'mount share: permission denied',
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'host-a', t })
    expect(details.summary).toBe('Connection validation failed.')
    expect(details.issue).toContain('host-a')
    expect(details.issue).toContain(result.message)
    expect(details.reasons).toEqual(['The Agent on host-a returned no specific category.'])
    expect(details.resolutions).toContain('Inspect Agent logs on host-a.')
    expect(details.resolutions).toContain('Verify repository connectivity and credentials from host-a.')
  })

  it('explains SMB UTF-8 dependency failures for the executing Linux host', () => {
    const details = backupTargetValidationFailureDetails({
      result: {
        key: 'host:agent:11',
        status: 'failed',
        code: 'SMB_CHARSET_UNAVAILABLE',
        message: 'raw mount error(79)',
        details: {
          execution_node_name: 'hfl-agent1',
          execution_node_os_name: 'Ubuntu 24.04',
          os_family: 'linux',
          charset: 'utf8',
          module: 'nls_utf8',
          kernel: '6.8.0-71-generic',
        },
      },
      sourceName: 'source-a', validationKind: 'restore',
      t,
    })

    expect(details.issue).toContain('hfl-agent1')
    expect(details.issue).toContain('6.8.0-71-generic')
    expect(details.resolutions).toContain('On hfl-agent1, install linux-modules-extra-$(uname -r) using apt-get.')
    expect(details.resolutions).toContain('On hfl-agent1, run: sudo modprobe nls_utf8.')
    expect(details.resolutions).toContain('After correcting the problem on the indicated execution node, return to Restore Targets and retry validation.')
    expect(details.resolutions.join(' ')).not.toContain('Proxy')
  })

  it('uses RHEL-family package guidance without guessing for unknown Linux', () => {
    const base = {
      key: 'host:agent:11', status: 'failed' as const, code: 'SMB_CHARSET_UNAVAILABLE',
      message: 'raw mount error(79)', details: {
        execution_node_name: 'agent-a', execution_node_os_name: 'CentOS', os_family: 'linux',
        charset: 'utf8', module: 'nls_utf8', kernel: '5.14.0',
      },
    }
    const rhel = backupTargetValidationFailureDetails({ result: base, sourceName: 'source-a', t })
    expect(rhel.resolutions[0]).toContain('kernel-modules-extra-$(uname -r)')
    const generic = backupTargetValidationFailureDetails({
      result: { ...base, details: { ...base.details, execution_node_os_name: 'Custom Linux' } },
      sourceName: 'source-a', t,
    })
    expect(generic.resolutions[0]).toContain('package that provides the nls_utf8 module')
  })

  it('explains NAS write failures using the execution node and remount flow', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'NAS_REPOSITORY_WRITE_DENIED',
      message: 'The NAS share is mounted, but the repository directory is not writable.',
      details: {
        stage: 'write_precheck',
        remediation: 'grant_write_access',
        execution_node_name: 'agent-a',
        execution_node_address: '10.0.0.20',
      },
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })

    expect(details.summary).toBe('The NAS target is not writable.')
    expect(details.issue).toBe(result.message)
    expect(details.resolutions).toEqual([
      'Grant write access for agent-a (10.0.0.20).',
      'Retry to refresh the mount.',
      'Retry validation.',
    ])
    expect(details.rawDetail).toMatchObject({
      remediation: 'grant_write_access',
      execution_node_name: 'agent-a',
      execution_node_address: '10.0.0.20',
    })
  })

  it('explains an unverified existing NAS repository location', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'REPOSITORY_OWNERSHIP_INVALID',
      message: 'The existing NAS repository location is not ready for use.',
      details: { stage: 'repository_ownership', remediation: 'repair_repository_ownership' },
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })

    expect(details.summary).toBe('The NAS repository location is not ready.')
    expect(details.resolutions).toEqual([
      'Complete or repair repository initialization.',
      'Retry validation.',
    ])
  })

  it('explains a missing S3 ownership marker without NAS guidance', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'REPOSITORY_OWNERSHIP_INVALID',
      message: 'repository ownership marker is missing',
      details: {
        stage: 'repository_ownership',
        repository_type: 's3',
        ownership_error: 'marker_missing',
        remediation: 'repair_repository_ownership',
      },
      task_id: 'ownership-task',
      error_details: {
        task_uuid: 'ownership-task',
        failed_step: 'Agent operation',
        cleanup_complete: false,
        retained_resources: ['repository data'],
        version: 1,
        severity: 'error',
        outcome: 'failed',
        summary: 'NAS Agent operation failed.',
        reasons: [{ code: 'REPOSITORY_OWNERSHIP_INVALID', detail: 'repository ownership marker is missing' }],
        suggestions: [{ code: 'review_mount', detail: 'Check the NAS address and retry.' }],
        error_code: 'REPOSITORY_OWNERSHIP_INVALID',
      },
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })

    expect(backupTargetValidationFailureSummary({ result, sourceName: 'source-a', t }))
      .toBe('The S3 repository ownership record is missing.')
    expect(details.title).toBe('S3 repository ownership could not be verified')
    expect(details.issue).toContain('ownership marker')
    expect(details.resolutions).toContain('Verify that the bucket, prefix, endpoint, and credentials refer to the original repository.')
    expect(details.resolutions).toContain('Do not manually create the marker or modify Kopia repository objects.')
    expect(details.taskUuid).toBe('ownership-task')
    expect(details.failedStep).toBe('Repository ownership verification')
    expect(details.cleanupResidue).toMatchObject({ hasResidue: true, retainedResources: ['repository data'] })
    expect(details.rawDetail).toMatchObject({ agent_message: result.message, error_details: result.error_details })
    expect(details.summary).not.toContain('NAS')
    expect(details.resolutions.join(' ')).not.toContain('share permissions')
  })

  it.each(['marker_mismatch', 'nested_repository', 'ownership_invalid'])(
    'does not claim a missing marker for %s', (reason) => {
      const result: BackupTargetValidationResult = {
        key: 's3', status: 'failed', code: 'REPOSITORY_OWNERSHIP_INVALID',
        message: 'physical repository ownership belongs to another repository',
        details: { repository_type: 's3', ownership_error: reason },
      }
      const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })
      expect(details.summary).toBe('S3 repository ownership could not be verified.')
      expect(details.issue).not.toContain('missing')
      expect(details.issue).not.toContain('NAS')
    },
  )

  it.each(['en', 'zh-hans', 'es'] as const)('localizes S3 guidance in %s even with an English task contract', (locale) => {
    const localized = createI18n({ legacy: false, locale, messages: { en, 'zh-hans': zh, es } })
    const result: BackupTargetValidationResult = {
      key: 's3', status: 'failed', code: 'REPOSITORY_OWNERSHIP_INVALID',
      message: 'repository ownership marker is missing',
      details: { repository_type: 's3', ownership_error: 'marker_missing' },
      error_details: {
        version: 1, task_uuid: 'task-id', severity: 'error', outcome: 'failed',
        summary: 'NAS Agent operation failed.',
        reasons: [{ code: 'REPOSITORY_OWNERSHIP_INVALID', detail: 'repository ownership marker is missing' }],
        suggestions: [{ code: 'review_mount', detail: 'Check the NAS address and retry.' }],
      },
    }
    const details = backupTargetValidationFailureDetails({ result, sourceName: 'NAS source', t: localized.global.t })
    const visible = [details.title, details.summary, details.issue, ...details.reasons, ...details.resolutions].join(' ')
    expect(visible).not.toContain('targetValidation')
    expect(visible).not.toContain('NAS Agent operation')
    expect(visible).not.toContain('repository ownership marker is missing')
    expect(visible).not.toContain('Check the NAS address')
    expect(details.resolutions).toHaveLength(5)
    if (locale === 'zh-hans') {
      expect(details.summary).toBe(zh.protection.backupsPage.targetValidationS3OwnershipSummary)
      expect(visible).toContain(zh.protection.backupsPage.targetValidationS3OwnershipRepair)
      expect(visible).toContain(zh.protection.backupsPage.targetValidationS3OwnershipDataRemoved)
    }
  })

  it.each([
    ['name and address', 'agent-a', '10.0.0.20', 'agent-a (10.0.0.20)'],
    ['name only', 'agent-a', '', 'agent-a'],
    ['address only', '', '10.0.0.20', '10.0.0.20'],
    ['fallback', '', '', 'the node running the Agent'],
  ])('formats the mount-helper execution node with %s', (_, name, address, nodeLabel) => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'NAS_MOUNT_FAILED',
      message: 'mount NFS export: nfs-common is not installed (missing mount.nfs helper)',
      details: {
        stage: 'mount_helper',
        remediation: 'install_nas_mount_helper',
        dependency: 'nfs-common',
        helper: 'mount.nfs',
        execution_node_name: name,
        execution_node_address: address,
      },
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })
    expect(details.resolutions).toEqual([
      `On ${nodeLabel}, install nfs-common using the operating system's package manager.`,
      'Verify that mount.nfs is available and executable.',
      'Retry validation.',
    ])
    expect(details.rawDetail).toMatchObject({
      execution_node_name: name,
      execution_node_address: address,
      dependency: 'nfs-common',
      helper: 'mount.nfs',
    })
  })

  it('explains how to repair an unusable SMB mount helper', () => {
    const result: BackupTargetValidationResult = {
      key: 'host:agent:11',
      status: 'failed',
      code: 'NAS_MOUNT_FAILED',
      message: 'mount SMB share: cifs-utils is installed but not usable',
      details: {
        stage: 'mount_helper',
        remediation: 'repair_nas_mount_helper',
        dependency: 'cifs-utils',
        helper: 'mount.cifs',
        execution_node_name: 'agent-a',
        execution_node_address: '10.0.0.20',
      },
    }

    const details = backupTargetValidationFailureDetails({ result, sourceName: 'source-a', t })
    expect(details.resolutions).toContain(
      "On agent-a (10.0.0.20), repair or reinstall cifs-utils using the operating system's package manager.",
    )
    expect(details.resolutions).toContain('Verify that mount.cifs starts successfully.')
  })
})
