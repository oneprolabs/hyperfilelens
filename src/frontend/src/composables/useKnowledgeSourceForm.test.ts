// @vitest-environment jsdom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import type { BackupSourceSnapshot } from '../lib/protectionBackupConfigApi'
import { useKnowledgeSourceForm } from './useKnowledgeSourceForm'

const mocks = vi.hoisted(() => ({
  browseCopilotSnapshotDirectory: vi.fn(),
  createKnowledgeSource: vi.fn(),
  listBackupSourceSnapshots: vi.fn().mockResolvedValue({ count: 0, results: [] }),
  listBackupSourcePickerSources: vi.fn().mockResolvedValue({ count: 0, results: [] }),
  getSnapshot: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    warning: mocks.warning,
    error: mocks.error,
    success: mocks.success,
  },
}))

vi.mock('../lib/api', () => ({
  apiErrorMessage: (_error: unknown, fallback: string) => fallback,
}))

vi.mock('../lib/lensApi', () => ({
  browseCopilotSnapshotDirectory: mocks.browseCopilotSnapshotDirectory,
  browseGatewayDirectory: vi.fn(),
  createKnowledgeSource: mocks.createKnowledgeSource,
  fetchKnowledgeSource: vi.fn(),
  getLensApiScope: vi.fn(() => 'tenant'),
  getLensBackupSourceSnapshot: vi.fn(),
  listLensBackupSourceSnapshots: vi.fn().mockResolvedValue({ results: [] }),
  listLensGateways: vi.fn().mockResolvedValue([]),
  patchKnowledgeSource: vi.fn(),
}))

vi.mock('../lib/protectionBackupConfigApi', () => ({
  getBackupSourceSnapshot: mocks.getSnapshot,
  listBackupSourceSnapshots: mocks.listBackupSourceSnapshots,
  listBackupSourcePickerSources: mocks.listBackupSourcePickerSources,
}))

type KnowledgeSourceForm = ReturnType<typeof useKnowledgeSourceForm>

function snapshotFixture(): BackupSourceSnapshot {
  return {
    id: 71,
    snapshot_uid: 'snapshot-71',
    source_type: 'agent',
    source_ref_id: 9,
    source_display_name: 'test-source',
    backup_config_id: 42,
    backup_config_name: 'test-config',
    repository_id: 3,
    repository_display_name: 'test-repository',
    repository_endpoint_type: 'internal',
    repository_endpoint: 'local',
    task_id: 4,
    task_uuid: 'task-4',
    trigger_type: 'manual',
    status: 'available',
    created_at: '2026-07-31T00:00:00Z',
    directory_count: 1,
    successful_directory_count: 1,
    failed_directory_count: 0,
    kopia_snapshot_count: 1,
    total_size_bytes: 1024,
    file_count: 2,
    dir_count: 2,
    directories: [{
      id: 31,
      backup_config_dir_id: 8,
      source_path: '/root/datatest',
      path_type: 'directory',
      display_name: 'datatest',
      repository_id: 3,
      status: 'available',
      kopia_snapshot_id: 'kopia-root-31',
      created_at: '2026-07-31T00:00:00Z',
      size_bytes: 1024,
      file_count: 2,
      dir_count: 2,
    }],
  }
}

function mountForm(
  editingId: number | null = 1,
  snapshotSelectionMode?: 'concrete',
  paginatedSnapshotPicker = false,
  options: NonNullable<Parameters<typeof useKnowledgeSourceForm>[2]> = {},
): { form: KnowledgeSourceForm; wrapper: VueWrapper } {
  let form!: KnowledgeSourceForm
  const wrapper = mount(defineComponent({
    setup() {
      form = useKnowledgeSourceForm(
        ref(editingId),
        ref('backup_source'),
        {
          snapshotGatewayLinkId: ref(17),
          ...(snapshotSelectionMode ? { snapshotSelectionMode } : {}),
          paginatedSnapshotPicker,
          ...options,
        },
      )
      return () => h('div')
    },
  }))
  const snapshot = snapshotFixture()
  form.snapshots.value = [snapshot]
  form.selectedBackupConfigId.value = snapshot.backup_config_id
  form.snapshotPickerValue.value = snapshot.id
  form.snapshotDetail.value = snapshot
  return { form, wrapper }
}

