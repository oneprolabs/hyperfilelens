<script setup lang="ts" generic="OrderRow extends { id: string; status: OrderStatus }">
import { Copy, RefreshCw, Search } from 'lucide-vue-next'
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus'
import type { Composer } from 'vue-i18n'
import { useResponsiveLayout } from '../../composables/useResponsiveLayout'
import BillingTable from './BillingTable.vue'
import BillingStatus from './BillingStatus.vue'
import { billingRecordFor, type OrderStatus } from './model'

const { composer, productTable } = defineProps<{
  composer: Composer
  orderCount: number
  filteredOrders: readonly OrderRow[]
  orderStatuses: readonly OrderStatus[]
  orderDate: (order: OrderRow) => string
  orderTitle: (order: OrderRow) => string
  orderType?: (order: OrderRow) => string
  orderAmount: (order: OrderRow) => string
  orderStatus: (order: OrderRow) => string
  orderHref: (id: string) => string
  orderAction: (order: OrderRow) => string | undefined
  cancelledBillAction?: (order: OrderRow) => string | undefined
  cancelledBillId?: string
  productTable?: boolean
  loading?: boolean
  searchField?: 'orderNumber' | 'description'
  pagination?: { page: number; pageSize: number; total?: number }
  searchApplied?: boolean
  filterKey?: string
  failed?: boolean
}>()
const orderQuery = defineModel<string>('query', { required: true })
const typeFilter = defineModel<string>('type', { default: '' })
const statusFilter = defineModel<string>('status', { required: true })
const emit = defineEmits<{ clear: []; refresh: []; copy: [id: string]; details: [id: string]; action: [order: OrderRow]; reorder: [order: OrderRow]; 'update:searchField': [value: 'orderNumber' | 'description']; search: []; clearSearch: []; page: [value: number]; pageSize: [value: number] }>()
const { t } = composer
const { isPhone } = useResponsiveLayout()
const orderColumns = ['orderNumber', 'orderDate', 'description', 'amount', 'status', 'action'] as const
const statusFilterLabel = (status: OrderStatus) => t(status === 'activationIssue' && productTable ? 'hflOrderActivationNeedsAttention' : status)
function handleSearchEnter(event: Event | KeyboardEvent) {
  if (!(event instanceof KeyboardEvent) || event.isComposing || event.keyCode === 229) return
  emit('search')
}
</script>

