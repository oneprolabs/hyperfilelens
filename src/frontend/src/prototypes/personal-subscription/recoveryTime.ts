export function formatRecoveryDeadline(
  deadline: string,
  locale: string,
  timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
): string {
  const instant = new Date(`${deadline}T00:00:00Z`)
  const format = (zone: string) => {
    const localTime = new Intl.DateTimeFormat(locale, {
      dateStyle: 'medium',
      timeStyle: 'short',
      hourCycle: 'h23',
      timeZone: zone,
    }).format(instant)
    if (zone === 'UTC') return `${localTime} (UTC)`
    const offset = new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      timeZoneName: 'longOffset',
    }).formatToParts(instant).find(part => part.type === 'timeZoneName')?.value
    const label = offset?.startsWith('GMT') ? `UTC${offset.slice(3)}` : zone
    return `${localTime} (${label})`
  }
  try {
    return format(timeZone)
  } catch (error) {
    if (!(error instanceof RangeError) || timeZone === 'UTC') throw error
    return format('UTC')
  }
}
