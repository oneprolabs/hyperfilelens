<script setup lang="ts">
import { computed, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { CheckCircle2, Copy, RefreshCw, Search, XCircle } from 'lucide-vue-next'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import ModulePage from '../../components/ModulePage.vue'
import OpsStatCard from '../../components/ops/OpsStatCard.vue'
import HflTablePanel from '../../components/HflTablePanel.vue'
import AlertPolicyTypeLabel from '../../components/AlertPolicyTypeLabel.vue'
import { useOpsMenus } from '../../composables/useOpsMenus'
import { useDebouncedAction } from '../../composables/useDebouncedAction'
import { usePageRequestScope } from '../../composables/usePageRequestScope'
import { useResponsiveDrawerWidth } from '../../composables/useResponsiveDrawerWidth'
import { useAlertPolicyLabels } from '../../composables/useAlertPolicyLabels'
import { copyTextToClipboard } from '../../lib/clipboard'
import { formatLocalDateTime } from '../../lib/dateTime'
import { toApiError } from '../../lib/errors/normalizer'
import { alertStatusTagAttrs, lifecycleStatusTagAttrs, severityStatusTagAttrs } from '../../lib/statusTag'
import { listChannelOptions, listLogs, logSummary, type NotificationLog, type NotificationLogSummary } from '../../lib/notificationApi'
import { operationalSearchAliases, taskAlertDisplay } from '../../lib/operationalEventDisplay'

const { t, te } = useI18n()
const opsMenus = useOpsMenus()
const { drawerSize: detailDrawerSize } = useResponsiveDrawerWidth()
const { resourceTypeLabel, policyTypeOptions } = useAlertPolicyLabels()
const { schedule: scheduleFilterSearch, runNow: runFilterSearch, cancel: cancelFilterSearch } =
  useDebouncedAction(() => applyFilters())
// A permission-aware navigation can redirect back to this still-mounted page.
const pageRequests = usePageRequestScope({ abortOnRouteLeave: false })
pageRequests.registerCleanup(cancelFilterSearch)

const logs = ref<NotificationLog[]>([])
const channels = ref<Array<{ id: number; name: string }>>([])
const stats = ref<NotificationLogSummary | null>(null)
const statsLoading = ref(true)
const statsError = ref(false)
const loading = ref(true)
const listError = ref(false)
const selected = ref<NotificationLog | null>(null)
const showDetail = ref(false)
const pagination = reactive({ page: 1, pageSize: 20, count: 0 })
const filters = reactive({
  search: '',
  channel_id: '',
  notification_type: '',
  status: '',
  type: '',
  severity: '',
})
const appliedFilters = shallowRef(filterParams())
const statsStatus = computed(() => statsLoading.value
  ? t('common.loading')
  : statsError.value ? t('errors.generic.loadFailed') : '')
const hasActiveFilters = computed(() => {
  const { search, channel_id, notification_type, status, type, severity } = appliedFilters.value
  return Boolean(search.trim() || channel_id || notification_type || status || type || severity)
})
const emptyDescription = computed(() => (
  listError.value ? t('errors.generic.loadFailed')
    : hasActiveFilters.value ? t('ops.notification.emptyFilteredDeliveries') : t('ops.notification.emptyDeliveries')
))

function formatDate(value?: string) {
  return formatLocalDateTime(value, '—')
}

function responsePreview(row: NotificationLog) {
  return row.errorMessage || row.error_message || '—'
}

function notificationTypeLabel(type?: string | null) {
  if (type === 'firing') return t('ops.notification.logTypeFiring')
  if (type === 'resolved') return t('ops.notification.logTypeResolved')
  return type || t('common.empty')
}

function notificationTypeTagAttrs(type?: string | null) {
  return alertStatusTagAttrs(type)
}

function severityLabel(severity?: string | null) {
  if (!severity) return t('common.empty')
  const key = `ops.alertsCenter.common.${severity}`
  const translated = t(key)
  return translated !== key ? translated : severity
}

function statusDisplayValue(status?: string | null) {
  const normalized = String(status || '').toLowerCase()
  if (normalized === 'sent' || normalized === 'success') return t('ops.notification.statusSuccess')
  if (normalized === 'failed') return t('ops.notification.statusFailed')
  if (normalized === 'pending') return t('ops.notification.statusPending')
  return status || t('common.empty')
}

function channelTypeLabel(type?: string | null) {
  if (!type) return t('common.empty')
  const key = `ops.notification.channelType.${type}`
  return te(key) ? t(key) : type
}

function logAlert(row: NotificationLog) {
  return (row.alert || {}) as Record<string, unknown>
}

function logPolicy(row: NotificationLog) {
  return (row.policy || {}) as Record<string, unknown>
}

function logPolicyName(row: NotificationLog) {
  return String(logPolicy(row).name || '').trim()
}

function logResourceName(row: NotificationLog) {
  return String(logAlert(row).resource_name || '').trim()
}

function logResourceType(row: NotificationLog) {
  return String(logAlert(row).resource_type || '').trim()
}

function logResourceSummary(row: NotificationLog) {
  const name = logResourceName(row)
  const type = resourceTypeLabel(logResourceType(row) || null)
  if (name && type !== t('common.empty') && type !== t('ops.task.emptyMark')) {
    return `${name} · ${type}`
  }
  return name || type
}

function logSeverity(row: NotificationLog) {
  const alert = logAlert(row)
  const policy = logPolicy(row)
  return String(alert.severity || policy.severity || '').trim()
}

function logPolicyTypeValue(row: NotificationLog) {
  return String(logPolicy(row).type || logAlert(row).type || '').trim()
}

function logAlertTitle(row: NotificationLog) {
  const alert = logAlert(row)
  return taskAlertDisplay({ type: String(alert.type || ''), title: String(alert.title || '') }, t).title || t('common.empty')
}

function logChannelName(row: NotificationLog) {
  return String(row.channel?.name || '').trim()
}

function logChannelType(row: NotificationLog) {
  return String(row.channel?.type || '').trim()
}

function hasAlertInfo(row: NotificationLog) {
  return Boolean(logSeverity(row) || logResourceType(row) || logResourceName(row))
}

function hasPolicyInfo(row: NotificationLog) {
  return Boolean(logPolicyName(row) || logPolicyTypeValue(row))
}

function hasChannelInfo(row: NotificationLog) {
  return Boolean(logChannelName(row) || logChannelType(row))
}

async function copyDeliveryId(id: number) {
  try {
    await copyTextToClipboard(String(id))
    ElMessage.success({ message: t('common.copied'), grouping: true })
  } catch {
    ElMessage.error({ message: t('common.copyFailed'), grouping: true })
  }
}

function closeDetail() {
  selected.value = null
}

async function loadChannels() {
  const scope = 'delivery-channels'
  const signal = pageRequests.nextSignal(scope)
  try {
    const res = await listChannelOptions({ page_size: 200 }, { signal })
    if (!pageRequests.isCurrentSignal(scope, signal)) return
    channels.value = res.results.map((c) => ({ id: c.id, name: c.name }))
  } catch {
    if (pageRequests.isCurrentSignal(scope, signal)) channels.value = []
  } finally {
    pageRequests.releaseSignal(scope, signal)
  }
}

function filterParams() {
  return {
    ...filters,
    search_aliases: JSON.stringify(operationalSearchAliases(filters.search, t, 'alert')),
  }
}

async function loadList() {
  const scope = 'delivery-list'
  const signal = pageRequests.nextSignal(scope)
  loading.value = true
  listError.value = false
  const params = {
    ...appliedFilters.value,
    page: pagination.page,
    page_size: pagination.pageSize,
  }
  try {
    const result = await listLogs(params, { signal }).catch((error: unknown) => {
      if (params.page === 1 || !pageRequests.isCurrentSignal(scope, signal) || toApiError(error).status !== 404) {
        throw error
      }
      // The last page can disappear when records are removed. Retry once without changing filters.
      pagination.page = 1
      return listLogs({ ...params, page: 1 }, { signal })
    })
    if (!pageRequests.isCurrentSignal(scope, signal)) return
    logs.value = result.results
    pagination.count = result.count
  } catch (error) {
    if (!pageRequests.isCurrentSignal(scope, signal) || pageRequests.isAbortError(error)) return
    listError.value = true
    logs.value = []
  } finally {
    if (pageRequests.isCurrentSignal(scope, signal)) loading.value = false
    pageRequests.releaseSignal(scope, signal)
  }
}

async function loadStats() {
  const scope = 'delivery-stats'
  const signal = pageRequests.nextSignal(scope)
  statsLoading.value = true
  statsError.value = false
  stats.value = null
  try {
    const result = await logSummary(appliedFilters.value, { signal })
    if (pageRequests.isCurrentSignal(scope, signal)) stats.value = result
  } catch (error) {
    if (pageRequests.isCurrentSignal(scope, signal) && !pageRequests.isAbortError(error)) {
      statsError.value = true
    }
  } finally {
    if (pageRequests.isCurrentSignal(scope, signal)) statsLoading.value = false
    pageRequests.releaseSignal(scope, signal)
  }
}

function refreshData() {
  if (appliedFilters.value.search !== filters.search) {
    runFilterSearch()
    return
  }
  void loadList()
  void loadStats()
}

function applyFilters() {
  appliedFilters.value = filterParams()
  pagination.page = 1
  refreshData()
}

function clearSearch() {
  filters.search = ''
  runFilterSearch()
}

function changePage(page: number) {
  if (page === pagination.page) return
  pagination.page = page
  void loadList()
}

function changePageSize(pageSize: number) {
  if (pageSize === pagination.pageSize) return
  pagination.pageSize = pageSize
  pagination.page = 1
  void loadList()
}

function openDetail(row: NotificationLog) {
  selected.value = row
  showDetail.value = true
}

onMounted(() => {
  refreshData()
  void loadChannels()
})

watch(
  () => filters.search,
  value => {
    if (value === appliedFilters.value.search) {
      cancelFilterSearch()
    } else if (value === '') {
      runFilterSearch()
    } else {
      scheduleFilterSearch()
    }
  },
)

watch(
  () => [filters.channel_id, filters.notification_type, filters.status, filters.type, filters.severity],
  () => runFilterSearch(),
)
</script>

<template>
  <ModulePage
    :title="t('ops.nav.deliveryHistory')"
    :menus="opsMenus"
    body-fill
  >
    <div class="hfl-ops-page hfl-ops-page--fill">
      <div
        class="hfl-ops-stats-grid hfl-ops-stats-grid--4"
        :aria-busy="statsLoading"
      >
        <OpsStatCard
          :label="t('ops.notification.logsTotal')"
          :value="stats?.total ?? t('common.empty')"
          :sub="statsStatus"
          tone="primary"
          accent-side="left"
        />
        <OpsStatCard
          :label="t('ops.notification.statusSuccess')"
          :value="stats?.success ?? t('common.empty')"
          :sub="statsStatus"
          tone="success"
          accent-side="left"
        />
        <OpsStatCard
          :label="t('ops.notification.statusFailed')"
          :value="stats?.failed ?? t('common.empty')"
          :sub="statsStatus"
          tone="danger"
          accent-side="left"
        />
        <OpsStatCard
          :label="t('ops.notification.successRate')"
          :value="stats ? `${stats.success_rate}%` : t('common.empty')"
          :sub="statsStatus"
          tone="success"
          accent-side="left"
        />
      </div>

      <HflTablePanel fill>
        <template #toolbar-actions>
          <el-input
            v-model="filters.search"
            class="hfl-list-search"
            clearable
            :placeholder="t('ops.notification.logsSearch')"
            @clear="clearSearch"
          >
            <template #prefix>
              <Search class="h-4 w-4 opacity-60" />
            </template>
          </el-input>
          <el-select
            v-model="filters.channel_id"
            clearable
            style="width: 150px"
            :placeholder="t('ops.notification.filterChannel')"
          >
            <el-option
              v-for="ch in channels"
              :key="ch.id"
              :value="String(ch.id)"
              :label="ch.name"
            />
          </el-select>
          <el-select
            v-model="filters.status"
            clearable
            style="width: 120px"
            :placeholder="t('ops.notification.filterAllStatus')"
          >
            <el-option
              value="success"
              :label="t('ops.notification.statusSuccess')"
            />
            <el-option
              value="failed"
              :label="t('ops.notification.statusFailed')"
            />
          </el-select>
          <el-select
            v-model="filters.notification_type"
            clearable
            style="width: 130px"
            :placeholder="t('ops.notification.filterNotificationType')"
          >
            <el-option
              value="firing"
              :label="t('ops.notification.logTypeFiring')"
            />
            <el-option
              value="resolved"
              :label="t('ops.notification.logTypeResolved')"
            />
          </el-select>
          <el-select
            v-model="filters.type"
            clearable
            style="width: 130px"
            :placeholder="t('ops.alertsCenter.common.allTypes')"
          >
            <el-option
              v-for="opt in policyTypeOptions"
              :key="opt.value"
              :value="opt.value"
              :label="opt.label"
            />
          </el-select>
          <el-select
            v-model="filters.severity"
            clearable
            style="width: 130px"
            :placeholder="t('ops.alertsCenter.common.allSeverity')"
          >
            <el-option
              value="critical"
              :label="t('ops.alertsCenter.common.critical')"
            />
            <el-option
              value="warning"
              :label="t('ops.alertsCenter.common.warning')"
            />
            <el-option
              value="info"
              :label="t('ops.alertsCenter.common.info')"
            />
          </el-select>
        </template>
        <template #toolbar-utility>
          <el-button
            class="hfl-refresh-button"
            :title="t('ops.task.btnRefresh')"
            :aria-label="t('ops.task.btnRefresh')"
            :disabled="loading"
            @click="refreshData"
          >
            <RefreshCw
              :size="16"
              :class="{ 'is-spinning': loading }"
            />
          </el-button>
        </template>

        <template #table="{ tableMaxHeight }">
          <el-table
            v-table-column-resize="'ops.notificationRecords'"
            v-loading="loading"
            :data="logs"
            stripe
            flexible
            class="hfl-list-table"
            :max-height="tableMaxHeight"
          >
            <el-table-column
              :label="t('ops.notification.logsAlert')"
              min-width="260"
              fixed="left"
            >
              <template #default="{ row }">
                <div class="hfl-ops-primary-cell">
                  <div class="min-w-0">
                    <div class="flex min-w-0 items-center gap-1">
                      <button
                        type="button"
                        class="hfl-table-name-link hfl-table-name-link--single min-w-0"
                        @click="openDetail(row)"
                      >
                        {{ logAlertTitle(row) }}
                      </button>
                    </div>
                    <div class="hfl-ops-cell-stack__meta line-clamp-1">
                      {{ logResourceSummary(row) }}
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.logsPolicy')"
              min-width="150"
            >
              <template #default="{ row }">
                <div
                  class="hfl-ops-cell-stack__title"
                  :class="{ 'hfl-empty-mark': !logPolicyName(row) }"
                >
                  {{ logPolicyName(row) || t('common.empty') }}
                </div>
                <div class="hfl-ops-cell-stack__meta">
                  <AlertPolicyTypeLabel :type="logPolicyTypeValue(row)" />
                </div>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.logsChannel')"
              width="160"
            >
              <template #default="{ row }">
                <div
                  class="hfl-ops-cell-stack__title"
                  :class="{ 'hfl-empty-mark': !row.channel?.name }"
                >
                  {{ row.channel?.name || '—' }}
                </div>
                <div
                  class="hfl-ops-cell-stack__meta uppercase"
                  :class="{ 'hfl-empty-mark': !row.channel?.type }"
                >
                  {{ row.channel?.type || '—' }}
                </div>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.logsNotificationType')"
              width="110"
            >
              <template #default="{ row }">
                <el-tag
                  v-bind="notificationTypeTagAttrs(row.notificationType || row.notification_type)"
                  size="small"
                >
                  {{ notificationTypeLabel(row.notificationType || row.notification_type) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.common.severity')"
              width="100"
            >
              <template #default="{ row }">
                <el-tag
                  v-bind="severityStatusTagAttrs(logSeverity(row))"
                  size="small"
                >
                  {{ severityLabel(logSeverity(row)) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.colStatus')"
              width="110"
            >
              <template #default="{ row }">
                <el-tag
                  class="hfl-ops-result-tag"
                  v-bind="lifecycleStatusTagAttrs(row.status)"
                  size="small"
                >
                  <CheckCircle2
                    v-if="row.status === 'success'"
                    class="hfl-ops-result-tag__icon"
                  />
                  <XCircle
                    v-else-if="row.status === 'failed'"
                    class="hfl-ops-result-tag__icon"
                  />
                  {{ statusDisplayValue(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.logsSentAt')"
              width="170"
            >
              <template #default="{ row }">
                <span
                  class="hfl-table-cell-time"
                  :class="{ 'hfl-empty-mark': !(row.sentAt || row.sent_at) }"
                >{{ formatDate(row.sentAt || row.sent_at) }}</span>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.notification.logsResult')"
              min-width="220"
              class-name="hfl-notification-result-column"
            >
              <template #default="{ row }">
                <el-tooltip
                  :content="responsePreview(row)"
                  placement="top-start"
                  popper-class="hfl-notification-result-tooltip"
                  :show-after="250"
                >
                  <button
                    type="button"
                    class="hfl-ops-response-chip"
                    @click.stop="openDetail(row)"
                  >
                    {{ responsePreview(row) }}
                  </button>
                </el-tooltip>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty :description="emptyDescription" />
            </template>
          </el-table>
        </template>

        <template #footer>
          <HflPagination
            :current-page="pagination.page"
            :page-size="pagination.pageSize"
            class="hfl-list-footer__pagination"
            layout="total, sizes, prev, pager, next"
            :total="pagination.count"
            :disabled="loading"
            :page-sizes="[20, 30, 50, 100]"
            @update:current-page="changePage"
            @update:page-size="changePageSize"
          />
        </template>
      </HflTablePanel>
    </div>

    <ElDrawer
      v-model="showDetail"
      destroy-on-close
      :size="detailDrawerSize"
      class="hfl-detail-drawer"
      @closed="closeDetail"
    >
      <template #header>
        <span class="hfl-detail-drawer__title">
          {{ selected ? logAlertTitle(selected) : t('ops.notification.logDetail') }}
        </span>
      </template>

      <div
        v-if="selected"
        class="hfl-detail-drawer__body"
      >
        <div class="hfl-detail-sections">
          <section class="hfl-detail-section">
            <h4 class="hfl-detail-section__title">
              {{ t('ops.notification.basicInfo') }}
            </h4>
            <div class="hfl-detail-grid">
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.notification.colId') }}</span>
                <span class="hfl-detail-row__value hfl-detail-row__value--editable hfl-detail-row__value--mono">
                  <span class="hfl-detail-row__text">{{ selected.id }}</span>
                  <el-button
                    text
                    circle
                    size="small"
                    class="hfl-detail-row__edit"
                    :title="t('common.copy')"
                    @click="copyDeliveryId(selected.id)"
                  >
                    <Copy :size="13" />
                  </el-button>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.notification.logsNotificationType') }}</span>
                <span
                  class="hfl-detail-row__value"
                  :class="{ 'hfl-detail-row__empty': !(selected.notificationType || selected.notification_type) }"
                >{{ notificationTypeLabel(selected.notificationType || selected.notification_type) }}</span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.notification.colStatus') }}</span>
                <span class="hfl-detail-row__value">
                  <el-tag
                    class="hfl-ops-result-tag"
                    v-bind="lifecycleStatusTagAttrs(selected.status)"
                    size="small"
                  >
                    <CheckCircle2
                      v-if="selected.status === 'success'"
                      class="hfl-ops-result-tag__icon"
                    />
                    <XCircle
                      v-else-if="selected.status === 'failed'"
                      class="hfl-ops-result-tag__icon"
                    />
                    {{ statusDisplayValue(selected.status) }}
                  </el-tag>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.notification.logsSentAt') }}</span>
                <span
                  class="hfl-detail-row__value hfl-table-cell-time"
                  :class="{ 'hfl-detail-row__empty': !(selected.sentAt || selected.sent_at) }"
                >
                  {{ formatDate(selected.sentAt || selected.sent_at) }}
                </span>
              </div>
              <div class="hfl-detail-row hfl-detail-row--full">
                <span class="hfl-detail-row__label">{{ t('ops.notification.logsResult') }}</span>
                <span
                  class="hfl-detail-row__value hfl-detail-row__value--break"
                  :class="{ 'hfl-detail-row__empty': !(selected.errorMessage || selected.error_message) }"
                >{{ selected.errorMessage || selected.error_message || t('common.empty') }}</span>
              </div>
            </div>
          </section>

          <section
            v-if="hasAlertInfo(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('ops.notification.logsAlert') }}
            </h4>
            <div class="hfl-detail-grid">
              <div
                v-if="logSeverity(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.severity') }}</span>
                <span class="hfl-detail-row__value">
                  <el-tag
                    v-bind="severityStatusTagAttrs(logSeverity(selected))"
                    size="small"
                  >
                    {{ severityLabel(logSeverity(selected)) }}
                  </el-tag>
                </span>
              </div>
              <div
                v-if="logResourceType(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.policies.targetColumn') }}</span>
                <span class="hfl-detail-row__value">
                  {{ resourceTypeLabel(logResourceType(selected)) }}
                </span>
              </div>
              <div
                v-if="logResourceName(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.resource') }}</span>
                <span class="hfl-detail-row__value hfl-table-cell-mono">
                  {{ logResourceName(selected) }}
                </span>
              </div>
            </div>
          </section>

          <section
            v-if="hasPolicyInfo(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('ops.notification.logsPolicy') }}
            </h4>
            <div class="hfl-detail-grid">
              <div
                v-if="logPolicyName(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.name') }}</span>
                <span class="hfl-detail-row__value">{{ logPolicyName(selected) }}</span>
              </div>
              <div
                v-if="logPolicyTypeValue(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.policies.alertType') }}</span>
                <span class="hfl-detail-row__value">
                  <AlertPolicyTypeLabel :type="logPolicyTypeValue(selected)" />
                </span>
              </div>
            </div>
          </section>

          <section
            v-if="hasChannelInfo(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('ops.notification.logsChannel') }}
            </h4>
            <div class="hfl-detail-grid">
              <div
                v-if="logChannelName(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.name') }}</span>
                <span class="hfl-detail-row__value">{{ logChannelName(selected) }}</span>
              </div>
              <div
                v-if="logChannelType(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.notification.colType') }}</span>
                <span class="hfl-detail-row__value">{{ channelTypeLabel(logChannelType(selected)) }}</span>
              </div>
            </div>
          </section>
        </div>
      </div>
    </ElDrawer>
  </ModulePage>
</template>
