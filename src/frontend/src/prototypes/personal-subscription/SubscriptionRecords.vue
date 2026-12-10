<script setup lang="ts">
import { computed } from 'vue'
import { useI18n, type Composer } from 'vue-i18n'
import { ElButton } from 'element-plus'
import { Copy, RefreshCw } from 'lucide-vue-next'
import { LazyDrawerFrame } from '../../components/feedback/LazyDrawerFrame'
import { useResponsiveDrawerWidth } from '../../composables/useResponsiveDrawerWidth'
import type { Account, Choice } from './model'
import BillingTable from './BillingTable.vue'
import BillingStatus from './BillingStatus.vue'
import { confirmedPayments, paymentTimestampLabel, subscriptionChangeAction, subscriptionChanges, subscriptionEffectiveStatus, subscriptionPlanSummary, type PaymentOrder, type SubscriptionChange } from './subscriptionRecords'

const props = defineProps<{ kind: 'subscription-history' | 'payments'; account?: Account; orders?: readonly PaymentOrder[]; records?: readonly SubscriptionChange[]; composer?: Composer; paymentOrderHref?: (id: string) => string; recordId?: string; orderHref?: (id: string, recordId: string) => string; productTable?: boolean; loading?: boolean; failed?: boolean; filtersApplied?: boolean; filterKey?: string; pagination?: { page: number; pageSize: number; total?: number }; detailRecord?: SubscriptionChange; detailLoading?: boolean; detailFailure?: 'missing' | 'failed' }>()
const emit = defineEmits<{ selectRecord: [id: string]; openOrder: [id: string, recordId: string]; openPaymentOrder: [id: string]; copy: [id: string]; refresh: []; refreshDetail: []; page: [value: number]; pageSize: [value: number]; clearFilters: [] }>()
const fallbackComposer = useI18n()
const { t, locale } = props.composer ?? fallbackComposer
const payments = computed(() => props.pagination
  ? (props.orders ?? []).map(order => ({ order, confirmedAt: order.paidAt }))
  : confirmedPayments(props.orders ?? props.account?.orders ?? []))
const changes = computed(() => props.records ?? (props.account ? subscriptionChanges(props.account) : []))
const isPayments = computed(() => props.kind === 'payments')
const paymentColumns = ['paymentTimestamp', 'orderNumber', 'planAndCycle', 'paymentMethod', 'amountPaid'] as const
const productPaymentColumns = ['paymentTimestamp', 'orderNumber', 'planAndCycle', 'amountPaid'] as const
const changeColumns = ['subscriptionRecordEvent', 'subscriptionRecordPlan', 'subscriptionRecordStatus', 'subscriptionRecordDate'] as const
const { drawerSize } = useResponsiveDrawerWidth()
const selected = computed(() => props.pagination ? props.detailRecord : changes.value.find(change => change.id === props.recordId))
const effectiveStatus = computed(() => selected.value && subscriptionEffectiveStatus(selected.value))
const detailDates = computed(() => {
  const change = selected.value
  if (!change) return []
  return [
    { label: 'subscriptionRecordedAt', value: change.changedOn },
    { label: 'subscriptionRequestedAt', value: change.requested },
    { label: 'subscriptionAccessEndedAt', value: subscriptionChangeAction(change) === 'subscriptionEnded' ? change.applied : undefined },
    { label: 'periodEnd', value: change.end },
  ].filter((entry): entry is { label: string; value: string } => Boolean(entry.value))
})
const detailOrders = computed(() => {
  const change = selected.value
  if (!change) return []
  const earlierOrder = change.interruption?.orderId
  return [
    ...(change.orderId ? [{ id: change.orderId, label: 'subscriptionChangeOrder' }] : []),
    ...(earlierOrder && earlierOrder !== change.orderId ? [{ id: earlierOrder, label: 'subscriptionInterruptedOrder' }] : []),
  ]
})
const changeStatus = {
  scheduled: { label: 'subscriptionChangeScheduled', tone: 'info' },
  applied: { label: 'subscriptionChangeApplied', tone: 'success' },
  cancelled: { label: 'cancelled', tone: 'neutral' },
  replaced: { label: 'subscriptionChangeReplaced', tone: 'neutral' },
  blocked: { label: 'subscriptionChangeBlocked', tone: 'warning' },
  awaitingManualRenewal: { label: 'subscriptionChangeAwaitingManual', tone: 'info' },
} as const
function recordStatus(change: SubscriptionChange) {
  return subscriptionChangeAction(change) === 'subscriptionScheduleCancelled'
    ? { label: 'subscriptionCancellationCompleted', tone: 'success' } as const
    : changeStatus[change.status]
}
const interruptionLabels = {
  manualRenewal: 'subscriptionWaitedForManualRenewal',
  storage: 'subscriptionBlockedByStorage',
  noPaymentMethod: 'subscriptionBlockedByPaymentMethod',
  paymentFailed: 'subscriptionBlockedByPaymentFailure',
  unknown: 'subscriptionChangeBlocked',
} as const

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
    dateStyle: 'medium', timeStyle: dateOnly ? undefined : 'medium', hour12: false, timeZone: dateOnly ? 'UTC' : undefined,
  }).format(new Date(dateOnly ? `${value}T00:00Z` : value))
}

