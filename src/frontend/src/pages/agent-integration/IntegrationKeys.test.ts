// @vitest-environment jsdom

import { DOMWrapper, enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { ElAlert, ElButton, ElDropdown, ElDropdownItem, ElDropdownMenu, ElTable, ElTableColumn, ElTag, ElTooltip } from 'element-plus'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, routerKey } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import DangerConfirmDialog from '../../components/DangerConfirmDialog.vue'
import { currentUser } from '../../composables/useAuth'
import { listIntegrationKeys, updateIntegrationKey, type IntegrationKey, type IntegrationKeyQuota } from '../../lib/agentIntegrationApi'
import { agentIntegrationPath, integrationKeysPath } from '../../lib/agentIntegrationNavigation'
import { en } from '../../locales/en'
import IntegrationKeyAuditDrawer from './IntegrationKeyAuditDrawer.vue'
import IntegrationKeys from './IntegrationKeys.vue'
import { integrationKeyLifetime } from './integrationKeyLifetime'
import { takeInstallPrompt } from './installPromptIntent'

vi.mock('../../composables/useAuth', () => ({ currentUser: ref(null) }))
vi.mock('../../composables/useTenantPermissions', () => ({ useTenantPermissions: () => ({ has: () => false }) }))
vi.mock('../../lib/agentIntegrationApi', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../lib/agentIntegrationApi')>(),
  listIntegrationKeys: vi.fn(),
  updateIntegrationKey: vi.fn(),
}))
enableAutoUnmount(afterEach)
afterEach(() => {
  currentUser.value = null
  vi.resetAllMocks()
})

const key: IntegrationKey = {
  id: 'key-id', name: 'Example key', organization: 'test-org', status: 'expired', scope: 'backup_tasks.read',
  created_at: '2028-01-31T12:00:00.001Z', expires_at: '2028-02-29T12:00:00.000Z',
}

it.each([
  ['2028-01-31T12:00:00.001Z', '2028-02-29T12:00:00Z', 1],
  ['2028-01-31T12:00:00Z', '2028-04-30T12:00:00Z', 3],
  ['2028-10-31T12:00:00Z', '2029-04-30T12:00:00Z', 6],
  ['2028-02-01T00:00:00.005Z', '2028-02-29T23:59:59.990Z', 1],
  ['2028-02-29T12:00:00.001Z', '2029-02-28T12:00:00Z', 12],
  ['2028-02-29T12:00:00Z', '2031-02-28T12:00:00Z', 36],
  ['2028-01-31T12:00:00Z', null, 0],
  ['2028-01-31T12:00:00Z', '2028-02-02T12:00:00Z', 'custom'],
  ['invalid', '2028-02-29T12:00:00Z', undefined],
])('derives the original calendar validity from %s to %s', (created_at, expires_at, months) => {
  expect(integrationKeyLifetime({ created_at, expires_at })).toBe(months)
})

function mountKeys(keys: IntegrationKey[], quota?: IntegrationKeyQuota, router?: ReturnType<typeof createRouter>) {
  vi.mocked(listIntegrationKeys).mockResolvedValue({ keys, quota })
  return mount(IntegrationKeys, {
    attachTo: document.body,
    global: {
      components: { ElAlert, ElButton, ElDropdown, ElDropdownItem, ElDropdownMenu, ElTable, ElTableColumn, ElTag, ElTooltip },
      directives: { loading: () => {} },
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } }), ...(router ? [router] : [])],
      provide: router ? undefined : { [routerKey as symbol]: {} },
      stubs: {
        RouterLink: RouterLinkStub,
        ModulePage: { template: '<main><slot /></main>' },
        IntegrationKeyDialog: true,
        IntegrationKeyAuditDrawer: true,
        IntegrationKeyRevealDialog: true,
        DangerConfirmDialog: true,
      },
    },
  })
}

it('places original validity between expiration and status, with an accessible icon menu', async () => {
  const wrapper = mountKeys([
    key,
    { ...key, id: 'permanent-id', status: 'active', expires_at: null },
  ])
  await flushPromises()
  const labels = en.agentIntegration
  const columns = wrapper.findAll('thead th').map(th => th.text())
  const expiryIndex = columns.indexOf(labels.expires)
  expect(columns.slice(expiryIndex, expiryIndex + 3)).toEqual([labels.expires, labels.keyLifetime, labels.status])
  const rows = wrapper.findAll('tbody tr')
  expect(rows.map(row => row.findAll('td')[expiryIndex + 1].text())).toEqual([labels.lifetimes.m1, labels.lifetimes.m0])
  expect(rows[1].findAll('td')[expiryIndex].text()).toBe('—')

  const menu = rows[1].get(`button[aria-label="${labels.more}"]`)
  expect(menu.text()).toBe('')
  expect(menu.get('svg').attributes('aria-hidden')).toBe('true')
  await menu.trigger('click')
  await vi.waitFor(() => expect(menu.attributes('aria-expanded')).toBe('true'))
  const menuItems = Array.from(document.querySelectorAll('[role="menuitem"]')).map(item => item.textContent?.trim())
  expect(menuItems).toEqual(expect.arrayContaining([labels.reveal, labels.disable, labels.delete, labels.viewKeyAudit, labels.generate]))
  expect(menuItems).not.toContain(labels.audit)
  expect(updateIntegrationKey).not.toHaveBeenCalled()
})

