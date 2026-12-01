<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Account, Order } from './model'
import { confirmedPayments, subscriptionChanges } from './subscriptionRecords'

const props = defineProps<{ kind: 'subscription-history' | 'payments'; account: Account; paymentOrderHref: (id: string) => string }>()
const { t, locale } = useI18n()
const payments = computed(() => confirmedPayments(props.account.orders))
const changes = computed(() => subscriptionChanges(props.account))
const isPayments = computed(() => props.kind === 'payments')
const isEmpty = computed(() => !(isPayments.value ? payments.value : changes.value).length)
const paymentColumns = ['paymentTime', 'orderNumber', 'planAndCycle', 'paymentMethod', 'amountPaid'] as const
const changeColumns = ['effectiveDate', 'subscriptionChangeType', 'planAndCycle', 'status'] as const

function formatDate(value: string) {
  const dateOnly = value.length === 10
  return new Intl.DateTimeFormat(locale.value, {
    dateStyle: 'medium', timeStyle: dateOnly ? undefined : 'medium', hour12: false, timeZone: 'UTC',
  }).format(new Date(dateOnly ? `${value}T00:00Z` : value))
}

function formatAmount(value: number) {
  return new Intl.NumberFormat(locale.value, { style: 'currency', currency: 'USD' }).format(value)
}

function formatPaymentMethod(order: Order) {
  if (order.paymentMethod === 'card' && order.paymentCardLast4) return t('maskedVisa', { last4: order.paymentCardLast4 })
  return order.paymentMethod ? t(order.paymentMethod) : '—'
}
</script>

<template>
  <section class="billing-history" :aria-label="t(isPayments ? 'paymentHistory' : 'subscriptionHistory')">
    <div class="billing-table-scroll">
      <table v-if="isPayments" :class="{ 'billing-table--empty': isEmpty }" :aria-label="t('paymentHistory')">
        <thead><tr><th v-for="column in paymentColumns" :key="column" scope="col">{{ t(column) }}</th></tr></thead>
        <tbody>
          <tr v-if="isEmpty"><td :colspan="paymentColumns.length"><p class="billing-table-empty" role="status">{{ t('noConfirmedPayments') }}</p></td></tr>
          <tr v-for="{ order, confirmedAt } in payments" :key="order.id">
            <td><time :datetime="confirmedAt">{{ formatDate(confirmedAt) }}</time></td>
            <td><a class="btn link billing-order-link" :href="paymentOrderHref(order.id)">{{ order.id }}</a></td>
            <td>{{ t(order.plan) }} · {{ t(order.cycle) }}</td>
            <td>{{ formatPaymentMethod(order) }}</td>
            <td>{{ formatAmount(order.amount) }}</td>
          </tr>
        </tbody>
      </table>
      <table v-else :class="{ 'billing-table--empty': isEmpty }" :aria-label="t('subscriptionHistory')">
        <thead><tr><th v-for="column in changeColumns" :key="column" scope="col">{{ t(column) }}</th></tr></thead>
        <tbody>
          <tr v-if="isEmpty"><td :colspan="changeColumns.length"><p class="billing-table-empty" role="status">{{ t('noSubscriptionChanges') }}</p></td></tr>
          <tr v-for="change in changes" :key="change.id">
            <td><time :datetime="change.effective">{{ formatDate(change.effective) }}</time></td>
            <td>{{ t(change.action) }}</td>
            <td>{{ t(change.plan) }} · {{ t(change.cycle) }}</td>
            <td><span class="billing-state" :class="change.scheduled ? 'info' : 'success'">{{ t(change.scheduled ? 'subscriptionChangeScheduled' : 'subscriptionChangeApplied') }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
