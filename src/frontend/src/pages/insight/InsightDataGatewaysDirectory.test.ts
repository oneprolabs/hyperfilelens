// @vitest-environment jsdom

import { flushPromises, shallowMount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  directory: vi.fn(),
  status: vi.fn(),
  health: vi.fn(),
  platformList: vi.fn(),
  latest: vi.fn(),
  capacities: vi.fn(),
  patchCapacity: vi.fn(),
  profile: vi.fn(),
  lifecycleRun: vi.fn(),
  lifecycleRestore: vi.fn(),
  lifecycleCanUpgrade: vi.fn(),
  tenantPermitted: vi.fn(),
  permissions: [] as string[],
  error: vi.fn(),
  route: { path: '/insight/data-gateways', query: {} },
  lifecyclePatch: null as null | ((rows: unknown[]) => void),
}))
const tenantCanCreate = ref(false)
vi.mock('../../composables/useResourceCapabilities', () => ({
  useResourceCapabilities: () => ({
    canCreate: (kind: string) => kind === 'node:gateway' && tenantCanCreate.value,
    permitted: (...args: unknown[]) => mocks.tenantPermitted(...args),
  }),
}))
vi.mock('../../composables/useDeployProfile', () => ({
  getCachedDeployProfile: () => ({ platform_permissions: mocks.permissions }),
  fetchDeployProfile: () => mocks.profile(),
}))

vi.mock('vue-router', async (original) => ({
  ...await original<typeof import('vue-router')>(),
  useRoute: () => mocks.route,
  useRouter: () => ({ replace: vi.fn() }),
  onBeforeRouteLeave: vi.fn(),
}))
vi.mock('vue-i18n', async (original) => ({
  ...await original<typeof import('vue-i18n')>(),
  useI18n: () => ({ t: (key: string) => key }),
}))
vi.mock('../../lib/lensApi', async (original) => ({
  ...await original<typeof import('../../lib/lensApi')>(),
  listLensGatewayDirectory: mocks.directory,
  refreshLensGatewayDirectoryStatus: mocks.status,
  fetchLensHealth: mocks.health,
  listLensGateways: mocks.platformList,
}))
vi.mock('../../lib/nodeApi', async (original) => ({
  ...await original<typeof import('../../lib/nodeApi')>(),
  fetchLatestAgentVersion: mocks.latest,
  updateNode: vi.fn(),
}))
vi.mock('element-plus', async (original) => ({
  ...await original<typeof import('element-plus')>(),
  ElMessage: { error: mocks.error, success: vi.fn(), warning: vi.fn() },
}))
vi.mock('../../composables/useListTableLayout', () => ({
  useListTableLayout: () => ({
    tableMaxHeight: 400, layoutTable: vi.fn(), handleTableScroll: vi.fn(),
  }),
}))
vi.mock('../../lib/uiDefer', () => ({
  afterOverlayDismiss: () => Promise.resolve(),
}))
vi.mock('../../composables/useNodeLifecycleOps', () => ({
  useNodeLifecycleOps: (options: { onLifecyclePatch: (rows: unknown[]) => void }) => {
    mocks.lifecyclePatch = options.onLifecyclePatch
    return {
      activeBatchNodeIds: ref(new Set([999])),
      upgradeConfirmOpen: ref(false),
      upgradeConfirmPreview: ref(null),
      lastStartErrors: ref([]),
      snapshot: {},
      restorePersisted: mocks.lifecycleRestore,
      runBatch: mocks.lifecycleRun,
      mergeNodeListDuringLifecycleBatch: (rows: unknown[]) => rows,
      canUpgradeNode: mocks.lifecycleCanUpgrade,
    }
  },
}))
vi.mock('../../platform-ops/lib/platformOpsApi', async (original) => ({
  ...await original<typeof import('../../platform-ops/lib/platformOpsApi')>(),
  fetchPublicGatewayCapacities: mocks.capacities,
  patchPublicGatewayCapacity: mocks.patchCapacity,
}))

import InsightDataGateways from './InsightDataGateways.vue'
import { applyGatewayDirectoryStatus } from '../../lib/gatewayDirectory'
import { isGatewayConnectivityOnline } from '../../lib/gatewayDisplayStatus'
import type { LensGatewayDirectoryStatus, LensGatewayInsight } from '../../lib/lensApi'
import type { AgentReleaseStatus } from '../../types/node'

