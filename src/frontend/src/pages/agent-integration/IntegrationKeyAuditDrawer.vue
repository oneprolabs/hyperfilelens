<script setup lang="ts">
import { RefreshCw } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import HflDateTimeRangePicker from '../../components/HflDateTimeRangePicker.vue'
import HflPagination from '../../components/HflPagination.vue'
import { useListSearch } from '../../composables/useListSearch'
import { computeNestedDetailDrawerSize, useResponsiveDrawerWidth } from '../../composables/useResponsiveDrawerWidth'
import { getIntegrationKeyAuditDetail, listIntegrationKeyAudit, type IntegrationKey, type IntegrationKeyAuditDetail, type IntegrationKeyAuditRow } from '../../lib/agentIntegrationApi'
import { formatAppDateTime } from '../../lib/dateTime'

const props = defineProps<{ apiKey: IntegrationKey }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const { drawerSize } = useResponsiveDrawerWidth()
const { drawerSize: nestedDrawerSize } = useResponsiveDrawerWidth(2)
const detailSize = computed(() => computeNestedDetailDrawerSize(drawerSize.value, nestedDrawerSize.value))
const open = ref(true)
const actions = [
  'key_created', 'key_revealed', 'enrollment_issued', 'enrollment_redeemed',
  'key_disabled', 'key_enabled', 'key_deleted', 'key_revoked',
]
const requestId = ref('')
const action = ref('')
const result = ref('')
const customRange = ref<[string, string]>()
const timeRange = ref('all')
const customRangeOpen = ref(false)
const datePresets = computed(() => [
  { value: 'all', label: t('ops.audit.dateAll') },
  { value: '1h', label: t('ops.audit.timeRange1h') },
  { value: '24h', label: t('ops.audit.timeRange24h') },
  { value: '7d', label: t('ops.audit.timeRange7d') },
  { value: '30d', label: t('ops.audit.timeRange30d') },
  { value: 'custom', label: t('ops.audit.dateCustom') },
])
const page = ref(1)
const pageSize = ref(10)
const count = ref(0)
const rows = ref<IntegrationKeyAuditRow[]>([])
const loading = ref(false)
const failed = ref(false)
const detailOpen = ref(false)
const detail = ref<IntegrationKeyAuditDetail>()
const detailLoading = ref(false)
const detailFailed = ref(false)
let pendingDetail: AbortController | undefined
let pending: AbortController | undefined
let applied: { request_id: string; action: string; result: string; time_range?: string; start_date?: string; end_date?: string } = { request_id: '', action: '', result: '' }

function actionLabel(value: string) {
  return t(`agentIntegration.auditActions.${value.replace(/^agent_integration\./, '')}`, value)
}

function clearDetail() {
  pendingDetail?.abort()
  pendingDetail = undefined
  detail.value = undefined
  detailLoading.value = false
  detailFailed.value = false
}

function closeDetail() {
  detailOpen.value = false
  clearDetail()
}

function resultLabel(value: IntegrationKeyAuditRow['result']) {
  return t(value === 'success' ? 'ops.audit.resultSuccess' : 'ops.audit.resultFailure')
}

async function openDetail(event: IntegrationKeyAuditRow) {
  clearDetail()
  const request = new AbortController()
  pendingDetail = request
  detailOpen.value = true
  detailLoading.value = true
  try {
    const data = await getIntegrationKeyAuditDetail(props.apiKey.id, event.id, request.signal)
    if (pendingDetail === request) detail.value = data
  } catch {
    if (pendingDetail === request) detailFailed.value = true
  } finally {
    if (pendingDetail === request) {
      pendingDetail = undefined
      detailLoading.value = false
    }
  }
}

async function load() {
  closeDetail()
  pending?.abort()
  const request = new AbortController()
  pending = request
  loading.value = true
  failed.value = false
  rows.value = []
  try {
    const data = await listIntegrationKeyAudit(props.apiKey.id, { page: page.value, page_size: pageSize.value, ...applied }, request.signal)
    if (pending !== request) return
    rows.value = data.results
    count.value = data.count
  } catch {
    if (pending === request) {
      failed.value = true
      count.value = 0
    }
  } finally {
    if (pending === request) {
      pending = undefined
      loading.value = false
    }
  }
}

