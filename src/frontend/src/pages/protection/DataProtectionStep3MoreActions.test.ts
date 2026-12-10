import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const page = readFileSync(resolve(process.cwd(), 'src/pages/protection/DataProtection.vue'), 'utf8')
const wizard = readFileSync(resolve(process.cwd(), 'src/pages/protection/BackupCreateWizard.vue'), 'utf8')
const protectionLocale = readFileSync(resolve(process.cwd(), 'src/locales/enProtectionPages.ts'), 'utf8')

function sourceBetween(startMarker: string, endMarker: string) {
  const start = page.indexOf(startMarker)
  const end = page.indexOf(endMarker, start + 1)

  expect(start).toBeGreaterThan(-1)
  expect(end).toBeGreaterThan(start)
  return page.slice(start, end)
}

function functionSource(name: string, nextName: string) {
  return sourceBetween(`function ${name}`, `function ${nextName}`)
}

describe('backup wizard step 3 More Actions refresh', () => {
  it('clears hidden reserved rows when the Step 3 selection changes', () => {
    const watcher = sourceBetween(
      'watch(step3SourceSelection, () => {',
      'watch(backupSelectableRows, (list) => {',
    )
    const table = sourceBetween(
      'ref="step3TableRef"',
      ':selectable="flowSourceRowSelectable"',
    )

    expect(table).toContain('reserve-selection')
    expect(watcher).toContain('nextTick(() => syncStep3TableSelection())')
  })

  it('keeps the global Step 2 pending summary separate from filtered table pagination', () => {
    expect(page).toContain('const step2GlobalPendingCount = computed(() => pipelineStep2Count.value)')
    expect(page).toContain('step2GlobalPendingCount.value === 0 && step3ReadyCount.value > 0')
    expect(page).toContain("flowCountLabel(1, 'protection.backupsPage.flowStepBackupMetricPending', step2GlobalPendingCount)")
    expect(page).toContain(':total="flowMainStep === 1 ? step2SelectableCount : filteredStep2SourceList.length"')
    expect(page).not.toContain('const step2PendingCount = computed(() => step2SelectableCount.value)')
  })

  it('keeps duplicate backups fenced while allowing restore/config concurrency', () => {
    const gating = sourceBetween(
      'const startBackupSubmitting',
      'const step3CanStopBackup',
    )
    const startBackup = functionSource('startSelectedBackupTasks', 'flowRowsForSourceIds')
    const openRecovery = sourceBetween('async function openRecovery()', 'function currentRecBackup')
    const openRecoveryForSource = functionSource('openRecoveryForSource', 'openSnapshotRestore')
    const editConfig = functionSource('openBackupConfigEditFromStep3', 'onBackupConfigEditPickSelected')
    const resetConfig = functionSource('resetSelectedBackupConfigurations', 'confirmResetBackupConfiguration')
    const confirmReset = functionSource('confirmResetBackupConfiguration', 'onBackupSourcesDeleted')
    const runRecovery = sourceBetween('async function runRecovery', '</script>')

    expect(gating).toContain("sourceBackupRuntime(sourceId).running || runtimeStopping(sourceId, 'backup')")
    expect(gating).toContain('backupStartAwaitingRuntimeTasks')
    expect(gating).toContain('backupStartAwaitingRuntimeTasks.value.has(sourceId)')
    expect(gating).toContain('const step3SelectionHasActiveBackup = computed')
    expect(gating).toContain('if (step3SelectionHasActiveBackup.value) return false')
    expect(gating).toContain("sourceConfigsCanAct(row, 'manage')")
    expect(gating).toContain('step3LifecycleActionsEnabled.value')
    expect(gating).toContain("|| runtimeStopping(sourceId, 'restore')")
    expect(startBackup).toContain('sources.some((source) => sourceHasActiveBackup(source.id))')
    expect(startBackup).toContain('sources.some((source) => sourceRuntimeHasActiveBackup(source.id))')
    expect(openRecovery).not.toContain('if (step3SelectionHasActiveBackup.value)')
    expect(openRecoveryForSource).not.toContain('if (sourceHasActiveBackup(sourceId))')
    expect(editConfig).not.toContain('sources.some((source) => sourceHasActiveBackup(source.id))')
    expect(gating).toContain('const step3ResetEnabled = computed')
    expect(resetConfig).toContain('sources.some((source) => sourceHasActiveBackup(source.id))')
    expect(confirmReset).toContain('await handleBackupAlreadyRunning(')
    expect(confirmReset).not.toContain('void refreshStep3AfterMoreAction')
    expect(startBackup).toContain('markBackupStartAwaitingRuntime(result.results)')
    expect(startBackup).toContain('markBackupStartAwaitingRuntime')
    expect(startBackup).toContain("t('protection.backupsPage.msgStartBackupAcceptedRefreshFailed')")
    expect(startBackup).toContain("showApiErrorI18n(err, t('errors.generic.requestFailed'))")
    expect(startBackup).not.toContain("showApiError(err, 'Failed to start backup task')")
    expect(runRecovery).toContain('await handleBackupAlreadyRunning(')
    expect(runRecovery).toContain('refreshRecoverySourceRuntime(sourceIds)')
    expect(page).toContain('async function refreshRecoverySourceRuntime(sourceIds: string[])')
    expect(page).not.toContain('const recoveryHasActiveBackup = computed')
    expect(page).not.toContain('recoveryBlockedByActiveBackup')
    expect(page).toContain('expand: STEP3_EXPAND')
    expect(page).toContain("t('protection.backupsPage.msgBackupActiveBlocksActions')")
    expect(protectionLocale).toContain("msgBackupActiveBlocksActions:")
    expect(protectionLocale).toContain('A backup is starting or running for a selected source.')
  })

  it('keeps stop and display-name actions available during an active backup', () => {
    const displayNameGate = sourceBetween(
      'const step3DisplayNameEditEnabled',
      'function openDisplayNameEditor',
    )
    const stopGate = sourceBetween('const step3CanStopBackup', 'const step3CanStopRestore')

    expect(displayNameGate).not.toContain('step3SelectionHasActiveBackup')
    expect(stopGate).toContain('sourceBackupRuntime(row.id).running')
  })

  it('keeps accepted backups fenced until refreshed runtime is available', () => {
    const loader = sourceBetween('async function loadStep3Selectable', 'async function refreshStep3State')
    const gating = sourceBetween('const startBackupSubmitting', 'const step3CanStopBackup')

    expect(loader).toContain('reconcileBackupStartAwaitingRuntime(rows.map((row) => row.id))')
    expect(gating).toContain('function markBackupStartAwaitingRuntime')
    expect(gating).toContain('function reconcileBackupStartAwaitingRuntime')
    expect(gating).toContain('runtimeBool(runtime.running) || runtimeBool(runtime.stopping)')
    expect(gating).toContain('acceptedTaskUuids.has(latestTaskUuid)')
    expect(gating).not.toContain('refreshedSourceIds.forEach((sourceId) => next.delete(sourceId))')
  })

  it('disables policy-step detail popovers while a configuration selector is open', () => {
    expect(wizard).toContain('const configSelectMenuOpen = ref(false)')
    expect(wizard).toContain('function handleConfigSelectVisibleChange(visible: boolean)')
    expect(wizard).not.toContain('hideConfigTableHoverPopovers()')
    expect(wizard.match(/@visible-change="handleConfigSelectVisibleChange"/g)).toHaveLength(3)
    expect(wizard.match(/:disabled="configSelectMenuOpen"/g)?.length).toBeGreaterThanOrEqual(4)
  })

  it('aligns step-three policy and file-filter detail popovers with the create wizard', () => {
    expect(page).toMatch(/flowPolicyDetailRows[\s\S]*scheduleCycle[\s\S]*scheduleTimezone[\s\S]*scheduleStartsAt/)
    expect(page).toMatch(/flowPolicyScheduleValue[\s\S]*summarizeScheduleCycle\(backupPolicyToForm\(policy\)\)/)
    expect(page).toMatch(/:width="400"[\s\S]*flow-binding-detail-popper/)
    expect(page).toMatch(/:width="380"[\s\S]*flow-binding-detail-popper/)
    expect(page).toContain("t('protection.policiesPage.shortDesc'")
    expect(page).toContain("getRetentionTierDescription(f, 'daily')")
    expect(page).toContain("getRetentionTierDescription(f, 'monthly')")
    expect(page).toContain('function flowPolicyAdvancedDetailLines')
    expect(page).toContain('advancedRows: flowPolicyAdvancedDetailLines(policy)')
    expect(page).toContain('v-for="advancedRow in policy.advancedRows"')
    expect(page).toContain('v-bind="booleanStatusTag(advancedRow.enabled)"')
  })

  it('keeps directory details while excluding generic overflow tooltips', () => {
    const directoriesStart = wizard.indexOf(":label=\"t('protection.backupsPage.labelBackupDirs')\"")
    const directoriesOpeningTagEnd = wizard.indexOf('>', directoriesStart)
    const directoriesEnd = wizard.indexOf('</el-table-column>', directoriesStart)
    const sourceColumnStart = wizard.lastIndexOf(":label=\"t('protection.backupsPage.colBackupSource')\"", directoriesStart)
    const sourceColumnEnd = wizard.indexOf('>', sourceColumnStart)

    expect(directoriesStart).toBeGreaterThan(-1)
    expect(wizard.slice(sourceColumnStart, sourceColumnEnd)).toContain('min-width="162"')
    expect(wizard.slice(directoriesStart, directoriesOpeningTagEnd)).toContain('min-width="198"')
    expect(wizard.slice(directoriesStart, directoriesOpeningTagEnd)).toContain('class-name="hfl-table-no-tooltip"')
    expect(wizard.slice(directoriesStart, directoriesEnd)).toContain('create-source-dir-preview--single-line-paths')
    expect(wizard.slice(directoriesStart, directoriesEnd)).toContain('hfl-table-no-tooltip')
    expect(wizard.slice(directoriesStart, directoriesEnd)).toContain('placement="bottom-start"')
    expect(wizard).toMatch(/\.create-source-dir-preview--single-line-paths \.create-source-dir-preview__path \{[\s\S]*?text-overflow: ellipsis;[\s\S]*?white-space: nowrap;/)
  })

  it('excludes policy, file-filter, and compression cells from generic overflow tooltips', () => {
    const policyColumnStart = wizard.indexOf(":label=\"t('protection.backupsPage.labelBackupPolicy')\"")
    const policyColumnEnd = wizard.indexOf('>', policyColumnStart)
    const filterColumnStart = wizard.indexOf(":label=\"t('protection.backupsPage.labelFileFilter')\"")
    const filterColumnEnd = wizard.indexOf('>', filterColumnStart)
    const compressionColumnStart = wizard.indexOf(":label=\"t('protection.backupsPage.labelCompressionStrategy')\"")
    const compressionColumnEnd = wizard.indexOf('>', compressionColumnStart)

    expect(policyColumnStart).toBeGreaterThan(-1)
    expect(filterColumnStart).toBeGreaterThan(-1)
    expect(compressionColumnStart).toBeGreaterThan(-1)
    expect(wizard.slice(policyColumnStart, policyColumnEnd)).toContain('class-name="hfl-table-no-tooltip"')
    expect(wizard.slice(filterColumnStart, filterColumnEnd)).toContain('class-name="hfl-table-no-tooltip"')
    expect(wizard.slice(compressionColumnStart, compressionColumnEnd)).toContain('class-name="hfl-table-no-tooltip"')
  })

  it('uses operation-specific loading and saving copy for each edit action', () => {
    const waitingStart = wizard.indexOf('const editorWaitingText')
    const waitingEnd = wizard.indexOf('function hideOptionPopovers', waitingStart)
    const waitingCopy = wizard.slice(waitingStart, waitingEnd)

    expect(waitingStart).toBeGreaterThan(-1)
    expect(waitingEnd).toBeGreaterThan(waitingStart)
    expect(waitingCopy).toContain("t('protection.backupsPage.loadingEditWizard')")
    expect(waitingCopy).toContain("t('protection.backupsPage.waitingEditBackupPaths')")
    expect(waitingCopy).toContain("t('protection.backupsPage.waitingEditBackupPolicy')")
    expect(waitingCopy).toContain("t('protection.backupsPage.waitingEditRestorePlan')")
    expect(waitingCopy).toContain("t('protection.backupsPage.waitingCreate')")
    expect(wizard).toContain(':waiting-text="editorWaitingText"')
    expect(protectionLocale).toContain("waitingEditBackupPaths: 'Saving backup paths…'")
    expect(protectionLocale).toContain("waitingEditBackupPolicy: 'Saving backup policy…'")
    expect(protectionLocale).toContain("waitingEditRestorePlan: 'Saving restore plan…'")
  })

  it('uses save semantics when an edit request fails', () => {
    const editHandlerStart = wizard.indexOf('async function runEditBackupConfig')
    const editHandlerEnd = wizard.indexOf('function submitCreateWizard', editHandlerStart)
    const editHandler = wizard.slice(editHandlerStart, editHandlerEnd)

    expect(editHandler).toContain('const section = activeEditSection.value')
    expect(editHandler).toContain("t('protection.backupsPage.msgEditConfigUnavailable')")
    expect(editHandler).toContain('const step = editStepForSection(section)')
    expect(editHandler).toContain('if (createStep.value !== step) createStep.value = step')
    expect(editHandler).toContain('if (!validateCreateStep(step)) return')
    expect(editHandler).toContain('apiErrorMessageI18n(err, t, editorFailureText.value)')
    expect(editHandler).toContain("normalizeThrownError(err).errorCode === 'BACKUP.ALREADY_RUNNING'")
    expect(editHandler).toContain("emit('conflict', { sourceIds: editedSourceIds })")
    expect(protectionLocale).toContain("editFailed: 'Failed to save backup configuration'")
    expect(protectionLocale).toContain("msgEditConfigUnavailable: 'No editable backup configuration is available. Refresh the page and try again.'")
  })

  it('keeps new edit-mode paths attached to the original backup config', () => {
    const editConfigIdStart = wizard.indexOf('function editBackupConfigIdForSource')
    const editConfigIdEnd = wizard.indexOf('function wizardDirEntryKey', editConfigIdStart)
    const editConfigIdSource = wizard.slice(editConfigIdStart, editConfigIdEnd)
    const editablesStart = wizard.indexOf('function editableGroupPayloads')
    const editablesEnd = wizard.indexOf('function directoryPayloadFromGroup', editablesStart)
    const editablesSource = wizard.slice(editablesStart, editablesEnd)

    expect(editConfigIdSource).toContain('...editConfigs.value')
    expect(editConfigIdSource).toContain('sourceIdFromConfig(config) === sourceId')
    expect(editConfigIdSource).toContain('Number(config.id)')
    expect(editConfigIdSource).toContain('...wizardSourceGroups.value')
    expect(editablesSource).toContain('new Map(editConfigs.value.map((config) => [Number(config.id), config]))')
    expect(editablesSource).toContain('const configId = Number(backup.backupConfigId)')
  })

  it('does not show a success notification after manually refreshing the step 3 list', () => {
    const refresh = functionSource('refreshTaskLists', 'syncStep3TableSelection')

    expect(refresh).not.toContain('ElMessage.success')
  })

  it('hydrates Step 3 from the paged aggregate without a global history refresh', () => {
    const refresh = sourceBetween('async function refreshFlowStepData', 'function flowRowFromSourceId')
    const loadStep3Index = refresh.indexOf('await loadStep3Selectable({ signal, foreground: showLoading })')
    const toolbarRefresh = functionSource('refreshTaskLists', 'syncStep3TableSelection')

    expect(loadStep3Index).toBeGreaterThan(-1)
    expect(refresh).not.toContain('await refreshBackupConfigs(signal)')
    expect(page).toContain('restoreRecordRows.value = expandedRestoreRecords(rows)')
    expect(page).toContain('const raw = recordValue(recordValue(row.runtime).restore).latest_record')
    expect(toolbarRefresh).toContain('await refreshFlowStepData(step)')
    expect(toolbarRefresh).not.toContain('loadStep3Selectable({ signal: signal ?? undefined })')
  })

  it('refreshes expanded Step 3 details after edits without slowing the create transition', () => {
    const editStart = wizard.indexOf('async function runEditBackupConfig')
    const editEnd = wizard.indexOf('function submitCreateWizard', editStart)
    const editHandler = wizard.slice(editStart, editEnd)
    const handler = sourceBetween(
      'function finishCreateAndGoToStep3',
      'function onCreateBackupPartial',
    )
    const createReconciliation = functionSource('reconcileCreatedBackupConfigs', 'finishCreateAndGoToStep3')

    expect(editStart).toBeGreaterThan(-1)
    expect(editEnd).toBeGreaterThan(editStart)
    expect(editHandler).toContain("emit('editCompleted', { sourceIds: editedSourceIds })")
    expect(editHandler).toContain('`${config.source_type}:${config.source_ref_id}`')
    expect(page).toContain('@create-completed="finishCreateAndGoToStep3"')
    expect(page).toContain('@edit-completed="onEditBackupCompleted"')
    expect(handler.indexOf('enterStartBackupStep')).toBeLessThan(handler.indexOf('reconcileCreatedBackupConfigs'))
    expect(createReconciliation).toContain('preserveExpandedState: true')

    const editCompletion = sourceBetween('function onEditBackupCompleted', 'const addSourceOpen')
    expect(editCompletion).toContain('refreshStep3AfterMoreAction({')
    expect(editCompletion).toContain('focusIds: payload.sourceIds')
    expect(editCompletion).not.toContain('reconcileCreatedBackupConfigs')
    expect(editCompletion).not.toContain('preserveExpandedState: true')
  })

  it('uses Step 3 binding previews and loads missing details on demand', () => {
    const merge = functionSource('mergeCreatedBackupConfigs', 'refreshEnteredFlowStep')
    const loader = functionSource('loadStep3Selectable', 'refreshStep3State')
    const bindingRows = functionSource('sourceConfigPolicyRows', 'fileFilterFormView')
    const filterRows = functionSource('sourceConfigFilterRows', 'sourceBoundPolicyRows')

    expect(merge).not.toContain('await ')
    expect(page).toContain(`@show="loadStep3RowDetails(row.id, 'binding')"`)
    expect(page).toContain('getBackupPolicy(id, signal ? { signal } : undefined)')
    expect(page).toContain('getFileFilterRule(id, signal ? { signal } : undefined)')
    expect(loader).toContain('mergeExpandedBindings(rows)')
    expect(loader).not.toContain('ensureBindingDetailsForConfigs')
    expect(bindingRows).toContain('name: policy?.name')
    expect(bindingRows).toContain('detailRows: flowPolicyDetailRows(policy)')
    expect(filterRows).toContain('name: rule?.name')
    expect(filterRows).toContain('hoverRows: flowFilterHoverRows(rule)')
    expect(bindingRows).toContain('isActive: policy?.is_active ?? null')
    expect(filterRows).toContain('isActive: rule?.is_active ?? null')
  })

  it('keeps backup refresh synchronous and restore refresh in the background after stopping', () => {
    const stopBackup = functionSource('stopSelectedBackupTasks', 'stopSelectedRestoreTasks')
    const stopRestore = functionSource('stopSelectedRestoreTasks', 'onBackupTaskSelection')

    expect(stopBackup).toContain('await refreshStep3AfterMoreAction()')
    expect(stopRestore).toContain('void refreshRecoverySourceRuntime(')
    expect(stopRestore).not.toContain('await refreshRecoverySourceRuntime(')
    expect(stopRestore.indexOf('notifySuccess({')).toBeLessThan(stopRestore.indexOf('void refreshRecoverySourceRuntime('))
    expect(stopBackup).not.toContain('await refreshStep3State()')
    expect(stopRestore).not.toContain('await refreshStep3State()')
  })

  it('publishes restore acceptance before background reconciliation', () => {
    const runRecovery = sourceBetween('async function runRecovery', '</script>')
    const runtime = functionSource('sourceRestoreRuntime', 'clearFinishedRestoreReconcileTimers')
    const openRecovery = functionSource('openRecoveryWithBackupIds', 'openRecoveryForSource')

    expect(runRecovery).toContain('restoreTaskLifecycle.accept(sourceId, result)')
    expect(runRecovery).toContain('scheduleRestoreTaskReconciliation(sourceId, result.task_uuid)')
    expect(runRecovery).toContain('recOpen.value = false')
    expect(runRecovery).toContain('void refreshRecoverySourceRuntime(submittedSourceIds)')
    expect(runRecovery).not.toContain('await refreshBackupConfigs()')
    expect(runRecovery.indexOf('recOpen.value = false')).toBeLessThan(
      runRecovery.indexOf('void refreshRecoverySourceRuntime(submittedSourceIds)'),
    )
    expect(runtime).toContain('running: runtimeBool(runtime.running) || Boolean(trackedTask)')
    expect(openRecovery).toContain("runtimeStopping(sourceId, 'restore')")
  })

  it('keeps restore stopping fenced until the matching task reaches a terminal status', () => {
    const stopRestore = functionSource('stopSelectedRestoreTasks', 'onBackupTaskSelection')
    const syncStop = functionSource('syncSourceStopOptimisticFromRuntime', 'runningBackupTaskForSource')
    const restoreBranch = syncStop.slice(0, syncStop.indexOf("  if (runtimeBool(runtime.running)"))

    expect(stopRestore).toContain("markSourceStopPhase(row.id, 'restore', task.task_uuid)")
    expect(stopRestore).toContain('restoreTaskLifecycle.rejectStopping(row.id, task.task_uuid)')
    expect(stopRestore).toContain('if (isExplicitRestoreCancelRejection(toApiError(error)))')
    expect(syncStop).toContain('restoreTaskLifecycle.reconcile([{')
    expect(syncStop).toContain('stopping: runtimeBool(runtime.stopping)')
    expect(restoreBranch).not.toContain("runtimeBool(runtime.running) || runtimeBool(runtime.cancelled)")
  })

  it('reuses stable restore idempotency keys for the same wizard request', () => {
    const runRecovery = sourceBetween('async function runRecovery', '</script>')
    const manualPayload = functionSource('buildManualRestorePayload', 'manualRecoveryDraftProblemNames')

    expect(page).toContain("function restoreIdempotencyKey(mode: 'plan' | 'manual', payload: unknown)")
    expect(runRecovery).toContain("idempotency_key: restoreIdempotencyKey('plan', payload)")
    expect(manualPayload).toContain("restoreIdempotencyKey('manual', payload)")
    expect(runRecovery).not.toContain('idempotency_key: `restore-plan-')
    expect(manualPayload).not.toContain('Date.now()')
  })

  it('reloads and clears stale selection after reset or unregister succeeds', () => {
    const reset = functionSource('confirmResetBackupConfiguration', 'onBackupSourcesDeleted')
    const unregister = functionSource('onBackupSourcesDeleted', 'deleteSelectedSourcesFromStep1')

    expect(reset).toContain('await clearStep3TableSelection()')
    expect(reset).toContain('await refreshStep3AfterMoreAction({ preserveSelection: false })')
    expect(unregister).toContain('await clearStep3TableSelection()')
    expect(unregister).toContain('refreshStep3AfterMoreAction({ preserveSelection: false })')
  })

  it('reconciles each accepted unregister task independently before refreshing its rows', () => {
    const monitor = functionSource('monitorPendingUnregister', 'affectedBackupIdsForSources')
    const unregister = functionSource('onBackupSourcesDeleted', 'deleteSelectedSourcesFromStep1')

    expect(monitor).toContain('getTask(pair.taskUuid)')
    expect(monitor).toContain('const outcome = sourceUnregisterTaskOutcome(task)')
    expect(monitor).toContain('sourceUnregisterPendingKind(task.status)')
    expect(monitor).toContain('UNREGISTER_BLOCKED_TASK_POLL_MS')
    expect(monitor).toContain('if (!outcome.terminal)')
    expect(monitor).toContain('finished.add(pair.sourceId)')
    expect(monitor).toContain('refreshStep3AfterMoreAction({ preserveSelection: false })')
    expect(unregister).toContain('const bindings = sourceUnregisterTaskBindings(sourceIds, payload)')
    expect(unregister).toContain('const monitoredSourceIds = bindings.map((binding) => binding.sourceId)')
    expect(unregister).toContain('const monitoredTaskUuids = bindings.map((binding) => binding.taskUuid)')
    expect(unregister).toContain('monitorPendingUnregister(monitoredSourceIds, monitoredTaskUuids)')
  })

  it('refreshes source rows, aggregate configuration state, pipeline membership, and pagination through one helper', () => {
    const refresh = functionSource('refreshStep3AfterMoreAction', 'finishCreateAndGoToStep3')

    expect(refresh).toContain('pageRequests.nextSignal(scope)')
    expect(refresh).not.toContain('await refreshPipelineCounts(signal)')
    expect(refresh).toContain('await loadStep3SelectableWithPageClamp(signal, {')
    expect(refresh.indexOf('refreshWizardSummaries(2, true)')).toBeGreaterThan(refresh.indexOf('await loadStep3SelectableWithPageClamp'))
    expect(refresh).not.toContain('refreshBackupConfigs(')
    expect(refresh).toContain('pageRequests.isCurrentSignal(scope, signal)')
    expect(refresh).toContain('syncStep3TableSelection()')
  })

  it('uses repository details embedded in the Step 3 aggregate', () => {
    const repositories = functionSource('expandedRepositories', 'expandedPolicies')

    expect(repositories).toContain("repo_type: String(repo.repo_type || '')")
    expect(repositories).not.toContain("repo_type: ''")
  })

  it('keeps deregister and edit actions available after a failed cleanup so Force Deregister and Reset Config can retry', () => {
    const gating = sourceBetween(
      'const startBackupSubmitting',
      'const step3CanStopBackup',
    )
    const unregister = sourceBetween(
      'const step3UnregisterEnabled = computed(() => {',
      'const step3CanStopBackup',
    )

    expect(gating).toContain('!sourcePendingOps.isRowSelectable(row.id)')
    expect(gating).toContain('step3LifecycleActionsEnabled.value')
    expect(unregister).not.toContain('if (!step3SelectionEditable.value)')
    expect(unregister).toContain('sourcePendingOps.isRowSelectable(row.id)')
    expect(unregister).toContain('lifecycleOps.isNodeBusy(node)')
    expect(page).toContain(':disabled="!step3UnregisterEnabled"')
    // Configuration edits use their own capability and pending-state checks;
    // source-wide cleanup still requires the source lifecycle capability.
    expect(page).toContain(':disabled="!step3SelectionEditable"')
  })
})