const platformPermission = {
  view: 'platform.ai_engine.data_gateways.view',
  manage: 'platform.ai_engine.data_gateways.manage',
  remove: 'platform.ai_engine.data_gateways.delete',
  capacity: 'platform.ai_engine.data_gateway_capacity.manage',
}

const availableUpgrade: AgentReleaseStatus = {
  current_version: '0.1.0',
  target_version: '0.2.0',
  update_available: true,
  upgrade_version_allowed: true,
}

function gateway(id = 295): LensGatewayInsight {
  return {
    id, name: `HFL Gateway ${id}`, role: 'gateway', status: 'active',
    ip_address: '192.0.2.1', ai_enabled: true, gateway_link_id: id + 1000,
    sl_lensnode_uuid: `sl-${id}`, lensnode_status: 'online',
    knowledge_source_count: 0, workspace_root: '/workspace',
    sidecar_status: 'online', hfl_agent_online: true, managed_by_hfl: true,
  }
}

function platformGateway(id = 295): LensGatewayInsight {
  return { ...gateway(id), scope: 'platform', origin: 'platform' }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

const wrappers: VueWrapper[] = []
type DirectoryTestState = {
  rows: LensGatewayInsight[]
  pagination: { page: number; pageSize: number; count: number }
  tableLoading: boolean
  busy: boolean
  search: string
  appliedSearch: string
  bridgeReady: boolean
  canAddGateway: boolean
  batchDisabled: boolean
  batchUpgradeDisabled: boolean
  showPlatformMoreActions: boolean
  platformPermissions: string[]
  selectedRows: LensGatewayInsight[]
  pendingDelete: LensGatewayInsight[]
  deleteOpen: boolean
  handleMoreAction: (action: 'remove' | 'upgrade' | 'maintenance') => Promise<void>
  confirmDelete: () => Promise<void>
  load: (options?: { forceStatus?: boolean }) => Promise<void>
  onPaginationPageChange: () => void
  onPaginationSizeChange: () => void
  refreshCurrentPageStatus: (force?: boolean) => void
  canManageGateway: (row: LensGatewayInsight) => boolean
  canSelectGateway: (row: LensGatewayInsight) => boolean
  canDeleteGateway: (row: LensGatewayInsight) => boolean
  canManageCapacity: (row: LensGatewayInsight) => boolean
  canUpgrade: (row: LensGatewayInsight) => boolean
  aiPhase: (row: LensGatewayInsight) => string
  openCapacityDialog: (row: LensGatewayInsight) => void
  submitCapacity: () => Promise<void>
  capacityTarget: LensGatewayInsight | null
  capacityUnlimited: boolean
  capacityDraft: number
}

function stateOf(wrapper: VueWrapper): DirectoryTestState {
  return (wrapper.vm.$ as unknown as { setupState: DirectoryTestState }).setupState
}

function mountPage() {
  const wrapper = shallowMount(InsightDataGateways, {
    global: {
      stubs: {
        RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
        'el-table': {
          props: ['data'],
          methods: { clearSelection() {} },
          template: '<div class="test-table"><span v-for="row in data" :key="row.id">{{ row.id }}</span><slot /></div>',
        },
        HflPagination: { props: ['total', 'currentPage', 'pageSize'], template: '<div />' },
        ElButton: { template: '<button><slot /></button>' },
        ElInput: true, ElTag: true, ElForm: true, ElFormItem: true,
        ElDropdown: { template: '<div class="test-more-actions"><slot /><slot name="dropdown" /></div>' },
        ElDropdownMenu: { template: '<div><slot /></div>' },
        ElDropdownItem: {
          props: ['command', 'disabled'],
          template: '<button :data-gateway-action="command" :disabled="disabled"><slot /></button>',
        },
        'el-table-column': {
          name: 'GatewayTableColumnStub',
          props: ['type', 'selectable'],
          template: '<div data-table-column :type="type" />',
        },
        'el-empty': true, 'el-dialog': true,
        'el-option': true, 'el-select': true,
      },
      directives: {
        loading: {}, 'table-overflow-title': {}, 'table-header-scroll-sync': {},
        'table-column-resize': {},
      },
    },
  })
  wrappers.push(wrapper)
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.route.path = '/insight/data-gateways'
  tenantCanCreate.value = false
  mocks.directory.mockResolvedValue({ count: 15, page: 1, page_size: 30, results: [gateway()] })
  mocks.status.mockResolvedValue([])
  mocks.latest.mockResolvedValue(null)
  mocks.health.mockResolvedValue({ lens: { configured: true, authenticated: true } })
  mocks.platformList.mockResolvedValue([])
  mocks.capacities.mockResolvedValue({ results: [] })
  mocks.patchCapacity.mockResolvedValue({ gateway_id: 295, capacity_bytes: -1 })
  mocks.lifecycleRun.mockResolvedValue(true)
  mocks.lifecycleCanUpgrade.mockReturnValue(false)
  mocks.tenantPermitted.mockReturnValue(false)
  mocks.permissions = Object.values(platformPermission)
  mocks.profile.mockImplementation(async () => ({ platform_permissions: mocks.permissions }))
})
afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  vi.useRealTimers()
})

