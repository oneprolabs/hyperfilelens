// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { expect, it, vi } from 'vitest'
import zh from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import es from '../../../../../language-packs/packs/es/frontend/messages.json'
import { en } from '../../locales/en'
import DesktopIntegrationResult from './DesktopIntegrationResult.vue'

const route = vi.hoisted(() => ({ query: {} as { status?: string | string[] } }))
vi.mock('vue-router', () => ({ useRoute: () => route }))

function render(status: string | string[], locale: string) {
  route.query = { status }
  const i18n = createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { en, 'zh-hans': zh, es } })
  return mount(DesktopIntegrationResult, { global: { plugins: [i18n] } })
}

it.each(['en', 'es', 'zh-hans'] as const)('uses the HFL locale %s and states receipt rather than a connected status', locale => {
  const wrapper = render('received', locale)
  const messages = { en, 'zh-hans': zh, es }[locale].desktopOAuth
  expect(wrapper.get('h1').text()).toBe(messages.resultReceived)
  expect(wrapper.text()).toContain(messages.resultReturnToChat)
  expect(wrapper.text()).toContain(messages.resultCloseTab)
})

it('uses the English fallback if the language is not installed', () => {
  const wrapper = render('received', 'fr')
  expect(wrapper.get('h1').text()).toBe(en.desktopOAuth.resultReceived)
})

it('distinguishes cancelled and malformed status', () => {
  expect(render('cancelled', 'en').get('h1').text()).toBe(en.desktopOAuth.resultCancelled)
  expect(render(['received', 'cancelled'], 'en').get('h1').text()).toBe(en.desktopOAuth.resultUnknown)
})
