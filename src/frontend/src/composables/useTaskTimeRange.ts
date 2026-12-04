import { computed, ref } from 'vue'

const presetHours = { '1h': 1, '24h': 24, '7d': 168, '30d': 720 } as const
const text = (value: unknown) => String(Array.isArray(value) ? value[0] || '' : value || '')

function isTimePreset(value: string): value is keyof typeof presetHours {
  return Object.prototype.hasOwnProperty.call(presetHours, value)
}

function validRange(start: string, end: string) {
  return Boolean(start && end && Number.isFinite(Date.parse(start))
    && Number.isFinite(Date.parse(end)) && Date.parse(start) <= Date.parse(end))
}

function localInput(value?: string) {
  if (!value) return ''
  const d = new Date(value)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/** One time snapshot per load; legacy outcome links retain their exact semantics. */
export function useTaskTimeRange(query: Record<string, unknown>) {
  const field = ref(text(query.time_field) === 'finished' ? 'finished'
    : text(query.time_field) === 'created' ? 'created'
      : text(query.time_mode) === 'range' ? 'created' : 'active')
  const terminalOnly = ref(text(query.terminal_only) === 'true')
  const start = text(query.since) || text(query[`${field.value}_after`])
  const end = text(query.until) || text(query[`${field.value}_before`])
  const custom = ref({ start, end })
  const requestedMode = text(query.time_mode)
  const selectedPreset = ref(validRange(start, end) ? 'custom'
    : requestedMode === 'all' ? '' : isTimePreset(requestedMode) ? requestedMode : '7d')
  const anchor = ref(new Date())
  const bounds = computed(() => {
    if (selectedPreset.value === 'custom') {
      return validRange(custom.value.start, custom.value.end)
        ? { start: new Date(custom.value.start).toISOString(), end: new Date(custom.value.end).toISOString() }
        : null
    }
    const hours = isTimePreset(selectedPreset.value) ? presetHours[selectedPreset.value] : undefined
    return hours ? {
      start: new Date(anchor.value.getTime() - hours * 3600000).toISOString(),
      end: anchor.value.toISOString(),
    } : null
  })
  const pickerStart = computed(() => localInput(bounds.value?.start))
  const pickerEnd = computed(() => localInput(bounds.value?.end))
  const special = computed(() => field.value !== 'active' || terminalOnly.value)

  function ordinary() {
    field.value = 'active'
    terminalOnly.value = false
  }
  function selectPreset(value: string) {
    if (!isTimePreset(value)) return
    ordinary()
    selectedPreset.value = value
    custom.value = { start: '', end: '' }
  }
  function applyRange(start: string, end: string) {
    if (!validRange(start, end)) return false
    ordinary()
    // The picker displays seconds; include the entire selected final second.
    const inclusiveEnd = new Date(end)
    inclusiveEnd.setMilliseconds(999)
    custom.value = { start, end: inclusiveEnd.toISOString() }
    selectedPreset.value = 'custom'
    return true
  }
  function clear() {
    ordinary()
    custom.value = { start: '', end: '' }
    selectedPreset.value = ''
  }
  function params(): Record<string, string | undefined> {
    // All controls in this request share the exact same rolling boundary.
    anchor.value = new Date()
    return {
      [`${field.value}_after`]: bounds.value?.start,
      [`${field.value}_before`]: bounds.value?.end,
      terminal_only: terminalOnly.value ? 'true' : undefined,
    }
  }
  function routeQuery(): Record<string, string> {
    const result: Record<string, string> = {}
    if (selectedPreset.value !== '7d') result.time_mode = selectedPreset.value || 'all'
    if (selectedPreset.value === 'custom') {
      result.since = new Date(custom.value.start).toISOString()
      result.until = new Date(custom.value.end).toISOString()
    }
    if (field.value !== 'active') result.time_field = field.value
    if (terminalOnly.value) result.terminal_only = 'true'
    return result
  }
  return {
    field, terminalOnly, selectedPreset, pickerStart, pickerEnd, special,
    selectPreset, applyRange, clear, params, routeQuery,
  }
}
