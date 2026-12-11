import { describe, expect, it } from 'vitest'
import { createRecoveryPreviewFetch } from './recoveryPreviewApi'

describe('Backup Wizard recovery preview', () => {
  it('serves sample sources in the third step without real identifiers', async () => {
    const mockFetch = createRecoveryPreviewFetch(true, true, () => 'preview')
    const response = await mockFetch('/api/v1/source/backup-selectable/?step=3&page_size=1')
    const { count, results } = await response.json()
    expect(count).toBe(2)
    expect(results).toHaveLength(1)
    expect(results[0]).toMatchObject({ node_ip: '192.0.2.1', runtime: { has_restorable_snapshot: true } })
  })

  it.each([true, false])('exposes restore capability only when eligible (%s)', async canRestore => {
    const mockFetch = createRecoveryPreviewFetch(true, canRestore, () => 'preview')
    const response = await mockFetch('/api/v1/iam/resource-capabilities/', {
      method: 'POST', body: JSON.stringify({ resources: [{ resource_type: 'backup_config', resource_id: 1 }] }),
    })
    expect((await response.json()).resources[0].run_restore).toBe(canRestore)
    expect((await mockFetch('/api/v1/restore/tasks/', { method: 'POST' })).status).toBe(405)
  })

  it('keeps the third step empty for an account with no backups', async () => {
    const mockFetch = createRecoveryPreviewFetch(false, true, () => 'preview')
    const response = await mockFetch('/api/v1/source/backup-selectable/?step=3')
    await expect(response.json()).resolves.toEqual({ count: 0, results: [] })
  })
})
