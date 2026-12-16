<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { restoreRecordConflictPolicyLabel, restoreRecordOutcomeMetricParts, restoreRecordSnapshotLabel } from './restoreRecordDisplay'
import { taskRestoreMeasurements, useTaskRestoreSummary } from './useTaskRestoreSummary'
import RestoreRecordMappings from './RestoreRecordMappings.vue'

const props = defineProps<{ taskUuid: string; status: string }>()
const { t } = useI18n()
const { record, transfer, loading, metricsLoading } = useTaskRestoreSummary(() => props.taskUuid, () => props.status)
const outcomes = computed(() => record.value ? restoreRecordOutcomeMetricParts(t, record.value) : [])
const conflictPolicy = computed(() => restoreRecordConflictPolicyLabel(t, record.value?.conflict_mode))
const measurements = computed(() => taskRestoreMeasurements(transfer.value))
</script>

<template>
  <div class="hfl-task-restore-summary" :aria-busy="loading || metricsLoading">
    <p v-if="loading" class="hfl-task-restore-summary__muted" role="status">{{ t('common.loading') }}</p>
    <p v-else-if="!record" class="hfl-task-restore-summary__muted">
      {{ t('protection.backupsPage.flowRestoreTaskDetailsUnavailable') }}
    </p>
    <template v-else>
      <div class="hfl-task-restore-summary__overview">
        <p v-for="outcome in outcomes" :key="outcome" class="hfl-task-restore-summary__outcome">{{ outcome }}</p>
        <div class="hfl-task-restore-summary__metadata">
          <p v-if="record.source_snapshot_id || record.source_snapshot_uid" class="hfl-task-restore-summary__snapshot">
            <span>{{ t('protection.backupsPage.flowRestoreSearchSnapshotId') }}</span>
            <code>{{ restoreRecordSnapshotLabel(record) }}</code>
          </p>
          <p v-if="metricsLoading" role="status">{{ t('common.loading') }}</p>
          <p v-else-if="!measurements.files && !measurements.bytes">
            {{ t('protection.backupsPage.flowRestoreRecordMetricsUnavailable') }}
          </p>
          <p v-if="measurements.files">{{ t('protection.backupsPage.flowRestoreTaskFileCount', { count: measurements.files }) }}</p>
          <p v-if="measurements.bytes">{{ t('protection.backupsPage.flowRestoreRecordRestoredCapacity', { size: measurements.bytes }) }}</p>
          <p v-if="conflictPolicy" class="hfl-task-restore-summary__policy">
            {{ t('protection.backupsPage.recoveryConflictPolicyCol') }}: {{ conflictPolicy }}
          </p>
        </div>
      </div>
      <RestoreRecordMappings :record="record" :status="status" />
    </template>
  </div>
</template>

<style scoped>
.hfl-task-restore-summary {
  display: grid;
  gap: 10px;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.hfl-task-restore-summary p {
  margin: 0;
}

.hfl-task-restore-summary__muted {
  color: var(--el-text-color-secondary);
}

.hfl-task-restore-summary__overview {
  display: grid;
  gap: 4px;
  min-width: 0;
  padding: 8px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: var(--el-bg-color);
}

.hfl-task-restore-summary__outcome {
  color: var(--el-text-color-primary);
  font-weight: 600;
}

.hfl-task-restore-summary__metadata,
.hfl-task-restore-summary__snapshot {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 12px;
  color: var(--el-text-color-secondary);
}

.hfl-task-restore-summary__snapshot {
  column-gap: 6px;
}
</style>
