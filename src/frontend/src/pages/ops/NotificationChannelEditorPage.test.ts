// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../locales/en'
import NotificationChannelEditorPage from './NotificationChannelEditorPage.vue'

const mocks = vi.hoisted(() => ({
  getChannel: vi.fn(), updateChannel: vi.fn(), testChannelConfig: vi.fn(), push: vi.fn(),
  access: { organization_mode: null as string | null },
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { id: '7' }, path: '/ops/channels/7/edit' }),
  useRouter: () => ({ push: mocks.push }),
}))
vi.mock('../../composables/useAuth', async () => {
  const { ref } = await import('vue')
  return { currentUser: ref({ access_profile: mocks.access }), getEffectiveOrgKey: () => '' }
})
vi.mock('../../composables/useTenantPermissions', () => ({
  useTenantPermissions: () => ({ has: () => true }),
}))
vi.mock('../../composables/useResourceCapabilities', () => ({
  useResourceCapabilities: () => ({ permitted: () => true }),
}))
vi.mock('../../lib/api', () => ({ apiErrorMessageI18n: () => 'Request failed' }))
vi.mock('../../lib/notificationApi', () => ({
  getChannel: mocks.getChannel,
  updateChannel: mocks.updateChannel,
  testChannelConfig: mocks.testChannelConfig,
  createChannel: vi.fn(),
}))
vi.mock('../../platform-ops/lib/platformOpsApi', () => ({
  createPlatformNotificationChannel: vi.fn(),
  fetchPlatformNotificationChannel: vi.fn(),
  testPlatformNotificationChannelConfig: vi.fn(),
  updatePlatformNotificationChannel: vi.fn(),
}))

const wrappers: ReturnType<typeof mount>[] = []
async function render() {
  const wrapper = mount(NotificationChannelEditorPage, {
    global: { plugins: [ElementPlus, createI18n({ legacy: false, locale: 'en', messages: { en } })] },
  })
  wrappers.push(wrapper)
  await flushPromises()
  return wrapper
}
function button(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find(item => item.text() === text)!
}

