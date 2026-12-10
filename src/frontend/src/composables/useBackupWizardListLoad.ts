import { reactive } from 'vue'
import { isAbortError, toApiError } from '../lib/errors/normalizer'
import { withRequestDeadline } from '../lib/requestDeadline'

export const WIZARD_LIST_TIMEOUT_MS = 60_000
const SLOW_LIST_MS = 5_000
export type WizardListStep = 0 | 1 | 2

type ListLoad = {
  request: symbol | null
  lastSuccess: string | null
  pending: boolean
  slow: boolean
  error: 'timeout' | 'failed' | null
  stale: boolean
}

function initialState(): ListLoad {
  return { request: null, lastSuccess: null, pending: false, slow: false, error: null, stale: false }
}

/** Tracks foreground reads independently from summary, detail and polling work. */
export function useBackupWizardListLoad() {
  const states = reactive([initialState(), initialState(), initialState()])

  async function read<T>(step: WizardListStep, key: string, signal: AbortSignal | undefined, fetch: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const state = states[step]
    const request = Symbol()
    state.request = request
    state.pending = true
    state.slow = false
    state.error = null
    state.stale = false
    const current = () => state.request === request && !signal?.aborted
    const timer = setTimeout(() => {
      if (current()) state.slow = true
    }, SLOW_LIST_MS)
    try {
      const result = await withRequestDeadline(fetch, signal, WIZARD_LIST_TIMEOUT_MS)
      if (current()) state.lastSuccess = key
      return result
    } catch (error) {
      const { status, code } = toApiError(error)
      if (current() && !isAbortError(error) && status !== 401 && status !== 403) {
        const timedOut = error instanceof DOMException && error.name === 'TimeoutError'
        state.error = timedOut || status === 504 || code === 'NETWORK.TIMEOUT' ? 'timeout' : 'failed'
        state.stale = state.lastSuccess === key
      }
      throw error
    } finally {
      clearTimeout(timer)
      if (state.request === request) {
        state.request = null
        state.pending = false
        state.slow = false
      }
    }
  }

  return { states, read }
}
