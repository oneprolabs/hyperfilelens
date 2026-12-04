// @vitest-environment jsdom

import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../../../locales/en'
import ExternalAccessSettings from './ExternalAccessSettings.vue'

const mocks = vi.hoisted(() => ({
  api: vi.fn(), profile: vi.fn(), clear: vi.fn(), error: vi.fn(), success: vi.fn(),
}))
vi.mock('../../../../lib/api', () => ({
  api: mocks.api,
  apiErrorMessage: (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback,
}))
vi.mock('element-plus', () => ({ ElMessage: { error: mocks.error, success: mocks.success } }))
vi.mock('../../../../composables/useDeployProfile', () => ({
  clearDeployProfileCache: mocks.clear, fetchDeployProfile: mocks.profile,
}))
vi.mock('../../../composables/useResolvedPlatformOpsSideNav', async () => {
  const { ref } = await import('vue')
  return { useResolvedPlatformOpsSideNav: () => ref([]) }
})

const Input = defineComponent({
  inheritAttrs: false,
  props: ['modelValue', 'disabled'],
  emits: ['update:modelValue', 'input'],
  setup(props, { attrs, emit }) {
    return () => h('input', {
      ...attrs, value: props.modelValue, disabled: props.disabled,
      onInput: (event: Event) => {
        const value = (event.target as HTMLInputElement).value
        emit('update:modelValue', value)
        emit('input', value)
      },
    })
  },
})
const Button = defineComponent({
  props: ['disabled', 'loading'],
  setup(props, { slots }) {
    return () => h('button', { disabled: props.disabled || props.loading }, slots.default?.())
  },
})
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
let state: Record<string, unknown>
const path = '/api/v1/platform-ops/platform/settings/external-access'

function render() {
  const wrapper = mount(ExternalAccessSettings, {
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      directives: { loading: {} },
      stubs: {
        ModulePage: { template: '<main><slot /></main>' },
        ElInput: Input, ElButton: Button, ElSwitch: Switch, ElAlert: true,
      },
    },
  })
  wrappers.push(wrapper)
  return wrapper
}

function body() {
  const call = mocks.api.mock.calls.find(([, init]) => init?.method === 'PATCH')
  return call ? JSON.parse(call[1].body) : undefined
}
function button(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((item) => item.text() === text)!
}