describe('knowledge source backup scope validation', () => {
  it('reports a managed browse failure with its request context and does not cache it', async () => {
    const error = { status: 409, code: 'INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED' }
    mocks.browseCopilotSnapshotDirectory.mockRejectedValue(error)
    const onSnapshotGatewayError = vi.fn(() => true)
    const { form, wrapper } = mountForm(null, 'concrete', false, {
      snapshotGatewaySelectionToken: ref('signed-context'),
      snapshotGatewayUnavailableMessage: () => 'Chat processing is unavailable.',
      onSnapshotGatewayError,
    })
    const node = {
      level: 1,
      data: {
        directoryId: 31, type: 'dir', path: '/root/datatest',
        sourceRootPath: '/root/datatest', browsePath: '',
      },
    }
    try {
      await form.loadBackupScopePickerNode(node, () => {})
      await form.loadBackupScopePickerNode(node, () => {})
      expect(onSnapshotGatewayError).toHaveBeenCalledWith(error, 'signed-context')
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
    }
  })

  it('loads source pages without downloading all snapshots and searches server-side', async () => {
    const { form, wrapper } = mountForm(null, 'concrete', true)
    const source = (id: number) => ({
      backup_config_id: id,
      source_type: 'agent',
      source_ref_id: id,
      source_display_name: `Source ${id}`,
      source_address: `192.0.2.${id}`,
    })
    try {
      mocks.listBackupSourcePickerSources
        .mockResolvedValueOnce({ count: 3, results: [source(1), source(2)] })
        .mockResolvedValueOnce({ count: 3, results: [source(3)] })
        .mockResolvedValueOnce({ count: 1, results: [source(2)] })
      await form.loadSnapshots()
      expect(form.backupSourceOptions.value.map((row) => row.backupConfigId)).toEqual([1, 2])
      expect(form.sourcePickerHasMore.value).toBe(true)
      await form.loadPickerSources(true)
      expect(mocks.listBackupSourcePickerSources).toHaveBeenLastCalledWith(expect.objectContaining({
        page: 2,
      }))
      form.selectedBackupConfigId.value = 1
      await flushPromises()
      form.searchPickerSources('192.0.2.2')
      await vi.advanceTimersByTimeAsync(251)
      expect(form.backupSourceOptions.value.map((row) => row.backupConfigId)).toEqual([1, 2])
      expect(mocks.listBackupSourcePickerSources).toHaveBeenLastCalledWith(expect.objectContaining({
        page: 1,
        search: '192.0.2.2',
      }))
    } finally {
      wrapper.unmount()
    }
  })

  it('loads snapshot pages by config and searches by the visible Snapshot ID', async () => {
    const { form, wrapper } = mountForm(null, 'concrete', true)
    const first = snapshotFixture()
    const second = { ...snapshotFixture(), id: 72, snapshot_uid: 'bss-00214df23034b288b9c' }
    try {
      mocks.listBackupSourceSnapshots
        .mockResolvedValueOnce({ count: 2, results: [first] })
        .mockResolvedValueOnce({ count: 2, results: [second] })
        .mockResolvedValueOnce({ count: 1, results: [second] })
      form.selectedBackupConfigId.value = 42
      await flushPromises()
      expect(form.snapshotPickerValue.value).toBe(71)
      expect(form.snapshotPickerHasMore.value).toBe(true)
      await form.loadPickerSnapshots(true)
      expect(form.snapshotsForSelectedBackupSource.value.map((row) => row.id)).toEqual([71, 72])
      form.searchPickerSnapshots('bss-00214')
      await vi.advanceTimersByTimeAsync(251)
      expect(mocks.listBackupSourceSnapshots).toHaveBeenLastCalledWith(expect.objectContaining({
        backup_config_id: 42,
        snapshot_uid: 'bss-00214',
        page: 1,
      }))
      expect(form.effectiveSnapshotId.value).toBe(71)
    } finally {
      wrapper.unmount()
    }
  })

  it('defaults to Available without hiding newer Partial snapshots', async () => {
    const partial = { ...snapshotFixture(), id: 72, status: 'partial' }
    const available = snapshotFixture()
    const { form, wrapper } = mountForm(null, 'concrete', true)
    mocks.listBackupSourceSnapshots.mockResolvedValueOnce({ count: 2, results: [partial, available] })
    try {
      await flushPromises()
      expect(mocks.listBackupSourceSnapshots).toHaveBeenCalledWith(expect.objectContaining({
        status: 'available,partial',
      }))
      expect(form.snapshotsForSelectedBackupSource.value.map((row) => row.id)).toEqual([72, 71])
      expect(form.snapshotPickerValue.value).toBe(71)
    } finally {
      wrapper.unmount()
    }
  })

  it('finds the latest Available even when page one contains only Partial snapshots', async () => {
    const partial = { ...snapshotFixture(), id: 72, status: 'partial' }
    const available = snapshotFixture()
    const { form, wrapper } = mountForm(null, 'concrete', true)
    mocks.listBackupSourceSnapshots.mockResolvedValueOnce({ count: 31, results: [partial] })
      .mockResolvedValueOnce({ count: 1, results: [available] })
    try {
      await flushPromises()
      expect(mocks.listBackupSourceSnapshots).toHaveBeenLastCalledWith(expect.objectContaining({
        status: 'available', page: 1, page_size: 1,
      }))
      expect(form.snapshotPickerValue.value).toBe(71)
      expect(form.snapshotsForSelectedBackupSource.value.map((row) => row.id)).toEqual([71, 72])
      expect(form.loadedSnapshotCount.value).toBe(1)
    } finally {
      wrapper.unmount()
    }
  })

  it('requires an explicit choice when only Partial snapshots exist and exposes only successful paths', async () => {
    const partial = snapshotFixture()
    partial.status = 'partial'
    partial.directories!.push(
      { ...partial.directories![0], id: 32, source_path: '/failed', status: 'failed' },
      { ...partial.directories![0], id: 33, source_path: '/missing', kopia_snapshot_id: '' },
    )
    const { form, wrapper } = mountForm(null, 'concrete', true)
    mocks.getSnapshot.mockResolvedValue(partial)
    mocks.listBackupSourceSnapshots.mockResolvedValueOnce({ count: 1, results: [partial] })
      .mockResolvedValueOnce({ count: 0, results: [] })
    try {
      await flushPromises()
      expect(form.snapshotPickerValue.value).toBeNull()
      form.snapshotPickerValue.value = partial.id
      await flushPromises()
      expect(form.snapshotDirectories.value.map((row) => row.id)).toEqual([31])
      const roots: unknown[][] = []
      await form.loadBackupScopePickerNode({ level: 0, data: {} }, (nodes) => roots.push(nodes))
      expect(roots[0]).toEqual([expect.objectContaining({ directoryId: 31 })])
      const entryId = form.backupScopeEntries.value[0].id
      form.pickBackupScopeForEntry(entryId, {
        id: 'failed', directoryId: 32, path: '/failed', label: 'failed', type: 'dir', isLeaf: false,
      })
      expect(form.backupScopeEntries.value[0].directoryId).toBeNull()
      form.updateBackupScopeEntryInput(entryId, '/failed')
      expect(await form.validateBackupScopeEntry(entryId, false)).toBe(false)
      form.backupScopeEntries.value[0].directoryId = 32
      expect(await form.validateBackupScopeEntry(entryId, false)).toBe(false)
      form.updateBackupScopeEntryInput(entryId, '/root/datatest')
      expect(await form.validateBackupScopeEntry(entryId, false)).toBe(true)
      expect(form.backupScopeEntries.value[0].directoryId).toBe(31)
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('ignores an older source search response after the query changes', async () => {
    const { form, wrapper } = mountForm(null, 'concrete', true)
    let resolveOld!: (value: { count: number; results: never[] }) => void
    try {
      mocks.listBackupSourcePickerSources
        .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve }))
        .mockResolvedValueOnce({
          count: 1,
          results: [{
            backup_config_id: 9,
            source_type: 'nas',
            source_ref_id: 9,
            source_display_name: 'New NAS',
            source_address: 'nas.example.internal',
          }],
        })
      form.searchPickerSources('old')
      await vi.advanceTimersByTimeAsync(251)
      form.searchPickerSources('nas.example')
      await vi.advanceTimersByTimeAsync(251)
      resolveOld({ count: 0, results: [] })
      await flushPromises()
      expect(form.backupSourceOptions.value.map((row) => row.backupConfigId)).toEqual([9])
    } finally {
      wrapper.unmount()
    }
  })

  it('allows retrying the same source page after a request failure', async () => {
    const { form, wrapper } = mountForm(null, 'concrete', true)
    try {
      mocks.listBackupSourcePickerSources
        .mockRejectedValueOnce(new Error('temporary error'))
        .mockResolvedValueOnce({
          count: 1,
          results: [{
            backup_config_id: 9,
            source_type: 'nas',
            source_ref_id: 9,
            source_display_name: 'NAS',
            source_address: 'nas.internal',
          }],
        })
      await expect(form.loadSnapshots()).rejects.toThrow('temporary error')
      expect(form.sourcePickerError.value).toBe(true)
      form.loadMorePickerSources()
      await flushPromises()
      expect(form.sourcePickerError.value).toBe(false)
      expect(form.backupSourceOptions.value[0].label).toBe('NAS')
    } finally {
      wrapper.unmount()
    }
  })

  it('maps the source address into the Backup Source picker option', () => {
    const { form, wrapper } = mountForm(null, 'concrete')
    try {
      form.snapshots.value = [{ ...snapshotFixture(), source_address: '192.0.2.10' }]
      expect(form.backupSourceOptions.value[0]).toMatchObject({
        label: 'test-source',
        sourceType: 'agent',
        sourceAddress: '192.0.2.10',
      })
    } finally {
      wrapper.unmount()
    }
  })

  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getSnapshot.mockReset()
    vi.useFakeTimers()
    mocks.browseCopilotSnapshotDirectory.mockResolvedValue({ entries: [] })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('submits a selected snapshot as pinned', async () => {
    const { form, wrapper } = mountForm(null)
    try {
      await flushPromises()
      form.name.value = 'Pinned source'
      form.gatewayId.value = 6
      form.snapshotPickerValue.value = 71
      form.pickBackupScopeForEntry(form.backupScopeEntries.value[0].id, {
        id: '31:dir:/root/datatest',
        label: 'datatest',
        path: '/root/datatest',
        type: 'dir',
        directoryId: 31,
        isLeaf: false,
      })

      await expect(form.submit()).resolves.toBe(true)

      expect(mocks.createKnowledgeSource).toHaveBeenCalledWith(expect.objectContaining({
        backup_source_snapshot_id: 71,
        linked_version_mode: 'pinned',
        pinned_snapshot_id: 71,
      }))
    } finally {
      wrapper.unmount()
    }
  })

  it('uses the newest concrete snapshot by default for New Chat selection', async () => {
    const { form, wrapper } = mountForm(null, 'concrete')
    try {
      const older = snapshotFixture()
      older.id = 70
      older.created_at = '2026-07-30T00:00:00Z'
      const newer = snapshotFixture()
      newer.id = 71
      newer.created_at = '2026-07-31T00:00:00Z'
      form.snapshots.value = [older, newer]
      form.selectedBackupConfigId.value = newer.backup_config_id
      await flushPromises()

      expect(form.concreteSnapshotSelection.value).toBe(true)
      expect(form.snapshotPickerValue.value).toBe(newer.id)
      expect(form.effectiveSnapshotId.value).toBe(newer.id)
      expect(form.snapshotsForSelectedBackupSource.value.map((row) => row.id)).toEqual([71, 70])
    } finally {
      wrapper.unmount()
    }
  })

  it('loads every available snapshot before choosing the newest by completion time', async () => {
    const { form, wrapper } = mountForm(null, 'concrete')
    try {
      form.selectedBackupConfigId.value = null
      form.snapshotPickerValue.value = 'latest'
      await flushPromises()
      const newestCreated = snapshotFixture()
      newestCreated.id = 71
      newestCreated.finished_at = '2026-07-31T01:00:00Z'
      const latestFinished = snapshotFixture()
      latestFinished.id = 70
      latestFinished.created_at = '2026-07-30T00:00:00Z'
      latestFinished.finished_at = '2026-08-01T01:00:00Z'
      mocks.listBackupSourceSnapshots
        .mockResolvedValueOnce({ count: 2, results: [newestCreated] })
        .mockResolvedValueOnce({ count: 2, results: [latestFinished] })
      await form.loadSnapshots()
      form.selectedBackupConfigId.value = newestCreated.backup_config_id
      await flushPromises()

      expect(mocks.listBackupSourceSnapshots).toHaveBeenCalledTimes(2)
      expect(form.snapshotsForSelectedBackupSource.value.map((row) => row.id)).toEqual([70, 71])
      expect(form.snapshotPickerValue.value).toBe(70)
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps a manually chosen snapshot on refresh and falls back if it disappears', async () => {
    const { form, wrapper } = mountForm(null, 'concrete')
    try {
      const oldSnapshot = snapshotFixture()
      oldSnapshot.id = 70
      oldSnapshot.created_at = '2026-07-30T00:00:00Z'
      const newSnapshot = snapshotFixture()
      form.snapshots.value = [newSnapshot, oldSnapshot]
      await flushPromises()
      form.snapshotPickerValue.value = oldSnapshot.id
      expect(form.effectiveSnapshotId.value).toBe(oldSnapshot.id)

      form.snapshots.value = [newSnapshot, { ...oldSnapshot }]
      await flushPromises()
      expect(form.snapshotPickerValue.value).toBe(oldSnapshot.id)

      form.snapshots.value = [newSnapshot]
      await flushPromises()
      expect(form.snapshotPickerValue.value).toBe(newSnapshot.id)
    } finally {
      wrapper.unmount()
    }
  })

  it('submits latest mode without a pinned snapshot', async () => {
    const { form, wrapper } = mountForm(null)
    try {
      await flushPromises()
      form.name.value = 'Latest source'
      form.gatewayId.value = 6
      form.snapshotPickerValue.value = 'latest'
      form.pickBackupScopeForEntry(form.backupScopeEntries.value[0].id, {
        id: '31:dir:/root/datatest',
        label: 'datatest',
        path: '/root/datatest',
        type: 'dir',
        directoryId: 31,
        isLeaf: false,
      })

      await expect(form.submit()).resolves.toBe(true)

      expect(mocks.createKnowledgeSource).toHaveBeenCalledWith(expect.objectContaining({
        backup_source_snapshot_id: 71,
        linked_version_mode: 'latest',
        pinned_snapshot_id: null,
      }))
    } finally {
      wrapper.unmount()
    }
  })

  it('does not warn when blur is caused by opening the scope picker', async () => {
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      const validation = form.validateBackupScopeEntryOnBlur(entryId)
      form.setBackupScopePickerOpen(entryId, true)

      await vi.runAllTimersAsync()

      await expect(validation).resolves.toBe(false)
      expect(mocks.warning).not.toHaveBeenCalled()
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('accepts a tree selection that lands after the input blur event', async () => {
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      const validation = form.validateBackupScopeEntryOnBlur(entryId)
      form.pickBackupScopeForEntry(entryId, {
        id: '31:dir:/root/datatest',
        label: 'datatest',
        path: '/root/datatest',
        type: 'dir',
        directoryId: 31,
        isLeaf: false,
      })

      await vi.runAllTimersAsync()

      await expect(validation).resolves.toBe(true)
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest',
        directoryId: 31,
        pathType: 'dir',
      })
      expect(mocks.warning).not.toHaveBeenCalled()
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('still validates a manually entered source path after a real blur', async () => {
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
      const validation = form.validateBackupScopeEntryOnBlur(entryId)

      await vi.runAllTimersAsync()

      await expect(validation).resolves.toBe(true)
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledWith(31, {
        backupSourceSnapshotId: 71,
        gatewayLinkId: 17,
        path: 'docs',
        limit: 1,
      }, expect.any(AbortSignal))
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/docs',
        directoryId: 31,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('validates a manual path beneath a POSIX root snapshot', async () => {
    const { form, wrapper } = mountForm()
    try {
      const rootSnapshot = snapshotFixture()
      rootSnapshot.directories = (rootSnapshot.directories || []).map((directory) => ({
        ...directory,
        source_path: '/',
      }))
      form.snapshots.value = [rootSnapshot]
      form.snapshotDetail.value = rootSnapshot

      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/documents/report.txt')

      await expect(form.validateBackupScopeEntry(entryId)).resolves.toBe(true)
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledWith(31, {
        backupSourceSnapshotId: 71,
        gatewayLinkId: 17,
        path: 'documents/report.txt',
        limit: 1,
      }, expect.any(AbortSignal))
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/documents/report.txt',
        directoryId: 31,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('validates a manual path when the picker closes without a selection', async () => {
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
      const blurValidation = form.validateBackupScopeEntryOnBlur(entryId)
      form.setBackupScopePickerOpen(entryId, true)

      await vi.runAllTimersAsync()
      await expect(blurValidation).resolves.toBe(false)
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()

      form.setBackupScopePickerOpen(entryId, false)
      await vi.runAllTimersAsync()
      await flushPromises()

      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledWith(31, {
        backupSourceSnapshotId: 71,
        gatewayLinkId: 17,
        path: 'docs',
        limit: 1,
      }, expect.any(AbortSignal))
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/docs',
        directoryId: 31,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('deduplicates picker-close and blur validation from the same outside click', async () => {
    let resolveBrowse!: (value: { entries: never[] }) => void
    mocks.browseCopilotSnapshotDirectory.mockReturnValueOnce(
      new Promise((resolve) => { resolveBrowse = resolve }),
    )
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
      form.setBackupScopePickerOpen(entryId, true)

      const blurValidation = form.validateBackupScopeEntryOnBlur(entryId)
      form.setBackupScopePickerOpen(entryId, false)
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()

      await vi.runAllTimersAsync()
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledTimes(1)
      resolveBrowse({ entries: [] })

      await expect(blurValidation).resolves.toBe(false)
      await flushPromises()
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledTimes(1)
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/docs',
        directoryId: 31,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('deduplicates the same validation when picker-close arrives before blur', async () => {
    let resolveBrowse!: (value: { entries: never[] }) => void
    mocks.browseCopilotSnapshotDirectory.mockReturnValueOnce(
      new Promise((resolve) => { resolveBrowse = resolve }),
    )
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
      form.setBackupScopePickerOpen(entryId, true)

      form.setBackupScopePickerOpen(entryId, false)
      const blurValidation = form.validateBackupScopeEntryOnBlur(entryId)
      expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()

      await vi.runAllTimersAsync()
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledTimes(1)
      resolveBrowse({ entries: [] })

      await expect(blurValidation).resolves.toBe(true)
      expect(mocks.browseCopilotSnapshotDirectory).toHaveBeenCalledTimes(1)
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/docs',
        directoryId: 31,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('does not let an older async validation overwrite a newer tree selection', async () => {
    let resolveBrowse!: (value: { entries: never[] }) => void
    mocks.browseCopilotSnapshotDirectory.mockReturnValueOnce(
      new Promise((resolve) => { resolveBrowse = resolve }),
    )
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/old')
      const staleValidation = form.validateBackupScopeEntry(entryId)
      form.pickBackupScopeForEntry(entryId, {
        id: '31:dir:/root/datatest/new',
        label: 'new',
        path: '/root/datatest/new',
        type: 'dir',
        directoryId: 31,
        isLeaf: false,
      })
      resolveBrowse({ entries: [] })

      await expect(staleValidation).resolves.toBe(false)
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/new',
        directoryId: 31,
        pathType: 'dir',
      })
      expect(mocks.error).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('lets only the latest request report the result for an unchanged path', async () => {
    let rejectFirst!: (reason: Error) => void
    let resolveSecond!: (value: { entries: never[] }) => void
    mocks.browseCopilotSnapshotDirectory
      .mockReturnValueOnce(new Promise((_resolve, reject) => { rejectFirst = reject }))
      .mockReturnValueOnce(new Promise((resolve) => { resolveSecond = resolve }))
    const { form, wrapper } = mountForm()
    try {
      const entryId = form.backupScopeEntries.value[0].id
      form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
      const firstValidation = form.validateBackupScopeEntry(entryId)
      const secondValidation = form.validateBackupScopeEntry(entryId)

      resolveSecond({ entries: [] })
      await expect(secondValidation).resolves.toBe(true)
      rejectFirst(new Error('stale request failed'))

      await expect(firstValidation).resolves.toBe(false)
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        path: '/root/datatest/docs',
        directoryId: 31,
      })
      expect(mocks.error).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('cancels a scheduled blur validation when the form unmounts', async () => {
    const { form, wrapper } = mountForm()
    const entryId = form.backupScopeEntries.value[0].id
    form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
    const validation = form.validateBackupScopeEntryOnBlur(entryId)

    wrapper.unmount()
    await vi.runAllTimersAsync()

    await expect(validation).resolves.toBe(false)
    expect(mocks.browseCopilotSnapshotDirectory).not.toHaveBeenCalled()
    expect(mocks.warning).not.toHaveBeenCalled()
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('ignores a successful validation result after the form unmounts', async () => {
    let resolveBrowse!: (value: { entries: never[] }) => void
    mocks.browseCopilotSnapshotDirectory.mockReturnValueOnce(
      new Promise((resolve) => { resolveBrowse = resolve }),
    )
    const { form, wrapper } = mountForm()
    const entryId = form.backupScopeEntries.value[0].id
    form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
    const validation = form.validateBackupScopeEntry(entryId)

    wrapper.unmount()
    resolveBrowse({ entries: [] })

    await expect(validation).resolves.toBe(false)
    expect(form.backupScopeEntries.value[0]).toMatchObject({
      path: '/root/datatest/docs',
      directoryId: null,
    })
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('suppresses a failed validation result after the form unmounts', async () => {
    let rejectBrowse!: (reason: Error) => void
    mocks.browseCopilotSnapshotDirectory.mockReturnValueOnce(
      new Promise((_resolve, reject) => { rejectBrowse = reject }),
    )
    const { form, wrapper } = mountForm()
    const entryId = form.backupScopeEntries.value[0].id
    form.updateBackupScopeEntryInput(entryId, '/root/datatest/docs')
    const validation = form.validateBackupScopeEntry(entryId)

    wrapper.unmount()
    rejectBrowse(new Error('request completed after navigation'))

    await expect(validation).resolves.toBe(false)
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('treats an aborted directory browse as normal form disposal', async () => {
    mocks.browseCopilotSnapshotDirectory.mockImplementationOnce(
      (_directoryId, _params, signal: AbortSignal) => new Promise((_resolve, reject) => {
        signal.addEventListener(
          'abort',
          () => reject(new DOMException('Aborted', 'AbortError')),
          { once: true },
        )
      }),
    )
    const { form, wrapper } = mountForm()
    const resolvedNodes: unknown[][] = []
    const browse = form.loadBackupScopePickerNode(
      {
        level: 1,
        data: {
          id: '31:dir:/root/datatest',
          label: 'datatest',
          path: '/root/datatest',
          type: 'dir',
          directoryId: 31,
          browsePath: '',
          sourceRootPath: '/root/datatest',
          isLeaf: false,
        },
      },
      (nodes) => resolvedNodes.push(nodes),
    )

    wrapper.unmount()
    await browse

    expect(resolvedNodes).toEqual([[]])
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('preserves a browsed file size for selection preview', async () => {
    mocks.browseCopilotSnapshotDirectory.mockResolvedValueOnce({
      entries: [{
        name: 'report.pdf',
        path: 'reports/report.pdf',
        type: 'file',
        size_bytes: 4096,
        size_known: true,
      }],
    })
    const { form, wrapper } = mountForm()
    try {
      const resolvedNodes: Array<Array<{ sizeBytes?: number }>> = []
      await form.loadBackupScopePickerNode(
        {
          level: 1,
          data: {
            id: '31:dir:/root/datatest',
            label: 'datatest',
            path: '/root/datatest',
            type: 'dir',
            directoryId: 31,
            browsePath: '',
            sourceRootPath: '/root/datatest',
            isLeaf: false,
          },
        },
        (nodes) => resolvedNodes.push(nodes),
      )

      const fileNode = resolvedNodes[0][0]
      expect(fileNode).toMatchObject({ sizeBytes: 4096 })
      form.pickBackupScopeForEntry(
        form.backupScopeEntries.value[0].id,
        fileNode as Parameters<typeof form.pickBackupScopeForEntry>[1],
      )
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        knownSizeBytes: 4096,
        knownFileCount: 1,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps a browsed file size unknown when the reader omits size metadata', async () => {
    mocks.browseCopilotSnapshotDirectory.mockResolvedValueOnce({
      entries: [{
        name: 'legacy.bin',
        path: 'legacy.bin',
        type: 'file',
        size_bytes: 0,
        size_known: false,
      }],
    })
    const { form, wrapper } = mountForm()
    try {
      const resolvedNodes: Array<Array<{ sizeBytes?: number }>> = []
      await form.loadBackupScopePickerNode(
        {
          level: 1,
          data: {
            id: '31:dir:/root/datatest',
            label: 'datatest',
            path: '/root/datatest',
            type: 'dir',
            directoryId: 31,
            browsePath: '',
            sourceRootPath: '/root/datatest',
            isLeaf: false,
          },
        },
        (nodes) => resolvedNodes.push(nodes),
      )

      const fileNode = resolvedNodes[0][0]
      expect(fileNode.sizeBytes).toBeUndefined()
      form.pickBackupScopeForEntry(
        form.backupScopeEntries.value[0].id,
        fileNode as Parameters<typeof form.pickBackupScopeForEntry>[1],
      )
      expect(form.backupScopeEntries.value[0]).toMatchObject({
        knownSizeBytes: null,
        knownFileCount: 1,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('treats an old browse response without size_known as unknown', async () => {
    mocks.browseCopilotSnapshotDirectory.mockResolvedValueOnce({
      entries: [{
        name: 'rolling-upgrade.bin',
        path: 'rolling-upgrade.bin',
        type: 'file',
        size_bytes: 0,
      }],
    })
    const { form, wrapper } = mountForm()
    try {
      const resolvedNodes: Array<Array<{ sizeBytes?: number }>> = []
      await form.loadBackupScopePickerNode(
        {
          level: 1,
          data: {
            id: '31:dir:/root/datatest',
            label: 'datatest',
            path: '/root/datatest',
            type: 'dir',
            directoryId: 31,
            browsePath: '',
            sourceRootPath: '/root/datatest',
            isLeaf: false,
          },
        },
        (nodes) => resolvedNodes.push(nodes),
      )

      expect(resolvedNodes[0][0].sizeBytes).toBeUndefined()
    } finally {
      wrapper.unmount()
    }
  })
})
