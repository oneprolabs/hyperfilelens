import { beforeEach, describe, expect, it, vi } from 'vitest'
const mocks = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('./api', () => ({ api: mocks.api }))
import { listTasks } from './taskApi'

beforeEach(() => vi.clearAllMocks())

describe('Tasks list statistics response compatibility', () => {
  it('reads inline statistics and pagination from the ordinary response envelope', async () => {
    const stats = { total: 1, running: 1, by_status: { running: 1 } }
    mocks.api.mockResolvedValue({ code: 0, message: 'ok', data: {
      list: [{ id: 42 }], pagination: { total: 1, page: 1, pageSize: 20 }, stats,
    } })
    expect(await listTasks({ include_stats: 'true' })).toEqual({
      count: 1, results: [{ id: 42 }], stats,
    })
    expect(mocks.api.mock.calls[0][0]).toBe('/api/v1/tasks/?include_stats=true')
  })

  it('retains the existing response shape when statistics were not requested', async () => {
    mocks.api.mockResolvedValue({ data: { list: [], pagination: { total: 0 } } })
    expect(await listTasks()).toEqual({ count: 0, results: [] })
  })

  it('handles the direct paginated shape without confusing total with page length', async () => {
    mocks.api.mockResolvedValue({ count: 100, results: [{ id: 1 }], stats: { total: 100 } })
    const result = await listTasks()
    expect(result.count).toBe(100)
    expect(result.stats?.total).toBe(100)
    expect(result.results).toHaveLength(1)
  })
})
