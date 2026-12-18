<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Info, ShieldX } from 'lucide-vue-next'
import DangerConfirmDialog from '../../components/DangerConfirmDialog.vue'
import HflPagination from '../../components/HflPagination.vue'
import ModulePage from '../../components/ModulePage.vue'
import { useAgentIntegrationMenus } from '../../composables/useAgentIntegrationMenus'
import { api } from '../../lib/api'
import { desktopGrantsEndpoint } from '../../lib/desktopOAuth'
import { unwrapApiPayload } from '../../lib/parse'

type OAuthGrant = {
  id: string
  application: string
  organization: string
  created_at: string
  expires_at: string
}

const { t, locale } = useI18n()
const menus = useAgentIntegrationMenus()
const rows = ref<OAuthGrant[]>([])
const count = ref(0)
const page = ref(1)
const pageSize = ref(20)
const error = ref(false)
const busy = ref(true)
const selectedRows = ref<OAuthGrant[]>([])
const pendingRevocations = ref<OAuthGrant[]>([])
const tableRef = ref<{ clearSelection: () => void }>()
const confirmOpen = computed({
  get: () => pendingRevocations.value.length > 0,
  set: (open: boolean) => { if (!open) pendingRevocations.value = [] },
})
const confirmItems = computed(() => pendingRevocations.value.map(grant => ({
  key: grant.id,
  name: 'ChatGPT',
  description: grant.organization,
})))

async function load() {
  busy.value = true
  error.value = false
  const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize.value) })
  try {
    const data = unwrapApiPayload<{ grants: OAuthGrant[], count: number } | null>(
      await api(`${desktopGrantsEndpoint}?${params.toString()}`),
    )
    if (!Array.isArray(data?.grants) || !Number.isInteger(data.count) || data.count < 0
        || data.grants.some(row => typeof row?.id !== 'string'
          || typeof row.application !== 'string' || typeof row.organization !== 'string'
          || typeof row.created_at !== 'string' || typeof row.expires_at !== 'string')) {
      throw new Error('Invalid desktop authorizations response')
    }
    rows.value = data.grants
    count.value = data.count
  } catch {
    error.value = true
  } finally {
    busy.value = false
  }
}

async function revoke() {
  const grants = pendingRevocations.value.slice()
  if (!grants.length || busy.value) return
  busy.value = true
  error.value = false
  try {
    const result = unwrapApiPayload<{ revoked: number } | null>(await api(
      `${desktopGrantsEndpoint}revoke/`, {
        method: 'POST',
        body: JSON.stringify({ grant_ids: grants.map(grant => grant.id) }),
      },
    ))
    if (!result || !Number.isInteger(result.revoked) || result.revoked < 0 || result.revoked > grants.length) {
      throw new Error('Invalid bulk revocation response')
    }
    pendingRevocations.value = []
    selectedRows.value = []
    tableRef.value?.clearSelection()
    count.value = Math.max(0, count.value - result.revoked)
    page.value = Math.min(page.value, Math.max(1, Math.ceil(count.value / pageSize.value)))
    await load()
  } catch {
    error.value = true
  } finally {
    busy.value = false
  }
}

function date(value: string) {
  const timestamp = Date.parse(value)
  return Number.isFinite(timestamp)
    ? new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(timestamp)
    : '—'
}

onMounted(load)
</script>

