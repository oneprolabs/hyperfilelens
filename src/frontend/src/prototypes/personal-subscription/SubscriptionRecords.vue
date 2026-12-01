<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Account, Choice, Order } from './model'
import { changeDate, confirmedPayments, paymentTimestampLabel, subscriptionChanges } from './subscriptionRecords'

const props = defineProps<{ kind: 'subscription-history' | 'payments'; account: Account; paymentOrderHref: (id: string) => string; recordId?: string; orderHref?: (id: string, recordId: string) => string }>()
const emit = defineEmits<{ selectRecord: [id: string]; openOrder: [id: string, recordId: string] }>()
const { t, locale } = useI18n()
const payments = computed(() => confirmedPayments(props.account.orders))
const changes = computed(() => subscriptionChanges(props.account))
const isPayments = computed(() => props.kind === 'payments')
const isEmpty = computed(() => !(isPayments.value ? payments.value : changes.value).length)
const paymentColumns = ['paymentTimestamp', 'orderNumber', 'planAndCycle', 'paymentMethod', 'amountPaid'] as const
const changeColumns = ['subscriptionRecordDate', 'subscriptionChangeType', 'planAndCycle', 'status', 'action'] as const
const detailDialog = ref<HTMLDialogElement>()
const table = ref<HTMLTableElement>()
const selected = computed(() => changes.value.find(change => change.id === props.recordId))
const datedChanges = computed(() => changes.value.map(change => ({ change, date: changeDate(change) })))
const changeStatus = {
  scheduled: { label: 'subscriptionChangeScheduled', tone: 'info' },
  applied: { label: 'subscriptionChangeApplied', tone: 'success' },
  cancelled: { label: 'cancelled', tone: 'neutral' },
  replaced: { label: 'subscriptionChangeReplaced', tone: 'neutral' },
  blocked: { label: 'subscriptionChangeBlocked', tone: 'warning' },
  awaitingManualRenewal: { label: 'subscriptionChangeAwaitingManual', tone: 'info' },
} as const
const interruptionLabels = {
  manualRenewal: 'subscriptionWaitedForManualRenewal',
  storage: 'subscriptionBlockedByStorage',
  noPaymentMethod: 'subscriptionBlockedByPaymentMethod',
  paymentFailed: 'subscriptionBlockedByPaymentFailure',
  unknown: 'subscriptionChangeBlocked',
} as const

watch([() => selected.value?.id, detailDialog], ([id, drawer]) => {
  if (!drawer) return
  if (!id) {
    if (drawer.open) drawer.close()
    return
  }
  if (!drawer.open) {
    table.value?.querySelector<HTMLButtonElement>(`[data-subscription-record="${CSS.escape(id)}"]`)?.focus()
    drawer.showModal()
  }
}, { flush: 'post' })

function openLinkedOrder(event: MouseEvent, id: string, recordId: string) {
  if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  emit('openOrder', id, recordId)
}

function choiceLabel(choice?: Choice) {
  if (!choice) return '—'
  return choice.plan === 'free' ? t('free') : `${t(choice.plan)} · ${t(choice.cycle)}`
}

function formatDate(value: string) {
  const dateOnly = value.length === 10
  return new Intl.DateTimeFormat(locale.value, {
    dateStyle: 'medium', timeStyle: dateOnly ? undefined : 'medium', hour12: false, timeZone: 'UTC',
  }).format(new Date(dateOnly ? `${value}T00:00Z` : value))
}