<template>
  <section :class="productTable ? 'billing-records hfl-list-shell hfl-list-shell--fill' : 'billing-history'" :aria-label="t('ordersTab')" tabindex="-1">
    <div v-if="!productTable && orderCount" class="bc-billing-tools">
      <input v-model="orderQuery" class="control bc-order-search" type="search" :placeholder="t('orderNumberSearch')" :aria-label="t('orderNumberSearch')" />
      <select v-model="typeFilter" class="control" :aria-label="t('allTypes')"><option value="">{{ t('allTypes') }}</option><option v-for="item in ['purchase', 'upgrade', 'renewal']" :key="item" :value="item">{{ t(item) }}</option></select>
      <select v-model="statusFilter" class="control" :aria-label="t('allStatuses')"><option value="">{{ t('allStatuses') }}</option><option v-for="item in orderStatuses" :key="item" :value="item">{{ t(item) }}</option></select>
      <button type="button" class="btn icon-only" :title="t('refreshBilling')" :aria-label="t('refreshBilling')" @click="emit('refresh')">
        <RefreshCw :size="15" aria-hidden="true" />
      </button>
    </div>
    <BillingTable
      :product-table="productTable" :label="t('ordersTab')" :columns="orderColumns" :column-label="t"
      :loading="loading" resize-key="personal-billing.orders" :empty-label="t(failed ? 'billingRecordsLoadFailed' : (searchApplied ?? Boolean(orderCount)) ? 'noMatchingBills' : 'noBills')"
      :pagination="pagination" @page="emit('page', $event)" @page-size="emit('pageSize', $event)"
      :reset-key="filterKey ?? JSON.stringify([searchField, orderQuery, typeFilter, statusFilter])"
      :fixed-left-column="isPhone ? undefined : 'orderNumber'" fixed-right-column="action"
      :column-widths="{ orderNumber: 230, orderDate: 125, description: 210, amount: 140, status: 130, action: 156 }"
      :rows="filteredOrders" :row-key="order => order.id" :row-attributes="order => ({ 'data-bill-order': order.id })"
    >
      <template v-if="productTable && $slots.toolbar" #toolbar><slot name="toolbar" /></template>
      <template v-if="productTable" #toolbar-actions>
        <ElSelect v-if="orderType" v-model="typeFilter" clearable style="width: 160px" :placeholder="t('allTypes')" :aria-label="t('allTypes')">
          <ElOption v-for="item in ['purchase', 'upgrade', 'renewal']" :key="item" :value="item" :label="t(item)" />
        </ElSelect>
        <ElSelect v-model="statusFilter" clearable style="width: 150px" :placeholder="t('allStatuses')" :aria-label="t('allStatuses')">
          <ElOption v-for="item in orderStatuses" :key="item" :value="item" :label="statusFilterLabel(item)" />
        </ElSelect>
        <ElInput v-model="orderQuery" class="hfl-list-search hfl-list-search-group" size="small" clearable maxlength="100" :placeholder="t('orderSearchPlaceholder')" :aria-label="t(searchField === 'description' ? 'orderDescriptionSearch' : 'orderNumberSearch')" @keydown.enter="handleSearchEnter" @clear="emit('clearSearch')">
          <template #prepend>
            <ElSelect :model-value="searchField ?? 'orderNumber'" :aria-label="t('orderSearchField')" @update:model-value="emit('update:searchField', $event)">
              <ElOption value="orderNumber" :label="t('orderNumber')" />
              <ElOption value="description" :label="t('description')" />
            </ElSelect>
          </template>
          <template #prefix><Search :size="16" class="hfl-list-search__icon" aria-hidden="true" /></template>
        </ElInput>
        <slot name="filters" />
      </template>
      <template v-if="productTable" #toolbar-utility>
        <ElButton class="hfl-refresh-button" :disabled="loading" :title="t('refreshBilling')" :aria-label="t('refreshBilling')" @click="emit('refresh')">
          <RefreshCw :size="16" :class="{ 'is-spinning': loading }" aria-hidden="true" />
        </ElButton>
      </template>
      <template v-if="productTable && (failed || (searchApplied ?? Boolean(orderQuery || typeFilter || statusFilter)))" #empty-action>
        <ElButton v-if="failed" link type="primary" @click="emit('refresh')">{{ t('refreshBilling') }}</ElButton>
        <ElButton v-else link type="primary" @click="emit('clear')">{{ t('clearBillingFilters') }}</ElButton>
      </template>
      <template #empty>
        <div :class="{ 'billing-table-empty': !productTable }">
          <p role="status">{{ t(orderCount ? 'noMatchingBills' : 'noBills') }}</p>
          <button v-if="orderCount" type="button" class="btn link" @click="emit('clear')">{{ t('clearBillingFilters') }}</button>
        </div>
      </template>
      <template #cell="{ column, row: order }">
        <div v-if="column === 'orderNumber'" :class="productTable ? 'flex min-w-0 items-center gap-2' : 'billing-record-actions billing-order-number'" :data-bill-order="productTable ? order.id : undefined">
          <a :class="productTable ? 'hfl-table-name-link hfl-table-name-link--single' : 'btn link'" :href="orderHref(order.id)" @click.left.exact.prevent="emit('details', order.id)">{{ order.id }}</a>
          <ElButton v-if="productTable" link size="small" class="shrink-0" :aria-label="t('copyOrderNumberFor', { order: order.id })" :title="t('copyOrderNumber')" @click="emit('copy', order.id)"><Copy :size="14" aria-hidden="true" /></ElButton>
          <button v-else type="button" class="btn icon-only" :aria-label="t('copyOrderNumberFor', { order: order.id })" :title="t('copyOrderNumber')" @click="emit('copy', order.id)"><Copy :size="14" aria-hidden="true" /></button>
        </div>
        <template v-else-if="column === 'orderDate'">{{ orderDate(order) }}</template>
        <div v-else-if="column === 'description' && productTable">
          <div class="truncate">{{ orderTitle(order) }}</div>
          <div v-if="orderType" class="billing-record-secondary">{{ t(orderType(order)) }}</div>
        </div>
        <template v-else-if="column === 'description'">{{ orderTitle(order) }}<template v-if="orderType"> · {{ t(orderType(order)) }}</template></template>
        <template v-else-if="column === 'amount'">{{ orderAmount(order) }}</template>
        <template v-else-if="column === 'status'">
          <div v-if="productTable && order.status === 'activationIssue'" class="hfl-table-cell-full text-left">
            <BillingStatus product-table tone="warning">{{ orderStatus(order) }}</BillingStatus>
            <div class="billing-record-secondary">{{ t('billDoNotPayAgain') }}</div>
          </div>
          <BillingStatus v-else :product-table="productTable" :tone="billingRecordFor(order.status).tone">{{ orderStatus(order) }}</BillingStatus>
          <small v-if="!productTable && order.status === 'activationIssue'" class="billing-record-hint">{{ t('billDoNotPayAgain') }}</small>
          <div v-else-if="order.status === 'cancelled' && order.id === cancelledBillId" :class="productTable ? 'billing-record-secondary' : 'billing-record-hint'" role="status">{{ t('orderCancelledNotice') }}</div>
        </template>
        <div v-else-if="productTable" class="flex items-center gap-3">
          <button v-if="orderAction(order)" type="button" class="hfl-table-name-link" data-progress-trigger @click="emit('action', order)">{{ t(orderAction(order)!) }}</button>
          <span v-else class="hfl-empty-mark">—</span>
        </div>
        <div v-else class="billing-record-actions">
          <button v-if="orderAction(order)" type="button" class="btn link" data-progress-trigger @click="emit('action', order)">{{ t(orderAction(order)!) }}</button>
          <button type="button" class="btn link" @click="emit('details', order.id)">{{ t('billViewDetails') }}</button>
          <button v-if="cancelledBillAction?.(order)" type="button" class="btn link" @click="emit('reorder', order)">{{ t(cancelledBillAction?.(order) === 'viewEligiblePlans' ? 'billViewEligiblePlans' : 'billReorder') }}</button>
        </div>
      </template>
    </BillingTable>
  </section>
</template>
