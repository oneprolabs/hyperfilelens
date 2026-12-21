<script setup lang="ts">
import { onScopeDispose, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'
import { ElButton } from 'element-plus'
import { lookupSourceUnregisterReceipt } from '../lib/sourceApi'
import { withRequestDeadline } from '../lib/requestDeadline'
import {
  dismissUnregisterReceipt,
  observeUnregisterReceipt,
  uncertainUnregisterReceipts as receipts,
  unregisterReceiptObservations as observations,
} from '../lib/sourceUnregisterReceipts'

const { t } = useI18n()
const loading = shallowRef(new Set<string>())
const failed = shallowRef(new Set<string>())
const scope = new AbortController()
const attempts = new Set<string>()
const timers = new Set<ReturnType<typeof setTimeout>>()
const retryDelays = [3_000, 8_000, 20_000]

function isSettled(key: string, sourceCount: number) {
  return observations.value[key]?.tasks.length === sourceCount
}

async function check(key: string) {
  const receipt = receipts.value.find(row => row.key === key)
  if (!receipt || loading.value.has(key)) return
  loading.value = new Set([...loading.value, key])
  failed.value = new Set([...failed.value].filter(value => value !== key))
  try {
    const result = await withRequestDeadline(
      signal => lookupSourceUnregisterReceipt(key, receipt.ids, signal), scope.signal,
    )
    if (!scope.signal.aborted && receipts.value.some(row => row.key === key)) {
      if (!Array.isArray(result?.tasks)) throw new Error('Invalid deregistration receipt response')
      observeUnregisterReceipt(key, { tasks: result.tasks })
    }
  } catch {
    if (!scope.signal.aborted) failed.value = new Set([...failed.value, key])
  } finally {
    loading.value = new Set([...loading.value].filter(value => value !== key))
  }
}

async function checkAutomatically(key: string, index = 0) {
  const row = receipts.value.find(value => value.key === key)
  if (!row || isSettled(key, row.ids.length)) return
  await check(key)
  if (scope.signal.aborted || isSettled(key, row.ids.length) || index >= retryDelays.length) return
  const timer = setTimeout(() => {
    timers.delete(timer)
    void checkAutomatically(key, index + 1)
  }, retryDelays[index])
  timers.add(timer)
}

watch(receipts, (rows) => {
  for (const { key } of rows) {
    if (attempts.has(key)) continue
    attempts.add(key)
    void checkAutomatically(key)
  }
}, { immediate: true })
onScopeDispose(() => {
  scope.abort()
  timers.forEach(timer => clearTimeout(timer))
})
</script>

<template>
  <section
    v-if="receipts.length"
    class="space-y-2 px-4 py-2 shrink-0"
  >
    <div
      v-for="row in receipts"
      :key="row.key"
      class="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 px-3 py-2 text-sm dark:border-amber-700"
    >
      <div role="status">
        <p v-if="isSettled(row.key, row.ids.length)">
          {{ t('protection.backupsPage.unregisterReceiptFound') }}
        </p>
        <p v-else>
          {{ t('protection.backupsPage.unregisterReceiptUnresolved') }}
        </p>
        <p v-if="failed.has(row.key)">
          {{ t('protection.backupsPage.unregisterReceiptCheckFailed') }}
        </p>
        <ul
          v-if="observations[row.key]?.tasks.length"
          class="flex flex-wrap gap-2"
        >
          <li
            v-for="task in observations[row.key].tasks"
            :key="task.task_uuid"
          >
            <RouterLink
              class="font-medium text-primary underline"
              :to="{ path: '/ops/tasks', query: { taskUuid: task.task_uuid } }"
            >
              {{ t('protection.backupsPage.unregisterReceiptViewTask', { source: task.source_id }) }}
            </RouterLink>
          </li>
        </ul>
      </div>
      <div class="flex items-center gap-2">
        <ElButton
          v-if="!isSettled(row.key, row.ids.length)"
          size="small"
          :loading="loading.has(row.key)"
          @click="check(row.key)"
        >
          {{ t('protection.backupsPage.unregisterReceiptCheck') }}
        </ElButton>
        <ElButton
          size="small"
          @click="dismissUnregisterReceipt(row.key)"
        >
          {{ t('common.close') }}
        </ElButton>
      </div>
    </div>
  </section>
</template>
