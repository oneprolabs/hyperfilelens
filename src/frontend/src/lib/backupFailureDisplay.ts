type RecordValue = Record<string, unknown>

function record(value: unknown): RecordValue {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {}
}

export const backupFailureCopy: Record<string, { reason: string; resolutions: string[] }> = {
  agent_upgrade_required: {
    reason: 'The execution Agent must be upgraded before this operation can run.',
    resolutions: ['Upgrade the Agent from Source Hosts, then retry the operation.'],
  },
  backup_communication_timeout: {
    reason: 'The backup result could not be confirmed in time because the connection to the execution host was temporarily interrupted or delayed.',
    resolutions: ['Wait until the connection is stable, then retry the failed directory.'],
  },
  backup_source_offline: {
    reason: 'The backup source was offline or reconnecting when the backup failed.',
    resolutions: ['Confirm that the backup source host is powered on and connected to the network.', 'Retry the backup after the source is online.'],
  },
  backup_source_busy: {
    reason: 'The backup source was busy when the backup failed.',
    resolutions: ['Wait for the active operations on the backup source to finish, then retry the backup.'],
  },
  backup_precheck_failed: {
    reason: 'The backup could not pass its prerequisite checks.',
    resolutions: ['Check the backup source, backup configuration, and target repository before retrying.', 'Review the original error for troubleshooting details.'],
  },

}

export const quotaFailureCodes = [
  'SUBSCRIPTION.QUOTA_EXCEEDED',
  'SUBSCRIPTION.RECOVERY_ONLY',
  'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE',
] as const

export function isQuotaFailureCode(code: unknown): boolean {
  return quotaFailureCodes.includes(String(code || '') as typeof quotaFailureCodes[number])
}

/** Normalize event metadata and legacy task errors without changing stored data. */
export function backupFailureMetadata(value: unknown): RecordValue {
  const input = record(value)
  const payload = record(input.result_payload)
  const source = { ...payload, ...input }
  const events = Array.isArray(source.recent_events) ? source.recent_events : []
  const eventDetails = events.map(event => record(record(event).metadata).failure_details).find(detail => Object.keys(record(detail)).length)
  const details = record(source.failure_details || payload.failure_details || eventDetails)
  const code = String(source.error_code || payload.error_code || '')
  if (isQuotaFailureCode(code)) {
    const rest = { ...source }
    delete rest.failure_details
    return rest
  }
  if (Object.keys(details).length && details.category) return { ...source, failure_details: details }
  const message = String(source.error_message || '')
  let category = ''
  if (code === 'AGENT_UPGRADE_REQUIRED') category = 'agent_upgrade_required'
  else if (code === 'AGENT_ACK_TIMEOUT' || code === 'RESULT_ACK_TIMEOUT') category = 'backup_communication_timeout'
  else if (/agent source is offline|agent websocket is reconnecting/i.test(message)) category = 'backup_source_offline'
  else if (/agent source is busy/i.test(message)) category = 'backup_source_busy'
  else if (code === 'BACKUP_PRECHECK_FAILED') category = 'backup_precheck_failed'
  else if (code === 'BACKUP_SOURCE_READ_FAILED') category = 'source_read_failed'
  else if (code === 'BACKUP_SOURCE_FILE_LOCKED') category = 'source_file_locked'
  else if (code === 'BACKUP_TARGET_STORAGE_FULL') category = 'BACKUP_TARGET_STORAGE_FULL'
  else if (code === 'RESTORE_TARGET_PERMISSION_DENIED') category = 'restore_permission_denied'
  else if (code === 'MACOS_PRIVACY_DENIED') category = 'macos_privacy_denied'
  else if (code === 'PERMISSION_DENIED') category = 'permission_denied'
  else if (code === 'SOURCE_ITEMS_SKIPPED') category = 'source_items_skipped'
  return category ? { ...source, failure_details: { ...details, category } } : source
}

function isQuotaFailureEvent(
  metadata: RecordValue,
  event?: { level?: unknown; message?: unknown } | null,
): boolean {
  if (isQuotaFailureCode(metadata.error_code)) return true
  if (String(metadata.error_code || '').trim()) return false
  const message = String(event?.message || '').trim()
  const failedFinish = message === 'Task finished with status failed'
    || message === 'Task finished with status timeout'
  const directoryFailed = message === 'Directory backup failed'
  if (!(failedFinish || directoryFailed)) return false
  if (message.startsWith('Task finished with status ') && !failedFinish) return false
  const details = record(metadata.failure_details)
  return !Object.keys(details).length || String(details.category || '') === 'backup_precheck_failed'
}

/** Fill quota event metadata from the parent task so older failures still render storage guidance. */
export function backupQuotaEventMetadata(
  eventMetadata: unknown,
  task?: { error_code?: unknown; error_message?: unknown; result_payload?: unknown } | null,
  event?: { level?: unknown; message?: unknown } | null,
): RecordValue {
  const metadata = backupFailureMetadata(eventMetadata)
  if (!isQuotaFailureEvent(metadata, event)) return metadata
  const payload = record(task?.result_payload)
  const code = String(metadata.error_code || task?.error_code || payload.error_code || '')
  if (!isQuotaFailureCode(code)) return metadata
  return backupFailureMetadata({
    ...metadata,
    error_code: code,
    error_message: metadata.error_message || task?.error_message || payload.error_message,
    error_meta: metadata.error_meta || payload.error_meta,
  })
}

export function backupFailurePresentation(value: unknown) {
  const details = record(backupFailureMetadata(value).failure_details)
  return backupFailureCopy[String(details.category || '')]
}

export function backupFailureCategory(value: unknown): string {
  const details = record(backupFailureMetadata(value).failure_details)
  return String(details.category || '')
}
