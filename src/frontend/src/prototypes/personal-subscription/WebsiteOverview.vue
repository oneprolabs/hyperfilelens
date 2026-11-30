<script setup lang="ts">
import { computed, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import Dashboard from '../../pages/Dashboard.vue'
import type { DashboardOverview } from '../../lib/dashboardApi'
import { publicGatewayCapacityMb, type planFor } from './model'

const props = defineProps<{ plan: ReturnType<typeof planFor> }>()
const emit = defineEmits<{ subscription: []; scope: [] }>()
const router = useRouter()
const stopGuard = router.beforeEach((to) => {
  if (to.path === '/') return
  if (to.path === '/node/subscription') emit('subscription')
  else emit('scope')
  return false
})
onBeforeUnmount(stopGuard)

const emptySources = { total: 0, available: 0, unavailable: 0 }
const snapshot = computed<DashboardOverview>(() => ({
  sections: {
    sources: 'ready', storage: 'ready', running: 'ready', recovery: 'ready',
    quota: 'ready', repositories: 'ready', alerts: 'ready', events: 'ready', statistics: 'ready',
  },
  orgName: '',
  quotaAvailable: true,
  quotaRows: [
    { key: 'storage', labelKey: 'storage', used: 0, limit: props.plan.storage, suffix: 'GB' },
    { key: 'tokens', labelKey: 'tokens', used: 0, limit: props.plan.tokens },
    { key: 'gateway', labelKey: 'publicGatewayCapacity', used: 0, limit: publicGatewayCapacityMb, suffix: 'MB' },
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
    <Dashboard :key="plan.id" :overview-snapshot="snapshot" />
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
.preview-overview :deep(a) { color: inherit; text-decoration: none; }
.preview-overview :deep(.panel-link) { color: var(--dashboard-primary); }
.preview-overview :deep(.w-5) { width: 20px; }
.preview-overview :deep(.h-5) { height: 20px; }
.preview-overview :deep(.text-emerald-600) { color: #059669; }
</style>
