// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../locales/en'
import { useSnapshotDownloadAccess } from '../../composables/useSnapshotDownloadAccess'
import type { BackupSourceSnapshot } from '../../lib/protectionBackupConfigApi'
import BackupDataBrowser from './BackupDataBrowser.vue'
import SnapshotPointDetailPanel from './components/SnapshotPointDetailPanel.vue'

const mocks = vi.hoisted(() => ({
  createDownload: vi.fn(), browse: vi.fn(), artifactUrl: vi.fn(), getTask: vi.fn(),
  snapshot: vi.fn(), listSnapshots: vi.fn(), listSources: vi.fn(), refresh: vi.fn(),
}))
vi.mock('../../composables/useSnapshotDownloadAccess', () => ({
  useSnapshotDownloadAccess: vi.fn(),
}))
vi.mock('../../composables/useProtectionSideNav', () => ({
  useProtectionSideNav: () => [],
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({
    path: '/protection/backups/browse/agent/1',
    params: { sourceType: 'agent', sourceRefId: '1' }, query: { snapshot: '101' },
  }),
  useRouter: () => ({ replace: vi.fn().mockResolvedValue(undefined), push: vi.fn() }),
  onBeforeRouteLeave: vi.fn(),
}))
vi.mock('../../composables/useAuth', async () => {
  const { ref } = await import('vue')
  return { currentUser: ref(null), getEffectiveOrgKey: () => '' }
})
vi.mock('../../lib/api', () => ({
  apiErrorMessage: () => 'Request failed',
  isAbortError: (error: unknown) => error instanceof DOMException && error.name === 'AbortError',
}))
vi.mock('../../lib/protectionBackupConfigApi', () => ({
  browseBackupSnapshotDirectory: mocks.browse,
  createBackupSnapshotDownloadTask: mocks.createDownload,
  createSnapshotArtifactDownloadUrl: mocks.artifactUrl,
  getBackupSourceSnapshot: mocks.snapshot,
  listBackupSourceSnapshots: mocks.listSnapshots,
}))
vi.mock('../../lib/sourceApi', () => ({ listBackupSelectableSources: mocks.listSources }))
vi.mock('../../lib/taskApi', () => ({ getTask: mocks.getTask }))
vi.mock('../../lib/toast/store', () => ({ pushToast: vi.fn() }))

const allowed = ref(false)
const wrappers: ReturnType<typeof mount>[] = []
const snapshot = {
  id: 101, snapshot_uid: 'snapshot-101', backup_config_id: 85, backup_config_name: 'My backup',
  source_type: 'agent', source_ref_id: 1, source_display_name: 'Host',
  repository_id: 9, repository_display_name: 'Repository', repository_endpoint_type: 'external',
  repository_endpoint: '', task_id: 1, task_uuid: 'task-1', trigger_type: 'manual',
  status: 'available', created_at: '2026-12-04T00:00:00Z',
  directory_count: 1, successful_directory_count: 1, failed_directory_count: 0,
  kopia_snapshot_count: 1, total_size_bytes: 1024, file_count: 1, dir_count: 0,
  download_limits: { max_selected_items: 100, max_logical_size_bytes: 1024 * 1024 },
  directories: [{
    id: 201, backup_config_dir_id: 1, source_path: '/data/report.txt', path_type: 'file',
    display_name: 'report.txt', repository_id: 9, kopia_snapshot_id: 'kopia-snapshot',
    status: 'available', created_at: '2026-12-04T00:00:00Z', size_bytes: 1024,
    file_count: 1, dir_count: 0,
  }],
} as BackupSourceSnapshot