describe('private Data Gateway server pagination', () => {
  it('hides Add until tenant creation capability is granted', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const link = 'a[href="/node/nodes/deploy?role=gateway"]'
    expect(wrapper.find(link).exists()).toBe(false)
    tenantCanCreate.value = true
    await flushPromises()
    expect(wrapper.find(link).exists()).toBe(true)
    tenantCanCreate.value = false
    await flushPromises()
    expect(wrapper.find(link).exists()).toBe(false)
  })

  it('does not use tenant creation capability for the public Gateway Add action', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = []
    tenantCanCreate.value = true
    const wrapper = mountPage()
    await flushPromises()
    expect(wrapper.find('a[href="/platform-ops/engine/gateways/add"]').exists()).toBe(false)
  })

  it('loads page 1 at 30/page and immediately shows Node 295 without waiting for extras or SL', async () => {
    mocks.latest.mockReturnValue(new Promise(() => {}))
    mocks.health.mockReturnValue(new Promise(() => {}))
    mocks.status.mockReturnValue(new Promise(() => {}))
    const wrapper = mountPage()
    await flushPromises()
    expect(mocks.directory).toHaveBeenCalledWith(expect.objectContaining({
      page: 1, page_size: 30, search: '',
    }))
    expect(wrapper.get('.test-table').text()).toBe('295')
    const state = stateOf(wrapper)
    expect(state.tableLoading).toBe(false)
    expect(state.busy).toBe(false)
    expect(state.pagination.count).toBe(15)
    expect(mocks.status).toHaveBeenCalledWith(expect.objectContaining({ gateway_ids: [295] }))
    expect(mocks.health).not.toHaveBeenCalled()
    expect(mocks.platformList).not.toHaveBeenCalled()
  })

  it('sends target pages and resets page on size/search changes; count is not row length', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.pagination.page = 2
    state.onPaginationPageChange()
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2, page_size: 30 }))
    // Server current-page results are not sliced a second time.
    expect(wrapper.get('.test-table').text()).toBe('295')
    state.pagination.pageSize = 10
    state.onPaginationSizeChange()
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({ page: 1, page_size: 10 }))
    state.pagination.page = 2
    state.search = 'Gateway 295'
    vi.useFakeTimers()
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({
      page: 1, page_size: 10, search: 'Gateway 295',
    }))
    expect(state.pagination.count).toBe(15)
  })

  it('manual refresh preserves page and size and explicitly refreshes current-page status', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.pagination.page = 2
    state.pagination.pageSize = 10
    await wrapper.get('.hfl-refresh-button').trigger('click')
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2, page_size: 10 }))
    expect(mocks.status).toHaveBeenLastCalledWith(expect.objectContaining({ gateway_ids: [295], force: true }))
  })

  it('failed status enrichment leaves rows and count intact and does not show list errors', async () => {
    mocks.status.mockRejectedValue(new Error('SL unavailable'))
    const wrapper = mountPage()
    await flushPromises()
    expect(wrapper.get('.test-table').text()).toBe('295')
    expect(stateOf(wrapper).pagination.count).toBe(15)
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('failed navigation restores the successful page instead of mislabelling retained rows', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.pagination.pageSize = 10
    mocks.directory.mockResolvedValueOnce({
      count: 15, page: 1, page_size: 10, results: [gateway(101)],
    })
    state.onPaginationSizeChange()
    await flushPromises()
    mocks.directory.mockRejectedValueOnce(new Error('directory unavailable'))
    state.pagination.page = 2
    state.onPaginationPageChange()
    await flushPromises()
    expect(state.pagination).toEqual({ page: 1, pageSize: 10, count: 15 })
    expect(wrapper.get('.test-table').text()).toBe('101')
    expect(state.busy).toBe(false)
    expect(mocks.error).toHaveBeenCalledTimes(1)
  })

  it('failed page-size change restores both page and size without reloading', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.pagination.page = 2
    state.pagination.pageSize = 10
    mocks.directory.mockResolvedValueOnce({
      count: 15, page: 2, page_size: 10, results: [gateway(102)],
    })
    await state.load()
    await flushPromises()
    mocks.directory.mockRejectedValueOnce(new Error('directory unavailable'))
    state.pagination.pageSize = 30
    state.onPaginationSizeChange()
    await flushPromises()
    expect(state.pagination).toEqual({ page: 2, pageSize: 10, count: 15 })
    expect(wrapper.get('.test-table').text()).toBe('102')
    expect(mocks.directory).toHaveBeenCalledTimes(3)
  })

  it('failed same-page refresh retains its paging conditions and rows', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    mocks.directory.mockRejectedValueOnce(new Error('directory unavailable'))
    await state.load()
    expect(state.pagination).toEqual({ page: 1, pageSize: 30, count: 15 })
    expect(wrapper.get('.test-table').text()).toBe('295')
  })

  it('failed search restores the successful filter without scheduling another request', async () => {
    vi.useFakeTimers()
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    mocks.directory.mockRejectedValueOnce(new Error('directory unavailable'))
    state.search = 'failed search'
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(state.search).toBe('')
    expect(state.appliedSearch).toBe('')
    expect(state.pagination.count).toBe(15)
    expect(wrapper.get('.test-table').text()).toBe('295')
    await vi.advanceTimersByTimeAsync(1000)
    expect(mocks.directory).toHaveBeenCalledTimes(2)
  })

  it('a failed request does not discard a newer unapplied search draft', async () => {
    vi.useFakeTimers()
    const request = deferred<unknown>()
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    mocks.directory.mockReturnValueOnce(request.promise)
    state.search = 'first search'
    await vi.advanceTimersByTimeAsync(900)
    state.search = 'newer draft'
    await flushPromises()
    request.reject(new Error('directory unavailable'))
    await flushPromises()
    expect(state.search).toBe('newer draft')
    expect(state.appliedSearch).toBe('')
    await vi.advanceTimersByTimeAsync(900)
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({
      page: 1, search: 'newer draft',
    }))
  })

  it('a superseded directory failure cannot roll back a newer successful page', async () => {
    const stale = deferred<unknown>()
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    mocks.directory.mockReturnValueOnce(stale.promise)
    state.pagination.page = 2
    const oldLoad = state.load()
    mocks.directory.mockResolvedValueOnce({
      count: 90, page: 3, page_size: 30, results: [gateway(103)],
    })
    state.pagination.page = 3
    await state.load()
    stale.reject(new Error('old failure after cancellation'))
    await oldLoad
    await flushPromises()
    expect(state.pagination).toEqual({ page: 3, pageSize: 30, count: 90 })
    expect(wrapper.get('.test-table').text()).toBe('103')
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it.each([15, 0])('empty page after deletion reloads the last valid page (total %i)', async (count) => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.pagination.page = 3
    state.pagination.pageSize = 10
    mocks.directory
      .mockResolvedValueOnce({ count, page: 3, page_size: 10, results: [] })
      .mockResolvedValueOnce({ count, page: count ? 2 : 1, page_size: 10, results: count ? [gateway()] : [] })
    await state.load()
    await flushPromises()
    expect(mocks.directory).toHaveBeenLastCalledWith(expect.objectContaining({ page: count ? 2 : 1 }))
    expect(state.pagination.count).toBe(count)
  })

  it('aborts previous status on reload and ignores its late response', async () => {
    const first = deferred<LensGatewayDirectoryStatus[]>()
    const second = deferred<LensGatewayDirectoryStatus[]>()
    mocks.status.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const wrapper = mountPage()
    await flushPromises()
    const oldSignal = mocks.status.mock.calls[0]![0].signal as AbortSignal
    await stateOf(wrapper).load()
    expect(oldSignal.aborted).toBe(true)
    second.resolve([{ ...gateway(), sidecar_status: 'removing' }])
    await flushPromises()
    first.resolve([{ ...gateway(), sidecar_status: 'offline' }])
    await flushPromises()
    expect(stateOf(wrapper).rows[0].sidecar_status).toBe('removing')
    const currentSignal = mocks.status.mock.calls[1]![0].signal as AbortSignal
    // A new pending request is also cancelled on unmount.
    mocks.status.mockReturnValueOnce(new Promise(() => {}))
    stateOf(wrapper).refreshCurrentPageStatus()
    const pending = mocks.status.mock.calls[2]![0].signal as AbortSignal
    wrapper.unmount()
    expect(pending.aborted).toBe(true)
    expect(currentSignal.aborted).toBe(false)
  })

  it('ignores late directory responses and never injects lifecycle rows from other pages', async () => {
    const stale = deferred<unknown>()
    mocks.directory.mockReturnValueOnce(stale.promise)
    const wrapper = mountPage()
    await flushPromises()
    await stateOf(wrapper).load()
    stale.resolve({ count: 99, results: [gateway(111)] })
    await flushPromises()
    expect(wrapper.get('.test-table').text()).toBe('295')
    mocks.lifecyclePatch?.([gateway(999)])
    await flushPromises()
    expect(wrapper.get('.test-table').text()).toBe('295')
    expect(stateOf(wrapper).pagination.count).toBe(15)
  })

  it('periodically refreshes only the displayed private page, not the directory or SL global health', async () => {
    vi.useFakeTimers()
    const wrapper = mountPage()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(mocks.directory).toHaveBeenCalledTimes(1)
    expect(mocks.status).toHaveBeenCalledTimes(2)
    expect(mocks.status).toHaveBeenLastCalledWith(expect.objectContaining({ gateway_ids: [295] }))
    expect(mocks.health).not.toHaveBeenCalled()
    expect(stateOf(wrapper).pagination.count).toBe(15)
  })

  it('keeps platform Engine on the existing SL-backed list, not the private directory', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.platformList.mockResolvedValue([gateway()])
    const wrapper = mountPage()
    await flushPromises()
    expect(mocks.platformList).toHaveBeenCalledTimes(1)
    expect(mocks.health).toHaveBeenCalledTimes(1)
    expect(mocks.directory).not.toHaveBeenCalled()
    expect(mocks.status).not.toHaveBeenCalled()
    expect(wrapper.get('.test-table').text()).toBe('295')
  })

  it('platform failure retains cached rows, updates health and suppresses list-error toasts', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.platformList.mockResolvedValueOnce([gateway()])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(state.bridgeReady).toBe(true)
    mocks.platformList.mockRejectedValueOnce(new Error('SL list unavailable'))
    mocks.health.mockResolvedValueOnce({ lens: { configured: true, authenticated: false } })
    await state.load()
    await flushPromises()
    expect(wrapper.get('.test-table').text()).toBe('295')
    expect(state.bridgeReady).toBe(false)
    expect(state.busy).toBe(false)
    expect(mocks.error).not.toHaveBeenCalled()
    expect(mocks.latest).toHaveBeenCalledTimes(2)
    expect(mocks.directory).not.toHaveBeenCalled()
  })

  it('platform failure with no cached rows still reports the original load error', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.platformList.mockRejectedValueOnce(new Error('SL list unavailable'))
    mocks.health.mockResolvedValueOnce({ lens: { configured: true, authenticated: false } })
    const wrapper = mountPage()
    await flushPromises()
    expect(stateOf(wrapper).bridgeReady).toBe(false)
    expect(mocks.error).toHaveBeenCalledWith({
      message: 'errors.generic.loadFailed', grouping: true,
    })
    expect(stateOf(wrapper).busy).toBe(false)
  })

  it('superseded platform failure cannot overwrite newer health or show a stale error', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.platformList.mockResolvedValueOnce([gateway()])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    const oldList = deferred<LensGatewayInsight[]>()
    const oldHealth = deferred<unknown>()
    mocks.platformList.mockReturnValueOnce(oldList.promise)
    mocks.health.mockReturnValueOnce(oldHealth.promise)
    const oldLoad = state.load()
    mocks.platformList.mockResolvedValueOnce([gateway(296)])
    await state.load()
    oldList.reject(new Error('old failure'))
    oldHealth.resolve({ lens: { configured: true, authenticated: false } })
    await oldLoad
    await flushPromises()
    expect(state.bridgeReady).toBe(true)
    expect(wrapper.get('.test-table').text()).toBe('296')
    expect(mocks.error).not.toHaveBeenCalled()
  })
})

