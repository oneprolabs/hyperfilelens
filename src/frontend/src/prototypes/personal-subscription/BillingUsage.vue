<script setup lang="ts">
import { ChevronRight, RefreshCw } from 'lucide-vue-next'
import type { Composer } from 'vue-i18n'
import type { PlanId } from './model'

const { composer } = defineProps<{
  composer: Composer
  view: string
  inactive: boolean
  current: { id: PlanId }
  meters: readonly {
    key: string; label: string; used: string; limit: string | null; percent: number | null
    full: boolean; notice?: string | null; note?: string | null; upgradeAction?: string | null
    breakdown?: { input: string; output: string }
  }[]
  resetDate: string
  generatedAt?: string
  usageRenewalStorageNote?: string
  href: (page: 'usage' | 'plans') => string
}>()
const emit = defineEmits<{ go: [page: 'usage' | 'plans']; refresh: [] }>()
const { t } = composer
</script>

<template>
  <section class="billing-card bundle-included" :class="{ 'bundle-usage-overview': view === 'usage', 'bc-usage-compact': inactive }" :aria-label="view === 'usage' ? t(inactive ? 'usage' : 'usageForPlan', { plan: t(current.id) }) : undefined">
    <header v-if="view !== 'usage'">
      <h3>{{ t('usageForPlan', { plan: t(current.id) }) }}</h3>
      <button type="button" class="btn link" @click="emit('go', 'usage')">{{ t('viewUsage') }}</button>
    </header>
    <div v-for="meter in meters" :key="meter.key" class="bundle-meter">
      <div class="bundle-meter-heading"><strong>{{ meter.label }}</strong><span :class="{ 'billing-state neutral': inactive && meter.key === 'token' }">{{ meter.used }}<template v-if="meter.limit !== null"> / {{ meter.limit }}</template></span></div>
      <div v-if="meter.percent !== null" class="bundle-track" :class="{ 'is-full': meter.full }" role="progressbar" :aria-label="meter.label" :aria-valuenow="meter.percent" aria-valuemin="0" aria-valuemax="100"><span :style="{ width: `${meter.percent}%` }" /></div>
      <p v-if="meter.note">{{ meter.note }}</p>
      <p v-if="view === 'usage' && !inactive && meter.key === 'token'">{{ t('nextTokenReset', { date: resetDate }) }}</p>
      <p v-if="view === 'usage' && meter.key === 'storage' && usageRenewalStorageNote">{{ usageRenewalStorageNote }}</p>
      <div v-if="meter.notice" :class="[meter.full ? 'billing-notice' : 'bc-usage-near-limit', { 'bc-quota-notice-with-action': meter.upgradeAction }]">
        <span>{{ t(meter.notice) }}</span>
        <a v-if="meter.upgradeAction" class="bc-dialog-link" :href="href('plans')" @click.left.exact.prevent="emit('go', 'plans')">{{ t(meter.upgradeAction) }}<ChevronRight class="icon" aria-hidden="true" /></a>
      </div>
      <div v-if="view === 'usage' && meter.breakdown" class="bundle-token-detail">
        <span>{{ t('input') }} <strong>{{ meter.breakdown.input }}</strong></span>
        <span>{{ t('output') }} <strong>{{ meter.breakdown.output }}</strong></span>
      </div>
    </div>
    <a v-if="view !== 'usage'" class="bc-dialog-link" :href="href('usage')" @click.left.exact.prevent="emit('go', 'usage')">{{ t('viewUsageDetails') }}<ChevronRight class="icon" aria-hidden="true" /></a>
    <footer v-if="view === 'usage'" class="bc-usage-meta">
      <span v-if="generatedAt" role="status">{{ t('usageGeneratedAt', { time: generatedAt }) }}</span>
      <button type="button" class="btn link" @click="emit('refresh')">
        <RefreshCw class="bc-usage-refresh-icon" aria-hidden="true" />
        {{ t('refreshUsage') }}
      </button>
    </footer>
  </section>
</template>
