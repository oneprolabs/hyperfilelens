<script setup lang="ts">
import { ElDatePicker } from 'element-plus'

defineProps<{ label: string; startLabel: string; endLabel: string; last30Label: string; last90Label: string }>()
const range = defineModel<[string, string] | null>({ required: true })

function recentDays(days: number): [Date, Date] {
  const now = new Date()
  const year = now.getUTCFullYear()
  const month = now.getUTCMonth()
  const day = now.getUTCDate()
  return [new Date(year, month, day - days + 1), new Date(year, month, day)]
}
</script>

<template>
  <div class="billing-date-filter">
    <ElDatePicker
      v-model="range" type="daterange" value-format="YYYY-MM-DD" format="YYYY-MM-DD"
      :aria-label="label" :start-placeholder="startLabel" :end-placeholder="endLabel"
      :shortcuts="[{ text: last30Label, value: () => recentDays(30) }, { text: last90Label, value: () => recentDays(90) }]"
      range-separator="–" unlink-panels :title="label"
    />
  </div>
</template>

<style scoped>
.billing-date-filter {
  width: 252px;
  max-width: 100%;
  min-width: 0;
}

.billing-date-filter :deep(.el-date-editor) {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
}
</style>