function chooseTimeRange(value: string) {
  if (value === 'custom') {
    customRangeOpen.value = true
    return
  }
  timeRange.value = value
  customRange.value = undefined
  runSearchNow()
}

function setCustomRange(start: string, end: string) {
  const from = Date.parse(start)
  const to = Date.parse(end)
  if (!Number.isFinite(from) || !Number.isFinite(to) || from > to) return
  customRange.value = [start, end]
  timeRange.value = 'custom'
  customRangeOpen.value = false
  runSearchNow()
}

function clearCustomRange() {
  customRangeOpen.value = false
  chooseTimeRange('all')
}

function applyFilters() {
  applied = { request_id: requestId.value.trim(), action: action.value, result: result.value }
  if (timeRange.value === 'custom' && customRange.value) {
    const [start, end] = customRange.value.map(value => new Date(value))
    end.setMilliseconds(999)
    applied.start_date = start.toISOString()
    applied.end_date = end.toISOString()
  } else if (timeRange.value !== 'all') {
    applied.time_range = timeRange.value
  }
  page.value = 1
  count.value = 0
  void load()
}

const { cancelSearch, clearSearch, resetSearch, runSearchNow } = useListSearch(requestId, applyFilters, 350)

function resetFilters() {
  resetSearch()
  action.value = ''
  result.value = ''
  timeRange.value = 'all'
  customRange.value = undefined
  customRangeOpen.value = false
  applyFilters()
}

function changePage(value: number) {
  if (page.value === value) return
  page.value = value
  void load()
}

function changePageSize(value: number) {
  if (pageSize.value === value) return
  pageSize.value = value
  page.value = 1
  void load()
}

watch(() => props.apiKey.id, resetFilters, { immediate: true })
watch(detailOpen, value => { if (!value) clearDetail() }, { flush: 'sync' })
watch(open, value => {
  if (!value) {
    cancelSearch()
    closeDetail()
    customRangeOpen.value = false
  }
}, { flush: 'sync' })
onBeforeUnmount(() => {
  clearDetail()
  pending?.abort()
  pending = undefined
})
</script>