const activeKey: IntegrationKey = { ...key, id: 'active-id', name: 'Enabled key', status: 'active', expires_at: null }
const disabledKey: IntegrationKey = { ...activeKey, id: 'disabled-id', name: 'Disabled key', status: 'disabled' }
const secondActiveKey: IntegrationKey = { ...activeKey, id: 'second-active-id', name: 'Second enabled key' }
const labels = en.agentIntegration

async function openBatchMenu(wrapper: ReturnType<typeof mountKeys>) {
  const toolbar = wrapper.get('.integration-batch-actions')
  const trigger = toolbar.get('.integration-batch-menu')
  if (trigger.attributes('aria-expanded') !== 'true') {
    await trigger.trigger('click')
    await vi.waitFor(() => expect(trigger.attributes('aria-expanded')).toBe('true'))
  }
  const items = toolbar.getComponent(ElDropdown).findAllComponents(ElDropdownItem)
  return (label: string) => {
    const item = items.find(option => option.text() === label)
    if (!item) throw new Error(`No batch menu item: ${label}`)
    return {
      disabled: item.props('disabled'),
      click: () => {
        const menu = document.getElementById(trigger.attributes('aria-controls'))
        const element = [...(menu?.querySelectorAll('[role="menuitem"]') ?? [])].find(node => node.textContent?.trim() === label)
        if (!element) throw new Error(`No rendered batch menu item: ${label}`)
        return new DOMWrapper(element).trigger('click')
      },
    }
  }
}

it('selects all rows, skips ineligible keys and reports partial failures after confirmation', async () => {
  const thirdActiveKey = { ...activeKey, id: 'third-active-id', name: 'Third enabled key' }
  const wrapper = mountKeys([activeKey, secondActiveKey, thirdActiveKey, disabledKey, key])
  vi.mocked(updateIntegrationKey).mockResolvedValue(undefined).mockRejectedValueOnce(new Error('Request failed'))
  await flushPromises()
  const noSelection = await openBatchMenu(wrapper)
  for (const label of [labels.enable, labels.disable, labels.delete]) expect(noSelection(label).disabled).toBe(true)
  expect(noSelection(labels.batch.disableAll).disabled).toBe(false)

  await wrapper.get('thead input[type="checkbox"]').setValue(true)
  await vi.waitFor(() => expect(wrapper.get('.integration-selection-count').text()).toBe('5 selected'))
  const menu = await openBatchMenu(wrapper)
  for (const label of [labels.enable, labels.disable, labels.delete]) expect(menu(label).disabled).toBe(false)
  await menu(labels.disable).click()
  const confirmation = wrapper.getComponent(DangerConfirmDialog)
  expect(confirmation.props('items')?.map(item => item.key)).toEqual([activeKey.id, secondActiveKey.id, thirdActiveKey.id])
  expect(confirmation.props('warning')).toContain('2')
  expect(updateIntegrationKey).not.toHaveBeenCalled()

  confirmation.vm.$emit('confirm')
  await flushPromises()
  expect(vi.mocked(updateIntegrationKey).mock.calls).toEqual([
    [activeKey.id, 'disable'], [secondActiveKey.id, 'disable'], [thirdActiveKey.id, 'disable'],
  ])
  expect(wrapper.text()).toContain('2 succeeded, 1 failed, 2 skipped')
  expect(wrapper.get('.integration-selection-count').text()).toBe('0 selected')
})

it('previews every enabled key for Disable all even when only an ineligible row is selected', async () => {
  const wrapper = mountKeys([activeKey, disabledKey, secondActiveKey, key])
  await flushPromises()
  await wrapper.findAll('tbody input[type="checkbox"]')[1].setValue(true)
  const menu = await openBatchMenu(wrapper)
  expect(menu(labels.disable).disabled).toBe(true)
  await menu(labels.batch.disableAll).click()
  const confirmation = wrapper.getComponent(DangerConfirmDialog)
  expect(confirmation.props('level')).toBe('high')
  expect(confirmation.props('message')).toContain('your account in this organization')
  expect(confirmation.props('items')?.map(item => item.key)).toEqual([activeKey.id, secondActiveKey.id])
  confirmation.vm.$emit('update:modelValue', false)
  await wrapper.vm.$nextTick()
  expect(wrapper.findComponent(DangerConfirmDialog).exists()).toBe(false)
  expect(updateIntegrationKey).not.toHaveBeenCalled()
})

it('stops the batch queue when the organization changes', async () => {
  const wrapper = mountKeys([activeKey, secondActiveKey])
  let finishFirst = () => {}
  vi.mocked(updateIntegrationKey).mockImplementationOnce(() => new Promise<void>(resolve => { finishFirst = resolve }))
  await flushPromises()
  const menu = await openBatchMenu(wrapper)
  await menu(labels.batch.disableAll).click()
  wrapper.getComponent(DangerConfirmDialog).vm.$emit('confirm')
  expect(updateIntegrationKey).toHaveBeenCalledExactlyOnceWith(activeKey.id, 'disable')

  currentUser.value = { access_profile: { org_key: 'different-org' } } as NonNullable<typeof currentUser.value>
  finishFirst()
  await flushPromises()
  expect(updateIntegrationKey).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).not.toContain('Batch operation finished')
})

