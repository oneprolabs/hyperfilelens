<script setup lang="ts">
import { Info, Plus } from 'lucide-vue-next'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { currentUser } from '../../composables/useAuth'
import ModulePage from '../../components/ModulePage.vue'
import { useAgentIntegrationMenus } from '../../composables/useAgentIntegrationMenus'
import type { ApiError } from '../../lib/api'
import { canUseIntegrationEnrollment, codexInstallerURL, issueKeyEnrollment, listIntegrationKeys, readCodexRelease, type AgentPluginRelease, type IntegrationKey, type IntegrationKeyQuota, type KeyEnrollment } from '../../lib/agentIntegrationApi'
import { copyTextToClipboard } from '../../lib/clipboard'
import AgentUsageGuide from './AgentUsageGuide.vue'
import IntegrationKeyDialog from './IntegrationKeyDialog.vue'
import { pendingInstallPrompt, takeInstallPrompt } from './installPromptIntent'
import { formatKeyLifetime } from './keyLifetime'
import { installInstructions } from './platformInstallProfiles'

const { locale, t } = useI18n()
const route = useRoute()
const release = ref<Awaited<ReturnType<typeof readCodexRelease>>>(null)
const menus = useAgentIntegrationMenus(computed(() => release.value?.desktopOAuthEnabled === true))
const agentClients = [
  { name: 'ChatGPT', icon: '/ai-providers/openai.svg' },
  { name: 'Claude Code', icon: '/agent-platforms/claude-code.svg' },
  { name: 'Gemini CLI', icon: '/ai-providers/gemini.svg' },
  { name: 'Grok Build', icon: '/agent-platforms/grok-build.svg' },
  { name: 'GitHub Copilot', mark: 'GH', markClass: 'copilot' },
  { name: 'Windsurf', mark: 'W', markClass: 'windsurf' },
  { name: 'WorkBuddy', icon: '/agent-platforms/workbuddy.svg' },
] as const
const keys = ref<IntegrationKey[]>([])
const quota = ref<IntegrationKeyQuota>()
const quotaFull = computed(() => quota.value !== undefined && quota.value.used >= quota.value.limit)
const selectedId = ref('')
const promptGrant = ref<{
  code: string
  keyId: string
  keyExpiresAt: number | null
  expiresAt: number
  version: string
  skillCliArtifact?: AgentPluginRelease['skillCliArtifact']
  tlsOption: '' | '--allow-unverified-tls'
}>()
const generated = computed(() => renderPrompt())
const promptPreview = computed(() => renderPrompt(true))
const promptCountdown = computed(() => {
  const seconds = Math.max(0, Math.ceil(((promptGrant.value?.expiresAt ?? now.value) - now.value) / 1_000))
  const minutes = Math.floor(seconds / 60)
  return `${String(minutes).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
})
const enrollmentKeyId = ref<string>()
let enrollmentController: AbortController | undefined
const createOpen = ref(false)
const loading = ref(false)
const copied = ref(false)
const copyFailed = ref(false)
const error = ref('')
const now = ref(Date.now())
let clock: ReturnType<typeof setInterval> | undefined
let copyResetTimer: ReturnType<typeof setTimeout> | undefined
let copyAttempt = 0
let generation = 0
const instance = window.location.origin
const compatibilityOrigin = computed(() => release.value?.compatibilityOrigin)
const secure = computed(() => canUseIntegrationEnrollment(compatibilityOrigin.value))
const installerURL = codexInstallerURL(instance)
const tlsOption = computed(() => compatibilityOrigin.value === instance ? '--allow-unverified-tls' : '')
const canGenerate = computed(() => Boolean(release.value && installerURL && release.value.skillCliArtifact))
const releaseLoading = ref(true)
function refreshClock() {
  now.value = Date.now()
  if (promptGrant.value && now.value >= promptGrant.value.expiresAt) clearOutput()
}
function scheduleClock(hasPrompt: boolean) {
  clearInterval(clock)
  clock = setInterval(refreshClock, hasPrompt ? 1_000 : 30_000)
}
onMounted(() => scheduleClock(false))
watch(() => Boolean(promptGrant.value), scheduleClock, { flush: 'sync' })
onUnmounted(() => {
  clearOutput()
  clearInterval(clock)
  cancelEnrollment()
})
onMounted(async () => {
  release.value = await readCodexRelease()
  releaseLoading.value = false
})
const organization = computed(() => currentUser.value?.access_profile?.org_key)
const keyOptions = computed(() => keys.value.filter(key => key.status !== 'deleted').map(key => {
  const expiresAt = key.expires_at === null ? null : Date.parse(key.expires_at)
  const remaining = expiresAt === null ? null : expiresAt - now.value
  const status = remaining !== null && remaining <= 0 ? 'expired' : key.status
  return {
    id: key.id,
    label: `${key.name} · ${key.id.slice(0, 8)}`,
    status,
    expiresAt,
    validity: status === 'expired' ? '' : formatValidity(expiresAt),
  }
}))
const selected = computed(() => keyOptions.value.find(key => key.id === selectedId.value && key.status === 'active'))
const noUsableKey = computed(() => !loading.value && !error.value && secure.value && !keyOptions.value.some(key => key.status === 'active'))

function formatValidity(expiresAt: number | null) {
  if (expiresAt === null) return t('agentIntegration.lifetimes.m0')
  if (!Number.isFinite(expiresAt)) return ''
  return `${t('agentIntegration.remainingTime')}: ${formatKeyLifetime(expiresAt, now.value, locale.value, true)}`
}

function resetCopyFeedback() {
  copyAttempt++
  clearTimeout(copyResetTimer)
  copyResetTimer = undefined
  copied.value = false
  copyFailed.value = false
}

function clearOutput() {
  promptGrant.value = undefined
  resetCopyFeedback()
}
function cancelEnrollment() {
  enrollmentController?.abort()
  enrollmentController = undefined
  enrollmentKeyId.value = undefined
}

function selectKey() {
  generation++
  cancelEnrollment()
  error.value = ''
  clearOutput()
}
watch(selectedId, selectKey, { flush: 'sync' })

async function load() {
  selectedId.value = ''
  selectKey()
  const current = generation
  createOpen.value = false
  loading.value = true
  keys.value = []
  quota.value = undefined
  try {
    const result = await listIntegrationKeys()
    if (current === generation) {
      refreshClock()
      keys.value = result.keys
      quota.value = result.quota
      loading.value = false
      const requested = route.query.key_id
      if (typeof requested === 'string' && keyOptions.value.some(key => key.id === requested && key.status === 'active')) {
        selectedId.value = requested
      }
    }
  } catch {
    if (current === generation) error.value = t('agentIntegration.loadFailed')
  } finally {
    if (current === generation) loading.value = false
  }
}
watch(organization, load, { immediate: true, flush: 'sync' })

const autoPrompt = ref<ReturnType<typeof takeInstallPrompt>>()
watch([pendingInstallPrompt, () => route.query.key_id], () => {
  const intent = takeInstallPrompt(route.query.key_id)
  if (intent && intent.organization === organization.value) autoPrompt.value = intent
}, { immediate: true })
watch([autoPrompt, loading, releaseLoading], ([intent, keysLoading, packageLoading]) => {
  if (!intent || keysLoading || packageLoading) return
  autoPrompt.value = undefined
  if (intent.organization !== organization.value || route.query.key_id !== intent.keyId || error.value || !secure.value || !canGenerate.value) return
  refreshClock()
  if (!keyOptions.value.some(key => key.id === intent.keyId && key.status === 'active')) {
    error.value = t('agentIntegration.enrollmentFailed')
    return
  }
  selectedId.value = intent.keyId
  void generate()
})

function remember(created: IntegrationKey) {
  keys.value = [created, ...keys.value]
  if (quota.value) quota.value = { ...quota.value, used: quota.value.used + 1 }
  selectedId.value = created.id
}

async function generate() {
  refreshClock()
  if (!secure.value || !canGenerate.value || releaseLoading.value || loading.value || enrollmentKeyId.value || !selected.value) return
  const keyId = selected.value.id
  if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(keyId)) return
  error.value = ''
  clearOutput()
  enrollmentKeyId.value = keyId
  const request = new AbortController()
  enrollmentController = request
  try {
    const grant = await issueKeyEnrollment(keyId, request.signal,
      ...(compatibilityOrigin.value ? [compatibilityOrigin.value] : []))
    if (!request.signal.aborted && enrollmentController === request) completeEnrollment(keyId, grant)
  } catch (failure) {
    if (!request.signal.aborted && enrollmentController === request) {
      error.value = t((failure as Partial<ApiError> | null)?.status === 429
        ? 'agentIntegration.enrollmentRateLimited' : 'agentIntegration.enrollmentFailed')
    }
  } finally {
    if (enrollmentController === request) cancelEnrollment()
  }
}

function completeEnrollment(keyId: string, grant: KeyEnrollment) {
  refreshClock()
  const key = selected.value
  const version = release.value?.version
  const skillCliArtifact = release.value?.skillCliArtifact
  if (enrollmentKeyId.value !== keyId || !version || !skillCliArtifact || !installerURL
    || key?.id !== keyId || !/^hfl_connect_[a-f0-9]{64}$/.test(grant.connection_code)) return
  const expiresAt = Date.parse(grant.expires_at)
  if (!(expiresAt > now.value)) return
  promptGrant.value = { code: grant.connection_code, keyId, keyExpiresAt: key.expiresAt, expiresAt, version, skillCliArtifact, tlsOption: tlsOption.value }
}

function formatKeyValidity(expiresAt: number | null) {
  if (expiresAt === null) return t('agentIntegration.keyValidityNoExpiry')
  if (!Number.isFinite(expiresAt)) return t('agentIntegration.keyValidityUnknown')
  if (expiresAt <= now.value) return t('agentIntegration.states.expired')
  return t('agentIntegration.keyValidityRemaining', {
    remaining: formatKeyLifetime(expiresAt, now.value, locale.value, true),
  })
}

function renderPrompt(maskCode = false) {
  const grant = promptGrant.value
  if (!grant || now.value >= grant.expiresAt) return ''
  const code = maskCode ? `${grant.code.slice(0, 16)}${'*'.repeat(grant.code.length - 20)}${grant.code.slice(-4)}` : grant.code
  if (!grant.skillCliArtifact) return ''
  const artifactURL = `${instance}/api/v1/agent-integration/plugin-release/artifacts/${encodeURIComponent(grant.skillCliArtifact.filename)}`
  return t('agentIntegration.platformInstallPrompt', {
    instructions: installInstructions(),
    artifact: artifactURL,
    sha256: grant.skillCliArtifact.sha256,
    installer: installerURL,
    args: [grant.tlsOption, `--connect-stdin --key-id "${grant.keyId}"`, `"${instance}"`, `"${grant.version}"`].filter(Boolean).join(' '),
    keyId: grant.keyId,
    origin: instance,
    tlsOption: grant.tlsOption,
    certificateNote: t(grant.tlsOption ? 'agentIntegration.compatibilityPromptNote' : 'agentIntegration.strictPromptNote'),
    connection: t('agentIntegration.localConnectionPrompt', { code }),
    tokenExpiresAt: new Date(grant.expiresAt).toISOString(),
    keyValidity: formatKeyValidity(grant.keyExpiresAt),
  })
}

async function copyPrompt() {
  refreshClock()
  if (!generated.value) return
  const attempt = ++copyAttempt
  copyFailed.value = false
  try {
    await copyTextToClipboard(generated.value)
    if (attempt !== copyAttempt) return
    clearTimeout(copyResetTimer)
    copied.value = true
    copyResetTimer = setTimeout(() => {
      copied.value = false
      copyResetTimer = undefined
    }, 3_000)
  } catch {
    if (attempt !== copyAttempt) return
    resetCopyFeedback()
    copyFailed.value = true
  }
}
</script>

<template>
  <ModulePage
    :menus="menus"
    :title="t('agentIntegration.title')"
  >
    <section class="integration-page">
      <section
        class="integration-section integration-clients"
        aria-labelledby="integration-clients-heading"
      >
        <header class="integration-section-header">
          <h2 id="integration-clients-heading">
            {{ t('agentIntegration.clientsHeading') }}
          </h2>
        </header>
        <div class="integration-section-body">
          <ul
            class="integration-clients-list"
            role="list"
          >
            <li
              v-for="client in agentClients"
              :key="client.name"
              class="integration-client"
            >
              <span class="integration-client-icon">
                <img
                  v-if="'icon' in client"
                  :src="client.icon"
                  alt=""
                  width="20"
                  height="20"
                >
                <span
                  v-else
                  class="integration-client-mark"
                  :class="`integration-client-mark-${client.markClass}`"
                  aria-hidden="true"
                >{{ client.mark }}</span>
              </span>
              <span class="integration-client-name">{{ client.name }}</span>
            </li>
          </ul>
        </div>
      </section>
      <section
        class="integration-section integration-install"
        aria-labelledby="integration-install-heading"
      >
        <header class="integration-section-header">
          <h2 id="integration-install-heading">
            {{ t('agentIntegration.generator') }}
          </h2>
        </header>
        <div class="integration-section-body integration-install-body">
          <el-alert
            v-if="!release && !releaseLoading"
            :title="t('agentIntegration.sourceMissing')"
            type="info"
            :closable="false"
          />
          <el-alert
            v-if="release && !release.skillCliArtifact && !releaseLoading"
            :title="t('agentIntegration.platformSourceMissing')"
            type="info"
            :closable="false"
          />
          <p
            v-if="!secure"
            role="alert"
          >
            {{ t('agentIntegration.https') }}
          </p>
          <p
            v-if="error"
            role="alert"
          >
            {{ error }}
          </p>
          <form
            class="integration-form"
            @submit.prevent="generate"
          >
            <div class="integration-form-row">
              <div class="integration-key-field">
                <div class="integration-key-field-header">
                  <label for="integration-key-select">{{ t('agentIntegration.installKey') }}</label>
                  <el-button
                    class="integration-key-create"
                    type="primary"
                    link
                    :disabled="loading || !secure || quotaFull"
                    @click="createOpen = true"
                  >
                    <Plus
                      :size="15"
                      aria-hidden="true"
                    />
                    <span>{{ t('agentIntegration.create') }}</span>
                  </el-button>
                </div>
                <el-select
                  id="integration-key-select"
                  v-model="selectedId"
                  :loading="loading"
                  :placeholder="t('agentIntegration.pickKey')"
                  @visible-change="refreshClock"
                >
                  <el-option
                    v-for="key in keyOptions"
                    :key="key.id"
                    :value="key.id"
                    :label="key.label"
                    :disabled="key.status !== 'active'"
                    class="integration-key-option"
                  >
                    <span
                      class="integration-key-name"
                      :title="key.label"
                    >{{ key.label }}</span>
                    <span class="integration-key-details">
                      <el-tag
                        :type="key.status === 'active' ? 'success' : key.status === 'disabled' ? 'warning' : 'info'"
                        size="small"
                      >{{ t(`agentIntegration.states.${key.status}`) }}</el-tag>
                      <span v-if="key.validity">{{ key.validity }}</span>
                    </span>
                  </el-option>
                </el-select>
              </div>
              <el-button
                type="primary"
                native-type="submit"
                :loading="Boolean(enrollmentKeyId)"
                :disabled="!secure || !canGenerate || loading || releaseLoading || enrollmentKeyId || !selected"
              >
                {{ t('agentIntegration.generate') }}
              </el-button>
            </div>
            <p
              v-if="quotaFull || noUsableKey"
              class="integration-key-hint"
            >
              {{ t(quotaFull ? 'agentIntegration.quotaReached' : 'agentIntegration.noUsableKey') }}
            </p>
          </form>
          <div class="integration-result">
            <div class="integration-result-header">
              <h3 id="integration-prompt-preview">
                {{ t('agentIntegration.installPrompt') }}
              </h3>
            </div>
            <div
              id="integration-prompt-help"
              class="integration-prompt-help"
            >
              <ol
                class="integration-prompt-steps"
                role="list"
              >
                <li>
                  <span
                    class="integration-prompt-step-number"
                    aria-hidden="true"
                  >1</span>
                  <span>{{ t('agentIntegration.installPromptPasteStep') }}</span>
                </li>
                <li>
                  <span
                    class="integration-prompt-step-number"
                    aria-hidden="true"
                  >2</span>
                  <span>{{ t('agentIntegration.installPromptConnectStep') }}</span>
                </li>
              </ol>
              <p class="integration-prompt-note">
                <Info
                  :size="14"
                  aria-hidden="true"
                />
                <span>{{ t('agentIntegration.installPromptTokenNote') }}</span>
              </p>
            </div>
            <p
              v-if="copyFailed"
              class="integration-copy-error"
              role="alert"
            >
              {{ t('agentIntegration.copyFailed') }}
            </p>
            <p v-if="!generated">
              {{ t('agentIntegration.promptEmpty') }}
            </p>
            <template v-else>
              <div class="integration-prompt-box">
                <pre
                  tabindex="0"
                  aria-labelledby="integration-prompt-preview"
                >{{ promptPreview }}</pre>
                <el-button
                  class="integration-prompt-copy"
                  type="primary"
                  size="small"
                  aria-describedby="integration-prompt-help"
                  @click="copyPrompt"
                >
                  <span
                    class="integration-copy-label"
                    :data-idle-label="t('agentIntegration.copyInstallPrompt')"
                  >
                    <span aria-live="polite">{{ t(copied ? 'agentIntegration.copied' : 'agentIntegration.copyInstallPrompt') }}</span>
                  </span>
                </el-button>
              </div>
              <p class="integration-prompt-countdown">
                {{ t('agentIntegration.promptCountdown') }}
                <strong role="timer">{{ promptCountdown }}</strong>
              </p>
            </template>
          </div>
        </div>
      </section>
      <AgentUsageGuide />
      <IntegrationKeyDialog
        v-model="createOpen"
        :compatibility-origin="compatibilityOrigin"
        @created="remember"
        @quota-reached="quota = $event"
      />
    </section>
  </ModulePage>
</template>

<style scoped>
.integration-page {
  --integration-section-inline: clamp(14px, 2vw, 22px);
  display: grid;
  gap: 16px;
  min-width: 0;
}
.integration-page :deep(.integration-section) {
  min-width: 0;
  border: 1px solid var(--el-border-color-light);
  border-radius: 10px;
  background: var(--el-bg-color);
  overflow: hidden;
}
.integration-page :deep(.integration-section-header) {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px var(--integration-section-inline);
  border-block-end: 1px solid var(--el-border-color-light);
  background: var(--el-fill-color-lighter);
}
.integration-page :deep(.integration-section-header::before) {
  content: '';
  flex: 0 0 3px;
  block-size: 16px;
  border-radius: 2px;
  background: var(--el-color-primary);
}
.integration-page :deep(.integration-section-header h2) {
  margin: 0;
  color: var(--el-text-color-primary);
  font-size: 15px;
  font-weight: 600;
}
.integration-page :deep(.integration-section-body) {
  min-width: 0;
  padding: 16px var(--integration-section-inline);
}
.integration-install .integration-section-header {
  background: var(--el-fill-color-lighter);
  background: color-mix(in srgb, var(--el-color-primary) 7%, var(--el-bg-color));
}
.integration-install-body { display: grid; gap: 16px; }
.integration-install-body > p { margin: 0; }
.integration-clients-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.integration-client {
  display: flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  gap: 8px;
  padding: 6px 10px 6px 8px;
  border: 1px solid var(--el-border-color-light);
  border-radius: var(--el-border-radius-base);
  background-color: var(--el-fill-color-extra-light);
  color: var(--el-text-color-primary);
}
.integration-client-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 6px;
  background-color: var(--el-bg-color);
}
.integration-client-icon img { width: 20px; height: 20px; object-fit: contain; }
.integration-client-name { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.integration-client-mark { display: grid; place-items: center; width: 20px; height: 20px; font-size: 15px; font-weight: 750; line-height: 1; }
.integration-client-mark-copilot { color: #6e40c9; font-size: 10px; letter-spacing: -0.06em; }
.integration-client-mark-windsurf { color: #1689e8; }
.integration-form, .integration-result { display: grid; gap: 8px; }
.integration-form-row { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px 12px; }
.integration-key-field { display: grid; flex: 0 1 400px; min-width: 0; gap: 6px; }
.integration-key-field-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 12px; }
.integration-key-field-header label { color: var(--el-text-color-primary); font-weight: 600; }
.integration-key-field .el-select { min-width: 0; width: 100%; }
.integration-key-create.el-button { min-height: 24px; }
.integration-key-create svg { margin-inline-end: 4px; }
.integration-key-hint { margin: 0; color: var(--el-text-color-regular); font-size: 13px; }
.integration-key-option { display: grid; align-content: center; gap: 4px; height: 54px; line-height: 1.25; }
.integration-key-name { overflow: hidden; text-overflow: ellipsis; }
.integration-key-details { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.integration-result {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--el-border-color-light);
  border-radius: var(--el-border-radius-base);
  background: var(--el-fill-color-lighter);
}
.integration-result h3 { margin: 0; color: var(--el-text-color-primary); font-size: 14px; font-weight: 600; }
.integration-result p { margin: 0; color: var(--el-text-color-regular); font-size: 13px; line-height: 1.55; }
.integration-copy-label { display: inline-grid; place-items: center; }
.integration-copy-label::before, .integration-copy-label > span { grid-area: 1 / 1; }
.integration-copy-label::before { content: attr(data-idle-label); visibility: hidden; }
.integration-result .integration-copy-error { color: var(--el-color-danger); }
.integration-prompt-help {
  display: grid;
  gap: 6px;
  min-width: 0;
}
.integration-prompt-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
  margin: 0;
  padding: 0;
  list-style: none;
  color: var(--el-text-color-primary);
  font-size: 13px;
  line-height: 1.55;
}
.integration-prompt-steps li,
.integration-prompt-note {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
}
.integration-prompt-step-number {
  display: inline-grid;
  flex: 0 0 20px;
  block-size: 20px;
  place-items: center;
  border-radius: 50%;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 12px;
  font-weight: 600;
}
.integration-prompt-note svg {
  flex: none;
  margin-block-start: 3px;
  color: var(--el-text-color-secondary);
}
.integration-prompt-box {
  position: relative;
  min-inline-size: 0;
  /* Reserve only the top action strip, not a column beside the prompt. */
  padding: 44px 12px 10px;
  border: 1px solid var(--el-border-color-light);
  border-radius: var(--el-border-radius-base);
  background: var(--el-bg-color);
}
.integration-prompt-copy {
  position: absolute;
  inset-block-start: 10px;
  inset-inline-end: 12px;
  margin: 0;
}
.integration-prompt-box pre {
  max-block-size: 240px;
  margin: 0;
  overflow: auto;
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}

.integration-prompt-countdown strong { white-space: nowrap; color: var(--el-text-color-primary); font-variant-numeric: tabular-nums; }

@media (max-width: 560px) {
  .integration-form-row { align-items: stretch; flex-direction: column; }
  .integration-key-field { flex-basis: auto; }
  .integration-prompt-steps { flex-direction: column; }
}
</style>
