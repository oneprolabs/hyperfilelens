<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Check, ChevronDown, Copy, RefreshCw, Search, X } from 'lucide-vue-next'
import { ElMessage, ElMessageBox } from 'element-plus'
import ModulePage from '../../components/ModulePage.vue'
import OpsStatCard from '../../components/ops/OpsStatCard.vue'
import HflTablePanel from '../../components/HflTablePanel.vue'
import AlertPolicyTypeLabel from '../../components/AlertPolicyTypeLabel.vue'
import { useOpsMenus } from '../../composables/useOpsMenus'
import { useAlertPolicyLabels } from '../../composables/useAlertPolicyLabels'
import { useDebouncedAction } from '../../composables/useDebouncedAction'
import { useResponsiveDrawerWidth } from '../../composables/useResponsiveDrawerWidth'
import { copyTextToClipboard } from '../../lib/clipboard'
import { formatLocalDateTime } from '../../lib/dateTime'
import { apiErrorMessage } from '../../lib/api'
import { toApiError } from '../../lib/errors/normalizer'
import { currentUser, getEffectiveOrgKey } from '../../composables/useAuth'
import { alertStatusTagAttrs, severityStatusTagAttrs } from '../../lib/statusTag'
import { operationalSearchAliases, taskAlertDisplay } from '../../lib/operationalEventDisplay'
import {
  acknowledgeRecord,
  listRecords,
  recordStatistics,
  resolveRecord,
  type AlertRecord,
} from '../../lib/alertApi'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const opsMenus = useOpsMenus()
const { policyTypeOptions, resourceTypeLabel } = useAlertPolicyLabels()
const { drawerSize: detailDrawerSize } = useResponsiveDrawerWidth()
const { schedule: scheduleFilterSearch, runNow: runFilterSearch } = useDebouncedAction(() => applyFilters())

const loading = ref(false)
const statsLoading = ref(false)
let alertRequest: AbortController | undefined
const batchActionLoading = ref(false)
const moreActionsOpen = ref(false)
const alerts = ref<AlertRecord[]>([])
const alertsTableRef = ref<{ clearSelection?: () => void } | null>(null)
const selectedAlerts = ref<AlertRecord[]>([])
const selected = ref<AlertRecord | null>(null)
const showDetail = ref(false)
const skipNextSearchWatch = ref(false)
const pagination = reactive({ page: 1, pageSize: 20, count: 0 })
const filters = reactive({ search: '', severity: '', type: '', status: '' })

const stats = ref({
  critical: 0,
  warning: 0,
  firing: 0,
  acknowledged: 0,
})
const hasActiveFilters = computed(() => (
  Boolean(filters.search.trim())
  || Boolean(filters.severity)
  || Boolean(filters.type)
  || Boolean(filters.status)
))
const emptyDescription = computed(() => (
  hasActiveFilters.value ? t('ops.alerts.emptyFiltered') : t('ops.alerts.emptyNoAlerts')
))
const hasSelectedAlerts = computed(() => selectedAlerts.value.length > 0)
const batchAcknowledgeDisabled = computed(() => (
  batchActionLoading.value || !selectedAlerts.value.some((row) => row.status === 'firing')
))
const batchResolveDisabled = computed(() => (
  batchActionLoading.value || !selectedAlerts.value.some((row) => row.status !== 'resolved')
))

function formatDate(value?: string | null) {
  return formatLocalDateTime(value, t('common.empty'))
}

function duration(alert: AlertRecord) {
  const sec = alert.durationSeconds ?? alert.duration_seconds
  if (sec == null) return t('common.empty')
  const minutes = Math.floor(sec / 60)
  const seconds = sec % 60
  return `${minutes}m ${seconds}s`
}

function alertResourceName(alert: AlertRecord) {
  return String(alert.resourceName || alert.resource_name || '').trim()
}

function alertResourceType(alert: AlertRecord) {
  return String(alert.resourceType || alert.resource_type || '').trim()
}

function alertResourceId(alert: AlertRecord) {
  return String(alert.resourceId || alert.resource_id || '').trim()
}

function resourceLabel(alert: AlertRecord) {
  return alertResourceName(alert) || alertResourceType(alert) || t('common.empty')
}