<template>
  <el-drawer
    v-model="open"
    :title="t('agentIntegration.keyAuditTitle', { name: apiKey.name })"
    :size="drawerSize"
    direction="rtl"
    :close-on-press-escape="!detailOpen && !customRangeOpen"
    @closed="emit('close')"
  >
    <form
      class="key-audit-filters"
      @submit.prevent="runSearchNow"
    >
      <div class="key-audit-filter-field key-audit-filter-request">
        <el-input
          id="key-audit-filter-id"
          v-model="requestId"
          :aria-label="t('ops.audit.detailRequestId')"
          :placeholder="t('ops.audit.detailRequestId')"
          maxlength="100"
          clearable
          @clear="clearSearch"
        />
      </div>
      <div class="key-audit-filter-field key-audit-filter-event">
        <el-select
          id="key-audit-filter-action"
          v-model="action"
          :aria-label="t('ops.audit.colAction')"
          :placeholder="t('ops.audit.colAction')"
          clearable
          @change="runSearchNow"
        >
          <el-option
            v-for="event in actions"
            :key="event"
            :value="`agent_integration.${event}`"
            :label="actionLabel(event)"
          />
        </el-select>
      </div>
      <div class="key-audit-filter-field key-audit-filter-result">
        <el-select
          id="key-audit-filter-result"
          v-model="result"
          :aria-label="t('ops.audit.colResult')"
          :placeholder="t('ops.audit.colResult')"
          clearable
          @change="runSearchNow"
        >
          <el-option
            value="success"
            :label="t('ops.audit.resultSuccess')"
          />
          <el-option
            value="failure"
            :label="t('ops.audit.resultFailure')"
          />
        </el-select>
      </div>
      <div class="key-audit-filter-field key-audit-filter-time">
        <el-select
          id="key-audit-filter-time"
          :model-value="timeRange === 'custom' ? '' : timeRange"
          :placeholder="t('ops.audit.dateCustom')"
          :aria-label="t('ops.monitorPage.timeRange')"
          :title="customRange?.join(' ~ ')"
          @change="chooseTimeRange"
        >
          <el-option
            v-for="preset in datePresets"
            :key="preset.value"
            :value="preset.value"
            :label="preset.label"
          />
        </el-select>
      </div>
      <el-button
        class="hfl-refresh-button key-audit-refresh"
        native-type="submit"
        :title="t('ops.task.btnRefresh')"
        :aria-label="t('ops.task.btnRefresh')"
        :aria-busy="loading"
      >
        <RefreshCw
          :size="16"
          :class="{ 'is-spinning': loading }"
          aria-hidden="true"
        />
      </el-button>
    </form>
    <el-alert
      v-if="failed"
      :title="t('ops.audit.loadFailed')"
      type="error"
      :closable="false"
      show-icon
    />
    <ul
      v-else
      v-loading="loading"
      class="key-audit-events"
      :aria-label="t('agentIntegration.audit')"
    >
      <li
        v-for="event in rows"
        :key="event.id"
        class="key-audit-event-row"
      >
        <button
          type="button"
          class="key-audit-event-name"
          :title="actionLabel(event.action)"
          aria-haspopup="dialog"
          @click="openDetail(event)"
        >
          {{ actionLabel(event.action) }}
        </button>
        <el-tag
          class="key-audit-event-result"
          :type="event.result === 'success' ? 'success' : 'danger'"
          size="small"
        >
          {{ resultLabel(event.result) }}
        </el-tag>
        <span
          v-if="event.request_id"
          class="key-audit-id"
          :title="event.request_id"
        >
          {{ t('ops.audit.detailRequestId') }}: {{ event.request_id }}
        </span>
        <time
          class="key-audit-event-time"
          :datetime="event.created_at"
        >{{ formatAppDateTime(event.created_at) }}</time>
      </li>
    </ul>
    <el-empty
      v-if="!failed && !loading && !rows.length"
      :description="t('ops.audit.empty')"
    />
    <HflPagination
      v-if="count > 0"
      class="key-audit-pagination"
      layout="total, sizes, prev, pager, next"
      :responsive="false"
      :pager-count="5"
      :total="count"
      :page-size="pageSize"
      :current-page="page"
      @update:current-page="changePage"
      @update:page-size="changePageSize"
    />
  </el-drawer>
  <el-dialog
    v-model="customRangeOpen"
    :title="t('ops.audit.dateCustom')"
    width="min(480px, calc(100vw - 32px))"
    append-to-body
    destroy-on-close
  >
    <HflDateTimeRangePicker
      class="key-audit-custom-picker"
      :label="t('ops.monitorPage.timeRange')"
      :start-placeholder="t('ops.monitorPage.startTime')"
      :end-placeholder="t('ops.monitorPage.endTime')"
      :start="customRange?.[0]"
      :end="customRange?.[1]"
      :clear-text="t('ops.audit.resetFilter')"
      :apply-text="t('ops.audit.applyFilter')"
      @apply="setCustomRange"
      @clear="clearCustomRange"
    />
  </el-dialog>
  <el-drawer
    v-model="detailOpen"
    :title="t('ops.audit.detailTitle')"
    :size="detailSize"
    class="hfl-detail-drawer"
    direction="rtl"
    append-to-body
    destroy-on-close
  >
    <div
      v-loading="detailLoading"
      class="key-audit-detail hfl-detail-drawer__body"
      :aria-busy="detailLoading"
    >
      <el-alert
        v-if="detailFailed"
        :title="t('ops.audit.loadFailed')"
        type="error"
        :closable="false"
        show-icon
      />
      <div
        v-if="detail"
        class="hfl-detail-sections"
      >
        <section class="hfl-detail-section">
          <h4 class="hfl-detail-section__title">
            {{ t('ops.audit.detailSectionBasic') }}
          </h4>
          <dl class="hfl-detail-grid key-audit-detail-grid">
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('ops.audit.colAction') }}
              </dt>
              <dd class="hfl-detail-row__value">
                {{ actionLabel(detail.action) }}
              </dd>
            </div>
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('ops.audit.colResult') }}
              </dt>
              <dd class="hfl-detail-row__value">
                <el-tag
                  :type="detail.result === 'success' ? 'success' : 'danger'"
                  size="small"
                >
                  {{ resultLabel(detail.result) }}
                </el-tag>
              </dd>
            </div>
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('ops.audit.colTime') }}
              </dt>
              <dd class="hfl-detail-row__value">
                {{ formatAppDateTime(detail.created_at) }}
              </dd>
            </div>
          </dl>
        </section>
        <section class="hfl-detail-section">
          <h4 class="hfl-detail-section__title">
            {{ t('ops.audit.detailSectionRequest') }}
          </h4>
          <dl class="hfl-detail-grid key-audit-detail-grid">
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('ops.audit.detailRequestId') }}
              </dt>
              <dd class="hfl-detail-row__value key-audit-detail-code">
                {{ detail.request_id || '—' }}
              </dd>
            </div>
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('agentIntegration.auditEndpoint') }}
              </dt>
              <dd class="hfl-detail-row__value key-audit-detail-code">
                {{ [detail.request_method, detail.request_path].filter(Boolean).join(' ') || '—' }}
              </dd>
            </div>
            <div class="hfl-detail-row">
              <dt class="hfl-detail-row__label">
                {{ t('agentIntegration.auditHttpStatus') }}
              </dt>
              <dd class="hfl-detail-row__value">
                {{ detail.http_status ?? '—' }}
              </dd>
            </div>
            <div
              v-if="detail.error_code"
              class="hfl-detail-row"
            >
              <dt class="hfl-detail-row__label">
                {{ t('ops.audit.detailErrorCode') }}
              </dt>
              <dd class="hfl-detail-row__value key-audit-detail-code">
                {{ detail.error_code }}
              </dd>
            </div>
          </dl>
        </section>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.key-audit-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  margin: 0 0 16px;
}

