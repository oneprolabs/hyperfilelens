import { describe, expect, it } from 'vitest'
import { backupFailureCategory, backupFailureMetadata, backupFailurePresentation, backupQuotaEventMetadata } from './backupFailureDisplay'

describe('backup failure compatibility', () => {
  it('shows upgrade guidance instead of treating an old Agent as a connection failure', () => {
    const input = { error_code: 'AGENT_UPGRADE_REQUIRED', error_message: 'Internal diagnostic' }
    expect(backupFailureCategory(input)).toBe('agent_upgrade_required')
    expect(backupFailurePresentation(input)?.reason).toContain('must be upgraded')
    expect(backupFailurePresentation(input)?.resolutions[0]).toContain('Source Hosts')
    expect(backupFailureMetadata(input).error_message).toBe(input.error_message)
  })
  it('recognizes legacy dictionaries without metadata and preserves the diagnostic', () => {
    const input = { error_message: "{'source_ref_id': ['Agent source is offline.']}" }
    expect(backupFailurePresentation(input)?.reason).toContain('was offline')
    expect(backupFailureMetadata(input).error_message).toBe(input.error_message)
  })
  it('reads task result payloads when recent events are absent', () => {
    expect(backupFailurePresentation({ result_payload: { failure_details: { category: 'backup_source_busy' } } })?.reason).toContain('was busy')
  })
  it('does not classify unrelated prechecks as offline', () => {
    expect(backupFailurePresentation({ error_code: 'BACKUP_PRECHECK_FAILED', error_message: 'Missing directory' })?.reason).toContain('prerequisite')
  })
  it('preserves existing structured errors ahead of legacy text', () => {
    expect(backupFailureMetadata({ failure_details: { category: 'permission_denied' }, error_message: 'Agent source is offline.' }).failure_details).toEqual({ category: 'permission_denied' })
  })
  it('classifies acknowledgement timeouts without changing the stored error', () => {
    const input = { error_code: 'AGENT_ACK_TIMEOUT', error_message: 'The Agent did not acknowledge the backup command.' }
    expect(backupFailureCategory(input)).toBe('backup_communication_timeout')
    expect(backupFailurePresentation(input)?.reason).toContain('could not be confirmed')
    expect(backupFailureMetadata(input).error_code).toBe(input.error_code)
  })
  it('does not treat quota failures as backup precheck errors', () => {
    const input = {
      error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
      error_message: 'Personal Edition user quota would be exceeded.',
      failure_details: { category: 'backup_precheck_failed' },
    }
    expect(backupFailureCategory(input)).toBe('')
    expect(backupFailurePresentation(input)).toBeUndefined()
    expect(backupFailureMetadata(input).failure_details).toBeUndefined()
  })
  it('rebuilds historical quota events from the parent task', () => {
    const metadata = backupQuotaEventMetadata(
      { failure_details: { category: 'backup_precheck_failed' } },
      {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        result_payload: {
          error_meta: { scope: 'organization_user', quota_type: 'max_storage_bytes', used: 1151951612, limit: 1000000000 },
        },
      },
      { level: 'ERROR', message: 'Task finished with status failed' },
    )
    expect(metadata.error_code).toBe('SUBSCRIPTION.QUOTA_EXCEEDED')
    expect(metadata.error_meta).toEqual({
      scope: 'organization_user', quota_type: 'max_storage_bytes', used: 1151951612, limit: 1000000000,
    })
    expect(metadata.failure_details).toBeUndefined()
  })
  it('does not copy a quota task error onto successful events', () => {
    const metadata = backupQuotaEventMetadata(
      { step: 'prepare' },
      {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        result_payload: {
          error_meta: { scope: 'organization_user', quota_type: 'max_storage_bytes', used: 1151951612, limit: 1000000000 },
        },
      },
      { level: 'INFO', message: 'Logical snapshot created' },
    )
    expect(metadata).toEqual({ step: 'prepare' })
  })
  it('does not copy a quota task error onto a successful finish event', () => {
    const metadata = backupQuotaEventMetadata(
      {},
      {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        result_payload: {
          error_meta: { scope: 'personal_subscription', quota_type: 'max_storage_bytes' },
        },
      },
      { level: 'INFO', message: 'Task finished with status success' },
    )
    expect(metadata).toEqual({})
  })
  it('does not copy a quota task error onto an unrelated error event', () => {
    const metadata = backupQuotaEventMetadata(
      { error_code: 'BACKUP_SOURCE_READ_FAILED', error_message: 'Cannot read source' },
      {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        result_payload: {
          error_meta: { scope: 'personal_subscription', quota_type: 'max_storage_bytes' },
        },
      },
      { level: 'ERROR', message: 'Directory backup failed' },
    )
    expect(metadata.error_code).toBe('BACKUP_SOURCE_READ_FAILED')
    expect(metadata.error_meta).toBeUndefined()
  })
  it('does not copy a quota task error onto a generic error event without an error code', () => {
    const metadata = backupQuotaEventMetadata(
      { failed_directory_count: 1 },
      {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        result_payload: {
          error_meta: { scope: 'personal_subscription', quota_type: 'max_storage_bytes' },
        },
      },
      { level: 'ERROR', message: 'Backup finished with failed directories' },
    )
    expect(metadata).toEqual({ failed_directory_count: 1 })
  })
})
