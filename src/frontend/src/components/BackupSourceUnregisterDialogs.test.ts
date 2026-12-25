// @vitest-environment jsdom

import { defineComponent, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales/en'
import BackupSourceDeleteDialog from './BackupSourceDeleteDialog.vue'
import BackupSourceStep3DeleteDialog from './BackupSourceStep3DeleteDialog.vue'
import type { BackupSourceDeletePreflight } from '../lib/sourceApi'
import type { TaskRow } from '../lib/taskApi'
import { dismissUnregisterReceipt, uncertainUnregisterReceipts } from '../lib/sourceUnregisterReceipts'

const { preflightDeleteBackupSources, bulkDeleteBackupSources, latestUnregisterFailure } = vi.hoisted(() => ({
  preflightDeleteBackupSources: vi.fn(),
  bulkDeleteBackupSources: vi.fn(),
  latestUnregisterFailure: vi.fn(),
}))

vi.mock('../lib/sourceFailureDiagnostics', () => ({ latestUnregisterFailure }))

vi.mock('../lib/sourceApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/sourceApi')>()
  return {
    ...actual,
    preflightDeleteBackupSources,
    bulkDeleteBackupSources,
  }
})

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  messages: { en },
})

const ElDialogStub = defineComponent({
  props: { modelValue: Boolean },
  emits: ['update:modelValue', 'close'],
  template: `
    <section v-if="modelValue" data-test="dialog">
      <slot />
      <slot name="footer" />
    </section>
  `,
})

const ElButtonStub = defineComponent({
  props: { disabled: Boolean, loading: Boolean, type: String },
  emits: ['click'],
  template: `
    <button
      :data-test="type === 'danger' ? 'confirm-delete' : 'dialog-button'"
      :disabled="disabled"
      :aria-busy="loading"
      @click="$emit('click')"
    >
      <slot />
    </button>
  `,
})

const BodyStub = defineComponent({
  name: 'BackupSourceUnregisterDialogBody',
  props: {
    expanded: Boolean,
    force: Boolean,
    confirmText: String,
    preflight: Object,
    preflightLoading: Boolean,
    preflightError: Boolean,
    sourceIds: Array,
    previousFailureSummary: String,
    previousFailureClickable: Boolean,
    previousFailureLoading: Boolean,
    previousFailureError: Boolean,
  },
  emits: ['update:expanded', 'update:force', 'update:confirmText', 'retry-preflight', 'confirm'],
  template: `
    <div data-test="body">
      <button data-test="expand" @click="$emit('update:expanded', !expanded)">expand</button>
      <span data-test="expanded">{{ expanded }}</span>
      <span data-test="force">{{ force }}</span>
      <span data-test="preflight-loading">{{ preflightLoading }}</span>
      <span data-test="preflight-error">{{ preflightError }}</span>
      <span data-test="preflight-disabled">{{ preflight?.delete_disabled }}</span>
      <span data-test="preflight-risk-count">{{ preflight?.risks?.length || 0 }}</span>
      <span data-test="dialog-source-count">{{ sourceIds?.length || 0 }}</span>
      <span data-test="history-summary">{{ previousFailureSummary }}</span>
      <span data-test="history-clickable">{{ previousFailureClickable }}</span>
      <span data-test="history-loading">{{ previousFailureLoading }}</span>
      <span data-test="history-error">{{ previousFailureError }}</span>
      <button data-test="select-force" @click="$emit('update:force', true)">force</button>
      <button data-test="select-strict" @click="$emit('update:force', false)">strict mode</button>
      <button data-test="strict-confirmation" @click="$emit('update:confirmText', 'DEREGISTER')">strict</button>
      <button data-test="force-confirmation" @click="$emit('update:confirmText', 'FORCE DEREGISTER')">force confirm</button>
      <button data-test="retry-preflight" @click="$emit('retry-preflight')">retry</button>
    </div>
  `,
})

type DialogComponent = typeof BackupSourceDeleteDialog | typeof BackupSourceStep3DeleteDialog

