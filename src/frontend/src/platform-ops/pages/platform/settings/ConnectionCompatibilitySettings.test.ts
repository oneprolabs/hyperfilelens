// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../../../locales/en'
import ConnectionCompatibilitySettings from './ConnectionCompatibilitySettings.vue'

const mocks = vi.hoisted(() => ({
  api: vi.fn(), success: vi.fn(), error: vi.fn(),
}))
vi.mock('element-plus', () => ({
  ElMessage: { success: mocks.success, error: mocks.error },
}))
vi.mock('../../../../lib/api', () => ({
  api: mocks.api,
}))

const Switch = defineComponent({
  inheritAttrs: false,
  props: ['modelValue', 'disabled'],
  emits: ['update:modelValue', 'change'],
  setup(props, { attrs, emit }) {
    return () => h('input', {
      ...attrs, type: 'checkbox', checked: props.modelValue, disabled: props.disabled,
      onChange: (event: Event) => {
        const value = (event.target as HTMLInputElement).checked
        emit('update:modelValue', value)
        emit('change', value)
      },
    })
  },
})
const wrappers: ReturnType<typeof mount>[] = []
function render(modelValue = false, disabled = false) {
  const wrapper = mount(ConnectionCompatibilitySettings, {
    props: { modelValue, disabled },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: {
        ElSwitch: Switch,
      },
    },
  })
  wrappers.push(wrapper)
  return wrapper
}
beforeEach(() => {
  vi.clearAllMocks()
})
afterEach(() => { wrappers.splice(0).forEach(wrapper => wrapper.unmount()) })

describe('External Access connection compatibility row', () => {
  it('renders a controlled draft without saving or displaying notifications', async () => {
    const wrapper = render()
    await flushPromises()
    const input = wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility')
    expect(input.element.checked).toBe(false)
    expect(wrapper.find('button').exists()).toBe(false)
    expect(wrapper.classes()).toContain('platform-settings__setting-row')
    expect(wrapper.find('.platform-settings__panel').exists()).toBe(false)
    expect(wrapper.find('h3').exists()).toBe(false)
    expect(wrapper.text()).toContain('Alibaba Cloud STS Proxy Compatibility')
    expect(wrapper.get('.platform-settings__hint').text()).toBe(
      'Enable if Alibaba Cloud STS requests do not respect NO_PROXY. Applies only to temporary credential requests, not object storage traffic.',
    )
    await input.setValue(true)
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toEqual([[true]])
    expect(mocks.api).not.toHaveBeenCalled()
    expect(mocks.success).not.toHaveBeenCalled()
    expect(mocks.error).not.toHaveBeenCalled()
    expect(wrapper.get('input').attributes('disabled')).toBeUndefined()
  })

  it('displays an enabled draft and emits disabling without saving', async () => {
    const wrapper = render(true)
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('input').element.checked).toBe(true)
    await wrapper.get('input').setValue(false)
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
    expect(mocks.api).not.toHaveBeenCalled()
  })

  it('reflects parent draft changes, including restoring defaults', async () => {
    const wrapper = render()
    await wrapper.setProps({ modelValue: true })
    expect(wrapper.get<HTMLInputElement>('input').element.checked).toBe(true)
    await wrapper.setProps({ modelValue: false })
    expect(wrapper.get<HTMLInputElement>('input').element.checked).toBe(false)
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    expect(mocks.api).not.toHaveBeenCalled()
    expect(mocks.success).not.toHaveBeenCalled()
    expect(mocks.error).not.toHaveBeenCalled()
  })

  it('respects the parent read-only or saving state', async () => {
    const wrapper = render(false, true)
    expect(wrapper.get('input').attributes('disabled')).toBeDefined()
    await wrapper.setProps({ disabled: false })
    expect(wrapper.get('input').attributes('disabled')).toBeUndefined()
  })
})
