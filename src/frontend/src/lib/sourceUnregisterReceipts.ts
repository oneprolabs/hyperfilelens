import { computed, shallowRef } from 'vue'
import { currentUser, getEffectiveOrgKey } from '../composables/useAuth'
import { toApiError } from './errors/normalizer'
import type { BackupSourceDeleteResult, SourceUnregisterReceiptTask } from './sourceApi'

const STORAGE_KEY = 'hfl.sourceUnregisterReceipts.v1'
const RECEIPT_TTL_MS = 24 * 60 * 60 * 1000

type Receipt = {
  key: string
  userId: number
  org: string
  ids: string[]
  startedAt: number
}

type Observation = { tasks: SourceUnregisterReceiptTask[] }

function restoreReceipts(): Receipt[] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || '[]')
    return Array.isArray(value) ? value.filter((row): row is Receipt =>
      row !== null && typeof row === 'object' && typeof row.key === 'string'
      && typeof row.userId === 'number' && typeof row.org === 'string'
      && Array.isArray(row.ids) && row.ids.every((id: unknown) => typeof id === 'string')
      && typeof row.startedAt === 'number' && Date.now() - row.startedAt < RECEIPT_TTL_MS,
    ) : []
  } catch {
    return []
  }
}

const records = shallowRef<Receipt[]>(restoreReceipts())
const foreground = shallowRef(new Set<string>())
export const unregisterReceiptObservations = shallowRef<Record<string, Observation>>({})

function persist(next: Receipt[]) {
  records.value = next.filter(row => Date.now() - row.startedAt < RECEIPT_TTL_MS)
  try {
    // Persist identifiers only; never persist task results or source names.
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(records.value.filter(row => row.userId && row.org)))
  } catch {
    // The same tab can still reconcile in memory when browser storage is unavailable.
  }
}

const scopedRecords = computed(() => {
  const userId = currentUser.value?.id ?? 0
  const org = getEffectiveOrgKey()
  return records.value.filter(row => row.userId === userId && row.org === org)
})

export const uncertainUnregisterReceipts = computed(() =>
  scopedRecords.value.filter(row => !foreground.value.has(row.key)),
)

export function hasUnresolvedUnregister(ids: readonly string[]): boolean {
  return scopedRecords.value.some(row => row.ids.some(id => ids.includes(id)))
}

export function observeUnregisterReceipt(key: string, observation: Observation) {
  if (records.value.some(row => row.key === key)) {
    unregisterReceiptObservations.value = { ...unregisterReceiptObservations.value, [key]: observation }
  }
}

export function dismissUnregisterReceipt(key: string) {
  persist(records.value.filter(row => row.key !== key))
  const next = { ...unregisterReceiptObservations.value }
  delete next[key]
  unregisterReceiptObservations.value = next
}

export async function submitWithUnregisterReceipt(
  ids: string[],
  submit: (key: string) => Promise<BackupSourceDeleteResult>,
): Promise<BackupSourceDeleteResult | null> {
  // Both dialog variants share the in-flight guard, including an outstanding
  // submission restored after a reload. No recovery path submits a mutation.
  if (hasUnresolvedUnregister(ids)) return null

  const nonce = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`
  const key = `source-unregister:${nonce}`
  foreground.value = new Set([...foreground.value, key])
  persist([...records.value, {
    key,
    userId: currentUser.value?.id ?? 0,
    org: getEffectiveOrgKey(),
    ids: [...new Set(ids)],
    startedAt: Date.now(),
  }])

  try {
    const result = await submit(key)
    if (!result || typeof result.result !== 'string') return null
    dismissUnregisterReceipt(key)
    return result
  } catch (error) {
    const { status } = toApiError(error)
    const definiteRejection = status >= 400 && status < 500 && status !== 408 && status !== 499
    if (definiteRejection) {
      dismissUnregisterReceipt(key)
      throw error
    }
    // Only real communication uncertainty (or a reload) exposes the receipt.
    // There is no submission timer, and recovery never sends another mutation.
    return null
  } finally {
    const next = new Set(foreground.value)
    next.delete(key)
    foreground.value = next
  }
}
