<script setup lang="ts">
import { computed, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ChevronRight } from 'lucide-vue-next'
import Dashboard from '../../pages/Dashboard.vue'
import type { DashboardOverview } from '../../lib/dashboardApi'
import { publicGatewayCapacityMiB, type Account, type Order, type planFor } from '../../personal-billing/model'

const props = defineProps<{ plan: ReturnType<typeof planFor>; account: Account; personal: boolean }>()
const emit = defineEmits<{ subscription: []; plans: []; usage: []; scope: []; order: [Order] }>()
const { t, locale } = useI18n()
const router = useRouter()
const stopGuard = router.beforeEach((to) => {
  if (to.path === '/') return
  if (props.personal && to.path === '/node/subscription') emit('subscription')
  else emit('scope')
  return false
})
onBeforeUnmount(stopGuard)

const numberFormat = computed(() => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 2 }))
const number = (value: number) => numberFormat.value.format(value)
const availableTokens = computed(() => ['complete', 'partial'].includes(props.account.usageStatus) ? props.account.totalTokens : null)
const tokenUsageHint = computed(() => {
  if (props.account.usageStatus === 'syncing') return 'demoUsageSyncing'
  if (availableTokens.value === null) return 'demoUsageUnknown'
  if (props.account.usageStatus === 'partial') return 'demoUsagePartial'
  return undefined
})
const subscriptionStatus = computed(() => props.account.subscription?.status)
const pendingOrder = computed(() => props.account.orders.find(order => order.status === 'pending'))
const isPreviousPlan = computed(() => subscriptionStatus.value !== undefined && subscriptionStatus.value !== 'active')
const quotaWarning = computed(() => {
  if (isPreviousPlan.value) return undefined
  const storage = props.account.storage >= props.plan.storage * 0.9
  const tokens = props.account.usageStatus === 'complete' && availableTokens.value !== null && availableTokens.value >= props.plan.tokens * 0.9
  if (storage && tokens) return 'overviewBothQuotasWarning'
  if (storage) return 'overviewStorageWarning'
  if (tokens) return 'overviewTokensWarning'
  return undefined
})

const emptySources = { total: 0, available: 0, unavailable: 0 }
const snapshot = computed<DashboardOverview>(() => ({
  sections: {
    sources: 'ready', storage: 'ready', running: 'ready', recovery: 'ready',
    quota: props.account.usageStatus === 'syncing' ? 'loading' : props.account.usageStatus === 'unknown' ? 'unavailable' : 'ready',
    repositories: 'ready', alerts: 'ready', events: 'ready', statistics: 'ready',
  },
  orgName: '',
  quotaAvailable: true,
  quotaRows: [
    { key: 'storage', labelKey: 'storage', used: props.account.storage, limit: props.plan.storage, suffix: 'GB' },
    ...(props.account.totalTokens === null ? [] : [{ key: 'tokens', labelKey: 'tokens', used: props.account.totalTokens, limit: props.plan.tokens }]),
  ],
  taskStatisticsState: 'ready' as const,
  taskStats: { total: 0, running: 0, completed: 0, failed: 0, cancelled: 0, byTaskType: {} },
  recoveryDrill24h: { total: 0, running: 0, success: 0, failed: 0, successRate: null },
  tasks7dBuckets: [],
  runningTasks: [],
  alertFiring: 0,
  productionSources: { ...emptySources, hosts: emptySources, nas: emptySources },
  recovery: { backupPoliciesEnabled: 0, recoveryConfigCount: 0, restorePlansEnabled: 0, lastRestore: null },
  storage: { usedBytes: 0, storageUsedBytes: 0, availableBytes: 0, capacityBytes: 0, repoCount: 0, capacityRepoCount: 0, coveredRepoCount: 0, pools: [], capacityMode: 'empty' as const },
  repositories: [],
  topRepos: [],
  eventsCount: 0,
  events: [],
  activeAlertsCount: 0,
  activeAlerts: [],
  isEmpty: true,
}))
</script>

