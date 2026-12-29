import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from './api'
import { listPolicies, listRecords, policyStatistics, recordStatistics } from './alertApi'

vi.mock('./api', () => ({ api: vi.fn() }))

describe('alertApi', () => {
  beforeEach(() => {
    vi.mocked(api).mockReset()
    vi.mocked(api).mockResolvedValue({ data: { count: 0, results: [] } })
  })

  it('uses the canonical plural alert API for records and statistics', async () => {
    await listRecords()
    await recordStatistics()

    expect(api).toHaveBeenNthCalledWith(1, '/api/v1/alerts/records/', undefined)
    expect(api).toHaveBeenNthCalledWith(2, '/api/v1/alerts/records/stats/')
  })

  it('forwards the cancellation signal when listing alert records', async () => {
    const { signal } = new AbortController()

    await listRecords({ page: 1 }, { signal })

    expect(api).toHaveBeenCalledWith('/api/v1/alerts/records/?page=1', { signal })
  })

  it('preserves optional statistics alongside the paginated result', async () => {
    const stats = { total: 0, firing: 0, acknowledged: 0, resolved: 0, critical: 0, warning: 0, info: 0 }
    vi.mocked(api).mockResolvedValueOnce({ code: '0000', data: { count: 0, results: [], stats } })

    expect(await listRecords({ include_stats: true })).toMatchObject({ count: 0, results: [], stats })
    expect(api).toHaveBeenCalledWith('/api/v1/alerts/records/?include_stats=true', undefined)
    expect((await listRecords({ include_stats: true })).stats).toBeUndefined()
  })

  it('uses the canonical plural alert API for rules and statistics', async () => {
    await listPolicies()
    await policyStatistics()

    expect(api).toHaveBeenNthCalledWith(1, '/api/v1/alerts/policies/')
    expect(api).toHaveBeenNthCalledWith(2, '/api/v1/alerts/policies/stats/')
  })
})