.key-audit-filter-request { flex: 1.3 1 220px; max-width: 320px; }
.key-audit-filter-event { flex: 1 1 200px; max-width: 285px; }
.key-audit-filter-result { flex: 0 1 115px; }
.key-audit-filter-time { flex: 0 1 190px; }
.key-audit-refresh { flex: none; margin-inline-start: auto; }
.key-audit-custom-picker { width: 100%; }
.key-audit-custom-picker :deep(.el-date-editor) { width: 100%; }

.key-audit-filter-field {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.key-audit-filter-field > :deep(.el-input),
.key-audit-filter-field > :deep(.el-select) {
  flex: 1;
  min-width: 0;
}

.key-audit-events time,
.key-audit-id {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.key-audit-event-name,
.key-audit-id {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.key-audit-event-name {
  grid-area: name;
  justify-self: start;
  max-width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  font-weight: normal;
  text-align: start;
  cursor: pointer;
}

.key-audit-event-name:hover { text-decoration: underline; }
.key-audit-event-name:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}
.key-audit-id { grid-area: request; font-family: monospace; }
.key-audit-event-result { grid-area: result; justify-self: end; }
.key-audit-event-time {
  grid-area: time;
  justify-self: end;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.key-audit-events {
  min-height: 48px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.key-audit-event-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content;
  grid-template-areas: 'name result' 'request time';
  align-items: center;
  gap: 4px 12px;
  padding: 10px 6px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.key-audit-detail { min-height: 80px; }
.key-audit-detail-grid { margin: 0; }
.key-audit-detail-grid dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.key-audit-detail-code { font-family: monospace; }

.key-audit-pagination {
  flex-wrap: wrap;
  row-gap: 8px;
  justify-content: flex-end;
  margin-top: 12px;
}
</style>
