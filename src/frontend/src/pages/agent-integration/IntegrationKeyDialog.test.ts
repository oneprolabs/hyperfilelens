// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://hfl.example.test/"}

import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { ElAlert, ElButton, ElDatePicker, ElInput, ElOption, ElSelect } from 'element-plus'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createIntegrationKey, INTEGRATION_KEY_LIMIT_REACHED } from '../../lib/agentIntegrationApi'
import { en } from '../../locales/en'
import IntegrationKeyDialog from './IntegrationKeyDialog.vue'

vi.mock('../../composables/useAuth', () => ({ currentUser: ref(null) }))
vi.mock('../../lib/agentIntegrationApi', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../lib/agentIntegrationApi')>(),
  createIntegrationKey: vi.fn(),
}))
enableAutoUnmount(afterEach)
afterEach(() => { vi.unstubAllGlobals(); vi.resetAllMocks() })

beforeEach(() => { vi.stubGlobal('isSecureContext', true) })

function mountDialog() {
  return mount(IntegrationKeyDialog, {
    props: { modelValue: true },
    global: {
      components: { ElAlert, ElButton, ElDatePicker, ElInput, ElOption, ElSelect },
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { ElDialog: { template: '<div><slot /><slot name="footer" /></div>' } },
    },
  })
}

it('reports a raced quota rejection and lets the parent refresh its displayed usage', async () => {
  vi.mocked(createIntegrationKey).mockRejectedValue({
    status: 409, code: INTEGRATION_KEY_LIMIT_REACHED, meta: { used: 100, limit: 100 },
  })
  const wrapper = mountDialog()
  await wrapper.get('input.el-input__inner').setValue('Test key')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain(en.agentIntegration.quotaReached)
  expect(wrapper.emitted('quotaReached')).toEqual([[{ used: 100, limit: 100 }]])
  expect(wrapper.emitted('created')).toBeUndefined()
})


it.each([
  [12, '1 year'],
  [36, '3 years'],
])('offers %s months as %s and sends the selected lifetime', async (months, label) => {
  vi.mocked(createIntegrationKey).mockResolvedValue({
    id: 'year-key', name: 'Yearly key', organization: 'test-org', scope: 'backup_tasks.read',
    status: 'active', created_at: '2028-02-29T12:00:00Z', expires_at: '2031-02-28T12:00:00Z',
  })
  const wrapper = mountDialog()
  const select = wrapper.getComponent(ElSelect)
  expect(select.props('modelValue')).toBe(1)
  await select.get('.el-select__wrapper').trigger('click')
  const options = select.findAllComponents(ElOption)
  expect(options.map(option => option.props('value'))).toEqual([1, 3, 6, 12, 36, 0, 'custom'])
  const choice = options.find(option => option.props('value') === months)
  expect(choice?.props('label')).toBe(label)
  await choice?.trigger('click')
  expect(select.props('modelValue')).toBe(months)

  await wrapper.get('input.el-input__inner').setValue('Yearly key')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(createIntegrationKey).toHaveBeenCalledExactlyOnceWith('Yearly key', months)
})


it('shows a date and time picker only for Custom and requires a future deadline', async () => {
  const wrapper = mountDialog()
  await wrapper.get('input.el-input__inner').setValue('Custom key')
  expect(wrapper.findComponent(ElDatePicker).exists()).toBe(false)
  const select = wrapper.getComponent(ElSelect)
  await select.get('.el-select__wrapper').trigger('click')
  const custom = select.findAllComponents(ElOption).find(option => option.props('value') === 'custom')
  expect(custom?.props('label')).toBe(en.agentIntegration.customLifetime)
  await custom?.trigger('click')
  const picker = wrapper.getComponent(ElDatePicker)
  expect(picker.props('type')).toBe('datetime')
  expect(picker.props('popperClass')).toBe('integration-key-expiry-popper')
  const submit = wrapper.get('button[type="submit"]')
  expect(submit.attributes('disabled')).toBeDefined()

  picker.vm.$emit('update:modelValue', new Date(Date.now() - 60_000))
  await wrapper.vm.$nextTick()
  expect(wrapper.text()).toContain(en.agentIntegration.customExpiryInvalid)
  await wrapper.get('form').trigger('submit')
  expect(createIntegrationKey).not.toHaveBeenCalled()

  const deadline = new Date(Date.now() + 60_000)
  vi.mocked(createIntegrationKey).mockRejectedValue({ status: 400, fields: { expires_at: ['Past deadline'] } })
  picker.vm.$emit('update:modelValue', deadline)
  await wrapper.vm.$nextTick()
  expect(submit.attributes('disabled')).toBeUndefined()
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(createIntegrationKey).toHaveBeenCalledExactlyOnceWith('Custom key', { expiresAt: deadline.toISOString() })
  expect(wrapper.get('[role="alert"]').text()).toContain(en.agentIntegration.customExpiryInvalid)
})