function formatAmount(order: Order) {
  if (order.charge?.amount === undefined || !order.charge.currency) return t('paymentAmountUnavailable')
  return new Intl.NumberFormat(locale.value, { style: 'currency', currency: order.charge.currency, currencyDisplay: 'code' }).format(order.charge.amount)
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
            <td>
              <time :datetime="confirmedAt">{{ formatDate(confirmedAt) }}</time>
              <small class="billing-record-hint">{{ t(paymentTimestampLabel(order)) }}</small>
            </td>
            <td><a class="btn link billing-order-link" :href="paymentOrderHref(order.id)">{{ order.id }}</a></td>
            <td>{{ t(order.plan) }} · {{ t(order.cycle) }}</td>
            <td>{{ formatPaymentMethod(order) }}</td>
            <td>{{ formatAmount(order) }}</td>
          </tr>
        </tbody>
      </table>
      <table v-else ref="table" :class="{ 'billing-table--empty': isEmpty }" :aria-label="t('subscriptionHistory')">
        <thead><tr><th v-for="column in changeColumns" :key="column" scope="col">{{ t(column) }}</th></tr></thead>
        <tbody>
          <tr v-if="isEmpty"><td :colspan="changeColumns.length"><p class="billing-table-empty" role="status">{{ t('noSubscriptionChanges') }}</p></td></tr>
          <tr v-for="{ change, date } in datedChanges" :key="change.id">
            <td>
              <template v-if="date"><time :datetime="date.value">{{ formatDate(date.value) }}</time><small class="billing-record-hint">{{ t(date.label) }}</small></template>
              <span v-else>—</span>
            </td>
            <td>{{ t(change.action) }}</td>
            <td>{{ change.before && change.after ? `${choiceLabel(change.before)} → ${choiceLabel(change.after)}` : choiceLabel(change.after ?? change.before) }}</td>
            <td><span class="billing-state" :class="changeStatus[change.status].tone">{{ t(changeStatus[change.status].label) }}</span></td>
            <td><button type="button" class="btn link" :data-subscription-record="change.id" @click="emit('selectRecord', change.id)">{{ t('billViewDetails') }}</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <dialog v-if="!isPayments" ref="detailDialog" class="bc-order-drawer hfl-detail-drawer" aria-labelledby="subscription-change-detail-title" @click.self="detailDialog?.close()" @close="emit('selectRecord', '')">
      <header class="bc-order-drawer-header">
        <div>
          <span class="bc-order-drawer-kicker">{{ t('subscriptionHistory') }}</span>
          <h2 id="subscription-change-detail-title" class="hfl-detail-drawer__title">{{ t('subscriptionChangeDetails') }}</h2>
        </div>
        <button type="button" class="btn icon-only" :aria-label="t('close')" autofocus @click="detailDialog?.close()">×</button>
      </header>
      <div v-if="selected" class="bc-order-drawer-content hfl-detail-drawer__body">
        <dl class="billing-summary">
          <div><dt>{{ t('subscriptionChangeType') }}</dt><dd>{{ t(selected.action) }}</dd></div>
          <div><dt>{{ t('status') }}</dt><dd>{{ t(changeStatus[selected.status].label) }}</dd></div>
          <div v-if="selected.before"><dt>{{ t('previousPlanLabel') }}</dt><dd>{{ choiceLabel(selected.before) }}</dd></div>
          <div v-if="selected.after"><dt>{{ t('subscriptionTargetPlan') }}</dt><dd>{{ choiceLabel(selected.after) }}</dd></div>
          <div v-if="selected.requested"><dt>{{ t('subscriptionRequestedAt') }}</dt><dd>{{ formatDate(selected.requested) }}</dd></div>
          <div v-if="selected.expected"><dt>{{ t('expectedEffectiveDate') }}</dt><dd>{{ formatDate(selected.expected) }}</dd></div>
          <div v-if="selected.applied"><dt>{{ t('subscriptionAppliedAt') }}</dt><dd>{{ formatDate(selected.applied) }}</dd></div>
          <div v-if="selected.end"><dt>{{ t('periodEnd') }}</dt><dd>{{ formatDate(selected.end) }}</dd></div>
          <div v-if="selected.changedOn && selected.status !== 'applied'"><dt>{{ t('subscriptionStatusChangedAt') }}</dt><dd>{{ formatDate(selected.changedOn) }}</dd></div>
          <div v-if="selected.interruption"><dt>{{ t('subscriptionRenewalHistory') }}</dt><dd>{{ formatDate(selected.interruption.date) }} · {{ t(interruptionLabels[selected.interruption.reason]) }}</dd></div>
          <div v-if="selected.interruption?.orderId && selected.interruption.orderId !== selected.orderId && orderHref"><dt>{{ t('subscriptionInterruptedOrder') }}</dt><dd><a class="btn link billing-order-link" :href="orderHref(selected.interruption.orderId, selected.id)" @click="openLinkedOrder($event, selected.interruption.orderId, selected.id)">{{ selected.interruption.orderId }}</a></dd></div>
          <div v-if="selected.orderId && orderHref"><dt>{{ t('orderNumber') }}</dt><dd><a class="btn link billing-order-link" :href="orderHref(selected.orderId, selected.id)" @click="openLinkedOrder($event, selected.orderId, selected.id)">{{ selected.orderId }}</a></dd></div>
        </dl>
      </div>
    </dialog>
  </section>
</template>
