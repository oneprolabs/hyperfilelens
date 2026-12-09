const HOUR = 3_600_000
const DAY = 24 * HOUR

function addMonthsClampedUTC(start: Date, months: number) {
  const result = new Date(start)
  result.setUTCDate(1)
  result.setUTCMonth(result.getUTCMonth() + months)
  const monthEnd = new Date(result)
  monthEnd.setUTCMonth(monthEnd.getUTCMonth() + 1, 0)
  result.setUTCDate(Math.min(start.getUTCDate(), monthEnd.getUTCDate()))
  return result.getTime()
}

/** Display only: calendar months match the server's UTC, end-of-month-clamped key expiry. */
export function formatKeyLifetime(
  expiresAt: number, now: number, locale: string, includeHours: boolean,
): string {
  if (!Number.isFinite(expiresAt) || !Number.isFinite(now) || expiresAt <= now) return ''
  const start = new Date(now)
  const end = new Date(expiresAt)
  let months = (end.getUTCFullYear() - start.getUTCFullYear()) * 12 + end.getUTCMonth() - start.getUTCMonth()
  if (addMonthsClampedUTC(start, months) > expiresAt) months--
  const remainder = expiresAt - addMonthsClampedUTC(start, months)
  const parts: [Intl.NumberFormatOptions['unit'], number][] = [
    ['year', Math.floor(months / 12)],
    ['month', months % 12],
    ['day', Math.floor(remainder / DAY)],
  ]
  // Long lifetimes stop at days; hours are useful only when no year or month is shown.
  if (months === 0 && (includeHours || expiresAt - now < DAY)) parts.push(['hour', Math.floor((remainder % DAY) / HOUR)])
  const format = (unit: Intl.NumberFormatOptions['unit'], value: number) =>
    new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'long' }).format(value)
  const displayed = parts.filter(([, value]) => value > 0).map(([unit, value]) => format(unit, value))
  // An active key with less than one hour left must not appear expired or gain minutes/seconds.
  return displayed.length ? displayed.join(' ') : `< ${format('hour', 1)}`
}
