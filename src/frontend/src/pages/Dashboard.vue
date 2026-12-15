<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, reactive, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Calculator,
  ChartSpline,
  CreditCard,
  Database,
  ListTodo,
  Logs,
  Server,
  ShieldCheck,
} from 'lucide-vue-next'
import { ElInputNumber, ElOption, ElSelect, ElTooltip } from 'element-plus'
import DashboardSectionStatus from '../components/dashboard/DashboardSectionStatus.vue'
import { currentUser, getEffectiveOrgKey } from '../composables/useAuth'
import { planRepositoryCapacity } from '../lib/capacityPlanner'
import { formatLocalDateTime } from '../lib/dateTime'
import { operationalEventDisplay, taskAlertDisplay } from '../lib/operationalEventDisplay'
import {
  loadDashboardOverview,
  type DashboardOverview,
  type DashboardSection,
  type RepoUsageRow,
  type TaskDayBucket,
} from '../lib/dashboardApi'
import type { TaskRow } from '../lib/taskApi'
import { isMonthlyAiUsage, userUsagePauseLabel, type UserUsageItem } from '../lib/userUsageApi'
import { PERSONAL_USER_QUOTA_METERS } from '../lib/personalUserQuota'
import { quotaMeterLabelKey } from '../lib/licenseQuotaDisplay'
import { accountDashboardLink } from '@ext/platform/personal-billing/contribution'

const props = defineProps<{ overviewSnapshot?: DashboardOverview }>()
const { t, te, locale } = useI18n()
const billingLink = computed(() => accountDashboardLink(locale.value))
const router = useRouter()
const isPersonal = computed(() => __HFL_EXTENSIONS_FRONTEND__
  && currentUser.value?.access_profile?.organization_mode === 'personal')

const overview = ref<DashboardOverview | null>(null)
const displayEvents = computed(() => (overview.value?.events || []).map((event) => {
  const display = operationalEventDisplay({ ...event, details: event.detail }, t)
  return { ...event, title: display.title, detail: display.details }
}))
const displayAlerts = computed(() => (overview.value?.activeAlerts || []).map((alert) => {
  const display = taskAlertDisplay({ ...alert, message: alert.detail }, t)
  return { ...alert, title: display.title, detail: display.message }
}))
let requestScope: AbortController | undefined
const retryingSections = reactive(new Set<DashboardSection>())
const sectionState = (section: DashboardSection) => overview.value?.sections[section] ?? 'loading'
const isInitialSectionLoad = (section: DashboardSection) => sectionState(section) === 'loading' && !retryingSections.has(section)
const dashboardContext = computed(() => JSON.stringify([
  currentUser.value?.id, currentUser.value?.access_profile, getEffectiveOrgKey(),
]))
const taskStatisticsReady = computed(() => overview.value?.taskStatisticsState === 'ready')
const chartHoveredIdx = ref<number | null>(null)
const capacityPlanAmount = ref(1)
const capacityPlanUnit = ref<'GB' | 'TB'>('TB')
const capacityPlanFactor = ref(1)
const capacityPlanRepositoryId = ref<number>()
const capacityPlanSafePct = 80
const attentionTextRefs = new Map<string, HTMLElement>()
const attentionTextOverflow = reactive<Record<string, boolean>>({})

function setAttentionTextRef(key: string, element: Element | null) {
  if (element instanceof HTMLElement) attentionTextRefs.set(key, element)
  else attentionTextRefs.delete(key)
}

function hasAttentionTextOverflow(key: string) {
  return Boolean(attentionTextOverflow[key])
}

function measureAttentionTextOverflow() {
  void nextTick(() => {
    for (const [key, element] of attentionTextRefs) {
      attentionTextOverflow[key] = element.scrollHeight > element.clientHeight + 1
    }
  })
}

function onAttentionResize() {
  measureAttentionTextOverflow()
}

const routes = {
  sources: '/protection/backup-sources?tab=host',
  policies: '/protection/policies',
  repositories: '/node/repositories',
  taskList: '/ops/tasks',
  recoveryDrillTasks: '/ops/tasks?task_type=restore&time_mode=24h&time_field=created',
  events: '/ops/events',
  alerts: '/ops/alerts',
  audit: '/ops/audit-logs',
  subscription: '/node/subscription',
  userUsage: '/account/usage',
} as const

const storagePath = computed(() => isPersonal.value ? routes.userUsage : routes.repositories)
const quotaPath = computed(() => isPersonal.value ? routes.userUsage : routes.subscription)
const personalQuotaItems = computed(() => PERSONAL_USER_QUOTA_METERS.flatMap(key => {
  const item = overview.value?.personalUsage?.items.find(item => item.key === key)
  return item ? [item] : []
}))
const personalStorage = computed(() => personalQuotaItems.value.find(item => item.key === 'max_storage_bytes'))

