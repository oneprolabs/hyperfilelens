// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://hfl.example.test/"}

import { enableAutoUnmount, flushPromises, shallowMount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, expect, it, vi } from 'vitest'
import { revealIntegrationKey } from '../../lib/agentIntegrationApi'
import { copyTextToClipboard } from '../../lib/clipboard'
import { en } from '../../locales/en'
import IntegrationKeyRevealDialog from './IntegrationKeyRevealDialog.vue'

vi.mock('../../lib/agentIntegrationApi', () => ({ revealIntegrationKey: vi.fn() }))
vi.mock('../../lib/clipboard', () => ({ copyTextToClipboard: vi.fn() }))
enableAutoUnmount(afterEach)
afterEach(() => { vi.unstubAllGlobals(); vi.resetAllMocks() })

function mountDialog() {
  vi.stubGlobal('isSecureContext', true)
  return shallowMount(IntegrationKeyRevealDialog, {
    props: { keyId: 'public-id' },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: {
        ElDialog: { template: '<section><slot /><slot name="footer" /></section>' },
        ElButton: { template: '<button><slot /></button>' },
        ElAlert: true,
        ElInput: {
          props: ['modelValue', 'type'],
          template: `<input :type="type" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)">`,
        },
      },
    },
  })
}

const verificationFixture = 'password-verification-fixture'

it('never requests the original on open and only copies after an explicit action', async () => {
  const dummy = 'synthetic-fixture-for-ui'
  vi.mocked(revealIntegrationKey).mockResolvedValue(dummy)
  const wrapper = mountDialog()
  expect(revealIntegrationKey).not.toHaveBeenCalled()
  expect(wrapper.find('code').exists()).toBe(false)
  await wrapper.get('input[type="password"]').setValue(verificationFixture)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('code').text()).toBe(dummy)
  expect(revealIntegrationKey).toHaveBeenCalledWith('public-id', verificationFixture, expect.any(AbortSignal))
  expect(copyTextToClipboard).not.toHaveBeenCalled()
  await wrapper.get('button:last-of-type').trigger('click')
  expect(copyTextToClipboard).toHaveBeenCalledWith(dummy)
  await wrapper.setProps({ keyId: undefined })
  expect(wrapper.find('code').exists()).toBe(false)
})

it('discards an in-flight reveal if the dialog closes or the key changes', async () => {
  let finish!: (value: string) => void
  vi.mocked(revealIntegrationKey).mockReturnValue(new Promise((resolve) => { finish = resolve }))
  const wrapper = mountDialog()
  await wrapper.get('input[type="password"]').setValue(verificationFixture)
  await wrapper.get('form').trigger('submit')
  const signal = vi.mocked(revealIntegrationKey).mock.calls[0]?.[2]
  await wrapper.setProps({ keyId: 'other-public-id' })
  expect(signal?.aborted).toBe(true)
  finish('synthetic-fixture-for-ui')
  await flushPromises()
  expect(wrapper.find('code').exists()).toBe(false)
})


it('requires another password after a rejected verification', async () => {
  vi.mocked(revealIntegrationKey).mockRejectedValue({ status: 403, errorCode: 'INTEGRATION.REVEAL_PASSWORD_INVALID' })
  const wrapper = mountDialog()
  await wrapper.get('form').trigger('submit')
  expect(revealIntegrationKey).not.toHaveBeenCalled()
  await wrapper.get('input[type="password"]').setValue(verificationFixture)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('password is incorrect')
  expect(wrapper.get<HTMLInputElement>('input[type="password"]').element.value).toBe('')
  await wrapper.get('form').trigger('submit')
  expect(revealIntegrationKey).toHaveBeenCalledTimes(1)
})

it('keeps native password autofill enabled without revealing on input', async () => {
  const wrapper = mountDialog()
  const input = wrapper.get('input[type="password"]')
  expect(input.attributes('autocomplete')).toBe('current-password')
  expect(input.classes()).toContain('key-verification-password')
  await input.setValue(verificationFixture)
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})
