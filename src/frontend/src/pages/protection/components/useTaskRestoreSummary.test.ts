import { effectScope, nextTick, ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { fetchRestoreRecordRuntime, listRestoreRecords, type RestoreRecord, type RestoreRecordItem } from '../../../lib/restoreApi'
import { taskRestoreMeasurements, useTaskRestoreSummary } from './useTaskRestoreSummary'
import { restoreRecordMappingGroups } from './restoreRecordDisplay'

vi.mock('../../../lib/restoreApi', () => ({
  listRestoreRecords: vi.fn(),
  fetchRestoreRecordRuntime: vi.fn(),
}))

function restoreRecord(uuid: string, fields: Partial<RestoreRecord> = {}): RestoreRecord {
  return { id: 8, task_uuid: uuid, source_ref_id: null, target_ref_id: null, items: [], ...fields } as RestoreRecord
}

function restoreItem(fields: Partial<RestoreRecordItem> = {}): RestoreRecordItem {
  return {
    id: 1, source_snapshot_directory_id: 1, backup_config_dir_id: 1, repository_id: null,
    kopia_snapshot_id: '', source_path: '', selected_paths: [], target_path: '',
    conflict_mode: 'skip', status: 'success', created_at: '', updated_at: '', ...fields,
  }
}

describe('task restore summary', () => {
  it('groups selected source paths by item and uses the per-item target', () => {
    const record = restoreRecord('restore-a', {
      target_display_path: '/share',
      items: [restoreItem({ source_path: '/data', selected_paths: ['a.txt', 'b.txt'], target_path: '/share/item' })],
    })
    expect(restoreRecordMappingGroups(record)).toMatchObject([{
      item: { id: 1 }, targetPath: '/share/item',
      sourcePaths: [{ sourcePath: '/data/a.txt' }, { sourcePath: '/data/b.txt' }],
    }])
  })

  it('does not display placeholder paths or infer measurements from totals', () => {
    const record = restoreRecord('restore-a', {
      items: [restoreItem()],
    })
    expect(restoreRecordMappingGroups(record)).toEqual([])
    expect(taskRestoreMeasurements({ total_count: 42, processed_count: 1, bytes_total: 500, bytes_done: 0 }))
      .toEqual({ files: '', bytes: '' })
    expect(taskRestoreMeasurements({ restored_file_count: 0, bytes_done: 2048 }))
      .toEqual({ files: '0', bytes: '2.00 KB' })
  })

  it('keeps loading state scoped to the selected task and skips metrics for redacted rows', async () => {
    const list = vi.mocked(listRestoreRecords)
    let resolveOld!: (page: Awaited<ReturnType<typeof listRestoreRecords>>) => void
    list.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    list.mockResolvedValueOnce({ count: 1, results: [restoreRecord('restore-b')] })
    list.mockResolvedValueOnce({ count: 1, results: [restoreRecord('wrong-task')] })
    const uuid = ref('restore-a')
    const scope = effectScope()
    try {
      const summary = scope.run(() => useTaskRestoreSummary(() => uuid.value, () => 'success'))!
      expect(summary.loading.value).toBe(true)
      uuid.value = 'restore-b'
      await nextTick()
      expect(list.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
      await nextTick()
      expect(summary.record.value?.task_uuid).toBe('restore-b')
      expect(summary.loading.value).toBe(false)
      resolveOld({ count: 1, results: [restoreRecord('restore-a', { source_ref_id: 2 })] })
      await nextTick()
      expect(summary.record.value?.task_uuid).toBe('restore-b')
      expect(fetchRestoreRecordRuntime).not.toHaveBeenCalled()
      uuid.value = 'restore-c'
      await nextTick()
      await nextTick()
      expect(summary.record.value).toBeNull()
      expect(summary.loading.value).toBe(false)
    } finally {
      scope.stop()
    }
  })
})
