// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { defineComponent } from 'vue'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, RouterView, type Router } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import HflPagination from '../../components/HflPagination.vue'
import { en } from '../../locales/en'
import { currentUser } from '../../composables/useAuth'
import AlertIncidents from './AlertIncidents.vue'
import Events from './Events.vue'
import Notifications from '../Notifications.vue'
import NotificationRecords from './NotificationRecords.vue'
import SearchPage from '../Search.vue'

const mocks = vi.hoisted(() => ({
  records: vi.fn(), statistics: vi.fn(), events: vi.fn(), notifications: vi.fn(),
  channels: vi.fn(), logs: vi.fn(), logSummary: vi.fn(),
  route: { query: {} as Record<string, string> }, push: vi.fn(), replace: vi.fn(),
}))
vi.mock('vue-router', async (importOriginal) => ({
  ...await importOriginal<typeof import('vue-router')>(),
  useRoute: () => mocks.route, useRouter: () => ({ push: mocks.push, replace: mocks.replace }),
}))
vi.mock('../../composables/useOpsMenus', () => ({ useOpsMenus: () => [] }))
vi.mock('../../composables/useAuth', async () => {
  const { ref } = await import('vue')
  return { currentUser: ref(null), getEffectiveOrgKey: () => 'test-org' }
})
vi.mock('../../lib/organizationStorage', () => ({ readStoredOrganizationKey: () => 'test-org' }))
vi.mock('../../lib/alertApi', () => ({
  listRecords: mocks.records, recordStatistics: mocks.statistics,
  acknowledgeRecord: vi.fn(), resolveRecord: vi.fn(),
}))
vi.mock('../../lib/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../lib/api')>(),
  api: mocks.events,
  apiErrorMessage: () => 'Request failed',
}))
vi.mock('../../lib/notificationApi', () => ({
  listUserNotifications: mocks.notifications, markAllUserNotificationsRead: vi.fn(), markUserNotificationRead: vi.fn(),
  listChannelOptions: mocks.channels, listLogs: mocks.logs, logSummary: mocks.logSummary,
}))

const id = '68b61992-8307-4cb9-a9a0-89d5bbb58ce5'
const panel = defineComponent({
  template: '<div><slot name="toolbar" /><slot name="toolbar-actions" /><slot name="toolbar-utility" /><slot name="table" :table-max-height="500" /><slot name="footer" /></div>',
})
const drawer = defineComponent({
  props: ['modelValue'],
  template: '<aside v-if="modelValue"><slot name="header" /><slot /><slot name="footer" /></aside>',
})
const wrappers: ReturnType<typeof mount>[] = []

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function selectPersonalOrganization(orgKey: string) {
  currentUser.value = {
    id: 1, email: 'test@example.com', username: 'test',
    access_profile: {
      organization_mode: 'personal', org_key: orgKey, role: 'operator',
      visible_features: [], available_platforms: [], landing_path: '/',
    },
  }
}

function render(
  component: typeof AlertIncidents | typeof Events | typeof Notifications | typeof NotificationRecords | typeof SearchPage | typeof RouterView,
  { router, realPagination = false }: { router?: Router; realPagination?: boolean } = {},
) {
  const i18n = createI18n({
    legacy: false, locale: 'en', fallbackLocale: 'en',
    messages: {
      en,
      ...Object.fromEntries(['zh-hans', 'es'].map(locale => [locale, JSON.parse(readFileSync(
        resolve(process.cwd(), `../../language-packs/packs/${locale}/frontend/messages.json`), 'utf8',
      ))])),
    },
  })
  const wrapper = mount(component, {
    global: {
      plugins: [ElementPlus, i18n, ...(router ? [router] : [])],
      components: { HflPagination },
      stubs: {
        ModulePage: { template: '<main><slot /></main>' },
        HflTablePanel: panel, HflPagination: !realPagination, ElDrawer: drawer,
      },
      directives: { 'table-column-resize': () => undefined, 'table-overflow-title': () => undefined },
    },
  })
  wrappers.push(wrapper)
  return { wrapper, i18n }
}

