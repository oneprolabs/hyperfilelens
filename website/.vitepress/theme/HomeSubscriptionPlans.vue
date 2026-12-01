<script setup lang="ts">
import { computed, ref } from 'vue'
import { publicPlans, planPrice, publicGatewayCapacityMb, yearlySavings } from '@hfl/subscription-preview-model'
import { enterpriseContactHref, type HomeLocale } from './homeCopy'
import { subscriptionPreviewCopy } from './subscriptionPreviewCopy'

const props = defineProps<{ locale: HomeLocale }>()
const cycles = ['monthly', 'yearly'] as const
const cycle = ref<typeof cycles[number]>('yearly')
const session = ref<'guest' | 'free' | 'paid'>('guest')
const copy = computed(() => subscriptionPreviewCopy[props.locale])
const consoleLanguage = computed(() => props.locale === 'zh' ? 'zh' : 'en')
const number = computed(() => new Intl.NumberFormat(props.locale))
const money = computed(() => new Intl.NumberFormat(props.locale, {
  style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol',
}))
const origin = ref('')
if (typeof window !== 'undefined') {
  const url = new URL(window.location.origin)
  url.port = '5187'
  origin.value = url.origin
}

function subscriptionLink(plan?: 'free' | 'plus' | 'pro' | 'max') {
  const base = `${origin.value}/personal-subscription.html#/configuration/account/subscription`
  if (!plan) return `${base}?lang=${consoleLanguage.value}`
  const params = new URLSearchParams({
    view: 'website-entry', session: session.value, plan, cycle: cycle.value,
    lang: consoleLanguage.value,
  })
  return `${base}?${params}`
}

function planActionLabel(plan: 'free' | 'plus' | 'pro' | 'max') {
  if (session.value === 'free' && plan === 'free') return copy.value.viewCurrentPlan
  if (session.value === 'paid' && plan === 'plus' && cycle.value === 'monthly') return copy.value.viewCurrentPlan
  return plan === 'free' ? copy.value.start : copy.value.choose.replace('{plan}', copy.value[plan])
}
</script>

<template>
  <section id="personal-plans" class="section-block personal-plans" aria-labelledby="personal-plans-title">
    <div class="section-heading centered">
      <p class="section-kicker">{{ copy.nav }}</p>
      <h2 id="personal-plans-title">{{ copy.title }}</h2>
      <p>{{ copy.intro }}</p>
    </div>

    <div class="plan-demo-tools">
      <label class="plan-preview-session">
        {{ copy.demoSession }}
        <select v-model="session">
          <option value="guest">{{ copy.guest }}</option>
          <option value="free">{{ copy.signedInFree }}</option>
          <option value="paid">{{ copy.signedInPaid }}</option>
        </select>
      </label>
      <a class="plan-demo-link" :href="subscriptionLink()">{{ copy.openDemo }}</a>
    </div>

    <fieldset class="plan-cycles" :aria-label="copy.cycle">
      <label v-for="interval in cycles" :key="interval" class="plan-cycle">
        <input v-model="cycle" type="radio" name="website-plan-cycle" :value="interval" />
        <span>{{ copy[interval] }}<small v-if="interval === 'yearly'">{{ copy.discount }}</small></span>
      </label>
    </fieldset>

    <div class="plan-grid">
      <article v-for="plan in publicPlans" :key="plan.id" class="plan-card" :class="{ 'plan-card-recommended': plan.id === 'plus' }">
        <div class="plan-title">
          <h3>{{ copy[plan.id] }}</h3>
          <span v-if="plan.id === 'plus'">{{ copy.recommended }}</span>
        </div>
        <div class="plan-price">
          {{ money.format(cycle === 'yearly' ? planPrice({ plan: plan.id, cycle }) / 12 : plan.monthly) }}
          <small v-if="plan.id !== 'free'">{{ copy.perMonth }}</small>
        </div>
        <div class="plan-billing">
          <p>{{ plan.id === 'free' ? copy.noPayment : cycle === 'yearly' ? copy.billedYearly.replace('{price}', money.format(planPrice({ plan: plan.id, cycle }))) : copy.billedMonthly }}</p>
          <p v-if="plan.id !== 'free' && cycle === 'yearly'" class="plan-savings">{{ copy.save.replace('{price}', money.format(yearlySavings(plan.id))) }}</p>
        </div>
        <ul>
          <li><strong>{{ number.format(plan.storage) }} GB</strong> {{ copy.storage }}</li>
          <li><strong>{{ number.format(plan.tokens) }}</strong> {{ copy.tokens }}</li>
          <li><strong>{{ number.format(plan.hosts) }}</strong> {{ copy.hosts }}</li>
          <li><strong>{{ number.format(plan.downloadGb) }} GB</strong> {{ copy.download }}</li>
          <li><strong>{{ publicGatewayCapacityMb }} MB</strong> {{ copy.gateway }}</li>
        </ul>
        <a class="button" :class="plan.id === 'plus' ? 'button-primary' : 'button-secondary'" :href="subscriptionLink(plan.id)">
          {{ planActionLabel(plan.id) }}
        </a>
      </article>
    </div>
    <p class="plan-enterprise">
      <span>{{ copy.enterprisePrompt }}</span>
      <a class="text-link" :href="enterpriseContactHref">
        {{ copy.enterpriseAction }} <svg aria-hidden="true"><use href="#icon-arrow" /></svg>
      </a>
    </p>
    <p class="plan-note">{{ copy.note }}</p>
  </section>
