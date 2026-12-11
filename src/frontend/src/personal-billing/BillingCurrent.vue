<script setup lang="ts">
import { CreditCard, HardDrive, Network, ShieldCheck, Sparkles } from 'lucide-vue-next'
import type { Composer } from 'vue-i18n'
import { planPrice, publicGatewayCapacityMiB, type Choice, type PlanId } from './model'

const { composer } = defineProps<{
  composer: Composer
  current: { id: PlanId; storage: number; tokens: number }
  subscription: (Choice & { status: string }) | null
  inactive: boolean
  blockedExpiry?: string
  size: (value: number) => string
  number: (value: number) => string
  money: (value: number) => string
}>()
const emit = defineEmits<{ upgrade: [] }>()
const { t } = composer
</script>

<template>
  <section class="billing-card bundle-current">
    <header><span class="billing-icon"><CreditCard class="icon" /></span><h3>{{ t(inactive ? 'previousPlanLabel' : 'current') }}</h3></header>
    <div class="bundle-current-grid"><div>
      <div class="bundle-plan-name">
        {{ t(current.id) }}
        <template v-if="subscription">
          <span class="bundle-plan-cycle">{{ t(subscription.cycle) }}</span>
          <span class="billing-state" :class="{ neutral: subscription.status !== 'active', 'bc-plan-expired': subscription.status === 'expired' }">{{ t(subscription.status) }}</span>
        </template>
      </div>
      <p v-if="blockedExpiry" class="bc-original-plan-expiry">{{ blockedExpiry }}</p>
      <template v-else>
        <div v-if="subscription" class="billing-price">{{ money(planPrice(subscription)) }}<span> {{ t(subscription.cycle === 'yearly' ? 'yearRate' : 'monthRate') }}</span></div>
        <p v-else class="bc-free-plan-note">{{ t('freeNoPayment') }}</p>
        <div class="bundle-inclusions">
          <div><HardDrive class="icon" /><span><strong>{{ size(current.storage) }}</strong> {{ t('planStorageCapacity') }}</span></div>
          <div><Sparkles class="icon" /><span><strong>{{ number(current.tokens) }}</strong> {{ t('checkoutTokenQuota') }}</span></div>
          <div v-if="!inactive"><Network class="icon" aria-hidden="true" /><span><strong>{{ publicGatewayCapacityMiB }} MiB</strong> {{ t('publicGatewayCapacity') }}</span></div>
          <div><ShieldCheck class="icon" /><span>{{ t('included') }}</span></div>
        </div>
      </template>
    </div><div v-if="subscription" class="bundle-plan-meta">
      <slot name="plan-details" />
    </div>
    <div v-else class="bc-free-plan-actions">
      <button type="button" class="btn primary" @click="emit('upgrade')">{{ t('upgradePlan') }}</button>
    </div></div>
    <slot />
  </section>
</template>
