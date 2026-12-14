// @vitest-environment jsdom
import { ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales/en'
import { USER_USAGE_METERS, validUserUsage, type UserUsage } from '../lib/userUsageApi'
import UserResourceUsage from './UserResourceUsage.vue'
import { PERSONAL_USER_QUOTA_METERS } from '../lib/personalUserQuota'
import type { UsageDisplay } from '../lib/usageDisplay'

function personalDisplay(): UsageDisplay {
  return {
    scope: 'organization_user', profile: 'personal',
    visible_meter_keys: [
      'max_source_hosts', 'max_protected_sources', 'max_alert_policies',
      'max_storage_bytes', 'max_public_gateway_capacity_bytes', 'ai_tokens',
    ],
  }
}

const mocks = vi.hoisted(() => ({ api: vi.fn(), auth: { currentUser: null as unknown }, org: vi.fn(), copy: vi.fn(), personalBilling: vi.fn() }))
vi.mock('../composables/useAuth', () => ({
  get currentUser() { return mocks.auth.currentUser },
  getEffectiveOrgKey: mocks.org,
  canAccessPersonalBilling: mocks.personalBilling,
}))
vi.mock('../lib/api', () => ({ api: mocks.api, isAbortError: (error: Error) => error.name === 'AbortError' }))
vi.mock('../lib/clipboard', () => ({ copyTextToClipboard: mocks.copy }))

function payload(user = 7, org = 'org-a'): UserUsage {
  return {
    org_key: org, user_id: user, limit_scope: 'organization_user',
    generated_at: '2026-11-13T01:00:00Z',
    usage_display: {
      scope: 'organization_user', profile: 'standard',
      visible_meter_keys: [...USER_USAGE_METERS],
    },
    items: USER_USAGE_METERS.map(key => ({
      key, unit: key.endsWith('_bytes') ? 'bytes' : key === 'ai_tokens' ? 'tokens' : 'count',
      used: 2, known_used: 2, status: 'complete', reason: '',
      limit: -1, limit_source: 'default_unlimited',
    })),
  }
}
const user = ref({ id: 7, access_profile: { org_key: 'org-a' } })
const wrappers: ReturnType<typeof mount>[] = []
function render(props = {}) {
  const wrapper = mount(UserResourceUsage, {
    props,
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { ElButton: { props: { tag: { default: 'button' } }, template: '<component :is="tag"><slot /></component>' } },
    },
  })
  wrappers.push(wrapper)
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.personalBilling.mockReturnValue(false)
  mocks.auth.currentUser = user
  user.value = { id: 7, access_profile: { org_key: 'org-a' } }
  mocks.org.mockReturnValue('org-a')
  mocks.api.mockResolvedValue(payload())
})
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()) })

