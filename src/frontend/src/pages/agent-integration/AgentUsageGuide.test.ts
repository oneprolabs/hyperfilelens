// @vitest-environment jsdom

import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { ElButton, ElTabPane, ElTabs } from 'element-plus'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { copyTextToClipboard } from '../../lib/clipboard'
import { en } from '../../locales/en'
import AgentUsageGuide from './AgentUsageGuide.vue'

vi.mock('../../lib/clipboard', () => ({ copyTextToClipboard: vi.fn() }))
enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.mocked(copyTextToClipboard).mockReset()
})

function mountGuide() {
  return mount(AgentUsageGuide, {
    global: {
      components: { ElButton, ElTabPane, ElTabs },
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
    },
  })
}

const copy = en.agentIntegration.usageGuide

it('shows only copyable examples and opens the selected topic', async () => {
  const wrapper = mountGuide()
  expect(wrapper.get('h2').text()).toBe(copy.title)
  expect(wrapper.find('ol').exists()).toBe(false)
  expect(wrapper.find('h3').exists()).toBe(false)
  const tabs = wrapper.findAll('[role="tab"]')
  expect(tabs.map(tab => tab.text())).toEqual(Object.values(copy.topics).map(topic => topic.title))
  expect(wrapper.get('[role="tab"][aria-selected="true"]').text()).toBe(copy.topics.setup.title)
  expect(wrapper.get('[role="tabpanel"]').text()).toContain(copy.prompts.install)

  await tabs[2].trigger('click')
  expect(wrapper.get('[role="tab"][aria-selected="true"]').text()).toBe(copy.topics.backups.title)
  expect(wrapper.get('#pane-backups').isVisible()).toBe(true)
  expect(wrapper.get('#pane-backups').text()).toContain(copy.prompts.successful)
  expect(wrapper.get('#pane-setup').isVisible()).toBe(false)
})

it('copies only the selected question and announces success', async () => {
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountGuide()
  const buttons = wrapper.get('[role="tabpanel"]').findAll('button')
  await buttons[1].trigger('click')
  await flushPromises()
  expect(copyTextToClipboard).toHaveBeenCalledExactlyOnceWith(copy.prompts.connect)
  expect(buttons[0].text()).toBe(copy.copy)
  expect(buttons[1].text()).toBe(en.agentIntegration.copied)
  expect(wrapper.get('[role="status"]').text()).toBe(copy.copied)
})

it('shows clipboard errors and clears feedback when switching topics', async () => {
  vi.mocked(copyTextToClipboard).mockRejectedValue(new Error('Clipboard unavailable'))
  const wrapper = mountGuide()
  await wrapper.get('[role="tabpanel"] button').trigger('click')
  await flushPromises()
  expect(wrapper.findAll('[role="alert"]').map(alert => alert.text())).toContain(en.agentIntegration.copyFailed)
  await wrapper.findAll('[role="tab"]')[3].trigger('click')
  expect(wrapper.text()).not.toContain(en.agentIntegration.copyFailed)
})


it('offers confirmed onboarding, non-overwriting restores and shared-rule edits as examples only', async () => {
  const wrapper = mountGuide()
  const topics = [
    ['onboarding', copy.prompts.newHost, 'confirmation'],
    ['restore', copy.prompts.restoreOnce, 'without overwriting'],
    ['rules', copy.prompts.editPolicy, 'affected configuration'],
  ] as const
  for (const [topic, prompt, boundary] of topics) {
    await wrapper.get(`#tab-${topic}`).trigger('click')
    const panel = wrapper.get(`#pane-${topic}`)
    expect(panel.text()).toContain(prompt)
    expect(panel.text()).toContain(boundary)
    expect(panel.findAll('button').every(button => button.text() === copy.copy)).toBe(true)
  }
  expect(copyTextToClipboard).not.toHaveBeenCalled()
})


it('separates an immediate configured-source backup from optional path analysis and edits', async () => {
  const wrapper = mountGuide()
  await wrapper.get('#tab-backups').trigger('click')
  const panel = wrapper.get('#pane-backups')
  expect(panel.text()).toContain(copy.prompts.runConfigured)
  expect(panel.text()).toContain(copy.prompts.configuredPaths)
  expect(panel.text()).toContain(copy.prompts.editPaths)
  expect(panel.findAll('button')).toHaveLength(5)
  expect(copyTextToClipboard).not.toHaveBeenCalled()
})
