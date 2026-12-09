<script setup lang="ts">
import { ChevronDown, Ellipsis, Info } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import DangerConfirmDialog from '../../components/DangerConfirmDialog.vue'
import ModulePage from '../../components/ModulePage.vue'
import { useAgentIntegrationMenus } from '../../composables/useAgentIntegrationMenus'
import { agentIntegrationPath } from '../../lib/agentIntegrationNavigation'
import { currentUser } from '../../composables/useAuth'
import { listIntegrationKeys, updateIntegrationKey, type IntegrationKey, type IntegrationKeyQuota, type KeyOperation } from '../../lib/agentIntegrationApi'
import IntegrationKeyAuditDrawer from './IntegrationKeyAuditDrawer.vue'
import IntegrationKeyDialog from './IntegrationKeyDialog.vue'
import { integrationKeyLifetime } from './integrationKeyLifetime'
import { requestInstallPrompt } from './installPromptIntent'
import IntegrationKeyRevealDialog from './IntegrationKeyRevealDialog.vue'

const { t, locale } = useI18n()
const router = useRouter()
const organization = computed(() => currentUser.value?.access_profile?.org_key)
const menus = useAgentIntegrationMenus()
const keys = ref<IntegrationKey[]>([])
const quota = ref<IntegrationKeyQuota>()
const quotaFull = computed(() => quota.value !== undefined && quota.value.used >= quota.value.limit)
const selectedKeys = ref<IntegrationKey[]>([])
const batchResult = ref<{ succeeded: number; failed: number; skipped: number }>()
const loading = ref(false)
const createOpen = ref(false)
const revealKey = ref<IntegrationKey>()
const auditKey = ref<IntegrationKey>()
const error = ref('')
const busy = ref(false)
const batchMenuOpen = ref(false)
type OperationScope = 'single' | 'selection' | 'all'
const pending = ref<{ keys: IntegrationKey[]; operation: KeyOperation; scope: OperationScope; skipped: number }>()
const batchActions = ['enable', 'disable', 'delete', 'disableAll'] as const
type BatchAction = typeof batchActions[number]
const confirmOpen = computed({
  get: () => pending.value !== undefined,
  set: (open: boolean) => { if (!open) pending.value = undefined },
})
const confirmAction = computed(() => {
  const action = pending.value
  if (!action) return undefined
  const { scope, operation, keys, skipped } = action
  const kind = scope === 'all' ? 'disableAll' : operation
  return {
    title: t(scope === 'single' ? `agentIntegration.${operation}` : `agentIntegration.batch.titles.${kind}`),
    message: t(scope === 'single' ? `agentIntegration.${operation}Confirm` : `agentIntegration.batch.confirm.${kind}`, { n: keys.length }),
    label: t(scope === 'all' ? 'agentIntegration.batch.disableAll' : `agentIntegration.${operation}`),
    warning: skipped ? t('agentIntegration.batch.skipped', { n: skipped }) : '',
    items: keys.map(key => ({ key: key.id, name: key.name, description: key.id })),
    level: scope === 'all' || operation === 'delete' ? 'high' as const : 'medium' as const,
  }
})
let generation = 0
onBeforeUnmount(() => { generation++ })

async function openInstallationPrompt(key: IntegrationKey) {
  if (!canInstallWithKey(key)) return
  const org = organization.value
  const keyId = key.id
  const failed = await router.push({ path: agentIntegrationPath, query: { key_id: keyId } })
  const route = router.currentRoute.value
  if (!failed && route.path === agentIntegrationPath && route.query.key_id === keyId && organization.value === org) {
    requestInstallPrompt(keyId, org)
  }
}

function hasExpired(key: IntegrationKey) {
  return key.expires_at !== null && Date.parse(key.expires_at) <= Date.now()
}

function canInstallWithKey(key: IntegrationKey) {
  return key.status === 'active' && !hasExpired(key)
}

function eligible(key: IntegrationKey, operation: KeyOperation) {
  if (operation === 'delete') return key.status !== 'deleted'
  return operation === 'enable' ? key.status === 'disabled' && !hasExpired(key) : canInstallWithKey(key)
}

