import { describe, expect, it } from 'vitest'
import {
  clearChunkLoadFailureAttempt,
  isDynamicImportFailure,
  reloadOnceForChunkLoadFailure,
} from './chunkLoadRecovery'

function createStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() {
      return values.size
    },
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => [...values.keys()][index] ?? null,
    removeItem: (key) => values.delete(key),
    setItem: (key, value) => values.set(key, value),
  }
}

describe('chunkLoadRecovery', () => {
  it.each([
    'Failed to fetch dynamically imported module',
    'Importing a module script failed',
    'Failed to load module script',
    'Error loading dynamically imported module',
    'vite:preloadError: failed to load',
    'Unable to preload CSS for /assets/BackupSources-old.css',
    'Unable to preload CSS for https://console.example.test/assets/BackupSources-old.css',
  ])('recognizes a page resource loading failure: %s', (message) => {
    expect(isDynamicImportFailure(new Error(message))).toBe(true)
  })

  it.each([
    new Error('Route guard rejected'),
    new SyntaxError('Unexpected token'),
    new ReferenceError('Cannot access page before initialization'),
    new Error('HTTP 403: Access denied'),
    new Error('HTTP 500: Failed to load NAS sources'),
    new DOMException('Request timed out', 'TimeoutError'),
  ])('does not reload for an unrelated error: %s', (error) => {
    expect(isDynamicImportFailure(error)).toBe(false)
  })

  it('reloads once per failed page and clears after the page loads', () => {
    const storage = createStorage()
    let reloads = 0

    expect(reloadOnceForChunkLoadFailure('/insight', storage, () => { reloads += 1 })).toBe(true)
    expect(reloadOnceForChunkLoadFailure('/insight', storage, () => { reloads += 1 })).toBe(false)
    expect(reloads).toBe(1)

    clearChunkLoadFailureAttempt('/insight', storage)
    expect(reloadOnceForChunkLoadFailure('/insight', storage, () => { reloads += 1 })).toBe(true)
    expect(reloads).toBe(2)
  })

  it('keeps recovery attempts separate for different query parameters', () => {
    const storage = createStorage()
    const nas = '/protection/backup-sources?tab=nas'
    const host = '/protection/backup-sources?tab=host'
    let reloads = 0
    const reload = () => { reloads += 1 }

    expect(reloadOnceForChunkLoadFailure(nas, storage, reload)).toBe(true)
    expect(reloadOnceForChunkLoadFailure(nas, storage, reload)).toBe(false)
    expect(reloadOnceForChunkLoadFailure(host, storage, reload)).toBe(true)

    clearChunkLoadFailureAttempt(nas, storage)
    expect(reloadOnceForChunkLoadFailure(host, storage, reload)).toBe(false)
    expect(reloads).toBe(2)
  })

  it.each(['getItem', 'setItem'] as const)('does not reload when storage.%s throws', (method) => {
    const storage = createStorage()
    storage[method] = () => { throw new Error('Storage unavailable') }
    let reloads = 0

    expect(reloadOnceForChunkLoadFailure('/protection/backup-sources?tab=nas', storage, () => {
      reloads += 1
    })).toBe(false)
    expect(reloads).toBe(0)
  })
})