it.each([
  ['enable', labels.enable, disabledKey],
  ['delete', labels.delete, key],
] as const)('batches %s for the selected row only after confirmation', async (operation, label, target) => {
  const wrapper = mountKeys([target, activeKey])
  vi.mocked(updateIntegrationKey).mockResolvedValue(undefined)
  await flushPromises()
  await wrapper.findAll('tbody input[type="checkbox"]')[0].setValue(true)
  const menu = await openBatchMenu(wrapper)
  await menu(label).click()
  const confirmation = wrapper.getComponent(DangerConfirmDialog)
  expect(confirmation.props('items')?.map(item => item.key)).toEqual([target.id])
  expect(updateIntegrationKey).not.toHaveBeenCalled()
  confirmation.vm.$emit('confirm')
  await flushPromises()
  expect(updateIntegrationKey).toHaveBeenCalledExactlyOnceWith(target.id, operation)
})


it('shows the account-wide key limit and leaves existing keys manageable when the quota is full', async () => {
  const wrapper = mountKeys([activeKey], { used: 101, limit: 100 })
  await flushPromises()
  const usage = wrapper.get('.integration-key-quota')
  expect(usage.text()).toBe('My API keys: 101 created (limit: 100)')
  expect(usage.get('button').attributes('aria-label')).toBe(labels.quotaUsageHint)
  expect(wrapper.get('.integration-links > button').attributes('disabled')).toBeDefined()
  expect(wrapper.get('[role="alert"]').text()).toContain(labels.quotaReached)
  expect(wrapper.get('.integration-key-more').attributes('disabled')).toBeUndefined()
})

it('opens the audit drawer for the key whose name was clicked', async () => {
  const second = { ...key, id: 'another-key', name: 'Another key' }
  const wrapper = mountKeys([key, second])
  await flushPromises()
  expect(wrapper.findComponent(IntegrationKeyAuditDrawer).exists()).toBe(false)
  await wrapper.findAll('button.integration-key-audit-link')[1].trigger('click')
  const drawer = wrapper.getComponent(IntegrationKeyAuditDrawer)
  expect(drawer.props('apiKey')).toEqual(second)
  expect(wrapper.findAll('tbody tr.integration-key-audit-active')).toHaveLength(1)
  expect(wrapper.get('tr.integration-key-audit-active button.integration-key-audit-link').text()).toBe(second.name)
  expect(wrapper.get('tr.integration-key-audit-active button.integration-key-audit-link').attributes('aria-expanded')).toBe('true')
  drawer.vm.$emit('close')
  await wrapper.vm.$nextTick()
  expect(wrapper.find('tr.integration-key-audit-active').exists()).toBe(false)
  expect(wrapper.findComponent(IntegrationKeyAuditDrawer).exists()).toBe(false)
})


async function rowMenuItem(wrapper: ReturnType<typeof mountKeys>, rowIndex: number, label: string) {
  const trigger = wrapper.findAll('.integration-key-more')[rowIndex]
  await trigger.trigger('click')
  await vi.waitFor(() => expect(trigger.attributes('aria-expanded')).toBe('true'))
  const menu = document.getElementById(trigger.attributes('aria-controls'))
  const item = [...(menu?.querySelectorAll('[role="menuitem"]') ?? [])].find(node => node.textContent?.trim() === label)
  if (!item) throw new Error(`Missing row action: ${label}`)
  return new DOMWrapper(item)
}

it('opens the same key audit drawer from the row menu even for a disabled key', async () => {
  const wrapper = mountKeys([activeKey, disabledKey])
  await flushPromises()
  await (await rowMenuItem(wrapper, 1, labels.viewKeyAudit)).trigger('click')
  expect(wrapper.getComponent(IntegrationKeyAuditDrawer).props('apiKey')).toEqual(disabledKey)
  expect(wrapper.get('.integration-key-audit-active .integration-key-audit-link').text()).toBe(disabledKey.name)
})

it('navigates to the installation page and hands off the clicked key once without a URL trigger', async () => {
  const component = { template: '<div />' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: integrationKeysPath, component },
      { path: agentIntegrationPath, component },
    ],
  })
  await router.push(integrationKeysPath)
  const wrapper = mountKeys([activeKey, secondActiveKey], undefined, router)
  await flushPromises()
  await (await rowMenuItem(wrapper, 1, labels.generate)).trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.path).toBe(agentIntegrationPath)
  expect(router.currentRoute.value.query).toEqual({ key_id: secondActiveKey.id })
  expect(takeInstallPrompt(secondActiveKey.id)).toEqual({ keyId: secondActiveKey.id, organization: undefined })
  expect(takeInstallPrompt(secondActiveKey.id)).toBeUndefined()
})