describe('Webhook channel editor', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    mocks.access.organization_mode = null
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
    mocks.getChannel.mockResolvedValue({
      id: 7, name: 'Feishu test', type: 'webhook', enabled: true,
      config: { url: 'https://open.feishu.cn/open-apis/bot/v2/hook/test', secret: '********' },
    })
    mocks.updateChannel.mockResolvedValue({ id: 7 })
    mocks.testChannelConfig.mockResolvedValue({ status: 'success' })
  })
  afterEach(() => {
    wrappers.splice(0).forEach(wrapper => wrapper.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('masks the saved key, cancels edits, and saves without replacing the existing key', async () => {
    const wrapper = await render()
    expect(wrapper.get('input[type="password"]').attributes('disabled')).toBeDefined()
    await button(wrapper, en.ops.notification.rewriteSecret).trigger('click')
    await wrapper.get('input[type="password"]').setValue('replacement-secret')
    expect(wrapper.get('.add-form-preview-body').text()).not.toContain('replacement-secret')
    await button(wrapper, en.common.cancel).trigger('click')
    await button(wrapper, en.common.save).trigger('click')
    await flushPromises()
    expect(mocks.updateChannel).toHaveBeenCalledWith(7, expect.objectContaining({
      config: expect.not.objectContaining({ secret: expect.anything() }),
    }))
    expect(mocks.updateChannel.mock.calls[0][1].config).not.toHaveProperty('clear_secret')
  })

  it('tests a replacement without saving and prevents duplicate sends while pending', async () => {
    let finish!: (result: { status: string }) => void
    mocks.testChannelConfig.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const wrapper = await render()
    await button(wrapper, en.ops.notification.rewriteSecret).trigger('click')
    await wrapper.get('input[type="password"]').setValue('replacement-secret')
    const test = button(wrapper, en.ops.notification.testWebhookDraft)
    await test.trigger('click')
    await flushPromises()
    expect(test.attributes('disabled')).toBeDefined()
    await test.trigger('click')
    expect(mocks.testChannelConfig).toHaveBeenCalledTimes(1)
    expect(mocks.testChannelConfig).toHaveBeenCalledWith(expect.objectContaining({
      channel_id: 7, config: expect.objectContaining({ secret: 'replacement-secret' }),
    }))
    expect(mocks.updateChannel).not.toHaveBeenCalled()
    finish({ status: 'success' })
    await flushPromises()
    expect(test.attributes('disabled')).toBeUndefined()
  })

  it('requires confirmation to clear a saved key, for both testing and saving', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await render()
    await button(wrapper, en.ops.notification.rewriteSecret).trigger('click')
    await button(wrapper, en.ops.notification.testWebhookDraft).trigger('click')
    await flushPromises()
    expect(confirm).toHaveBeenCalled()
    expect(mocks.testChannelConfig).not.toHaveBeenCalled()
    confirm.mockResolvedValue('confirm')
    await button(wrapper, en.ops.notification.testWebhookDraft).trigger('click')
    await flushPromises()
    expect(mocks.testChannelConfig).toHaveBeenCalledWith(expect.objectContaining({
      config: expect.objectContaining({ clear_secret: true }),
    }))
    await button(wrapper, en.common.save).trigger('click')
    await flushPromises()
    expect(mocks.updateChannel).toHaveBeenCalledWith(7, expect.objectContaining({
      config: expect.objectContaining({ clear_secret: true }),
    }))
    expect(confirm).toHaveBeenCalledTimes(3)
  })

  const publicDestinationRejection = 'Self-service channels require public network destinations.'
  it('blocks incompatible personal drafts without dropping settings, then sends only after explicit fixes', async () => {
    vi.stubGlobal('__HFL_EXTENSIONS_FRONTEND__', true)
    vi.stubGlobal('__HFL_APP_CONFIG__', { personalWebhookEnabled: true })
    mocks.access.organization_mode = 'personal'
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    mocks.getChannel.mockResolvedValue({
      id: 7, name: 'test-webhook', type: 'webhook', enabled: true,
      config: { url: 'http://192.168.9.156:5000/webhook?test_id=example', method: 'PUT', headers: { 'X-Test-ID': 'example' }, secret: '********' },
    })
    const wrapper = await render()
    const headers = wrapper.get<HTMLTextAreaElement>('[data-notification-channel-field="webhook.headers"] textarea')
    const url = wrapper.get('[data-notification-channel-field="webhook.url"] input')
    expect(headers.element.disabled).toBe(true)
    expect(headers.element.value).toContain('X-Test-ID')
    expect(wrapper.get('[data-notification-channel-field="webhook.method"] input').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-notification-channel-field="webhook.secret"] input').attributes('disabled')).toBeDefined()

    await url.setValue('https://example.com/webhook')
    expect(headers.element.disabled).toBe(false)
    expect(headers.element.value).toContain('X-Test-ID')
    expect(button(wrapper, en.ops.notification.rewriteSecret)).toBeDefined()
    await url.setValue('http://192.168.9.156:5000/webhook?test_id=example')
    await button(wrapper, en.ops.notification.testWebhookDraft).trigger('click')
    await button(wrapper, en.common.save).trigger('click')
    expect(mocks.testChannelConfig).not.toHaveBeenCalled()
    expect(mocks.updateChannel).not.toHaveBeenCalled()

    await button(wrapper, en.ops.notification.personalWebhookUsePost).trigger('click')
    await button(wrapper, en.ops.notification.personalWebhookClearSecret).trigger('click')
    await button(wrapper, en.ops.notification.testWebhookDraft).trigger('click')
    expect(mocks.testChannelConfig).not.toHaveBeenCalled()
    expect(confirm).not.toHaveBeenCalled()
    await button(wrapper, en.ops.notification.personalWebhookClearHeaders).trigger('click')
    await button(wrapper, en.ops.notification.testWebhookDraft).trigger('click')
    await flushPromises()
    const config = expect.objectContaining({
      url: 'http://192.168.9.156:5000/webhook?test_id=example', method: 'POST', headers: {}, clear_secret: true,
    })
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(mocks.testChannelConfig).toHaveBeenCalledWith(expect.objectContaining({ config }))
    expect(mocks.updateChannel).not.toHaveBeenCalled()
    await button(wrapper, en.common.save).trigger('click')
    await flushPromises()
    expect(mocks.updateChannel).toHaveBeenCalledWith(7, expect.objectContaining({ config }))
  })

  it.each(['save', 'test'] as const)('shows a private destination rejection beside the URL on %s', async (action) => {
    const originalScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
    const scrollIntoView = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scrollIntoView })
    try {
      mocks.updateChannel.mockRejectedValueOnce({ fields: { config: [publicDestinationRejection] } })
      mocks.testChannelConfig.mockRejectedValueOnce({
        detail: { code: 400, data: { status: 'failed', error: publicDestinationRejection } },
      })
      const wrapper = await render()
      const url = wrapper.get('[data-notification-channel-field="webhook.url"] input')
      await url.setValue('http://192.168.1.20/webhook')
      await button(wrapper, action === 'save' ? en.common.save : en.ops.notification.testWebhookDraft).trigger('click')
      await flushPromises()
      expect(wrapper.get('#webhook-url-error').text()).toBe(en.ops.notification.webhookPublicDestinationRequired)
      expect(url.attributes('aria-invalid')).toBe('true')
      expect(scrollIntoView).toHaveBeenCalled()
      expect(mocks.push).not.toHaveBeenCalled()
      await url.setValue('https://example.com/webhook')
      expect(wrapper.find('#webhook-url-error').exists()).toBe(false)
    } finally {
      if (originalScroll) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', originalScroll)
      else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
    }
  })
})
