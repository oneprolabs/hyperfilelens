// @vitest-environment jsdom

import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { ElButton, ElTabPane, ElTabs } from 'element-plus'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import es from '../../../../../language-packs/packs/es/frontend/messages.json'
import zhHans from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import { copyTextToClipboard } from '../../lib/clipboard'
import { en } from '../../locales/en'
import AgentUsageGuide from './AgentUsageGuide.vue'

vi.mock('../../lib/clipboard', () => ({ copyTextToClipboard: vi.fn() }))
enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.mocked(copyTextToClipboard).mockReset()
})
afterEach(() => {
  vi.useRealTimers()
})

function mountGuide(locale = 'en') {
  return mount(AgentUsageGuide, {
    global: {
      components: { ElButton, ElTabPane, ElTabs },
      plugins: [createI18n({ legacy: false, locale, messages: { en, es, 'zh-hans': zhHans } })],
    },
  })
}

const copy = en.agentIntegration.usageGuide

it('starts on installation and shows help, examples and all features in the usage tab', async () => {
  const wrapper = mountGuide()
  expect(wrapper.get('h2').text()).toBe(copy.title)
  expect(wrapper.findAll('[role="tab"]').map(tab => tab.text())).toEqual([
    copy.install.title, copy.use.title,
  ])
  expect(wrapper.get('#tab-install').attributes('aria-selected')).toBe('true')
  const installation = wrapper.get('#pane-install')
  expect(installation.findAll('h3').map(title => title.text())).toEqual([
    copy.install.howTo, copy.install.capabilitiesTitle,
  ])
  expect(installation.findAll('ol li').map(step => step.text())).toEqual(Object.values(copy.install.steps))
  expect(installation.findAll('ul li').map(capability => capability.text())).toEqual(Object.values(copy.install.capabilities))
  expect(installation.text()).toContain(copy.install.availability)

  await wrapper.get('#tab-use').trigger('click')
  expect(wrapper.get('#pane-install').isVisible()).toBe(false)
  const usage = wrapper.get('#pane-use')
  expect(usage.isVisible()).toBe(true)
  expect(usage.findAll('p').map(paragraph => paragraph.text())).toEqual([copy.use.description])
  const rows = usage.findAll('.agent-usage__prompt')
  expect(rows.map(row => {
    const prompt = row.get('.agent-usage__prompt-text')
    expect(row.get('button').attributes('aria-describedby')).toBe(prompt.attributes('id'))
    return [row.get('.agent-usage__prompt-title').text(), prompt.text()]
  })).toEqual(Object.entries(copy.prompts).map(([key, prompt]) => [
    copy.promptTitles[key as keyof typeof copy.promptTitles], prompt,
  ]))
  expect(copyTextToClipboard).not.toHaveBeenCalled()
})

it.each([
  ['zh-hans', zhHans.agentIntegration.usageGuide],
  ['es', es.agentIntegration.usageGuide],
] as const)('uses the localized headings and copies the localized guide request in %s', async (locale, guide) => {
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountGuide(locale)
  expect(wrapper.get('h2').text()).toBe(guide.title)
  expect(wrapper.findAll('[role="tab"]').map(tab => tab.text())).toEqual([
    guide.install.title, guide.use.title,
  ])
  expect(wrapper.get('#pane-install').findAll('h3').map(title => title.text())).toEqual([
    guide.install.howTo, guide.install.capabilitiesTitle,
  ])
  await wrapper.get('#tab-use').trigger('click')
  await wrapper.get('#pane-use button').trigger('click')
  expect(copyTextToClipboard).toHaveBeenCalledExactlyOnceWith(guide.prompts.help)
})

it.each([
  ['en', copy],
  ['zh-hans', zhHans.agentIntegration.usageGuide],
  ['es', es.agentIntegration.usageGuide],
] as const)('renders and copies the full feature-help request in %s', async (locale, guide) => {
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountGuide(locale)
  await wrapper.get('#tab-use').trigger('click')
  const row = wrapper.findAll('#pane-use .agent-usage__prompt').at(-1)!
  expect(row.get('.agent-usage__prompt-title').text()).toBe(guide.promptTitles.allFeatures)
  expect(row.get('.agent-usage__prompt-text').text()).toBe(guide.prompts.allFeatures)
  await row.get('button').trigger('click')
  expect(copyTextToClipboard).toHaveBeenCalledExactlyOnceWith(guide.prompts.allFeatures)
})

it('copies only the chosen prompt and announces success for that row', async () => {
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountGuide()
  await wrapper.get('#tab-use').trigger('click')
  const buttons = wrapper.get('#pane-use').findAll('button')
  await buttons[buttons.length - 1].trigger('click')
  await flushPromises()

  expect(copyTextToClipboard).toHaveBeenCalledExactlyOnceWith(copy.prompts.allFeatures)
  expect(buttons[0].text()).toBe(copy.copy)
  expect(buttons[buttons.length - 1].text()).toBe(en.agentIntegration.copied)
  expect(wrapper.get('[role="status"]').text()).toBe(copy.copied)

  await wrapper.get('#tab-install').trigger('click')
  expect(wrapper.get('[role="status"]').text()).toBe('')
  await wrapper.get('#tab-use').trigger('click')
  expect(buttons[buttons.length - 1].text()).toBe(copy.copy)
})

it('shows clipboard errors and clears them after another copy succeeds', async () => {
  vi.mocked(copyTextToClipboard)
    .mockRejectedValueOnce(new Error('Clipboard unavailable'))
    .mockResolvedValueOnce(undefined)
  const wrapper = mountGuide()
  await wrapper.get('#tab-use').trigger('click')
  const buttons = wrapper.get('#pane-use').findAll('button')

  await buttons[0].trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toBe(en.agentIntegration.copyFailed)
  expect(wrapper.get('[role="status"]').text()).toBe('')

  await buttons[1].trigger('click')
  await flushPromises()
  expect(copyTextToClipboard).toHaveBeenLastCalledWith(copy.prompts.recentBackups)
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(wrapper.get('[role="status"]').text()).toBe(copy.copied)
})

it('restores Copy two seconds after the latest successful copy', async () => {
  vi.useFakeTimers()
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountGuide()
  await wrapper.get('#tab-use').trigger('click')
  const [first, second] = wrapper.get('#pane-use').findAll('button')

  await first.trigger('click')
  await flushPromises()
  await vi.advanceTimersByTimeAsync(1_999)
  expect(first.text()).toBe(en.agentIntegration.copied)

  await second.trigger('click')
  await flushPromises()
  expect(first.text()).toBe(copy.copy)
  await vi.advanceTimersByTimeAsync(1_999)
  expect(second.text()).toBe(en.agentIntegration.copied)

  await vi.advanceTimersByTimeAsync(1)
  expect(second.text()).toBe(copy.copy)
  expect(wrapper.get('[role="status"]').text()).toBe('')
})