</template>

<style scoped>
.personal-plans .section-heading {
  margin-bottom: 28px;
}

.plan-demo-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px 16px;
  margin-block-end: 16px;
}

.plan-demo-link {
  display: inline-flex;
  align-items: center;
  min-height: 34px;
  color: var(--hfl-muted);
  font-size: 13px;
  text-decoration: underline;
  text-underline-offset: 3px;
}

.plan-demo-link:hover,
.plan-demo-link:focus-visible {
  color: var(--hfl-ink);
}

.plan-preview-session {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--hfl-muted);
  font-size: 13px;
}

.plan-preview-session select {
  min-height: 34px;
  padding: 4px 8px;
  border: 1px solid var(--hfl-line);
  border-radius: 6px;
  color: var(--hfl-ink);
  background: white;
  font: inherit;
}

.plan-cycles {
  display: flex;
  width: fit-content;
  margin: 0 auto 32px;
  padding: 4px;
  border: 1px solid var(--hfl-line);
  border-radius: 10px;
  background: var(--hfl-surface);
}

.plan-cycle {
  position: relative;
  cursor: pointer;
}

.plan-cycle input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
}

.plan-cycle > span {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  padding: 6px 12px;
  border-radius: 6px;
  font-weight: 600;
}

.plan-cycle input:checked + span {
  color: var(--hfl-blue-dark);
  background: white;
  box-shadow: 0 1px 4px rgb(8 17 31 / 12%);
}

.plan-cycle input:focus-visible + span {
  outline: 2px solid var(--hfl-blue);
  outline-offset: 2px;
}

.plan-cycle small,
.plan-title span {
  padding: 3px 7px;
  border-radius: 5px;
  color: var(--hfl-blue-dark);
  background: var(--hfl-soft-blue);
  font-size: 12px;
}

.plan-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}

.plan-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 22px;
  border: 1px solid var(--hfl-line);
  border-radius: 14px;
  background: white;
}

.plan-card-recommended {
  border-color: var(--hfl-blue);
}

.plan-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.plan-title h3 {
  font-size: 20px;
  font-weight: 700;
}

.plan-price {
  color: var(--hfl-navy);
  font-size: clamp(24px, 3vw, 34px);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.plan-price small,
.plan-billing,
.plan-note {
  color: var(--hfl-muted);
  font-size: 13px;
  font-weight: 400;
}

.plan-billing {
  min-block-size: 3.4em;
  line-height: 1.7;
}

.plan-savings {
  color: var(--hfl-blue-dark);
}

.plan-card ul {
  display: grid;
  gap: 8px;
  padding-inline-start: 18px;
  list-style: disc;
  font-size: 14px;
}

.plan-card > .button {
  justify-content: center;
  margin-top: auto;
  text-align: center;
}

.plan-note {
  margin-top: 8px;
  text-align: center;
}

.plan-enterprise {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0 8px;
  margin-block-start: 16px;
  color: var(--hfl-muted);
  font-size: 14px;
  text-align: center;
}

.plan-enterprise .text-link {
  min-height: 44px;
  color: var(--hfl-blue-dark);
  font-weight: 600;
  text-underline-offset: 3px;
}

.plan-enterprise .text-link:hover,
.plan-enterprise .text-link:focus-visible {
  text-decoration: underline;
}

@media (max-width: 960px) {
  .plan-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .plan-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