<template>
  <ModulePage
    :menus="menus"
    :title="t('agentIntegration.oauth')"
  >
    <main class="desktop-authorizations">
      <el-alert
        v-if="error"
        :title="t('desktopOAuth.managementError')"
        type="error"
        :closable="false"
      />
      <div
        v-if="!error"
        class="desktop-authorizations__toolbar"
      >
        <span
          v-if="selectedRows.length"
          role="status"
        >{{ t('desktopOAuth.selectedCount', { n: selectedRows.length }) }}</span>
        <div class="desktop-authorizations__toolbar-actions">
          <el-button
            type="danger"
            plain
            :disabled="busy || selectedRows.length === 0"
            @click="pendingRevocations = selectedRows.slice()"
          >
            <ShieldX
              :size="16"
              aria-hidden="true"
            />
            {{ t('desktopOAuth.revokeSelected') }}
          </el-button>
          <el-tooltip
            :content="t('desktopOAuth.revokeHint')"
            placement="top"
          >
            <button
              type="button"
              class="desktop-authorizations__help"
              :aria-label="t('desktopOAuth.revokeHint')"
            >
              <Info
                :size="17"
                aria-hidden="true"
              />
            </button>
          </el-tooltip>
        </div>
      </div>
      <el-table
        v-if="!error"
        ref="tableRef"
        v-loading="busy"
        :data="rows"
        :empty-text="t('desktopOAuth.noAuthorizations')"
        stripe
        row-key="id"
        class="desktop-authorizations__table"
        @selection-change="selectedRows = $event"
      >
        <el-table-column
          type="selection"
          width="48"
          fixed="left"
        />
        <el-table-column
          prop="id"
          :label="t('desktopOAuth.authorizationId')"
          min-width="220"
          show-overflow-tooltip
        />
        <el-table-column
          prop="application"
          :label="t('desktopOAuth.application')"
          min-width="190"
        >
          <template #default>
            <span class="desktop-authorizations__plugin">
              <img
                src="/ai-providers/openai.svg"
                width="16"
                height="16"
                alt=""
                aria-hidden="true"
              >
              {{ t('desktopOAuth.chatgpt') }}
            </span>
          </template>
        </el-table-column>
        <el-table-column
          prop="organization"
          :label="t('desktopOAuth.authorizedOrganization')"
          min-width="180"
          show-overflow-tooltip
        />
        <el-table-column
          :label="t('desktopOAuth.effectiveAt')"
          min-width="180"
        >
          <template #default="{ row }">
            <time :datetime="row.created_at">{{ date(row.created_at) }}</time>
          </template>
        </el-table-column>
        <el-table-column
          :label="t('desktopOAuth.expiryLabel')"
          min-width="180"
        >
          <template #default="{ row }">
            <time :datetime="row.expires_at">{{ date(row.expires_at) }}</time>
          </template>
        </el-table-column>
      </el-table>
      <HflPagination
        v-if="count > 0 && !error"
        v-model:current-page="page"
        v-model:page-size="pageSize"
        class="hfl-list-footer__pagination"
        layout="total, sizes, prev, pager, next"
        :page-sizes="[20, 50, 100]"
        :total="count"
        :disabled="busy"
        @current-change="load"
        @size-change="() => { page = 1; load() }"
      />
      <DangerConfirmDialog
        v-if="pendingRevocations.length"
        v-model="confirmOpen"
        :title="t('desktopOAuth.confirmRevocation')"
        :message="pendingRevocations.length > 1
          ? t('desktopOAuth.batchRevokeConfirm', { n: pendingRevocations.length })
          : ''"
        :warning="t('desktopOAuth.revokeHint')"
        :items="confirmItems"
        :items-heading="t('desktopOAuth.selectedCount', { n: pendingRevocations.length })"
        :cancel-text="t('desktopOAuth.cancel')"
        :confirm-text="t('desktopOAuth.confirmRevocation')"
        level="medium"
        :loading="busy"
        @confirm="revoke"
      />
    </main>
  </ModulePage>
</template>

<style scoped>
.desktop-authorizations { display: grid; gap: 16px; min-width: 0; }
.desktop-authorizations__toolbar { display: flex; align-items: center; justify-content: flex-end; gap: 12px; min-height: 32px; color: var(--el-text-color-secondary); font-size: 13px; }
.desktop-authorizations__toolbar-actions { display: inline-flex; align-items: center; gap: 6px; }
.desktop-authorizations__help { display: inline-grid; place-items: center; width: 28px; height: 28px; padding: 0; border: 0; border-radius: 50%; background: transparent; color: var(--el-text-color-secondary); cursor: help; }
.desktop-authorizations__help:hover, .desktop-authorizations__help:focus-visible { background: var(--el-fill-color-light); color: var(--el-color-primary); }
.desktop-authorizations__help:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: 1px; }
.desktop-authorizations__plugin { display: inline-flex; align-items: center; gap: 8px; color: var(--el-text-color-regular); }
.desktop-authorizations__plugin img { flex: none; }
.desktop-authorizations__table { width: 100%; }
.desktop-authorizations__table :deep(.el-table__body td.el-table__cell) { color: var(--el-text-color-regular); }
</style>
