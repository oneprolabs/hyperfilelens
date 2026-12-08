<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { RefreshCw } from 'lucide-vue-next'
import { safeErrorDetailText } from '../lib/errors/details'
import DetailWarningNotice from './DetailWarningNotice.vue'

const props = defineProps<{
  status?: string
  refreshing: boolean
  error?: string
  lastSuccess: string
}>()
defineEmits<{ refresh: [] }>()
const { t } = useI18n()
const statusLabel = computed(() => props.refreshing
  ? t('repositoriesPage.usageRefreshPending')
  : props.status === 'success'
    ? t('repositoriesPage.usageMeasurementSuccess')
    : props.status === 'failed'
      ? t('repositoriesPage.usageMeasurementFailed')
      : t('repositoriesPage.usageMeasurementPending'))
const statusType = computed(() => props.refreshing ? 'info'
  : props.status === 'success' ? 'success' : props.status === 'failed' ? 'danger' : 'info')
const failureLocaleKeys: Record<string, string> = {
  'Repository owner is unavailable.': 'repositoriesPage.usageOwnerUnavailable',
  'Unable to read repository usage.': 'repositoriesPage.usageReadFailed',
  'Repository is not ready for metrics collection.': 'repositoriesPage.usageRepositoryNotReady',
  'repo.status failed': 'repositoriesPage.usageProbeFailed',
}
const failureReason = computed(() => {
  const error = props.error?.trim() || ''
  const key = failureLocaleKeys[error]
  return key ? t(key) : safeErrorDetailText(error) || t('repositoriesPage.usageRefreshFailed')
})
</script>

<template>
  <section class="hfl-detail-section">
    <h4 class="hfl-detail-section__title repository-usage-section__title">
      {{ t('repositoriesPage.detailFieldRepositoryUsage') }}
      <ElButton
        type="primary"
        plain
        size="small"
        :loading="refreshing"
        :disabled="refreshing"
        @click="$emit('refresh')"
      >
        <RefreshCw :size="14" />
        {{ refreshing ? t('repositoriesPage.usageRefreshPending') : t('repositoriesPage.refreshUsage') }}
      </ElButton>
    </h4>
    <DetailWarningNotice
      v-if="!refreshing && (status === 'failed' || error)"
      :title="failureReason"
      :description="t('repositoriesPage.usageRefreshFailedHelp')"
    />
    <div class="hfl-detail-grid">
      <slot />
      <div class="hfl-detail-row">
        <span class="hfl-detail-row__label">{{ t('repositoriesPage.usageLastUpdated') }}</span>
        <span class="hfl-detail-row__value">{{ lastSuccess }}</span>
      </div>
      <div class="hfl-detail-row">
        <span class="hfl-detail-row__label">{{ t('repositoriesPage.usageMeasurementStatus') }}</span>
        <span class="hfl-detail-row__value">
          <ElTag
            :type="statusType"
            size="small"
            effect="light"
          >{{ statusLabel }}</ElTag>
        </span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.repository-usage-section__title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.repository-usage-section__title .el-button {
  margin-left: auto;
}
</style>
