import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { transpile } from 'typescript'

const page = readFileSync(resolve(process.cwd(), 'src/pages/protection/DataProtection.vue'), 'utf8')
const wizard = readFileSync(resolve(process.cwd(), 'src/pages/protection/BackupCreateWizard.vue'), 'utf8')
const shell = readFileSync(resolve(process.cwd(), 'src/pages/protection/BackupConfigCreateWizard.vue'), 'utf8')

function sourceBetween(source: string, startMarker: string, endMarker: string) {
  const start = source.indexOf(startMarker)
  const end = source.indexOf(endMarker, start + 1)
  expect(start).toBeGreaterThan(-1)
  expect(end).toBeGreaterThan(start)
  return source.slice(start, end)
}

describe('backup configuration fast transition', () => {
  it.each(['success', 'failure', 'leave'] as const)('coordinates delayed reconciliation: %s', async (outcome) => {
    let settle!: () => void
    let fail!: (error: Error) => void
    const pending = new Promise<void>((resolve, reject) => { settle = resolve; fail = reject })
    const refresh = vi.fn().mockReturnValue(pending)
    const normalLoad = vi.fn().mockResolvedValue(undefined)
    const activeStep = { value: 2 }
    const initialLoad = { value: true }
    const entryLoadingPrimed = true
    const setLoading = vi.fn()
    const source = sourceBetween(page, 'let createdBackupRefresh:', 'function finishCreateAndGoToStep3')
    const createHarness = new Function(
      'refreshStep3AfterMoreAction', 'refreshFlowStepData', 'flowMainStep',
      'step3InitialLoadPending', 'step3EntryLoadingPrimed', 'setFlowStepDataLoading',
      'pageRequests', 'showApiError', 'refreshWizardSummaries', 'wizardListLoad',
      transpile(source) + '\nreturn { reconcileCreatedBackupConfigs, refreshEnteredFlowStep };',
    )
    const harness = createHarness(refresh, normalLoad, activeStep, initialLoad,
      entryLoadingPrimed, setLoading, { isAbortError: () => false }, vi.fn(), vi.fn(), { states: [{}, {}, {}] })
    harness.reconcileCreatedBackupConfigs(['agent:1'])
    const entry = harness.refreshEnteredFlowStep(2)
    expect(refresh).toHaveBeenCalledOnce()
    expect(normalLoad).not.toHaveBeenCalled()
    if (outcome === 'success') initialLoad.value = false
    if (outcome === 'leave') activeStep.value = 1
    if (outcome === 'failure') fail(new Error('Count request failed'))
    else settle()
    await entry
    expect(normalLoad).toHaveBeenCalledTimes(outcome === 'failure' ? 1 : 0)
    expect(setLoading).toHaveBeenCalledTimes(outcome === 'success' || outcome === 'leave' ? 1 : 0)
    if (outcome === 'success' || outcome === 'leave') {
      expect(setLoading).toHaveBeenCalledWith(2, false)
    }
    activeStep.value = 2
    await harness.refreshEnteredFlowStep(2)
    expect(normalLoad).toHaveBeenCalledTimes(outcome === 'failure' ? 2 : 1)
  })

  it('uses the authoritative create response without repeating the pipeline update', () => {
    const create = sourceBetween(wizard, 'async function runCreateBackup', 'function editableGroupPayloads')

    expect(create).toContain('const created = await createBackupConfig(apiPayload, createIdempotencyKey(backup.source.id))')
    expect(create).toContain('createdItems.push({ sourceId: backup.source.id, config: created })')
    expect(create).not.toContain('setPipelineStep(')
    expect(wizard).not.toContain('useBackupSourcePipeline')
    expect(wizard).toContain('const existing = createIdempotencyKeys.value[sourceId]')
  })

  it('enters Step 3 before starting non-blocking reconciliation', () => {
    const complete = sourceBetween(page, 'function finishCreateAndGoToStep3', 'function onCreateBackupPartial')
    const reconcile = sourceBetween(page, 'function reconcileCreatedBackupConfigs', 'function finishCreateAndGoToStep3')
    const enter = complete.indexOf('enterStartBackupStep')
    const reconcileCall = complete.indexOf('reconcileCreatedBackupConfigs')

    expect(enter).toBeGreaterThan(-1)
    expect(reconcileCall).toBeGreaterThan(enter)
    expect(complete).not.toContain('await refreshStep3AfterMoreAction')
    expect(reconcile).toContain('showLoading: true')
    expect(page).not.toContain('skipNextFlowStepRefresh')
    expect(page).toContain('void refreshEnteredFlowStep(step)')
  })

  it('shows Step 3 loading for post-create list reconciliation without awaiting counts', () => {
    const complete = sourceBetween(page, 'function finishCreateAndGoToStep3', 'function onCreateBackupPartial')
    const reconcile = sourceBetween(page, 'function reconcileCreatedBackupConfigs', 'function finishCreateAndGoToStep3')
    const refresh = sourceBetween(page, 'async function refreshStep3AfterMoreAction', 'type BackupCreateResultPayload')
    const enter = complete.indexOf('enterStartBackupStep')
    const reconcileCall = complete.indexOf('reconcileCreatedBackupConfigs')
    const loadingOn = refresh.indexOf('if (showLoading) setFlowStepDataLoading(2, true)')
    const summaries = refresh.indexOf('refreshWizardSummaries(2, true)')
    const listRequest = refresh.indexOf('await loadStep3SelectableWithPageClamp(signal')
    const loadingOff = refresh.indexOf('if (showLoading) setFlowStepDataLoading(2, false)')

    expect(complete.slice(enter, reconcileCall)).not.toContain('await ')
    expect(reconcile).toContain('showLoading: true')
    expect(loadingOn).toBeGreaterThan(-1)
    expect(loadingOn).toBeLessThan(listRequest)
    expect(summaries).toBeGreaterThan(listRequest)
    expect(refresh).not.toContain('await refreshPipelineCounts')
    expect(listRequest).toBeLessThan(loadingOff)
    expect(page).toContain('v-loading="flowStepDataLoading[2]"')
  })

  it('releases the synchronous Step 3 loading prime after reconciliation', () => {
    const refreshEntered = sourceBetween(page, 'async function refreshEnteredFlowStep', 'function reconcileCreatedBackupConfigs')

    expect(refreshEntered).toContain('if (!step3InitialLoadPending.value || wizardListLoad.states[2].error)')
    expect(refreshEntered).toContain('if (step3EntryLoadingPrimed)')
    expect(refreshEntered).toContain('step3EntryLoadingPrimed = false')
    expect(refreshEntered).toContain('setFlowStepDataLoading(2, false)')
    expect(refreshEntered).toContain('if (flowMainStep.value !== step)')
  })

  it('primes Step 3 loading synchronously when the start-backup card is clicked', () => {
    const enter = sourceBetween(page, 'function enterStartBackupStep', 'const setupDrCreateOpen')
    expect(enter).toContain('step3EntryLoadingPrimed = true')
    expect(enter).toContain('setFlowStepDataLoading(2, true)')
    expect(enter.indexOf('setFlowStepDataLoading(2, true)')).toBeLessThan(enter.indexOf('syncFlowStepRoute(2)'))
    const refresh = sourceBetween(page, 'async function refreshFlowStepData(', 'function flowRowFromSourceId')
    expect(refresh).toContain('consumePrimedStep3Loading')
    expect(refresh).toContain('if (showLoading || consumePrimedStep3Loading) setFlowStepDataLoading(step, false)')
  })

  it('preserves successful state when background reconciliation fails', () => {
    const refresh = sourceBetween(page, 'async function refreshSelectedBackupConfigs(', 'function displayNameForSource')
    const reconcile = sourceBetween(page, 'function reconcileCreatedBackupConfigs', 'function finishCreateAndGoToStep3')

    expect(refresh.indexOf('await listBackupSelectableSources')).toBeLessThan(refresh.indexOf('backupConfigRows.value = details'))
    expect(reconcile).toContain('preserveExpandedState: true')
  })

  it('uses repository previews in both Step 3 hydration paths and defers detail GETs', () => {
    const normalLoad = sourceBetween(page, 'function syncExpandedStep3Rows', 'async function ensureRepositoryDetailsForConfigs')
    const loader = sourceBetween(page, 'async function loadStep3Selectable', 'async function refreshStep3State')
    expect(normalLoad).toContain('mergeExpandedRepositoryPreviews(rows)')
    expect(loader).toContain('mergeExpandedRepositoryPreviews(rows)')
    expect(loader).not.toContain('ensureRepositoryDetailsForConfigs')
    expect(page).toContain(`@show="loadStep3RowDetails(row.id, 'repository')"`)
  })

  it('keeps partial successes and separates create from edit outcomes', () => {
    const create = sourceBetween(wizard, 'async function runCreateBackup', 'function editableGroupPayloads')

    expect(create).toContain("emit('createPartial', { items: createdItems })")
    expect(create).toContain("errorCode === 'NETWORK.UNAVAILABLE' || errorCode === 'NETWORK.TIMEOUT'")
    expect(create).toContain("createItemStates.value[backup.source.id] = 'unknown'")
    expect(create).not.toContain("createItemStates.value[sourceId] === 'unknown'")
    expect(create).toContain('normalizedError.status === 401 || normalizedError.status === 403')
    expect(create).toContain("createItemStates.value[sourceId] = 'not_attempted'")
    expect(wizard).toContain("emit('editCompleted', { sourceIds: editedSourceIds })")
    expect(page).toContain('@create-partial="onCreateBackupPartial"')
  })

  it('blocks closing and starting backup while creation or provisioning is unresolved', () => {
    expect(shell).toContain(':disabled="bootstrapping || !canClose"')
    expect(wizard).toContain('onBeforeRouteLeave(() => !createSubmissionActive.value)')
    expect(wizard).toContain("window.addEventListener('beforeunload', preventUnloadDuringCreate)")
    expect(page).toContain("String(config.status || '').toLowerCase() === 'active'")
    expect(page).toContain(':disabled="wizardListActionsBlocked || !step3StartBackupEnabled || startBackupSubmitting || step3StopActionBusy"')
    expect(page).toContain('if (runnableSources.length !== sources.length)')
  })

  it('does not poll over a foreground list failure or treat an empty successful page as a failure', () => {
    expect(page).toContain('const step3InitialLoadPending = ref(initialFlowMainStep === 2)')
    expect(page).toContain('if (step3InitialLoadPending.value) return true')
    expect(page).toContain('if (step3InitialLoadPending.value || resetTrackedIds.length || provisionTracked)')
    expect(page).toContain('await loadStep3Selectable({ signal })')
    expect(page).toContain('|| wizardListActionsBlocked.value || flowStepDataLoading[2]')
  })

  it('does not erase repository metadata when an auxiliary refresh fails', () => {
    const refresh = sourceBetween(page, 'async function ensureRepositoryDetailsForConfigs(', 'function backupSelectableRequestParams')
    expect(refresh).toContain('return null')
    expect(refresh).toContain('new Map(repositoryById.value)')
    expect(refresh).toContain('if (repo) next.set(repo.id, repo)')
  })

  it('does not wait for repository or binding details before entering Step 3', () => {
    const merge = sourceBetween(page, 'function mergeCreatedBackupConfigs', 'let createdBackupRefresh')
    const finish = sourceBetween(page, 'function finishCreateAndGoToStep3', 'function onCreateBackupPartial')
    expect(merge).not.toContain('await ')
    expect(finish).toContain('const sourceIds = mergeCreatedBackupConfigs(payload)')
    expect(finish.indexOf('enterStartBackupStep')).toBeGreaterThan(finish.indexOf('mergeCreatedBackupConfigs'))
  })
})
