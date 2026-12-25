<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElButton, ElDialog } from 'element-plus'
import BackupSourceUnregisterDialogBody from './BackupSourceUnregisterDialogBody.vue'
import {
  mergeUnregisterSubmitRisks,
  type BackupSourceUnregisterDisplayRow,
} from '../lib/backupSourceUnregisterDialog'
import type { ErrorDetailsPayload } from '../lib/errors/details'
import { toApiError } from '../lib/errors/normalizer'
import { hasUnresolvedUnregister, submitWithUnregisterReceipt } from '../lib/sourceUnregisterReceipts'
import {
  bulkDeleteBackupSources,
  parseBackupSourceDeleteError,
  SOURCE_DEREGISTER_CONFIRMATION,
  SOURCE_FORCE_DEREGISTER_CONFIRMATION,
  type BackupSourceDeleteReason,
  type BackupSourceDeleteResult,
} from '../lib/sourceApi'
import {
  notifyUnregisterFailureBatch,
  openUnregisterFailureDetails,
  previousUnregisterFailureDetails,
  unregisterFailureBannerText,
  unregisterFailureToErrorDetails,
  unregisterSyncFailuresBySource,
} from '../lib/unregisterFailureDetails'
import { useBackupSourceUnregisterPreflight } from '../composables/useBackupSourceUnregisterPreflight'
import { useUnregisterFailureHistory } from '../composables/useUnregisterFailureHistory'
import './backupSourceFlowActionDialog.css'

const props = defineProps<{
  modelValue: boolean
  sourceIds: string[]
  sources?: BackupSourceUnregisterDisplayRow[]
  showSnapshots?: boolean
  previousFailureDetails?: ErrorDetailsPayload | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'deleted', payload: {
    result: string
    warnings: Array<Record<string, unknown>>
    pending_removals: BackupSourceDeleteResult['pending_removals']
    task_id?: number
    task_uuid?: string
    task_ids?: number[]
    task_uuids?: string[]
    group_uuid?: string
    tasks?: BackupSourceDeleteResult['tasks']
    rejected?: BackupSourceDeleteResult['rejected']
    accepted?: boolean
  }): void
  (e: 'conflict', payload: { sourceIds: string[] }): void
}>()

const { t } = useI18n()
const advancedExpanded = ref(false)
const force = ref(false)
const loading = ref(false)
const submitErrorReasons = ref<BackupSourceDeleteReason[]>([])
const lastFailureDetails = ref<ErrorDetailsPayload | null>(null)
const confirmText = ref('')
const frozenSourceIds = ref<string[]>([])
const frozenSources = ref<BackupSourceUnregisterDisplayRow[]>([])
const confirmationKeyword = computed(() => force.value
  ? SOURCE_FORCE_DEREGISTER_CONFIRMATION
  : SOURCE_DEREGISTER_CONFIRMATION)

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})
const dialogSourceIds = computed(() => frozenSourceIds.value)
const dialogSources = computed(() => frozenSources.value)
const { preflight, preflightLoading, offlineRetryPending, preflightError, capabilityCheck, backgroundCheck, loadPreflight, resetPreflight } =
  useBackupSourceUnregisterPreflight({
    sourceIds: () => dialogSourceIds.value,
    force: () => force.value,
    onLoaded: () => { submitErrorReasons.value = [] },
  })

const title = computed(() =>
  dialogSourceIds.value.length > 1
    ? t('protection.backupsPage.titleDeleteSource')
    : t('protection.backupsPage.titleDeleteSourceSingle'),
)

const displayRisks = computed(() => mergeUnregisterSubmitRisks(preflight.value, submitErrorReasons.value))

const {
  details: historicalFailure,
  loading: failureHistoryLoading,
  failed: failureHistoryFailed,
  reload: reloadFailureHistory,
} = useUnregisterFailureHistory(t, visible, dialogSourceIds, sourceLabel)

const activePreviousFailure = computed(() =>
  lastFailureDetails.value || historicalFailure.value
  || ((failureHistoryLoading.value || failureHistoryFailed.value
    || !props.previousFailureDetails?.taskUuid && !props.previousFailureDetails?.relatedTasks?.length)
    ? props.previousFailureDetails : null)
  || null,
)

const previousFailureTitle = computed(() =>
  activePreviousFailure.value?.title
  || t('protection.backupsPage.unregisterPreviousFailureTitle'),
)

const previousFailureSummary = computed(() =>
  unregisterFailureBannerText(activePreviousFailure.value),
)

const unresolvedSubmission = computed(() => hasUnresolvedUnregister(dialogSourceIds.value))

const deleteDisabled = computed(() => {
  if (unresolvedSubmission.value) return true
  if (loading.value || preflightLoading.value) return true
  if (preflightError.value || !preflight.value) return true
  if (preflight.value?.delete_disabled) return true
  if (confirmText.value !== confirmationKeyword.value) return true
  return false
})