<template>
  <main class="preview-overview">
    <Dashboard :key="plan.id" :overview-snapshot="snapshot">
      <template #overview-quota>
        <section v-if="personal" class="overview-plan-summary" aria-labelledby="overview-quota-title">
          <header class="overview-plan-heading">
            <h3 id="overview-quota-title">{{ t('overviewPlanAndUsage') }}</h3>
            <p class="overview-plan-identity">
              <span v-if="isPreviousPlan">{{ t('overviewPreviousPlan') }}</span>
              <strong>{{ t(plan.id) }}</strong>
              <span v-if="account.subscription">{{ t(account.subscription.cycle) }}</span>
              <span v-if="subscriptionStatus" class="overview-plan-status" :class="{ 'is-inactive': isPreviousPlan }">{{ t(subscriptionStatus) }}</span>
            </p>
          </header>
          <dl class="overview-plan-metrics" :aria-describedby="isPreviousPlan ? 'overview-previous-allowances' : undefined">
            <div>
              <dt>{{ t('usedStorage') }}</dt>
              <dd><strong>{{ number(account.storage) }}</strong><span> / {{ number(plan.storage) }} GB</span></dd>
            </div>
            <div>
              <dt>{{ t('publicGatewayCapacity') }}</dt>
              <dd><strong>0</strong><span> / {{ publicGatewayCapacityMiB }} MiB</span></dd>
            </div>
            <div>
              <dt>{{ t('tokenUsage') }}</dt>
              <dd><strong>{{ availableTokens === null ? '—' : number(availableTokens) }}</strong><span> / {{ number(plan.tokens) }}</span></dd>
              <dd v-if="tokenUsageHint" class="overview-usage-hint">{{ t(tokenUsageHint) }}</dd>
            </div>
          </dl>
          <div class="overview-plan-actions">
            <button type="button" class="btn link overview-usage-link" @click="emit('usage')">{{ t('overviewUsageDetails') }}</button>
            <button type="button" class="btn overview-plan-action" @click="account.subscription ? emit('subscription') : emit('plans')">
              {{ t(account.subscription ? 'manage' : 'overviewViewPlans') }}
              <ChevronRight :size="14" aria-hidden="true" />
            </button>
          </div>
          <p v-if="isPreviousPlan" id="overview-previous-allowances" class="overview-plan-note">{{ t('overviewPreviousAllowances') }}</p>
          <p v-else-if="quotaWarning" class="overview-plan-note overview-quota-warning" role="status">{{ t(quotaWarning) }}</p>
          <p v-if="pendingOrder" class="overview-plan-note overview-quota-warning overview-pending-order" role="status">
            <span>{{ t('overviewPendingOrder', { plan: t(pendingOrder.plan), cycle: t(pendingOrder.cycle) }) }}</span>
            <button type="button" class="btn link" @click="emit('order', pendingOrder)">{{ t('orderDetails') }}</button>
          </p>
        </section>
      </template>
    </Dashboard>
  </main>
</template>

<style scoped>
:global(html:has(.preview-overview)) { font-size: 16px; }
:global(html:has(.preview-overview) .topbar) { font-size: 13px; }

.preview-overview {
  --page-gutter: 16px;
  --color-primary: var(--purple);
  --color-primary-hover: #4e3fd4;
  --color-success: #15a45b;
  --color-warning: #e08b0b;
  --color-warning-light: #fcf3e1;
  --color-error: #e0413e;
  --color-error-light: #fdedec;
  --color-info: #2563eb;
  --color-info-light: #eff6ff;
  --color-border: var(--border);
  --color-text-tertiary: #9c9caa;
  --font-sans: Inter, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', sans-serif;
  --font-mono: ui-monospace, monospace;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: auto;
}

.preview-overview :deep(h4) { margin: 0; }

