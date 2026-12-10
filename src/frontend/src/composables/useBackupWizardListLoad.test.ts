import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useBackupWizardListLoad, type WizardListStep } from './useBackupWizardListLoad'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail })
  return { promise, reject, resolve }
}

describe('foreground Backup Wizard lists', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it.each([0, 1, 2] as const)('renders step %i when its page arrives at 59 seconds', async (step: WizardListStep) => {
    const lists = useBackupWizardListLoad()
    const page = deferred<number>()
    const request = lists.read(step, 'page 1', undefined, () => page.promise)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(lists.states[step]).toMatchObject({ pending: true, slow: true, error: null })
    await vi.advanceTimersByTimeAsync(54_000)
    page.resolve(5)
    await expect(request).resolves.toBe(5)
    expect(lists.states[step]).toMatchObject({ pending: false, slow: false, error: null, lastSuccess: 'page 1' })
  })

  it('aborts at 60 seconds and retains last results only for the same request key', async () => {
    const lists = useBackupWizardListLoad()
    await lists.read(2, 'page 1', undefined, async () => ['previous'])
    let lookupSignal: AbortSignal | undefined
    const request = lists.read(2, 'page 1', undefined, (signal) => {
      lookupSignal = signal
      return deferred<string[]>().promise
    })
    const rejection = expect(request).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(60_000)
    await rejection
    expect(lookupSignal?.aborted).toBe(true)
    expect(lists.states[2]).toMatchObject({ error: 'timeout', stale: true, pending: false })

    await expect(lists.read(2, 'page 2', undefined, async () => { throw new Error('Failed') })).rejects.toThrow('Failed')
    expect(lists.states[2]).toMatchObject({ error: 'failed', stale: false, pending: false })
    await lists.read(2, 'page 2', undefined, async () => [])
    expect(lists.states[2]).toMatchObject({ error: null, stale: false, lastSuccess: 'page 2' })
  })

  it('ignores a superseded read and does not expose an abort as an error', async () => {
    const lists = useBackupWizardListLoad()
    const controller = new AbortController()
    const old = deferred<string>()
    const previous = lists.read(1, 'old filter', controller.signal, () => old.promise)
    const canceled = expect(previous).rejects.toMatchObject({ name: 'AbortError' })
    controller.abort()
    const current = deferred<string>()
    const request = lists.read(1, 'new filter', undefined, () => current.promise)
    await canceled
    old.resolve('old data')
    expect(lists.states[1]).toMatchObject({ pending: true, error: null })
    current.resolve('new data')
    await request
    expect(lists.states[1].lastSuccess).toBe('new filter')
  })

  it.each([401, 403])('leaves %i to the Wizard authorization gate', async (status) => {
    const lists = useBackupWizardListLoad()
    await lists.read(0, 'page 1', undefined, async () => 'previous')
    await expect(lists.read(0, 'page 1', undefined, async () => {
      throw { status, code: 'AUTH.FORBIDDEN' }
    })).rejects.toMatchObject({ status })
    expect(lists.states[0]).toMatchObject({ pending: false, error: null, stale: false })
  })
})
