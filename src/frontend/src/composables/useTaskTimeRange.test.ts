import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useTaskTimeRange } from './useTaskTimeRange'

const invalidPresets = ['constructor', 'toString', '__proto__', 'hasOwnProperty', 'valueOf', 'unknown']

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-04T01:00:00Z'))
})
afterEach(() => vi.useRealTimers())

describe('Shared Tasks time range', () => {
  it('defaults both pages to a seven-day activity window', () => {
    const time = useTaskTimeRange({})
    expect(time.params()).toEqual({
      active_after: '2026-11-27T01:00:00.000Z',
      active_before: '2026-12-04T01:00:00.000Z',
      terminal_only: undefined,
    })
    expect(time.routeQuery()).toEqual({})
    expect(time.pickerStart.value).not.toBe('')
    expect(time.special.value).toBe(false)
  })

  it.each(invalidPresets)('falls back to seven days for an invalid URL preset: %s', (mode) => {
    const time = useTaskTimeRange({ time_mode: mode })
    expect(time.selectedPreset.value).toBe('7d')
    expect(time.pickerStart.value).not.toBe('')
    expect(time.pickerEnd.value).not.toBe('')
    expect(time.params()).toEqual({
      active_after: '2026-11-27T01:00:00.000Z',
      active_before: '2026-12-04T01:00:00.000Z',
      terminal_only: undefined,
    })
    expect(time.routeQuery()).toEqual({})
  })

  it.each([
    ['1h', '2026-12-04T00:00:00.000Z'],
    ['24h', '2026-12-03T01:00:00.000Z'],
    ['7d', '2026-11-27T01:00:00.000Z'],
    ['30d', '2026-11-04T01:00:00.000Z'],
  ])('accepts the supported URL preset: %s', (mode, expectedStart) => {
    const time = useTaskTimeRange({ time_mode: mode })
    expect(time.selectedPreset.value).toBe(mode)
    expect(time.params().active_after).toBe(expectedStart)
    time.selectPreset('24h')
    time.selectPreset(mode)
    expect(time.params().active_after).toBe(expectedStart)
  })

  it.each([...invalidPresets, '', 'all', 'custom', 'range'])(
    'ignores an unsupported preset selection without changing contextual filters: %s',
    (mode) => {
      const time = useTaskTimeRange({
        time_field: 'finished', terminal_only: 'true',
        since: '2026-12-02T16:00:00Z', until: '2026-12-03T15:59:59.999Z',
      })
      const params = time.params()
      const query = time.routeQuery()
      time.selectPreset(mode)
      expect(time.selectedPreset.value).toBe('custom')
      expect(time.special.value).toBe(true)
      expect(time.params()).toEqual(params)
      expect(time.routeQuery()).toEqual(query)
    },
  )

  it('refreshes rolling ranges, even when the selected preset has not changed', () => {
    const time = useTaskTimeRange({})
    const first = time.params()
    vi.setSystemTime(new Date('2026-12-04T02:00:00Z'))
    expect(time.params().active_after).not.toBe(first.active_after)
    expect(time.params().active_before).toBe('2026-12-04T02:00:00.000Z')
  })

  it('preserves custom ranges on refresh and serializes them for page reload', () => {
    const time = useTaskTimeRange({})
    time.applyRange('2026-12-01T00:00:00+08:00', '2026-12-02T00:00:00+08:00')
    const first = time.params()
    vi.setSystemTime(new Date('2026-12-05T01:00:00Z'))
    expect(time.params()).toEqual(first)
    expect(useTaskTimeRange(time.routeQuery()).params()).toEqual(first)
  })

  it('keeps Overview completed-task links on the original finished window', () => {
    const time = useTaskTimeRange({
      time_field: 'finished', time_mode: 'range', terminal_only: 'true',
      finished_after: '2026-12-02T16:00:00Z', finished_before: '2026-12-03T15:59:59.999Z',
    })
    expect(time.special.value).toBe(true)
    expect(time.params()).toEqual({
      finished_after: '2026-12-02T16:00:00.000Z',
      finished_before: '2026-12-03T15:59:59.999Z',
      terminal_only: 'true',
    })
    expect(useTaskTimeRange(time.routeQuery()).params()).toEqual(time.params())
  })

  it('preserves explicit created-time and legacy custom links', () => {
    const time = useTaskTimeRange({
      time_mode: 'range', created_after: '2026-12-01T00:00:00Z', created_before: '2026-12-02T00:00:00Z',
    })
    expect(time.params().created_after).toBe('2026-12-01T00:00:00.000Z')
    expect(time.special.value).toBe(true)
    const drill = useTaskTimeRange({ time_mode: '24h', time_field: 'created' })
    expect(drill.params().created_after).toBe('2026-12-03T01:00:00.000Z')
    expect(drill.params().active_after).toBeUndefined()
  })

  it('returns to normal activity semantics when changing a special query', () => {
    const time = useTaskTimeRange({ time_field: 'finished', terminal_only: 'true' })
    time.selectPreset('24h')
    expect(time.special.value).toBe(false)
    expect(time.params().active_after).toBe('2026-12-03T01:00:00.000Z')
    expect(time.params().terminal_only).toBeUndefined()
  })

  it('clears all time constraints and round-trips All Time', () => {
    const time = useTaskTimeRange({})
    time.clear()
    expect(time.params()).toEqual({ active_after: undefined, active_before: undefined, terminal_only: undefined })
    expect(useTaskTimeRange(time.routeQuery()).params()).toEqual(time.params())
    expect(time.pickerStart.value).toBe('')
  })

  it('rejects invalid and reversed custom dates without altering the selection', () => {
    const time = useTaskTimeRange({})
    expect(time.applyRange('invalid', '2026-12-04')).toBe(false)
    expect(time.applyRange('2026-12-05', '2026-12-04')).toBe(false)
    expect(time.selectedPreset.value).toBe('7d')
  })
})