function batchCandidates(action: BatchAction) {
  return action === 'disableAll' ? keys.value : selectedKeys.value
}

function batchDisabled(action: BatchAction) {
  const operation = action === 'disableAll' ? 'disable' : action
  return loading.value || busy.value || !batchCandidates(action).some(key => eligible(key, operation))
}

function openBatch(action: BatchAction) {
  if (batchDisabled(action)) return
  const all = action === 'disableAll'
  const operation = all ? 'disable' : action
  const candidates = batchCandidates(action)
  const targets = candidates.filter(key => eligible(key, operation))
  if (targets.length === 0) return
  batchResult.value = undefined
  pending.value = { keys: targets, operation, scope: all ? 'all' : 'selection', skipped: all ? 0 : candidates.length - targets.length }
}

function openSingle(key: IntegrationKey, operation: KeyOperation) {
  if (busy.value || loading.value || !eligible(key, operation)) return
  batchResult.value = undefined
  pending.value = { keys: [key], operation, scope: 'single', skipped: 0 }
}

async function load() {
  const current = ++generation
  loading.value = true
  error.value = ''
  keys.value = []
  quota.value = undefined
  selectedKeys.value = []
  batchResult.value = undefined
  pending.value = undefined
  revealKey.value = undefined
  auditKey.value = undefined
  try {
    const result = await listIntegrationKeys()
    if (current === generation) {
      keys.value = result.keys
      quota.value = result.quota
    }
  } catch {
    if (current === generation) error.value = t('agentIntegration.loadFailed')
  } finally {
    if (current === generation) loading.value = false
  }
}
watch(organization, load, { immediate: true, flush: 'sync' })

async function applyOperation() {
  const action = pending.value
  if (!action || busy.value) return
  const current = generation
  busy.value = true
  error.value = ''
  try {
    if (action.scope === 'single') {
      await updateIntegrationKey(action.keys[0].id, action.operation)
      if (current === generation) await load()
      return
    }

    const result = { succeeded: 0, failed: 0, skipped: action.skipped }
    // Keep the existing per-key authorization and audit trail, and stop the
    // queue if the user navigates away or switches organizations.
    for (const key of action.keys) {
      if (current !== generation) return
      if (!eligible(key, action.operation)) {
        result.skipped++
        continue
      }
      try {
        await updateIntegrationKey(key.id, action.operation)
        result.succeeded++
      } catch {
        result.failed++
      }
    }
    if (current !== generation) return
    const refresh = load()
    const refreshGeneration = generation
    await refresh
    if (generation === refreshGeneration) batchResult.value = result
  } catch {
    if (current === generation) error.value = t('agentIntegration.updateFailed')
  } finally {
    busy.value = false
  }
}

function date(value: string | null) {
  const timestamp = value ? Date.parse(value) : NaN
  return Number.isFinite(timestamp)
    ? new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(timestamp)
    : '—'
}

function keyRowClass({ row }: { row: IntegrationKey }) {
  return row.id === auditKey.value?.id ? 'integration-key-audit-active' : ''
}

function lifetimeLabel(key: IntegrationKey) {
  const months = integrationKeyLifetime(key)
  if (months === undefined) return '—'
  return t(months === 'custom' ? 'agentIntegration.customLifetime' : `agentIntegration.lifetimes.m${months}`)
}

</script>

