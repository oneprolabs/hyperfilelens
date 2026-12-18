// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { desktopGrantsEndpoint } from '../../lib/desktopOAuth'
import { en } from '../../locales/en'
import DesktopAuthorizations from './DesktopAuthorizations.vue'

const mock = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../../lib/api', () => ({ api: mock.api }))

async function render(data: unknown) {
  mock.api.mockResolvedValueOnce({ code: 0, message: 'success', data })
  const wrapper = mount(DesktopAuthorizations, { global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => { mock.api.mockReset() })

describe('desktop authorization management', () => {
  it('unwraps the list and removes a grant only after confirming revocation', async () => {
    const id = '99eb4e08-3185-45c2-94b3-11cd3a28aba4'
    const wrapper = await render({ grants: [{ id, application: 'HyperFileLens for ChatGPT', organization: 'Company', expires_at: '2026-12-31T12:00:00Z' }] })
    expect(wrapper.get('li').text()).toContain('Company')
    await wrapper.get('button').trigger('click')
    expect(mock.api).toHaveBeenCalledTimes(1)
    mock.api.mockResolvedValueOnce(null)
    await wrapper.findAll('button')[1]!.trigger('click')
    await flushPromises()
    expect(mock.api).toHaveBeenLastCalledWith(`${desktopGrantsEndpoint}${id}/`, { method: 'DELETE' })
    expect(wrapper.text()).toContain('No active desktop authorizations.')
  })

  it('renders the error state for malformed data without throwing during render', async () => {
    const wrapper = await render({})
    expect(wrapper.get('[role=alert]').text()).toContain('Unable to read or change authorization')
  })
})
