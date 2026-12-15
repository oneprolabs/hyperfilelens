import { onScopeDispose, ref } from 'vue'
import { withRequestDeadline } from '../lib/requestDeadline'
import { preflightDeleteBackupSources, type BackupSourceDeletePreflight } from '../lib/sourceApi'

export const AGENT_CAPABILITIES_NOT_READY = 'agent_capabilities_not_ready'
const RECHECK_INTERVAL_MS = 2_000
const RECHECK_WINDOW_MS = 10_000

export type UnregisterCapabilityCheck = 'checking' | 'timed-out'

export function useBackupSourceUnregisterPreflight(options: {
  sourceIds: () => string[]
  force: () => boolean
  onLoaded: () => void
}) {
  const preflight = ref<BackupSourceDeletePreflight | null>(null)
  const preflightLoading = ref(false)
  const preflightError = ref(false)
  const capabilityCheck = ref<UnregisterCapabilityCheck | null>(null)
  let activeCheck: AbortController | undefined
  let recheckTimer: ReturnType<typeof setTimeout> | undefined

  function cancelChecks() {
    activeCheck?.abort()
    clearTimeout(recheckTimer)
  }

  function resetPreflight() {
    cancelChecks()
    preflight.value = null
    preflightLoading.value = false
    preflightError.value = false
    capabilityCheck.value = null
  }

  onScopeDispose(cancelChecks)

  function loadPreflight() {
    const sourceIds = [...options.sourceIds()]
    if (!sourceIds.length) {
      resetPreflight()
      return
    }
    cancelChecks()
    const controller = new AbortController()
    activeCheck = controller
    const force = options.force()
    capabilityCheck.value = !force && capabilityCheck.value ? 'checking' : null
    let recheckUntil = capabilityCheck.value ? Date.now() + RECHECK_WINDOW_MS : null
    return check()

    async function check() {
      if (controller.signal.aborted) return
      const remaining = recheckUntil === null ? undefined : recheckUntil - Date.now()
      if (remaining !== undefined && remaining <= 0) {
        capabilityCheck.value = 'timed-out'
        return
      }
      preflightError.value = false
      preflightLoading.value = true
      try {
        const result = await withRequestDeadline(
          signal => preflightDeleteBackupSources(sourceIds, force, { signal }),
          controller.signal,
          remaining,
        )
        if (controller.signal.aborted) return
        preflight.value = result
        options.onLoaded()
        const waitingForAgent = !force && result.delete_disabled
          && result.blocking.some(reason => reason.code === AGENT_CAPABILITIES_NOT_READY)
        capabilityCheck.value = waitingForAgent ? 'checking' : null
        if (waitingForAgent) {
          recheckUntil ??= Date.now() + RECHECK_WINDOW_MS
          recheckTimer = setTimeout(() => void check(), Math.min(RECHECK_INTERVAL_MS, recheckUntil - Date.now()))
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (recheckUntil !== null && error instanceof DOMException && error.name === 'TimeoutError') {
          capabilityCheck.value = 'timed-out'
          return
        }
        preflight.value = null
        preflightError.value = true
        capabilityCheck.value = null
      } finally {
        if (!controller.signal.aborted) preflightLoading.value = false
      }
    }
  }

  return { preflight, preflightLoading, preflightError, capabilityCheck, loadPreflight, resetPreflight }
}