describe('organization-user resource usage', () => {
  it('shows personal storage and AI suspension without removing usage or exposing billing actions', async () => {
    const data = payload()
    data.usage_display = personalDisplay()
    data.items.find(item => item.key === 'max_storage_bytes')!.writes_paused = true
    Object.assign(data.items.find(item => item.key === 'ai_tokens')!, { period: 'monthly', access_paused: true })
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-meter="max_storage_bytes"]').text()).toContain('Backups paused')
    const ai = wrapper.get('[data-meter="ai_tokens"]')
    expect(ai.text()).toContain('AI access paused')
    expect(ai.get('.user-resource-usage__value').text()).toBe('2')
    expect(wrapper.find('a[href*="subscription"]').exists()).toBe(false)
  })
  it('renders the server-selected Personal Member cards in order without changing values', async () => {
    const data = payload()
    data.usage_display = personalDisplay()
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    expect(wrapper.findAll('[data-meter]').map(card => card.attributes('data-meter')))
      .toEqual(data.usage_display.visible_meter_keys)
    expect(wrapper.find('[data-meter="max_gateways"]').exists()).toBe(false)
    expect(wrapper.find('[data-meter="max_object_storage"]').exists()).toBe(false)
    expect(wrapper.get('[data-meter="max_source_hosts"] .user-resource-usage__value').text()).toBe('2')
  })

  it.each([0, 1])('uses proven managed inventory in member details without mutating raw usage: %i', async count => {
    const data = payload(19)
    data.usage_display = personalDisplay()
    data.usage_display.visible_meter_keys.splice(1, 0, 'max_object_storage', 'max_gateways')
    data.usage_display.managed_repository_count = count
    mocks.api.mockResolvedValue(data)
    const wrapper = render({ userId: 19 })
    await flushPromises()
    expect(wrapper.findAll('[data-meter]')).toHaveLength(8)
    expect(wrapper.get('[data-meter="max_object_storage"] .user-resource-usage__label').text())
      .toBe('Backup Repositories')
    expect(wrapper.get('[data-meter="max_object_storage"] .user-resource-usage__value').text()).toBe(String(count))
    expect(data.items.find(row => row.key === 'max_object_storage')?.used).toBe(2)
    expect(data.items.find(row => row.key === 'max_object_storage')?.known_used).toBe(2)
    expect(wrapper.get('[data-meter="max_gateways"] .user-resource-usage__value').text()).toBe('2')
  })

  it.each([undefined, { ...personalDisplay(), visible_meter_keys: ['unknown'] }])(
    'does not fall back to all cards for invalid metadata: %j', async usageDisplay => {
      mocks.api.mockResolvedValue({ ...payload(), usage_display: usageDisplay })
      const wrapper = render()
      await flushPromises()
      expect(wrapper.text()).toContain(en.accountUsage.loadFailed)
      expect(wrapper.findAll('[data-meter]')).toHaveLength(0)
    },
  )

  it.each(['personal_default', 'personal_unconfigured'] as const)(
    'omits repository metadata guidance from Personal Edition backup storage with %s limits',
    async limitSource => {
      const data = payload()
      data.usage_display = personalDisplay()
      for (const item of data.items) {
        if (PERSONAL_USER_QUOTA_METERS.some(key => key === item.key)) {
          Object.assign(item, {
            limit: limitSource === 'personal_default' ? 5 * 1024 ** 3 : null,
            limit_source: limitSource,
          })
        }
      }
      mocks.api.mockResolvedValue(data)
      const wrapper = render()
      await flushPromises()
      const card = wrapper.get('[data-meter="max_storage_bytes"]')
      expect(card.text()).not.toContain(en.accountUsage.storageMetadataHint)
      expect(card.get('.user-resource-usage__value').text()).toBe('< 1 MB')
      expect(wrapper.findAll('.user-resource-usage__hint')).toHaveLength(0)
    },
  )

  it('does not add metadata guidance to standard organization usage', async () => {
    const wrapper = render()
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.accountUsage.storageMetadataHint)
    expect(wrapper.get('[data-meter="max_storage_bytes"] .user-resource-usage__value').text()).toBe('< 1 MB')
  })

  it('keeps unknown personal storage usage unknown without repository metadata guidance', async () => {
    const data = payload()
    data.usage_display = personalDisplay()
    Object.assign(data.items.find(item => item.key === 'max_storage_bytes')!, {
      used: null, known_used: 0, status: 'unknown', reason: 'storage_attribution',
      limit: 5 * 1024 ** 3, limit_source: 'personal_default',
    })
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    const card = wrapper.get('[data-meter="max_storage_bytes"]')
    expect(card.get('.user-resource-usage__value').text()).toBe('—')
    expect(card.find('[role="progressbar"]').exists()).toBe(false)
    expect(card.text()).not.toContain(en.accountUsage.storageMetadataHint)
    expect(card.get('button').text()).toBe(en.repositoriesPage.quotaUsageCopyDiagnostics)
  })

  it.each([undefined, 19])('shows actual usage with unconfigured limits for self/member %s', async userId => {
    const data = payload(userId ?? 7)
    data.items.forEach(item => {
      if (PERSONAL_USER_QUOTA_METERS.some(key => key === item.key)) {
        Object.assign(item, { limit: null, limit_source: 'personal_unconfigured' })
      }
    })
    mocks.api.mockResolvedValue(data)
    const wrapper = render({ userId })
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.accountUsage.loadFailed)
    expect(wrapper.findAll('[data-meter]')).toHaveLength(USER_USAGE_METERS.length)
    expect(wrapper.text()).not.toContain(en.accountUsage.limitsNotConfigured)
    expect(wrapper.find('.user-resource-usage__notice').exists()).toBe(false)
    for (const key of PERSONAL_USER_QUOTA_METERS) {
      const card = wrapper.get(`[data-meter="${key}"]`)
      expect(card.get('.user-resource-usage__limit').text()).toBe('Not Configured')
      expect(card.get('.user-resource-usage__value').text()).not.toBe('—')
      expect(card.find('[role="progressbar"]').exists()).toBe(false)
      expect(card.find('.user-resource-usage__fill').exists()).toBe(false)
    }
    expect(wrapper.get('[data-meter="max_source_hosts"] .user-resource-usage__limit').text()).toBe('Unlimited')
  })

  it('rejects unconfigured limits with invalid sources, values, or unrelated meters', () => {
    for (const [key, limit, source] of [
      ['max_source_hosts', null, 'personal_unconfigured'],
      ['ai_tokens', null, 'personal_default'],
      ['ai_tokens', null, 'default_unlimited'],
      ['ai_tokens', -1, 'personal_unconfigured'],
      ['ai_tokens', 0, 'personal_unconfigured'],
      ['ai_tokens', undefined, 'personal_unconfigured'],
    ]) {
      const data = payload()
      Object.assign(data.items.find(item => item.key === key)!, { limit, limit_source: source })
      expect(validUserUsage(data, 'org-a', 7)).toBe(false)
    }
  })

  it('renders finite limits, clamps overage progress, and keeps other meters Unlimited', async () => {
    const data = payload()
    Object.assign(data.items.find(i => i.key === 'ai_tokens')!, {
      used: 1500, known_used: 1500, limit: 1000, limit_source: 'personal_default',
    })
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    const card = wrapper.get('[data-meter="ai_tokens"]')
    expect(card.get('.user-resource-usage__limit').text()).toBe('1,000')
    expect(card.get('[role="progressbar"]').attributes('aria-valuemax')).toBe('1000')
    expect(card.get('.user-resource-usage__fill').attributes('style')).toContain('width: 100%')
    expect(card.find('.is-exceeded').exists()).toBe(true)
    expect(wrapper.text()).toContain('Unlimited')
  })

  it('distinguishes zero allowance and unknown consumption from Unlimited', async () => {
    const data = payload()
    Object.assign(data.items.find(i => i.key === 'ai_tokens')!, {
      used: 0, known_used: 0, limit: 0, limit_source: 'personal_default',
    })
    Object.assign(data.items.find(i => i.key === 'max_storage_bytes')!, {
      used: null, known_used: 0, status: 'unknown', limit: 1024,
      limit_source: 'personal_default', reason: 'storage_attribution',
    })
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-meter="ai_tokens"] .user-resource-usage__limit').text()).toBe('0')
    expect(wrapper.get('[data-meter="ai_tokens"] .user-resource-usage__fill').attributes('style')).toContain('width: 0%')
    expect(wrapper.find('[data-meter="max_storage_bytes"] [role="progressbar"]').exists()).toBe(false)
    expect(wrapper.get('[data-meter="max_storage_bytes"] .user-resource-usage__value').text()).toBe('—')
  })

  it('explains persistent workspace attribution conflicts without displaying zero usage', async () => {
    const data = payload()
    Object.assign(data.items.find(i => i.key === 'max_public_gateway_capacity_bytes')!, {
      used: null, known_used: 0, status: 'unknown', limit: 1024,
      limit_source: 'personal_default', reason: 'workspace_attribution_conflict',
    })
    mocks.api.mockResolvedValue(data)
    const wrapper = render()
    await flushPromises()
    const card = wrapper.get('[data-meter="max_public_gateway_capacity_bytes"]')
    expect(card.text()).toContain(en.accountUsage.reasons.workspace_attribution)
    expect(card.get('.user-resource-usage__value').text()).toBe('—')
  })

  it('rejects invalid allowance values and mismatched policy sources', () => {
    for (const limit of [-1, -2, NaN, Infinity, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
      const data = payload()
      Object.assign(data.items.find(i => i.key === 'ai_tokens')!, { limit, limit_source: 'personal_default' })
      expect(validUserUsage(data, 'org-a', 7)).toBe(false)
    }
    const data = payload()
    data.items[0]!.limit = 100
    expect(validUserUsage(data, 'org-a', 7)).toBe(false)
  })

  it('loads self without a subscription permission and shows Unlimited without percentages', async () => {
    const wrapper = render()
    await flushPromises()
    expect(mocks.api).toHaveBeenCalledWith('/api/v1/subscription/my-usage/', { signal: expect.any(AbortSignal) })
    expect(wrapper.findAll('[data-meter]')).toHaveLength(USER_USAGE_METERS.length)
    expect(wrapper.text()).toContain('Unlimited')
    expect(wrapper.text()).not.toContain('%')
    expect(wrapper.find('[role="progressbar"]').exists()).toBe(false)
  })

  it('loads member by user ID, not membership ID', async () => {
    mocks.api.mockResolvedValue(payload(19))
    const wrapper = render({ userId: 19 })
    await flushPromises()
    expect(mocks.api).toHaveBeenCalledWith('/api/v1/subscription/member-usage/19/', { signal: expect.any(AbortSignal) })
    expect(wrapper.findAll('[data-meter]')).toHaveLength(USER_USAGE_METERS.length)
  })

  it('keeps unknown and partial usage distinct from measured zero', async () => {
    const response = payload()
    Object.assign(response.items.find(i => i.key === 'max_storage_bytes')!, {
      used: null, known_used: 0, status: 'unknown', reason: 'storage_attribution',
    })
    Object.assign(response.items.find(i => i.key === 'ai_tokens')!, {
      used: null, known_used: 123, status: 'partial', reason: 'unattributed_history',
    })
    mocks.api.mockResolvedValue(response)
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-meter="max_storage_bytes"] .user-resource-usage__value').text()).toBe('—')
    expect(wrapper.get('[data-meter="max_storage_bytes"]').text()).not.toContain(en.accountUsage.reasons.storage_attribution)
    const storage = wrapper.get('[data-meter="max_storage_bytes"]')
    expect(storage.text()).toContain(en.repositoriesPage.quotaUsageMeasurementIncomplete)
    expect(storage.text()).toContain(en.repositoriesPage.quotaUsageShareDiagnostics)
    await storage.get('button').trigger('click')
    await flushPromises()
    expect(mocks.copy).toHaveBeenLastCalledWith(expect.stringContaining(en.repositoriesPage.quotaUsageMeasurementIncomplete))
    expect(storage.get('[role="status"]').text()).toBe(en.common.copied)
    expect(wrapper.find('[data-meter="ai_tokens"] button').exists()).toBe(false)
    expect(wrapper.get('[data-meter="ai_tokens"]').text()).toContain('Known usage: 123.')
  })

  it('explains how to ask for access instead of retrying a denied request', async () => {
    mocks.api.mockRejectedValueOnce({ status: 403 })
    const wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain(en.accountUsage.denied)
    expect(wrapper.text()).toContain(en.accountUsage.requestAccess)
    expect(wrapper.find('[data-meter]').exists()).toBe(false)
    expect(wrapper.find('.user-resource-usage__retry').exists()).toBe(false)
  })

  it('shows the support email after retrying a personal subscriber’s usage request', async () => {
    mocks.personalBilling.mockReturnValue(true)
    mocks.api.mockRejectedValueOnce({ status: 503 }).mockRejectedValueOnce({ status: 503 })
    const wrapper = render()
    await flushPromises()
    expect(wrapper.find('a[href^="mailto:"]').exists()).toBe(false)
    await wrapper.get('.user-resource-usage__retry').trigger('click')
    await flushPromises()
    expect(wrapper.get('a[href^="mailto:"]').attributes('href')).toBe('mailto:oneprolabs@oneprocloud.com')
    expect(wrapper.text()).not.toContain(en.accountUsage.persistentFailure)
  })

  it('suggests administrator help only after retry fails and resets after success', async () => {
    mocks.api.mockRejectedValueOnce({ status: 503 }).mockRejectedValueOnce({ status: 503 })
    const wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain(en.accountUsage.loadFailed)
    expect(wrapper.text()).not.toContain(en.accountUsage.persistentFailure)
    await wrapper.get('.user-resource-usage__retry').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.accountUsage.persistentFailure)
    await wrapper.get('.user-resource-usage__retry').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-meter]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain(en.accountUsage.persistentFailure)
  })

  it('aborts and ignores stale member responses, including failures', async () => {
    let resolve!: (value: UserUsage) => void
    mocks.api.mockReturnValueOnce(new Promise(finish => { resolve = finish }))
    const wrapper = render({ userId: 8 })
    const signal = mocks.api.mock.calls[0][1].signal as AbortSignal
    mocks.api.mockResolvedValue(payload(9))
    await wrapper.setProps({ userId: 9 })
    await flushPromises()
    expect(signal.aborted).toBe(true)
    resolve(payload(8))
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.accountUsage.loadFailed)
    expect(wrapper.findAll('[data-meter]')).toHaveLength(USER_USAGE_METERS.length)
  })

  it('clears previous usage and rejects late responses on organization and account changes', async () => {
    const wrapper = render()
    await flushPromises()
    let finish!: (value: UserUsage) => void
    mocks.api.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    mocks.org.mockReturnValue('org-b')
    user.value = { id: 7, access_profile: { org_key: 'org-b' } }
    await flushPromises()
    expect(wrapper.find('[data-meter]').exists()).toBe(false)
    mocks.api.mockResolvedValue(payload(18, 'org-b'))
    user.value = { id: 18, access_profile: { org_key: 'org-b' } }
    await flushPromises()
    finish(payload(7, 'org-b'))
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.accountUsage.loadFailed)
    expect(wrapper.findAll('[data-meter]')).toHaveLength(USER_USAGE_METERS.length)
  })

  it('does not request inactive panes, aborts on close, and reloads on reopening', async () => {
    const wrapper = render({ active: false })
    await flushPromises()
    expect(mocks.api).not.toHaveBeenCalled()
    await wrapper.setProps({ active: true })
    await flushPromises()
    const signal = mocks.api.mock.calls[0][1].signal
    await wrapper.setProps({ active: false })
    expect(signal.aborted).toBe(true)
    expect(wrapper.find('[data-meter]').exists()).toBe(false)
    await wrapper.setProps({ active: true })
    await flushPromises()
    expect(mocks.api).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    expect(mocks.api.mock.calls[1][1].signal.aborted).toBe(true)
  })

  it('rejects malformed and cross-context responses rather than silently omitting meters', async () => {
    mocks.api.mockResolvedValue({ ...payload(), items: [] })
    const wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain(en.accountUsage.loadFailed)
    expect(validUserUsage(payload(), 'foreign', 7)).toBe(false)
    expect(validUserUsage(payload(), 'org-a', 8)).toBe(false)
    for (const bad of [NaN, Infinity, -1, null, '2']) {
      // Each invalid measurement must fail without crashing the view.
      const data = payload()
      Object.assign(data.items[0], { used: bad })
      expect(validUserUsage(data, 'org-a', 7)).toBe(false)
    }
    const duplicate = payload()
    duplicate.items[1] = { ...duplicate.items[0] }
    expect(validUserUsage(duplicate, 'org-a', 7)).toBe(false)
  })
})
