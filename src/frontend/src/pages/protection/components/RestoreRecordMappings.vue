<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowRight, Camera, File, Folder, FolderOpen } from 'lucide-vue-next'
import TaskStatusTag from '../../../components/TaskStatusTag.vue'
import type { RestoreRecord } from '../../../lib/restoreApi'
import { restoreRecordConflictPolicyLabel, restoreRecordItemDetail, restoreRecordMappingGroups, restoreRecordRemediationItems } from './restoreRecordDisplay'

const props = defineProps<{ record: RestoreRecord; sourceEndpoint?: string; targetEndpoint?: string; status?: string }>()
const { t } = useI18n()

function endpoint(type: string, id: number | null, label?: string) {
  if (!id) return ''
  const kind = type === 'nas' ? t('protection.backupsPage.flowRestoreTaskNas') : t('protection.backupsPage.flowRestoreTaskHost')
  return label || `${kind} #${id}`
}

const sourceLabel = computed(() => endpoint(props.record.source_type, props.record.source_ref_id, props.sourceEndpoint))
const targetLabel = computed(() => endpoint(props.record.target_type, props.record.target_ref_id, props.targetEndpoint))
const recordTargetPath = computed(() => props.record.target_display_path || props.record.target_path)
const hasSnapshotParent = computed(() => props.record.scope === 'snapshot' && Boolean(props.record.source_snapshot_id || props.record.source_snapshot_uid))
const cards = computed(() => {
  const groups = restoreRecordMappingGroups(props.record).map(({ item, sourcePaths, targetPath, targetIsFile }) => ({
    key: String(item.id), snapshot: false, status: item.status,
    paths: sourcePaths.map(path => ({ key: path.key, text: path.sourcePath, icon: path.sourceKind === 'file' ? File : Folder })),
    targetPath, targetIcon: targetIsFile ? File : FolderOpen, detail: restoreRecordItemDetail(t, item),
    policyOverride: item.conflict_mode === props.record.conflict_mode ? '' : restoreRecordConflictPolicyLabel(t, item.conflict_mode),
  }))
  if (!hasSnapshotParent.value) {
    if (groups.length || !recordTargetPath.value) return groups
    return [{
      key: 'destination', snapshot: false, status: props.status || props.record.task_summary?.status,
      paths: [], targetPath: recordTargetPath.value, targetIcon: FolderOpen, detail: null, policyOverride: '',
    }]
  }
  return [{
    key: 'snapshot', snapshot: true, status: props.status || props.record.task_summary?.status,
    paths: [{ key: 'snapshot', text: t('protection.backupsPage.recoveryWholeSnapshot'), icon: Camera }],
    targetPath: recordTargetPath.value, targetIcon: FolderOpen, detail: null, policyOverride: '',
  }, ...groups]
})
</script>

<template>
  <ul
    v-if="cards.length"
    class="restore-record-mappings"
    :aria-label="t('protection.backupsPage.flowRestoreTaskPaths')"
  >
    <li
      v-for="card in cards"
      :key="card.key"
      class="restore-record-structure-entry"
      :class="{ 'restore-record-structure-entry--child': hasSnapshotParent && !card.snapshot }"
    >
      <div class="restore-record-mapping" :class="{ 'restore-record-mapping--snapshot': card.snapshot }">
        <div class="restore-record-mapping__side">
          <span class="restore-record-mapping__label">{{ t('protection.backupsPage.flowRestoreRecordSource') }}</span>
          <div class="restore-record-mapping__content">
            <div
              v-for="path in card.paths"
              :key="path.key"
              class="restore-record-mapping__path"
            >
              <component :is="path.icon" :size="14" aria-hidden="true" />
              <span :class="{ 'hfl-table-cell-mono': !card.snapshot }">{{ path.text }}</span>
            </div>
            <span v-if="!card.paths.length" class="hfl-empty-mark">—</span>
            <span v-if="sourceLabel" class="restore-record-mapping__endpoint-meta">{{ sourceLabel }}</span>
          </div>
        </div>
        <span class="create-recovery-plan-mapping__arrow" aria-hidden="true"><ArrowRight :size="14" /></span>
        <div class="restore-record-mapping__side restore-record-mapping__side--target">
          <span class="restore-record-mapping__label">{{ t('protection.backupsPage.flowRestoreRecordDestination') }}</span>
          <div class="restore-record-mapping__content">
            <div v-if="card.targetPath" class="restore-record-mapping__path">
              <component :is="card.targetIcon" :size="14" aria-hidden="true" />
              <span class="hfl-table-cell-mono">{{ card.targetPath }}</span>
            </div>
            <span v-else class="hfl-empty-mark">—</span>
            <span v-if="targetLabel" class="restore-record-mapping__endpoint-meta">{{ targetLabel }}</span>
            <span v-if="card.policyOverride" class="restore-record-mapping__endpoint-meta restore-record-mapping__policy">
              {{ t('protection.backupsPage.recoveryConflictPolicyCol') }}: {{ card.policyOverride }}
            </span>
          </div>
        </div>
        <div class="restore-record-mapping__status">
          <TaskStatusTag v-if="card.status" :status="card.status" />
          <ElTag v-else type="info" size="small">
            {{ t('protection.backupsPage.flowRestoreRecordStatusUnknown') }}
          </ElTag>
        </div>
        <p
          v-if="card.status === 'skipped' && card.detail?.message"
          class="restore-record-mapping__skip-note"
        >
          {{ card.detail.message }}
        </p>
      </div>
      <div
        v-if="card.detail && card.status !== 'skipped'"
        class="restore-record-structure-entry__error"
      >
        <code v-if="card.detail.code" class="restore-record-structure-entry__error-code">[{{ card.detail.code }}]</code>
        <span v-if="card.detail.message" class="restore-record-structure-entry__error-message">{{ card.detail.message }}</span>
        <ol v-if="card.detail.remediation" class="restore-record-structure-entry__remediation">
          <li v-for="step in restoreRecordRemediationItems(card.detail.remediation)" :key="step">
            {{ step }}
          </li>
        </ol>
      </div>
    </li>
  </ul>
  <p v-else class="restore-record-mapping__endpoint-meta">
    {{ t('protection.backupsPage.flowRestoreRecordMappingsEmpty') }}
  </p>