function personalUsageValue(item?: UserUsageItem, value: number | null | undefined = item?.used): string {
  if (value == null) return '—'
  if (item?.key === 'ai_tokens') return new Intl.NumberFormat(locale.value).format(value)
  if (item?.unit === 'bytes') {
    const binary = item.key === 'max_public_gateway_capacity_bytes'
    const base = binary ? 1024 : 1000
    const units = binary ? ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'] : ['B', 'kB', 'MB', 'GB', 'TB', 'PB']
    let amount = value
    let unit = 0
    while (amount >= base && unit < units.length - 1) {
      amount /= base
      unit++
    }
    return `${new Intl.NumberFormat(locale.value, { maximumFractionDigits: 2 }).format(amount)} ${units[unit]}`
  }
  return new Intl.NumberFormat(locale.value, { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

function personalUsagePct(item?: UserUsageItem): number | null {
  if (item?.used == null || item.limit == null || item.limit < 0) return null
  if (item.limit === 0) return item.used > 0 ? 100 : 0
  return Math.round(item.used / item.limit * 1000) / 10
}

function personalOverLimit(item: UserUsageItem): boolean {
  return item.limit != null && item.used != null && item.used > item.limit
}

function personalLimitLabel(item?: UserUsageItem): string {
  return item?.limit == null ? t('accountUsage.limitNotConfigured') : personalUsageValue(item, item.limit)
}

function personalMeasurementHint(item: UserUsageItem): string {
  return item.known_used > 0
    ? t('accountUsage.knownUsage', { value: personalUsageValue(item, item.known_used) })
    : t('repositoriesPage.usageUnavailable')
}

const personalRemaining = computed(() => {
  const item = personalStorage.value
  return item?.used == null || item.limit == null
    ? '—' : personalUsageValue(item, Math.max(0, item.limit - item.used))
})
const personalStoragePct = computed(() => personalUsagePct(personalStorage.value))
const displayedStoragePct = computed(() => isPersonal.value ? personalStoragePct.value : storagePct.value)

function taskOutcomesPath(day: TaskDayBucket): string {
  const params = new URLSearchParams({
    time_field: 'finished',
    time_mode: 'range',
    finished_after: day.finishedAfter,
    finished_before: day.finishedBefore,
    terminal_only: 'true',
  })
  return `${routes.taskList}?${params.toString()}`
}

function openTaskOutcomes(day: TaskDayBucket) {
  router.push(taskOutcomesPath(day))
}

function formatBytes(bytes: number): string {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let v = bytes
  let u = 0
  while (v >= 1024 && u < units.length - 1) {
    v /= 1024
    u += 1
  }
  return `${v.toFixed(v >= 10 || u === 0 ? 0 : 1)} ${units[u]}`
}

function formatGB(bytes: number): string {
  if (!bytes) return '0 GB'
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(bytes >= 10 * 1024 ** 3 ? 0 : 1)} GB`
}

function formatPct(value: number): string {
  return `${Math.min(999, Math.max(0, Math.round(value * 10) / 10))}%`
}

function repoCapacityLabel(repo: RepoUsageRow) {
  if (repo.capacityMode === 'known') return formatBytes(repo.capacityBytes)
  if (repo.capacityMode === 'pending') return t('dashboard.ribbon.usagePending')
  if (repo.capacityMode === 'unavailable') return t('repositoriesPage.capacityUnavailable')
  return t('dashboard.unlimited')
}

function repoHealthKind(repo: RepoUsageRow): 'online' | 'offline' | 'unverified' {
  const raw = String(repo.health || '').trim().toLowerCase()
  if (raw === 'offline' || raw === 'down' || raw === '0' || raw === 'false') return 'offline'
  if (raw === 'unverified' || raw === 'pending' || raw === 'pending_verification') return 'unverified'
  const status = String(repo.status || '').trim().toLowerCase()
  if (status === 'create_failed' || status === 'remove_failed' || status === 'offline' || status === 'failed') return 'offline'
  if (status === 'creating' || status === 'removing') return 'unverified'
  return 'online'
}

function repoHealthLabel(repo: RepoUsageRow) {
  const kind = repoHealthKind(repo)
  if (kind === 'offline') return t('repositoriesPage.healthOffline')
  if (kind === 'unverified') return t('repositoriesPage.healthUnverified')
  return t('repositoriesPage.healthOnline')
}

function formatTime(iso?: string) {
  return formatLocalDateTime(iso, '—', locale.value)
}

function taskTypeLabel(code: string) {
  const key = `ops.task.taskType.${code}` as const
  return te(key) ? t(key) : t('ops.task.unknownValue')
}

function formatQuotaLimit(limit: number) {
  if (limit < 0) return t('dashboard.unlimited')
  return String(limit)
}

function quotaPct(used: number, limit: number) {
  if (limit < 0) return 0
  if (!limit) return used > 0 ? 100 : 0
  return Math.min(100, Math.round((used / limit) * 100))
}

const storagePct = computed(() => {
  const s = overview.value?.storage
  if (!s?.capacityBytes) return null
  return Math.min(100, Math.round((s.usedBytes / s.capacityBytes) * 1000) / 10)
})

const capacityPlanInputBytes = computed(() => {
  const amount = Number(capacityPlanAmount.value) || 0
  const factor = Number(capacityPlanFactor.value) || 1
  const unitBytes = capacityPlanUnit.value === 'TB' ? 1024 ** 4 : 1024 ** 3
  return Math.max(0, amount) * unitBytes * Math.max(0, factor)
})

const capacityPlanRepositories = computed(() => overview.value?.repositories ?? [])

const selectedCapacityPlanRepo = computed(() => {
  const repositoryId = capacityPlanRepositoryId.value
  if (repositoryId == null) return undefined
  return capacityPlanRepositories.value.find((repo) => repo.id === repositoryId)
})

function selectCapacityPlanRepository(repositoryId: number) {
  capacityPlanRepositoryId.value = capacityPlanRepositoryId.value === repositoryId
    ? undefined
    : repositoryId
}

const capacityPlan = computed(() => {
  const repository = selectedCapacityPlanRepo.value
  if (!repository) return null
  return planRepositoryCapacity(repository, capacityPlanInputBytes.value, capacityPlanSafePct)
})

const capacityPlanProjectedBytes = computed(() => {
  return capacityPlan.value?.projectedBytes ?? 0
})

const capacityPlanPct = computed(() => {
  return capacityPlan.value?.projectedPct ?? null
})

const capacityPlanRemainingBytes = computed(() => {
  return capacityPlan.value?.remainingBytes ?? null
})

const capacityPlanStatus = computed((): 'ok' | 'warning' | 'danger' | 'neutral' => {
  return capacityPlan.value?.status ?? 'neutral'
})

const capacityPlanStatusLabel = computed(() => {
  const repository = selectedCapacityPlanRepo.value
  if (!repository) return t('dashboard.capacityPlanner.statusSelectRepository')
  if (repository.capacityMode === 'pending') return t('dashboard.capacityPlanner.statusPending')
  if (repository.capacityMode === 'unavailable') return t('dashboard.capacityPlanner.statusUnavailable')
  if (repository.capacityMode === 'unlimited') return t('dashboard.capacityPlanner.statusUnlimited')
  const pct = capacityPlanPct.value ?? 0
  if (pct >= 100) return t('dashboard.capacityPlanner.statusOver')
  if (pct >= capacityPlanSafePct) return t('dashboard.capacityPlanner.statusNear')
  return t('dashboard.capacityPlanner.statusReady')
})

const sourceAvailabilityPct = computed(() => {
  const total = overview.value?.productionSources.total ?? 0
  if (!total) return 0
  const available = overview.value?.productionSources.available ?? 0
  return Math.min(100, Math.round((available / total) * 1000) / 10)
})

const infraSourceMainValue = computed(() => {
  const available = overview.value?.productionSources.available ?? 0
  if (available > 0) return t('dashboard.ribbon.sourceAvailable', { n: available })
  return t('dashboard.ribbon.sourceAvailableEmpty')
})

const storageTotalCapacityLabel = computed(() => {
  const s = overview.value?.storage
  if (!s || s.capacityMode === 'empty') return '—'
  if (s.capacityMode === 'known') return formatGB(s.capacityBytes)
  if (s.capacityMode === 'unlimited') return t('dashboard.unlimited')
  return t('dashboard.ribbon.usagePending')
})

const capacityPlanPrimaryMetric = computed(() => {
  const repository = selectedCapacityPlanRepo.value
  if (repository?.capacityMode === 'known') {
    return {
      label: t('dashboard.capacityPlanner.projectedRate'),
      value: capacityPlanPct.value == null ? t('dashboard.capacityPlanner.notAvailable') : formatPct(capacityPlanPct.value),
    }
  }
  if (repository?.capacityMode === 'unlimited') {
    return {
      label: t('dashboard.capacityPlanner.projectedUsage'),
      value: formatBytes(capacityPlanProjectedBytes.value),
    }
  }
  return {
    label: t('dashboard.capacityPlanner.estimatedAdd'),
    value: formatBytes(capacityPlanInputBytes.value),
  }
})

const capacityPlanSecondaryMetric = computed(() => {
  const repository = selectedCapacityPlanRepo.value
  if (repository?.capacityMode === 'known') {
    return {
      label: t('dashboard.capacityPlanner.remaining'),
      value: capacityPlanRemainingBytes.value == null
        ? t('dashboard.capacityPlanner.notAvailable')
        : formatBytes(Math.max(0, capacityPlanRemainingBytes.value)),
    }
  }
  if (repository?.capacityMode === 'unlimited') {
    return {
      label: t('dashboard.capacityPlanner.capacity'),
      value: t('dashboard.unlimited'),
    }
  }
  return {
    label: t('dashboard.capacityPlanner.capacity'),
    value: repository?.capacityMode === 'pending'
      ? t('dashboard.capacityPlanner.pendingShort')
      : t('dashboard.capacityPlanner.notAvailable'),
  }
})

const visibleStorageRepos = computed(() => {
  if (selectedCapacityPlanRepo.value) return [selectedCapacityPlanRepo.value]
  return overview.value?.topRepos.slice(0, 3) ?? []
})

function formatRelativeTime(iso?: string) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const diffDays = Math.floor((Date.now() - d.getTime()) / (24 * 60 * 60 * 1000))
  if (diffDays <= 0) return t('dashboard.timeToday')
  return t('dashboard.timeDaysAgo', { n: diffDays })
}

const pipelineStep1Chip = computed(() => {
  const n = overview.value?.productionSources.total ?? 0
  if (n > 0) return t('dashboard.pipeline.step1Chip', { n })
  return t('dashboard.pipeline.step1ChipEmpty')
})

type StoragePipelineState = 'no_repos' | 'used' | 'ready'

const storagePipelineState = computed((): StoragePipelineState => {
  const s = overview.value?.storage
  if (!s?.repoCount) return 'no_repos'
  if (s.usedBytes > 0) return 'used'
  return 'ready'
})

const pipelineStep2Chip = computed(() => {
  if (isPersonal.value) {
    const item = personalStorage.value
    return item?.used == null ? t('repositoriesPage.usageUnavailable')
      : `${personalUsageValue(item)} ${t('dashboard.pipeline.step2Used')}`
  }
  const s = overview.value?.storage
  const state = storagePipelineState.value
  if (state === 'no_repos') return t('dashboard.pipeline.step2NoRepos')
  if (state === 'used' && s) return `${formatBytes(s.usedBytes)} ${t('dashboard.pipeline.step2Used')}`
  if (s) return t('dashboard.pipeline.step2Ready', { n: s.repoCount })
  return t('dashboard.pipeline.step2NoRepos')
})

const pipelineStep3Chip = computed(() => {
  const recovery = overview.value?.recovery
  if (!recovery || recovery.backupPoliciesEnabled === 0) {
    return t('dashboard.pipeline.step3ChipNoPolicy')
  }
  if (recovery.recoveryConfigCount === 0 && recovery.restorePlansEnabled === 0) {
    return t('dashboard.pipeline.step3ChipNoRecoveryPlan')
  }
  const last = recovery.lastRestore
  if (!last) return t('dashboard.pipeline.step3ChipNotDrilled')
  const time = formatRelativeTime(last.at)
  if (last.status === 'success') return t('dashboard.pipeline.step3ChipLastSuccess', { time })
  if (last.status === 'failed' || last.status === 'timeout') {
    return t('dashboard.pipeline.step3ChipLastFailed', { time })
  }
  if (last.status === 'cancelled') return t('dashboard.pipeline.step3ChipLastCancelled', { time })
  return t('dashboard.pipeline.step3ChipNotDrilled')
})

const storageRibbonBadge = computed(() => {
  if (isPersonal.value) {
    const item = personalStorage.value
    if (item?.limit == null) return t('accountUsage.limitNotConfigured')
    if (item.used == null) return t('repositoriesPage.usageUnavailable')
    if (item.used > item.limit) return t('dashboard.quotaOverLimit')
    return (personalStoragePct.value ?? 0) >= 80 ? t('dashboard.ribbon.capacityAlert') : ''
  }
  const s = overview.value?.storage
  if (!s?.repoCount) return t('dashboard.ribbon.storageEmpty')
  if (storagePct.value !== null && storagePct.value >= 80) return t('dashboard.ribbon.capacityAlert')
  return ''
})

const storageRibbonBadgeVisible = computed(() => Boolean(storageRibbonBadge.value))

const storageRibbonBadgeClass = computed(() => {
  if (isPersonal.value) return 'ribbon-card__badge--amber'
  if (!overview.value?.storage?.repoCount) return 'ribbon-card__badge--amber'
  if (storagePct.value !== null && storagePct.value >= 80) return 'ribbon-card__badge--amber ribbon-card__badge--pulse'
  return 'ribbon-card__badge--amber'
})

const storageUsedProgressLabel = computed(() => {
  if (isPersonal.value) {
    const item = personalStorage.value
    return item?.used == null
      ? item ? personalMeasurementHint(item) : t('repositoriesPage.usageUnavailable')
      : `${t('dashboard.ribbon.usedOccupied')} ${personalUsageValue(item)}`
  }
  const s = overview.value?.storage
  const used = formatBytes(s?.usedBytes ?? 0)
  return `${t('dashboard.ribbon.usedOccupied')} ${used}`
})

const slaRibbonBadge = computed(() => {
  const success = overview.value?.recoveryDrill24h?.success ?? 0
  const failed = overview.value?.recoveryDrill24h?.failed ?? 0
  if (success + failed === 0) return ''
  const rate = overview.value?.recoveryDrill24h?.successRate
  if (rate != null && rate < 90) return t('dashboard.ribbon.slaAtRisk')
  return ''
})

const slaRibbonBadgeVisible = computed(() => Boolean(slaRibbonBadge.value))

const slaRibbonBadgeClass = computed(() => 'ribbon-card__badge--amber')

const quotaItems = computed(() => (overview.value?.quotaRows ?? [])
  .filter((row) => row.limit >= 0)
  .map((row) => {
    const percentage = quotaPct(row.used, row.limit)
    return {
      key: row.key,
      label: t(row.labelKey),
      used: row.used,
      limit: row.limit,
      usedDisplay: row.usedDisplay,
      limitDisplay: row.limitDisplay,
      suffix: row.suffix,
      percentage,
      overLimit: row.used > row.limit,
    }
  })
)

const chartBuckets = computed(() => overview.value?.tasks7dBuckets ?? [])

const hasTaskOutcomes = computed(() => chartBuckets.value.some((day) => dayTotal(day) > 0))

const chartScaleMax = computed(() => {
  const dailyTotals = chartBuckets.value.map((d) => d.success + d.fail + d.cancel)
  const rawMax = Math.max(...dailyTotals, 0)
  if (rawMax <= 0) return 10
  if (rawMax <= 4) return 4
  if (rawMax <= 8) return 8
  if (rawMax <= 12) return 12
  if (rawMax <= 20) return 20
  if (rawMax <= 30) return 30
  if (rawMax <= 40) return 40
  if (rawMax <= 60) return 60
  if (rawMax <= 100) return 100
  return Math.ceil(rawMax / 20) * 20
})

const chartYTicks = computed(() => {
  const scaleMax = chartScaleMax.value
  return [
    scaleMax,
    Math.round(scaleMax * 0.75),
    Math.round(scaleMax * 0.5),
    Math.round(scaleMax * 0.25),
    0,
  ]
})

function feedSeverityClass(severity: string) {
  const level = severity.toLowerCase()
  if (level === 'critical') return 'attention-item--critical'
  if (level === 'warning') return 'attention-item--warning'
  return 'attention-item--info'
}

function alertStatusLabel(status: string) {
  return status === 'acknowledged'
    ? t('dashboard.alertStatusAcknowledged')
    : t('dashboard.alertStatusFiring')
}

function runningTaskLabel(row: TaskRow) {
  return (row.display_name || '').trim() || taskTypeLabel(row.task_type)
}

function dayTotal(day: TaskDayBucket) {
  return day.success + day.fail + day.cancel
}

function dayHeightPercent(day: TaskDayBucket) {
  const total = dayTotal(day)
  if (!total) return 0
  return (total / chartScaleMax.value) * 100
}

function daySuccessRate(day: TaskDayBucket) {
  const total = dayTotal(day)
  if (!total) return 'N/A'
  return `${((day.success / total) * 100).toFixed(1)}%`
}

function quotaBarClass(pct: number, overLimit: boolean) {
  if (overLimit) return 'quota-bar--over'
  return pct >= 80 ? 'quota-bar--warning' : 'quota-bar--normal'
}

function quotaPctClass(pct: number, overLimit: boolean) {
  if (overLimit) return 'quota-pct--over'
  return pct >= 80 ? 'quota-pct--warning' : 'quota-pct--normal'
}

function applySection(snapshot: DashboardOverview, section: DashboardSection, patch?: Partial<DashboardOverview>) {
  const current = overview.value
  overview.value = current ? {
    ...current,
    ...patch,
    sections: { ...current.sections, [section]: snapshot.sections[section] },
    ...(section === 'statistics' ? { taskStatisticsState: snapshot.taskStatisticsState } : {}),
  } : snapshot
}

function refresh() {
  requestScope?.abort()
  retryingSections.clear()
  if (props.overviewSnapshot) {
    requestScope = undefined
    overview.value = props.overviewSnapshot
    return
  }
  requestScope = new AbortController()
  overview.value = null
  void loadDashboardOverview(t, applySection, { signal: requestScope.signal })
}

async function retrySection(section: DashboardSection) {
  const scope = requestScope
  if (!scope || retryingSections.has(section) || sectionState(section) !== 'unavailable') return
  retryingSections.add(section)
  try {
    await loadDashboardOverview(t, applySection, { signal: scope.signal, section })
  } finally {
    if (requestScope === scope) retryingSections.delete(section)
  }
}

watch([dashboardContext, () => props.overviewSnapshot], refresh, { immediate: true, flush: 'sync' })
onMounted(() => window.addEventListener('resize', onAttentionResize))
onUpdated(measureAttentionTextOverflow)
onBeforeUnmount(() => {
  requestScope?.abort()
  window.removeEventListener('resize', onAttentionResize)
})
</script>

<template>
  <div class="dashboard-page" :class="{ 'dashboard-page--personal': isPersonal }">
      <!-- DataFlowPipeline -->
      <section class="pipeline">
        <div
          class="pipeline__accent"
          aria-hidden="true"
        />
        <div class="pipeline__head">
          <div>
            <h3 class="pipeline__title">
              {{ t('dashboard.pipeline.title') }}
            </h3>
            <p class="pipeline__subtitle">
              {{ t(isPersonal ? 'dashboard.personalPipelineSubtitle' : 'dashboard.pipeline.subtitle') }}
            </p>
            <RouterLink v-if="billingLink" :to="billingLink.to" class="panel-link">
              {{ billingLink.label }} <ArrowUpRight :size="14" />
            </RouterLink>
          </div>
        </div>

        <div class="pipeline__flow">
          <!-- Step 1 -->
          <div class="pipeline__step">
            <div class="pipeline__orb pipeline__orb--indigo">
              <div class="pipeline__orbit pipeline__orbit--indigo" />
              <div class="pipeline__orb-glow pipeline__orb-glow--indigo" />
              <div class="pipeline__orb-core">
                <Server class="pipeline__orb-icon" />
              </div>
              <span class="pipeline__orb-pulse">
                <span class="pipeline__orb-pulse-ring" />
                <span class="pipeline__orb-pulse-dot" />
              </span>
            </div>
            <div class="pipeline__step-text">
              <h4>{{ t('dashboard.pipeline.step1Title') }}</h4>
              <p>{{ t('dashboard.pipeline.step1Desc') }}</p>
              <div class="pipeline__chip pipeline__chip--indigo">
                <span v-if="sectionState('sources') === 'ready'">{{ pipelineStep1Chip }}</span>
                <DashboardSectionStatus v-else variant="chip" :state="sectionState('sources')" :retrying="retryingSections.has('sources')" @retry="retrySection('sources')" />
              </div>
            </div>
          </div>

          <div class="pipeline__connector">
            <div class="pipeline__connector-line">
              <div class="pipeline__connector-flow pipeline__connector-flow--indigo" />
            </div>
            <div class="pipeline__connector-badge">
              <span class="pipeline__connector-dot" />
              <span>{{ t('dashboard.pipeline.connectorBackup') }}</span>
            </div>
          </div>

          <!-- Step 2 -->
          <div class="pipeline__step">
            <div class="pipeline__orb pipeline__orb--emerald">
              <div class="pipeline__orbit pipeline__orbit--emerald" />
              <div class="pipeline__orb-glow pipeline__orb-glow--emerald" />
              <div class="pipeline__orb-core pipeline__orb-core--emerald">
                <Database class="pipeline__orb-icon pipeline__orb-icon--emerald" />
              </div>
              <span class="pipeline__orb-pulse">
                <span class="pipeline__orb-pulse-ring pipeline__orb-pulse-ring--emerald" />
                <span class="pipeline__orb-pulse-dot pipeline__orb-pulse-dot--emerald" />
              </span>
            </div>
            <div class="pipeline__step-text">
              <h4>{{ t(isPersonal ? 'licenseQuota.storageGb' : 'dashboard.pipeline.step2Title') }}</h4>
              <p>{{ t('dashboard.pipeline.step2Desc') }}</p>
              <div class="pipeline__chip pipeline__chip--emerald">
                <span v-if="sectionState('storage') === 'ready'">{{ pipelineStep2Chip }}</span>
                <DashboardSectionStatus v-else variant="chip" :state="sectionState('storage')" :retrying="retryingSections.has('storage')" @retry="retrySection('storage')" />
              </div>
            </div>
          </div>

          <div class="pipeline__connector">
            <div class="pipeline__connector-line">
              <div class="pipeline__connector-flow pipeline__connector-flow--emerald" />
            </div>
            <div class="pipeline__connector-badge pipeline__connector-badge--emerald">
              <span class="pipeline__connector-dot pipeline__connector-dot--emerald" />
              <span>{{ t('dashboard.pipeline.connectorVerify') }}</span>
            </div>
          </div>

          <!-- Step 3 -->
          <div class="pipeline__step">
            <div class="pipeline__orb pipeline__orb--indigo">
              <div class="pipeline__orbit pipeline__orbit--indigo pipeline__orbit--fast" />
              <div class="pipeline__orb-glow pipeline__orb-glow--violet" />
              <div class="pipeline__orb-core">
                <ShieldCheck class="pipeline__orb-icon" />
              </div>
              <span class="pipeline__orb-pulse">
                <span class="pipeline__orb-pulse-ring" />
                <span class="pipeline__orb-pulse-dot pipeline__orb-pulse-dot--indigo" />
              </span>
            </div>
            <div class="pipeline__step-text">
              <h4>{{ t('dashboard.pipeline.step3Title') }}</h4>
              <p>{{ t('dashboard.pipeline.step3Desc') }}</p>
              <div class="pipeline__chip pipeline__chip--indigo">
                <span v-if="sectionState('recovery') === 'ready'">{{ pipelineStep3Chip }}</span>
                <DashboardSectionStatus v-else variant="chip" :state="sectionState('recovery')" :retrying="retryingSections.has('recovery')" @retry="retrySection('recovery')" />
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- 3 Ribbon Metric Cards -->
      <div class="ribbon-grid">
        <!-- Production source -->
        <RouterLink
          :to="routes.sources"
          class="ribbon-card ribbon-card--indigo"
        >
          <div class="ribbon-card__glow ribbon-card__glow--indigo" />
          <div>
            <div class="ribbon-card__head">
              <div>
                <h3>{{ t('dashboard.ribbon.infraTitle') }}</h3>
              </div>
              <div class="ribbon-card__icon ribbon-card__icon--indigo">
                <Server class="w-5 h-5" />
              </div>
            </div>
            <DashboardSectionStatus
              v-if="isInitialSectionLoad('sources')"
              class="ribbon-card__value-row ribbon-card__skeleton"
              variant="metric"
              state="loading"
            />
            <div v-else-if="sectionState('sources') !== 'ready'" class="ribbon-card__value-row">
              {{ t(sectionState('sources') === 'forbidden' ? 'errors.codes.authForbidden' : 'errors.generic.loadFailed') }}
            </div>
            <div v-else class="ribbon-card__value-row">
              <span class="ribbon-card__value">{{ overviewSnapshot && !overview?.productionSources.total ? '—' : `${sourceAvailabilityPct}%` }}</span>
            </div>
          </div>
          <div v-if="sectionState('sources') === 'ready'" class="ribbon-card__progress-block">
            <div class="ribbon-card__progress-meta">
              <span>{{ infraSourceMainValue }}</span>
            </div>
            <div class="ribbon-track">
              <div
                class="ribbon-fill ribbon-fill--indigo"
                :style="{ width: `${sourceAvailabilityPct}%` }"
              />
            </div>
          </div>
          <div v-if="sectionState('sources') === 'ready'" class="ribbon-card__stats">
            <div>
              <span>{{ t('dashboard.ribbon.sourceTotal') }}</span>
              <strong>{{ overview?.productionSources.total ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}</strong>
            </div>
            <div>
              <span>{{ t('dashboard.ribbon.sourceAvailableLabel') }}</span>
              <strong class="text-emerald-600">{{ overview?.productionSources.available ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}</strong>
            </div>
            <div>
              <span>{{ t('dashboard.ribbon.sourceUnavailableLabel') }}</span>
              <strong :class="(overview?.productionSources.unavailable ?? 0) > 0 ? 'ribbon-stat--danger' : 'ribbon-stat--muted'">
                <span
                  class="ribbon-stat-dot"
                  :class="(overview?.productionSources.unavailable ?? 0) > 0 ? 'ribbon-stat-dot--danger' : 'ribbon-stat-dot--muted'"
                />
                {{ overview?.productionSources.unavailable ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}
              </strong>
            </div>
          </div>
        </RouterLink>

        <!-- Target storage -->
        <RouterLink
          :to="storagePath"
          class="ribbon-card ribbon-card--emerald"
        >
          <div class="ribbon-card__glow ribbon-card__glow--emerald" />
          <div>
            <div class="ribbon-card__head">
              <div>
                <h3>{{ t(isPersonal ? 'licenseQuota.storageGb' : 'dashboard.ribbon.storageTitle') }}</h3>
              </div>
              <div class="ribbon-card__icon ribbon-card__icon--emerald">
                <Database class="w-5 h-5" />
              </div>
            </div>
            <DashboardSectionStatus
              v-if="isInitialSectionLoad('storage')"
              class="ribbon-card__value-row ribbon-card__skeleton"
              variant="metric"
              state="loading"
            />
            <div v-else-if="sectionState('storage') !== 'ready'" class="ribbon-card__value-row">
              {{ t(sectionState('storage') === 'forbidden' ? 'errors.codes.authForbidden' : 'errors.generic.loadFailed') }}
            </div>
            <div v-else class="ribbon-card__value-row">
              <span class="ribbon-card__value">{{ displayedStoragePct != null ? `${displayedStoragePct}%` : isPersonal || overviewSnapshot ? '—' : '0%' }}</span>
              <span
                v-if="storageRibbonBadgeVisible"
                class="ribbon-card__badge"
                :class="storageRibbonBadgeClass"
              >
                {{ storageRibbonBadge }}
              </span>
            </div>
          </div>
          <div v-if="sectionState('storage') === 'ready'" class="ribbon-card__progress-block">
            <div class="ribbon-card__progress-meta">
              <span>{{ storageUsedProgressLabel }}</span>
            </div>
            <div class="ribbon-track">
              <div
                v-if="!isPersonal || displayedStoragePct != null"
                class="ribbon-fill ribbon-fill--indigo"
                :style="{ width: `${Math.min(100, displayedStoragePct ?? 0)}%` }"
              />
            </div>
          </div>
          <div v-if="sectionState('storage') === 'ready'" class="ribbon-card__stats">
            <template v-if="isPersonal">
              <div>
                <span>{{ t('dashboard.ribbon.used') }}</span>
                <strong class="text-emerald-600">{{ personalUsageValue(personalStorage) }}</strong>
              </div>
              <div v-if="personalStorage?.writes_paused">
                <span>{{ t('dashboard.capacityPlanner.remaining') }}</span>
                <strong>{{ t('dashboard.personalBackupPaused') }}</strong>
              </div>
              <div v-else>
                <span>{{ t('dashboard.capacityPlanner.remaining') }}</span>
                <strong class="text-emerald-600">{{ personalRemaining }}</strong>
              </div>
              <div>
                <span>{{ t('dashboard.personalStorageLimit') }}</span>
                <strong>{{ personalLimitLabel(personalStorage) }}</strong>
              </div>
            </template>
            <template v-else>
              <div>
                <span>{{ t('dashboard.ribbon.repositories') }}</span>
                <strong class="text-emerald-600">{{ overview?.storage.repoCount ?? 0 }}</strong>
              </div>
              <div>
                <span>{{ t('dashboard.ribbon.used') }}</span>
                <strong class="text-emerald-600">{{ formatGB(overview?.storage.usedBytes ?? 0) }}</strong>
              </div>
              <div>
                <span>{{ t('dashboard.ribbon.capacityTotal') }}</span>
                <strong :class="{ 'hfl-empty-mark': storageTotalCapacityLabel === '—' }">{{ storageTotalCapacityLabel }}</strong>
              </div>
            </template>
          </div>
        </RouterLink>

        <!-- Recovery drill -->
        <RouterLink
          :to="routes.recoveryDrillTasks"
          class="ribbon-card ribbon-card--indigo"
        >
          <div class="ribbon-card__glow ribbon-card__glow--indigo" />
          <div>
            <div class="ribbon-card__head">
              <div>
                <h3>{{ t('dashboard.ribbon.slaTitle') }}</h3>
              </div>
              <div class="ribbon-card__icon ribbon-card__icon--indigo">
                <ShieldCheck class="w-5 h-5" />
              </div>
            </div>
            <DashboardSectionStatus
              v-if="isInitialSectionLoad('statistics')"
              class="ribbon-card__value-row ribbon-card__skeleton"
              variant="metric"
              state="loading"
            />
            <div v-else-if="sectionState('statistics') !== 'ready'" class="ribbon-card__value-row">
              {{ t(sectionState('statistics') === 'forbidden' ? 'errors.codes.authForbidden' : 'errors.generic.loadFailed') }}
            </div>
            <div v-else class="ribbon-card__value-row">
              <span class="ribbon-card__value">
                {{ overview?.recoveryDrill24h?.successRate != null ? `${overview.recoveryDrill24h.successRate}%` : '—' }}
              </span>
              <span
                v-if="slaRibbonBadgeVisible"
                class="ribbon-card__badge"
                :class="slaRibbonBadgeClass"
              >
                {{ slaRibbonBadge }}
              </span>
            </div>
          </div>
          <div v-if="sectionState('statistics') === 'ready'" class="ribbon-card__progress-block">
            <div class="ribbon-card__progress-meta">
              <span>{{ taskStatisticsReady ? t('dashboard.ribbon.tasks24hSuccessRate') : taskStatisticsMessage }}</span>
            </div>
            <div class="ribbon-track">
              <div
                class="ribbon-fill ribbon-fill--indigo"
                :style="{ width: `${overview?.recoveryDrill24h?.successRate ?? 0}%` }"
              />
            </div>
          </div>
          <div
            v-if="taskStatisticsReady"
            class="ribbon-card__stats"
          >
            <div>
              <span>{{ t('dashboard.ribbon.succeeded') }}</span>
              <strong class="text-emerald-600">
                <span class="ribbon-stat-dot ribbon-stat-dot--success" />
                {{ overview?.recoveryDrill24h?.success ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}
              </strong>
            </div>
            <div>
              <span>{{ t('dashboard.ribbon.running') }}</span>
              <strong class="ribbon-stat--primary">
                <span class="ribbon-stat-pulse">
                  <span class="ribbon-stat-pulse__ring" />
                  <span class="ribbon-stat-pulse__dot" />
                </span>
                {{ overview?.recoveryDrill24h?.running ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}
              </strong>
            </div>
            <div>
              <span>{{ t('dashboard.ribbon.failed') }}</span>
              <strong :class="(overview?.recoveryDrill24h?.failed ?? 0) > 0 ? 'ribbon-stat--danger' : 'ribbon-stat--muted'">
                <span
                  class="ribbon-stat-dot"
                  :class="(overview?.recoveryDrill24h?.failed ?? 0) > 0 ? 'ribbon-stat-dot--danger ribbon-stat-dot--pulse' : 'ribbon-stat-dot--muted'"
                />
                {{ overview?.recoveryDrill24h?.failed ?? 0 }}{{ t('dashboard.unitCount') ? ` ${t('dashboard.unitCount')}` : '' }}
              </strong>
            </div>
          </div>
          <div
            v-else
            class="ribbon-card__stats"
            aria-live="polite"
          >
            <span class="hfl-empty-mark">—</span>
          </div>
        </RouterLink>
      </div>

      <slot name="overview-quota" />
      <!-- 3-Column Cockpit -->
      <div class="cockpit-grid" :class="{ 'cockpit-grid--external-quota': $slots['overview-quota'] }">
        <!-- Column 1: Events + Alerts -->
        <div class="cockpit-stack">
          <section class="panel panel--fixed panel--attention cockpit-events">
            <div class="panel-head panel-head--border">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <Logs :size="14" />
                </span>
                <h3 class="panel-title">
                  {{ t('dashboard.eventsTitle') }}
                </h3>
                <span
                  v-if="overview?.eventsCount"
                  class="attention-count"
                >{{ overview.eventsCount }}</span>
              </div>
              <RouterLink
                :to="routes.events"
                class="panel-link"
              >
                {{ t('dashboard.viewAllEvents') }}
                <ArrowUpRight class="panel-link__arrow" />
              </RouterLink>
            </div>
            <div class="panel-body panel-body--attention">
              <DashboardSectionStatus v-if="sectionState('events') !== 'ready'" :state="sectionState('events')" :retrying="retryingSections.has('events')" @retry="retrySection('events')" />
              <el-empty
                v-else-if="!overview?.events.length"
                :description="t('dashboard.eventsEmptyDesc')"
                :image-size="48"
                class="dashboard-panel-empty dashboard-panel-empty--attention"
              />
              <div
                v-else
                class="attention-list scrollbar"
              >
                <div
                  v-for="item in displayEvents"
                  :key="item.id"
                  class="attention-item"
                  :class="feedSeverityClass(item.severity)"
                >
                  <div class="attention-item__content">
                    <Activity class="attention-item__icon" />
                    <div>
                      <ElTooltip
                        :content="item.title"
                        placement="top-start"
                        :show-after="300"
                        :disabled="!hasAttentionTextOverflow(`event-title:${item.id}`)"
                        popper-class="dashboard-attention-tooltip"
                      >
                        <p :ref="(element) => setAttentionTextRef(`event-title:${item.id}`, element)" class="attention-item__title">{{ item.title }}</p>
                      </ElTooltip>
                      <ElTooltip
                        v-if="item.detail"
                        :content="item.detail"
                        placement="top-start"
                        :show-after="300"
                        :disabled="!hasAttentionTextOverflow(`event-detail:${item.id}`)"
                        popper-class="dashboard-attention-tooltip"
                      >
                        <span :ref="(element) => setAttentionTextRef(`event-detail:${item.id}`, element)" class="attention-item__detail">{{ item.detail }}</span>
                      </ElTooltip>
                      <span
                        v-if="item.at"
                        class="attention-item__time"
                      >{{ formatTime(item.at) }}</span>
                    </div>
                  </div>
                  <div class="attention-item__actions">
                    <RouterLink
                      :to="item.to"
                      class="attention-item__solve"
                    >
                      {{ t('dashboard.openEvent') }}
                    </RouterLink>
                  </div>
                </div>
              </div>
              <div
                v-if="overview && overview.events.length < overview.eventsCount"
                class="attention-list__summary"
              >
                <span>{{ t('dashboard.feedPreview', { shown: overview.events.length, total: overview.eventsCount }) }}</span>
              </div>
            </div>
          </section>
          <section class="panel panel--fixed panel--attention cockpit-alerts">
            <div class="panel-head panel-head--border">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <AlertTriangle :size="14" />
                </span>
                <h3 class="panel-title">
                  {{ t('dashboard.alertsTitle') }}
                </h3>
                <span
                  v-if="overview?.activeAlertsCount"
                  class="attention-count"
                >{{ overview.activeAlertsCount }}</span>
              </div>
              <RouterLink
                :to="routes.alerts"
                class="panel-link"
              >
                {{ t('dashboard.viewAllAlerts') }}
                <ArrowUpRight class="panel-link__arrow" />
              </RouterLink>
            </div>
            <div class="panel-body panel-body--attention">
              <DashboardSectionStatus v-if="sectionState('alerts') !== 'ready'" :state="sectionState('alerts')" :retrying="retryingSections.has('alerts')" @retry="retrySection('alerts')" />
              <el-empty
                v-else-if="!overview?.activeAlerts.length"
                :description="t('dashboard.alertsEmptyDesc')"
                :image-size="48"
                class="dashboard-panel-empty dashboard-panel-empty--attention"
              />
              <div
                v-else
                class="attention-list scrollbar"
              >
                <div
                  v-for="item in displayAlerts"
                  :key="item.id"
                  class="attention-item"
                  :class="feedSeverityClass(item.severity)"
                >
                  <div class="attention-item__content">
                    <AlertCircle class="attention-item__icon" />
                    <div>
                      <ElTooltip
                        :content="item.title"
                        placement="top-start"
                        :show-after="300"
                        :disabled="!hasAttentionTextOverflow(`alert-title:${item.id}`)"
                        popper-class="dashboard-attention-tooltip"
                      >
                        <p :ref="(element) => setAttentionTextRef(`alert-title:${item.id}`, element)" class="attention-item__title">{{ item.title }}</p>
                      </ElTooltip>
                      <ElTooltip
                        v-if="item.detail"
                        :content="item.detail"
                        placement="top-start"
                        :show-after="300"
                        :disabled="!hasAttentionTextOverflow(`alert-detail:${item.id}`)"
                        popper-class="dashboard-attention-tooltip"
                      >
                        <span :ref="(element) => setAttentionTextRef(`alert-detail:${item.id}`, element)" class="attention-item__detail">{{ item.detail }}</span>
                      </ElTooltip>
                      <span class="attention-item__time">
                        {{ alertStatusLabel(item.status) }}<template v-if="item.at"> · {{ formatTime(item.at) }}</template>
                      </span>
                    </div>
                  </div>
                  <div class="attention-item__actions">
                    <RouterLink
                      :to="item.to"
                      class="attention-item__solve"
                    >
                      {{ t('dashboard.openAlert') }}
                    </RouterLink>
                  </div>
                </div>
              </div>
              <div
                v-if="overview && overview.activeAlerts.length < overview.activeAlertsCount"
                class="attention-list__summary"
              >
                <span>{{ t('dashboard.feedPreview', { shown: overview.activeAlerts.length, total: overview.activeAlertsCount }) }}</span>
              </div>
            </div>
          </section>
        </div>

        <!-- Column 2: Storage + Quota -->
        <div class="cockpit-stack">
          <section v-if="!isPersonal" class="panel panel--fixed panel--storage-capacity cockpit-storage">
            <div class="panel-head panel-head--border">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <Database :size="14" />
                </span>
                <h4 class="panel-title">
                  {{ t('dashboard.storageTitle') }}
                </h4>
              </div>
              <div class="storage-capacity-head__actions">
                <RouterLink
                  :to="routes.repositories"
                  class="panel-link"
                >
                  {{ t('dashboard.viewRepos') }}
                  <ArrowUpRight class="panel-link__arrow" />
                </RouterLink>
              </div>
            </div>

            <DashboardSectionStatus v-if="sectionState('repositories') !== 'ready'" :state="sectionState('repositories')" :retrying="retryingSections.has('repositories')" @retry="retrySection('repositories')" />
            <div v-else class="storage-capacity-body">
              <section
                class="storage-capacity-repos"
                :class="{ 'storage-capacity-repos--selecting': selectedCapacityPlanRepo }"
              >
                <el-empty
                  v-if="!overview?.topRepos.length"
                  :description="t('dashboard.noRepos')"
                  :image-size="48"
                  class="dashboard-panel-empty dashboard-panel-empty--attention"
                />
                <div
                  v-else
                  class="storage-list"
                >
                  <div
                    v-for="repo in visibleStorageRepos"
                    :key="repo.id"
                    class="storage-item"
                    :class="{ 'storage-item--selected': selectedCapacityPlanRepo?.id === repo.id }"
                  >
                    <div class="storage-item__head">
                      <div class="storage-item__name">
                        <span class="storage-item__name-main">
                          <span
                            class="storage-item__health"
                            :class="`storage-item__health--${repoHealthKind(repo)}`"
                            aria-hidden="true"
                          />
                          <span class="storage-item__name-text">{{ repo.name }}</span>
                        </span>
                        <span
                          class="storage-item__health-label"
                          :class="`storage-item__health-label--${repoHealthKind(repo)}`"
                        >
                          {{ repoHealthLabel(repo) }}
                        </span>
                      </div>
                      <span
                        class="storage-item__bytes"
                        :class="{ 'storage-item__bytes--unlimited': repo.capacityMode !== 'known' }"
                      >
                        <span class="storage-item__used">{{ formatBytes(repo.usedBytes) }}</span>
                        <span
                          class="storage-item__capacity"
                          :class="{ 'hfl-empty-mark': repoCapacityLabel(repo) === '—' }"
                        >{{ repoCapacityLabel(repo) === '—' ? '—' : `/ ${repoCapacityLabel(repo)}` }}</span>
                        <span
                          v-if="repo.capacityMode === 'known' && repo.pct !== null"
                          class="storage-item__pct"
                        >
                          {{ repo.pct }}%
                        </span>
                      </span>
                      <button
                        type="button"
                        class="storage-item__plan"
                        :aria-pressed="selectedCapacityPlanRepo?.id === repo.id"
                        @click="selectCapacityPlanRepository(repo.id)"
                      >
                        {{ selectedCapacityPlanRepo?.id === repo.id
                          ? t('common.cancel')
                          : t('dashboard.capacityPlanner.plan') }}
                      </button>
                    </div>
                    <div
                      v-if="repo.capacityMode === 'known'"
                      class="storage-track"
                    >
                      <div
                        class="storage-fill"
                        :style="{ width: `${repo.pct ?? 0}%` }"
                      />
                    </div>
                  </div>
                </div>
                <p
                  v-if="visibleStorageRepos.some(repo => repo.isManaged)"
                  class="storage-usage-hint"
                >
                  {{ t('dashboard.managedStorageUsageHint') }}
                </p>
              </section>

              <section
                v-if="selectedCapacityPlanRepo"
                class="storage-capacity-planner"
                :class="{ 'storage-capacity-planner--selecting': capacityPlanRepositories.length > 0 && !selectedCapacityPlanRepo }"
              >
                <div class="storage-capacity-planner__title">
                  <span class="storage-capacity-planner__title-main">
                    <Calculator :size="13" />
                    <span>{{ t('dashboard.capacityPlanner.title') }}</span>
                  </span>
                  <span
                    v-if="selectedCapacityPlanRepo"
                    class="capacity-planner__status-chip"
                    :class="`capacity-planner__status-chip--${capacityPlanStatus}`"
                  >
                    {{ capacityPlanStatusLabel }}
                  </span>
                </div>
                <div
                  v-if="!capacityPlanRepositories.length"
                  class="capacity-planner__empty"
                >
                  <span>{{ t('dashboard.capacityPlanner.empty') }}</span>
                  <RouterLink :to="routes.repositories">
                    {{ t('dashboard.capacityPlanner.createRepository') }}
                  </RouterLink>
                </div>
                <div
                  v-else
                  class="capacity-planner__body"
                  :class="{ 'capacity-planner__body--selecting': !selectedCapacityPlanRepo }"
                >
                  <div class="capacity-planner__field">
                    <label
                      class="capacity-planner__label"
                      for="dashboard-capacity-plan-repository"
                    >
                      {{ selectedCapacityPlanRepo
                        ? t('dashboard.capacityPlanner.repository')
                        : t('dashboard.capacityPlanner.selectRepositoryTitle') }}
                    </label>
                    <ElSelect
                      id="dashboard-capacity-plan-repository"
                      v-model="capacityPlanRepositoryId"
                      class="capacity-planner__repository"
                      :aria-label="selectedCapacityPlanRepo
                        ? t('dashboard.capacityPlanner.repository')
                        : t('dashboard.capacityPlanner.selectRepositoryTitle')"
                      :placeholder="t('dashboard.capacityPlanner.selectRepository')"
                      :teleported="false"
                    >
                      <ElOption
                        v-for="repo in capacityPlanRepositories"
                        :key="repo.id"
                        :label="repo.name"
                        :value="repo.id"
                      />
                    </ElSelect>
                  </div>
                  <p
                    v-if="!selectedCapacityPlanRepo"
                    class="capacity-planner__select-hint"
                  >
                    {{ t('dashboard.capacityPlanner.selectRepositoryHint') }}
                  </p>
                  <template v-if="selectedCapacityPlanRepo">
                    <div class="capacity-planner__form">
                      <div class="capacity-planner__field">
                        <label
                          class="capacity-planner__label"
                          for="dashboard-capacity-plan-amount"
                        >
                          {{ t('dashboard.capacityPlanner.plannedAdd') }}
                        </label>
                        <div class="capacity-planner__controls">
                          <ElInputNumber
                            id="dashboard-capacity-plan-amount"
                            v-model="capacityPlanAmount"
                            class="capacity-planner__amount"
                            name="dashboard_capacity_plan_amount"
                            :aria-label="t('dashboard.capacityPlanner.plannedAdd')"
                            :min="0"
                            :step="0.1"
                            :precision="1"
                            controls-position="right"
                          />
                          <ElSelect
                            v-model="capacityPlanUnit"
                            class="capacity-planner__unit"
                            :aria-label="t('dashboard.capacityPlanner.unit')"
                            :teleported="false"
                          >
                            <ElOption
                              label="GB"
                              value="GB"
                            />
                            <ElOption
                              label="TB"
                              value="TB"
                            />
                          </ElSelect>
                        </div>
                      </div>
                      <div class="capacity-planner__field">
                        <label
                          class="capacity-planner__label"
                          for="dashboard-capacity-plan-factor"
                        >
                          {{ t('dashboard.capacityPlanner.factor') }}
                        </label>
                        <ElInputNumber
                          id="dashboard-capacity-plan-factor"
                          v-model="capacityPlanFactor"
                          class="capacity-planner__factor"
                          name="dashboard_capacity_plan_factor"
                          :aria-label="t('dashboard.capacityPlanner.factor')"
                          :min="0"
                          :step="0.1"
                          :precision="1"
                          controls-position="right"
                        />
                      </div>
                    </div>
                    <div class="capacity-planner__metrics">
                      <div class="capacity-planner__metric">
                        <span>{{ capacityPlanPrimaryMetric.label }}</span>
                        <strong>{{ capacityPlanPrimaryMetric.value }}</strong>
                      </div>
                      <div class="capacity-planner__metric">
                        <span>{{ capacityPlanSecondaryMetric.label }}</span>
                        <strong>{{ capacityPlanSecondaryMetric.value }}</strong>
                      </div>
                    </div>
                  </template>
                </div>
              </section>
            </div>
          </section>

          <section v-if="!$slots['overview-quota']" class="panel panel--fixed panel--quota cockpit-quota">
            <div class="panel-head panel-head--border">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <CreditCard :size="14" />
                </span>
                <h3 class="panel-title">
                  {{ t('dashboard.quotaTitle') }}
                </h3>
              </div>
              <RouterLink
                :to="quotaPath"
                class="panel-link"
              >
                {{ t('dashboard.viewLicense') }}
                <ArrowUpRight class="panel-link__arrow" />
              </RouterLink>
            </div>
            <DashboardSectionStatus v-if="sectionState('quota') !== 'ready'" :state="sectionState('quota')" :retrying="retryingSections.has('quota')" @retry="retrySection('quota')" />
            <div v-else-if="isPersonal" class="quota-grid scrollbar">
              <div v-for="item in personalQuotaItems" :key="item.key" class="quota-item">
                <div class="quota-item__head">
                  <span class="quota-item__label">{{ t(isMonthlyAiUsage(item) ? 'licenseQuota.monthlyAiTokens' : quotaMeterLabelKey(item.key)) }}</span>
                  <span class="quota-item__nums">
                    {{ personalUsageValue(item) }}
                    <span class="quota-item__limit">/ {{ personalLimitLabel(item) }}</span>
                    <span
                      v-if="personalUsagePct(item) != null"
                      class="quota-pct"
                      :class="quotaPctClass(personalUsagePct(item) ?? 0, personalOverLimit(item))"
                    >{{ personalOverLimit(item) ? t('dashboard.quotaOverLimit') : `${personalUsagePct(item)}%` }}</span>
                  </span>
                </div>
                <div class="quota-track">
                  <div
                    v-if="personalUsagePct(item) != null"
                    class="quota-bar"
                    :class="quotaBarClass(personalUsagePct(item) ?? 0, personalOverLimit(item))"
                    :style="{ width: `${Math.min(100, personalUsagePct(item) ?? 0)}%` }"
                  />
                </div>
                <p v-if="userUsagePauseLabel(item)" class="personal-quota-hint">{{ t(userUsagePauseLabel(item)!) }}</p>
                <p v-if="item.used === null" class="personal-quota-hint">{{ personalMeasurementHint(item) }}</p>
              </div>
            </div>
            <div
              v-else-if="quotaItems.length"
              class="quota-grid scrollbar"
            >
              <div
                v-for="q in quotaItems"
                :key="q.key"
                class="quota-item"
              >
                <div class="quota-item__head">
                  <ElTooltip
                    :content="q.label"
                    placement="top"
                    :enterable="true"
                    :show-after="200"
                  >
                    <span class="quota-item__label">{{ q.label }}</span>
                  </ElTooltip>
                  <span class="quota-item__nums">
                    {{ q.usedDisplay ?? q.used }}
                    <span class="quota-item__limit">
                      / {{ q.limitDisplay ?? formatQuotaLimit(q.limit) }}
                    </span>
                    <span
                      v-if="q.suffix"
                      class="quota-item__unit"
                    >{{ q.suffix }}</span>
                    <span
                      class="quota-pct"
                      :class="quotaPctClass(q.percentage, q.overLimit)"
                    >
                      {{ q.overLimit ? t('dashboard.quotaOverLimit') : `${q.percentage}%` }}
                    </span>
                  </span>
                </div>
                <div class="quota-track">
                  <div
                    class="quota-bar"
                    :class="quotaBarClass(q.percentage, q.overLimit)"
                    :style="{ width: `${q.percentage}%` }"
                  />
                </div>
              </div>
            </div>
            <el-empty
              v-else
              :description="t('dashboard.quotaAllUnlimited')"
              :image-size="48"
              class="dashboard-panel-empty dashboard-panel-empty--quota"
            />
          </section>
        </div>

        <!-- Column 3: Running Tasks + Chart -->
        <div class="cockpit-stack">
          <section class="panel panel--fixed cockpit-running">
            <div class="panel-head panel-head--border">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <ListTodo :size="14" />
                </span>
                <h4 class="panel-title">
                  {{ t('dashboard.runningTasksTitle') }}
                </h4>
              </div>
              <RouterLink
                :to="routes.taskList"
                class="panel-link"
              >
                {{ t('dashboard.linkTasks') }}
                <ArrowUpRight class="panel-link__arrow" />
              </RouterLink>
            </div>
            <DashboardSectionStatus v-if="sectionState('running') !== 'ready'" :state="sectionState('running')" :retrying="retryingSections.has('running')" @retry="retrySection('running')" />
              <el-empty
              v-else-if="!overview?.runningTasks.length"
              :description="t('dashboard.noRunningBackupTasks')"
              :image-size="48"
              class="dashboard-panel-empty dashboard-panel-empty--running"
            />
            <div
              v-else
              class="running-list scrollbar"
            >
              <div
                v-for="task in overview?.runningTasks ?? []"
                :key="task.id"
                class="running-item"
              >
                <div class="running-item__head">
                  <span class="running-item__name">{{ runningTaskLabel(task) }}</span>
                </div>
                <div class="running-item__meta">
                  <span>{{ taskTypeLabel(task.task_type) }}</span>
                  <span :class="{ 'hfl-empty-mark': !(task.started_at || task.created_at) }">{{ formatTime(task.started_at || task.created_at) }}</span>
                </div>
              </div>
            </div>
          </section>

          <section class="panel panel--fixed panel--chart cockpit-chart">
            <div class="panel-head panel-head--border panel-head--chart">
              <div class="panel-head__left">
                <span
                  class="panel-head-icon"
                  aria-hidden="true"
                >
                  <ChartSpline :size="14" />
                </span>
                <h3 class="panel-title">
                  {{ t('dashboard.chartTasks7d') }}
                </h3>
              </div>
              <RouterLink
                :to="routes.taskList"
                class="panel-link"
              >
                {{ t('dashboard.linkTasks') }}
                <ArrowUpRight class="panel-link__arrow" />
              </RouterLink>
            </div>

            <div
              v-if="!taskStatisticsReady"
              class="dashboard-panel-empty dashboard-task-statistics-state"
            >
              <DashboardSectionStatus variant="chart" :state="sectionState('statistics')" :retrying="retryingSections.has('statistics')" @retry="retrySection('statistics')" />
            </div>
            <div
              v-else-if="hasTaskOutcomes"
              class="chart-area"
            >
              <div class="chart-plot">
                <div
                  v-for="(tick, idx) in chartYTicks"
                  :key="idx"
                  class="chart-y-row"
                  :style="{ top: `${(idx / 4) * 100}%` }"
                >
                  <span class="chart-y-label">{{ tick }}</span>
                  <div class="chart-y-line" />
                </div>
                <div class="chart-bars">
                  <HflPopover
                    v-for="(day, idx) in chartBuckets"
                    :key="day.label"
                    trigger="hover"
                    placement="top"
                    :show-after="0"
                    :width="280"
                    :fallback-placements="['bottom']"
                    popper-class="dashboard-chart-outcome-popper"
                  >
                    <template #reference>
                      <div
                        class="chart-col"
                        role="link"
                        tabindex="0"
                        :aria-label="t('dashboard.goTo', { target: `${day.label} ${t('dashboard.linkTasks')}` })"
                        @click="openTaskOutcomes(day)"
                        @mouseenter="chartHoveredIdx = idx"
                        @mouseleave="chartHoveredIdx = null"
                        @keydown.enter.prevent="openTaskOutcomes(day)"
                        @keydown.space.prevent="openTaskOutcomes(day)"
                      >
                        <div
                          class="chart-col__pillar"
                          :style="{ height: `${dayHeightPercent(day)}%` }"
                        >
                          <div
                            v-if="dayTotal(day) > 0"
                            class="chart-pillar"
                            :class="{ 'chart-pillar--hover': chartHoveredIdx === idx }"
                          >
                            <div
                              v-if="day.cancel > 0"
                              class="chart-seg chart-seg--cancel"
                              :style="{ height: `${(day.cancel / dayTotal(day)) * 100}%` }"
                            />
                            <div
                              v-if="day.fail > 0"
                              class="chart-seg chart-seg--fail"
                              :style="{ height: `${(day.fail / dayTotal(day)) * 100}%` }"
                            />
                            <div
                              v-if="day.success > 0"
                              class="chart-seg chart-seg--success"
                              :style="{ height: `${(day.success / dayTotal(day)) * 100}%` }"
                            />
                          </div>
                          <div
                            v-else
                            class="chart-zero"
                          />
                        </div>
                        <span
                          class="chart-x-label"
                          :class="{ 'chart-x-label--active': chartHoveredIdx === idx }"
                        >
                          {{ day.label }}
                        </span>
                      </div>
                    </template>
                    <div class="chart-inline-tip">
                      <div class="chart-inline-tip__head">
                        <span class="chart-inline-tip__date">{{ day.label }}</span>
                        <span class="chart-inline-tip__rate">
                          <span class="chart-inline-tip__rate-label">{{ t('dashboard.chartSuccessRate') }}</span>
                          {{ daySuccessRate(day) }}
                        </span>
                      </div>
                      <div class="chart-inline-tip__metrics">
                        <div class="chart-inline-tip__metric chart-inline-tip__metric--success">
                          <span>{{ t('dashboard.chartSuccess') }}</span>
                          <strong>{{ day.success }}</strong>
                        </div>
                        <div class="chart-inline-tip__metric chart-inline-tip__metric--fail">
                          <span>{{ t('dashboard.chartFailed') }}</span>
                          <strong>{{ day.fail }}</strong>
                        </div>
                        <div class="chart-inline-tip__metric chart-inline-tip__metric--cancel">
                          <span>{{ t('dashboard.chartCancelled') }}</span>
                          <strong>{{ day.cancel }}</strong>
                        </div>
                      </div>
                    </div>
                  </HflPopover>
                </div>
              </div>
            </div>

            <el-empty
              v-else
              :description="t('dashboard.chartEmptyDesc')"
              :image-size="48"
              class="dashboard-panel-empty dashboard-panel-empty--attention"
            />

            <div
              v-if="hasTaskOutcomes"
              class="chart-legend"
            >
              <div class="chart-legend__item">
                <span class="chart-legend__swatch chart-legend__swatch--success" />
                <span>{{ t('dashboard.chartSuccess') }}</span>
              </div>
              <div class="chart-legend__item">
                <span class="chart-legend__swatch chart-legend__swatch--fail" />
                <span>{{ t('dashboard.chartFailed') }}</span>
              </div>
              <div class="chart-legend__item">
                <span class="chart-legend__swatch chart-legend__swatch--cancel" />
                <span>{{ t('dashboard.chartCancelled') }}</span>
              </div>
            </div>
          </section>
        </div>
      </div>
  </div>
</template>

<style scoped>
.dashboard-page {
  --dashboard-primary: var(--color-primary, #5c5cff);
  --dashboard-primary-hover: var(--color-primary-hover, #4848e6);
  --dashboard-primary-strong: color-mix(in srgb, var(--dashboard-primary) 86%, #000);
  --dashboard-primary-soft: color-mix(in srgb, var(--dashboard-primary) 10%, #fff);
  --dashboard-primary-tint: color-mix(in srgb, var(--dashboard-primary) 18%, #fff);
  --dashboard-primary-border: color-mix(in srgb, var(--dashboard-primary) 20%, #fff);
  --dashboard-primary-glow: color-mix(in srgb, var(--dashboard-primary) 8%, transparent);
  --dashboard-primary-mid: color-mix(in srgb, var(--dashboard-primary) 76%, #fff);
  --dashboard-primary-pulse: color-mix(in srgb, var(--dashboard-primary) 62%, #fff);
  --dashboard-success: var(--color-success);
  --dashboard-success-soft: color-mix(in srgb, var(--dashboard-success) 10%, #fff);
  --dashboard-success-strong: color-mix(in srgb, var(--dashboard-success) 70%, #000);
  --dashboard-success-border: color-mix(in srgb, var(--dashboard-success) 24%, #fff);
  --dashboard-success-mid: color-mix(in srgb, var(--dashboard-success) 68%, #fff);
  --dashboard-success-glow: color-mix(in srgb, var(--dashboard-success) 10%, transparent);
  --dashboard-warning: var(--color-warning);
  --dashboard-warning-soft: var(--color-warning-light);
  --dashboard-warning-strong: color-mix(in srgb, var(--dashboard-warning) 72%, #000);
  --dashboard-warning-border: color-mix(in srgb, var(--dashboard-warning) 28%, #fff);
  --dashboard-warning-mid: color-mix(in srgb, var(--dashboard-warning) 70%, #fff);
  --dashboard-warning-glow: color-mix(in srgb, var(--dashboard-warning) 10%, transparent);
  --dashboard-error: var(--color-error);
  --dashboard-error-soft: var(--color-error-light);
  --dashboard-error-strong: color-mix(in srgb, var(--dashboard-error) 72%, #000);
  --dashboard-error-border: color-mix(in srgb, var(--dashboard-error) 24%, #fff);
  --dashboard-error-mid: color-mix(in srgb, var(--dashboard-error) 68%, #fff);
  --dashboard-error-glow: color-mix(in srgb, var(--dashboard-error) 10%, transparent);
  --dashboard-info: var(--color-info, var(--dashboard-primary));
  --dashboard-info-soft: var(--color-info-light, var(--dashboard-primary-soft));
  --dashboard-info-strong: color-mix(in srgb, var(--dashboard-info) 72%, #000);
  --dashboard-info-border: color-mix(in srgb, var(--dashboard-info) 22%, #fff);
  box-sizing: border-box;
  width: 100%;
  min-height: calc(var(--app-viewport-height) - var(--topnav-height, var(--app-header-height)) - 2 * var(--page-gutter));
  padding: var(--page-gutter);
  background: #f2f3f5;
  color: #1d2129;
  font-family: var(--font-sans);
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  display: flex;
  flex-direction: column;
  gap: 1.5rem;
}

/* ---- DataFlowPipeline ---- */
.pipeline {
  position: relative;
  background: #fff;
  border: 1px solid #dde1e6;
  border-radius: 1rem;
  padding: 1.5rem 2rem;
  box-shadow: 0 2px 12px rgba(31, 35, 41, 0.02);
  overflow: hidden;
}

.pipeline__accent {
  position: absolute;
  inset-inline: 0;
  top: 0;
  height: 3px;
  background: linear-gradient(to right, var(--dashboard-primary-mid), var(--dashboard-success), var(--dashboard-primary));
  opacity: 0.9;
}

.pipeline__head {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding-bottom: 1.25rem;
  margin-bottom: 1.25rem;
  border-bottom: 1px solid #f3f4f6;
}

@media (min-width: 640px) {
  .pipeline__head {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
  }
}

.pipeline__title {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: #1d2129;
}

.pipeline__subtitle {
  margin: 0.125rem 0 0;
  font-size: 13px;
  font-weight: 400;
  line-height: 1.6;
  color: #86909c;
}

.pipeline__flow {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2rem;
  padding: 0.5rem 0;
}

@media (min-width: 1024px) {
  .pipeline__flow {
    flex-direction: row;
    justify-content: space-between;
    gap: 0;
  }
}

.pipeline__step {
  flex: 1;
  max-width: 280px;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.pipeline__orb {
  position: relative;
  width: 6rem;
  height: 6rem;
  margin-bottom: 1rem;
  display: flex;
  align-items: center;
  justify-content: center;
}

.pipeline__orbit {
  position: absolute;
  inset: 0;
  border-radius: 9999px;
  border: 2px dashed var(--dashboard-primary-border);
  animation: spin 20s linear infinite;
}

.pipeline__orbit--emerald {
  border-color: var(--dashboard-success-border);
  animation-duration: 24s;
}

.pipeline__orbit--fast {
  animation-duration: 18s;
}

.pipeline__orb-glow {
  position: absolute;
  inset: 0.5rem;
  border-radius: 9999px;
  background: linear-gradient(to top right, var(--dashboard-primary-glow), color-mix(in srgb, var(--dashboard-primary) 5%, transparent));
  filter: blur(2px);
}

.pipeline__orb-glow--emerald {
  background: linear-gradient(to top right, var(--dashboard-success-glow), color-mix(in srgb, var(--dashboard-success) 5%, transparent));
}

.pipeline__orb-glow--violet {
  background: linear-gradient(to top right, var(--dashboard-primary-glow), color-mix(in srgb, var(--dashboard-primary) 5%, transparent));
}

.pipeline__orb-core {
  position: absolute;
  inset: 0.5rem;
  background: #fff;
  border-radius: 9999px;
  border: 1px solid var(--dashboard-primary-border);
  box-shadow: 0 4px 6px rgba(0, 0, 0, 0.05);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: transform 0.3s;
}

.pipeline__orb-core--emerald {
  border-color: var(--dashboard-success-border);
}

.pipeline__orb:hover .pipeline__orb-core {
  transform: scale(1.05);
}

.pipeline__orb-icon {
  width: 2.25rem;
  height: 2.25rem;
  color: var(--dashboard-primary);
  animation: pulse 2s infinite;
}

.pipeline__orb-icon--emerald {
  color: var(--dashboard-success-strong);
  animation: none;
}

.pipeline__orb-pulse {
  position: absolute;
  bottom: 0.5rem;
  right: 0.5rem;
  display: flex;
  width: 0.75rem;
  height: 0.75rem;
}

.pipeline__orb-pulse-ring {
  position: absolute;
  inset: 0;
  border-radius: 9999px;
  background: var(--dashboard-primary-pulse);
  opacity: 0.75;
  animation: ping 1s cubic-bezier(0, 0, 0.2, 1) infinite;
}

.pipeline__orb-pulse-ring--emerald {
  background: var(--dashboard-success-mid);
}

.pipeline__orb-pulse-dot {
  position: relative;
  width: 0.75rem;
  height: 0.75rem;
  border-radius: 9999px;
  background: var(--dashboard-primary);
}

.pipeline__orb-pulse-dot--emerald {
  background: var(--dashboard-success);
}

.pipeline__orb-pulse-dot--indigo {
  background: var(--dashboard-primary-mid);
}

.pipeline__step-text {
  text-align: center;
}

.pipeline__step-code {
  font-size: 11px;
  font-weight: 600;
  color: var(--dashboard-primary-mid);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  font-family: var(--font-mono);
}

.pipeline__step-code--emerald {
  color: var(--dashboard-success);
}

.pipeline__step-text h4 {
  margin: 0.125rem 0 0;
  font-size: 14px;
  font-weight: 500;
  color: #1d2129;
}

.pipeline__step-text p {
  margin: 0.25rem 0 0;
  font-size: 13px;
  line-height: 1.5;
  color: #86909c;
}

.pipeline__chip {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  margin-top: 0.75rem;
  padding: 0.25rem 0.625rem;
  border-radius: 9999px;
  font-size: 12px;
  font-weight: 600;
}

.pipeline__chip--indigo {
  background: var(--dashboard-primary-soft);
  color: var(--dashboard-primary-strong);
  border: 1px solid var(--dashboard-primary-border);
}

.pipeline__chip--emerald {
  background: var(--dashboard-success-soft);
  color: var(--dashboard-success-strong);
  border: 1px solid var(--dashboard-success-border);
}

.pipeline__connector {
  flex: 1;
  min-width: 120px;
  width: 100%;
  position: relative;
  height: 2.5rem;
  display: flex;
  align-items: center;
  justify-content: center;
}

.pipeline__connector-line {
  position: absolute;
  inset-inline: 0;
  height: 2px;
  background: #f3f4f6;
  overflow: hidden;
}

.pipeline__connector-flow {
  position: absolute;
  inset-block: 0;
  width: 5rem;
  background: linear-gradient(to right, transparent, var(--dashboard-primary-pulse), transparent);
  animation: flow 3.5s linear infinite;
}

.pipeline__connector-flow--emerald {
  background: linear-gradient(to right, transparent, var(--dashboard-success-mid), transparent);
  animation-delay: 1s;
}

.pipeline__connector-badge {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.25rem 0.875rem;
  background: #f8f9fc;
  border: 1px solid rgba(229, 231, 235, 0.9);
  border-radius: 9999px;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
  font-size: 12px;
  font-weight: 600;
  color: #4e5969;
}

.pipeline__connector-dot {
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 9999px;
  background: var(--dashboard-primary-mid);
  animation: pulse 2s infinite;
}

.pipeline__connector-dot--emerald {
  background: var(--dashboard-success);
}

@media (min-width: 768px) and (max-width: 1023.98px) {
  .pipeline {
    padding: 1.25rem 1.5rem;
  }

  .pipeline__head {
    padding-bottom: 0.875rem;
    margin-bottom: 0.875rem;
  }

  .pipeline__flow {
    flex-direction: row;
    justify-content: space-between;
    gap: 0;
    padding: 0.25rem 0;
  }

  .pipeline__step {
    max-width: 190px;
    min-width: 0;
  }

  .pipeline__orb {
    width: 4rem;
    height: 4rem;
    margin-bottom: 0.625rem;
  }

  .pipeline__orbit,
  .pipeline__orb-glow,
  .pipeline__orb-pulse {
    display: none;
  }

  .pipeline__orb-core {
    inset: 0;
    border: 0;
    border-radius: 0.75rem;
    background: var(--dashboard-primary-soft);
    box-shadow: none;
  }

  .pipeline__orb-core--emerald {
    background: var(--dashboard-success-soft);
  }

  .pipeline__orb-icon {
    width: 1.5rem;
    height: 1.5rem;
    animation: none;
  }

  .pipeline__step-text p {
    font-size: 12px;
    line-height: 1.4;
  }

  .pipeline__chip {
    margin-top: 0.5rem;
    padding: 0.1875rem 0.5rem;
    font-size: 12px;
  }

  .pipeline__connector {
    flex: 0.6 1 80px;
    min-width: 48px;
  }

  .pipeline__connector-badge {
    padding: 0.1875rem 0.5rem;
    font-size: 12px;
  }

  .pipeline__connector-flow,
  .pipeline__connector-dot {
    animation: none;
  }
}

@media (max-width: 767.98px) {
  .pipeline {
    padding: 1rem;
    border-radius: 0.75rem;
    box-shadow: none;
  }

  .pipeline__accent {
    height: 2px;
    background: var(--dashboard-primary);
  }

  .pipeline__head {
    padding-bottom: 0.75rem;
    margin-bottom: 0;
  }

  .pipeline__flow {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 24px minmax(0, 1fr) 24px minmax(0, 1fr);
    align-items: stretch;
    gap: 4px;
    padding: 0;
  }

  .pipeline__step {
    display: flex;
    max-width: none;
    align-items: center;
    gap: 0;
    padding: 0.5rem 0;
  }

  .pipeline__orb {
    width: 48px;
    height: 48px;
    margin-bottom: 0.5rem;
    justify-self: center;
  }

  .pipeline__orbit,
  .pipeline__orb-glow,
  .pipeline__orb-pulse {
    display: none;
  }

  .pipeline__orb-core {
    inset: 0;
    border: 0;
    border-radius: 0.5rem;
    background: var(--dashboard-primary-soft);
    box-shadow: none;
  }

  .pipeline__orb-core--emerald {
    background: var(--dashboard-success-soft);
  }

  .pipeline__orb-icon {
    width: 20px;
    height: 20px;
    animation: none;
  }

  .pipeline__step-text {
    width: 100%;
    min-width: 0;
    text-align: center;
  }

  .pipeline__step-text h4 {
    margin-top: 0;
    font-size: 13px;
    font-weight: 600;
    line-height: 1.35;
    overflow-wrap: anywhere;
  }

  .pipeline__step-text p {
    margin-top: 0.125rem;
    font-size: 12px;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .pipeline__chip {
    justify-content: center;
    width: 100%;
    max-width: 100%;
    min-height: 38px;
    box-sizing: border-box;
    margin-top: 0.375rem;
    padding: 0.1875rem 0.375rem;
    border-radius: 0.375rem;
    font-size: 12px;
    line-height: 1.25;
    text-align: center;
    white-space: normal;
    overflow-wrap: anywhere;
  }

  .pipeline__connector {
    display: flex;
    min-width: 0;
    width: 100%;
    height: 48px;
    align-items: center;
    justify-content: center;
    align-self: start;
    margin-top: 0.5rem;
  }

  .pipeline__connector-line {
    position: relative;
    inset: auto;
    width: 100%;
    height: 1px;
    overflow: visible;
    background: var(--color-border, #dde1e6);
  }

  .pipeline__connector-line::after {
    position: absolute;
    top: 50%;
    right: 0;
    width: 6px;
    height: 6px;
    border-top: 1px solid var(--color-text-tertiary, #a6a6b0);
    border-right: 1px solid var(--color-text-tertiary, #a6a6b0);
    content: '';
    transform: translateY(-50%) rotate(45deg);
  }

  .pipeline__connector-flow,
  .pipeline__connector-badge {
    display: none;
  }

  .pipeline__connector-dot {
    animation: none;
  }
}

@media (max-width: 479.98px) {
  .pipeline__step-text p {
    display: none;
  }
}

@media (max-width: 1023.98px) and (prefers-reduced-motion: reduce) {
  .pipeline__orbit,
  .pipeline__orb-icon,
  .pipeline__orb-pulse-ring,
  .pipeline__connector-flow,
  .pipeline__connector-dot {
    animation: none;
  }
}

/* ---- Ribbon Cards ---- */
.ribbon-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 1.5rem;
}

@media (min-width: 768px) {
  .ribbon-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

.ribbon-card {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 220px;
  padding: 1.25rem;
  border-radius: 0.75rem;
  border: 1px solid #dde1e6;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
  text-decoration: none;
  color: inherit;
  overflow: hidden;
  transition: box-shadow 0.3s;
}

.ribbon-card:hover {
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.08);
}

.ribbon-card--indigo {
  border-left: 4px solid var(--dashboard-primary);
}

.ribbon-card--emerald {
  border-left: 4px solid var(--dashboard-success);
}

.ribbon-card--amber {
  border-left: 4px solid var(--dashboard-warning);
}

.ribbon-card__glow {
  position: absolute;
  top: 0;
  right: 0;
  width: 8rem;
  height: 8rem;
  border-bottom-left-radius: 100%;
  pointer-events: none;
}

.ribbon-card__glow--indigo {
  background: linear-gradient(to bottom left, color-mix(in srgb, var(--dashboard-primary) 5%, transparent), transparent);
}

.ribbon-card__glow--emerald {
  background: linear-gradient(to bottom left, color-mix(in srgb, var(--dashboard-success) 5%, transparent), transparent);
}

.ribbon-card__glow--amber {
  background: linear-gradient(to bottom left, color-mix(in srgb, var(--dashboard-warning) 5%, transparent), transparent);
}

.ribbon-card__head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
}

.ribbon-card__head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: #1d2129;
}

.ribbon-card__icon {
  padding: 0.625rem;
  border-radius: 0.5rem;
  transition: transform 0.3s;
}

.ribbon-card:hover .ribbon-card__icon {
  transform: scale(1.1);
}

.ribbon-card__icon--indigo {
  background: var(--dashboard-primary-soft);
  color: var(--dashboard-primary);
}

.ribbon-card__icon--emerald {
  background: var(--dashboard-success-soft);
  color: var(--dashboard-success-strong);
}

.ribbon-card__icon--amber {
  background: var(--dashboard-warning-soft);
  color: var(--dashboard-warning-strong);
}

.ribbon-card__value-row {
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
  margin-top: 1rem;
}

.ribbon-card__skeleton {
  display: block;
}

.ribbon-card__value {
  font-size: 24px;
  font-weight: 600;
  letter-spacing: -0.01em;
  font-variant-numeric: tabular-nums;
  color: #1d2129;
}

.ribbon-card__badge {
  font-size: 12px;
  padding: 0.125rem 0.5rem;
  border-radius: 9999px;
  font-weight: 600;
}

.ribbon-card__badge--indigo {
  background: var(--dashboard-primary-soft);
  color: var(--dashboard-primary-strong);
  border: 1px solid var(--dashboard-primary-border);
}

.ribbon-card__badge--amber {
  background: var(--dashboard-warning-soft);
  color: var(--dashboard-warning-strong);
  border: 1px solid var(--dashboard-warning-border);
}

.ribbon-card__badge--emerald {
  background: var(--dashboard-success-soft);
  color: var(--dashboard-success-strong);
  border: 1px solid var(--dashboard-success-border);
}

.ribbon-card__badge--pulse {
  animation: pulse 2s infinite;
}

.ribbon-card__progress-block {
  margin-top: 1rem;
}

.ribbon-card__progress-meta {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #86909c;
  font-weight: 500;
  margin-bottom: 0.375rem;
}

.ribbon-card__meta-accent--indigo {
  color: var(--dashboard-primary);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.ribbon-card__meta-accent--emerald {
  color: var(--dashboard-success-strong);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.ribbon-card__meta-accent--amber {
  color: var(--dashboard-warning-strong);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.ribbon-track {
  height: 0.375rem;
  border-radius: 9999px;
  background: #f3f4f6;
  overflow: hidden;
}

.ribbon-fill {
  height: 100%;
  border-radius: 9999px;
  transition: width 1s;
}

.ribbon-fill--indigo-cyan {
  background: linear-gradient(to right, var(--dashboard-primary-mid), #06b6d4);
}

.ribbon-fill--emerald {
  background: linear-gradient(to right, var(--dashboard-success), var(--dashboard-success-mid));
}

.ribbon-fill--amber {
  background: linear-gradient(to right, var(--dashboard-warning), var(--dashboard-warning-mid));
}

.ribbon-fill--indigo {
  background: linear-gradient(to right, var(--dashboard-primary-mid), var(--dashboard-primary));
}

.ribbon-card__stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.5rem;
  margin-top: 1rem;
  padding-top: 0.75rem;
  border-top: 1px solid #f1f5f9;
}

.ribbon-card__stats > div {
  display: flex;
  flex-direction: column;
}

.ribbon-card__stats > div:not(:first-child) {
  border-left: 1px solid #f1f5f9;
  padding-left: 0.5rem;
}

.ribbon-card__stats span:first-child {
  font-size: 12px;
  color: #86909c;
  font-weight: 500;
  line-height: 1.3;
}

.ribbon-card__stats strong {
  display: flex;
  align-items: center;
  gap: 0.25rem;
  margin-top: 0.125rem;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: #1d2129;
}

.ribbon-stat--danger {
  color: var(--dashboard-error) !important;
}

.ribbon-stat--muted {
  color: #86909c !important;
}

.ribbon-stat--slate {
  color: #86909c !important;
}

.ribbon-stat-dot {
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 9999px;
  flex-shrink: 0;
}

.ribbon-stat-dot--success {
  background: var(--dashboard-success);
}

.ribbon-stat-dot--danger {
  background: var(--dashboard-error);
}

.ribbon-stat-dot--muted {
  background: #cbd5e1;
}

.ribbon-stat-dot--pulse {
  animation: pulse 2s infinite;
}

.ribbon-stat-pulse {
  position: relative;
  display: flex;
  width: 0.375rem;
  height: 0.375rem;
}

.ribbon-stat-pulse__ring {
  position: absolute;
  inset: 0;
  border-radius: 9999px;
  background: var(--dashboard-primary-pulse);
  opacity: 0.75;
  animation: ping 1s infinite;
}

.ribbon-stat-pulse__dot {
  position: relative;
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 9999px;
  background: var(--dashboard-primary);
}

.ribbon-stat--primary {
  color: var(--dashboard-primary) !important;
}

/* ---- Cockpit ---- */
.cockpit-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 1.5rem;
  align-items: stretch;
}

@media (min-width: 1024px) {
  .cockpit-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    grid-template-rows: minmax(300px, auto) minmax(300px, auto);
  }

  .cockpit-stack {
    display: contents;
  }

  .cockpit-events {
    grid-column: 1;
    grid-row: 1;
  }

  .cockpit-alerts {
    grid-column: 1;
    grid-row: 2;
  }

  .cockpit-storage {
    grid-column: 2;
    grid-row: 1;
  }

  .cockpit-quota {
    grid-column: 2;
    grid-row: 2;
  }

  .cockpit-grid--external-quota .cockpit-storage {
    grid-row: 1 / span 2;
  }

  .cockpit-running {
    grid-column: 3;
    grid-row: 1;
  }

  .cockpit-chart {
    grid-column: 3;
    grid-row: 2;
  }

  .dashboard-page--personal .cockpit-quota {
    grid-column: 2;
    grid-row: 1;
  }

  .dashboard-page--personal .cockpit-chart {
    grid-column: 2 / 4;
  }
}

.personal-quota-hint {
  margin: 0.5rem 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.cockpit-stack {
  display: flex;
  flex-direction: column;
  gap: 1.5rem;
}

@media (min-width: 1024px) {
  .cockpit-stack {
    display: contents;
  }
}

.panel {
  display: flex;
  flex-direction: column;
  padding: 1.25rem;
  border-radius: 0.75rem;
  border: 1px solid #eaecef;
  background: #fff;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  min-width: 0;
}

.panel--attention {
  overflow: hidden;
}

@media (min-width: 1024px) {
  .panel--fixed {
    min-height: 300px;
    height: 300px;
    overflow: hidden;
  }

  .panel--storage-capacity {
    min-height: 300px;
    height: auto;
    overflow: visible;
  }

  .cockpit-events,
  .cockpit-alerts {
    height: auto;
    min-height: 300px;
    max-height: min(480px, calc(100vh - 180px));
    align-self: start;
  }

  .cockpit-quota,
  .cockpit-chart {
    height: 100%;
    min-height: 300px;
  }

  .cockpit-running {
    min-height: 300px;
    height: auto;
  }
}

@media (max-width: 1023px) {
  .panel--attention {
    max-height: min(480px, 58vh);
  }
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  flex-shrink: 0;
}

.panel-head--border {
  padding-bottom: 0.75rem;
  border-bottom: 1px solid #f2f4f7;
  margin-bottom: 1rem;
}

.panel-head--chart {
  flex-wrap: wrap;
  gap: 0.75rem;
}

.panel-head__left {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.panel-head-icon {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  color: var(--dashboard-primary);
}

.panel-title {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: #1d2129;
}

.panel-link {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  font-size: 13px;
  font-weight: 500;
  color: var(--dashboard-primary);
  text-decoration: none;
}

.panel-link__arrow {
  width: 0.875rem;
  height: 0.875rem;
  flex-shrink: 0;
  transition: transform 0.2s ease;
}

.panel-link:hover {
  color: var(--dashboard-primary-hover);
}

.panel-link:hover .panel-link__arrow {
  transform: translate(0.125rem, -0.125rem);
}

.panel-body--attention {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

/* ---- Attention ---- */
.attention-count {
  background: var(--dashboard-error-soft);
  color: var(--dashboard-error);
  font-size: 12px;
  padding: 0.125rem 0.5rem;
  border-radius: 9999px;
  font-weight: 600;
}

.dashboard-panel-empty {
  flex: 1;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1.5rem 0;
}

.dashboard-task-statistics-state {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
  text-align: center;
}

.dashboard-panel-empty :deep(.el-empty__image) {
  width: auto;
  height: auto;
}

.dashboard-panel-empty--attention :deep(.el-empty__image) {
  width: auto;
  height: auto;
}

.dashboard-panel-empty--running :deep(.el-empty__image) {
  width: auto;
  height: auto;
}

.dashboard-panel-empty :deep(.el-empty__description) {
  margin-top: 12px;
}

.dashboard-panel-empty :deep(.el-empty__description p) {
  margin: 0;
  max-width: 18rem;
  font-size: 13px;
  line-height: 1.5;
  color: var(--el-text-color-secondary, #86909c);
}

.attention-list {
  display: flex;
  flex-direction: column;
  gap: 0.625rem;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.attention-list__summary {
  flex-shrink: 0;
  padding-top: 0.625rem;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.attention-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.875rem;
  border-radius: 0.5rem;
  border: 1px solid;
  font-size: 13px;
  line-height: 1.5;
}

.attention-item--critical {
  background: color-mix(in srgb, var(--dashboard-error-soft) 72%, transparent);
  border-color: var(--dashboard-error-border);
  color: var(--dashboard-error-strong);
}

.attention-item--warning {
  background: color-mix(in srgb, var(--dashboard-warning-soft) 72%, transparent);
  border-color: var(--dashboard-warning-border);
  color: var(--dashboard-warning-strong);
}

.attention-item--info {
  background: color-mix(in srgb, var(--dashboard-info-soft) 72%, transparent);
  border-color: var(--dashboard-info-border);
  color: var(--dashboard-info-strong);
}

.attention-item__content {
  display: flex;
  gap: 0.625rem;
  min-width: 0;
  flex: 1 1 auto;
}

.attention-item__icon {
  width: 1rem;
  height: 1rem;
  flex-shrink: 0;
  margin-top: 0.125rem;
}

.attention-item--critical .attention-item__icon {
  color: var(--dashboard-error);
}

.attention-item--warning .attention-item__icon {
  color: var(--dashboard-warning);
}

.attention-item__title {
  margin: 0;
  font-weight: 600;
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  line-clamp: 1;
}

.attention-item__detail,
.attention-item__time {
  display: block;
  margin-top: 0.125rem;
  font-size: 12px;
  color: #86909c;
}

.attention-item__detail {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow-wrap: anywhere;
}

:global(.dashboard-attention-tooltip) {
  max-width: min(420px, calc(100vw - 32px));
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.5;
}

.attention-item__actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-shrink: 0;
}

.attention-item__solve {
  padding: 0.25rem 0.625rem;
  font-size: 12px;
  font-weight: 500;
  border-radius: 4px;
  background: #fff;
  border: 1px solid #e5e7eb;
  color: #374151;
  text-decoration: none;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
}

.attention-item__solve:hover {
  background: #f9fafb;
}

/* ---- Storage ---- */
.panel--storage-capacity {
  overflow: hidden;
}

.storage-capacity-head__actions {
  display: inline-flex;
  min-width: 0;
  flex-shrink: 0;
  align-items: center;
  justify-content: flex-end;
  gap: 0.625rem;
}

.storage-capacity-head__actions .capacity-planner__status-chip {
  max-width: 118px;
}

.storage-capacity-body {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  gap: 0.625rem;
}

.storage-capacity-planner {
  display: flex;
  flex-shrink: 0;
  min-width: 0;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.625rem;
  border: 1px solid #eef2f7;
  border-radius: 8px;
  background: #fafbfc;
}

.storage-capacity-planner--selecting {
  flex: 1;
}

.storage-capacity-planner__title {
  display: flex;
  min-width: 0;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  color: #4e5969;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.2;
}

.storage-capacity-planner__title-main {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 0.375rem;
}

.storage-capacity-planner__title .capacity-planner__status-chip {
  max-width: 124px;
}

.storage-capacity-planner__title svg {
  flex-shrink: 0;
  color: var(--dashboard-primary);
}

.storage-capacity-repos {
  display: flex;
  flex: 1 1 72px;
  flex-direction: column;
}

.storage-capacity-repos--selecting {
  flex: 0 0 auto;
}

.storage-empty {
  text-align: center;
  padding: 0.5rem 0;
  color: #86909c;
  font-size: 13px;
}

.storage-list {
  display: flex;
  flex-direction: column;
  gap: 0.625rem;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.storage-usage-hint {
  flex-shrink: 0;
  margin: 0.625rem 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.storage-item {
  font-size: 13px;
  min-width: 0;
}

.storage-item--selected {
  padding: 0.25rem 0.625rem;
  border-radius: 6px;
  background: color-mix(in srgb, var(--dashboard-primary-soft) 38%, transparent);
}

.storage-item__head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content max-content;
  align-items: center;
  gap: 0.75rem;
  font-weight: 500;
}

.storage-item__name {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  font-size: 13px;
  color: #1d2129;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.storage-item__name-main {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 0.375rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.storage-item__health {
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 9999px;
  background: var(--dashboard-success);
  flex-shrink: 0;
}

.storage-item__health--offline {
  background: var(--dashboard-error);
}

.storage-item__health--unverified {
  background: var(--dashboard-warning);
}

.storage-item__name-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.storage-item__health-label {
  display: inline-flex;
  min-height: 18px;
  align-items: center;
  padding: 0 0.375rem;
  border: 1px solid var(--dashboard-success-border);
  border-radius: 999px;
  background: var(--dashboard-success-soft);
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
  color: var(--dashboard-success-strong);
}

.storage-item__health-label--offline {
  border-color: var(--dashboard-error-border);
  background: var(--dashboard-error-soft);
  color: var(--dashboard-error);
}

.storage-item__health-label--unverified {
  border-color: var(--dashboard-warning-border);
  background: var(--dashboard-warning-soft);
  color: var(--dashboard-warning-strong);
}

.storage-item__bytes {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: nowrap;
  justify-content: flex-end;
  gap: 0.25rem;
  min-width: 0;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: #1d2129;
  text-align: right;
  white-space: nowrap;
}

.storage-item__used {
  color: #1d2129;
}

.storage-item__capacity {
  font-weight: 500;
  color: #86909c;
}

.storage-item__bytes--unlimited .storage-item__capacity {
  color: #64748b;
}

.storage-item__plan {
  min-height: 28px;
  padding: 0.25rem 0.5rem;
  border: 1px solid var(--dashboard-primary);
  border-radius: 5px;
  background: transparent;
  color: var(--dashboard-primary);
  cursor: pointer;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.storage-item__plan:hover,
.storage-item__plan:focus-visible {
  background: var(--dashboard-primary);
  color: var(--el-bg-color);
  outline: none;
}

.storage-item__pct {
  font-size: 12px;
  font-weight: 600;
  color: var(--dashboard-primary);
}

.storage-track {
  height: 0.375rem;
  border-radius: 9999px;
  background: #f3f4f6;
  overflow: hidden;
}

.storage-fill {
  height: 100%;
  border-radius: 9999px;
  background: var(--dashboard-primary);
  transition: width 0.7s;
}

/* ---- Capacity planner ---- */
.panel--capacity-planner {
  overflow: hidden;
}

.capacity-planner__status-chip {
  flex-shrink: 0;
  max-width: 44%;
  min-height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0.125rem 0.5rem;
  border-radius: 9999px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 600;
}

.capacity-planner__status-chip--ok {
  background: var(--dashboard-success-soft);
  color: var(--dashboard-success-strong);
}

.capacity-planner__status-chip--warning {
  background: var(--dashboard-warning-soft);
  color: var(--dashboard-warning-strong);
}

.capacity-planner__status-chip--danger {
  background: var(--dashboard-error-soft);
  color: var(--dashboard-error);
}

.capacity-planner__status-chip--neutral {
  background: #f2f3f5;
  color: #4e5969;
}

.capacity-planner__hint {
  flex-shrink: 0;
  max-width: 44%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: #86909c;
}

.capacity-planner__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 0.625rem;
}

.capacity-planner__form {
  display: grid;
  grid-template-columns: minmax(0, 1.45fr) minmax(96px, 0.55fr);
  align-items: end;
  gap: 0.625rem;
}

.panel--storage-capacity .capacity-planner__form {
  grid-template-columns: minmax(0, 1fr) 96px;
  gap: 0.625rem;
}

.capacity-planner__field {
  min-width: 0;
}

.capacity-planner__label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
  color: #4e5969;
}

.panel--storage-capacity .capacity-planner__label {
  font-size: 11px;
}

.capacity-planner__controls {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 72px;
  gap: 0.5rem;
  min-width: 0;
}

.panel--storage-capacity .capacity-planner__controls {
  grid-template-columns: minmax(86px, 1fr) 72px;
  gap: 0.5rem;
}

.capacity-planner__amount,
.capacity-planner__unit,
.capacity-planner__factor,
.capacity-planner__repository {
  width: 100%;
}

.capacity-planner__amount :deep(.el-input__wrapper),
.capacity-planner__unit :deep(.el-select__wrapper),
.capacity-planner__factor :deep(.el-input__wrapper),
.capacity-planner__repository :deep(.el-select__wrapper) {
  min-height: 30px;
}

.panel--storage-capacity .capacity-planner__amount :deep(.el-input__wrapper),
.panel--storage-capacity .capacity-planner__unit :deep(.el-select__wrapper),
.panel--storage-capacity .capacity-planner__factor :deep(.el-input__wrapper),
.panel--storage-capacity .capacity-planner__repository :deep(.el-select__wrapper) {
  min-height: 28px;
}

.capacity-planner__empty {
  margin: 0;
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.5;
}

.capacity-planner__body--selecting {
  justify-content: center;
}

.capacity-planner__select-hint {
  margin: 0;
  color: var(--el-text-color-secondary);
  font-size: 11px;
  line-height: 1.4;
}

.capacity-planner__empty {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem 0.5rem;
}

.capacity-planner__empty a {
  color: var(--dashboard-primary);
  font-weight: 600;
}

.capacity-planner__summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  min-height: 28px;
  padding: 0.25rem 0.5rem;
  border-radius: 8px;
  background: var(--dashboard-success-soft);
  color: var(--dashboard-success-strong);
}

.capacity-planner__summary span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
}

.capacity-planner__summary strong {
  flex-shrink: 0;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.capacity-planner__metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.5rem;
}

.panel--storage-capacity .capacity-planner__metrics {
  gap: 0.5rem;
}

.capacity-planner__metric {
  min-width: 0;
  padding: 0.375rem 0.5rem;
  border: 1px solid #f2f4f7;
  border-radius: 8px;
  background: #fafbfc;
}

.panel--storage-capacity .capacity-planner__metric {
  padding: 0.375rem 0.5rem;
  background: #fff;
}

.capacity-planner__metric span {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: #86909c;
}

.panel--storage-capacity .capacity-planner__metric span {
  font-size: 11px;
}

.capacity-planner__metric strong {
  display: block;
  margin-top: 0.125rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: #1d2129;
}

.panel--storage-capacity .capacity-planner__metric strong {
  font-size: 12px;
}

@media (max-width: 767px) {
  .capacity-planner__form {
    grid-template-columns: 1fr;
    gap: 0.5rem;
  }
}

/* ---- Quota ---- */
.panel--quota .quota-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 1.25rem 2rem;
  flex: 1;
  align-content: start;
  overflow-y: auto;
}

@media (min-width: 480px) {
  .panel--quota .quota-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.dashboard-page--personal .panel--quota .quota-grid {
  grid-template-columns: minmax(0, 1fr);
}

.dashboard-page--personal .quota-item__head {
  flex-direction: column;
  align-items: stretch;
  gap: 0.25rem;
}

.dashboard-page--personal .quota-item__label {
  white-space: normal;
}

.dashboard-page--personal .quota-item__nums {
  text-align: right;
  white-space: normal;
  overflow-wrap: anywhere;
}

.quota-item__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  min-width: 0;
  font-size: 13px;
  font-weight: 500;
  margin-bottom: 0.375rem;
  gap: 0.5rem;
}

.quota-item__label {
  flex: 1 1 auto;
  min-width: 0;
  color: #4e5969;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quota-item__nums {
  flex: 0 0 auto;
  font-variant-numeric: tabular-nums;
  color: #1d2129;
  font-size: 12px;
  white-space: nowrap;
}

.quota-item__limit {
  color: #86909c;
  font-weight: 400;
}

.quota-item__unit {
  font-size: 12px;
  color: #86909c;
  margin-left: 0.125rem;
}

.quota-pct {
  margin-left: 0.5rem;
  font-size: 12px;
  padding: 0.125rem 0.375rem;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
}

.quota-pct--normal {
  background: #f3f4f6;
  color: #4b5563;
}

.quota-pct--warning {
  background: color-mix(in srgb, var(--dashboard-warning-soft) 78%, transparent);
  color: var(--dashboard-warning);
  font-weight: 600;
}

.quota-pct--over {
  background: color-mix(in srgb, var(--dashboard-warning-soft) 78%, transparent);
  color: var(--dashboard-warning);
  font-weight: 600;
}

.quota-track {
  height: 0.5rem;
  border-radius: 9999px;
  background: #f3f4f6;
  overflow: hidden;
}

.quota-bar {
  height: 100%;
  border-radius: 9999px;
  transition: width 1s;
}

.quota-bar--normal {
  background: linear-gradient(to right, var(--dashboard-primary), var(--dashboard-primary-mid));
}

.quota-bar--warning {
  background: linear-gradient(to right, var(--dashboard-warning), var(--dashboard-warning-mid));
}

.quota-bar--over {
  background: linear-gradient(to right, var(--dashboard-warning), var(--dashboard-warning-mid));
}

/* ---- Running Jobs ---- */
.running-list {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.running-item {
  font-size: 13px;
  border-bottom: 1px dashed #f3f4f6;
  padding-bottom: 0.75rem;
}

.running-item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.running-item__head {
  display: flex;
  justify-content: space-between;
  margin-bottom: 0.25rem;
  font-weight: 500;
}

.running-item__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 160px;
  color: #1d2129;
}

.running-item__meta {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #86909c;
}

/* ---- Chart ---- */
.chart-inline-tip {
  display: flex;
  flex-direction: column;
  gap: 0.625rem;
  box-sizing: border-box;
  width: 100%;
  padding: 0.75rem;
  font-variant-numeric: tabular-nums;
}

:global(.dashboard-chart-outcome-popper.el-popper) {
  --dashboard-primary: var(--color-primary, #5c5cff);
  --dashboard-primary-strong: color-mix(in srgb, var(--dashboard-primary) 86%, #000);
  --dashboard-primary-soft: color-mix(in srgb, var(--dashboard-primary) 10%, #fff);
  --dashboard-primary-border: color-mix(in srgb, var(--dashboard-primary) 20%, #fff);
  --dashboard-success: var(--color-success);
  --dashboard-error: var(--color-error);
  padding: 0;
  border: 1px solid var(--dashboard-primary-border);
  border-radius: 0.625rem;
  background: #fff;
  box-shadow: 0 8px 20px rgba(15, 23, 42, 0.12);
}

:global(.dashboard-chart-outcome-popper.el-popper .el-popper__arrow::before) {
  border-color: var(--dashboard-primary-border);
  background: #fff;
}

.chart-inline-tip__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  width: 100%;
  padding-bottom: 0.5rem;
  border-bottom: 1px solid var(--dashboard-primary-border);
}

.chart-inline-tip__date {
  color: var(--dashboard-primary-strong);
  font-size: 13px;
  font-weight: 700;
}

.chart-inline-tip__metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.375rem;
  width: 100%;
}

.chart-inline-tip__metric {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
  min-width: 0;
  padding: 0.25rem 0.5rem;
  font-size: 11px;
  font-weight: 600;
}

.chart-inline-tip__metric strong {
  font-size: 15px;
  line-height: 1.2;
}

.chart-inline-tip__metric--success {
  color: var(--dashboard-success);
}

.chart-inline-tip__metric--fail {
  color: var(--dashboard-error);
}

.chart-inline-tip__metric--cancel {
  color: #64748b;
}

.chart-inline-tip__metric--success strong,
.chart-inline-tip__metric--fail strong,
.chart-inline-tip__metric--cancel strong {
  font-weight: 800;
}

.chart-inline-tip__rate {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  background: var(--dashboard-primary-soft);
  color: var(--dashboard-primary-strong);
  border: 1px solid var(--dashboard-primary-border);
  padding: 0.1875rem 0.4375rem;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}

.chart-inline-tip__rate-label {
  font-weight: 600;
}

.chart-area {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  padding-left: 1.75rem;
  padding-right: 0.25rem;
  margin-top: 0.25rem;
  min-height: 0;
}

.chart-plot {
  position: relative;
  height: 135px;
  width: 100%;
}

.chart-y-row {
  position: absolute;
  inset-inline: 0;
  display: flex;
  align-items: center;
  pointer-events: none;
}

.chart-y-label {
  position: absolute;
  left: -1.75rem;
  width: 1.5rem;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: #86909c;
  text-align: right;
  padding-right: 0.25rem;
}

.chart-y-line {
  flex: 1;
  border-top: 1px dashed #f2f4f7;
  height: 0;
}

.chart-bars {
  position: absolute;
  inset: 0;
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
}

.chart-col {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  height: 100%;
  justify-content: flex-end;
  cursor: pointer;
}

.chart-col:focus-visible {
  outline: 2px solid var(--dashboard-primary);
  outline-offset: 2px;
}

.chart-col__pillar {
  width: 24px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  position: relative;
  z-index: 1;
}

.chart-pillar {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  overflow: hidden;
  border-radius: 4px 4px 0 0;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
  transition: all 0.3s;
}

.chart-pillar--hover {
  box-shadow: 0 0 12px color-mix(in srgb, var(--dashboard-success) 25%, transparent);
  filter: saturate(1.1);
  transform: scaleX(1.05);
}

.chart-seg {
  width: 100%;
}

.chart-seg--cancel {
  background: linear-gradient(to top, #64748b, #94a3b8);
  border-bottom: 1px solid rgba(255, 255, 255, 0.05);
}

.chart-seg--fail {
  background: linear-gradient(to top, var(--dashboard-error), var(--dashboard-error-mid));
  border-bottom: 1px solid rgba(255, 255, 255, 0.05);
}

.chart-seg--success {
  background: linear-gradient(to top, var(--dashboard-success), var(--dashboard-success-mid));
}

.chart-zero {
  width: 1rem;
  height: 3px;
  background: rgba(226, 232, 240, 0.8);
  border-radius: 9999px;
  margin: 0 auto;
}

.chart-x-label {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: #86909c;
  margin-top: 0.5rem;
  transition: color 0.2s;
  user-select: none;
}

.chart-x-label--active {
  color: var(--dashboard-primary);
  font-weight: 600;
}

.chart-legend {
  margin-top: 0.75rem;
  padding-top: 0.625rem;
  border-top: 1px solid #f2f4f7;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 1.5rem;
  font-size: 12px;
  font-weight: 500;
  color: #86909c;
}

.chart-legend__item {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.chart-legend__swatch {
  width: 0.75rem;
  height: 0.75rem;
  border-radius: 3px;
}

.chart-legend__swatch--success {
  background: linear-gradient(to top right, var(--dashboard-success), var(--dashboard-success-mid));
  box-shadow: 0 1px 2px color-mix(in srgb, var(--dashboard-success) 20%, transparent);
}

.chart-legend__swatch--fail {
  background: linear-gradient(to top right, var(--dashboard-error), var(--dashboard-error-mid));
  box-shadow: 0 1px 2px color-mix(in srgb, var(--dashboard-error) 20%, transparent);
}

.chart-legend__swatch--cancel {
  background: linear-gradient(to top right, #64748b, #94a3b8);
  box-shadow: 0 1px 2px rgba(100, 116, 139, 0.2);
}

@keyframes ping {
  75%,
  100% {
    transform: scale(2);
    opacity: 0;
  }
}

@keyframes pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.6;
  }
}

@keyframes spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

@keyframes flow {
  from {
    transform: translateX(-100%);
  }
  to {
    transform: translateX(400%);
  }
}
</style>