function formatAmount(order: PaymentOrder) {
  const amount = order.charge?.amount ?? order.amount
  const currency = order.charge?.currency ?? order.currency
  if (amount === undefined || !currency) return t('paymentAmountUnavailable')
  return new Intl.NumberFormat(locale.value, { style: 'currency', currency, currencyDisplay: 'code' }).format(amount)
}

function formatPaymentMethod(order: PaymentOrder) {
  if (order.paymentMethod === 'card' && order.paymentCardLast4) return t('maskedVisa', { last4: order.paymentCardLast4 })
  return order.paymentMethod ? t(order.paymentMethod) : '—'
}
</script>

<template>
  <section :class="productTable ? 'billing-records hfl-list-shell hfl-list-shell--fill' : 'billing-history'" :aria-label="t(isPayments ? 'paymentHistory' : 'subscriptionHistory')">
    <BillingTable v-if="isPayments"
      :product-table="productTable" :label="t('paymentHistory')" :columns="productTable ? productPaymentColumns : paymentColumns" :column-label="column => t(productTable && column === 'paymentTimestamp' ? 'paymentConfirmedAt' : column)"
      :loading="loading" resize-key="personal-billing.payments" :empty-label="t(failed ? 'billingRecordsLoadFailed' : filtersApplied ? 'noMatchingPayments' : 'noConfirmedPayments')"
      :pagination="pagination" :reset-key="filterKey" @page="emit('page', $event)" @page-size="emit('pageSize', $event)"
      :column-widths="{ paymentTimestamp: 172, orderNumber: 245, planAndCycle: 135, paymentMethod: 140, amountPaid: 120 }"
      :rows="payments" :row-key="entry => entry.order.id"
    >
      <template v-if="productTable && $slots.toolbar" #toolbar><slot name="toolbar" /></template>
      <template v-if="productTable && $slots.filters" #toolbar-actions><slot name="filters" /></template>
      <template v-if="productTable" #toolbar-utility>
        <ElButton class="hfl-refresh-button" :disabled="loading" :title="t('refreshBilling')" :aria-label="t('refreshBilling')" @click="emit('refresh')">
          <RefreshCw :size="16" :class="{ 'is-spinning': loading }" aria-hidden="true" />
        </ElButton>
      </template>
      <template #empty><p :class="{ 'billing-table-empty': !productTable }" role="status">{{ t('noConfirmedPayments') }}</p></template>
      <template v-if="failed || filtersApplied" #empty-action>
        <ElButton v-if="failed" link type="primary" @click="emit('refresh')">{{ t('refreshBilling') }}</ElButton>
        <ElButton v-else link type="primary" @click="emit('clearFilters')">{{ t('clearBillingFilters') }}</ElButton>
      </template>
      <template #cell="{ column, row: { order, confirmedAt } }">
        <template v-if="column === 'paymentTimestamp'">
          <template v-if="confirmedAt">
            <time :datetime="confirmedAt">{{ formatDate(confirmedAt) }}</time>
            <div v-if="!productTable" class="billing-record-hint">{{ t(paymentTimestampLabel(order)) }}</div>
          </template>
          <template v-else>{{ t('paymentConfirmationTimeUnavailable') }}</template>
        </template>
        <template v-else-if="column === 'orderNumber'">
          <div v-if="productTable" class="flex min-w-0 items-center gap-2">
            <a class="hfl-table-name-link hfl-table-name-link--single" :href="paymentOrderHref?.(order.id)" @click.left.exact.prevent="emit('openPaymentOrder', order.id)">{{ order.id }}</a>
            <ElButton link size="small" class="shrink-0 hfl-table-no-tooltip" :aria-label="t('copyOrderNumberFor', { order: order.id })" @click="emit('copy', order.id)">
              <Copy :size="14" aria-hidden="true" />
            </ElButton>
          </div>
          <a v-else class="btn link billing-order-link" :href="paymentOrderHref?.(order.id)" @click.left.exact="composer && ($event.preventDefault(), emit('openPaymentOrder', order.id))">{{ order.id }}</a>
        </template>
        <template v-else-if="column === 'planAndCycle'">{{ t(order.plan) }} · {{ t(order.cycle) }}</template>
        <template v-else-if="column === 'paymentMethod'">{{ formatPaymentMethod(order) }}</template>
        <template v-else>{{ formatAmount(order) }}</template>
      </template>
    </BillingTable>
    <BillingTable v-else
      :product-table="productTable" :label="t('subscriptionHistory')" :columns="changeColumns" :column-label="t"
      :loading="loading" resize-key="personal-billing.history" :empty-label="t(failed ? 'subscriptionRecordsLoadFailed' : filtersApplied ? 'noMatchingSubscriptionRecords' : 'noSubscriptionChanges')"
      :pagination="pagination" :reset-key="filterKey" @page="emit('page', $event)" @page-size="emit('pageSize', $event)"
      :column-widths="{ subscriptionRecordEvent: 175, subscriptionRecordPlan: 220, subscriptionRecordStatus: 140, subscriptionRecordDate: 175 }"
      :rows="changes" :row-key="change => change.id"
    >
      <template v-if="productTable && $slots.filters" #toolbar-actions><slot name="filters" /></template>
      <template v-if="productTable" #toolbar-utility>
        <ElButton class="hfl-refresh-button" :disabled="loading" :title="t('refreshBilling')" :aria-label="t('refreshBilling')" @click="emit('refresh')">
          <RefreshCw :size="16" :class="{ 'is-spinning': loading }" aria-hidden="true" />
        </ElButton>
      </template>
      <template #empty><p :class="{ 'billing-table-empty': !productTable }" role="status">{{ t('noSubscriptionChanges') }}</p></template>
      <template v-if="failed || filtersApplied" #empty-action>
        <ElButton v-if="failed" link type="primary" @click="emit('refresh')">{{ t('retrySubscriptionRecords') }}</ElButton>
        <ElButton v-else link type="primary" @click="emit('clearFilters')">{{ t('clearBillingFilters') }}</ElButton>
      </template>
      <template #cell="{ column, row: change }">
        <button v-if="column === 'subscriptionRecordEvent'" type="button"
          class="hfl-table-no-tooltip"
          :class="productTable ? 'hfl-table-name-link hfl-table-name-link--single' : 'btn link'" :data-subscription-record="change.id"
          aria-haspopup="dialog" @click="emit('selectRecord', change.id)"
        >{{ t(subscriptionChangeAction(change)) }}</button>
        <template v-else-if="column === 'subscriptionRecordPlan'">{{ subscriptionPlanSummary(change, choiceLabel, plan => t('subscriptionTargetPlanSummary', { plan })) }}</template>
        <BillingStatus v-else-if="column === 'subscriptionRecordStatus'" :product-table="productTable" :tone="recordStatus(change).tone">{{ t(recordStatus(change).label) }}</BillingStatus>
        <template v-else-if="column === 'subscriptionRecordDate'">
          <time v-if="change.changedOn" :datetime="change.changedOn">{{ formatDate(change.changedOn) }}</time>
          <span v-else class="hfl-empty-mark">—</span>
        </template>
      </template>
    </BillingTable>
    <LazyDrawerFrame v-if="!isPayments"
      :model-value="Boolean(pagination ? recordId : selected)" :title="t('subscriptionRecordDetails')"
      direction="rtl" append-to-body destroy-on-close :size="drawerSize"
      class="hfl-detail-drawer subscription-record-drawer"
      @update:model-value="(open: boolean) => { if (!open) emit('selectRecord', '') }"
    >
      <template #header="{ titleId }">
        <span :id="titleId" class="hfl-detail-drawer__title">{{ t('subscriptionRecordDetails') }}</span>
      </template>
      <div class="hfl-detail-drawer__body scrollbar">
        <p v-if="detailLoading" role="status">{{ t('subscriptionDetailLoading') }}</p>
        <div v-else-if="detailFailure" role="alert">
          <p>{{ t(detailFailure === 'missing' ? 'subscriptionDetailMissing' : 'subscriptionDetailLoadFailed') }}</p>
          <ElButton v-if="detailFailure === 'failed'" link type="primary" @click="emit('refreshDetail')">{{ t('retrySubscriptionRecords') }}</ElButton>
        </div>
        <div v-else-if="selected" class="hfl-detail-sections hfl-detail-sections--marked">
          <section class="hfl-detail-section">
            <h3 class="hfl-detail-section__title">{{ t('subscriptionChangeOverview') }}</h3>
            <dl class="hfl-detail-grid">
              <div class="hfl-detail-row"><dt class="hfl-detail-row__label">{{ t('subscriptionChangeType') }}</dt><dd class="hfl-detail-row__value">{{ t(subscriptionChangeAction(selected)) }}</dd></div>
              <div class="hfl-detail-row">
                <dt class="hfl-detail-row__label">{{ t('status') }}</dt>
                <dd class="hfl-detail-row__value hfl-detail-row__value--stacked">
                  <BillingStatus :product-table="productTable" :tone="recordStatus(selected).tone">{{ t(recordStatus(selected).label) }}</BillingStatus>
                  <template v-if="effectiveStatus">
                    <time v-if="effectiveStatus.value" class="hfl-detail-row__hint" :datetime="effectiveStatus.value">{{ t(effectiveStatus.label, { time: formatDate(effectiveStatus.value) }) }}</time>
                    <span v-else class="hfl-detail-row__hint">{{ t(effectiveStatus.label) }}</span>
                  </template>
                </dd>
              </div>
              <div v-if="selected.before" class="hfl-detail-row"><dt class="hfl-detail-row__label">{{ t('previousPlanLabel') }}</dt><dd class="hfl-detail-row__value">{{ choiceLabel(selected.before) }}</dd></div>
              <div v-if="selected.cancelledTarget" class="hfl-detail-row"><dt class="hfl-detail-row__label">{{ t('subscriptionCancelledTarget') }}</dt><dd class="hfl-detail-row__value">{{ choiceLabel(selected.cancelledTarget) }}</dd></div>
              <div v-if="selected.after" class="hfl-detail-row"><dt class="hfl-detail-row__label">{{ t(subscriptionChangeAction(selected) === 'subscriptionScheduleCancelled' ? 'subscriptionRetainedPlan' : 'subscriptionTargetPlan') }}</dt><dd class="hfl-detail-row__value">{{ choiceLabel(selected.after) }}</dd></div>
              <div v-for="date in detailDates" :key="date.label" class="hfl-detail-row"><dt class="hfl-detail-row__label">{{ t(date.label) }}</dt><dd class="hfl-detail-row__value"><time :datetime="date.value">{{ formatDate(date.value) }}</time></dd></div>
              <div v-if="selected.interruption" class="hfl-detail-row hfl-detail-row--full">
                <dt class="hfl-detail-row__label">{{ t('subscriptionRenewalHistory') }}</dt>
                <dd class="hfl-detail-row__value"><span><time :datetime="selected.interruption.date">{{ formatDate(selected.interruption.date) }}</time> · {{ t(interruptionLabels[selected.interruption.reason]) }}</span></dd>
              </div>
            </dl>
          </section>
          <section v-if="detailOrders.length" class="hfl-detail-section">
            <h3 class="hfl-detail-section__title">{{ t('subscriptionRelatedOrders') }}</h3>
            <dl class="hfl-detail-grid">
              <div v-for="order in detailOrders" :key="order.id" class="hfl-detail-row hfl-detail-row--full">
                <dt class="hfl-detail-row__label">{{ t(order.label) }}</dt>
                <dd class="hfl-detail-row__value hfl-detail-row__value--mono"><a v-if="orderHref" class="hfl-table-name-link" :href="orderHref(order.id, selected.id)" @click="openLinkedOrder($event, order.id, selected.id)">{{ order.id }}</a><template v-else>{{ order.id }}</template></dd>
              </div>
            </dl>
          </section>
        </div>
      </div>
    </LazyDrawerFrame>
  </section>
</template>

<style scoped>
.hfl-detail-row__value.hfl-detail-row__value--stacked {
  align-items: flex-start;
  gap: 4px;
}
</style>
