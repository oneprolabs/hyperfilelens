// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { Ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales/en'
import type { BackupSourceDeleteResult } from './sourceApi'

const { lookup } = vi.hoisted(() => ({ lookup: vi.fn() }))
vi.mock('./sourceApi', () => ({ lookupSourceUnregisterReceipt: lookup }))
vi.mock('../composables/useAuth', async () => {
  const { ref } = await import('vue')
  const currentUser = ref({ id: 7, org: 'tenant-a' })
  return { currentUser, getEffectiveOrgKey: () => currentUser.value.org }
})

const pending: BackupSourceDeleteResult = {
  ok: true,
  accepted: true,
  result: 'pending',
  deleted: [],
  warnings: [],
  tasks: [{ source_id: 'agent:25', task_id: 12, task_uuid: 'the-original-task', status: 'running' }],
}

describe('deregistration submission receipts', () => {
  beforeEach(() => {
    vi.resetModules()
    sessionStorage.clear()
    lookup.mockReset()
  })
  afterEach(() => vi.useRealTimers())

  it('recovers the original task after a lost response and a reload, without submitting again', async () => {
    const original = await import('./sourceUnregisterReceipts')
    const submit = vi.fn().mockRejectedValue(new TypeError('connection lost'))
    await expect(original.submitWithUnregisterReceipt(['agent:25'], submit)).resolves.toBeNull()
    const expectedKey = submit.mock.calls[0][0]

    vi.resetModules()
    const restored = await import('./sourceUnregisterReceipts')
    expect(restored.hasUnresolvedUnregister(['agent:25'])).toBe(true)
    expect(restored.hasUnresolvedUnregister(['agent:26'])).toBe(false)
    await expect(restored.submitWithUnregisterReceipt(['agent:25'], submit)).resolves.toBeNull()

    lookup.mockResolvedValue({ tasks: pending.tasks })
    const { default: Panel } = await import('../components/SourceUnregisterReceiptPanel.vue')
    const wrapper = mount(Panel, {
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
        stubs: { ElButton: true, RouterLink: true },
      },
    })
    await flushPromises()
    expect(lookup).toHaveBeenCalledExactlyOnceWith(expectedKey, ['agent:25'], expect.any(AbortSignal))
    expect(wrapper.findComponent({ name: 'RouterLink' }).props('to')).toEqual({
      path: '/ops/tasks', query: { taskUuid: 'the-original-task' },
    })
    expect(submit).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('does not infer an uncertain outcome from time spent waiting for the original POST', async () => {
    const receipts = await import('./sourceUnregisterReceipts')
    vi.useFakeTimers()
    let finish!: (result: BackupSourceDeleteResult) => void
    const submit = vi.fn(() => new Promise<BackupSourceDeleteResult>(resolve => { finish = resolve }))
    const result = receipts.submitWithUnregisterReceipt(['agent:25'], submit)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(receipts.uncertainUnregisterReceipts.value).toEqual([])
    expect(receipts.hasUnresolvedUnregister(['agent:25'])).toBe(true)
    finish(pending)
    await expect(result).resolves.toEqual(pending)
    expect(receipts.hasUnresolvedUnregister(['agent:25'])).toBe(false)
    expect(submit).toHaveBeenCalledOnce()
  })

  it('clears a definitive rejection and keeps unresolved receipts scoped to the initiating account and tenant', async () => {
    const receipts = await import('./sourceUnregisterReceipts')
    const { currentUser } = await import('../composables/useAuth') as unknown as { currentUser: Ref<{ id: number; org: string }> }
    await expect(receipts.submitWithUnregisterReceipt(['agent:25'], async () => {
      throw { status: 422, code: 'REQUEST.INVALID', message: 'Rejected' }
    })).rejects.toMatchObject({ status: 422 })
    expect(receipts.hasUnresolvedUnregister(['agent:25'])).toBe(false)
    await receipts.submitWithUnregisterReceipt(['agent:25'], async () => { throw new Error('Network lost') })
    expect(receipts.uncertainUnregisterReceipts.value).toHaveLength(1)
    currentUser.value = { id: 8, org: 'tenant-a' }
    expect(receipts.uncertainUnregisterReceipts.value).toHaveLength(0)
    currentUser.value = { id: 7, org: 'tenant-b' }
    expect(receipts.hasUnresolvedUnregister(['agent:25'])).toBe(false)
  })
})