.overview-plan-summary {
  display: grid;
  grid-template-columns: minmax(0, auto) minmax(0, 1fr) auto;
  grid-template-areas:
    'plan metrics actions'
    'note note note';
  align-items: center;
  column-gap: 16px;
  padding: 10px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface, white);
  font-size: 13px;
}

.overview-plan-summary :is(h3, p, dl, dd) {
  margin: 0;
}
.overview-plan-heading {
  grid-area: plan;
  min-width: 0;
}
.overview-plan-heading h3 {
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
}
.overview-plan-heading .overview-plan-identity {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 6px;
  margin-block-start: 2px;
  color: var(--muted);
}
.overview-plan-identity strong {
  color: var(--ink);
  font-size: 17px;
  font-weight: 650;
  line-height: 1.25;
}
.overview-plan-status {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--color-success-light);
  color: var(--ink);
  font-size: 12px;
  font-weight: 600;
}
.overview-plan-status.is-inactive {
  background: var(--color-warning-light);
}
.overview-plan-metrics {
  grid-area: metrics;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, auto));
  gap: 6px 12px;
  padding-inline-start: 16px;
  border-inline-start: 1px solid var(--border);
}
.overview-plan-metrics > div {
  min-width: 0;
}
.overview-plan-metrics :is(dt, dd), .overview-usage-hint {
  color: var(--text);
}
.overview-plan-metrics dt, .overview-usage-hint {
  font-size: 12px;
}
.overview-plan-metrics dd {
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.overview-plan-metrics dd strong {
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}
.overview-pending-order {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
}

.overview-plan-actions {
  grid-area: actions;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 2px 10px;
}
.overview-plan-actions .btn {
  font-size: 12px;
  white-space: nowrap;
}
.overview-plan-actions .overview-plan-action {
  gap: 4px;
  padding-inline: 9px 7px;
  border-radius: 6px;
  background: var(--surface, white);
  font-weight: 600;
}
.overview-plan-actions .overview-usage-link {
  padding-inline: 4px;
  color: var(--text);
}
.overview-plan-actions .overview-usage-link:is(:hover, :focus-visible) {
  border-color: transparent;
  color: var(--color-primary-hover);
  text-decoration: underline;
  text-underline-offset: 3px;
}
.overview-plan-summary .overview-plan-note {
  grid-area: note;
  margin-block-start: 7px;
  color: var(--text);
  font-size: 12px;
}
.overview-plan-summary .overview-quota-warning {
  justify-self: start;
  padding-inline: 5px;
  border-radius: 4px;
  background: var(--color-warning-light);
}

@media (max-width: 1000px) {
  .overview-plan-summary {
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
      'plan actions'
      'metrics metrics'
      'note note';
  }
  .overview-plan-metrics {
    margin-block-start: 6px;
    padding-block-start: 6px;
    padding-inline-start: 0;
    border-block-start: 1px solid var(--border);
    border-inline-start: 0;
  }
}
@media (max-width: 550px) {
  .overview-plan-summary {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas: 'plan' 'metrics' 'note' 'actions';
  }
  .overview-plan-metrics {
    grid-template-columns: minmax(0, 1fr);
    gap: 3px;
  }
  .overview-plan-metrics > div {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: baseline;
    gap: 0 8px;
  }
  .overview-plan-metrics dd {
    text-align: end;
  }
  .overview-usage-hint {
    grid-column: 1 / -1;
  }
  .overview-plan-actions {
    margin-block-start: 4px;
  }
}
@media (pointer: coarse) {
  .overview-plan-actions .btn {
    min-height: 44px;
  }
}
.preview-overview :deep(a) { color: inherit; text-decoration: none; }
.preview-overview :deep(.panel-link) { color: var(--dashboard-primary); }
.preview-overview :deep(.w-5) { width: 20px; }
.preview-overview :deep(.h-5) { height: 20px; }
.preview-overview :deep(.text-emerald-600) { color: #059669; }
</style>