function hasResourceLabel(alert: AlertRecord) {
  return Boolean(alertResourceName(alert) || alertResourceType(alert))
}

function alertTitleMeta(alert: AlertRecord) {
  return alertMessage(alert) || resourceLabel(alert)
}

function severityLabel(severity?: string | null) {
  if (!severity) return t('common.empty')
  const key = `ops.alertsCenter.common.${severity}`
  const translated = t(key)
  return translated !== key ? translated : severity
}

function alertNumericValue(value?: number | null) {
  return value === null || value === undefined ? t('common.empty') : String(value)
}

function statusLabel(status: string) {
  if (status === 'firing') return t('ops.alertsCenter.active.firing')
  if (status === 'acknowledged') return t('ops.alertsCenter.active.acknowledged')
  if (status === 'resolved') return t('ops.alerts.status.resolved')
  return status
}

function triggeredAt(alert: AlertRecord) {
  return alert.firstTriggeredAt || alert.first_triggered_at || alert.createdAt || alert.created_at || null
}

function lastTriggeredAt(alert: AlertRecord) {
  return alert.lastTriggeredAt || alert.last_triggered_at || null
}

function showLastTriggered(alert: AlertRecord) {
  const last = lastTriggeredAt(alert)
  if (!last) return false
  const first = triggeredAt(alert)
  return !first || last !== first
}

function hasTargetSection(alert: AlertRecord) {
  return Boolean(alertResourceType(alert) || alertResourceName(alert) || alertResourceId(alert))
}

function hasMetricValues(alert: AlertRecord) {
  return (alert.currentValue ?? alert.current_value) != null
    || (alert.thresholdValue ?? alert.threshold_value) != null
}

function alertMessage(alert: AlertRecord) {
  return taskAlertDisplay(alert, t).message.trim()
}

async function copyIncidentId(id: string) {
  try {
    await copyTextToClipboard(id)
    ElMessage.success({ message: t('common.copied'), grouping: true })
  } catch {
    ElMessage.error({ message: t('common.copyFailed'), grouping: true })
  }
}

async function fetchAlerts() {
  alertRequest?.abort()
  const controller = new AbortController()
  alertRequest = controller
  const { signal } = controller
  const userId = currentUser.value?.id
  const organization = getEffectiveOrgKey()
  const profileOrg = currentUser.value?.access_profile?.org_key
  const current = () => !signal.aborted && userId === currentUser.value?.id
    && profileOrg === currentUser.value?.access_profile?.org_key && organization === getEffectiveOrgKey()
  const init = { signal, ...(organization ? { headers: { 'X-Org-Key': organization } } : {}) }
  loading.value = true
  statsLoading.value = true
  const scope = {
    search: filters.search,
    search_aliases: JSON.stringify(operationalSearchAliases(filters.search, t, 'alert')),
    severity: filters.severity,
    type: filters.type,
  }
  const reportError = (err: unknown) => {
    if (current()) ElMessage.error({ message: apiErrorMessage(err), grouping: true })
  }
  const pageParams = { ...scope, page: pagination.page, page_size: pagination.pageSize, status: filters.status }
  const applyPage = ({ results, count }: Awaited<ReturnType<typeof listRecords>>) => {
    if (!current()) return
    alerts.value = results
    pagination.count = count
    const alertId = String(route.query.alertId || '').trim()
    const target = alertId ? results.find(alert => String(alert.id) === alertId) : null
    if (target) openDetail(target)
  }
  const applyStats = ({ critical, warning, firing, acknowledged }: Awaited<ReturnType<typeof recordStatistics>>) => {
    if (current()) stats.value = { critical, warning, firing, acknowledged }
  }
  const loadStats = () => recordStatistics(scope, init).then(applyStats).catch(reportError).finally(() => {
    if (current()) statsLoading.value = false
  })

  if (currentUser.value?.access_profile?.organization_mode === 'personal') {
    try {
      const params = { ...pageParams, include_stats: true }
      let responsePage = params.page
      const response = await listRecords(params, init).catch((error: unknown) => {
        if (params.page <= 1 || !current() || toApiError(error).status !== 404) throw error
        // A status change can remove the last filtered page. Retry once with the same filters.
        responsePage = 1
        return listRecords({ ...params, page: responsePage }, init)
      })
      if (!current()) return
      pagination.page = responsePage
      applyPage(response)
      loading.value = false
      // During a rolling upgrade an older API can successfully return only the
      // list. Fetch only the missing statistics in that case.
      if (response.stats) applyStats(response.stats)
      else await loadStats()
    } catch (err) {
      reportError(err)
    } finally {
      if (current()) {
        loading.value = false
        statsLoading.value = false
      }
    }
    return
  }

  await Promise.all([
    listRecords(pageParams, init).then(applyPage).catch(reportError).finally(() => {
      if (current()) loading.value = false
    }),
    loadStats(),
  ])
}