function resetDialogState() {
  advancedExpanded.value = false
  resetPreflight()
  force.value = false
  confirmText.value = ''
  submitErrorReasons.value = []
  lastFailureDetails.value = null
}

function sourceLabel(sourceId: string) {
  return dialogSources.value.find((row) => row.id === sourceId)?.name || sourceId
}

function viewPreviousFailure() {
  if (!activePreviousFailure.value) return
  openUnregisterFailureDetails(activePreviousFailure.value)
}

watch(
  () => [props.modelValue, props.sourceIds.join(',')] as const,
  ([open]) => {
    if (!open) {
      resetDialogState()
      return
    }
    if (loading.value) return
    frozenSourceIds.value = [...props.sourceIds]
    frozenSources.value = (props.sources || []).map(source => ({ ...source }))
    resetDialogState()
    void loadPreflight()
  },
  { immediate: true },
)

watch(force, () => {
  if (!props.modelValue) return
  confirmText.value = ''
  void loadPreflight()
})

function close() {
  if (loading.value) return
  visible.value = false
}

async function confirmDelete() {
  if (deleteDisabled.value || !dialogSourceIds.value.length) return
  const sourceIds = [...dialogSourceIds.value]
  const forceDelete = force.value
  const confirmation = confirmText.value
  loading.value = true
  try {
    const result = await submitWithUnregisterReceipt(sourceIds, key =>
      bulkDeleteBackupSources(sourceIds, forceDelete, confirmation, key),
    )
    if (!result) {
      visible.value = false
      return
    }
    submitErrorReasons.value = []
    lastFailureDetails.value = null
    visible.value = false
    emit('deleted', {
      result: result.result,
      warnings: result.warnings || [],
      pending_removals: result.pending_removals || [],
      task_id: result.task_id,
      task_uuid: result.task_uuid,
      task_ids: result.task_ids,
      task_uuids: result.task_uuids,
      group_uuid: result.group_uuid,
      tasks: result.tasks,
      rejected: result.rejected,
      accepted: Boolean(result.accepted),
    })
  } catch (err: unknown) {
    if (toApiError(err).errorCode === 'BACKUP.ALREADY_RUNNING') {
      emit('conflict', { sourceIds })
    }
    const parsed = parseBackupSourceDeleteError(err)
    submitErrorReasons.value = parsed.reasons
    const failuresBySourceMap = unregisterSyncFailuresBySource({
      t,
      sourceIds,
      sourceName: sourceLabel,
      apiError: err,
    })
    const failuresBySource = Object.fromEntries(failuresBySourceMap)
    const primaryId = sourceIds[0]
    const details = previousUnregisterFailureDetails(
      t,
      sourceIds.flatMap((sourceId) => {
        const item = failuresBySource[sourceId]
        return item ? [item] : []
      }),
    ) || (primaryId ? failuresBySource[primaryId] : undefined)
      || unregisterFailureToErrorDetails({ t, apiError: err })
    lastFailureDetails.value = details
    notifyUnregisterFailureBatch({
      t,
      items: sourceIds.map((sourceId) => ({
        sourceId,
        sourceName: sourceLabel(sourceId),
        details: failuresBySource[sourceId],
      })),
      dedupeKey: `unregister-api-failure:${sourceIds.join(',')}`,
    })
    void loadPreflight()
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    class="hfl-flow-action-dialog hfl-flow-action-dialog--delete"
    align-center
    :close-on-click-modal="!loading"
    :close-on-press-escape="!loading"
    @close="close"
  >
    <p
      v-if="unresolvedSubmission && !loading"
      class="mb-3 text-sm"
      role="status"
    >
      {{ t('protection.backupsPage.unregisterReceiptUnresolved') }}
    </p>
    <BackupSourceUnregisterDialogBody
      v-model:expanded="advancedExpanded"
      v-model:force="force"
      v-model:confirm-text="confirmText"
      :source-ids="dialogSourceIds"
      :sources="dialogSources"
      :show-snapshots="showSnapshots === true"
      :preflight="preflight"
      :display-risks="displayRisks"
      :preflight-loading="preflightLoading"
      :preflight-error="preflightError"
      :capability-check="capabilityCheck"
      :background-check="backgroundCheck"
      :loading="loading"
      :previous-failure-loading="failureHistoryLoading"
      :previous-failure-error="failureHistoryFailed"
      :previous-failure-title="previousFailureTitle"
      :previous-failure-summary="previousFailureSummary"
      :previous-failure-clickable="Boolean(activePreviousFailure)"
      @reload-previous-failure="reloadFailureHistory"
      @retry-preflight="loadPreflight"
      @view-previous-failure="viewPreviousFailure"
      @confirm="confirmDelete"
    />

    <template #footer>
      <ElButton
        :disabled="loading"
        @click="close"
      >
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton
        type="danger"
        :loading="loading || offlineRetryPending"
        :disabled="deleteDisabled"
        @click="confirmDelete"
      >
        {{ t('protection.backupsPage.btnConfirmUnregisterSource') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