describe('granular platform gateway permissions', () => {
  it.each([
    { name: 'private organization', scope: 'organization', organization: 42, owner_organization_id: 42 },
    { name: 'legacy private user', scope: 'user', organization: 42, owner_organization_id: 42 },
    { name: 'conflicting node owner', scope: 'platform', organization: 42 },
    { name: 'conflicting link owner', scope: 'platform', owner_organization_id: 42 },
    { name: 'unknown scope', scope: '' },
    { name: 'unlinked external node', scope: 'platform', id: -1, managed_by_hfl: false },
    { name: 'unmanaged node', scope: 'platform', managed_by_hfl: false },
  ])('keeps $name rows visible without platform lifecycle actions', async ({ name, ...fields }) => {
    mocks.route.path = '/platform-ops/engine/gateways'
    const row = { ...platformGateway(), ...fields, name, agent_release: availableUpgrade }
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(state.rows).toHaveLength(1)
    expect(state.canSelectGateway(row)).toBe(false)
    expect(state.canManageGateway(row)).toBe(false)
    expect(state.canDeleteGateway(row)).toBe(false)
    expect(state.canUpgrade(row)).toBe(false)
    expect(state.canManageCapacity(row)).toBe(false)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    expect(state.deleteOpen).toBe(false)
    state.pendingDelete = [row]
    await state.confirmDelete()
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
  })

  it.each([false, true])('blocks mixed platform/private selections regardless of order: %s', async (privateFirst) => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.lifecycleCanUpgrade.mockImplementation((row, permitted) => permitted(row))
    const publicRow = { ...platformGateway(), agent_release: availableUpgrade }
    const privateRow = { ...gateway(296), scope: 'organization', organization: 42, agent_release: availableUpgrade }
    mocks.platformList.mockResolvedValue([publicRow, privateRow])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(state.canDeleteGateway(publicRow)).toBe(true)
    expect(state.canDeleteGateway(privateRow)).toBe(false)
    state.selectedRows = privateFirst ? [privateRow, publicRow] : [publicRow, privateRow]
    expect(state.batchDisabled).toBe(true)
    expect(state.batchUpgradeDisabled).toBe(true)
    await state.handleMoreAction('remove')
    await state.handleMoreAction('upgrade')
    expect(state.deleteOpen).toBe(false)
    state.pendingDelete = [...state.selectedRows]
    await state.confirmDelete()
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
    expect(state.pendingDelete.map(row => row.id)).toEqual(state.selectedRows.map(row => row.id))
  })

  it.each(['platform', 'system'])('allows lifecycle actions for explicitly platform-owned %s gateways', async (origin) => {
    mocks.route.path = '/platform-ops/engine/gateways'
    const row = { ...platformGateway(), origin, organization: 0, owner_organization_id: null, agent_release: availableUpgrade }
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    const selectionColumn = wrapper.findAllComponents({ name: 'GatewayTableColumnStub' })
      .find(column => column.props('type') === 'selection')!
    expect(selectionColumn.props('selectable')).toBe(state.canSelectGateway)
    expect(state.canSelectGateway(row)).toBe(true)
    expect(state.canManageGateway(row)).toBe(true)
    expect(state.canDeleteGateway(row)).toBe(true)
    expect(state.canUpgrade(row)).toBe(true)
  })

  it('revalidates ownership when a confirmed platform gateway becomes private', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    expect(state.deleteOpen).toBe(true)
    state.pendingDelete[0]!.scope = 'organization'
    await state.confirmDelete()
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
    expect(state.deleteOpen).toBe(true)
  })

  it('keeps tenant gateway actions governed by tenant resource capabilities', async () => {
    mocks.tenantPermitted.mockReturnValue(true)
    const row = { ...gateway(), scope: 'organization', organization: 42, agent_release: availableUpgrade }
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(state.canSelectGateway(row)).toBe(true)
    expect(state.canManageGateway(row)).toBe(true)
    expect(state.canDeleteGateway(row)).toBe(true)
    expect(state.canUpgrade(row)).toBe(true)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    await state.confirmDelete()
    expect(mocks.lifecycleRun).toHaveBeenCalledExactlyOnceWith('remove', [expect.objectContaining({ id: row.id })], {
      skipConfirm: true, force: false,
    })
  })

  it.each([
    { name: 'no permissions', permissions: [], manage: false, remove: false, capacity: false },
    { name: 'view only', permissions: [platformPermission.view], manage: false, remove: false, capacity: false },
    { name: 'gateway management only', permissions: [platformPermission.view, platformPermission.manage], manage: true, remove: false, capacity: false },
    { name: 'gateway deletion only', permissions: [platformPermission.view, platformPermission.remove], manage: false, remove: true, capacity: false },
    { name: 'workspace capacity only', permissions: [platformPermission.capacity], manage: false, remove: false, capacity: true },
    { name: 'all gateway actions', permissions: Object.values(platformPermission), manage: true, remove: true, capacity: true },
    {
      name: 'unexpanded legacy keys',
      permissions: ['platform.infra.public_gateway.manage', 'platform.infra.public_gateway.capacity.manage'],
      manage: false, remove: false, capacity: false,
    },
  ])('uses canonical action grants without inferring other rights: $name', async ({ permissions, manage, remove, capacity }) => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = permissions
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.selectedRows = [row]
    await flushPromises()
    const actions = manage || remove || capacity
    expect(state.canAddGateway).toBe(manage)
    expect(state.canManageGateway(row)).toBe(manage)
    expect(state.canManageCapacity(row)).toBe(capacity)
    expect(state.batchDisabled).toBe(!remove)
    expect(state.showPlatformMoreActions).toBe(actions)
    // Capacity-only and delete-only operators must be able to select a row.
    expect(wrapper.find('[data-table-column][type="selection"]').exists()).toBe(actions)
    expect(wrapper.findAll('[data-gateway-action]').map(item => item.attributes('data-gateway-action')))
      .toEqual([
        ...(capacity ? ['capacity'] : []),
        ...(manage ? ['upgrade', 'maintenance'] : []),
        ...(remove ? ['remove'] : []),
      ])
    expect(mocks.lifecycleRestore).toHaveBeenCalledTimes(manage || remove ? 1 : 0)
    if (!manage) {
      expect(mocks.health).not.toHaveBeenCalled()
      expect(mocks.latest).not.toHaveBeenCalled()
    }
  })

  it('does not restore platform operations or load the list after leaving during profile loading', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    const profile = deferred<{ platform_permissions: string[] }>()
    mocks.profile.mockReturnValueOnce(profile.promise)
    const wrapper = mountPage()
    wrapper.unmount()
    profile.resolve({ platform_permissions: mocks.permissions })
    await flushPromises()
    expect(mocks.platformList).not.toHaveBeenCalled()
  })

  it('allows only capacity editing without gateway creation or lifecycle controls', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = ['platform.ai_engine.data_gateway_capacity.manage']
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(wrapper.get('.test-table').text()).toBe('295')
    expect(wrapper.find('router-link-stub').exists()).toBe(false)
    // Capacity-only operators still get More Actions (Edit Quota), not Add / lifecycle.
    expect(wrapper.find('.test-more-actions').exists()).toBe(true)
    expect(mocks.health).not.toHaveBeenCalled()
    expect(mocks.latest).not.toHaveBeenCalled()
    expect(state.canManageGateway(row)).toBe(false)
    expect(state.canUpgrade(row)).toBe(false)
    expect(state.canManageCapacity(row)).toBe(true)
    expect(state.canManageCapacity({ ...row, origin: 'user' })).toBe(false)
    state.openCapacityDialog(row)
    await state.submitCapacity()
    expect(mocks.patchCapacity).toHaveBeenCalledWith(295, -1)
  })

  it('does not treat gateway management as capacity permission', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = ['platform.ai_engine.data_gateways.manage']
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    expect(state.canManageGateway(row)).toBe(true)
    expect(state.canManageCapacity(row)).toBe(false)
    state.capacityTarget = row
    await state.submitCapacity()
    expect(mocks.patchCapacity).not.toHaveBeenCalled()
  })

  it('allows deletion without granting gateway management or workspace capacity edits', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = [platformPermission.view, platformPermission.remove]
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    expect(state.deleteOpen).toBe(true)
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
    await state.confirmDelete()
    expect(mocks.lifecycleRun).toHaveBeenCalledExactlyOnceWith('remove', [expect.objectContaining({ id: row.id })], {
      skipConfirm: true, force: false,
    })
    expect(state.deleteOpen).toBe(false)
    expect(mocks.patchCapacity).not.toHaveBeenCalled()
  })

  it('blocks a direct removal command and confirmation without a deletion grant', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = [platformPermission.view, platformPermission.manage]
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    expect(state.deleteOpen).toBe(false)
    state.pendingDelete = [row]
    await state.confirmDelete()
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
  })

  it('rechecks deletion permission if it is revoked after opening the confirmation', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    const row = platformGateway()
    mocks.platformList.mockResolvedValue([row])
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.selectedRows = [row]
    await state.handleMoreAction('remove')
    expect(state.deleteOpen).toBe(true)
    state.platformPermissions = [platformPermission.view, platformPermission.manage]
    await state.confirmDelete()
    expect(mocks.lifecycleRun).not.toHaveBeenCalled()
  })

  it('does not probe health or upgrade metadata when a read-only platform list fails to load', async () => {
    mocks.route.path = '/platform-ops/engine/gateways'
    mocks.permissions = [platformPermission.view]
    mocks.platformList.mockRejectedValueOnce(new Error('Directory unavailable'))
    mountPage()
    await flushPromises()
    expect(mocks.error).toHaveBeenCalled()
    expect(mocks.health).not.toHaveBeenCalled()
    expect(mocks.latest).not.toHaveBeenCalled()
  })
})

