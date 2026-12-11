<script setup lang="ts">
import { ElSkeleton, ElSkeletonItem } from 'element-plus'
import { subscriptionMessage } from './messages'

defineProps<{ section: 'current' | 'usage' | 'plans'; locale: string }>()
const titles = { current: 'currentSubscription', usage: 'usage', plans: 'plansAndPricing' }
</script>

<template>
  <div class="billing-page-loading" :data-section="section">
    <h1>{{ subscriptionMessage(titles[section], locale) }}</h1>
    <ElSkeleton class="personal-subscription-skeleton" aria-hidden="true">
      <template #template>
        <div class="billing-skeleton-grid">
          <template v-if="section === 'plans'">
            <ElSkeletonItem class="billing-skeleton-heading" variant="h3" />
            <div v-for="plan in 3" :key="plan" class="hfl-card billing-skeleton-card">
              <ElSkeletonItem variant="h3" />
              <ElSkeletonItem class="billing-skeleton-price" variant="rect" />
              <ElSkeletonItem v-for="feature in 4" :key="feature" variant="text" />
              <ElSkeletonItem variant="button" />
            </div>
          </template>
          <template v-else>
            <div v-if="section === 'current'" class="hfl-card billing-skeleton-card billing-skeleton-wide">
              <ElSkeletonItem variant="h3" />
              <div class="billing-skeleton-summary">
                <ElSkeletonItem variant="rect" />
                <ElSkeletonItem variant="rect" />
              </div>
            </div>
            <div class="hfl-card billing-skeleton-card billing-skeleton-wide">
              <ElSkeletonItem variant="h3" />
              <ElSkeletonItem v-for="meter in 3" :key="meter" class="billing-skeleton-meter" variant="rect" />
            </div>
            <template v-if="section === 'usage'">
              <ElSkeletonItem class="billing-skeleton-heading" variant="h3" />
              <div v-for="metric in 6" :key="metric" class="hfl-card billing-skeleton-card">
                <ElSkeletonItem variant="h3" />
                <ElSkeletonItem variant="text" />
              </div>
            </template>
          </template>
        </div>
      </template>
    </ElSkeleton>
  </div>
</template>

<style scoped>
.billing-page-loading > h1 {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 400;
  line-height: 24px;
}

.billing-skeleton-grid,
.billing-skeleton-summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}

.billing-skeleton-summary { grid-template-columns: 1.4fr 1fr; }
.billing-skeleton-summary > * { height: 100px; }
.billing-skeleton-heading,
.billing-skeleton-wide { grid-column: 1 / -1; }
.billing-skeleton-heading,
.billing-skeleton-card :deep(.el-skeleton__h3) { width: min(60%, 180px); }

.billing-skeleton-card {
  display: grid;
  gap: 12px;
  padding: 24px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
}

.billing-skeleton-price { height: 40px; width: 55%; }
.billing-skeleton-meter { height: 48px; }

@media (prefers-reduced-motion: no-preference) {
  .billing-skeleton-card,
  .billing-skeleton-heading {
    position: relative;
    overflow: hidden;
  }

  .billing-skeleton-card::after,
  .billing-skeleton-heading::after {
    content: '';
    position: absolute;
    inset: 0;
    pointer-events: none;
    transform: translateX(-100%);
    background: linear-gradient(90deg, transparent, rgba(109, 94, 246, 0.10), transparent);
    animation: billing-skeleton-shimmer 1.15s ease-in-out infinite;
  }
}

@keyframes billing-skeleton-shimmer {
  to { transform: translateX(100%); }
}

@media (max-width: 1023px) {
  .billing-skeleton-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

@media (max-width: 700px) {
  .billing-skeleton-grid, .billing-skeleton-summary { grid-template-columns: minmax(0, 1fr); }
  .billing-skeleton-card { padding: 16px; }
}
</style>