function onAlertSelectionChange(rows: AlertRecord[]) {
  selectedAlerts.value = rows
  if (!rows.length) moreActionsOpen.value = false
}

function clearAlertSelection() {
  selectedAlerts.value = []
  alertsTableRef.value?.clearSelection?.()
  moreActionsOpen.value = false
}

type BatchAlertAction = 'acknowledge' | 'resolve'

function batchTargets(kind: BatchAlertAction) {
  return selectedAlerts.value.filter((row) => (
    kind === 'acknowledge' ? row.status === 'firing' : row.status !== 'resolved'
  ))
}

async function executeBatchAction(kind: BatchAlertAction, targets: AlertRecord[], selectedCount: number) {
  batchActionLoading.value = true
  moreActionsOpen.value = false
  const settled = await Promise.allSettled(
    targets.map((row) => (
      kind === 'acknowledge' ? acknowledgeRecord(row.id) : resolveRecord(row.id)
    )),
  )
  const ok = settled.filter((item) => item.status === 'fulfilled').length
  const fail = settled.length - ok
  const skipped = Math.max(0, selectedCount - targets.length)

  batchActionLoading.value = false
  clearAlertSelection()
  await fetchAlerts()

  if (fail > 0) {
    ElMessage.warning({
message: t(
      kind === 'acknowledge' ? 'ops.alerts.msgAckPartial' : 'ops.alerts.msgResolvePartial',
      { ok, skipped, fail },
    ),
grouping: true,
})
    return
  }
  ElMessage.success({
message: t(
    kind === 'acknowledge' ? 'ops.alerts.msgAckedCount' : 'ops.alerts.msgResolvedCount',
    { n: ok },
  ),
grouping: true,
})
  if (skipped > 0) {
    ElMessage.info({
message: t(
      kind === 'acknowledge' ? 'ops.alerts.msgAckSkipped' : 'ops.alerts.msgResolveSkipped',
      { n: skipped },
    ),
grouping: true,
})
  }
}

async function runBatchAcknowledge() {
  const selectedCount = selectedAlerts.value.length
  if (!selectedCount) {
    ElMessage.warning({ message: t('ops.alerts.msgSelectAckFirst'), grouping: true })
    return
  }
  const targets = batchTargets('acknowledge')
  if (!targets.length) {
    ElMessage.info({ message: t('ops.alerts.msgNoFiringInSelection'), grouping: true })
    return
  }
  await executeBatchAction('acknowledge', targets, selectedCount)
}

async function runBatchResolve() {
  const selectedCount = selectedAlerts.value.length
  if (!selectedCount) {
    ElMessage.warning({ message: t('ops.alerts.msgSelectResolveFirst'), grouping: true })
    return
  }
  const targets = batchTargets('resolve')
  if (!targets.length) {
    ElMessage.info({ message: t('ops.alerts.msgAllResolved'), grouping: true })
    return
  }
  const skipped = Math.max(0, selectedCount - targets.length)
  try {
    await ElMessageBox.confirm(
      t('ops.alerts.confirmBatchResolveMessage', { n: targets.length, skipped }),
      t('ops.alerts.confirmBatchResolveTitle'),
      {
        confirmButtonText: t('ops.alerts.resolve'),
        cancelButtonText: t('common.cancel'),
        type: 'warning',
      },
    )
  } catch {
    return
  }
  await executeBatchAction('resolve', targets, selectedCount)
}

function openDetail(alert: AlertRecord) {
  selected.value = alert
  showDetail.value = true
}

function closeDetail() {
  selected.value = null
  if (route.query.alertId) {
    const query = { ...route.query }
    delete query.alertId
    void router.replace({ query })
  }
}

