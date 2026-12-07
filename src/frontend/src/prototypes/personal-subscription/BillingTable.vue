<script setup lang="ts" generic="Row extends object, Column extends string">
import { computed, ref, watch } from 'vue'
import { ElEmpty, ElTable, ElTableColumn } from 'element-plus'
import HflPagination from '../../components/HflPagination.vue'
import HflTablePanel from '../../components/HflTablePanel.vue'

const props = defineProps<{
  label: string
  columns: readonly Column[]
  columnLabel: (column: Column) => string
  columnWidths?: Partial<Record<Column, number>>
  fixedLeftColumn?: Column
  fixedRightColumn?: Column
  rows: readonly Row[]
  rowKey: (row: Row) => string
  rowAttributes?: (row: Row) => Record<string, string>
  productTable?: boolean
  loading?: boolean
  emptyLabel: string
  resizeKey?: string
  resetKey?: string
  pagination?: { page: number; pageSize: number; total?: number }
}>()
const emit = defineEmits<{ page: [value: number]; pageSize: [value: number] }>()

const slots = defineSlots<{
  cell: (slot: { column: Column; row: Row }) => unknown
  empty: () => unknown
  'empty-action'?: () => unknown
  toolbar?: () => unknown
  'toolbar-actions'?: () => unknown
  'toolbar-utility'?: () => unknown
}>()

const page = ref(1)
const pageSize = ref(30)
const table = ref<{ setScrollTop: (top: number) => void }>()
const tableRows = computed(() => props.pagination ? props.rows.slice() : props.rows.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))
watch([pageSize, () => props.resetKey], () => { page.value = 1 })
watch(() => props.resetKey, () => table.value?.setScrollTop(0), { flush: 'post' })
watch(() => props.rows.length, total => { page.value = Math.min(page.value, Math.max(1, Math.ceil(total / pageSize.value))) })
</script>

<template>
  <HflTablePanel v-if="productTable" fill>
    <template v-if="slots.toolbar" #toolbar><slot name="toolbar" /></template>
    <template v-if="slots['toolbar-actions']" #toolbar-actions><slot name="toolbar-actions" /></template>
    <template v-if="slots['toolbar-utility']" #toolbar-utility><slot name="toolbar-utility" /></template>
    <template #table="{ tableMaxHeight }">
      <ElTable
        ref="table"
        v-table-column-resize="resizeKey"
        v-table-overflow-title
        v-table-header-scroll-sync
        v-loading="loading"
        class="hfl-list-table"
        :class="{ 'billing-table--pinned': fixedLeftColumn || fixedRightColumn }"
        :scrollbar-always-on="Boolean(fixedLeftColumn || fixedRightColumn)"
        :aria-label="label"
        :data="tableRows"
        :row-key="rowKey"
        :max-height="tableMaxHeight"
        stripe
      >
        <ElTableColumn
          v-for="column in columns"
          :key="column"
          :column-key="column"
          :prop="column"
          :label="columnLabel(column)"
          :fixed="column === fixedLeftColumn ? 'left' : column === fixedRightColumn ? 'right' : undefined"
          :width="column === fixedLeftColumn || column === fixedRightColumn ? columnWidths?.[column] : undefined"
          :min-width="column !== fixedLeftColumn && column !== fixedRightColumn ? columnWidths?.[column] : undefined"
        >
          <template #default="{ row }">
            <slot name="cell" :column="column" :row="row" />
          </template>
        </ElTableColumn>
        <template #empty>
          <ElEmpty v-if="!loading" :description="emptyLabel" :image-size="80">
            <slot name="empty-action" />
          </ElEmpty>
        </template>
      </ElTable>
    </template>
    <template #footer>
      <HflPagination
        v-if="!pagination || pagination.total !== undefined"
        :current-page="pagination?.page ?? page" :page-size="pagination?.pageSize ?? pageSize"
        class="hfl-list-footer__pagination"
        :total="pagination?.total ?? rows.length"
        @update:current-page="value => pagination ? emit('page', value) : (page = value)"
        @update:page-size="value => pagination ? emit('pageSize', value) : (pageSize = value)"
      />
    </template>
  </HflTablePanel>
  <div v-else class="billing-table-scroll">
    <table :class="{ 'billing-table--empty': !rows.length }" :aria-label="label">
      <thead><tr><th v-for="column in columns" :key="column" scope="col">{{ columnLabel(column) }}</th></tr></thead>
      <tbody>
        <tr v-if="!rows.length"><td :colspan="columns.length"><slot name="empty" /></td></tr>
        <tr v-for="row in rows" :key="rowKey(row)" v-bind="rowAttributes?.(row)">
          <td v-for="column in columns" :key="column"><slot name="cell" :column="column" :row="row" /></td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.hfl-list-table :deep(.billing-record-secondary) {
  display: block;
  margin-block-start: 3px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  font-weight: 400;
  line-height: 18px;
  white-space: normal;
  overflow-wrap: anywhere;
}

.billing-table--pinned :deep(th:is(.el-table-fixed-column--left, .el-table-fixed-column--right)) {
  background: var(--el-fill-color-light);
  z-index: 4;
}

.billing-table--pinned :deep(td:is(.el-table-fixed-column--left, .el-table-fixed-column--right)) {
  background: var(--el-table-tr-bg-color);
}

.billing-table--pinned :deep(.el-table__row--striped > td:is(.el-table-fixed-column--left, .el-table-fixed-column--right)) {
  background: var(--el-fill-color-lighter);
}

.billing-table--pinned :deep(.el-table__row:hover > td:is(.el-table-fixed-column--left, .el-table-fixed-column--right)) {
  background: var(--el-table-row-hover-bg-color);
}

.billing-table--pinned.el-table--scrollable-x :deep(.el-table-fixed-column--left.is-last-column::before) {
  box-shadow: var(--el-table-fixed-left-column);
}

.billing-table--pinned.el-table--scrollable-x :deep(.el-table-fixed-column--right.is-first-column::before) {
  box-shadow: var(--el-table-fixed-right-column);
}
</style>
