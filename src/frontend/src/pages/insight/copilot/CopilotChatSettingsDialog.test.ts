// @vitest-environment jsdom

import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { describe, expect, it, vi } from 'vitest'
import { en } from '../../../locales/en'
import type { LensChatDataFreshness, LensSessionLink } from '../../../lib/lensApi'
import CopilotChatSettingsDialog from './CopilotChatSettingsDialog.vue'

const mocks = vi.hoisted(() => ({
  fetch: vi.fn(),
  patchExecution: vi.fn(),
  saveAutoUpdate: vi.fn(),
}))

vi.mock('../../../lib/lensApi', () => ({
  fetchCopilotChatDataFreshness: mocks.fetch,
  patchCopilotSessionExecution: mocks.patchExecution,
  setCopilotChatAutoUpdate: mocks.saveAutoUpdate,
}))

const status: LensChatDataFreshness = {
  status: 'idle',
  phase: '',
  error: '',
  applied_snapshot_id: 10,
  applied_snapshot_at: null,
  target_snapshot_id: null,
  target_snapshot_at: null,
  auto_update_enabled: false,
  newer_snapshot_available: false,
  shared_chat_count: 2,
}

const session = {
  id: 7,
  knowledge_source: 11,
  analysis_type: 'knowledge_qa',
} as LensSessionLink

function mountDialog() {
  return mount(CopilotChatSettingsDialog, {
    props: { modelValue: true, session },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      directives: { loading: {} },
      stubs: {
        ElDialog: defineComponent({
          props: ['modelValue', 'title'],
          template: '<div><h1>{{ title }}</h1><slot /><footer><slot name="footer" /></footer></div>',
        }),
        ElButton: defineComponent({
          props: { disabled: Boolean, loading: Boolean },
          template: '<button :disabled="disabled"><slot /></button>',
        }),
        ElSwitch: defineComponent({
          props: { modelValue: Boolean, disabled: Boolean },
          emits: ['update:modelValue'],
          template: '<input type="checkbox" :checked="modelValue" :disabled="disabled" @change="$emit(\'update:modelValue\', $event.target.checked)">',
        }),
      },
    },
  })
}

describe('CopilotChatSettingsDialog', () => {
  it('keeps execution and data update settings in one dialog and saves changed sections', async () => {
    mocks.fetch.mockResolvedValue(status)
    mocks.patchExecution.mockResolvedValue({ ...session, analysis_type: 'code_analysis' })
    mocks.saveAutoUpdate.mockResolvedValue({ ...status, auto_update_enabled: true })
    const wrapper = mountDialog()
    await flushPromises()

    expect(wrapper.text()).toContain('Analysis Type')
    expect(wrapper.text()).toContain('Automatically Update Chat Data')
    expect(wrapper.text()).not.toContain('Data Update Settings')

    await wrapper.get('input[value="code_analysis"]').setValue()
    await wrapper.get('#chat-auto-update-setting').setValue(true)
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()

    expect(mocks.patchExecution).toHaveBeenCalledWith(7, { analysis_type: 'code_analysis' })
    expect(mocks.saveAutoUpdate).toHaveBeenCalledWith(7, true)
    expect(wrapper.emitted('execution-saved')).toHaveLength(1)
    expect(wrapper.emitted('data-settings-saved')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
    wrapper.unmount()
  })
})
