import { describe, expect, it } from 'vitest'
import {
  buildNotificationChannelConfig,
  defaultNotificationChannelForm,
  isPersonalWebhookTarget,
  loadNotificationChannelConfig,
} from './useNotificationChannelForm'

describe('Personal Webhook destinations', () => {
  it.each([
    'http://10.0.0.1', 'https://172.16.0.1', 'http://172.31.255.255:8080',
    'http://192.168.9.156:5000/webhook?test_id=example', 'https://[FC00::1]', 'https://[fd12::34]:8443/hook',
  ])('recognizes %s as a private IP destination', (target) => {
    expect(isPersonalWebhookTarget(target)).toBe(true)
  })

  it.each([
    'http://172.15.0.1', 'http://172.32.0.1', 'http://127.0.0.1', 'http://[fe80::1]', 'https://example.com/webhook',
    'http://192.168.1', 'http://0xc0.0xa8.0x01.0x01', 'http://192.168.001.1',
    'http://user@10.1.2.3', 'http://10.1.2.3/#', 'http://10.1.2.3:0', 'http://10.1.2.3:65536',
  ])('leaves unsupported or non-private targets to the standard form: %s', (target) => {
    expect(isPersonalWebhookTarget(target)).toBe(false)
  })
})

describe('DingTalk Secret draft', () => {
  it('keeps an existing secret when the editor is unchanged or cancelled', () => {
    const form = defaultNotificationChannelForm()
    form.type = 'dingtalk'
    loadNotificationChannelConfig(form, 'dingtalk', {
      webhook_url: 'https://example.com/robot',
      secret: '********',
    })
    expect(form.dingtalk.secret_configured).toBe(true)
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('secret')
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')

    form.dingtalk.secret_editing = true
    form.dingtalk.secret = 'new-secret'
    form.dingtalk.secret_editing = false
    form.dingtalk.secret = ''
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
  })

  it('sends a replacement or explicit clear only when reset is active', () => {
    const form = defaultNotificationChannelForm()
    form.type = 'dingtalk'
    loadNotificationChannelConfig(form, 'dingtalk', { secret: '********' })
    form.dingtalk.secret_editing = true
    expect(buildNotificationChannelConfig(form)).toHaveProperty('clear_secret', true)
    form.dingtalk.secret = 'replacement'
    expect(buildNotificationChannelConfig(form)).toHaveProperty('secret', 'replacement')
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
  })
})

describe('Webhook Secret draft', () => {
  it('starts without signing and submits a new signing key', () => {
    const form = defaultNotificationChannelForm()
    form.type = 'webhook'
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('secret')
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
    form.webhook.secret = '  new-secret  '
    expect(buildNotificationChannelConfig(form)).toHaveProperty('secret', 'new-secret')
  })

  it('loads only configured state and preserves existing keys unless explicitly cleared', () => {
    const form = defaultNotificationChannelForm()
    form.type = 'webhook'
    loadNotificationChannelConfig(form, 'webhook', {
      url: 'https://open.feishu.cn/open-apis/bot/v2/hook/test',
      secret: '********',
    })
    expect(form.webhook.secret).toBe('')
    expect(form.webhook.secret_configured).toBe(true)
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('secret')
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
    form.webhook.secret_editing = true
    expect(buildNotificationChannelConfig(form)).toHaveProperty('clear_secret', true)
    form.webhook.secret = 'replacement'
    expect(buildNotificationChannelConfig(form)).toHaveProperty('secret', 'replacement')
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
    form.webhook.secret = ''
    form.webhook.secret_editing = false
    expect(buildNotificationChannelConfig(form)).not.toHaveProperty('clear_secret')
  })

  it('resets stale credential editing state when loading another channel', () => {
    const form = defaultNotificationChannelForm()
    form.webhook.secret = 'unsaved'
    form.webhook.secret_editing = true
    loadNotificationChannelConfig(form, 'webhook', { endpoint: 'https://example.com/hook' })
    expect(form.webhook.secret).toBe('')
    expect(form.webhook.secret_configured).toBe(false)
    expect(form.webhook.secret_editing).toBe(false)
    expect(form.webhook.url).toBe('https://example.com/hook')
  })
})
