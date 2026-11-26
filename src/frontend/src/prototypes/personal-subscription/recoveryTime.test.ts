import { describe, expect, it } from 'vitest'
import { formatRecoveryDeadline } from './recoveryTime'

describe('recovery deadline display', () => {
  it.each([
    ['Asia/Shanghai', 'Jan 10, 2027', '08:00', 'UTC+08:00'],
    ['America/Los_Angeles', 'Jan 9, 2027', '16:00', 'UTC-08:00'],
    ['UTC', 'Jan 10, 2027', '00:00', 'UTC'],
    ['Invalid/Zone', 'Jan 10, 2027', '00:00', 'UTC'],
  ])('formats the same UTC deadline in %s', (zone, date, time, offset) => {
    const display = formatRecoveryDeadline('2027-01-10', 'en', zone)
    expect(display).toContain(date)
    expect(display).toContain(time)
    expect(display).toContain(`(${offset})`)
  })

  it('uses the offset at the deadline, including daylight saving time', () => {
    expect(formatRecoveryDeadline('2027-07-10', 'en', 'America/Los_Angeles')).toContain('17:00 (UTC-07:00)')
  })
})
