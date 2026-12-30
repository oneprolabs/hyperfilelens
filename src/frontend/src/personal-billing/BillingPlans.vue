<script setup lang="ts">
import { ArrowLeft } from 'lucide-vue-next'
import type { Composer } from 'vue-i18n'
import { planPrice, publicGatewayCapacityMiB, yearlySavings, type Choice, type Cycle, type DisplayPlan, type PlanId } from './model'

const { composer } = defineProps<{
  composer: Composer
  storage: number | null
  renewalOnly: boolean
  subscription: Choice | null
  current: { id: PlanId }
  selectedPlan?: PlanId
  visiblePlans: readonly DisplayPlan[]
  planButton: (plan: PlanId) => { label: string; disabled: boolean; accessibleName?: string }
  size: (value: number) => string
  number: (value: number) => string
  money: (value: number) => string
  billingMoney: (value: number) => string
}>()
const cycle = defineModel<Cycle>({ required: true })
const emit = defineEmits<{ back: []; usage: []; pick: [plan: PlanId] }>()
const { t } = composer
const priceFor = (plan: DisplayPlan, cycle: Cycle) => plan.prices ? (plan.prices[cycle] ?? 0) / 100 : planPrice({ plan: plan.id, cycle })
</script>

<template>
  <section class="billing-shop" aria-labelledby="plans-title">
    <div class="bc-page-head"><button type="button" class="btn icon-only" :aria-label="t('back')" @click="emit('back')"><ArrowLeft class="icon" /></button><h2>{{ t(renewalOnly ? 'renewalPlanSelection' : subscription ? 'change' : 'comparePlans') }}</h2></div>
    <div class="billing-shop-heading">
      <div class="billing-shop-intro">
        <h2 id="plans-title">{{ t(renewalOnly ? 'eligibleRenewalPlans' : 'plans') }}</h2>
        <p>{{ renewalOnly ? t('eligibleRenewalPlansNote', { used: storage == null ? '—' : size(storage) }) : t('planSharedCapabilities') }}</p>
        <p>{{ t('usdTaxInclusive') }} · {{ t('turnOffRenewalAnytime') }}</p>
      </div>
      <fieldset class="billing-cycle-picker">
        <legend class="billing-sr">{{ t('interval') }}</legend>
        <label v-for="interval in ['monthly', 'yearly'] as const" :key="interval">
          <input v-model="cycle" type="radio" name="cycle" :value="interval">
          <span>
            <span class="billing-cycle-name">{{ t(interval) }}</span>
            <small v-if="interval === 'yearly'" class="yearly-savings-badge">{{ t('yearlySavingsBadge') }}</small>
          </span>
        </label>
      </fieldset>
    </div>
    <slot name="plan-status" />
    <p v-if="renewalOnly && !visiblePlans.length" class="billing-notice">{{ t('noEligibleRenewalPlans', { used: storage === null ? '—' : size(storage) }) }}</p>
    <div v-else class="billing-shop-grid" :class="{ 'paid-plans': subscription && !renewalOnly, 'bc-eligible-plans': renewalOnly }">
      <article v-for="plan in visiblePlans" :key="plan.id" class="billing-card billing-shop-plan" :class="{ 'is-free': plan.id === 'free', 'is-recommended': plan.id === (selectedPlan ?? 'plus') }">
        <div class="billing-shop-plan-heading"><h3>{{ plan.name ?? t(plan.id) }}</h3><span v-if="plan.id === current.id && (renewalOnly || !subscription || cycle === subscription.cycle)" class="billing-state neutral">{{ t(renewalOnly ? 'previousPlanLabel' : 'current') }}</span><span v-else-if="plan.id === selectedPlan" class="bundle-popular">{{ t('selectedPlan') }}</span><span v-else-if="!selectedPlan && plan.id === 'plus'" class="bundle-popular">{{ t('recommended') }}</span></div>
        <p class="billing-shop-description">{{ plan.description ?? t(`${plan.id}Copy`) }}</p>
        <div class="billing-shop-price">{{ plan.id !== 'free' && cycle === 'yearly' ? billingMoney(priceFor(plan, cycle) / 12) : money(priceFor(plan, cycle)) }}<span v-if="plan.id !== 'free'">&nbsp;{{ t('monthRate') }}</span></div>
        <div class="billing-shop-interval">
          <p>{{ plan.id !== 'free' && cycle === 'yearly' ? t('annually', { price: billingMoney(priceFor(plan, cycle)) }) : t(plan.id === 'free' ? 'noMethod' : 'monthlyBill') }}</p>
          <p v-if="!plan.prices && cycle === 'yearly' && yearlySavings(plan.id) > 0" class="plan-yearly-savings">{{ t('yearlySavingsAmount', { price: money(yearlySavings(plan.id)) }) }}</p>
        </div>
        <ul class="billing-shop-core">
          <li><strong>{{ size(plan.storage) }}</strong> {{ t('planStorageCapacity') }}
            <i18n-t v-if="storage !== null && storage > plan.storage" keypath="planStorageOver" tag="span" :i18n="composer" :id="`storage-${plan.id}`" class="plan-storage-fit over-capacity">
              <template #used>{{ size(storage) }}</template>
              <template #excess><strong>{{ size(storage - plan.storage) }}</strong></template>
            </i18n-t>
            <span v-else-if="storage !== null && storage > 0" :id="`storage-${plan.id}`" class="plan-storage-fit">{{ t('planStorageFits', { used: size(storage), remaining: size(Math.round((plan.storage - storage) * 100) / 100) }) }}</span>
          </li>
          <li>
            <strong>{{ number(plan.tokens) }}</strong> {{ t('checkoutTokenQuota') }}
          </li>
          <li><strong>{{ number(plan.gatewayMiB ?? publicGatewayCapacityMiB) }} MiB</strong> {{ t('publicGatewayCapacity') }}</li>
        </ul>
        <button v-if="plan.id !== 'free' || !subscription" type="button" class="btn" :class="{ primary: plan.id === (selectedPlan ?? 'plus') && !planButton(plan.id).disabled, 'billing-free-current': plan.id === 'free' }" :disabled="planButton(plan.id).disabled" :aria-label="planButton(plan.id).accessibleName" :aria-describedby="storage !== null && storage > 0 ? `storage-${plan.id}` : undefined" @click="emit('pick', plan.id)">{{ planButton(plan.id).label }}</button>
        <p v-if="plan.id === 'free'" class="billing-shop-credit"><button type="button" class="btn link" @click="emit('usage')">{{ t('viewUsage') }}</button></p>
      </article>
    </div>
    <div class="billing-shop-notes">
      <i18n-t keypath="storageNote" tag="p" :i18n="composer">
        <template #title><strong>{{ t('planStorageCapacity') }}</strong></template>
      </i18n-t>
      <i18n-t keypath="aiNote" tag="p" :i18n="composer">
        <template #title><strong>{{ t('checkoutTokenQuota') }}</strong></template>
      </i18n-t>
      <i18n-t keypath="gatewayNote" tag="p" :i18n="composer">
        <template #title><strong>{{ t('publicGatewayCapacity') }}</strong></template>
      </i18n-t>
      <i18n-t keypath="cancellationNote" tag="p" :i18n="composer">
        <template #title><strong>{{ t('renewal') }}</strong></template>
      </i18n-t>
    </div>
  </section>
</template>
