<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElAlert, ElButton, ElTable, ElTableColumn, ElTag } from 'element-plus'
import AgentPlatformBrandIcon from './agent-deploy/AgentPlatformBrandIcon.vue'
import DangerForceOption from './DangerForceOption.vue'
import DangerAdvancedOptions from './DangerAdvancedOptions.vue'
import ExactKeywordConfirmInput from './ExactKeywordConfirmInput.vue'
import {
  AGENT_CAPABILITIES_NOT_READY,
  AGENT_OFFLINE,
  isTransientUnregisterBlocker,
  type UnregisterBackgroundCheck,
  type UnregisterCapabilityCheck,
} from '../composables/useBackupSourceUnregisterPreflight'
import {
  buildUnregisterImpactItems,
  unregisterReasonLabel,
  type BackupSourceUnregisterDisplayRow,
} from '../lib/backupSourceUnregisterDialog'
import {
  SOURCE_DEREGISTER_CONFIRMATION,
  SOURCE_FORCE_DEREGISTER_CONFIRMATION,
  type BackupSourceDeletePreflight,
  type BackupSourceDeleteReason,
} from '../lib/sourceApi'
import { nasMountProtocolIcon } from '../lib/resourceIcons'
import { backupSourceTypeIcon, backupSourceTypeIconClass, type BackupSourceType } from '../lib/sourceTypeIcons'
import type { EnrollmentOs } from '../lib/nodeApi'
import './backupSourceFlowActionDialog.css'

const props = withDefaults(defineProps<{
  sourceIds: string[]
  sources?: BackupSourceUnregisterDisplayRow[]
  showSnapshots?: boolean
  isStep3?: boolean
  preflight: BackupSourceDeletePreflight | null
  displayRisks?: BackupSourceDeleteReason[]
  preflightLoading?: boolean
  preflightError?: boolean
  capabilityCheck?: UnregisterCapabilityCheck | null
  backgroundCheck?: UnregisterBackgroundCheck | null
  loading?: boolean
  previousFailureTitle?: string
  previousFailureSummary?: string
  previousFailureClickable?: boolean
  previousFailureLoading?: boolean
  previousFailureError?: boolean
}>(), {
  sources: () => [],
  showSnapshots: true,
  isStep3: false,
  displayRisks: () => [],
  preflightLoading: false,
  preflightError: false,
  capabilityCheck: null,
  backgroundCheck: null,
  loading: false,
  previousFailureTitle: '',
  previousFailureSummary: '',
  previousFailureClickable: false,
  previousFailureLoading: false,
  previousFailureError: false,
})

const expanded = defineModel<boolean>('expanded', { default: false })
const force = defineModel<boolean>('force', { default: false })
const confirmText = defineModel<string>('confirmText', { default: '' })

const emit = defineEmits<{
  (e: 'confirm'): void
  (e: 'retry-preflight'): void
  (e: 'view-previous-failure'): void
  (e: 'reload-previous-failure'): void
}>()

const { t } = useI18n()

const hasAgentSources = computed(() => props.sourceIds.some((id) => id.startsWith('agent:')))
const hasNasSources = computed(() => props.sourceIds.some((id) => id.startsWith('nas:')))

const deleteSourceCountLabel = computed(() =>
  props.sourceIds.length === 1
    ? t('protection.backupsPage.deleteSelectedSourceSingular', { n: props.sourceIds.length })
    : t('protection.backupsPage.deleteSelectedSourcePlural', { n: props.sourceIds.length }),
)

const impactItems = computed(() =>
  buildUnregisterImpactItems(t, {
    hasAgent: hasAgentSources.value,
    hasNas: hasNasSources.value,
    isStep3: props.isStep3,
  }),
)

const displaySources = computed<BackupSourceUnregisterDisplayRow[]>(() => {
  const sourceById = new Map((props.sources || []).map((row) => [row.id, row]))
  return props.sourceIds.map((id) => {
    const source = sourceById.get(id)
    if (source) return source
    return {
      id,
      name: id,
      type: id.startsWith('agent:') ? 'Host' : id.startsWith('nas:') ? 'NAS' : '',
      statusLabel: '—',
      statusTag: 'info',
      registeredAt: '—',
      snapshotCount: '—',
    }
  })
})

