// @vitest-environment jsdom

import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { describe, expect, it } from 'vitest'
import { en } from '../locales/en'
import BackupSourceUnregisterDialogBody from './BackupSourceUnregisterDialogBody.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  messages: { en },
})
const ElCheckboxStub = defineComponent({
  props: { modelValue: Boolean, disabled: Boolean },
  emits: ['update:modelValue'],
  template: `
    <input
      data-test="force-checkbox"
      type="checkbox"
      :checked="modelValue"
      :disabled="disabled"
      @change="$emit('update:modelValue', !modelValue)"
    >
  `,
})

const ElAlertStub = defineComponent({
  props: { title: String },
  template: '<section data-test="preflight-alert">{{ title }}<slot name="title" /><slot /></section>',
})

const ElButtonStub = defineComponent({
  props: { disabled: Boolean },
  emits: ['click'],
  template: '<button data-test="retry" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
})

function mountBody(props: Record<string, unknown> = {}) {
  return mount(BackupSourceUnregisterDialogBody, {
    props: {
      sourceIds: ['agent:25'],
      preflight: null,
      ...props,
    },
    global: {
      plugins: [i18n],
      directives: { tableOverflowTitle: {} },
      stubs: {
        ElAlert: ElAlertStub,
        ElButton: ElButtonStub,
        ElCheckbox: ElCheckboxStub,
        ElTable: defineComponent({ template: '<div />' }),
        ElTableColumn: defineComponent({ template: '<div />' }),
        ElTag: defineComponent({ template: '<span><slot /></span>' }),
        AgentPlatformBrandIcon: defineComponent({ template: '<span />' }),
        ExactKeywordConfirmInput: defineComponent({ template: '<input data-test="confirmation">' }),
      },
    },
  })
}

