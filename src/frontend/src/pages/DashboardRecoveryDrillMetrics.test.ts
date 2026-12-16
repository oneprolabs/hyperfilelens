// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import type { TaskStatistics } from '../lib/taskApi'
import { en } from '../locales/en'
import Dashboard from './Dashboard.vue'

vi.mock('../lib/api', () => ({ api: vi.fn() }))
vi.mock('../composables/useAuth', () => ({
  currentUser: { value: { id: 7, access_profile: { org_key: 'test-org', organization_mode: 'standard' } } },
  getEffectiveOrgKey: () => 'test-org',
  canAccessPersonalBilling: () => false,
}))

const dashboard = readFileSync(resolve(process.cwd(), 'src/pages/Dashboard.vue'), 'utf8')
const dashboardApi = readFileSync(resolve(process.cwd(), 'src/lib/dashboardApi.ts'), 'utf8')
const tasks = readFileSync(resolve(process.cwd(), 'src/pages/ops/Tasks.vue'), 'utf8')

const wrappers: ReturnType<typeof shallowMount>[] = []
async function render(recovery: Partial<TaskStatistics> = {}, statisticsError?: number) {
  const stats: TaskStatistics = {
    total: 0, running: 0, success: 0, failed: 0, timeout: 0, cancelled: 0, ...recovery,
  }
  vi.mocked(api).mockReset().mockImplementation(async path => {
    if (path.includes('/dashboard-statistics/')) {
      if (statisticsError) throw Object.assign(new Error('Statistics unavailable'), { status: statisticsError })
      return { total: stats, recovery_24h: stats, days: Array.from({ length: 7 }, () => stats) }
    }
    if (path.includes('/alerts/records/?status=firing')) return {
      count: 6,
      results: [{ id: '1', type: 'node', title: 'Host unavailable', status: 'firing', severity: 'warning' }],
    }
    if (path.includes('/licenses/current/')) return { limits: {}, usage: {} }
    if (path.includes('/production-summary/')) return {
      total: 0, available: 0, unavailable: 0,
      hosts: { total: 0, available: 0, unavailable: 0 },
      nas: { total: 0, available: 0, unavailable: 0 },
    }
    if (path.includes('/repositories/dashboard-summary/')) return { repoCount: 0, pools: [] }
    return { count: 0, results: [] }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
  })
  await router.push('/')
  const wrapper = shallowMount(Dashboard, {
    global: {
      plugins: [router, createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { HflPopover: true, ElEmpty: true, RouterLink: false },
      renderStubDefaultSlot: true,
    },
  })
  wrappers.push(wrapper)
  await flushPromises()
  return wrapper
}

afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()) })

describe('Dashboard recovery drill metrics', () => {
  it('limits recovery drill metrics to restores created in the last 24 hours', () => {
    expect(dashboardApi).toContain('dashboardTaskStatistics(new Date(Date.now() - 86_400_000).toISOString()')
    expect(dashboardApi).toContain("exclude_insight_workspace_restores: 'true'")
    expect(dashboardApi).toContain('recoveryDrill24h: summarizeRecoveryDrill24h(summary.recovery_24h)')
    expect(dashboard).not.toContain('overview?.taskStats.running')
  })

  it('opens the task list with the matching recovery drill filters', () => {
    expect(dashboard).toContain("recoveryDrillTasks: '/ops/tasks?task_type=restore&time_mode=24h&time_field=created'")
    expect(tasks).toContain("task_type: textQueryValue(route.query.task_type)")
    expect(tasks).toContain('useTaskTimeRange(route.query)')
    expect(tasks).toContain('stats.value = res.stats')
  })

  it.each([
    { label: 'empty', stats: {}, counts: ['0', '0', '0'] },
    { label: 'running only', stats: { total: 2, running: 2 }, counts: ['0', '2', '0'] },
    { label: 'cancelled only', stats: { total: 1, cancelled: 1 }, counts: ['0', '0', '0'] },
  ])('keeps global alerts out of $label drill results and in the Alerts card', async ({ stats, counts }) => {
    const wrapper = await render(stats)
    const drill = wrapper.get('a[href="/ops/tasks?task_type=restore&time_mode=24h&time_field=created"]')
    expect(drill.get('.ribbon-card__value').text()).toBe('—')
    expect(drill.find('.ribbon-card__badge').exists()).toBe(false)
    expect(drill.findAll('.ribbon-card__stats strong').map(item => item.text())).toEqual(counts)
    expect(drill.attributes('href')).toBe('/ops/tasks?task_type=restore&time_mode=24h&time_field=created')
    const alerts = wrapper.get('.cockpit-alerts')
    expect(alerts.get('.attention-count').text()).toBe('6')
    expect(alerts.text()).toContain('Host unavailable')
    expect(alerts.get('.panel-link').attributes('href')).toBe('/ops/alerts')
  })

  it.each([
    { success: 8, failed: 1, timeout: 1, rate: '80%', atRisk: true },
    { success: 9, failed: 1, timeout: 0, rate: '90%', atRisk: false },
    { success: 10, failed: 0, timeout: 0, rate: '100%', atRisk: false },
  ])('bases the risk badge only on drill outcomes at $rate, despite global alerts', async ({ success, failed, timeout, rate, atRisk }) => {
    const wrapper = await render({ total: 10, success, failed, timeout })
    const drill = wrapper.get('a[href="/ops/tasks?task_type=restore&time_mode=24h&time_field=created"]')
    expect(drill.get('.ribbon-card__value').text()).toBe(rate)
    expect(drill.find('.ribbon-card__badge').exists()).toBe(atRisk)
    if (atRisk) expect(drill.get('.ribbon-card__badge').text()).toBe(en.dashboard.ribbon.slaAtRisk)
    expect(drill.findAll('.ribbon-card__stats strong').map(item => item.text()))
      .toEqual([String(success), '0', String(failed + timeout)])
  })

  it.each([403, 503])('does not present a statistics HTTP %s error as empty drill results', async status => {
    const wrapper = await render({}, status)
    const drill = wrapper.get('a[href="/ops/tasks?task_type=restore&time_mode=24h&time_field=created"]')
    expect(drill.text()).toContain(status === 403 ? en.errors.codes.authForbidden : en.errors.generic.loadFailed)
    expect(drill.find('.ribbon-card__value').exists()).toBe(false)
    expect(drill.find('.ribbon-card__stats strong').exists()).toBe(false)
    expect(drill.find('.ribbon-card__badge').exists()).toBe(false)
    expect(wrapper.get('.cockpit-alerts .attention-count').text()).toBe('6')
  })
})
