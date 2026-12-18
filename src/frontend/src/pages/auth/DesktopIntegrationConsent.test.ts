// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../locales/en'
import DesktopIntegrationConsent from './DesktopIntegrationConsent.vue'
import { isDesktopCallback, preserveDesktopLoginReturn, takeDesktopLoginReturn } from '../../lib/desktopOAuth'

const mock = vi.hoisted(() => ({ api: vi.fn(), route: { query: { id: '99eb4e08-3185-45c2-94b3-11cd3a28aba4' } } }))
vi.mock('../../lib/api', () => ({ api: mock.api }))
vi.mock('vue-router', () => ({ useRoute: () => mock.route }))

const personal = { key: 'personal', name: 'Personal' }
const company = { key: 'company', name: 'Company' }
const envelope = (data: unknown) => ({ code: 0, message: 'success', data })
const consent = async (organizations?: typeof company[]) => {
  mock.api.mockResolvedValueOnce(envelope({ application: 'HyperFileLens for ChatGPT', scopes: ['hfl.integration.read'], organizations }))
  const wrapper = mount(DesktopIntegrationConsent, { global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => { mock.api.mockReset(); sessionStorage.clear() })
afterEach(() => { vi.unstubAllGlobals() })

describe('desktop OAuth organization consent', () => {
  it('requires a choice when more than one organization is available', async () => {
    const wrapper = await consent([personal, company])
    expect(wrapper.get('select').element.value).toBe('')
    expect(wrapper.findAll('button')[1]!.element.disabled).toBe(true)
    await wrapper.get('select').setValue('company')
    expect(wrapper.findAll('button')[1]!.element.disabled).toBe(false)
    mock.api.mockResolvedValueOnce(envelope({ callback: 'https://not-loopback.invalid' }))
    await wrapper.findAll('button')[1]!.trigger('click')
    await flushPromises()
    expect(JSON.parse(mock.api.mock.calls[1]![1].body)).toEqual({ allow: true, organization: 'company' })
    expect(wrapper.find('[role=alert]').exists()).toBe(true)
  })

  it('displays a single organization but still requires consent', async () => {
    const wrapper = await consent([company])
    expect(wrapper.find('select').exists()).toBe(false)
    expect(wrapper.text()).toContain('Organization: Company')
    expect(mock.api).toHaveBeenCalledTimes(1)
  })

  it('does not authorize if no organization is available', async () => {
    const wrapper = await consent([])
    expect(wrapper.findAll('button')[1]!.element.disabled).toBe(true)
    expect(wrapper.text()).toContain('no organization available')
    expect(mock.api).toHaveBeenCalledTimes(1)
  })

  it('navigates to the validated loopback callback returned inside the API envelope', async () => {
    const wrapper = await consent([company])
    const callback = `http://127.0.0.1:51000/callback?state=${'S'.repeat(43)}&code=hfl_oauth_code_${'a'.repeat(64)}`
    const replace = vi.fn()
    vi.stubGlobal('location', { replace })
    mock.api.mockResolvedValueOnce(envelope({ callback }))
    await wrapper.findAll('button')[1]!.trigger('click')
    await flushPromises()
    expect(replace).toHaveBeenCalledExactlyOnceWith(callback)
    expect(wrapper.find('[role=alert]').exists()).toBe(false)
  })

  it('shows an error rather than staying on the loading screen for an invalid response', async () => {
    const wrapper = await consent()
    expect(wrapper.get('[role=alert]').text()).toContain('Unable to complete authorization')
    expect(wrapper.find('[role=status]').exists()).toBe(false)
    expect(wrapper.findAll('button')).toHaveLength(0)
  })

  it('validates callback IP, path, state and parameters', () => {
    const params = `?state=${'S'.repeat(43)}&code=hfl_oauth_code_${'a'.repeat(64)}`
    expect(isDesktopCallback('http://127.0.0.1:51000/callback' + params)).toBe(true)
    expect(isDesktopCallback('http://localhost:51000/callback' + params)).toBe(false)
    expect(isDesktopCallback('http://127.0.0.1:51000/callback' + params + '&other=1')).toBe(false)
  })

  it('resumes only a same-tab desktop consent ID after Google login', () => {
    preserveDesktopLoginReturn('https://not-hfl.invalid')
    expect(takeDesktopLoginReturn()).toBe(null)
    const redirect = `/auth/hfl-integration?id=${mock.route.query.id}`
    preserveDesktopLoginReturn(redirect)
    expect(takeDesktopLoginReturn()).toBe(redirect)
    expect(takeDesktopLoginReturn()).toBe(null)
  })
})
