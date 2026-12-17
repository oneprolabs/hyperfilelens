import { ref, shallowRef, watch } from 'vue'
import { fetchRestoreRecordRuntime, listRestoreRecords, type RestoreRecord } from '../../../lib/restoreApi'
import { formatBytes, formatCount, type TransferProgress } from '../../../lib/kopiaProgress'

export function taskRestoreMeasurements(transfer?: TransferProgress | null) {
  const files = transfer?.restored_file_count
  const bytes = Math.max(transfer?.bytes_done ?? 0, transfer?.processed_bytes ?? 0)
  return {
    files: typeof files === 'number' && Number.isSafeInteger(files) && files >= 0 ? formatCount(files) : '',
    bytes: Number.isFinite(bytes) && bytes > 0 ? formatBytes(bytes) : '',
  }
}

export function useTaskRestoreSummary(taskUuid: () => string, status: () => string) {
  const record = shallowRef<RestoreRecord | null>(null)
  const transfer = shallowRef<TransferProgress | null>(null)
  const loading = ref(false)
  const metricsLoading = ref(false)

  watch(taskUuid, async (uuid, _, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    record.value = null
    loading.value = Boolean(uuid)
    if (!uuid) return
    try {
      const { results } = await listRestoreRecords({ task_uuid: uuid, page_size: 1 }, { signal })
      if (!signal.aborted) record.value = results.find(row => row.task_uuid === uuid) ?? null
    } catch {
      if (!signal.aborted) record.value = null
    } finally {
      if (!signal.aborted) loading.value = false
    }
  }, { immediate: true })

  watch([record, status, taskUuid], async ([row, taskStatus, uuid], _, onCleanup) => {
    transfer.value = null
    metricsLoading.value = false
    if (!row || row.task_uuid !== uuid || (!row.source_ref_id && !row.target_ref_id)
      || !['success', 'failed', 'cancelled', 'timeout'].includes(taskStatus)) return

    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    metricsLoading.value = true
    try {
      const runtime = await fetchRestoreRecordRuntime(row.id, { signal })
      if (!signal.aborted) transfer.value = runtime.transfer_progress ?? null
    } catch {
      if (!signal.aborted) transfer.value = null
    } finally {
      if (!signal.aborted) metricsLoading.value = false
    }
  })

  return { record, transfer, loading, metricsLoading }
}
