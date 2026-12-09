import { expect, it } from 'vitest'
import { formatKeyLifetime } from './keyLifetime'

// Keep exact expectations independent of the formatter without localized source literals.
const year = String.fromCodePoint(0x5e74)
const month = String.fromCodePoint(0x4e2a, 0x6708)
const day = String.fromCodePoint(0x5929)
const hour = String.fromCodePoint(0x5c0f, 0x65f6)

function format(start: string, end: string, hours = true, locale = 'en') {
  return formatKeyLifetime(Date.parse(end), Date.parse(start), locale, hours)
}

it('uses calendar years, months and days for long lifetimes without an hour component', () => {
  expect(format('2026-01-15T08:00:00Z', '2028-03-18T12:45:00Z')).toBe('2 years 2 months 3 days')
  expect(format('2026-01-15T08:00:00Z', '2028-03-18T12:45:00Z', false)).toBe('2 years 2 months 3 days')
  expect(format('2026-01-15T08:00:00Z', '2028-03-18T12:45:00Z', true, 'zh-hans')).toBe(`2${year} 2${month} 3${day}`)
})

it('suppresses hours whenever years or months are present but retains days and hours otherwise', () => {
  expect(format('2026-01-15T08:00:00Z', '2027-01-18T12:00:00Z')).toBe('1 year 3 days')
  expect(format('2026-01-15T08:00:00Z', '2026-03-18T12:00:00Z')).toBe('2 months 3 days')
  expect(format('2026-01-15T08:00:00Z', '2026-01-18T12:00:00Z')).toBe('3 days 4 hours')
  expect(format('2026-01-15T08:00:00Z', '2026-01-18T12:00:00Z', false)).toBe('3 days')
  expect(format('2026-01-15T08:00:00Z', '2026-01-15T12:00:00Z')).toBe('4 hours')
})

it('uses actual month lengths and clamps the month-end like key creation', () => {
  expect(format('2026-01-31T08:00:00Z', '2026-02-28T08:00:00Z')).toBe('1 month')
  expect(format('2028-01-31T08:00:00Z', '2028-02-29T08:00:00Z')).toBe('1 month')
  expect(format('2028-02-29T08:00:00Z', '2029-02-28T08:00:00Z')).toBe('1 year')
  expect(format('2026-02-01T08:00:00Z', '2026-03-01T08:00:00Z')).toBe('1 month')
})

it('does not round an incomplete month or year up to the next calendar unit', () => {
  expect(format('2026-01-31T08:00:00Z', '2026-02-28T07:00:00Z')).toBe('27 days 23 hours')
  expect(format('2026-12-07T08:00:00Z', '2027-01-07T03:00:00Z')).toBe('30 days 19 hours')
  expect(format('2026-01-15T08:00:00Z', '2027-01-15T07:00:00Z')).toBe('11 months 30 days')
})

it('supports day-only precision when hour details are disabled, with hours below one day', () => {
  expect(format('2026-12-08T08:00:00Z', '2026-12-10T14:59:59Z', false)).toBe('2 days')
  expect(format('2026-12-08T08:00:00Z', '2026-12-09T08:00:00Z', false)).toBe('1 day')
  expect(format('2026-12-08T08:00:00Z', '2026-12-09T07:59:59Z', false)).toBe('23 hours')
  expect(format('2026-12-08T08:00:00Z', '2026-12-08T10:30:00Z', false, 'zh-hans')).toBe(`2${hour}`)
})

it('keeps sub-hour lifetimes in hours without showing zero hours, minutes or seconds', () => {
  expect(format('2026-12-08T08:00:00Z', '2026-12-08T08:59:59Z')).toBe('< 1 hour')
  expect(format('2026-12-08T08:00:00Z', '2026-12-08T08:00:01Z', false, 'zh-hans')).toBe(`< 1${hour}`)
})

it('does not display zero-valued components or invalid and expired lifetimes', () => {
  expect(format('2026-12-08T08:00:00Z', '2029-12-08T08:00:00Z')).toBe('3 years')
  expect(format('2026-12-08T08:00:00Z', '2026-12-08T08:00:00Z')).toBe('')
  expect(format('2026-12-08T08:00:00Z', '2026-12-08T07:59:59Z')).toBe('')
  expect(format('2026-12-08T08:00:00Z', 'invalid')).toBe('')
  expect(format('invalid', '2026-12-08T08:00:00Z')).toBe('')
})