function mountDialog(component: DialogComponent, sourceIds = ['agent:25'], realBody = false) {
  return mount(component, {
    props: {
      modelValue: true,
      sourceIds,
    },
    global: {
      plugins: [i18n],
      directives: { 'table-overflow-title': () => {} },
      stubs: {
        ElDialog: ElDialogStub,
        ElButton: ElButtonStub,
        BackupSourceUnregisterDialogBody: realBody ? false : BodyStub,
        ElTable: true,
        ElTableColumn: true,
      },
    },
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

const successfulPreflight: BackupSourceDeletePreflight = {
  risks: [],
  blocking: [],
  strict_may_fail: false,
  delete_disabled: false,
}

const pendingAgentPreflight: BackupSourceDeletePreflight = {
  risks: [],
  blocking: [{ code: 'agent_capabilities_not_ready', detail: 'Raw capability reason' }],
  strict_may_fail: true,
  delete_disabled: true,
}

const unreachableAgentPreflight: BackupSourceDeletePreflight = {
  risks: [],
  blocking: [{
    code: 'agent_offline',
    detail: 'Agent "Source Host" is offline — remote uninstall is required in strict mode.',
    source_id: 'agent:25',
    source_name: 'Source Host',
  }],
  strict_may_fail: true,
  delete_disabled: true,
}
const unreachableAgentLabel = 'The Agent "Source Host" is temporarily unreachable. Please try deregistering again later.'
const runningTasksBlocker = { code: 'running_tasks', detail: 'Running tasks', source_name: 'Another source' }
const transientPolicyPreflight: BackupSourceDeletePreflight = {
  risks: [],
  blocking: [{
    code: 'node_workload_active',
    detail: 'Source Host is synchronizing backup configuration.',
    source_id: 'agent:25',
    source_name: 'Source Host',
    reference_task_type: 'repository.policy.apply',
    transient: true,
  }],
  strict_may_fail: true,
  delete_disabled: true,
}

const riskyPreflight: BackupSourceDeletePreflight = {
  risks: [{
    code: 'repository_unreachable',
    detail: 'Target repository is unreachable.',
    repository_name: 'NAS-Storage',
  }],
  blocking: [],
  strict_may_fail: true,
  delete_disabled: false,
}

describe.each([
  ['standard unregister dialog', BackupSourceDeleteDialog],
  ['step 3 unregister dialog', BackupSourceStep3DeleteDialog],
] as const)('%s', (_name, component) => {
  beforeEach(() => {
    preflightDeleteBackupSources.mockReset()
    bulkDeleteBackupSources.mockReset()
    latestUnregisterFailure.mockReset()
    latestUnregisterFailure.mockResolvedValue(null)
    sessionStorage.clear()
  })

  afterEach(() => vi.useRealTimers())

  it('rechecks an unreachable Agent once without clearing confirmation or submitting', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const retry = deferred<BackupSourceDeletePreflight>()
    preflightDeleteBackupSources.mockResolvedValueOnce(unreachableAgentPreflight).mockReturnValueOnce(retry.promise)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    const input = wrapper.get<HTMLInputElement>('input[placeholder="DEREGISTER"]')
    const submit = wrapper.get('[data-test="confirm-delete"]')

    await input.setValue('DEREGISTER')
    await vi.advanceTimersByTimeAsync(1_999)
    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    expect(submit.attributes('disabled')).toBeDefined()
    expect(submit.attributes('aria-busy')).toBe('true')
    expect(wrapper.text()).not.toContain(unreachableAgentLabel)
    expect(wrapper.text()).not.toContain('is offline')

    await vi.advanceTimersByTimeAsync(1)
    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(2, ['agent:25'], false, { signal: expect.any(AbortSignal) })
    expect(submit.attributes('disabled')).toBeDefined()
    expect(submit.attributes('aria-busy')).toBe('true')
    await input.trigger('keyup.enter')
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()

    retry.resolve(successfulPreflight)
    await flushPromises()
    expect(input.element.value).toBe('DEREGISTER')
    expect(submit.attributes('disabled')).toBeUndefined()
    expect(submit.attributes('aria-busy')).toBe('false')
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('shows a neutral blocker without a new check button if the Agent stays unreachable', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue(unreachableAgentPreflight)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await wrapper.get('input[placeholder="DEREGISTER"]').setValue('DEREGISTER')
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain(unreachableAgentLabel)
    expect(wrapper.text()).not.toContain('is offline')
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteAgentCheckAgain)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('aria-busy')).toBe('false')
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('stops showing loading and keeps submission disabled if the offline retry times out', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const retry = deferred<BackupSourceDeletePreflight>()
    preflightDeleteBackupSources.mockResolvedValueOnce(unreachableAgentPreflight).mockReturnValueOnce(retry.promise)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await wrapper.get('input[placeholder="DEREGISTER"]').setValue('DEREGISTER')
    await vi.advanceTimersByTimeAsync(2_000)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('aria-busy')).toBe('true')

    await vi.advanceTimersByTimeAsync(15_000)
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('aria-busy')).toBe('false')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(en.protection.backupsPage.deletePreflightFailedTitle)
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([
    [unreachableAgentPreflight.blocking.concat(runningTasksBlocker), 'Another source has running backup or restore tasks.'],
    [[{ code: 'proxy_offline', detail: 'Proxy offline', source_name: 'NAS' }], 'NAS'],
  ] as const)('does not retry an initial preflight with unrelated blockers', async (blocking, label) => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue({ ...unreachableAgentPreflight, blocking })
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain(label)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it.each([
    [[runningTasksBlocker], 'Another source has running backup or restore tasks.', true],
    [pendingAgentPreflight.blocking, en.protection.backupsPage.deleteAgentUninstallUnverified, false],
  ] as const)('shows the blocker from the offline retry without starting another retry sequence', async (blocking, label, showHint) => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources
      .mockResolvedValueOnce(unreachableAgentPreflight)
      .mockResolvedValueOnce({ ...unreachableAgentPreflight, blocking })
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain(label)
    expect(wrapper.text()).not.toContain(unreachableAgentLabel)
    expect(wrapper.text()).not.toContain('Raw capability reason')
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteAgentCheckAgain)
    expect(wrapper.text().includes(en.protection.backupsPage.deleteBlockingHint)).toBe(showHint)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('identifies each host when a bulk offline retry returns different Agent blockers', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const otherHost = { source_id: 'agent:26', source_name: 'Other Host' }
    preflightDeleteBackupSources
      .mockResolvedValueOnce({
        ...unreachableAgentPreflight,
        blocking: [...unreachableAgentPreflight.blocking, { ...otherHost, code: 'agent_offline', detail: 'Offline' }],
      })
      .mockResolvedValueOnce({
        ...unreachableAgentPreflight,
        blocking: [
          ...unreachableAgentPreflight.blocking,
          { ...otherHost, code: 'agent_capabilities_not_ready', detail: 'Raw capability reason' },
        ],
      })
    const wrapper = mountDialog(component, ['agent:25', 'agent:26'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(wrapper.findAll('.hfl-flow-action-dialog__risks li').map(row => row.text())).toEqual([
      unreachableAgentLabel,
      'The Agent "Other Host" is reachable, but the system could not confirm that it can be uninstalled remotely. Please try deregistering again later.',
    ])
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('cancels the scheduled offline retry when the dialog closes', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue(unreachableAgentPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()
    await wrapper.setProps({ modelValue: false })
    await vi.advanceTimersByTimeAsync(10_000)
    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('ignores an in-flight offline retry when switching to another source', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const retry = deferred<BackupSourceDeletePreflight>()
    preflightDeleteBackupSources
      .mockResolvedValueOnce(unreachableAgentPreflight)
      .mockReturnValueOnce(retry.promise)
      .mockResolvedValueOnce({ ...unreachableAgentPreflight, blocking: [runningTasksBlocker] })
    const wrapper = mountDialog(component)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2_000)
    const signal = preflightDeleteBackupSources.mock.calls[1]?.[2].signal

    await wrapper.setProps({ sourceIds: ['agent:26'] })
    await flushPromises()
    expect(signal?.aborted).toBe(true)
    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(3, ['agent:26'], false, { signal: expect.any(AbortSignal) })
    retry.resolve(successfulPreflight)
    await flushPromises()
    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('cancels the strict retry and does not retry a Force preflight', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue(unreachableAgentPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()
    const submit = wrapper.get('[data-test="confirm-delete"]')
    expect(submit.attributes('aria-busy')).toBe('true')
    await wrapper.get('[data-test="select-force"]').trigger('click')
    await flushPromises()
    expect(submit.attributes('aria-busy')).toBe('false')
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(2, ['agent:25'], true, { signal: expect.any(AbortSignal) })
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not restart the one-shot retry when toggling modes in the same dialog', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources
      .mockResolvedValueOnce(unreachableAgentPreflight)
      .mockResolvedValueOnce(unreachableAgentPreflight)
      .mockResolvedValueOnce(successfulPreflight)
      .mockResolvedValue(unreachableAgentPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2_000)
    await wrapper.get('[data-test="select-force"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-test="select-strict"]').trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(4)
    expect(wrapper.get('[data-test="preflight-disabled"]').text()).toBe('true')
    wrapper.unmount()
  })

  it('automatically rechecks Agent readiness without clearing confirmation or submitting', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources
      .mockResolvedValueOnce(pendingAgentPreflight)
      .mockResolvedValueOnce(successfulPreflight)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()

    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteAgentCheckPending)
    expect(wrapper.text()).not.toContain('Raw capability reason')
    const input = wrapper.get<HTMLInputElement>('input[placeholder="DEREGISTER"]')
    const submit = wrapper.get('[data-test="confirm-delete"]')
    await input.setValue('DEREGISTER')
    await input.trigger('keyup.enter')
    expect(submit.attributes('disabled')).toBeDefined()

    await vi.advanceTimersByTimeAsync(2_000)
    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(2, ['agent:25'], false, { signal: expect.any(AbortSignal) })
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteAgentCheckPending)
    expect(input.element.value).toBe('DEREGISTER')
    expect(submit.attributes('disabled')).toBeUndefined()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('stops automatic checks and lets the user check again without hiding other blockers', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const otherBlocker = { code: 'running_tasks', detail: 'Running tasks', source_name: 'Another source' }
    const otherBlockerLabel = 'Another source has running backup or restore tasks.'
    preflightDeleteBackupSources.mockResolvedValue({
      ...pendingAgentPreflight,
      blocking: [...pendingAgentPreflight.blocking, otherBlocker],
    })
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(5)
    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteAgentCheckTimedOut)
    expect(wrapper.text()).toContain(otherBlockerLabel)
    const checkAgain = wrapper.findAll('button').find(button =>
      button.text() === en.protection.backupsPage.deleteAgentCheckAgain,
    )
    expect(checkAgain).toBeDefined()
    preflightDeleteBackupSources.mockResolvedValueOnce({
      ...pendingAgentPreflight, blocking: [otherBlocker],
    })
    await checkAgain?.trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(6)
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteAgentCheckTimedOut)
    expect(wrapper.text()).toContain(otherBlockerLabel)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('rechecks a transient host operation without showing an internal task name', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources
      .mockResolvedValueOnce(transientPolicyPreflight)
      .mockResolvedValueOnce(successfulPreflight)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()

    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteBackgroundCheckPending)
    expect(wrapper.text()).not.toContain('Deregistration Is Blocked')
    expect(wrapper.text()).not.toContain('repository.policy.apply')
    const input = wrapper.get<HTMLInputElement>('input[placeholder="DEREGISTER"]')
    const submit = wrapper.get('[data-test="confirm-delete"]')
    await input.setValue('DEREGISTER')
    expect(submit.attributes('disabled')).toBeDefined()

    await vi.advanceTimersByTimeAsync(2_000)
    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(2, ['agent:25'], false, { signal: expect.any(AbortSignal) })
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteBackgroundCheckPending)
    expect(input.element.value).toBe('DEREGISTER')
    expect(submit.attributes('disabled')).toBeUndefined()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('times out a transient host operation and keeps a readable retry reason', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue(transientPolicyPreflight)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources.mock.calls.length).toBeGreaterThan(1)
    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteBackgroundCheckTimedOut)
    expect(wrapper.text()).not.toContain('Deregistration Is Blocked')
    expect(wrapper.text()).not.toContain('Source Host is synchronizing backup configuration.')
    expect(wrapper.text()).not.toContain('repository.policy.apply')
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteBlockingHint)
    const checkAgain = wrapper.findAll('button').find(button =>
      button.text() === en.protection.backupsPage.deleteAgentCheckAgain,
    )
    expect(checkAgain).toBeDefined()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    preflightDeleteBackupSources.mockResolvedValueOnce(successfulPreflight)
    await checkAgain?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteBackgroundCheckTimedOut)
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    await wrapper.get('input[placeholder="DEREGISTER"]').setValue('DEREGISTER')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('does not treat a mixed hard blocker as a transient wait', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue({
      ...transientPolicyPreflight,
      blocking: [...transientPolicyPreflight.blocking, runningTasksBlocker],
    })
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('Deregistration Is Blocked')
    expect(wrapper.text()).toContain('Source Host is synchronizing backup configuration.')
    expect(wrapper.text()).toContain('Another source has running backup or restore tasks.')
    expect(wrapper.text()).not.toContain(en.protection.backupsPage.deleteBackgroundCheckPending)
    expect(wrapper.text()).not.toContain('repository.policy.apply')
    wrapper.unmount()
  })

  it('times out a slow recheck without allowing submission', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const slowResponse = deferred<BackupSourceDeletePreflight>()
    preflightDeleteBackupSources
      .mockResolvedValueOnce(pendingAgentPreflight)
      .mockReturnValueOnce(slowResponse.promise)
    const wrapper = mountDialog(component, ['agent:25'], true)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10_000)

    const signal = preflightDeleteBackupSources.mock.calls[1]?.[2].signal
    expect(signal?.aborted).toBe(true)
    expect(wrapper.text()).toContain(en.protection.backupsPage.deleteAgentCheckTimedOut)
    slowResponse.resolve(successfulPreflight)
    await flushPromises()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('cancels a scheduled Agent readiness check when the dialog closes', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    preflightDeleteBackupSources.mockResolvedValue(pendingAgentPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()
    await wrapper.setProps({ modelValue: false })
    await vi.advanceTimersByTimeAsync(10_000)
    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('restores the previous failure banner from the backend without session storage', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    latestUnregisterFailure.mockResolvedValue({
      task_uuid: 'persisted-failure', task_type: 'source_unregister', status: 'failed',
      error_message: 'Remote uninstall failed',
    } as TaskRow)
    const wrapper = mountDialog(component)
    await flushPromises()
    expect(wrapper.get('[data-test="history-summary"]').text()).toContain('Deregistration failed')
    expect(wrapper.get('[data-test="history-clickable"]').text()).toBe('true')
    expect(sessionStorage.getItem('hfl-backup-wizard-source-pending')).toBeNull()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    await wrapper.setProps({ modelValue: false })
    await wrapper.setProps({ modelValue: true })
    await flushPromises()
    expect(latestUnregisterFailure).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="history-clickable"]').text()).toBe('true')
    wrapper.unmount()
  })

  it('removes a stale cached banner when the backend has no current failed task', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    const wrapper = mountDialog(component)
    await wrapper.setProps({
      previousFailureDetails: { title: 'Old failure', summary: 'Old failure', taskUuid: 'old-task' },
    })
    await flushPromises()
    expect(wrapper.get('[data-test="history-summary"]').text()).toBe('')
    expect(wrapper.get('[data-test="history-clickable"]').text()).toBe('false')
    wrapper.unmount()
  })

  it('resets expansion and force on reopen without treating disclosure as a mode change', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()
    expect(wrapper.get('[data-test="expanded"]').text()).toBe('false')
    await wrapper.get('[data-test="expand"]').trigger('click')
    expect(wrapper.get('[data-test="expanded"]').text()).toBe('true')
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(1)
    await wrapper.get('[data-test="select-force"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-test="expand"]').trigger('click')
    expect(wrapper.get('[data-test="force"]').text()).toBe('true')
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    await wrapper.setProps({ modelValue: false })
    await flushPromises()
    await wrapper.setProps({ modelValue: true })
    await flushPromises()
    expect(wrapper.get('[data-test="expanded"]').text()).toBe('false')
    expect(wrapper.get('[data-test="force"]').text()).toBe('false')
    wrapper.unmount()
  })

  it('runs preflight immediately when dynamically mounted open', async () => {
    const request = deferred<typeof successfulPreflight>()
    preflightDeleteBackupSources.mockReturnValueOnce(request.promise)
    const wrapper = mountDialog(component)
    await nextTick()

    expect(preflightDeleteBackupSources).toHaveBeenCalledOnce()
    expect(preflightDeleteBackupSources).toHaveBeenCalledWith(['agent:25'], false, { signal: expect.any(AbortSignal) })
    expect(wrapper.get('[data-test="preflight-loading"]').text()).toBe('true')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()

    request.resolve(successfulPreflight)
    await flushPromises()
    expect(wrapper.get('[data-test="preflight-loading"]').text()).toBe('false')
    wrapper.unmount()
  })

  it('keeps submit fail-closed when preflight fails and supports retry', async () => {
    preflightDeleteBackupSources
      .mockRejectedValueOnce(new Error('network unavailable'))
      .mockResolvedValueOnce(successfulPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()

    expect(wrapper.get('[data-test="preflight-error"]').text()).toBe('true')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()

    await wrapper.get('[data-test="retry-preflight"]').trigger('click')
    await flushPromises()
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="preflight-error"]').text()).toBe('false')
    wrapper.unmount()
  })

  it('ignores a stale preflight response after the selected source changes', async () => {
    const firstRequest = deferred<typeof successfulPreflight>()
    const secondRequest = deferred<typeof successfulPreflight>()
    preflightDeleteBackupSources
      .mockReturnValueOnce(firstRequest.promise)
      .mockReturnValueOnce(secondRequest.promise)
    const wrapper = mountDialog(component, ['agent:25'])
    await nextTick()

    await wrapper.setProps({ sourceIds: ['nas:31'] })
    await nextTick()
    secondRequest.resolve(successfulPreflight)
    await flushPromises()
    expect(wrapper.get('[data-test="preflight-disabled"]').text()).toBe('false')

    firstRequest.resolve({
      risks: [],
      blocking: [{ code: 'running_tasks', detail: 'Stale blocker.' }],
      strict_may_fail: false,
      delete_disabled: true,
    })
    await flushPromises()
    expect(wrapper.get('[data-test="preflight-disabled"]').text()).toBe('false')
    expect(preflightDeleteBackupSources).toHaveBeenNthCalledWith(2, ['nas:31'], false, { signal: expect.any(AbortSignal) })
    wrapper.unmount()
  })

  it('lets the user select Force independently and submits the force contract', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    bulkDeleteBackupSources.mockResolvedValue({
      result: 'pending',
      warnings: [],
      pending_removals: [],
      deleted: [],
      ok: true,
      accepted: true,
    })
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="select-force"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-test="force-confirmation"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    await flushPromises()
    expect(bulkDeleteBackupSources).toHaveBeenCalledWith(
      ['agent:25'],
      true,
      'FORCE DEREGISTER',
      expect.stringMatching(/^source-unregister:/),
    )
    wrapper.unmount()
  })

  it('keeps the existing warning visible while Force preflight refreshes', async () => {
    const forcePreflightRequest = deferred<typeof riskyPreflight>()
    preflightDeleteBackupSources
      .mockResolvedValueOnce(riskyPreflight)
      .mockReturnValueOnce(forcePreflightRequest.promise)
    const wrapper = mountDialog(component)
    await flushPromises()

    expect(wrapper.get('[data-test="preflight-risk-count"]').text()).toBe('1')
    await wrapper.get('[data-test="select-force"]').trigger('click')
    await nextTick()

    expect(wrapper.get('[data-test="preflight-loading"]').text()).toBe('true')
    expect(wrapper.get('[data-test="preflight-risk-count"]').text()).toBe('1')

    forcePreflightRequest.resolve(riskyPreflight)
    await flushPromises()
    expect(wrapper.get('[data-test="preflight-risk-count"]').text()).toBe('1')
    wrapper.unmount()
  })

  it('keeps the submitted selection visible while the request is pending', async () => {
    const request = deferred<Record<string, unknown>>()
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    bulkDeleteBackupSources.mockReturnValue(request.promise)
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    await wrapper.setProps({ sourceIds: [] })
    await nextTick()

    expect(wrapper.get('[data-test="dialog-source-count"]').text()).toBe('1')
    expect(wrapper.emitted('started')).toBeUndefined()
    request.resolve({
      result: 'pending',
      warnings: [],
      pending_removals: [],
      deleted: [],
      ok: true,
      accepted: true,
    })
    await flushPromises()
    wrapper.unmount()
  })

  it('recovers after a lost response without reporting a cleanup failure or posting again', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    bulkDeleteBackupSources.mockRejectedValue(new TypeError('Connection lost'))
    const wrapper = mountDialog(component, ['agent:325'])
    await flushPromises()
    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toContainEqual([false])
    expect(wrapper.emitted('deleted')).toBeUndefined()
    expect(uncertainUnregisterReceipts.value.some(row => row.ids.includes('agent:325'))).toBe(true)
    expect(bulkDeleteBackupSources).toHaveBeenCalledOnce()
    wrapper.unmount()
    for (const row of uncertainUnregisterReceipts.value) dismissUnregisterReceipt(row.key)
  })

  it('emits an active-backup conflict and refreshes preflight', async () => {
    preflightDeleteBackupSources
      .mockResolvedValueOnce(successfulPreflight)
      .mockResolvedValueOnce({
        risks: [],
        blocking: [{ code: 'running_tasks', detail: 'Backup is running.' }],
        strict_may_fail: true,
        delete_disabled: true,
      })
    bulkDeleteBackupSources.mockRejectedValue({
      status: 409,
      message: 'Backup already running',
      errorCode: 'BACKUP.ALREADY_RUNNING',
      meta: { task_uuid: 'backup-task-uuid' },
    })
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    await flushPromises()

    expect(wrapper.emitted('conflict')).toEqual([[{ sourceIds: ['agent:25'] }]])
    expect(preflightDeleteBackupSources).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-test="preflight-disabled"]').text()).toBe('true')
    wrapper.unmount()
  })

  it('clears the Strict confirmation when switching to Force', async () => {
    preflightDeleteBackupSources.mockResolvedValue(successfulPreflight)
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('[data-test="select-force"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not let Force bypass a blocking preflight', async () => {
    preflightDeleteBackupSources.mockResolvedValue({
      risks: [],
      blocking: [{ code: 'source_not_found', detail: 'Source does not exist.' }],
      strict_may_fail: false,
      delete_disabled: true,
    })
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="select-force"]').trigger('click')
    await wrapper.get('[data-test="force-confirmation"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('blocks active operations until the user retries after they finish', async () => {
    preflightDeleteBackupSources.mockResolvedValue({
      risks: [],
      blocking: [{ code: 'running_tasks', detail: 'Backup is running.' }],
      strict_may_fail: false,
      delete_disabled: true,
    })
    const wrapper = mountDialog(component)
    await flushPromises()

    await wrapper.get('[data-test="strict-confirmation"]').trigger('click')
    await wrapper.get('[data-test="confirm-delete"]').trigger('click')
    expect(wrapper.get('[data-test="confirm-delete"]').attributes('disabled')).toBeDefined()
    expect(bulkDeleteBackupSources).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
