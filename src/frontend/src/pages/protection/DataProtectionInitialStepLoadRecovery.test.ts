import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const page = readFileSync(resolve(process.cwd(), 'src/pages/protection/DataProtection.vue'), 'utf8')

function sourceBetween(startMarker: string, endMarker: string) {
  const start = page.indexOf(startMarker)
  const end = page.indexOf(endMarker, start + 1)

  expect(start).toBeGreaterThan(-1)
  expect(end).toBeGreaterThan(start)
  return page.slice(start, end)
}

describe('backup wizard initial step load recovery', () => {
  it('does not reload Step 1 when remembered pipeline rows change', () => {
    expect(page).not.toContain('watch(step2PipelineSourceIds')
  })

  it('settles the active list before scheduling optional counts', () => {
    const initialization = sourceBetween('async function initializeFlow()', 'onMounted(async () => {')
    const list = initialization.indexOf('await refreshFlowStepData(active)')
    const counts = initialization.indexOf('refreshWizardSummaries(flowMainStep.value)')
    expect(list).toBeGreaterThan(-1)
    expect(counts).toBeGreaterThan(list)
    expect(initialization).not.toContain('await bootstrapPipeline(')
    expect(initialization).not.toContain('await refreshWizardSummaries(')
    const summary = sourceBetween('function refreshWizardSummaries', 'function retryFlowCounters')
    expect(summary).toContain('if (step !== active || filtered[step])')
    expect(summary).toContain('void refreshFlowCounter(step)')
  })

  it('never reuses an aborted Step 1 request or lets a silent request cancel a foreground one', () => {
    const loader = sourceBetween('async function loadBackupSelectable', 'async function loadStep2Selectable')
    expect(loader).toContain('if (running && !running.signal.aborted')
    expect(loader).toContain('if (running) backupSelectableRequests.delete(key)')
    expect(loader).toContain('if (current?.promise === request) backupSelectableRequests.delete(key)')
    expect(loader.indexOf('if (options.silent &&')).toBeLessThan(loader.indexOf('pageRequests.nextSignal(scope)'))
  })

  it('shows an inline retry, never an empty result or an automatic retry, on initial list failure', () => {
    expect(page).toContain('v-show="!activeWizardList.error || activeWizardList.stale"')
    expect(page).toContain("{{ t('protection.backupsPage.flowListRetry') }}")
    expect(page).not.toContain('scheduleFlowStepLoadRetry')
    const loader = sourceBetween('async function loadBackupSelectable', 'async function loadStep2Selectable')
    expect(loader).not.toContain('backupSelectableRows.value = []')
    expect(loader).not.toContain('backupSelectableCount.value = 0')
  })

  it('awaits the write, not counts, before entering Backup Configuration', () => {
    const move = sourceBetween('async function syncStep2SourcesFromSelection', 'function onGoToStep2')
    expect(move).toContain('await setPipelineStep(picked, 2, undefined, { refreshCounts: false })')
    expect(move).not.toContain('await refreshBackupSourcePoolCount')
    expect(move.indexOf('await syncStep2SourcesFromSelection(picked)')).toBeLessThan(move.indexOf('flowMainStep.value = 1'))
  })

  it('settles every primed table flag even when standalone restore bootstrap fails', () => {
    const initialization = sourceBetween('async function initializeFlow()', 'onMounted(async () => {')
    expect(initialization).toContain('await flowLoad.initialize(')
    for (const assignment of [
      'backupSelectableLoading.value = false',
      'flowStepDataLoading[1] = false', 'flowStepDataLoading[2] = false',
      'step3EntryLoadingPrimed = false', 'step3InitialLoadPending.value = false',
      'flowBootstrapping.value = false',
    ]) expect(initialization).toContain(assignment)
    expect(initialization).not.toContain('throw err')
  })

  it('cancels the failed bootstrap before releasing its controller', () => {
    const initialization = sourceBetween('async function initializeFlow()', 'onMounted(async () => {')
    const cancel = initialization.indexOf('if (failed && pageRequests.isCurrentSignal(scope, signal)) pageRequests.abortScope(scope)')
    const release = initialization.indexOf('pageRequests.releaseSignal(scope, signal)')
    expect(initialization).toContain('}, (failed) => {')
    expect(cancel).toBeGreaterThan(-1)
    expect(release).toBeGreaterThan(cancel)
  })

  it('does not retry or poll a denied page, or show the normal workspace on error', () => {
    expect(sourceBetween('function ensureStep3AutoRefreshInterval', 'async function refreshStep3SourceList')).toContain('flowLoadError.value')
    expect(sourceBetween('function handleFlowLoadError', 'function flowRowFromSourceId')).toContain('status === 401 || status === 403')
    expect(page).toContain('v-if="flowLoadError"')
    expect(page).toContain('v-if="!flowAccessDenied"')
  })

  it('does not bootstrap source inventory counts for standalone snapshot restore', () => {
    const initialization = sourceBetween('async function initializeFlow()', 'onMounted(async () => {')
    const restoreBranch = initialization.slice(initialization.indexOf('if (isFixedSnapshotRestore.value)'), initialization.indexOf('} else {'))
    expect(restoreBranch).toContain('await initializeFixedSnapshotRestore()')
    expect(restoreBranch).not.toContain('bootstrapPipeline')
  })
})
