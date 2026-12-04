// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { currentUser } from './useAuth'
import { useTenantAlertCapabilities } from './useTenantAlertCapabilities'

const mocks = vi.hoisted(() => ({ metadata: vi.fn() }))
vi.mock('../lib/alertApi', () => ({ fetchMetadata: mocks.metadata }))
vi.mock('./useAuth', async () => {
  const { ref } = await import('vue')
  const currentUser = ref()
  return {
    currentUser,
    getEffectiveOrgKey: () => currentUser.value?.access_profile?.org_key || '',
  }
})

const wrappers: ReturnType<typeof mount>[] = []
function user(org = 'personal') {
  return {
    id: 7, username: 'member', email: 'member@example.com',
    access_profile: {
      org_key: org, role: 'operator', permissions: ['operations.alert_rules.manage'],
      visible_features: [], available_platforms: [], landing_path: '/',
    },
  }
}
function render(enabled = ref(true)) {
  let capabilities!: ReturnType<typeof useTenantAlertCapabilities>
  const wrapper = mount(defineComponent({
    setup() {
      capabilities = useTenantAlertCapabilities(enabled)
      return () => null
    },
  }))
  wrappers.push(wrapper)
  return { capabilities, enabled }
}

describe('tenant alert configuration hints', () => {
  beforeEach(() => {
    mocks.metadata.mockReset()
    currentUser.value = user()
    mocks.metadata.mockResolvedValue({
      organization_key: 'personal', resource_types: ['agent_proxy', 'task'],
      restore_defaults: false,
    })
  })
  afterEach(() => {
    wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('fails closed, then exposes only supported targets', async () => {
    const { capabilities } = render()
    expect(capabilities.allowsResourceType('agent_proxy')).toBe(false)
    expect(capabilities.canRestoreDefaults.value).toBe(false)
    await flushPromises()
    expect(capabilities.allowsResourceType('agent_proxy')).toBe(true)
    expect(capabilities.allowsResourceType('task')).toBe(true)
    expect(capabilities.allowsResourceType('gateway')).toBe(false)
    expect(capabilities.allowsResourceType('sync_proxy')).toBe(false)
    expect(capabilities.allowsResourceType('system')).toBe(false)
    expect(capabilities.canRestoreDefaults.value).toBe(false)
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('ignores stale org responses and revoked permissions', async () => {
    let finish!: (value: unknown) => void
    mocks.metadata.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const { capabilities } = render()
    currentUser.value = user('another')
    mocks.metadata.mockResolvedValue({
      organization_key: 'another', resource_types: ['task'], restore_defaults: false,
    })
    await flushPromises()
    finish({ organization_key: 'personal', resource_types: ['system'], restore_defaults: true })
    await flushPromises()
    expect(capabilities.canRestoreDefaults.value).toBe(false)
    expect(capabilities.allowsResourceType('system')).toBe(false)
    expect(capabilities.allowsResourceType('task')).toBe(true)
    mocks.metadata.mockRejectedValue(new Error('Unavailable'))
    currentUser.value = {
      ...user('another'),
      access_profile: { ...user('another').access_profile, permissions: [] },
    }
    await flushPromises()
    expect(capabilities.allowsResourceType('task')).toBe(false)
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('separates monitoring targets from business event targets', async () => {
    mocks.metadata.mockResolvedValue({
      organization_key: 'personal', resource_types: ['agent_proxy', 'gateway'],
      resource_types_by_alert_type: {
        health: ['agent_proxy'], metric: ['agent_proxy'], event: ['gateway'], task: [],
      },
      restore_defaults: false,
    })
    const { capabilities } = render()
    await flushPromises()
    expect(capabilities.allowsResourceType('agent_proxy', 'metric')).toBe(true)
    expect(capabilities.allowsResourceType('gateway', 'metric')).toBe(false)
    expect(capabilities.allowsResourceType('gateway', 'health')).toBe(false)
    expect(capabilities.allowsResourceType('gateway', 'event')).toBe(true)
    expect(capabilities.allowsResourceType('agent_proxy', 'task')).toBe(false)
    expect(capabilities.allowsResourceType('gateway', 'unknown')).toBe(false)
  })

  it('does not request tenant hints from the platform editor', async () => {
    render(ref(false))
    await flushPromises()
    expect(mocks.metadata).not.toHaveBeenCalled()
  })

  it.runIf(!__HFL_EXTENSIONS_FRONTEND__)('preserves Community behavior without EE authorization', async () => {
    const { capabilities } = render()
    await flushPromises()
    expect(mocks.metadata).not.toHaveBeenCalled()
    expect(capabilities.allowsResourceType('system')).toBe(true)
    expect(capabilities.canRestoreDefaults.value).toBe(true)
  })
})
