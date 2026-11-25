// @vitest-environment jsdom
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales/en'
import { summarizeStorage, topRepos, type DashboardOverview, type DashboardSectionState } from '../lib/dashboardApi'
import Dashboard from './Dashboard.vue'

const mocks = vi.hoisted(() => ({ load: vi.fn() }))
vi.mock('../lib/dashboardApi', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/dashboardApi')>(),
  loadDashboardOverview: mocks.load,
}))
vi.mock('../composables/useAuth', async () => {
  const { ref } = await import('vue')
  return {
    currentUser: ref({ id: 7, access_profile: { org_key: 'test-org' } }),
    getEffectiveOrgKey: () => 'test-org',
  }
})

type Repository = Parameters<typeof topRepos>[0][number]
const managed = (id = 1): Repository => ({
  id, name: `Repository ${id}`, repo_type: 's3', status: 'created', health: 'online',
  estimated_usage_bytes: 13_867,
  config: { credential_mode: 'repository_temporary_identity_v1' },
})
const ordinary = (id = 2): Repository => ({ ...managed(id), config: {} })

function overview(repos: Repository[], state: DashboardSectionState): DashboardOverview {
  const rows = topRepos(repos)
  return {
    sections: {
      sources: 'ready', storage: 'ready', running: 'ready', recovery: 'ready',
      quota: 'ready', repositories: state, alerts: 'ready', events: 'ready', statistics: 'ready',
    },
    orgName: 'Test',
    quotaAvailable: true,
    quotaRows: [],
    taskStatisticsState: 'ready',
    taskStats: { total: 0, running: 0, completed: 0, failed: 0, cancelled: 0, byTaskType: {} },
    recoveryDrill24h: { total: 0, running: 0, success: 0, failed: 0, successRate: null },
    tasks7dBuckets: [],
    runningTasks: [],
    alertFiring: 0,
    productionSources: {
      total: 0, available: 0, unavailable: 0,
      hosts: { total: 0, available: 0, unavailable: 0 },
      nas: { total: 0, available: 0, unavailable: 0 },
    },
    recovery: { backupPoliciesEnabled: 0, recoveryConfigCount: 0, restorePlansEnabled: 0, lastRestore: null },
    storage: summarizeStorage(repos),
    repositories: rows,
    topRepos: rows,
    eventsCount: 0,
    events: [],
    activeAlertsCount: 0,
    activeAlerts: [],
    isEmpty: false,
  }
}

const wrappers: ReturnType<typeof shallowMount>[] = []
async function render(repos: Repository[], state: DashboardSectionState = 'ready', overviewSnapshot?: DashboardOverview) {
  const data = overview(repos, state)
  mocks.load.mockImplementation(async (_t, onProgress) => {
    onProgress(data, 'repositories')
    return data
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } }],
  })
  await router.push('/')
  const wrapper = shallowMount(Dashboard, {
    props: { overviewSnapshot },
    global: {
      plugins: [router, createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { HflPopover: true, ElEmpty: true },
      renderStubDefaultSlot: true,
    },
  })
  wrappers.push(wrapper)
  await flushPromises()
  return wrapper
}

beforeEach(() => { mocks.load.mockReset() })
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()) })

describe('Dashboard preview isolation', () => {
  it('renders local snapshots without loading or retrying dashboard requests', async () => {
    const wrapper = await render([], 'ready', overview([], 'unavailable'))

    expect(wrapper.get('.ribbon-card--indigo .ribbon-card__value').text()).toBe('—')
    expect(wrapper.get('.ribbon-card--emerald .ribbon-card__value').text()).toBe('—')
    wrapper.getComponent('.cockpit-storage dashboard-section-status-stub').vm.$emit('retry')
    expect(mocks.load).not.toHaveBeenCalled()

    await wrapper.setProps({ overviewSnapshot: overview([managed()], 'ready') })
    expect(wrapper.get('.storage-item__used').text()).toBe('14 KB')
    expect(mocks.load).not.toHaveBeenCalled()

    await wrapper.setProps({ overviewSnapshot: undefined })
    expect(mocks.load).toHaveBeenCalledOnce()
    expect(wrapper.get('.ribbon-card--emerald .ribbon-card__value').text()).toBe('0%')
  })
})

describe('Dashboard managed repository usage guidance', () => {
  it('explains initialization overhead once without changing displayed usage or Target Storage', async () => {
    const wrapper = await render([managed(), managed(2)])
    const hints = wrapper.findAll('.storage-usage-hint')
    expect(hints).toHaveLength(1)
    expect(hints[0]!.text()).toBe(en.dashboard.managedStorageUsageHint)
    expect(hints[0]!.attributes('title')).toBeUndefined()
    expect(wrapper.findAll('.storage-item__used').map(item => item.text())).toEqual(['14 KB', '14 KB'])
    const targetStorage = wrapper.get('.ribbon-card--emerald')
    expect(targetStorage.get('.ribbon-card__value').text()).toBe('0%')
    expect(targetStorage.text()).toContain('0.0 GB')
    expect(targetStorage.find('.storage-usage-hint').exists()).toBe(false)
  })

  it.each([
    { label: 'empty', repos: [] },
    { label: 'ordinary S3', repos: [ordinary()] },
    { label: 'ordinary S3 and NAS', repos: [ordinary(), { ...ordinary(3), repo_type: 'nas' }] },
  ])('omits guidance for $label repository lists', async ({ repos }) => {
    const wrapper = await render(repos)
    expect(wrapper.find('.storage-usage-hint').exists()).toBe(false)
  })

  it.each(['loading', 'unavailable', 'forbidden'] as const)(
    'does not show guidance for a %s repository section',
    async state => {
      const wrapper = await render([managed()], state)
      expect(wrapper.find('.storage-usage-hint').exists()).toBe(false)
    },
  )

  it('does not show guidance for managed repositories outside the visible preview', async () => {
    const wrapper = await render([
      { ...ordinary(1), estimated_usage_bytes: 40_000 },
      { ...ordinary(2), estimated_usage_bytes: 30_000 },
      { ...ordinary(3), estimated_usage_bytes: 20_000 },
      managed(4),
    ])
    expect(wrapper.findAll('.storage-item')).toHaveLength(3)
    expect(wrapper.find('.storage-usage-hint').exists()).toBe(false)
  })

  it('follows the visible repository when opening and closing the existing capacity planner', async () => {
    const wrapper = await render([managed(), ordinary()])
    expect(wrapper.find('.storage-usage-hint').exists()).toBe(true)
    await wrapper.findAll('.storage-item__plan')[1]!.trigger('click')
    expect(wrapper.findAll('.storage-item')).toHaveLength(1)
    expect(wrapper.find('.storage-capacity-planner').exists()).toBe(true)
    expect(wrapper.find('.storage-usage-hint').exists()).toBe(false)
    await wrapper.get('.storage-item__plan').trigger('click')
    expect(wrapper.findAll('.storage-item')).toHaveLength(2)
    expect(wrapper.find('.storage-capacity-planner').exists()).toBe(false)
    expect(wrapper.findAll('.storage-usage-hint')).toHaveLength(1)
  })
})
