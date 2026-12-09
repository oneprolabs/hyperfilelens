import { finiteKeyLifetimes, type IntegrationKey, type KeyLifetime } from '../../lib/agentIntegrationApi'

function addCalendarMonths(timestamp: number, months: number): number {
  const date = new Date(timestamp)
  const day = date.getUTCDate()
  // Clamp month-end dates, matching the API's UTC calendar arithmetic.
  date.setUTCMonth(date.getUTCMonth() + months + 1, 0)
  return date.setUTCDate(Math.min(day, date.getUTCDate()))
}

export function integrationKeyLifetime(key: Pick<IntegrationKey, 'created_at' | 'expires_at'>): KeyLifetime | 'custom' | undefined {
  if (key.expires_at === null) return 0
  const created = Date.parse(key.created_at)
  const expires = Date.parse(key.expires_at)
  if (!Number.isFinite(created) || !Number.isFinite(expires) || expires <= created) return undefined

  // The server calculates expiry just before assigning created_at. Allow a
  // small offset, including when the two timestamps straddle UTC midnight.
  const tolerance = 1_000
  return finiteKeyLifetimes.find(months => [created, created - tolerance].some(start =>
    Math.abs(addCalendarMonths(start, months) - expires) <= tolerance,
  )) ?? 'custom'
}