describe('AI Engine lifecycle display', () => {
  it.each([
    ['/insight/data-gateways', 'removing'],
    ['/insight/data-gateways', 'upgrading'],
    ['/platform-ops/engine/gateways', 'removing'],
    ['/platform-ops/engine/gateways', 'upgrading'],
  ])('preserves %s sidecar operation %s when readiness drops', async (path, operation) => {
    mocks.route.path = path
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    state.bridgeReady = false
    for (const online of [true, false]) {
      expect(state.aiPhase({
        ...gateway(), status: 'cleaning_up', sidecar_status: operation,
        ai_enabled: false, hfl_agent_online: online,
      })).toBe(operation)
    }
  })

  it('keeps ordinary runtime and installation mappings unchanged', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const state = stateOf(wrapper)
    for (const phase of ['online', 'offline', 'error']) {
      expect(state.aiPhase({ ...gateway(), sidecar_status: phase })).toBe(phase)
    }
    expect(state.aiPhase({ ...gateway(), sidecar_status: 'pending' })).toBe('pending_install')
    expect(state.aiPhase({ ...gateway(), sidecar_status: 'not_deployed' })).toBe('error')
    expect(state.aiPhase({ ...gateway(), hfl_agent_online: false })).toBe('agent_offline')
    expect(state.aiPhase({
      ...gateway(), managed_by_hfl: false, sidecar_status: 'removing',
    })).toBe('not_provisioned')
  })
})