<template>
  <ModulePage
    :menus="menus"
    :title="t('agentIntegration.keys')"
  >
    <section class="integration-keys">
      <div class="integration-links">
        <el-button
          type="primary"
          :disabled="busy || loading || quotaFull"
          @click="createOpen = true"
        >
          {{ t('agentIntegration.create') }}
        </el-button>
        <div class="integration-batch-actions">
          <el-dropdown
            trigger="click"
            popper-class="hfl-actions-dropdown"
            :disabled="busy"
            @visible-change="batchMenuOpen = $event"
          >
            <el-button
              class="integration-batch-menu"
              :loading="busy"
            >
              {{ t('agentIntegration.more') }}
              <ChevronDown
                :size="16"
                class="hfl-list-more__chev"
                :class="{ 'hfl-list-more__chev--open': batchMenuOpen }"
                aria-hidden="true"
              />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item
                  v-for="action in batchActions"
                  :key="action"
                  :disabled="batchDisabled(action)"
                  :divided="action === 'disableAll'"
                  :class="{ 'el-dropdown-menu__item--danger': action === 'delete' || action === 'disableAll' }"
                  @click="openBatch(action)"
                >
                  {{ t(action === 'disableAll' ? 'agentIntegration.batch.disableAll' : `agentIntegration.${action}`) }}
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-tooltip
            :content="t('agentIntegration.batch.hint')"
            placement="top"
          >
            <button
              type="button"
              class="integration-batch-help"
              :aria-label="t('agentIntegration.batch.hint')"
            >
              <Info
                :size="16"
                aria-hidden="true"
              />
            </button>
          </el-tooltip>
        </div>
        <span
          v-if="quota"
          class="integration-key-quota"
        >
          <span>{{ t('agentIntegration.quotaUsage', quota) }}</span>
          <el-tooltip
            :content="t('agentIntegration.quotaUsageHint')"
            placement="top"
          >
            <button
              type="button"
              class="integration-quota-help"
              :aria-label="t('agentIntegration.quotaUsageHint')"
            >
              <Info
                :size="14"
                aria-hidden="true"
              />
            </button>
          </el-tooltip>
        </span>
      </div>
      <el-alert
        v-if="quotaFull"
        :title="t('agentIntegration.quotaReached')"
        type="warning"
        :closable="false"
        show-icon
      />
      <el-alert
        v-if="error && !pending"
        :title="error"
        type="error"
        :closable="false"
      />
      <el-alert
        v-if="batchResult"
        :title="t('agentIntegration.batch.result', batchResult)"
        :type="batchResult.failed || batchResult.skipped ? 'warning' : 'success'"
        show-icon
        @close="batchResult = undefined"
      />
      <el-table
        v-loading="loading || busy"
        :data="keys"
        :row-class-name="keyRowClass"
        :empty-text="t('agentIntegration.empty')"
        stripe
        row-key="id"
        @selection-change="selectedKeys = $event"
      >
        <el-table-column
          type="selection"
          width="44"
          fixed="left"
        />
        <el-table-column
          prop="name"
          :label="t('agentIntegration.name')"
          min-width="140"
        >
          <template #default="{ row }">
            <button
              class="integration-key-audit-link"
              :aria-expanded="row.id === auditKey?.id"
              type="button"
              @click="auditKey = row"
            >
              {{ row.name }}
            </button>
          </template>
        </el-table-column>
        <el-table-column
          prop="id"
          :label="t('agentIntegration.keyId')"
          min-width="150"
          show-overflow-tooltip
        />
        <el-table-column
          :label="t('agentIntegration.createdAt')"
          min-width="155"
        >
          <template #default="{ row }">
            {{ date(row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column
          :label="t('agentIntegration.expires')"
          min-width="155"
        >
          <template #default="{ row }">
            {{ date(row.expires_at) }}
          </template>
        </el-table-column>
        <el-table-column
          :label="t('agentIntegration.keyLifetime')"
          min-width="136"
        >
          <template #default="{ row }">
            {{ lifetimeLabel(row) }}
          </template>
        </el-table-column>
        <el-table-column
          :label="t('agentIntegration.status')"
          min-width="100"
        >
          <template #default="{ row }">
            <el-tag
              :type="row.status === 'active' ? 'success' : row.status === 'disabled' ? 'warning' : 'info'"
              size="small"
            >
              {{ t(`agentIntegration.states.${row.status}`) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column
          :label="t('agentIntegration.actions')"
          width="96"
          fixed="right"
          align="center"
          class-name="hfl-table-no-tooltip"
        >
          <template #default="{ row }">
            <el-dropdown
              trigger="click"
              placement="bottom-end"
              popper-class="hfl-actions-dropdown"
            >
              <button
                type="button"
                class="integration-key-more"
                :aria-label="t('agentIntegration.more')"
                :title="t('agentIntegration.more')"
              >
                <Ellipsis
                  :size="18"
                  aria-hidden="true"
                />
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item
                    v-if="row.status === 'active'"
                    @click="revealKey = row"
                  >
                    {{ t('agentIntegration.reveal') }}
                  </el-dropdown-item>
                  <el-dropdown-item
                    v-if="row.status === 'active'"
                    @click="openSingle(row, 'disable')"
                  >
                    {{ t('agentIntegration.disable') }}
                  </el-dropdown-item>
                  <el-dropdown-item
                    v-if="row.status === 'disabled'"
                    @click="openSingle(row, 'enable')"
                  >
                    {{ t('agentIntegration.enable') }}
                  </el-dropdown-item>
                  <el-dropdown-item @click="openSingle(row, 'delete')">
                    {{ t('agentIntegration.delete') }}
                  </el-dropdown-item>
                  <el-dropdown-item
                    divided
                    @click="auditKey = row"
                  >
                    {{ t('agentIntegration.viewKeyAudit') }}
                  </el-dropdown-item>
                  <el-dropdown-item
                    v-if="row.status === 'active'"
                    :disabled="!canInstallWithKey(row)"
                    @click="openInstallationPrompt(row)"
                  >
                    {{ t('agentIntegration.generate') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>
      <span
        class="integration-selection-count hfl-list-footer__selected"
        role="status"
      >
        {{ t('ops.alertsCenter.common.selectedCount', { n: selectedKeys.length }) }}
      </span>
      <IntegrationKeyDialog
        v-model="createOpen"
        @created="load"
        @quota-reached="quota = $event"
      />
      <IntegrationKeyAuditDrawer
        v-if="auditKey"
        :key="auditKey.id"
        :api-key="auditKey"
        @close="auditKey = undefined"
      />
      <IntegrationKeyRevealDialog
        :key-id="revealKey?.id"
        @close="revealKey = undefined"
      />
      <DangerConfirmDialog
        v-if="confirmAction"
        v-model="confirmOpen"
        :title="confirmAction.title"
        :message="confirmAction.message"
        :warning="confirmAction.warning"
        :items="confirmAction.items"
        :cancel-text="t('common.cancel')"
        :confirm-text="confirmAction.label"
        :level="confirmAction.level"
        :loading="busy"
        :error-text="error"
        @confirm="applyOperation"
      />
    </section>
  </ModulePage>
</template>

<style scoped>
:deep(.el-table__body tr.integration-key-audit-active > td.el-table__cell) {
  background-color: var(--el-color-primary-light-9);
}
.integration-key-audit-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  text-align: start;
  overflow-wrap: anywhere;
  cursor: pointer;
}

.integration-key-audit-link:hover {
  text-decoration: underline;
}

.integration-keys { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.integration-links, .integration-batch-actions { display: flex; align-items: center; gap: 8px; }
.integration-links { flex-wrap: wrap; }
.integration-key-quota { display: inline-flex; align-items: center; gap: 4px; margin-inline-start: auto; color: var(--el-text-color-regular); font-size: 13px; }
.integration-selection-count { color: var(--el-text-color-regular); }
.integration-key-more, .integration-batch-help, .integration-quota-help {
  display: inline-grid;
  place-items: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 0;
  border-radius: var(--el-border-radius-base);
  background-color: transparent;
  color: var(--el-text-color-regular);
  cursor: pointer;
}
.integration-batch-help, .integration-quota-help { width: 28px; height: 28px; }
.integration-key-more:hover,
.integration-key-more:focus-visible,
.integration-batch-help:hover,
.integration-batch-help:focus-visible,
.integration-quota-help:hover,
.integration-quota-help:focus-visible,
.integration-key-more[aria-expanded='true'] {
  background-color: var(--el-fill-color-light);
  color: var(--el-text-color-primary);
}
.integration-key-more:focus-visible, .integration-batch-help:focus-visible, .integration-quota-help:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: -2px; }
</style>