function applyFilters() {
  pagination.page = 1
  fetchAlerts()
}

function changePage(page: number) {
  if (pagination.page === page) return
  pagination.page = page
  void fetchAlerts()
}

function changePageSize(pageSize: number) {
  if (pagination.pageSize === pageSize) return
  pagination.pageSize = pageSize
  applyFilters()
}

function runSearchImmediately() {
  skipNextSearchWatch.value = true
  runFilterSearch()
}

function clearSearch() {
  runSearchImmediately()
}

onMounted(fetchAlerts)
onBeforeUnmount(() => alertRequest?.abort())
watch([() => currentUser.value?.id, () => currentUser.value?.access_profile?.org_key, getEffectiveOrgKey], () => {
  alerts.value = []
  pagination.count = 0
  stats.value = { critical: 0, warning: 0, firing: 0, acknowledged: 0 }
  clearAlertSelection()
  selected.value = null
  showDetail.value = false
  applyFilters()
})

watch(
  () => filters.search,
  () => {
    if (skipNextSearchWatch.value) {
      skipNextSearchWatch.value = false
      return
    }
    scheduleFilterSearch()
  },
)

watch(
  () => [filters.severity, filters.type, filters.status],
  () => runFilterSearch(),
)
</script>

<template>
  <ModulePage
    :title="t('ops.alertsCenter.active.title')"
    :menus="opsMenus"
    body-fill
  >
    <div class="hfl-ops-page hfl-ops-page--fill alert-incidents-page">
      <div
        class="hfl-ops-stats-grid hfl-ops-stats-grid--4"
        :aria-busy="statsLoading"
      >
        <OpsStatCard
          :label="t('ops.alertsCenter.common.critical')"
          :value="stats.critical"
          tone="danger"
          accent-side="left"
        />
        <OpsStatCard
          :label="t('ops.alertsCenter.common.warning')"
          :value="stats.warning"
          tone="warning"
          accent-side="left"
        />
        <OpsStatCard
          :label="t('ops.alertsCenter.active.firing')"
          :value="stats.firing"
          tone="firing"
          accent-side="left"
          :pulse="stats.firing > 0"
        />
        <OpsStatCard
          :label="t('ops.alertsCenter.active.acknowledged')"
          :value="stats.acknowledged"
          tone="info"
          accent-side="left"
        />
      </div>

      <HflTablePanel fill>
        <template #toolbar>
          <el-dropdown
            trigger="click"
            popper-class="hfl-actions-dropdown"
            @visible-change="moreActionsOpen = $event"
          >
            <el-button :loading="batchActionLoading">
              {{ t('ops.alertsCenter.common.moreActions') }}
              <ChevronDown
                :size="16"
                class="hfl-list-more__chev"
                :class="{ 'hfl-list-more__chev--open': moreActionsOpen }"
              />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item
                  :disabled="batchAcknowledgeDisabled"
                  @click="runBatchAcknowledge"
                >
                  <span class="el-dropdown-menu__item-content">
                    <Check
                      :size="14"
                      class="shrink-0"
                    />
                    <span>{{ t('ops.alertsCenter.common.acknowledge') }}</span>
                  </span>
                </el-dropdown-item>
                <el-dropdown-item
                  :disabled="batchResolveDisabled"
                  @click="runBatchResolve"
                >
                  <span class="el-dropdown-menu__item-content">
                    <X
                      :size="14"
                      class="shrink-0"
                    />
                    <span>{{ t('ops.alerts.resolve') }}</span>
                  </span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
        <template #toolbar-actions>
          <el-input
            v-model="filters.search"
            class="hfl-list-search"
            clearable
            :placeholder="t('ops.alertsCenter.active.searchPlaceholder')"
            @clear="clearSearch"
          >
            <template #prefix>
              <Search class="h-4 w-4 opacity-60" />
            </template>
          </el-input>
          <el-select
            v-model="filters.type"
            clearable
            style="width: 150px"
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
            v-model="filters.status"
            clearable
            style="width: 130px"
            :placeholder="t('ops.alertsCenter.common.allStatus')"
          >
            <el-option
              value="firing"
              :label="t('ops.alertsCenter.active.firing')"
            />
            <el-option
              value="acknowledged"
              :label="t('ops.alertsCenter.active.acknowledged')"
            />
            <el-option
              value="resolved"
              :label="t('ops.alerts.status.resolved')"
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
            @click="fetchAlerts"
          >
            <RefreshCw
              :size="16"
              :class="{ 'is-spinning': loading }"
            />
          </el-button>
        </template>

        <template #table="{ tableMaxHeight }">
          <el-table
            ref="alertsTableRef"
            v-table-column-resize="'ops.alertIncidents'"
            v-loading="loading"
            :data="alerts"
            stripe
            class="hfl-list-table"
            row-key="id"
            :max-height="tableMaxHeight"
            @selection-change="onAlertSelectionChange"
          >
            <el-table-column
              type="selection"
              width="35"
              fixed="left"
            />
            <el-table-column
              :label="t('ops.alertsCenter.common.title')"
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
                        {{ taskAlertDisplay(row, t).title }}
                      </button>
                    </div>
                    <div class="hfl-ops-cell-stack__meta line-clamp-1">
                      {{ alertTitleMeta(row) }}
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.common.severity')"
              width="100"
            >
              <template #default="{ row }">
                <el-tag
                  v-bind="severityStatusTagAttrs(row.severity)"
                  size="small"
                >
                  {{ severityLabel(row.severity) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.policies.alertType')"
              width="130"
            >
              <template #default="{ row }">
                <AlertPolicyTypeLabel :type="row.type" />
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.common.resource')"
              min-width="160"
            >
              <template #default="{ row }">
                <span :class="hasResourceLabel(row) ? 'hfl-table-cell-mono' : 'hfl-empty-mark'">{{ resourceLabel(row) }}</span>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.common.status')"
              width="120"
            >
              <template #default="{ row }">
                <el-tag
                  v-bind="alertStatusTagAttrs(row.status)"
                  size="small"
                >
                  {{ statusLabel(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.active.firstTriggered')"
              width="170"
            >
              <template #default="{ row }">
                <span
                  class="hfl-table-cell-time"
                  :class="{ 'hfl-empty-mark': !(row.firstTriggeredAt || row.first_triggered_at) }"
                >
                  {{ formatDate(row.firstTriggeredAt || row.first_triggered_at) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column
              :label="t('ops.alertsCenter.common.duration')"
              width="100"
            >
              <template #default="{ row }">
                <span :class="{ 'hfl-empty-mark': (row.durationSeconds ?? row.duration_seconds) == null }">{{ duration(row) }}</span>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty :description="emptyDescription" />
            </template>
          </el-table>
        </template>

        <template #footer>
          <span
            v-if="hasSelectedAlerts"
            class="hfl-list-footer__selected"
          >
            {{ t('ops.alertsCenter.common.selectedCount', { n: selectedAlerts.length }) }}
          </span>
          <HflPagination
            :current-page="pagination.page"
            :page-size="pagination.pageSize"
            class="hfl-list-footer__pagination"
            layout="total, sizes, prev, pager, next"
            :total="pagination.count"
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
        <span class="hfl-detail-drawer__title">{{ (selected && taskAlertDisplay(selected, t).title) || t('ops.nav.alerts') }}</span>
      </template>

      <div
        v-if="selected"
        class="hfl-detail-drawer__body"
      >
        <div class="hfl-detail-sections">
          <section class="hfl-detail-section">
            <h4 class="hfl-detail-section__title">
              {{ t('ops.alertsCenter.common.basicInfo') }}
            </h4>
            <div class="hfl-detail-grid">
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.id') }}</span>
                <span class="hfl-detail-row__value hfl-detail-row__value--editable hfl-detail-row__value--mono">
                  <span class="hfl-detail-row__text">{{ selected.id }}</span>
                  <el-button
                    text
                    circle
                    size="small"
                    class="hfl-detail-row__edit"
                    :title="t('common.copy')"
                    @click="copyIncidentId(selected.id)"
                  >
                    <Copy :size="13" />
                  </el-button>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.severity') }}</span>
                <span class="hfl-detail-row__value">
                  <el-tag
                    v-bind="severityStatusTagAttrs(selected.severity)"
                    size="small"
                  >
                    {{ severityLabel(selected.severity) }}
                  </el-tag>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.policies.alertType') }}</span>
                <span
                  class="hfl-detail-row__value"
                  :class="{ 'hfl-detail-row__empty': !selected.type }"
                >
                  <AlertPolicyTypeLabel
                    v-if="selected.type"
                    :type="selected.type"
                  />
                  <template v-else>{{ t('common.empty') }}</template>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.status') }}</span>
                <span class="hfl-detail-row__value">
                  <el-tag
                    v-bind="alertStatusTagAttrs(selected.status)"
                    size="small"
                  >
                    {{ statusLabel(selected.status) }}
                  </el-tag>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.active.firstTriggered') }}</span>
                <span
                  class="hfl-detail-row__value hfl-table-cell-time"
                  :class="{ 'hfl-detail-row__empty': !triggeredAt(selected) }"
                >
                  {{ formatDate(triggeredAt(selected)) }}
                </span>
              </div>
              <div
                v-if="showLastTriggered(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('platformOps.monitoring.lastTriggered') }}</span>
                <span class="hfl-detail-row__value hfl-table-cell-time">
                  {{ formatDate(lastTriggeredAt(selected)) }}
                </span>
              </div>
              <div class="hfl-detail-row hfl-detail-row--full">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.duration') }}</span>
                <span
                  class="hfl-detail-row__value"
                  :class="{ 'hfl-detail-row__empty': (selected.durationSeconds ?? selected.duration_seconds) == null }"
                >{{ duration(selected) }}</span>
              </div>
            </div>
          </section>

          <section
            v-if="alertMessage(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('platformOps.monitoring.description') }}
            </h4>
            <div class="hfl-detail-grid">
              <div class="hfl-detail-row hfl-detail-row--full">
                <span class="hfl-detail-row__value hfl-detail-row__value--break">
                  {{ alertMessage(selected) }}
                </span>
              </div>
            </div>
          </section>

          <section
            v-if="hasTargetSection(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('ops.alertsCenter.editor.sectionTarget') }}
            </h4>
            <div class="hfl-detail-grid">
              <div
                v-if="alertResourceType(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.policies.targetColumn') }}</span>
                <span class="hfl-detail-row__value">
                  {{ resourceTypeLabel(alertResourceType(selected)) }}
                </span>
              </div>
              <div
                v-if="alertResourceName(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.resource') }}</span>
                <span class="hfl-detail-row__value hfl-table-cell-mono">
                  {{ alertResourceName(selected) }}
                </span>
              </div>
              <div
                v-if="alertResourceId(selected)"
                class="hfl-detail-row"
              >
                <span class="hfl-detail-row__label">{{ t('ops.task.resourceId') }}</span>
                <span class="hfl-detail-row__value hfl-table-cell-mono">
                  {{ alertResourceId(selected) }}
                </span>
              </div>
            </div>
          </section>

          <section
            v-if="hasMetricValues(selected)"
            class="hfl-detail-section"
          >
            <h4 class="hfl-detail-section__title">
              {{ t('ops.alertsCenter.editor.fieldMetric') }}
            </h4>
            <div class="hfl-detail-grid">
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.common.current') }}</span>
                <span
                  class="hfl-detail-row__value"
                  :class="{ 'hfl-detail-row__empty': (selected.currentValue ?? selected.current_value) == null }"
                >
                  {{ alertNumericValue(selected.currentValue ?? selected.current_value) }}
                  <template v-if="selected.unit && (selected.currentValue ?? selected.current_value) != null"> {{ selected.unit }}</template>
                </span>
              </div>
              <div class="hfl-detail-row">
                <span class="hfl-detail-row__label">{{ t('ops.alertsCenter.editor.fieldThreshold') }}</span>
                <span
                  class="hfl-detail-row__value"
                  :class="{ 'hfl-detail-row__empty': (selected.thresholdValue ?? selected.threshold_value) == null }"
                >
                  {{ alertNumericValue(selected.thresholdValue ?? selected.threshold_value) }}
                  <template v-if="selected.unit && (selected.thresholdValue ?? selected.threshold_value) != null"> {{ selected.unit }}</template>
                </span>
              </div>
            </div>
          </section>
        </div>
      </div>
    </ElDrawer>
  </ModulePage>
</template>