function sourceTypeKind(row: BackupSourceUnregisterDisplayRow): BackupSourceType {
  if (row.sourceType) return row.sourceType
  return row.id.startsWith('nas:') ? 'nas' : 'host'
}

function sourceTypeText(row: BackupSourceUnregisterDisplayRow) {
  if (row.type) return row.type
  return sourceTypeKind(row) === 'host'
    ? t('protection.backupsPage.sourceTypeHost')
    : t('protection.backupsPage.sourceTypeNas')
}

const displayRisks = computed(() => {
  if (props.displayRisks?.length) return props.displayRisks
  return props.preflight?.risks || []
})

const blockingReasons = computed(() => (props.preflight?.blocking || []).filter((reason) => {
  if (props.capabilityCheck && reason.code === AGENT_CAPABILITIES_NOT_READY) return false
  if (props.backgroundCheck && isTransientUnregisterBlocker(reason)) return false
  return true
}))
const showBlockingHint = computed(() => force.value || blockingReasons.value.some(
  reason => reason.code !== AGENT_OFFLINE
    && reason.code !== AGENT_CAPABILITIES_NOT_READY
    && !isTransientUnregisterBlocker(reason),
))

function reasonLabel(reason: Parameters<typeof unregisterReasonLabel>[0]) {
  return unregisterReasonLabel(reason, t)
}

function blockingReasonLabel(reason: BackupSourceDeleteReason) {
  if (!force.value && reason.code === AGENT_CAPABILITIES_NOT_READY) {
    const reportedName = reason.source_name?.trim()
    const displayName = props.sources.find(source => source.id === reason.source_id)?.name.trim()
    const name = [reportedName, displayName].find(candidate => candidate && candidate !== reason.source_id)
    return name
      ? t('protection.backupsPage.deleteAgentUninstallUnverifiedNamed', { name })
      : t('protection.backupsPage.deleteAgentUninstallUnverified')
  }
  if (!force.value && reason.code === AGENT_OFFLINE) {
    const name = reason.source_name || props.sources.find(source => source.id === reason.source_id)?.name
      || reason.source_id || ''
    return name
      ? t('protection.backupsPage.deleteAgentUnreachableNamed', { name })
      : t('protection.backupsPage.deleteAgentUnreachable')
  }
  return reasonLabel(reason)
}
</script>

