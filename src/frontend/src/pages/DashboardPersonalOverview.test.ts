// @vitest-environment jsdom
import { ref } from 'vue'
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales/en'
import { loadDashboardOverview, summarizeStorage } from '../lib/dashboardApi'
import { USER_USAGE_METERS, type UserUsage, type UserUsageItem } from '../lib/userUsageApi'
import { PERSONAL_USER_QUOTA_METERS } from '../lib/personalUserQuota'
import Dashboard from './Dashboard.vue'

const mocks = vi.hoisted(() => ({ api: vi.fn(), user: null as unknown }))
vi.mock('../lib/api', () => ({ api: mocks.api }))
vi.mock('@ext/platform/personal-billing/contribution', () => ({ accountDashboardLink: () => null }))
vi.mock('../composables/useAuth', () => ({
  get currentUser() { return mocks.user },
  getEffectiveOrgKey: () => (mocks.user as typeof user).value.access_profile.org_key,
}))

const user = ref({
  id: 7,
  access_profile: { org_key: 'personal-org', organization_mode: 'personal', role: 'operator' },
})
const MB = 1024 ** 2
const GB = 1024 ** 3
const MB_DECIMAL = 10 ** 6
const GB_DECIMAL = 10 ** 9
const repository = {
  id: 1, name: 'Default Backup Repository', repo_type: 's3',
  estimated_usage_bytes: 13_867, config: { credential_mode: 'repository_temporary_identity_v1' },
}

function usage(storage: Partial<UserUsageItem> = {}): UserUsage {
  return {
    org_key: user.value.access_profile.org_key, user_id: user.value.id,
    generated_at: '2026-12-01T01:00:00Z', limit_scope: 'organization_user',
    usage_display: {
      scope: 'organization_user', profile: 'personal',
      visible_meter_keys: [...PERSONAL_USER_QUOTA_METERS],
    },
    items: USER_USAGE_METERS.map(key => ({
      key, unit: key.endsWith('_bytes') ? 'bytes' : key === 'ai_tokens' ? 'tokens' : 'count',
      used: key === 'max_storage_bytes' ? 600 * MB_DECIMAL : 0,
      known_used: key === 'max_storage_bytes' ? 600 * MB_DECIMAL : 0,
      status: 'complete', reason: '',
      limit: key === 'max_storage_bytes' ? 5 * GB_DECIMAL : key === 'max_public_gateway_capacity_bytes' ? 100 * MB
        : key === 'ai_tokens' ? 1_000_000 : -1,
      limit_source: PERSONAL_USER_QUOTA_METERS.some(meter => meter === key) ? 'personal_default' : 'default_unlimited',
      ...(key === 'max_storage_bytes' ? storage : {}),
    })),
  }
}

function otherEndpoint(path: string) {
  const statistics = { total: 0, running: 0, success: 0, failed: 0, timeout: 0, cancelled: 0 }
  if (path.includes('/licenses/current/')) return {
    organization_name: 'Standard', usage: { storage_used_bytes: MB }, limits: { max_storage_bytes: GB },
  }
  if (path.includes('/production-summary/')) return {
    total: 2, available: 2, unavailable: 0,
    hosts: { total: 2, available: 2, unavailable: 0 },
    nas: { total: 0, available: 0, unavailable: 0 },
  }
  if (path.includes('/dashboard-summary/')) return summarizeStorage([repository])
  if (path.includes('/repositories/?')) return { count: 1, results: [repository] }
  if (path.includes('/dashboard-statistics/')) return {
    total: statistics, recovery_24h: statistics,
    days: Array.from({ length: 7 }, () => statistics),
  }
  return { count: 0, results: [] }
}

const wrappers: ReturnType<typeof shallowMount>[] = []
async function render() {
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

beforeEach(() => {
  user.value = {
    id: 7,
    access_profile: { org_key: 'personal-org', organization_mode: 'personal', role: 'operator' },
  }
  mocks.user = user
  mocks.api.mockReset().mockImplementation(async (path: string) =>
    path.includes('/my-usage/') ? usage() : otherEndpoint(path))
})
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  vi.useRealTimers()
})