describe('runtime-only status patches', () => {
  it.each([
    ['online', 'offline', false],
    ['offline', 'online', true],
  ] as const)('refreshes HFL connectivity from %s to %s independently of SL', (before, after, online) => {
    const row = {
      ...gateway(), availability: before, routable: !online,
      hfl_agent_online: !online, lifecycle: { phase: 'stable' },
    }
    const patch = {
      id: row.id, gateway_link_id: row.gateway_link_id,
      sl_lensnode_uuid: row.sl_lensnode_uuid,
      availability: after, routable: online, hfl_agent_online: online,
      availability_updated_at: '2026-10-08T07:00:00Z',
      last_seen_at: '2026-10-08T06:59:00Z',
      // SL sidecar status is not the source of Agent connectivity.
      sl_status: 'online', sidecar_status: 'online',
    }
    const patched = applyGatewayDirectoryStatus([row], [patch])[0]!
    expect(isGatewayConnectivityOnline(patched)).toBe(online)
    expect(patched.hfl_agent_online).toBe(online)
    expect(patched.availability_updated_at).toBe(patch.availability_updated_at)
    expect(patched.last_seen_at).toBe(patch.last_seen_at)
    expect(patched.name).toBe(row.name)
    expect(patched.lifecycle).toEqual(row.lifecycle)
  })

  it('does not override HFL identity/lifecycle or add unrequested rows', () => {
    const row = { ...gateway(), lifecycle: { phase: 'removing' } }
    const malicious = {
      ...gateway(), name: 'SL renamed', status: 'offline',
      lifecycle: null, sidecar_status: 'offline',
    }
    const patched = applyGatewayDirectoryStatus([row], [malicious, gateway(999)])
    expect(patched).toHaveLength(1)
    expect(patched[0]).toMatchObject({
      name: row.name, status: row.status, lifecycle: row.lifecycle,
      sidecar_status: 'offline',
    })
  })
  it('ignores patches from a previous gateway binding', () => {
    const row = gateway()
    expect(applyGatewayDirectoryStatus([row], [{
      ...row, sl_lensnode_uuid: 'old-binding', sidecar_status: 'offline',
    }])[0]).toBe(row)
  })
})