</template>

<style scoped>
.restore-record-mappings {
  container-type: inline-size;
  display: grid;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.restore-record-structure-entry { display: grid; min-width: 0; gap: 4px; }
.restore-record-structure-entry--child { margin-inline-start: 10px; padding-inline-start: 12px; border-inline-start: 1px solid var(--el-border-color); }
.restore-record-mapping {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 14px minmax(0, 1fr) clamp(5.5rem, 12cqi, 8rem);
  align-items: start;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: var(--el-bg-color);
}
.restore-record-mapping--snapshot {
  border-color: color-mix(in srgb, var(--color-primary) 24%, var(--el-border-color-lighter));
  background: color-mix(in srgb, var(--color-primary) 5%, var(--el-bg-color));
}
.restore-record-mapping__side, .restore-record-mapping__content { display: grid; min-width: 0; gap: 3px; }
.restore-record-mapping__side--target { border-inline-start: 1px solid var(--el-border-color-lighter); padding-inline-start: 8px; }
.restore-record-mapping__label { color: var(--el-text-color-secondary); font-size: 11px; font-weight: 700; }
.restore-record-mapping__path { display: flex; gap: 4px; align-items: flex-start; font-size: 12px; }
.restore-record-mapping__path svg { flex: none; margin-top: 2px; color: var(--el-color-warning); }
.restore-record-mapping__path span { min-width: 0; white-space: normal; overflow-wrap: anywhere; }
.restore-record-mapping__endpoint-meta { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; overflow-wrap: anywhere; }
.restore-record-mapping__status {
  min-width: 0;
  text-align: end;
}

.create-recovery-plan-mapping__arrow { margin-top: 2px; color: var(--el-text-color-secondary); }
.restore-record-structure-entry__error {
  display: grid;
  gap: 3px;
  margin: 0 8px;
  padding: 7px 8px;
  border: 1px solid color-mix(in srgb, var(--color-error-text) 24%, transparent);
  border-radius: 6px;
  color: var(--color-error-text);
  background: color-mix(in srgb, var(--color-error-text) 8%, transparent);
  font-size: 12px;
  line-height: 1.45;
}
.restore-record-structure-entry__error-code { font-weight: 600; overflow-wrap: anywhere; }
.restore-record-structure-entry__error-message { white-space: pre-wrap; overflow-wrap: anywhere; }
.restore-record-structure-entry__remediation { margin: 5px 0 0 18px; padding: 0; overflow-wrap: anywhere; list-style: decimal; }
.restore-record-mapping__skip-note {
  grid-column: 1 / -1;
  margin: 0;
  padding-top: 6px;
  border-top: 1px solid var(--el-border-color-lighter);
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
@container (max-width: 460px) {
  .restore-record-mapping { grid-template-columns: minmax(0, 1fr); }
  .create-recovery-plan-mapping__arrow { justify-self: start; transform: rotate(90deg); }
  .restore-record-mapping__side--target { border-inline-start: 0; border-top: 1px solid var(--el-border-color-lighter); padding: 6px 0 0; }
  .restore-record-mapping__status {
    justify-self: start;
    text-align: start;
  }
}
</style>