describe.runIf(__HFL_EXTENSIONS_FRONTEND__)('Personal Overview', () => {
  it.each(['operator', 'admin', 'owner'])('shows own capacity, not repository inventory, for %s', async role => {
    user.value.access_profile.role = role
    const wrapper = await render()
    expect(wrapper.classes()).toContain('dashboard-page--personal')
    const storage = wrapper.get('.ribbon-card--emerald')
    expect(storage.get('h3').text()).toBe('Backup Storage')
    expect(storage.get('.ribbon-card__value').text()).toBe('12%')
    expect(storage.get('.ribbon-card__stats').text()).toContain('Used600 MB')
    expect(storage.get('.ribbon-card__stats').text()).toContain('Remaining4.4 GB')
    expect(storage.get('.ribbon-card__stats').text()).toContain('Limit5 GB')
    expect(storage.attributes('href')).toBe('/account/usage')
    expect(wrapper.get('.pipeline__subtitle').text()).toBe(en.dashboard.personalPipelineSubtitle)
    expect(wrapper.findAll('.pipeline__step')[1]!.text()).toContain('600 MB used')
    expect(wrapper.find('.cockpit-storage').exists()).toBe(false)
    expect(wrapper.find('.storage-item__plan').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Unlimited')
    expect(wrapper.text()).not.toContain(en.dashboard.quotaAllUnlimited)
    expect(wrapper.text()).not.toContain(repository.name)
    const quota = wrapper.get('.cockpit-quota')
    expect(quota.get('.panel-link').attributes('href')).toBe('/account/usage')
    expect(quota.findAll('.quota-item__label').map(item => item.text()))
      .toEqual(['Backup Storage', 'AI Tokens', 'Public Gateway Capacity'])
    expect(quota.findAll('.quota-item')).toHaveLength(3)
    expect(quota.text()).toContain('1,000,000')
    expect(mocks.api.mock.calls.filter(([path]) => path.includes('/my-usage/'))).toHaveLength(1)
    expect(mocks.api.mock.calls.some(([path]) =>
      path.includes('/storage/repositories/') || path.includes('/licenses/current/'))).toBe(false)
  })

  it('shows the Plus storage and gateway limits in their subscription units', async () => {
    mocks.api.mockImplementation(async path => path.includes('/my-usage/')
      ? usage({ used: 0, known_used: 0, limit: 50 * GB_DECIMAL }) : otherEndpoint(path))
    const wrapper = await render()
    const storage = wrapper.get('.ribbon-card--emerald .ribbon-card__stats')
    expect(storage.text()).toContain('Remaining50 GB')
    expect(storage.text()).toContain('Limit50 GB')
    const meters = wrapper.findAll('.cockpit-quota .quota-item')
    const backup = meters.find(item => item.get('.quota-item__label').text() === 'Backup Storage')
    const gateway = meters.find(item => item.get('.quota-item__label').text() === 'Public Gateway Capacity')
    expect(backup?.get('.quota-item__limit').text()).toBe('/ 50 GB')
    expect(gateway?.get('.quota-item__limit').text()).toBe('/ 100 MiB')
  })

  it('shows the full monthly AI Token usage and limit', async () => {
    const data = usage()
    const tokens = data.items.find(item => item.key === 'ai_tokens')!
    Object.assign(tokens, { used: 322_443, known_used: 322_443, limit: 2_000_000, period: 'monthly' })
    mocks.api.mockImplementation(async path => path.includes('/my-usage/') ? data : otherEndpoint(path))
    const wrapper = await render()
    const meter = wrapper.findAll('.cockpit-quota .quota-item')
      .find(item => item.get('.quota-item__label').text() === en.licenseQuota.monthlyAiTokens)
    expect(meter?.get('.quota-item__nums').text()).toContain('322,443 / 2,000,000')
  })

  it('preserves small physical usage instead of rounding it to 0.0 GB', async () => {
    mocks.api.mockImplementation(async path => path.includes('/my-usage/')
      ? usage({ used: 27_000, known_used: 27_000 }) : otherEndpoint(path))
    const wrapper = await render()
    expect(wrapper.get('.ribbon-card__stats').text()).not.toContain('0.0 GB')
    expect(wrapper.get('.ribbon-card--emerald').text()).toContain('27 kB')
    expect(wrapper.get('.cockpit-quota').text()).toContain('27 kB')
  })

  it.each(['partial', 'unknown'] as const)('does not present %s measurements as zero usage', async status => {
    mocks.api.mockImplementation(async path => path.includes('/my-usage/')
      ? usage({ status, used: null, known_used: 100 * MB_DECIMAL }) : otherEndpoint(path))
    const wrapper = await render()
    const storage = wrapper.get('.ribbon-card--emerald')
    expect(storage.get('.ribbon-card__value').text()).toBe('—')
    expect(storage.get('.ribbon-card__stats').text()).toContain('Remaining—')
    expect(storage.text()).toContain('Known usage: 100 MB.')
    expect(storage.find('.ribbon-fill').exists()).toBe(false)
    expect(wrapper.get('.cockpit-quota .quota-item').text()).toContain('— / 5 GB')
    expect(wrapper.get('.cockpit-quota .quota-item').find('.quota-bar').exists()).toBe(false)
  })

  it('does not turn an unconfigured plan into Unlimited or 0%', async () => {
    mocks.api.mockImplementation(async path => path.includes('/my-usage/')
      ? usage({ limit: null, limit_source: 'personal_unconfigured' }) : otherEndpoint(path))
    const wrapper = await render()
    expect(wrapper.get('.ribbon-card--emerald .ribbon-card__value').text()).toBe('—')
    expect(wrapper.get('.ribbon-card--emerald').text()).toContain('Not Configured')
    expect(wrapper.get('.cockpit-quota .quota-item').text()).toContain('Not Configured')
    expect(wrapper.text()).not.toContain('Unlimited')
  })

  it.each([
    { used: 0, known_used: 0, limit: 0, pct: '0%', over: false },
    { used: MB, known_used: MB, limit: 0, pct: '100%', over: true },
    { used: 6 * GB, known_used: 6 * GB, limit: 5 * GB, pct: '120%', over: true },
  ])('handles zero/over-limit capacity: %j', async ({ pct, over, ...values }) => {
    mocks.api.mockImplementation(async path => path.includes('/my-usage/') ? usage(values) : otherEndpoint(path))
    const wrapper = await render()
    const storage = wrapper.get('.ribbon-card--emerald')
    expect(storage.get('.ribbon-card__value').text()).toBe(pct)
    expect(storage.get('.ribbon-card__stats').text()).toContain('Remaining0 B')
    expect(storage.text().includes('Over Limit')).toBe(over)
    const bar = wrapper.get('.cockpit-quota .quota-bar')
    expect(bar.attributes('style')).toContain(`width: ${over ? 100 : 0}%`)
  })

  it.each(['wrong-user', 'wrong-org', 'standard-profile', 'unlimited', 'missing-meter'])(
    'fails closed for a %s response without falling back to management endpoints', async kind => {
      const data = usage()
      if (kind === 'wrong-user') data.user_id = 19
      if (kind === 'wrong-org') data.org_key = 'other'
      if (kind === 'standard-profile') data.usage_display.profile = 'standard'
      if (kind === 'unlimited') Object.assign(data.items.find(item => item.key === 'max_storage_bytes')!, {
        limit: -1, limit_source: 'default_unlimited',
      })
      if (kind === 'missing-meter') data.items.pop()
      mocks.api.mockImplementation(async path => path.includes('/my-usage/') ? data : otherEndpoint(path))
      const result = await loadDashboardOverview(key => key)
      expect(result.sections).toMatchObject({ storage: 'unavailable', quota: 'unavailable' })
      expect(result.personalUsage).toBeUndefined()
      expect(mocks.api.mock.calls.some(([path]) => path.includes('/storage/repositories/') || path.includes('/licenses/'))).toBe(false)
    },
  )

  it.each([403, 503])('keeps status %i failures separate from actual zero use', async status => {
    mocks.api.mockImplementation(async path => {
      if (path.includes('/my-usage/')) throw Object.assign(new Error('failed'), { status })
      return otherEndpoint(path)
    })
    const result = await loadDashboardOverview(key => key)
    const state = status === 403 ? 'forbidden' : 'unavailable'
    expect(result.sections).toMatchObject({ storage: state, quota: state })
    expect(result.personalUsage).toBeUndefined()
  })

  it('retries both capacity and quota cards with one new snapshot', async () => {
    mocks.api.mockImplementation(async path => {
      if (path.includes('/my-usage/')) throw new Error('failed')
      return otherEndpoint(path)
    })
    const previous = await loadDashboardOverview(key => key)
    mocks.api.mockReset().mockResolvedValue(usage())
    const result = await loadDashboardOverview(key => key, undefined, { previous, section: 'quota' })
    expect(result.sections).toMatchObject({ storage: 'ready', quota: 'ready' })
    expect(result.personalUsage).toEqual(usage())
    expect(mocks.api).toHaveBeenCalledOnce()
  })

  it.each([
    { used: 0, known_used: 0, status: 'complete' as const, empty: true },
    { used: MB, known_used: MB, status: 'complete' as const, empty: false },
    { used: null, known_used: 0, status: 'unknown' as const, empty: false },
  ])('only considers proven zero storage empty: %j', async ({ empty, ...storage }) => {
    mocks.api.mockImplementation(async path => {
      if (path.includes('/my-usage/')) return usage(storage)
      if (path.includes('/production-summary/')) return {
        total: 0, available: 0, unavailable: 0,
        hosts: { total: 0, available: 0, unavailable: 0 },
        nas: { total: 0, available: 0, unavailable: 0 },
      }
      return otherEndpoint(path)
    })
    expect((await loadDashboardOverview(key => key)).isEmpty).toBe(empty)
  })

  it('times out a stalled usage request without blocking other sections or leaking timers', async () => {
    vi.useFakeTimers()
    mocks.api.mockImplementation(async path => path.includes('/my-usage/') ? new Promise(() => {}) : otherEndpoint(path))
    const progress = vi.fn()
    const pending = loadDashboardOverview(key => key, progress)
    await vi.waitFor(() => expect(progress.mock.lastCall?.[0].sections.running).toBe('ready'))
    await vi.advanceTimersByTimeAsync(15_000)
    expect((await pending).sections).toMatchObject({ storage: 'unavailable', quota: 'unavailable' })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('clears the Personal view and links when switching to a standard organization', async () => {
    const wrapper = await render()
    user.value.access_profile = { org_key: 'standard-org', organization_mode: 'standard', role: 'owner' }
    await flushPromises()
    expect(wrapper.classes()).not.toContain('dashboard-page--personal')
    expect(wrapper.find('.cockpit-storage').exists()).toBe(true)
    expect(wrapper.get('.ribbon-card--emerald').attributes('href')).toBe('/node/repositories')
    expect(wrapper.get('.cockpit-quota .panel-link').attributes('href')).toBe('/node/subscription')
    expect(wrapper.text()).not.toContain('Remaining4.4 GB')
  })

  it('ignores old usage that resolves after switching accounts', async () => {
    const old = usage()
    let resolveOld!: (data: UserUsage) => void
    mocks.api.mockImplementation(async path => {
      if (!path.includes('/my-usage/')) return otherEndpoint(path)
      return user.value.id === 7 ? new Promise<UserUsage>(resolve => { resolveOld = resolve }) : usage({
        used: MB_DECIMAL, known_used: MB_DECIMAL,
      })
    })
    const wrapper = await render()
    user.value.id = 19
    await flushPromises()
    resolveOld(old)
    await flushPromises()
    const storage = wrapper.get('.ribbon-card--emerald')
    expect(storage.text()).toContain('Used 1 MB')
    expect(storage.text()).not.toContain('600 MB')
  })
})

it.runIf(!__HFL_EXTENSIONS_FRONTEND__)('keeps standalone OSS Overview unchanged even with a Personal-looking profile', async () => {
  const wrapper = await render()
  expect(wrapper.classes()).not.toContain('dashboard-page--personal')
  expect(wrapper.get('.ribbon-card--emerald h3').text()).toBe('Target Storage')
  expect(wrapper.find('.cockpit-storage').exists()).toBe(true)
  expect(mocks.api.mock.calls.some(([path]) => path.includes('/my-usage/'))).toBe(false)
})