beforeEach(() => {
  vi.clearAllMocks()
  allowed.value = false
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('matchMedia', () => ({
    matches: false, addEventListener() {}, removeEventListener() {},
  }))
  vi.mocked(useSnapshotDownloadAccess).mockReturnValue({
    canDownload: allowed,
    refresh: mocks.refresh,
  })
  mocks.snapshot.mockResolvedValue(snapshot)
  mocks.listSnapshots.mockResolvedValue({ count: 1, results: [snapshot] })
  mocks.listSources.mockResolvedValue({ count: 1, results: [{
    id: 'agent:1', name: 'Host', kind: 'agent', availability: 'online',
  }] })
  mocks.browse.mockResolvedValue({ entries: [], path: '', has_more: false })
  mocks.refresh.mockResolvedValue(undefined)
  mocks.createDownload.mockRejectedValue({ status: 403, message: 'Forbidden' })
})

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount())
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe.each([
  { name: 'snapshot drawer', component: SnapshotPointDetailPanel, prefix: 'snapshot-point-detail' },
  { name: 'standalone browser', component: BackupDataBrowser, prefix: 'backup-data-browser' },
])('$name download permissions', ({ component, prefix }) => {
  const root = `.${prefix}-source-tree`
  const rootCheckbox = `${root} .el-checkbox input`
  const rootPath = `.${prefix}-source-tree__path`

  async function render(row = snapshot) {
    mocks.snapshot.mockResolvedValue(row)
    mocks.listSnapshots.mockResolvedValue({ count: 1, results: [row] })
    const wrapper = mount(component, {
      props: component === SnapshotPointDetailPanel ? { snapshot: row, hostOnline: true } : {},
      global: {
        plugins: [ElementPlus, createI18n({ legacy: false, locale: 'en', messages: { en } })],
        stubs: {
          ModulePage: { template: '<div><slot /></div>' },
          ElDrawer: { template: '<div><slot name="header" /><slot /></div>' },
          SnapshotDownloadLimitsPopover: true,
          HflPagination: true,
        },
        directives: { 'table-column-resize': {}, 'table-overflow-title': {} },
      },
    })
    wrappers.push(wrapper)
    await vi.waitFor(() => expect(wrapper.find(root).exists()).toBe(true))
    return wrapper
  }

  function downloadButton(wrapper: ReturnType<typeof mount>) {
    return wrapper.findAll('button').find(
      (button) => button.text() === en.protection.backupsPage.snapshotBrowserDownloadSelected,
    )
  }

  it('preserves browsing while hiding all download-only controls for read-only users', async () => {
    const wrapper = await render()
    expect(downloadButton(wrapper)).toBeUndefined()
    expect(wrapper.findAll(`${root} .el-checkbox`)).toHaveLength(0)
    expect(wrapper.find(`${root} .${prefix}-source-tree__header-selected`).exists()).toBe(false)
    expect(wrapper.get(root).classes()).toContain('is-readonly')
    await wrapper.get(rootPath).trigger('click')
    await flushPromises()
    expect(wrapper.find(`.${prefix}-source-tree__children`).exists()).toBe(true)
    expect(wrapper.text()).toContain('report.txt')
    expect(wrapper.findAll(`${root} .el-checkbox`)).toHaveLength(0)
    expect(mocks.createDownload).not.toHaveBeenCalled()
  })

  it('shows download selection only after the resource grant is available', async () => {
    const wrapper = await render()
    allowed.value = true
    await flushPromises()
    expect(downloadButton(wrapper)).toBeDefined()
    expect(downloadButton(wrapper)!.attributes('disabled')).toBeDefined()
    await wrapper.get(rootCheckbox).setValue(true)
    expect(downloadButton(wrapper)!.attributes('disabled')).toBeUndefined()
  })

  it('keeps directory trees browsable without showing tree selection controls', async () => {
    const row = {
      ...snapshot,
      directories: [{ ...snapshot.directories![0]!, path_type: 'directory' }],
    }
    const wrapper = await render(row)
    await wrapper.get(rootPath).trigger('click')
    await vi.waitFor(() => expect(mocks.browse).toHaveBeenCalled())
    expect(wrapper.findComponent({ name: 'ElTree' }).props('showCheckbox')).toBe(false)
    expect(wrapper.findAll(`${root} .el-checkbox`)).toHaveLength(0)
  })

  it('clears selection when permission is revoked without preventing directory browsing', async () => {
    allowed.value = true
    const wrapper = await render()
    await wrapper.get(rootCheckbox).setValue(true)
    allowed.value = false
    await flushPromises()
    expect(downloadButton(wrapper)).toBeUndefined()
    await wrapper.get(rootPath).trigger('click')
    expect(wrapper.find(`.${prefix}-source-tree__children`).exists()).toBe(true)
    allowed.value = true
    await flushPromises()
    expect(downloadButton(wrapper)!.attributes('disabled')).toBeDefined()
    expect(mocks.createDownload).not.toHaveBeenCalled()
  })

  it('invalidates stale capability hints after an authoritative download rejection', async () => {
    allowed.value = true
    mocks.refresh.mockImplementation(() => {
      allowed.value = false
      return Promise.resolve()
    })
    const wrapper = await render()
    await wrapper.get(rootCheckbox).setValue(true)
    await downloadButton(wrapper)!.trigger('click')
    await vi.waitFor(() => expect(mocks.refresh).toHaveBeenCalledWith({ invalidate: true }))
    expect(mocks.createDownload).toHaveBeenCalledWith(101, [{ directory_id: 201, paths: [''] }])
    await flushPromises()
    expect(downloadButton(wrapper)).toBeUndefined()
    expect(mocks.artifactUrl).not.toHaveBeenCalled()
  })

  it('does not continue an in-flight download after permission is lost', async () => {
    let finish!: (task: { task_uuid: string }) => void
    mocks.createDownload.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    allowed.value = true
    const wrapper = await render()
    await wrapper.get(rootCheckbox).setValue(true)
    await downloadButton(wrapper)!.trigger('click')
    await vi.waitFor(() => expect(mocks.createDownload).toHaveBeenCalledOnce())
    allowed.value = false
    await flushPromises()
    finish({ task_uuid: 'download-task' })
    await flushPromises()
    expect(mocks.getTask).not.toHaveBeenCalled()
    expect(mocks.artifactUrl).not.toHaveBeenCalled()
  })

  it('does not start a native download if access is lost while issuing its file URL', async () => {
    let finish!: (result: { url: string }) => void
    mocks.createDownload.mockResolvedValueOnce({ task_uuid: 'download-task' })
    mocks.getTask.mockResolvedValueOnce({ status: 'success', result_payload: { artifact_id: 901 } })
    mocks.artifactUrl.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    const nativeClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    allowed.value = true
    const wrapper = await render()
    await wrapper.get(rootCheckbox).setValue(true)
    await downloadButton(wrapper)!.trigger('click')
    await vi.waitFor(() => expect(mocks.artifactUrl).toHaveBeenCalledWith(901))
    allowed.value = false
    await flushPromises()
    // A later grant must not resume an operation canceled in the old context.
    allowed.value = true
    await flushPromises()
    finish({ url: '/signed-snapshot-file' })
    await flushPromises()
    expect(nativeClick).not.toHaveBeenCalled()
  })
})
