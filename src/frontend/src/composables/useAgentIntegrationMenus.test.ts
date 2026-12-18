// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://hfl.example.test/"}

import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TopNav from '../app/layout/TopNav.vue'
import ModulePage from '../components/ModulePage.vue'
import { en } from '../locales/en'
import {
  agentIntegrationPath,
  agentIntegrationRouteRedirect,
  integrationAuditPath,
  integrationAuditPermission,
  integrationOAuthPath,
  integrationKeysPath,
} from '../lib/agentIntegrationNavigation'
import { useAgentIntegrationMenus } from './useAgentIntegrationMenus'

const profile = ref<{ is_organization_member: boolean; authority_source: string } | undefined>()
const audit = ref(false)
const impersonating = ref(false)
const storage = new Map<string, string>()
const localStorageMock = {
  clear: () => storage.clear(),
  getItem: (key: string) => storage.get(key) ?? null,
  setItem: (key: string, value: string) => storage.set(key, value),
  removeItem: (key: string) => storage.delete(key),
}
vi.mock('./useTenantPermissions', () => ({
  useTenantPermissions: () => ({ profile, has: (permission: string) => permission === 'operations.tasks.view'
    || (permission === integrationAuditPermission && audit.value) }),
}))
vi.mock('../lib/agentIntegrationApi', () => ({ readCodexRelease: vi.fn().mockResolvedValue({ desktopOAuthEnabled: true }) }))
vi.mock('../lib/impersonation', () => ({ isImpersonating: () => impersonating.value }))

async function render(path = agentIntegrationPath) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
  })
  await router.push(path)
  const wrapper = mount(defineComponent({
    setup() {
      const menus = useAgentIntegrationMenus()
      return () => [h(TopNav), h(ModulePage, { menus: menus.value })]
    },
  }), {
    global: {
      plugins: [router, createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { NavNotificationPopover: true, NavUserMenu: true, OrgSwitcher: true, LanguageSwitcher: true },
    },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('Agent Integration navigation', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', localStorageMock)
    localStorage.clear()
    profile.value = { is_organization_member: true, authority_source: 'role' }
    audit.value = true
    impersonating.value = false
  })

  afterEach(() => vi.unstubAllGlobals())

  it('uses a top-level entry and highlights exactly one of the two module sidebar links', async () => {
    const { wrapper, router } = await render()
    const primaryLinks = wrapper.findAll('.nav-menu a')
    expect(primaryLinks.at(-1)?.attributes('href')).toBe(agentIntegrationPath)
    expect(primaryLinks.at(-1)?.text()).toBe('Agent Integration')
    const links = wrapper.findAll('.sidebar-nav a')
    expect(links.map(link => link.attributes('href'))).toEqual([
      agentIntegrationPath, integrationKeysPath, integrationOAuthPath,
    ])
    expect(links.map(link => link.text())).toEqual(['Agent Integration', 'API Keys', 'OAuth Authorizations'])
    for (const path of [agentIntegrationPath, integrationKeysPath, integrationOAuthPath]) {
      await router.push(path)
      await flushPromises()
      expect(wrapper.get('.nav-menu a.active').attributes('href')).toBe(agentIntegrationPath)
      expect(wrapper.findAll('.sidebar-nav a.active').map(link => link.attributes('href'))).toEqual([path.split('?')[0]])
    }
    wrapper.unmount()
  })

  it('keeps audit permission separate and hides the module outside a normal organization membership', async () => {
    audit.value = false
    const { wrapper } = await render(integrationKeysPath)
    expect(wrapper.find(`.sidebar-nav a[href="${integrationAuditPath}"]`).exists()).toBe(false)
    expect(wrapper.find(`.nav-menu a[href="${agentIntegrationPath}"]`).exists()).toBe(true)
    impersonating.value = true
    await flushPromises()
    expect(wrapper.find(`.nav-menu a[href="${agentIntegrationPath}"]`).exists()).toBe(false)
    impersonating.value = false
    profile.value = { is_organization_member: true, authority_source: 'support_readonly' }
    await flushPromises()
    expect(wrapper.find(`.nav-menu a[href="${agentIntegrationPath}"]`).exists()).toBe(false)
    wrapper.unmount()
  })

  it('guards direct URLs without taking over general Operations Audit', () => {
    expect(agentIntegrationRouteRedirect(integrationKeysPath, false, true)).toBe('/')
    expect(agentIntegrationRouteRedirect(`${integrationAuditPath.toUpperCase()}/`, true, false)).toBe(agentIntegrationPath)
    expect(agentIntegrationRouteRedirect(integrationAuditPath, true, true)).toBeUndefined()
    expect(agentIntegrationRouteRedirect('/ops/audit-logs', false, false)).toBeUndefined()
  })
})