describe('BackupSourceUnregisterDialogBody', () => {
  it('hides Force Deregister by default without changing its availability rules', async () => {
    const wrapper = mountBody({ preflightLoading: true })
    expect(wrapper.get('.danger-advanced-options__content').attributes('style')).toContain('display: none')
    await wrapper.get('.danger-advanced-options__toggle').trigger('click')
    expect(wrapper.get('.danger-advanced-options__content').attributes('style') || '').not.toContain('display: none')
    expect(wrapper.find('.hfl-flow-action-dialog__force-panel').exists()).toBe(true)
    expect(wrapper.find('.hfl-flow-action-dialog__force-label').text()).toBe('Force Deregister')
    expect(wrapper.get('[data-test="force-checkbox"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('only disables mode changes while the delete request is submitting', () => {
    const wrapper = mountBody({ loading: true })
    expect(wrapper.get('[data-test="force-checkbox"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('shows the previous failure summary when retrying deregistration', async () => {
    const wrapper = mountBody({
      previousFailureTitle: 'Previous deregistration failures (2)',
      previousFailureSummary: 'Deregistration failed for 2 sources.',
      previousFailureClickable: true,
    })
    expect(wrapper.text()).toContain('Previous deregistration failures (2)')
    expect(wrapper.text()).toContain('Deregistration failed for 2 sources.')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('view-previous-failure')).toBeTruthy()
    wrapper.unmount()
  })

  it('falls back to the default previous-failure title when none is provided', () => {
    const wrapper = mountBody({
      previousFailureSummary: 'Agent uninstall callback failed',
    })
    expect(wrapper.text()).toContain('Previous deregistration failure')
    expect(wrapper.text()).toContain('Agent uninstall callback failed')
    wrapper.unmount()
  })

  it('shows a retry action when prerequisite verification fails', async () => {
    const wrapper = mountBody({ preflightError: true })
    expect(wrapper.find('[data-test="preflight-alert"]').exists()).toBe(true)
    await wrapper.get('[data-test="retry"]').trigger('click')
    expect(wrapper.emitted('retry-preflight')).toHaveLength(1)
    wrapper.unmount()
  })

  it.each([
    ['Reported Host', 'Listed Host', '"Reported Host" is reachable'],
    ['agent:25', 'Listed Host', '"Listed Host" is reachable'],
    ['agent:25', 'agent:25', en.protection.backupsPage.deleteAgentUninstallUnverified],
  ])('uses a real host name instead of an internal ID for an unverified uninstall', (reportedName, listedName, expected) => {
    const wrapper = mountBody({
      sources: [{ id: 'agent:25', name: listedName }],
      preflight: {
        blocking: [{
          code: 'agent_capabilities_not_ready',
          detail: 'Raw capability reason',
          source_id: 'agent:25',
          source_name: reportedName,
        }],
        risks: [],
        strict_may_fail: true,
        delete_disabled: true,
      },
    })
    const reason = wrapper.get('.hfl-flow-action-dialog__risks li').text()
    expect(reason).toContain(expected)
    expect(reason).not.toContain('agent:25')
    wrapper.unmount()
  })

  it('never shows an internal node task kind for an active workload blocker', () => {
    const wrapper = mountBody({
      sources: [{ id: 'agent:25', name: 'Source Host' }],
      preflight: {
        blocking: [{
          code: 'node_workload_active',
          detail: 'repository.policy.apply',
          source_id: 'agent:25',
          source_name: 'Source Host',
          reference_task_type: 'repository.policy.apply',
          transient: true,
        }],
        risks: [],
        strict_may_fail: true,
        delete_disabled: true,
      },
    })
    expect(wrapper.text()).toContain('Source Host is synchronizing backup configuration.')
    expect(wrapper.text()).not.toContain('repository.policy.apply')
    wrapper.unmount()
  })

  it('hides transient blockers while the dialog is rechecking them', () => {
    const wrapper = mountBody({
      backgroundCheck: 'checking',
      preflight: {
        blocking: [{
          code: 'node_workload_active',
          detail: 'Source Host is synchronizing backup configuration.',
          source_id: 'agent:25',
          source_name: 'Source Host',
          reference_task_type: 'repository.policy.apply',
          transient: true,
        }],
        risks: [],
        strict_may_fail: true,
        delete_disabled: true,
      },
    })
    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteBackgroundCheckPending)
    expect(wrapper.text()).not.toContain('Deregistration Is Blocked')
    expect(wrapper.text()).not.toContain('Source Host is synchronizing backup configuration.')
    wrapper.unmount()
  })

  it('keeps timed-out transient blockers out of the blocked list', () => {
    const wrapper = mountBody({
      backgroundCheck: 'timed-out',
      preflight: {
        blocking: [{
          code: 'node_workload_active',
          detail: 'Source Host is synchronizing backup configuration.',
          source_id: 'agent:25',
          source_name: 'Source Host',
          reference_task_type: 'repository.policy.apply',
          transient: true,
        }],
        risks: [],
        strict_may_fail: true,
        delete_disabled: true,
      },
    })
    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteBackgroundCheckTimedOut)
    expect(wrapper.text()).not.toContain('Deregistration Is Blocked')
    expect(wrapper.text()).not.toContain('Source Host is synchronizing backup configuration.')
    wrapper.unmount()
  })

  it('shows historical detail loading independently of preflight', () => {
    const wrapper = mountBody({ previousFailureLoading: true })
    expect(wrapper.text()).toContain('Loading previous deregistration details')
    expect(wrapper.find('.hfl-flow-action-dialog__force-panel').exists()).toBe(true)
    wrapper.unmount()
  })

  it('reloads history without retrying preflight or submitting deregistration', async () => {
    const wrapper = mountBody({ previousFailureError: true })
    expect(wrapper.text()).toContain('Unable to load failure details')
    await wrapper.get('[data-test="retry"]').trigger('click')
    expect(wrapper.emitted('reload-previous-failure')).toHaveLength(1)
    expect(wrapper.emitted('retry-preflight')).toBeUndefined()
    wrapper.unmount()
  })
})
