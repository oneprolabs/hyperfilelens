import { computed, watch, watchEffect } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { closeErrorDetails, errorDetailsState } from '../lib/errors/details'
import { closeAllToasts, closeToast, toastState } from '../lib/toast/store'

export function useSessionFeedback(sessionKey: () => string | null) {
  const showSessionDetails = computed(() => sessionKey() !== null)

  watch(sessionKey, (_next, previous) => {
    if (previous === null) return
    closeErrorDetails()
    closeAllToasts()
    ElMessageBox.close()
    ElMessage.closeAll()
  }, { flush: 'sync' })

  watch(() => errorDetailsState.current, (details) => {
    if (details && !showSessionDetails.value) closeErrorDetails()
  }, { flush: 'sync', immediate: true })

  watchEffect(() => {
    if (showSessionDetails.value) return
    const scopedToasts = toastState.items.filter(item => item.details || item.action || item.secondaryAction)
    for (const item of scopedToasts) closeToast(item.id)
  })

  return showSessionDetails
}