<template>
  <div class="hfl-flow-action-dialog__body">
    <div
      class="hfl-flow-action-dialog__summary"
      role="region"
    >
      <ul class="hfl-flow-action-dialog__summary-list">
        <li class="hfl-flow-action-dialog__summary-list-lead">
          {{ t('protection.backupsPage.msgDeleteSourceLead', { sources: deleteSourceCountLabel }) }}
        </li>
        <li
          v-for="item in impactItems"
          :key="item"
        >
          {{ item }}
        </li>
      </ul>
    </div>

    <div class="hfl-flow-action-dialog__extras">
      <ElAlert
        v-if="previousFailureLoading || previousFailureError"
        :type="previousFailureError ? 'warning' : 'info'"
        :closable="false"
        :title="t(previousFailureError
          ? 'protection.backupsPage.sourceFailureDetailsLoadFailed'
          : 'protection.backupsPage.sourceFailureDetailsLoading')"
      >
        <ElButton
          v-if="previousFailureError"
          type="primary"
          link
          @click="emit('reload-previous-failure')"
        >
          {{ t('protection.backupsPage.sourceFailureDetailsReload') }}
        </ElButton>
      </ElAlert>
      <ElAlert
        v-if="previousFailureSummary"
        class="hfl-flow-action-dialog__previous-failure"
        type="error"
        :closable="false"
        show-icon
      >
        <template #title>
          {{ previousFailureTitle || t('protection.backupsPage.unregisterPreviousFailureTitle') }}
        </template>
        <div class="hfl-flow-action-dialog__previous-failure-content">
          <span>{{ previousFailureSummary }}</span>
          <ElButton
            v-if="previousFailureClickable"
            type="primary"
            link
            :disabled="loading"
            @click="emit('view-previous-failure')"
          >
            {{ t('protection.backupsPage.unregisterPreviousFailureViewDetails') }}
          </ElButton>
        </div>
      </ElAlert>

      <section class="hfl-flow-action-dialog__section">
        <h3 class="hfl-flow-action-dialog__section-title hfl-flow-action-dialog__section-title--plain">
          {{ t('protection.backupsPage.deleteSourceListTitle') }}
        </h3>
        <ElTable
          v-table-overflow-title
          :data="displaySources"
          size="small"
          class="hfl-flow-action-dialog__table hfl-dialog-resource-table hfl-table"
          max-height="260"
        >
          <ElTableColumn
            :label="t('protection.backupsPage.colBackupSource')"
            min-width="210"
          >
            <template #default="{ row }">
              <div class="hfl-flow-action-dialog__source-cell">
                <span class="hfl-flow-action-dialog__source-name">{{ row.name }}</span>
                <span class="hfl-flow-action-dialog__source-meta-row">
                  <span
                    class="backup-source-type-tag hfl-table-no-tooltip"
                    :class="`backup-source-type-tag--${sourceTypeKind(row)}`"
                  >
                    <component
                      :is="backupSourceTypeIcon(sourceTypeKind(row))"
                      :size="12"
                      :class="backupSourceTypeIconClass(sourceTypeKind(row))"
                    />
                    <span>{{ sourceTypeText(row) }}</span>
                  </span>
                  <span
                    v-if="sourceTypeKind(row) === 'host' && row.platform"
                    class="source-os-cell__icon-wrap hfl-flow-action-dialog__source-trait"
                  >
                    <AgentPlatformBrandIcon :os="row.platform as EnrollmentOs" />
                  </span>
                  <span
                    v-else-if="sourceTypeKind(row) === 'nas' && row.protocol"
                    class="repo-protocol-pill repo-protocol-pill--icon-only hfl-flow-action-dialog__source-trait"
                    :class="`repo-protocol-pill--${row.protocol}`"
                  >
                    <component
                      :is="nasMountProtocolIcon(row.protocol)"
                      :size="12"
                      stroke-width="2.25"
                    />
                  </span>
                </span>
              </div>
            </template>
          </ElTableColumn>
          <ElTableColumn
            :label="t('protection.backupsPage.colStatus')"
            width="120"
          >
            <template #default="{ row }">
              <ElTag
                v-if="row.statusLabel && row.statusLabel !== '—'"
                size="small"
                effect="light"
                :type="row.statusTag === 'neutral' ? undefined : (row.statusTag || 'info')"
                :class="{ 'hfl-tag--neutral': row.statusTag === 'neutral' }"
              >
                {{ row.statusLabel }}
              </ElTag>
              <span
                v-else
                class="hfl-empty-mark"
              >—</span>
            </template>
          </ElTableColumn>
          <ElTableColumn
            v-if="showSnapshots"
            :label="t('protection.backupsPage.flowSourceDetailColSnapshotCount')"
            width="112"
            align="right"
          >
            <template #default="{ row }">
              <span
                class="hfl-flow-action-dialog__count tabular-nums"
                :class="{ 'hfl-empty-mark': row.snapshotCount == null }"
              >
                {{ row.snapshotCount ?? '—' }}
              </span>
            </template>
          </ElTableColumn>
          <ElTableColumn
            :label="t('protection.backupsPage.colRegistered')"
            width="150"
          >
            <template #default="{ row }">
              <span
                class="hfl-table-cell-time"
                :class="{ 'hfl-empty-mark': !row.registeredAt || row.registeredAt === '—' }"
              >
                {{ row.registeredAt || '—' }}
              </span>
            </template>
          </ElTableColumn>
        </ElTable>
      </section>

      <ElAlert
        v-if="capabilityCheck"
        :type="capabilityCheck === 'checking' ? 'info' : 'warning'"
        :closable="false"
        show-icon
      >
        <div class="hfl-flow-action-dialog__preflight-error-content">
          <span>{{ t(capabilityCheck === 'checking'
            ? 'protection.backupsPage.deleteAgentCheckPending'
            : 'protection.backupsPage.deleteAgentCheckTimedOut') }}</span>
          <ElButton
            v-if="capabilityCheck === 'timed-out'"
            type="primary"
            link
            :disabled="loading || preflightLoading"
            @click="emit('retry-preflight')"
          >
            {{ t('protection.backupsPage.deleteAgentCheckAgain') }}
          </ElButton>
        </div>
      </ElAlert>
      <ElAlert
        v-if="backgroundCheck"
        :type="backgroundCheck === 'checking' ? 'info' : 'warning'"
        :closable="false"
        show-icon
      >
        <div class="hfl-flow-action-dialog__preflight-error-content">
          <span>{{ t(backgroundCheck === 'checking'
            ? 'protection.backupsPage.deleteBackgroundCheckPending'
            : 'protection.backupsPage.deleteBackgroundCheckTimedOut') }}</span>
          <ElButton
            v-if="backgroundCheck === 'timed-out'"
            type="primary"
            link
            :disabled="loading || preflightLoading"
            @click="emit('retry-preflight')"
          >
            {{ t('protection.backupsPage.deleteAgentCheckAgain') }}
          </ElButton>
        </div>
      </ElAlert>

      <div
        v-if="blockingReasons.length"
        class="hfl-flow-action-dialog__risks"
      >
        <p class="hfl-flow-action-dialog__risks-title">
          {{ t('protection.backupsPage.deleteBlockingTitle') }}
        </p>
        <ul>
          <li
            v-for="(row, idx) in blockingReasons"
            :key="`b-${idx}`"
          >
            {{ blockingReasonLabel(row) }}
          </li>
        </ul>
        <p
          v-if="showBlockingHint"
          class="hfl-flow-action-dialog__risks-hint"
        >
          {{ blockingReasons.some(reason => reason.code === 'snapshot_in_use')
            ? t('ops.task.failureDetails.suggestion.resolve_snapshot_usage')
            : t('protection.backupsPage.deleteBlockingHint') }}
        </p>
      </div>

      <div
        v-if="displayRisks.length"
        class="hfl-flow-action-dialog__risks"
      >
        <p class="hfl-flow-action-dialog__risks-title">
          {{ t('protection.backupsPage.deleteStrictRiskTitle') }}
        </p>
        <ul>
          <li
            v-for="(row, idx) in displayRisks"
            :key="`r-${idx}`"
          >
            {{ reasonLabel(row) }}
          </li>
        </ul>
      </div>

      <ElAlert
        v-if="preflightError"
        class="hfl-flow-action-dialog__preflight-error"
        type="error"
        :closable="false"
        show-icon
      >
        <template #title>
          {{ t('protection.backupsPage.deletePreflightFailedTitle') }}
        </template>
        <div class="hfl-flow-action-dialog__preflight-error-content">
          <span>{{ t('protection.backupsPage.deletePreflightFailedHint') }}</span>
          <ElButton
            type="primary"
            link
            :disabled="loading || preflightLoading"
            @click="emit('retry-preflight')"
          >
            {{ t('common.retry') }}
          </ElButton>
        </div>
      </ElAlert>

      <DangerAdvancedOptions
        v-model:expanded="expanded"
        :enabled="force"
        :enabled-label="t('common.forceDeregisterEnabled')"
      >
        <DangerForceOption
          v-model="force"
          :disabled="loading"
          :label="t('protection.backupsPage.deleteForceLabel')"
          :hint="t('protection.backupsPage.deleteForceHint')"
        />
      </DangerAdvancedOptions>

      <ExactKeywordConfirmInput
        v-model="confirmText"
        class="hfl-flow-action-dialog__confirm"
        :keyword="force ? SOURCE_FORCE_DEREGISTER_CONFIRMATION : SOURCE_DEREGISTER_CONFIRMATION"
        :hint="force
          ? t('protection.backupsPage.deleteForceConfirmTypeKeyword')
          : t('protection.backupsPage.deleteConfirmTypeKeyword')"
        :placeholder="force ? SOURCE_FORCE_DEREGISTER_CONFIRMATION : SOURCE_DEREGISTER_CONFIRMATION"
        :disabled="loading"
        @confirm="emit('confirm')"
      />
    </div>
  </div>
</template>
