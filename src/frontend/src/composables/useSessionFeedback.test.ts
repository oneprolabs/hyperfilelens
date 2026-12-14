import { effectScope, nextTick, ref } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { closeErrorDetails, errorDetailsState, openErrorDetails, replaceErrorDetails } from '../lib/errors/details'
import { closeAllToasts, pushToast, toastState } from '../lib/toast/store'
import { useSessionFeedback } from './useSessionFeedback'

const services = vi.hoisted(() => ({ messageBox: vi.fn(), message: vi.fn() }))
vi.mock('element-plus', () => ({ ElMessageBox: { close: services.messageBox }, ElMessage: { closeAll: services.message } }))

afterEach(() => {
  closeErrorDetails()
  closeAllToasts()
  vi.clearAllMocks()
})

it('preserves feedback on same-session refresh and clears it when the session ends', async () => {
  const scope = effectScope()
  const session = ref<{ id: string; profile: number } | null>({ id: 'account:org', profile: 1 })
  const show = scope.run(() => useSessionFeedback(() => session.value?.id ?? null))!
  const details = { title: 'Old account', summary: 'Protected details' }
  try {
    openErrorDetails(details)
    const revision = errorDetailsState.revision
    pushToast({ type: 'warning', message: 'Old account', details })
    session.value = { id: 'account:org', profile: 2 }
    expect(show.value).toBe(true)
    expect(errorDetailsState.current?.summary).toBe(details.summary)
    expect(toastState.items).toHaveLength(1)
    expect(services.messageBox).not.toHaveBeenCalled()

    session.value = null
    expect(show.value).toBe(false)
    expect(errorDetailsState.current).toBeNull()
    expect(toastState.items).toHaveLength(0)
    expect(services.messageBox).toHaveBeenCalledOnce()
    expect(services.message).toHaveBeenCalledOnce()
    openErrorDetails(details)
    replaceErrorDetails(details, revision)
    pushToast({ type: 'warning', message: 'Late reply', details })
    pushToast({ type: 'error', message: 'Sign-in failed' })
    await nextTick()
    expect(errorDetailsState.current).toBeNull()
    expect(toastState.items.map(item => item.message)).toEqual(['Sign-in failed'])
  } finally { scope.stop() }
})

it('discards the previous organization’s feedback when the session scope changes', () => {
  const scope = effectScope()
  const session = ref('account:old-org')
  const show = scope.run(() => useSessionFeedback(() => session.value))!
  try {
    openErrorDetails({ title: 'Old org', summary: 'Old org' })
    session.value = 'account:new-org'
    expect(show.value).toBe(true)
    expect(errorDetailsState.current).toBeNull()
    expect(services.messageBox).toHaveBeenCalledOnce()
  } finally { scope.stop() }
})
