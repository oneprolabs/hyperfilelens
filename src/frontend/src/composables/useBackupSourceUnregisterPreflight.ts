import { onScopeDispose, ref } from 'vue'
import { withRequestDeadline } from '../lib/requestDeadline'
import { preflightDeleteBackupSources, type BackupSourceDeletePreflight } from '../lib/sourceApi'

export const AGENT_CAPABILITIES_NOT_READY = 'agent_capabilities_not_ready'
export const AGENT_OFFLINE = 'agent_offline'
export const NODE_WORKLOAD_ACTIVE = 'node_workload_active'
const RECHECK_INTERVAL_MS = 2_000
const RECHECK_WINDOW_MS = 10_000

export type UnregisterCapabilityCheck = 'checking' | 'timed-out'
export type UnregisterBackgroundCheck = 'checking' | 'timed-out'

export function isTransientUnregisterBlocker(reason: { code?: string; transient?: boolean }) {
  return reason.code === NODE_WORKLOAD_ACTIVE && reason.transient === true
}

function isTransientOnlyBlockers(result: BackupSourceDeletePreflight) {
  return result.delete_disabled
    && result.blocking.length > 0
    && result.blocking.every(isTransientUnregisterBlocker)
}

export function useBackupSourceUnregisterPreflight(options: {
  sourceIds: () => string[]
  force: () => boolean
  onLoaded: () => void
}) {
  const preflight = ref<BackupSourceDeletePreflight | null>(null)
  const preflightLoading = ref(false)
  const offlineRetryPending = ref(false)
  const preflightError = ref(false)
  const capabilityCheck = ref<UnregisterCapabilityCheck | null>(null)
  const backgroundCheck = ref<UnregisterBackgroundCheck | null>(null)
  let activeCheck: AbortController | undefined
  let recheckTimer: ReturnType<typeof setTimeout> | undefined
  let offlineRetryUsed = false

  function cancelChecks() {
    activeCheck?.abort()
    clearTimeout(recheckTimer)
    offlineRetryPending.value = false
  }

  function resetPreflight() {
    cancelChecks()
    preflight.value = null
    preflightLoading.value = false
    preflightError.value = false
    capabilityCheck.value = null
    backgroundCheck.value = null
    offlineRetryUsed = false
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
    backgroundCheck.value = backgroundCheck.value ? 'checking' : null
    let recheckUntil = capabilityCheck.value || backgroundCheck.value ? Date.now() + RECHECK_WINDOW_MS : null
    return check()

    async function check(retryingOffline = false) {
      if (controller.signal.aborted) return
      if (retryingOffline) offlineRetryUsed = true
      const remaining = recheckUntil === null ? undefined : recheckUntil - Date.now()
      if (remaining !== undefined && remaining <= 0) {
        if (capabilityCheck.value) capabilityCheck.value = 'timed-out'
        if (backgroundCheck.value) backgroundCheck.value = 'timed-out'
        return
      }
      preflightError.value = false
      preflightLoading.value = true
      let keepLoading = false
      try {
        const result = await withRequestDeadline(
          signal => preflightDeleteBackupSources(sourceIds, force, { signal }),
          controller.signal,
          remaining,
        )
        if (controller.signal.aborted) return
        // Only the initial strict check can schedule a connectivity retry.
        // Do not publish the transient blocker or enable submit while waiting.
        if (!force && !offlineRetryUsed && recheckUntil === null && result.delete_disabled
          && result.blocking.length > 0 && result.blocking.every(reason => reason.code === AGENT_OFFLINE)) {
          keepLoading = true
          offlineRetryPending.value = true
          recheckTimer = setTimeout(() => void check(true), RECHECK_INTERVAL_MS)
          return
        }
        preflight.value = result
        options.onLoaded()
        // Keep the existing capability recheck independent of the one-shot retry.
        const waitingForAgent = !force && !retryingOffline && result.delete_disabled
          && result.blocking.some(reason => reason.code === AGENT_CAPABILITIES_NOT_READY)
        capabilityCheck.value = waitingForAgent ? 'checking' : null
        const waitingForBackground = !retryingOffline && isTransientOnlyBlockers(result)
        backgroundCheck.value = waitingForBackground ? 'checking' : null
        if (waitingForAgent || waitingForBackground) {
          recheckUntil ??= Date.now() + RECHECK_WINDOW_MS
          recheckTimer = setTimeout(() => void check(), Math.min(RECHECK_INTERVAL_MS, recheckUntil - Date.now()))
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (recheckUntil !== null && error instanceof DOMException && error.name === 'TimeoutError') {
          if (capabilityCheck.value) capabilityCheck.value = 'timed-out'
          if (backgroundCheck.value) backgroundCheck.value = 'timed-out'
          return
        }
        preflight.value = null
        preflightError.value = true
        capabilityCheck.value = null
        backgroundCheck.value = null
      } finally {
        if (!controller.signal.aborted && !keepLoading) {
          preflightLoading.value = false
          offlineRetryPending.value = false
        }
      }
    }
  }

  return { preflight, preflightLoading, offlineRetryPending, preflightError, capabilityCheck, backgroundCheck, loadPreflight, resetPreflight }
}