describe('operational feed rendered localization', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.route.query = {}
    mocks.statistics.mockResolvedValue({ critical: 0, warning: 1, firing: 1, acknowledged: 0 })
    mocks.channels.mockResolvedValue({ results: [] })
    mocks.logSummary.mockResolvedValue({ total: 1, success: 1, failed: 0, success_rate: 100 })
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  })
  afterEach(() => {
    wrappers.splice(0).forEach(wrapper => wrapper.unmount())
    currentUser.value = null
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('localizes delivery rows and the open delivery detail title', async () => {
    mocks.logs.mockResolvedValue({ count: 1, results: [{
      id: '1', status: 'success', notification_type: 'firing',
      alert: { type: 'task', title: 'Task alert: task_failed', resource_name: 'Backup prod-myteamone' },
    }] })
    const { wrapper, i18n } = render(NotificationRecords)
    await flushPromises()
    await wrapper.get('.hfl-table-name-link').trigger('click')
    for (const locale of ['en', 'zh-hans', 'es']) {
      i18n.global.locale.value = locale
      await flushPromises()
      const { t } = i18n.global
      const title = t('ops.events.taskAlert', { event: t('ops.alertsCenter.taskEvents.task_failed') })
      expect(wrapper.get('.hfl-table-name-link').text()).toBe(title)
      expect(wrapper.get('aside').text()).toContain(title)
      expect(wrapper.get('aside').text()).toContain('Backup prod-myteamone')
    }
    expect(mocks.logs).toHaveBeenCalledOnce()
  })

  it('shows delivery rows before the channels and statistics finish, and keeps them on statistics failure', async () => {
    const channels = deferred<{ results: object[] }>()
    const stats = deferred<never>()
    mocks.channels.mockReturnValueOnce(channels.promise)
    mocks.logSummary.mockReturnValueOnce(stats.promise)
    mocks.logs.mockResolvedValue({ count: 1, results: [{ id: '1', alert: { title: 'Visible delivery' } }] })
    const { wrapper } = render(NotificationRecords)
    await flushPromises()
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Visible delivery')
    const cards = wrapper.get('.hfl-ops-stats-grid')
    expect(cards.attributes('aria-busy')).toBe('true')
    stats.reject(new Error('Stats unavailable'))
    await flushPromises()
    expect(cards.attributes('aria-busy')).toBe('false')
    expect(cards.text()).toContain('Failed to load')
    expect(cards.findAll('.hfl-ops-stat-card__value').map(card => card.text())).toEqual(['—', '—', '—', '—'])
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Visible delivery')
    channels.resolve({ results: [] })
  })

  it('keeps delivery requests on a redirect back to the current page and cancels them on unmount', async () => {
    const rows = deferred<{ count: number; results: object[] }>()
    const stats = deferred<{ total: number; success: number; failed: number; success_rate: number }>()
    const later = deferred<{ count: number; results: object[] }>()
    mocks.logs.mockReturnValueOnce(rows.promise).mockReturnValueOnce(later.promise)
    mocks.logSummary.mockReturnValueOnce(stats.promise)
    const location = '/ops/delivery-history'
    const otherPage = { template: '<div>Other page</div>' }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: location, component: NotificationRecords },
        { path: '/ops', component: otherPage, beforeEnter: () => location },
        { path: '/', component: otherPage },
      ],
    })
    await router.push(location)
    const { wrapper } = render(RouterView, { router })
    await flushPromises()
    await router.push('/ops')
    expect(router.currentRoute.value.path).toBe(location)
    expect(mocks.logs.mock.calls[0]![1].signal.aborted).toBe(false)
    expect(mocks.logSummary.mock.calls[0]![1].signal.aborted).toBe(false)
    rows.resolve({ count: 1, results: [{ id: '1', alert: { title: 'Visible delivery' } }] })
    stats.resolve({ total: 1, success: 1, failed: 0, success_rate: 100 })
    await flushPromises()
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Visible delivery')
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')

    await wrapper.get('.hfl-refresh-button').trigger('click')
    const signal: AbortSignal = mocks.logs.mock.calls[1]![1].signal
    expect(signal.aborted).toBe(false)
    await router.push('/')
    await flushPromises()
    expect(signal.aborted).toBe(true)
    expect(wrapper.text()).toBe('Other page')
  })

  it('paginates deliveries without fetching the summary again', async () => {
    mocks.logs.mockResolvedValue({ count: 93, results: [] })
    const { wrapper } = render(NotificationRecords)
    await flushPromises()
    const pagination = wrapper.getComponent({ name: 'HflPagination' })
    pagination.vm.$emit('update:currentPage', 2)
    await flushPromises()
    pagination.vm.$emit('update:pageSize', 30)
    await flushPromises()
    expect(mocks.logs.mock.calls.map(([params]) => [params.page, params.page_size])).toEqual([
      [1, 20], [2, 20], [1, 30],
    ])
    expect(mocks.logSummary).toHaveBeenCalledOnce()
    expect(mocks.logSummary.mock.calls[0]![0]).not.toHaveProperty('page')
  })

  it('recovers a missing last delivery page with one list-only request for page one', async () => {
    mocks.logs
      .mockResolvedValueOnce({ count: 21, results: [] })
      .mockRejectedValueOnce({ status: 404, message: 'Invalid page.' })
      .mockResolvedValueOnce({ count: 20, results: [{ id: '1', alert: { title: 'Remaining delivery' } }] })
    const { wrapper } = render(NotificationRecords, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    await flushPromises()
    expect(mocks.logs.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 1])
    expect(mocks.logs.mock.calls[2]![0]).toEqual({ ...mocks.logs.mock.calls[1]![0], page: 1 })
    expect(mocks.logSummary).toHaveBeenCalledOnce()
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Remaining delivery')
    expect(wrapper.get('button.btn-prev').attributes('disabled')).toBeDefined()
  })

  it('allows going back after a delivery page fails to load for a reason other than a missing page', async () => {
    mocks.logs
      .mockResolvedValueOnce({ count: 21, results: [] })
      .mockRejectedValueOnce({ status: 503, message: 'Unavailable' })
      .mockResolvedValueOnce({ count: 21, results: [{ id: '1', alert: { title: 'Visible delivery' } }] })
    const { wrapper } = render(NotificationRecords, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Failed to load')
    expect(mocks.logs).toHaveBeenCalledTimes(2)
    await wrapper.get('button.btn-prev').trigger('click')
    await flushPromises()
    expect(mocks.logs.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 1])
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Visible delivery')
    expect(mocks.logSummary).toHaveBeenCalledOnce()
  })

  it('clears delivery search immediately once and cancels any pending search', async () => {
    vi.useFakeTimers()
    mocks.logs.mockResolvedValue({ count: 0, results: [] })
    const { wrapper } = render(NotificationRecords)
    await flushPromises()
    const input = wrapper.get('.hfl-list-search input')
    await input.setValue('first')
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    expect(mocks.logs.mock.calls.at(-1)![0].search).toBe('first')
    await input.setValue('pending')
    await wrapper.get('.hfl-list-search').trigger('mouseenter')
    await wrapper.get('.hfl-list-search .el-input__clear').trigger('click')
    await flushPromises()
    const queries = ['', 'first', '']
    expect(mocks.logs.mock.calls.map(([params]) => params.search)).toEqual(queries)
    expect(mocks.logSummary.mock.calls.map(([params]) => params.search)).toEqual(queries)
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    expect(mocks.logs).toHaveBeenCalledTimes(3)
    expect(mocks.logSummary).toHaveBeenCalledTimes(3)
  })

  it('discards old delivery rows and statistics after a search changes', async () => {
    vi.useFakeTimers()
    const oldList = deferred<{ count: number; results: object[] }>()
    const oldStats = deferred<{ total: number; success: number; failed: number; success_rate: number }>()
    mocks.logs
      .mockReturnValueOnce(oldList.promise)
      .mockResolvedValueOnce({ count: 1, results: [{ id: '2', alert: { title: 'New delivery' } }] })
    mocks.logSummary.mockReturnValueOnce(oldStats.promise)
    const { wrapper } = render(NotificationRecords)
    await wrapper.get('.hfl-list-search input').setValue('new')
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    oldList.resolve({ count: 1, results: [{ id: '1', alert: { title: 'Stale delivery' } }] })
    oldStats.resolve({ total: 97, success: 97, failed: 0, success_rate: 100 })
    await flushPromises()
    expect(mocks.logs.mock.calls[0]![1].signal.aborted).toBe(true)
    expect(mocks.logSummary.mock.calls[0]![1].signal.aborted).toBe(true)
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('New delivery')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('1')
  })

  it.each([
    ['alert', AlertIncidents], ['delivery', NotificationRecords],
  ])('sends translated %s search aliases to both the list and statistics endpoints', async (_surface, component) => {
    vi.useFakeTimers()
    mocks.records.mockResolvedValue({ count: 0, results: [] })
    mocks.logs.mockResolvedValue({ count: 0, results: [] })
    const { wrapper, i18n } = render(component)
    i18n.global.locale.value = 'zh-hans'
    await flushPromises()
    const query = i18n.global.t('ops.alertsCenter.taskEvents.task_failed')
    await wrapper.get('input.hfl-list-search__input, .hfl-list-search input').setValue(query)
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    const requests = component === AlertIncidents ? [mocks.records, mocks.statistics] : [mocks.logs, mocks.logSummary]
    for (const request of requests) {
      const params = request.mock.calls.at(-1)![0]
      expect(params.search).toBe(query)
      expect(JSON.parse(params.search_aliases)).toContain('Task alert: task_failed')
    }
  })

  it('renders the alert list without waiting for statistics', async () => {
    const pending = deferred<{ critical: number; warning: number; firing: number; acknowledged: number }>()
    mocks.statistics.mockReturnValueOnce(pending.promise)
    mocks.records.mockResolvedValue({ count: 1, results: [{
      id, title: 'Visible alert', severity: 'warning', status: 'firing', type: 'event',
    }] })
    const { wrapper } = render(AlertIncidents)
    await flushPromises()
    expect(wrapper.text()).toContain('Visible alert')
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('true')
    pending.resolve({ critical: 0, warning: 1, firing: 1, acknowledged: 0 })
    await flushPromises()
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')
  })

  it('keeps separate standard alert requests when changing the page or page size', async () => {
    mocks.records.mockResolvedValue({ count: 65, results: [] })
    const { wrapper } = render(AlertIncidents, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    await flushPromises()
    wrapper.getComponent(HflPagination).vm.$emit('update:pageSize', 30)
    await flushPromises()

    expect(mocks.records.mock.calls.map(([params]) => [params.page, params.page_size])).toEqual([
      [1, 20], [2, 20], [1, 30],
    ])
    expect(mocks.records.mock.calls.every(([params]) => !params.include_stats)).toBe(true)
    expect(mocks.statistics).toHaveBeenCalledTimes(3)
  })

  it('co-loads personal alert rows and statistics without a second request', async () => {
    selectPersonalOrganization('test-org')
    mocks.records.mockResolvedValueOnce({
      count: 1, results: [{ id, title: 'Personal alert', severity: 'warning', status: 'firing', type: 'event' }],
      stats: { critical: 2, warning: 1, firing: 1, acknowledged: 0 },
    })
    const { wrapper } = render(AlertIncidents)
    await flushPromises()
    expect(mocks.records).toHaveBeenCalledOnce()
    expect(mocks.records.mock.calls[0]![0]).toMatchObject({ include_stats: true })
    expect(mocks.statistics).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Personal alert')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('2')
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')
  })

  it('recovers rows and statistics when the last personal alert page disappears', async () => {
    selectPersonalOrganization('test-org')
    mocks.records
      .mockResolvedValueOnce({
        count: 21, results: [],
        stats: { critical: 21, warning: 0, firing: 21, acknowledged: 0 },
      })
      .mockRejectedValueOnce({ status: 404, message: 'Invalid page.' })
      .mockResolvedValueOnce({
        count: 20, results: [{ id, title: 'Remaining alert', severity: 'critical', status: 'firing', type: 'event' }],
        stats: { critical: 20, warning: 0, firing: 20, acknowledged: 1 },
      })
    const { wrapper } = render(AlertIncidents, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    await flushPromises()

    const requests = mocks.records.mock.calls
    expect(requests.map(([params]) => params.page)).toEqual([1, 2, 1])
    expect(requests[2]![0]).toEqual({ ...requests[1]![0], page: 1, include_stats: true })
    expect(requests[2]![1]).toBe(requests[1]![1])
    expect(mocks.statistics).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Remaining alert')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('20')
    expect(wrapper.get('button.btn-prev').attributes('disabled')).toBeDefined()
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')
  })

  it('keeps the displayed personal alert page and statistics when the recovery request fails', async () => {
    selectPersonalOrganization('test-org')
    const retry = deferred<never>()
    const stats = { critical: 21, warning: 0, firing: 21, acknowledged: 0 }
    mocks.records
      .mockResolvedValueOnce({ count: 21, results: [], stats })
      .mockResolvedValueOnce({
        count: 21, stats,
        results: [{ id, title: 'Only on page two', severity: 'critical', status: 'firing', type: 'event' }],
      })
      .mockRejectedValueOnce({ status: 404, message: 'Invalid page.' })
      .mockReturnValueOnce(retry.promise)
    const { wrapper } = render(AlertIncidents, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    await flushPromises()
    const pager = wrapper.getComponent(HflPagination)
    await wrapper.get('.hfl-refresh-button').trigger('click')
    await flushPromises()

    expect(mocks.records.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 2, 1])
    expect(pager.props('currentPage')).toBe(2)
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('true')
    retry.reject(Object.assign(new Error('Unavailable'), { status: 503 }))
    await flushPromises()

    expect(mocks.records).toHaveBeenCalledTimes(4)
    expect(pager.props('currentPage')).toBe(2)
    expect(wrapper.get('.hfl-table-name-link').text()).toBe('Only on page two')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('21')
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')
  })

  it.each([
    { page: 1, status: 404, expected: [1] },
    { page: 2, status: 503, expected: [1, 2] },
    { page: 2, status: 404, expected: [1, 2, 1] },
  ])('bounds personal alert recovery for a $status on page $page', async ({ page, status, expected }) => {
    selectPersonalOrganization('test-org')
    if (page > 1) {
      mocks.records.mockResolvedValueOnce({
        count: 21, results: [], stats: { critical: 0, warning: 1, firing: 1, acknowledged: 0 },
      })
    }
    mocks.records.mockRejectedValueOnce({ status, message: 'Request failed' })
    if (expected.length === 3) {
      mocks.records.mockRejectedValueOnce({ status: 404, message: 'Request failed' })
    }
    const { wrapper } = render(AlertIncidents, { realPagination: true })
    await flushPromises()
    if (page > 1) {
      await wrapper.get('button.btn-next').trigger('click')
      await flushPromises()
    }
    expect(mocks.records.mock.calls.map(([params]) => params.page)).toEqual(expected)
    expect(mocks.statistics).not.toHaveBeenCalled()
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('false')
  })

  it('does not retry a missing personal alert page after switching organizations', async () => {
    selectPersonalOrganization('test-org')
    const oldPage = deferred<never>()
    const firstPage = {
      count: 21, results: [], stats: { critical: 0, warning: 1, firing: 1, acknowledged: 0 },
    }
    mocks.records.mockResolvedValueOnce(firstPage).mockReturnValueOnce(oldPage.promise)
      .mockResolvedValueOnce({
        count: 1, results: [{ id, title: 'New alert', severity: 'critical', status: 'firing', type: 'event' }],
        stats: { critical: 1, warning: 0, firing: 1, acknowledged: 0 },
      })
    const { wrapper } = render(AlertIncidents, { realPagination: true })
    await flushPromises()
    await wrapper.get('button.btn-next').trigger('click')
    selectPersonalOrganization('new-org')
    await flushPromises()
    oldPage.reject(Object.assign(new Error('Invalid page.'), { status: 404 }))
    await flushPromises()

    expect(mocks.records.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 1])
    expect(mocks.records.mock.calls[1]![1].signal.aborted).toBe(true)
    expect(mocks.statistics).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('New alert')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('1')
  })

  it('only fetches missing statistics when the personal alert API is older', async () => {
    selectPersonalOrganization('test-org')
    const pending = deferred<{ critical: number; warning: number; firing: number; acknowledged: number }>()
    mocks.statistics.mockReturnValueOnce(pending.promise)
    mocks.records.mockResolvedValueOnce({
      count: 1, results: [{ id, title: 'Existing alert', severity: 'warning', status: 'firing', type: 'event' }],
    })
    const { wrapper } = render(AlertIncidents)
    await flushPromises()
    expect(wrapper.text()).toContain('Existing alert')
    expect(wrapper.get('.hfl-ops-stats-grid').attributes('aria-busy')).toBe('true')
    expect(mocks.statistics).toHaveBeenCalledOnce()
    expect(mocks.statistics.mock.calls[0]![1]).toBe(mocks.records.mock.calls[0]![1])
    pending.resolve({ critical: 3, warning: 1, firing: 1, acknowledged: 0 })
    await flushPromises()
    expect(mocks.records).toHaveBeenCalledOnce()
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('3')
  })

  it.each(['organization', 'search'])('discards a stale combined alert response after changing %s', async (change) => {
    vi.useFakeTimers()
    selectPersonalOrganization('test-org')
    const pending = deferred<{ count: number; results: object[]; stats: object }>()
    mocks.records.mockReturnValueOnce(pending.promise).mockResolvedValueOnce({
      count: 1, results: [{ id, title: 'Latest alert', severity: 'warning', status: 'firing', type: 'event' }],
      stats: { critical: 4, warning: 1, firing: 1, acknowledged: 0 },
    })
    const { wrapper } = render(AlertIncidents)
    if (change === 'organization') selectPersonalOrganization('new-org')
    else await wrapper.get('input.hfl-list-search__input, .hfl-list-search input').setValue('latest')
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    pending.resolve({
      count: 1, results: [{ id, title: 'Stale alert', severity: 'warning', status: 'firing', type: 'event' }],
      stats: { critical: 99, warning: 9, firing: 9, acknowledged: 9 },
    })
    await flushPromises()
    expect(mocks.records).toHaveBeenCalledTimes(2)
    expect(mocks.records.mock.calls[0]![1].signal.aborted).toBe(true)
    expect(mocks.statistics).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Latest alert')
    expect(wrapper.text()).not.toContain('Stale alert')
    expect(wrapper.get('.hfl-ops-stat-card__value').text()).toBe('4')
  })

  it('sends translated event aliases to the server rather than filtering the current page', async () => {
    vi.useFakeTimers()
    mocks.events.mockResolvedValue({ count: 0, results: [], stats: {} })
    const { wrapper, i18n } = render(Events)
    i18n.global.locale.value = 'zh-hans'
    await flushPromises()
    const query = i18n.global.t('ops.events.taskTerminal.failed', {
      type: i18n.global.t('ops.task.taskType.backup'), name: '',
    })
    await wrapper.get('.hfl-list-search input').setValue(query)
    await vi.advanceTimersByTimeAsync(400)
    await flushPromises()
    const params = new URL(mocks.events.mock.calls.at(-1)![0], 'https://fixture.test').searchParams
    expect(params.get('search')).toBe(query.trim())
    expect(JSON.parse(params.get('search_aliases')!)).toContain('Backup failed:')
  })

  it('searches translated alert titles on the server in global search and renders matching results', async () => {
    vi.useFakeTimers()
    mocks.events.mockImplementation(async (path: string) => path.includes('/alerts/records/')
      ? { count: 1, results: [{ id: '1', type: 'task', title: 'Task alert: task_failed', status: 'firing' }] }
      : { results: [] })
    const { wrapper, i18n } = render(SearchPage)
    i18n.global.locale.value = 'zh-hans'
    await flushPromises()
    const query = i18n.global.t('ops.alertsCenter.taskEvents.task_failed')
    await wrapper.get('input').setValue(query)
    await vi.advanceTimersByTimeAsync(950)
    await flushPromises()
    const path = mocks.events.mock.calls.filter(([url]) => url.includes('/alerts/records/')).at(-1)![0]
    const params = new URL(path, 'https://fixture.test').searchParams
    expect(params.get('search_context')).toBe('global')
    expect(params.get('search')).toBe(query)
    expect(JSON.parse(params.get('search_aliases')!)).toContain('Task alert: task_failed')
    expect(wrapper.text()).toContain(i18n.global.t('ops.events.taskAlert', { event: query }))
  })

  it('shows loading while a global alert search is pending and ignores stale responses', async () => {
    vi.useFakeTimers()
    const older = deferred<{ results: object[] }>()
    const newer = deferred<{ results: object[] }>()
    let requests = 0
    mocks.events.mockImplementation((path: string) => path.includes('/alerts/records/')
      ? (++requests === 1 ? older.promise : newer.promise)
      : Promise.resolve({ results: [] }))
    const { wrapper } = render(SearchPage)
    await flushPromises()
    expect(wrapper.get('.el-loading-mask').attributes('style') || '').not.toContain('display: none')
    await wrapper.get('input').setValue('timeout')
    await vi.advanceTimersByTimeAsync(950)
    newer.resolve({ results: [{ id: '2', type: 'task', title: 'Task alert: task_timeout', status: 'firing' }] })
    await flushPromises()
    expect(wrapper.findAll('.el-table').at(-1)!.text()).toContain('Task Timeout')
    older.resolve({ results: [{ id: '1', type: 'task', title: 'Stale task alert', status: 'firing' }] })
    await flushPromises()
    expect(wrapper.text()).not.toContain('Stale task alert')
    expect(wrapper.get('.el-loading-mask').attributes('style')).toContain('display: none')
  })

  it('shows a retryable global alert search error and recovers on retry', async () => {
    let failed = true
    mocks.events.mockImplementation(async (path: string) => {
      if (!path.includes('/alerts/records/')) return { results: [] }
      if (failed) throw new Error('Search unavailable')
      return { results: [{ id: '2', type: 'task', title: 'Task alert: task_timeout', status: 'firing' }] }
    })
    const { wrapper } = render(SearchPage)
    await flushPromises()
    expect(wrapper.find('.hfl-error-state').exists()).toBe(true)
    failed = false
    await wrapper.get('.hfl-error-state__retry').trigger('click')
    await flushPromises()
    expect(wrapper.find('.hfl-error-state').exists()).toBe(false)
    expect(wrapper.findAll('.el-table').at(-1)!.text()).toContain('Task Timeout')
  })

  it('updates alert rows and an open details drawer without refetching or rewriting records', async () => {
    const record = {
      id: '1', type: 'task', severity: 'warning', status: 'firing',
      title: 'Task alert: task_timeout', message: `Task ${id} status=timeout`,
      resource_name: 'Backup prod-myteamone',
    }
    mocks.records.mockResolvedValue({ count: 1, results: [record] })
    const { wrapper, i18n } = render(AlertIncidents)
    await flushPromises()
    await wrapper.get('.hfl-table-name-link').trigger('click')
    for (const locale of ['en', 'zh-hans', 'es']) {
      i18n.global.locale.value = locale
      await flushPromises()
      const { t } = i18n.global
      const title = t('ops.events.taskAlert', { event: t('ops.alertsCenter.taskEvents.task_timeout') })
      const message = t('ops.events.taskDiagnostic.taskStatus', { id, status: t('ops.task.status.timeout') })
      expect(wrapper.get('.hfl-table-name-link').text()).toBe(title)
      expect(wrapper.get('aside').text()).toContain(title)
      expect(wrapper.get('aside').text()).toContain(message)
      expect(wrapper.get('aside').text()).toContain(record.resource_name)
      expect(wrapper.get('.hfl-ops-cell-stack__meta').text()).toBe(message)
    }
    expect(mocks.records).toHaveBeenCalledOnce()
    expect(mocks.statistics).toHaveBeenCalledOnce()
    expect(record.message).toBe(`Task ${id} status=timeout`)
  })

  it('updates event rows and an open details drawer while preserving the source path', async () => {
    const name = 'Backup prod-myteamone'
    const source = 'root@prod-myteamone:/opt/seedone'
    const event = {
      id: '1', event_type: 'task.failed', category: 'protection', severity: 'warning',
      title: `Backup failed: ${name}`, details: `upload error: unsupported source: ${source}`,
      resource_type: 'task', resource_name: name,
    }
    mocks.events.mockResolvedValue({ count: 1, results: [event], stats: { total: 1, warning: 1 } })
    const { wrapper, i18n } = render(Events)
    await flushPromises()
    await wrapper.get('.hfl-table-name-link').trigger('click')
    for (const locale of ['en', 'zh-hans', 'es']) {
      i18n.global.locale.value = locale
      await flushPromises()
      const { t } = i18n.global
      const title = t('ops.events.taskTerminal.failed', { type: t('ops.task.taskType.backup'), name })
      expect(wrapper.get('.hfl-table-name-link').text()).toBe(title)
      expect(wrapper.get('aside').text()).toContain(title)
      expect(wrapper.get('aside').text()).toContain(t('ops.events.taskDiagnostic.unsupportedSource', { source }))
    }
    expect(mocks.events).toHaveBeenCalledOnce()
    expect(event.details).toBe(`upload error: unsupported source: ${source}`)
  })

  it('localizes resolved alerts in the full notification inbox without refetching', async () => {
    currentUser.value = { id: 1, email: 'test@example.com', username: 'test' }
    const notification = {
      id: '1', kind: 'alert', title: 'Resolved: Task alert: task_failed',
      summary: `Task ${id} status=failed`, severity: 'warning', is_read: false, to: '/ops/alerts',
    }
    mocks.notifications.mockResolvedValue({ count: 1, unread_count: 1, results: [notification] })
    const { wrapper, i18n } = render(Notifications)
    await flushPromises()
    for (const locale of ['en', 'zh-hans', 'es']) {
      i18n.global.locale.value = locale
      await flushPromises()
      const { t } = i18n.global
      const row = wrapper.get('.notifications-page__link')
      expect(row.get('.notifications-page__subject').text()).toBe(t('ops.events.resolvedTaskAlert', {
        title: t('ops.events.taskAlert', { event: t('ops.alertsCenter.taskEvents.task_failed') }),
      }))
      expect(row.get('.notifications-page__summary').text()).toBe(t('ops.events.taskDiagnostic.taskStatus', {
        id, status: t('ops.task.status.failed'),
      }))
    }
    expect(mocks.notifications).toHaveBeenCalledOnce()
    expect(mocks.notifications).toHaveBeenCalledWith(20, 1, 'test-org')
    expect(notification.title).toBe('Resolved: Task alert: task_failed')
  })
})
