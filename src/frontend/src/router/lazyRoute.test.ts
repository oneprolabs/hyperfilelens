// @vitest-environment jsdom

import { defineComponent, h, Suspense, type Component } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../locales'
import { clearChunkLoadFailureAttempt } from './chunkLoadRecovery'
import { lazyRoute } from './lazyRoute'

const reload = vi.hoisted(() => vi.fn())

// Exercise the real storage guard and Vue loader; replace only browser reload.
vi.mock('./chunkLoadRecovery', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./chunkLoadRecovery')>()
  return {
    ...actual,
    clearChunkLoadFailureAttempt: vi.fn(actual.clearChunkLoadFailureAttempt),
    reloadOnceForChunkLoadFailure: vi.fn((pageKey?: string) =>
      actual.reloadOnceForChunkLoadFailure(pageKey, window.sessionStorage, reload)),
  }
})

const nasPath = '/protection/backup-sources?tab=nas'
const hostPath = '/protection/backup-sources?tab=host'
const recoveryKey = (path: string) => `hyperfilelens:chunk-load-recovery:${path}`
const SourceNasPage = defineComponent({
  setup: () => () => h('h1', { class: 'page-title' }, 'Source NAS'),
})
const sourceNasModule = { default: SourceNasPage, __esModule: true }

function deferredPage() {
  let resolve!: (module: typeof sourceNasModule) => void
  const promise = new Promise<typeof sourceNasModule>((done) => { resolve = done })
  return { promise, resolve }
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  window.history.replaceState({}, '', nasPath)
  window.sessionStorage.clear()
  vi.clearAllMocks()
})

afterEach(() => {
  vi.useRealTimers()
})

describe.each([false, true])('lazyRoute with Suspense=%s', (suspensible) => {
  function mountPage(page: Component) {
    return mount(defineComponent({
      setup: () => () => suspensible
        ? h(Suspense, null, { default: () => h(page), fallback: () => h('p', 'Loading') })
        : h(page),
    }), {
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
        config: { errorHandler: vi.fn() },
      },
    })
  }

  it.each([
    'Unable to preload CSS for /assets/BackupSources-old.css',
    'Failed to fetch dynamically imported module',
  ])('reloads only once and preserves the failed page guard: %s', async (message) => {
    const loader = vi.fn().mockRejectedValue(new Error(message))
    const firstPage = mountPage(lazyRoute(loader))
    await flushPromises()

    expect(reload).toHaveBeenCalledOnce()
    expect(window.location.pathname + window.location.search).toBe(nasPath)
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    firstPage.unmount()

    // A document reload creates a fresh async component but retains sessionStorage.
    const secondPage = mountPage(lazyRoute(loader))
    await flushPromises()

    expect(secondPage.get('[role="alert"]').text()).toContain('Reload Now')
    expect(reload).toHaveBeenCalledOnce()
    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
    secondPage.unmount()

    const thirdPage = mountPage(lazyRoute(loader))
    await flushPromises()

    expect(thirdPage.find('[role="alert"]').exists()).toBe(true)
    expect(reload).toHaveBeenCalledOnce()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
  })

  it('clears only the target page guard after the page successfully mounts', async () => {
    window.sessionStorage.setItem(recoveryKey(nasPath), '1')
    window.sessionStorage.setItem(recoveryKey(hostPath), '1')
    const pending = deferredPage()
    const page = mountPage(lazyRoute(() => pending.promise))

    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')

    pending.resolve(sourceNasModule)
    await flushPromises()

    expect(page.get('h1.page-title').text()).toBe('Source NAS')
    expect(clearChunkLoadFailureAttempt).toHaveBeenCalledOnce()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBeNull()
    expect(window.sessionStorage.getItem(recoveryKey(hostPath))).toBe('1')
    expect(reload).not.toHaveBeenCalled()
  })

  it.each([
    new SyntaxError('Unexpected token'),
    new Error('HTTP 403: Access denied'),
    new Error('HTTP 500: Failed to load NAS sources'),
  ])('does not reload or clear the guard for an unrelated failure: %s', async (error) => {
    window.sessionStorage.setItem(recoveryKey(nasPath), '1')
    const page = mountPage(lazyRoute(() => Promise.reject(error)))
    await flushPromises()

    expect(page.get('h1').text()).toBe('This page could not be loaded')
    expect(reload).not.toHaveBeenCalled()
    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
  })

  it('does not clear another page guard if loading finishes after unmount', async () => {
    window.sessionStorage.setItem(recoveryKey(nasPath), '1')
    window.sessionStorage.setItem(recoveryKey(hostPath), '1')
    const pending = deferredPage()
    const page = mountPage(lazyRoute(() => pending.promise))
    page.unmount()
    window.history.replaceState({}, '', hostPath)

    pending.resolve(sourceNasModule)
    await flushPromises()

    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
    expect(window.sessionStorage.getItem(recoveryKey(hostPath))).toBe('1')
    expect(reload).not.toHaveBeenCalled()
  })

  it('preserves the existing page deadline without treating it as a resource failure', async () => {
    vi.useFakeTimers()
    window.sessionStorage.setItem(recoveryKey(nasPath), '1')
    const pending = deferredPage()
    const page = mountPage(lazyRoute(() => pending.promise, 30_000))
    await vi.advanceTimersByTimeAsync(30_000)
    await flushPromises()

    expect(page.get('h1').text()).toBe('This page could not be loaded')
    expect(reload).not.toHaveBeenCalled()
    expect(clearChunkLoadFailureAttempt).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem(recoveryKey(nasPath))).toBe('1')
  })
})