describe('External Access Product Website setting', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state = {
      external_access_url: '', effective_url: 'https://agents.example:11443',
      default_external_access_url: 'https://agents.example:11443',
      source: 'deployment', has_runtime_override: false,
      suggested_url: 'https://192.168.8.69:11443', editable: true,
      product_website_url: '', default_product_website_url: 'https://192.168.8.69:11442',
    }
    mocks.profile.mockResolvedValue(null)
    mocks.api.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url !== path) throw new Error(`Unexpected request: ${url}`)
      if (init?.method === 'PATCH') {
        const patch = JSON.parse(init.body as string)
        if ('external_access_url' in patch) {
          state.external_access_url = patch.external_access_url || ''
          state.effective_url = patch.external_access_url === null ? 'https://agents.example:11443' : patch.external_access_url
          state.has_runtime_override = patch.external_access_url !== null
          state.source = patch.external_access_url === null ? 'deployment' : 'runtime'
        }
        if ('product_website_url' in patch) state.product_website_url = patch.product_website_url
        if ('aliyun_sts_proxy_compatibility_enabled' in patch) {
          state.compatibility = { aliyun_sts_proxy_compatibility_enabled: patch.aliyun_sts_proxy_compatibility_enabled }
        }
      }
      return { ...state }
    })
  })
  afterEach(() => wrappers.splice(0).forEach((wrapper) => wrapper.unmount()))

  it('shows the effective default as the input value without making the form dirty', async () => {
    const wrapper = render()
    await flushPromises()
    expect(wrapper.findAll('.platform-settings__panel')).toHaveLength(1)
    expect(wrapper.findAll('input')).toHaveLength(2)
    const website = wrapper.get('#product-website-url')
    expect((website.element as HTMLInputElement).value).toBe('https://192.168.8.69:11442')
    expect(website.attributes('placeholder')).toBe('https://192.168.8.69:11442')
    expect(wrapper.text()).toContain('Product Website URL')
    expect(wrapper.text()).toContain('Defaults to https://192.168.8.69:11442.')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
    expect(body()).toBeUndefined()
    expect(wrapper.find('[data-testid="sts-compatibility"]').exists()).toBe(false)
  })

  it('keeps all three settings as drafts and saves them together once', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    const panel = wrapper.get('.platform-settings__panel')
    expect(panel.get('h3').text()).toBe('Access Configuration')
    const rows = panel.findAll('.platform-settings__rows > .platform-settings__setting-row')
    expect(rows).toHaveLength(3)
    expect(rows[2]!.attributes('data-testid')).toBe('sts-compatibility')
    expect(rows[2]!.text()).toContain('Alibaba Cloud STS Proxy Compatibility')
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await wrapper.get('#product-website-url').setValue('https://draft.example/')
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(true)
    await flushPromises()
    expect(body()).toBeUndefined()
    expect(mocks.success).not.toHaveBeenCalled()
    expect(state.compatibility).toEqual({ aliyun_sts_proxy_compatibility_enabled: false })
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({
      external_access_url: 'https://new-agents.example',
      product_website_url: 'https://draft.example/',
      aliyun_sts_proxy_compatibility_enabled: true,
    })
    expect(mocks.api.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1)
    expect(mocks.success).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ message: en.platformOps.settings.saveSuccess }),
    )
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it.each([false, true])('saves a switch-only change from %s and becomes clean when toggled back', async (initial) => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: initial }
    const wrapper = render()
    await flushPromises()
    const save = button(wrapper, en.platformOps.settings.saveChanges)
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(!initial)
    expect(save.attributes('disabled')).toBeUndefined()
    expect(body()).toBeUndefined()
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(initial)
    expect(save.attributes('disabled')).toBeDefined()
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(!initial)
    await save.trigger('click')
    await flushPromises()
    expect(body()).toEqual({ aliyun_sts_proxy_compatibility_enabled: !initial })
    expect(save.attributes('disabled')).toBeDefined()
    expect(mocks.success).toHaveBeenCalledOnce()
    expect(mocks.clear).not.toHaveBeenCalled()
    expect(mocks.profile).not.toHaveBeenCalled()
  })

  it('preserves a saved switch when saving only an address', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: true }
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue('https://public.example/')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ product_website_url: 'https://public.example/' })
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(true)
  })

  it('discards an unsaved switch draft when reopening the page', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(true)
    wrapper.unmount()
    const reopened = render()
    await flushPromises()
    expect(reopened.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(false)
    expect(body()).toBeUndefined()
    expect(mocks.success).not.toHaveBeenCalled()
  })

  it('locks all fields and actions during a pending save and prevents duplicate requests', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    let finish!: (response: unknown) => void
    mocks.api.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(true)
    const save = button(wrapper, en.platformOps.settings.saveChanges)
    await save.trigger('click')
    expect(wrapper.findAll('input').every(input => input.attributes('disabled') !== undefined)).toBe(true)
    expect(button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).attributes('disabled')).toBeDefined()
    await save.trigger('click')
    expect(mocks.api.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1)
    finish({ ...state, compatibility: { aliyun_sts_proxy_compatibility_enabled: true } })
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(true)
    expect(save.attributes('disabled')).toBeDefined()
    expect(mocks.success).toHaveBeenCalledOnce()
  })

  it('keeps all drafts on failure and retries them in one request', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    await wrapper.findAll('input')[0]!.setValue('https://draft-agents.example')
    await wrapper.get('#product-website-url').setValue('https://draft.example/')
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(true)
    mocks.api.mockRejectedValueOnce(new Error('Unable to save settings'))
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(wrapper.findAll('input')[0]!.element.value).toBe('https://draft-agents.example')
    expect(wrapper.get<HTMLInputElement>('#product-website-url').element.value).toBe('https://draft.example/')
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(true)
    expect(mocks.success).not.toHaveBeenCalled()
    expect(mocks.error).toHaveBeenCalledOnce()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(mocks.success).toHaveBeenCalledOnce()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it('disables the switch and hides save actions for a read-only payload', async () => {
    state.editable = false
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('#aliyun-sts-proxy-compatibility').attributes('disabled')).toBeDefined()
    expect(wrapper.findAll('button')).toHaveLength(0)
    expect(body()).toBeUndefined()
  })

  it('hides compatibility controls for community payloads with no supported controls', async () => {
    state.compatibility = {}
    const wrapper = render()
    await flushPromises()
    expect(wrapper.find('[data-testid="sts-compatibility"]').exists()).toBe(false)
    expect(wrapper.find('#product-website-url').exists()).toBe(true)
  })

  it('saves only Website when the external access field is unchanged', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue(' https://hyperfilelens.com/ ')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ product_website_url: 'https://hyperfilelens.com/' })
    expect(wrapper.findAll('input')[0]!.element.value).toBe('https://agents.example:11443')
    expect(button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).attributes('disabled')).toBeUndefined()
    expect(mocks.clear).toHaveBeenCalledOnce()
    expect(mocks.profile).toHaveBeenCalledWith(true)
  })

  it('preserves the Website override when saving only external access', async () => {
    state.product_website_url = 'https://hyperfilelens.com/'
    const wrapper = render()
    await flushPromises()
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: 'https://new-agents.example' })
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('https://hyperfilelens.com/')
  })

  it('saves both changed fields in one request', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await wrapper.get('#product-website-url').setValue('https://hyperfilelens.com/')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({
      external_access_url: 'https://new-agents.example',
      product_website_url: 'https://hyperfilelens.com/',
    })
    expect(mocks.api.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1)
  })

  it('clears only the Website override when its input is emptied', async () => {
    state.product_website_url = 'https://hyperfilelens.com/'
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue('')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ product_website_url: '' })
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('https://192.168.8.69:11442')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it('does not persist the displayed default when only external access changes', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: 'https://new-agents.example' })
    expect(state.product_website_url).toBe('')
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('https://192.168.8.69:11442')
  })

  it('allows clearing the displayed default and refills it after saving without pinning an override', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue('  ')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ product_website_url: '' })
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('https://192.168.8.69:11442')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it('becomes clean again when the Website draft is changed back to the displayed default', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue('https://draft.example/')
    await wrapper.get('#product-website-url').setValue(' https://192.168.8.69:11442 ')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
    expect(body()).toBeUndefined()
  })

  it('uses the backend-provided default port in both the input and description', async () => {
    state.default_product_website_url = 'https://public.example:12442'
    const wrapper = render()
    await flushPromises()
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('https://public.example:12442')
    expect(wrapper.text()).toContain('Defaults to https://public.example:12442.')
    expect(wrapper.text()).not.toContain('Defaults to https://192.168.8.69:11442.')
  })

  it('previews restored defaults for all settings and only persists on Save Changes', async () => {
    state.external_access_url = 'https://runtime-agents.example'
    state.effective_url = state.external_access_url
    state.has_runtime_override = true
    state.source = 'runtime'
    state.product_website_url = 'https://hyperfilelens.com/'
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: true }
    const wrapper = render()
    await flushPromises()
    const restore = button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults)
    await restore.trigger('click')
    await flushPromises()
    expect(body()).toBeUndefined()
    expect(mocks.success).not.toHaveBeenCalled()
    expect(state.external_access_url).toBe('https://runtime-agents.example')
    expect(state.compatibility).toEqual({ aliyun_sts_proxy_compatibility_enabled: true })
    expect(wrapper.findAll('input')[0]!.element.value).toBe('https://agents.example:11443')
    expect(wrapper.get<HTMLInputElement>('#product-website-url').element.value).toBe('https://192.168.8.69:11442')
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(false)
    expect(restore.attributes('disabled')).toBeDefined()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({
      external_access_url: null, product_website_url: '', aliyun_sts_proxy_compatibility_enabled: false,
    })
    expect(mocks.api.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1)
    expect(mocks.success).toHaveBeenCalledOnce()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
    expect(restore.attributes('disabled')).toBeDefined()
  })

  it('can discard unsaved drafts using Restore Defaults without creating overrides', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: false }
    const wrapper = render()
    await flushPromises()
    const restore = button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults)
    expect(restore.attributes('disabled')).toBeDefined()
    await wrapper.findAll('input')[0]!.setValue('https://draft-agents.example')
    await wrapper.get('#product-website-url').setValue('https://draft.example/')
    await wrapper.get('#aliyun-sts-proxy-compatibility').setValue(true)
    expect(restore.attributes('disabled')).toBeUndefined()
    await restore.trigger('click')
    await flushPromises()
    expect(body()).toBeUndefined()
    expect(wrapper.findAll('input')[0]!.element.value).toBe('https://agents.example:11443')
    expect(wrapper.get<HTMLInputElement>('#product-website-url').element.value).toBe('https://192.168.8.69:11442')
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(false)
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
    expect(restore.attributes('disabled')).toBeDefined()
  })

  it.each([
    { product_website_url: 'https://hyperfilelens.com/' },
    { product_website_url: 'https://192.168.8.69:11442' },
  ])('clears only the Website override after previewing defaults: %o', async (override) => {
    Object.assign(state, override)
    const wrapper = render()
    await flushPromises()
    await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
    expect(body()).toBeUndefined()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ product_website_url: '' })
    expect(state.product_website_url).toBe('')
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it('restores only a saved switch without pinning either displayed URL default', async () => {
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: true }
    const wrapper = render()
    await flushPromises()
    await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
    expect(body()).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ aliyun_sts_proxy_compatibility_enabled: false })
    expect(state.product_website_url).toBe('')
    expect(state.has_runtime_override).toBe(false)
  })

  it('allows editing restored defaults before saving and preserves untouched reset intent', async () => {
    state.external_access_url = 'https://runtime-agents.example'
    state.effective_url = state.external_access_url
    state.has_runtime_override = true
    state.source = 'runtime'
    state.product_website_url = 'https://hyperfilelens.com/'
    const wrapper = render()
    await flushPromises()
    await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: 'https://new-agents.example', product_website_url: '' })
  })

  it.each(['', 'https://agents.example:11443'])(
    'clears an explicit external override even when empty or equal to the default: %s',
    async (override) => {
      state.external_access_url = override
      state.effective_url = override
      state.has_runtime_override = true
      state.source = 'runtime'
      const wrapper = render()
      await flushPromises()
      await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
      expect(wrapper.findAll('input')[0]!.element.value).toBe('https://agents.example:11443')
      expect(body()).toBeUndefined()
      expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
      await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
      await flushPromises()
      expect(body()).toEqual({ external_access_url: null })
      expect(state.has_runtime_override).toBe(false)
    },
  )

  it('retains the restored draft and reset intent after a failed save for retry', async () => {
    state.external_access_url = 'https://runtime-agents.example'
    state.effective_url = state.external_access_url
    state.has_runtime_override = true
    state.source = 'runtime'
    state.compatibility = { aliyun_sts_proxy_compatibility_enabled: true }
    const wrapper = render()
    await flushPromises()
    await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
    mocks.api.mockRejectedValueOnce(new Error('Unable to save defaults'))
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: null, aliyun_sts_proxy_compatibility_enabled: false })
    expect(wrapper.findAll('input')[0]!.element.value).toBe('https://agents.example:11443')
    expect(wrapper.get<HTMLInputElement>('#aliyun-sts-proxy-compatibility').element.checked).toBe(false)
    expect(wrapper.get('[role="alert"]').text()).toBe('Unable to save defaults')
    expect(mocks.success).not.toHaveBeenCalled()
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    const patches = mocks.api.mock.calls.filter(([, init]) => init?.method === 'PATCH')
    expect(patches).toHaveLength(2)
    expect(patches[1]![1].body).toBe(patches[0]![1].body)
    expect(button(wrapper, en.platformOps.settings.saveChanges).attributes('disabled')).toBeDefined()
  })

  it('keeps drafts and shows a single error if saving fails', async () => {
    const wrapper = render()
    await flushPromises()
    await wrapper.get('#product-website-url').setValue('javascript:alert(1)')
    mocks.api.mockRejectedValueOnce(new Error('Invalid product website URL'))
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Invalid product website URL')
    expect((wrapper.get('#product-website-url').element as HTMLInputElement).value).toBe('javascript:alert(1)')
    expect(mocks.success).not.toHaveBeenCalled()
  })

  it('keeps old-backend access settings usable without rendering an unsupported Website field', async () => {
    delete state.product_website_url
    delete state.default_product_website_url
    const wrapper = render()
    await flushPromises()
    expect(wrapper.find('#product-website-url').exists()).toBe(false)
    await wrapper.findAll('input')[0]!.setValue('https://new-agents.example')
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: 'https://new-agents.example' })
  })

  it('restores external access with an older backend without sending an unsupported Website field', async () => {
    delete state.product_website_url
    delete state.default_product_website_url
    state.external_access_url = 'https://runtime-agents.example'
    state.effective_url = state.external_access_url
    state.has_runtime_override = true
    state.source = 'runtime'
    const wrapper = render()
    await flushPromises()
    await button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).trigger('click')
    expect(body()).toBeUndefined()
    await button(wrapper, en.platformOps.settings.saveChanges).trigger('click')
    await flushPromises()
    expect(body()).toEqual({ external_access_url: null })
    expect(button(wrapper, en.platformOps.settings.externalAccess.restoreDefaults).attributes('disabled')).toBeDefined()
  })
})
