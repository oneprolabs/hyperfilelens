<script setup lang="ts">
import '../../styles/fullscreen-form-styles'
import '../../styles/snapshot-picker.css'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowLeft,
  CirclePlus,
  File,
  FolderOpen,
  LoaderCircle,
  MessageSquare,
  Monitor,
  Plus,
  RefreshCw,
  Search,
  Share2,
  Trash2,
  TriangleAlert,
} from 'lucide-vue-next'
import { ElMessage, ElSwitch, ElTag } from 'element-plus'
import { useI18n } from 'vue-i18n'
import HflPopover from '../../components/HflPopover.vue'
import { useCopilotSelectionPreview } from '../../composables/useCopilotSelectionPreview'
import { useResourceCapabilities } from '../../composables/useResourceCapabilities'
import { useTenantPermissions } from '../../composables/useTenantPermissions'
import { currentUser, getEffectiveOrgKey } from '../../composables/useAuth'
import { useKnowledgeSourceForm, type BackupScopePickerNode, type KnowledgeSourceType } from '../../composables/useKnowledgeSourceForm'
import { apiErrorMessage } from '../../lib/api'
import { presentError, resolveQuotaGuidance } from '../../lib/errors'
import { isManagedChatGatewayReselectionError } from '../../lib/managedChatGateway'
import { formatBytes } from '../../lib/kopiaProgress'
import { snapshotOptionLabel } from '../../lib/snapshotPicker'
import { lifecycleStatusTagAttrs } from '../../lib/statusTag'
import {
  createCopilotSession,
  fetchCopilotReadiness,
  listCopilotGatewayOptions,
  selectManagedChatGateway,
  type ManagedChatGatewaySelection,
  type LensAdmissionPreview,
  type LensAnalysisType,
  type LensCopilotGatewayOption,
  type LensCopilotReadiness,
} from '../../lib/lensApi'

const router = useRouter()
const { n, t } = useI18n()
const autoUpdateEnabled = ref(false)
const { has } = useTenantPermissions()
const managedChat = computed(() => __HFL_EXTENSIONS_FRONTEND__
  && currentUser.value?.access_profile?.organization_mode === 'personal')
const managedSelection = ref<ManagedChatGatewaySelection | null>(null)
const managedGatewayError = ref('')
const managedSelectionToken = computed(() => managedSelection.value?.gateway_selection_token)
let gatewayController: AbortController | null = null
let gatewayGeneration = 0
let optionsLoadGeneration = 0
let selectionTimer: ReturnType<typeof setTimeout> | undefined
let selectionExpiresAt = 0

type SubmitBlockCode =
  | 'agent_model'
  | 'backup_source'
  | 'snapshot'
  | 'source_scope'
  | 'selection_preview'
  | 'public_gateway'
  | 'private_gateway'

type SubmitBlocker = {
  code: SubmitBlockCode
  message: string
}

const sourceType = ref<KnowledgeSourceType>('backup_source')
const editingId = ref<number | null>(null)
const submitting = ref(false)
const sourceSearchText = ref('')
const snapshotSearchText = ref('')
const gatewayRefreshing = ref(false)
const gatewayOptionsResolved = ref(false)
const gatewayOptionsLoadFailed = ref(false)
const gatewayOptions = ref<LensCopilotGatewayOption[]>([])
const readiness = ref<LensCopilotReadiness | null>(null)
const selectedAnalysisType = ref<LensAnalysisType>('knowledge_qa')
const gatewayMode = ref<'auto' | 'manual'>('auto')
const gatewayLinkId = ref<number | null>(null)
const backupScopePickerWidth = ref(460)
const backupScopeStackRef = ref<HTMLElement | null>(null)
const privateGatewayCardRef = ref<HTMLElement | null>(null)
let backupScopeResizeObserver: ResizeObserver | null = null
let createIdempotencyKey: string | null = null
let createRequestFingerprint = ''

function newCreateIdempotencyKey(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  return `chat-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

const readyGateways = computed(() => gatewayOptions.value.filter(
  (row) => row.online && row.hfl_usable && row.copilot_eligible,
))
const privateGatewayRows = computed(() => gatewayOptions.value.filter(
  (row) => row.scope === 'organization' || row.scope === 'user',
))
const privateGateways = computed(() => readyGateways.value.filter(
  (row) => row.scope === 'organization' || row.scope === 'user',
))
const privateGatewayCapabilitiesSyncing = computed(() => privateGatewayRows.value.some(
  (row) => row.readiness_reason === 'capabilities_syncing',
))
const privateGatewayConfiguredButNotReady = computed(() => (
  privateGatewayRows.value.length > 0
  && privateGateways.value.length === 0
  && !privateGatewayCapabilitiesSyncing.value
))
const privateGatewayStatusMessage = computed(() => {
  if (!gatewayOptionsResolved.value) return ''
  if (privateGateways.value.length > 0) return ''
  if (gatewayOptionsLoadFailed.value) return t('insight.copilot.gatewayOptionsLoadFailed')
  if (privateGatewayCapabilitiesSyncing.value) {
    return t('insight.copilot.gatewayPrivateCapabilitiesSyncing')
  }
  if (privateGatewayConfiguredButNotReady.value) {
    return t('insight.copilot.gatewayPrivateNotReady')
  }
  if (privateGatewayRows.value.length === 0) {
    return t('insight.copilot.gatewayPrivateNotConfigured')
  }
  return ''
})
const platformGateway = computed(() => {
  // Preview only — session create resolves the healthy/low-load pool pick on the server.
  const rows = readyGateways.value.filter((row) => row.scope === 'platform')
  return rows[0] ?? null
})
const autoGateway = computed(() => platformGateway.value)
const publicGatewayCapabilitiesSyncing = computed(() => gatewayOptions.value.some(
  (row) => row.scope === 'platform' && row.readiness_reason === 'capabilities_syncing',
))
const publicGatewayStatusMessage = computed(() => {
  if (gatewayMode.value !== 'auto' || !gatewayOptionsResolved.value) return ''
  if (autoGateway.value) return ''
  if (gatewayOptionsLoadFailed.value) return t('insight.copilot.gatewayOptionsLoadFailed')
  if (publicGatewayCapabilitiesSyncing.value) {
    return t('insight.copilot.gatewayPublicCapabilitiesSyncing')
  }
  if (gatewayOptions.value.some((row) => row.scope === 'platform')) {
    return t('insight.copilot.gatewayPublicOffline')
  }
  return t('insight.copilot.gatewayPublicUnavailable')
})
const snapshotGatewayLinkId = computed(() => {
  if (managedChat.value) return managedSelection.value?.gateway_link_id ?? null
  if (gatewayMode.value === 'auto') {
    return autoGateway.value?.gateway_link_id ?? null
  }
  return gatewayLinkId.value
})

const {
  loading,
  snapshotLoading,
  sourcePickerLoading,
  sourcePickerError,
  snapshotPickerError,
  sourcePickerCount,
  snapshotPickerCount,
  loadedSourceCount,
  loadedSnapshotCount,
  sourcePickerHasMore,
  snapshotPickerHasMore,
  selectedBackupConfigId,
  snapshotPickerValue,
  backupSourceOptions,
  snapshotsForSelectedBackupSource,
  SNAPSHOT_PICKER_LATEST,
  concreteSnapshotSelection,
  effectiveSnapshotId,
  snapshotDirectories,
  backupScopeEntries,
  openBackupScopePickerId,
  backupScopeTreeRevision,
  backupScopeBrowseLoading,
  loadSnapshots,
  loadMorePickerSources,
  loadMorePickerSnapshots,
  searchPickerSources,
  searchPickerSnapshots,
  loadBackupScopePickerNode,
  setBackupScopePickerOpen,
  addBackupScopeEntry,
  removeBackupScopeEntry,
  updateBackupScopeEntryInput,
  validateBackupScopeEntry,
  validateBackupScopeEntryOnBlur,
  validateAllBackupScopeEntries,
  pickBackupScopeForEntry,
} = useKnowledgeSourceForm(editingId, sourceType, {
  snapshotGatewayLinkId,
  snapshotGatewaySelectionToken: managedSelectionToken,
  snapshotGatewayUnavailableMessage: () => managedChat.value
    ? t('insight.copilot.managedChatUnavailable') : undefined,
  onSnapshotGatewayError: handleManagedGatewayError,
  snapshotSelectionMode: 'concrete',
  paginatedSnapshotPicker: true,
})

const sourceScopes = computed(() => backupScopeEntries.value
  .filter((row) => row.path.trim() && row.directoryId)
  .map((row) => ({
    source_path: row.path.trim(),
    backup_snapshot_directory_id: row.directoryId as number,
    path_type: row.pathType,
  })))
const previewScopes = computed(() => backupScopeEntries.value
  .filter((row) => row.path.trim() && row.directoryId)
  .map((row) => ({
    key: row.id,
    revision: row.revision,
    directoryId: row.directoryId as number,
    path: row.path.trim(),
    pathType: row.pathType,
    knownFileCount: row.knownFileCount,
    knownSizeBytes: row.knownSizeBytes,
  })))
const {
  admission: selectionAdmission,
  admissionError: selectionAdmissionError,
  admissionLoading: selectionAdmissionLoading,
  calculationStatus: selectionCalculationStatus,
  ready: selectionPreviewReady,
  stateForScope: selectionStateForScope,
  totals: selectionTotals,
} = useCopilotSelectionPreview({
  contextKey: computed(() => JSON.stringify([
    getEffectiveOrgKey(), currentUser.value?.id, currentUser.value?.access_profile?.org_key,
  ])),
  snapshotId: effectiveSnapshotId,
  gatewayLinkId: snapshotGatewayLinkId,
  gatewayMode,
  gatewaySelectionToken: managedSelectionToken,
  onGatewayError: handleManagedGatewayError,
  scopes: previewScopes,
  translate: t,
})
const agentModelReady = computed(() => Boolean(readiness.value?.default_agent_model_ref))
const visualModelReady = computed(() => Boolean(readiness.value?.default_multimodal_model_ref))
const selectedGateway = computed(() => gatewayMode.value === 'auto'
  ? autoGateway.value
  : privateGateways.value.find((row) => row.gateway_link_id === gatewayLinkId.value) ?? null)
const processingReady = computed(() => managedChat.value
  ? Boolean(managedSelection.value) : Boolean(selectedGateway.value))
const selectedBackupSource = computed(() => backupSourceOptions.value.find(
  (row) => row.backupConfigId === selectedBackupConfigId.value,
) ?? null)
const resourcePermissions = useResourceCapabilities(computed(() => (
  selectedBackupConfigId.value
    ? [{ resource_type: 'backup_config' as const, resource_id: selectedBackupConfigId.value }]
    : []
)))
watch(selectedBackupConfigId, () => {
  snapshotSearchText.value = ''
})
const selectedSnapshot = computed(() => snapshotsForSelectedBackupSource.value.find(
  (row) => row.id === effectiveSnapshotId.value,
) ?? null)
const selectedScopeSummary = computed(() => sourceScopes.value.length > 0
  ? selectionTotals.value
    ? `${pathCountLabel(sourceScopes.value.length)} · ${fileCountLabel(selectionTotals.value.fileCount)} · ${formatBytes(selectionTotals.value.sizeBytes)}`
    : pathCountLabel(sourceScopes.value.length)
  : '—')
const canCreate = computed(() => Boolean(
  has('insights.chats.use')
  && effectiveSnapshotId.value
  && sourceScopes.value.length > 0
  && processingReady.value
  && agentModelReady.value
  && selectionPreviewReady.value
  && resourcePermissions.permitted('backup_config', selectedBackupConfigId.value, 'use_insights')
  && !submitting.value,
))
const submitBlocker = computed<SubmitBlocker | null>(() => {
  if (!agentModelReady.value) {
    return {
      code: 'agent_model',
      message: t('insight.copilot.noDefaultAgentModel'),
    }
  }
  if (!selectedBackupSource.value) {
    return {
      code: 'backup_source',
      message: t('insight.copilot.selectBackupSourceToContinue'),
    }
  }
  if (!effectiveSnapshotId.value) {
    return {
      code: 'snapshot',
      message: t('insight.copilot.selectSnapshotToContinue'),
    }
  }
  if (sourceScopes.value.length === 0) {
    return {
      code: 'source_scope',
      message: t('insight.copilot.selectScopeToContinue'),
    }
  }
  if (!processingReady.value) {
    if (managedChat.value) {
      return { code: 'public_gateway', message: t('insight.copilot.managedChatUnavailable') }
    }
    if (gatewayMode.value === 'manual') {
      if (gatewayOptionsLoadFailed.value) {
        return {
          code: 'private_gateway',
          message: t('insight.copilot.gatewayOptionsLoadFailed'),
        }
      }
      if (privateGatewayCapabilitiesSyncing.value) {
        return {
          code: 'private_gateway',
          message: t('insight.copilot.gatewayPrivateCapabilitiesSyncing'),
        }
      }
      return {
        code: 'private_gateway',
        message: privateGatewayStatusMessage.value || t('insight.copilot.gatewayPrivateRequired'),
      }
    }
    if (gatewayOptionsResolved.value) {
      return {
        code: 'public_gateway',
        message: publicGatewayStatusMessage.value || t('insight.copilot.gatewayPublicUnavailable'),
      }
    }
  }
  if (selectionCalculationStatus.value === 'calculating') {
    return {
      code: 'selection_preview',
      message: t('insight.copilot.calculatingSelection'),
    }
  }
  if (selectionCalculationStatus.value === 'waiting') {
    return {
      code: 'selection_preview',
      message: t('insight.copilot.waitingForReader'),
    }
  }
  if (selectionCalculationStatus.value === 'error') {
    const failed = backupScopeEntries.value
      .map((row) => selectionStateForScope(row.id))
      .find((row) => row.status === 'error')
    return {
      code: 'selection_preview',
      message: failed?.error || t('insight.copilot.selectionUnavailable'),
    }
  }
  if (selectionAdmissionLoading.value) {
    return {
      code: 'selection_preview',
      message: t('insight.copilot.verifyingCapacity'),
    }
  }
  if (selectionAdmissionError.value) {
    return {
      code: 'selection_preview',
      message: selectionAdmissionError.value,
    }
  }
  const reasons = selectionAdmission.value?.admission.reasons || []
  if (reasons.includes('selection_file_limit')) {
    return {
      code: 'selection_preview',
      message: t('insight.copilot.selectionFileLimitExceeded'),
    }
  }
  if (reasons.includes('selection_size_limit')) {
    return {
      code: 'selection_preview',
      message: t('insight.copilot.selectionSizeLimitExceeded'),
    }
  }
  if (reasons.includes('capacity_exceeded')) {
    return {
      code: 'selection_preview',
      message: capacityGuidance.value?.message ?? t('insight.copilot.capacityExceeded'),
    }
  }
  if (reasons.includes('capacity_unavailable')) {
    return {
      code: 'selection_preview',
      message: selectionAdmission.value?.capacity.unavailable_reason === 'workspace_attribution'
        ? t('accountUsage.reasons.workspace_attribution')
        : t('insight.copilot.capacityUnavailable'),
    }
  }
  return null
})
const capacityGuidance = computed(() => currentUser.value?.access_profile?.organization_mode === 'personal'
  && selectionAdmission.value?.admission.reasons.includes('capacity_exceeded')
  ? resolveQuotaGuidance({ status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
    meta: { scope: selectionAdmission.value.capacity.scope, quota_type: 'max_public_gateway_capacity_bytes' } }, 'copilot-create', t)
  : null)
const footerSubmitBlockReason = computed(() => (
  submitBlocker.value?.code === 'backup_source'
    || submitBlocker.value?.code === 'public_gateway'
    || (
      submitBlocker.value?.code === 'private_gateway'
      && gatewayMode.value === 'manual'
      && privateGatewayStatusMessage.value
      && !gatewayRefreshing.value
    )
    ? ''
    : submitBlocker.value?.message ?? ''
))

function pathCountLabel(count: number): string {
  return t(
    count === 1 ? 'insight.copilot.pathCountOne' : 'insight.copilot.pathCountMany',
    { count: n(count) },
  )
}

function fileCountLabel(count: number): string {
  return t(
    count === 1 ? 'insight.copilot.fileCountOne' : 'insight.copilot.fileCountMany',
    { count: n(count) },
  )
}

function isBackupScopePickerOpen(entryId: string) {
  return openBackupScopePickerId.value === entryId
}

function handleBackupScopeNodeClick(entryId: string, data: BackupScopePickerNode) {
  pickBackupScopeForEntry(entryId, data)
}

function scopeDataSummary(entryId: string): string {
  const state = selectionStateForScope(entryId)
  if (state.status === 'covered') return t('insight.copilot.includedBy', { name: state.coveredBy })
  if (state.status === 'calculating') return t('insight.copilot.calculating')
  if (state.status === 'waiting') return t('insight.copilot.waitingReader')
  if (state.status === 'error') return t('insight.copilot.unavailable')
  if (state.summary) {
    return `${fileCountLabel(state.summary.file_count)} · ${formatBytes(state.summary.size_bytes)}`
  }
  return '—'
}

function quotaCount(value: number | undefined): string {
  if (value == null) return t('insight.copilot.unavailable')
  return value < 0 ? t('insight.copilot.unlimited') : n(value)
}

function quotaBytes(value: number | undefined): string {
  if (value == null) return t('insight.copilot.unavailable')
  return value < 0 ? t('insight.copilot.unlimited') : formatBytes(value)
}

function availableCapacityBytes(
  value: number | null | undefined,
  capacity: LensAdmissionPreview['capacity'] | undefined,
): string {
  if (capacity?.available !== true) return t('insight.copilot.unavailable')
  if (capacity.unlimited) return t('insight.copilot.unlimited')
  return value == null ? t('insight.copilot.unavailable') : formatBytes(value)
}

function usedCapacityBytes(
  capacity: LensAdmissionPreview['capacity'] | undefined,
): string {
  if (!capacity || capacity.usage_incomplete) {
    return t('insight.copilot.unavailable')
  }
  return capacity.used_bytes == null ? t('insight.copilot.unavailable') : formatBytes(capacity.used_bytes)
}

function syncBackupScopePickerWidth() {
  const stack = backupScopeStackRef.value
  const input = stack?.querySelector<HTMLElement>('.new-chat-scope-input')
  if (!stack || !input) return
  // Align with the Path field, but extend through Selected Data and Actions.
  const width = stack.getBoundingClientRect().right - input.getBoundingClientRect().left - 14
  if (width > 0) backupScopePickerWidth.value = Math.round(width)
}

function handleManagedGatewayError(error: unknown, token: string | undefined): boolean {
  if (!managedChat.value || !isManagedChatGatewayReselectionError(error)
    || !token || token !== managedSelectionToken.value) return false
  if (selectionTimer) clearTimeout(selectionTimer)
  managedSelection.value = null
  selectionExpiresAt = 0
  managedGatewayError.value = t('insight.copilot.managedChatUnavailable')
  return true
}

async function refreshGatewayOptions(showFeedback = true) {
  const sequence = ++gatewayGeneration
  gatewayController?.abort()
  gatewayController = new AbortController()
  const signal = gatewayController.signal
  const organization = getEffectiveOrgKey()
  const actor = currentUser.value?.id
  const isCurrent = () => !signal.aborted && sequence === gatewayGeneration
    && organization === getEffectiveOrgKey() && actor === currentUser.value?.id
  if (selectionTimer) clearTimeout(selectionTimer)
  if (managedChat.value) managedSelection.value = null
  managedGatewayError.value = ''
  gatewayRefreshing.value = true
  gatewayOptionsLoadFailed.value = false
  try {
    if (managedChat.value) {
      gatewayMode.value = 'auto'
      gatewayLinkId.value = null
      const selection = await selectManagedChatGateway(selectedAnalysisType.value, signal)
      if (!isCurrent()) return
      managedSelection.value = selection
      const refreshAfter = Math.max(1, selection.expires_in - 60) * 1000
      selectionExpiresAt = Date.now() + refreshAfter
      selectionTimer = setTimeout(() => {
        void refreshGatewayOptions(false).catch(() => undefined)
      }, refreshAfter)
      return
    }
    const options = await listCopilotGatewayOptions()
    if (!isCurrent()) return
    gatewayOptions.value = options
    if (
      gatewayLinkId.value !== null
      && !privateGateways.value.some((row) => row.gateway_link_id === gatewayLinkId.value)
    ) {
      gatewayLinkId.value = null
    }
    if (showFeedback) {
      ElMessage.success({ message: t('insight.copilot.gatewayPrivateRefreshSuccess'), grouping: true })
    }
  } catch (error) {
    if (!isCurrent()) return
    gatewayOptionsLoadFailed.value = true
    if (managedChat.value) {
      managedGatewayError.value = t('insight.copilot.managedChatUnavailable')
      return
    }
    if (!showFeedback) throw error
    ElMessage.error({ message: apiErrorMessage(error, t('insight.copilot.gatewayPrivateRefreshFailed')), grouping: true })
  } finally {
    if (isCurrent()) {
      gatewayOptionsResolved.value = true
      gatewayRefreshing.value = false
    }
  }
}

function openGatewayDeploy() {
  const { href } = router.resolve({ path: '/node/nodes/deploy', query: { role: 'gateway' } })
  window.open(href, '_blank', 'noopener,noreferrer')
}

async function ensurePrivateGatewayVisible() {
  await nextTick()
  privateGatewayCardRef.value?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
}

async function load() {
  const generation = ++optionsLoadGeneration
  const orgKey = getEffectiveOrgKey()
  const actor = currentUser.value?.id
  const isCurrent = () => generation === optionsLoadGeneration
    && orgKey === getEffectiveOrgKey() && actor === currentUser.value?.id
  try {
    await Promise.all([
      loadSnapshots(),
      refreshGatewayOptions(false),
      fetchCopilotReadiness().then((row) => {
        if (isCurrent()) readiness.value = row
      }),
    ])
  } catch (error) {
    if (!isCurrent()) return
    ElMessage.error({ message: apiErrorMessage(error, t('insight.copilot.loadChatOptionsFailed')), grouping: true })
  }
}

async function createChat() {
  if (managedChat.value && Date.now() >= selectionExpiresAt) {
    await refreshGatewayOptions(false)
    return
  }
  if (!canCreate.value || !selectedBackupConfigId.value) return
  const orgKey = getEffectiveOrgKey()
  const actor = currentUser.value?.id
  const generation = optionsLoadGeneration
  const isCurrent = () => generation === optionsLoadGeneration
    && orgKey === getEffectiveOrgKey() && actor === currentUser.value?.id
  const scopesValid = await validateAllBackupScopeEntries(true)
  if (!isCurrent() || !has('insights.chats.use') || !scopesValid
    || sourceScopes.value.length === 0 || !selectionPreviewReady.value) return
  const snapshotId = effectiveSnapshotId.value
  if (!snapshotId) return

  submitting.value = true
  const requestPayload = {
    backup_config_id: selectedBackupConfigId.value,
    backup_source_snapshot_id: snapshotId,
    ...(autoUpdateEnabled.value ? { auto_update_enabled: true } : {}),
    source_scopes: sourceScopes.value,
    gateway_mode: gatewayMode.value,
    gateway_link_id: gatewayMode.value === 'manual' ? gatewayLinkId.value : null,
    ...(managedChat.value ? { gateway_selection_token: managedSelectionToken.value } : {}),
    analysis_type: selectedAnalysisType.value,
  }
  // A refreshed automatic routing context is infrastructure, not a new user
  // operation. Preserve the request key after an uncertain create response.
  const requestFingerprint = JSON.stringify({ ...requestPayload, gateway_selection_token: undefined })
  if (!createIdempotencyKey || createRequestFingerprint !== requestFingerprint) {
    createIdempotencyKey = newCreateIdempotencyKey()
    createRequestFingerprint = requestFingerprint
  }
  try {
    const session = await createCopilotSession({
      idempotency_key: createIdempotencyKey,
      ...requestPayload,
    })
    if (!isCurrent()) return
    await router.replace({ path: '/insight/copilot', query: { session: String(session.id) } })
  } catch (error) {
    if (!isCurrent()) return
    if (handleManagedGatewayError(error, requestPayload.gateway_selection_token)) return
    const status = Number((error as { status?: number })?.status || 0)
    if (status >= 400 && status < 500 && status !== 408 && status !== 429) {
      createIdempotencyKey = null
      createRequestFingerprint = ''
    }
    presentError(error, { kind: 'mutation', operation: 'copilot-create' }, t, t('insight.copilot.startChatFailed'))
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  void load()
  syncBackupScopePickerWidth()
  if (backupScopeStackRef.value) {
    backupScopeResizeObserver = new ResizeObserver(syncBackupScopePickerWidth)
    backupScopeResizeObserver.observe(backupScopeStackRef.value)
  }
})

watch(gatewayMode, (mode) => {
  if (mode === 'manual') void ensurePrivateGatewayVisible()
})
watch([managedChat, selectedAnalysisType], () => {
  if (managedChat.value) void refreshGatewayOptions(false).catch(() => undefined)
})
watch(() => JSON.stringify([currentUser.value?.id, currentUser.value?.access_profile]), () => {
  autoUpdateEnabled.value = false
  managedSelection.value = null
  gatewayOptions.value = []
  gatewayMode.value = 'auto'
  gatewayLinkId.value = null
  readiness.value = null
  void load()
})

onBeforeUnmount(() => {
  optionsLoadGeneration += 1
  backupScopeResizeObserver?.disconnect()
  gatewayController?.abort()
  if (selectionTimer) clearTimeout(selectionTimer)
})
</script>

<template>
  <div class="fullscreen-form-fullscreen resource-add-fullscreen">
    <div class="fullscreen-form-page new-copilot-chat-page">
      <div class="fullscreen-form-header">
        <button
          type="button"
          class="fullscreen-form-header__back"
          :aria-label="t('insight.copilot.newChatBack')"
          @click="router.push('/insight/copilot')"
        >
          <ArrowLeft
            class="fullscreen-form-header__back-icon"
            :size="18"
          />
        </button>
        <div class="fullscreen-form-header__content">
          <h1 class="fullscreen-form-header__title">
            {{ t('insight.copilot.newChat') }}
          </h1>
          <p class="fullscreen-form-header__desc">
            {{ t('insight.copilot.newChatDescription') }}
          </p>
        </div>
      </div>

      <div
        v-loading="loading"
        class="fullscreen-form-layout"
      >
        <main class="fullscreen-form-main">
          <div class="fullscreen-form-step-stack">
            <el-alert
              v-if="managedChat && managedGatewayError"
              :title="managedGatewayError"
              type="warning"
              :closable="false"
              show-icon
            >
              <el-button
                link
                :loading="gatewayRefreshing"
                @click="refreshGatewayOptions(false)"
              >
                {{ t('common.retry') }}
              </el-button>
            </el-alert>
            <div class="fullscreen-form-card">
              <section class="fullscreen-form-section">
                <div class="new-chat-section-head">
                  <div class="new-chat-section-head__copy">
                    <h2 class="fullscreen-form-section__title">
                      <span class="fullscreen-form-section__indicator" />{{ t('insight.copilot.detailsDataSource') }}
                    </h2>
                  </div>
                </div>
                <div class="new-chat-grid">
                  <div class="fullscreen-form-field">
                    <label
                      for="copilot-backup-source"
                      class="fullscreen-form-field__label"
                    >{{ t('insight.copilot.bindingBackupSource') }} <span class="fullscreen-form-field__required">*</span></label>
                    <ElSelect
                      id="copilot-backup-source"
                      v-model="selectedBackupConfigId"
                      :loading="sourcePickerLoading"
                      :placeholder="t('insight.copilot.backupSourcePlaceholder')"
                    >
                      <template #header>
                        <ElInput
                          v-model="sourceSearchText"
                          clearable
                          class="new-chat-picker-search"
                          :placeholder="t('insight.copilot.searchBackupSource')"
                          :aria-label="t('insight.copilot.searchBackupSource')"
                          @input="searchPickerSources"
                        >
                          <template #prefix>
                            <Search
                              :size="16"
                              class="hfl-list-search__icon"
                              aria-hidden="true"
                            />
                          </template>
                        </ElInput>
                      </template>
                      <template #label="{ label }">
                        <span
                          v-if="selectedBackupSource"
                          class="new-chat-source-choice"
                        >
                          <component
                            :is="selectedBackupSource.sourceType === 'nas' ? Share2 : Monitor"
                            :size="16"
                            aria-hidden="true"
                          />
                          <span class="new-chat-source-choice__name">{{ selectedBackupSource.label }}</span>
                          <span class="new-chat-source-choice__address">{{ selectedBackupSource.sourceAddress || '—' }}</span>
                        </span>
                        <span v-else>{{ label }}</span>
                      </template>
                      <ElOption
                        v-for="row in backupSourceOptions"
                        :key="row.backupConfigId"
                        :label="[row.label, row.sourceAddress].filter(Boolean).join(' · ')"
                        :value="row.backupConfigId"
                      >
                        <span class="new-chat-source-choice">
                          <component
                            :is="row.sourceType === 'nas' ? Share2 : Monitor"
                            :size="16"
                            aria-hidden="true"
                          />
                          <span class="new-chat-source-choice__name">{{ row.label }}</span>
                          <span class="new-chat-source-choice__address">{{ row.sourceAddress || '—' }}</span>
                        </span>
                      </ElOption>
                      <template #footer>
                        <div class="new-chat-picker-footer">
                          <span>{{ loadedSourceCount }} / {{ sourcePickerCount }}</span>
                          <button
                            v-if="sourcePickerHasMore || sourcePickerError"
                            type="button"
                            :disabled="sourcePickerLoading"
                            @click.stop="loadMorePickerSources"
                          >
                            {{ t(sourcePickerError ? 'common.retry' : 'insight.copilot.loadMore') }}
                          </button>
                        </div>
                      </template>
                    </ElSelect>
                    <p class="fullscreen-form-field__hint">
                      {{ t('insight.copilot.backupSourceHint') }}
                    </p>
                  </div>
                  <div class="fullscreen-form-field">
                    <label
                      for="copilot-snapshot"
                      class="fullscreen-form-field__label"
                    >{{ t('insight.copilot.bindingSnapshot') }} <span class="fullscreen-form-field__required">*</span></label>
                    <ElSelect
                      id="copilot-snapshot"
                      v-model="snapshotPickerValue"
                      :loading="snapshotLoading"
                      :disabled="!selectedBackupConfigId"
                      :placeholder="t('insight.copilot.snapshotPlaceholder')"
                    >
                      <template #label="{ label }">
                        <span class="hfl-snapshot-choice">
                          <span class="hfl-snapshot-choice__label">{{ label }}</span>
                          <ElTag
                            v-if="selectedSnapshot && ['available', 'partial'].includes(selectedSnapshot.status)"
                            :type="lifecycleStatusTagAttrs(selectedSnapshot.status).type"
                            class="hfl-snapshot-choice__status"
                            :class="selectedSnapshot.status === 'partial' ? 'hfl-snapshot-choice__partial' : 'hfl-snapshot-choice__available'"
                            size="small"
                            effect="plain"
                          >
                            {{ t(selectedSnapshot.status === 'partial' ? 'insight.copilot.snapshotPartial' : 'insight.copilot.snapshotAvailable') }}
                          </ElTag>
                        </span>
                      </template>
                      <template #header>
                        <ElInput
                          v-model="snapshotSearchText"
                          clearable
                          class="new-chat-picker-search"
                          inputmode="text"
                          :placeholder="t('insight.copilot.searchSnapshotId')"
                          :aria-label="t('insight.copilot.searchSnapshotId')"
                          @input="searchPickerSnapshots"
                        >
                          <template #prefix>
                            <Search
                              :size="16"
                              class="hfl-list-search__icon"
                              aria-hidden="true"
                            />
                          </template>
                        </ElInput>
                      </template>
                      <ElOption
                        v-if="!concreteSnapshotSelection"
                        :label="t('insight.copilot.latestSnapshot')"
                        :value="SNAPSHOT_PICKER_LATEST"
                      />
                      <ElOption
                        v-for="row in snapshotsForSelectedBackupSource"
                        :key="row.id"
                        :label="snapshotOptionLabel(row)"
                        :value="row.id"
                      >
                        <span class="hfl-snapshot-choice">
                          <span class="hfl-snapshot-choice__label">{{ snapshotOptionLabel(row) }}</span>
                          <ElTag
                            v-if="['available', 'partial'].includes(row.status)"
                            :type="lifecycleStatusTagAttrs(row.status).type"
                            class="hfl-snapshot-choice__status"
                            :class="row.status === 'partial' ? 'hfl-snapshot-choice__partial' : 'hfl-snapshot-choice__available'"
                            size="small"
                            effect="plain"
                          >
                            {{ t(row.status === 'partial' ? 'insight.copilot.snapshotPartial' : 'insight.copilot.snapshotAvailable') }}
                          </ElTag>
                        </span>
                      </ElOption>
                      <template #footer>
                        <div class="new-chat-picker-footer">
                          <span>{{ loadedSnapshotCount }} / {{ snapshotPickerCount }}</span>
                          <button
                            v-if="snapshotPickerHasMore || snapshotPickerError"
                            type="button"
                            :disabled="snapshotLoading"
                            @click.stop="loadMorePickerSnapshots"
                          >
                            {{ t(snapshotPickerError ? 'common.retry' : 'insight.copilot.loadMore') }}
                          </button>
                        </div>
                      </template>
                    </ElSelect>
                    <p class="fullscreen-form-field__hint">
                      {{ t('insight.copilot.snapshotHint') }}
                    </p>
                    <p
                      v-if="selectedSnapshot?.status === 'partial' || (!selectedSnapshot && snapshotsForSelectedBackupSource.length && snapshotsForSelectedBackupSource.every((row) => row.status === 'partial'))"
                      class="fullscreen-form-field__hint"
                    >
                      {{ t('insight.copilot.snapshotPartialHint') }}
                    </p>
                  </div>
                </div>
                <div class="new-chat-source-divider" />
                <div class="new-chat-source-subsection">
                  <div class="new-chat-source-subsection__head">
                    <h3 class="fullscreen-form-field__label">
                      {{ t('insight.copilot.detailsFilesFolders') }} <span class="fullscreen-form-field__required">*</span>
                    </h3>
                  </div>
                  <div
                    ref="backupScopeStackRef"
                    class="new-chat-scope-stack"
                  >
                    <div
                      class="new-chat-scope-stack__header"
                      aria-hidden="true"
                    >
                      <span>{{ t('insight.copilot.path') }}</span><span>{{ t('insight.copilot.selectedData') }}</span><span>{{ t('insight.copilot.actions') }}</span>
                    </div>
                    <div
                      v-for="scopeEntry in backupScopeEntries"
                      :key="scopeEntry.id"
                      class="new-chat-scope-row"
                    >
                      <HflPopover
                        :visible="isBackupScopePickerOpen(scopeEntry.id)"
                        trigger="click"
                        placement="bottom-start"
                        :fallback-placements="['top-start', 'bottom-end', 'top-end']"
                        :width="backupScopePickerWidth"
                        popper-class="new-chat-scope-popover"
                        @update:visible="(open: boolean) => setBackupScopePickerOpen(scopeEntry.id, open)"
                      >
                        <template #reference>
                          <ElInput
                            class="new-chat-scope-input"
                            :model-value="scopeEntry.path"
                            clearable
                            :placeholder="t('insight.copilot.selectFileFolder')"
                            :disabled="!effectiveSnapshotId || snapshotDirectories.length === 0"
                            @update:model-value="updateBackupScopeEntryInput(scopeEntry.id, $event)"
                            @blur="validateBackupScopeEntryOnBlur(scopeEntry.id)"
                            @keydown.enter.prevent="validateBackupScopeEntry(scopeEntry.id)"
                          >
                            <template #append>
                              <ElButton
                                class="new-chat-scope-input__browse"
                                :aria-label="t('insight.copilot.browseBackupContent')"
                                :disabled="!effectiveSnapshotId || snapshotDirectories.length === 0"
                                @click.stop="setBackupScopePickerOpen(scopeEntry.id, !isBackupScopePickerOpen(scopeEntry.id))"
                              >
                                <FolderOpen :size="16" />
                              </ElButton>
                            </template>
                          </ElInput>
                        </template>
                        <div class="new-chat-scope-tree hfl-dir-tree-shell">
                          <el-tree
                            :key="`copilot-scope-${scopeEntry.id}-${effectiveSnapshotId}-${backupScopeTreeRevision}`"
                            v-loading="backupScopeBrowseLoading"
                            class="hfl-dir-tree hfl-dir-tree--tall"
                            node-key="id"
                            lazy
                            highlight-current
                            :expand-on-click-node="false"
                            :load="loadBackupScopePickerNode"
                            :props="{ label: 'label', children: 'children', isLeaf: 'isLeaf' }"
                            @node-click="(data: BackupScopePickerNode) => handleBackupScopeNodeClick(scopeEntry.id, data)"
                          >
                            <template #default="{ data }">
                              <div class="hfl-dir-tree-node">
                                <FolderOpen
                                  v-if="data.type === 'dir'"
                                  :size="15"
                                  class="hfl-dir-tree-node__icon hfl-dir-tree-node__icon--dir"
                                />
                                <File
                                  v-else
                                  :size="15"
                                  class="hfl-dir-tree-node__icon hfl-dir-tree-node__icon--file"
                                />
                                <div class="hfl-dir-tree-node__text">
                                  <span
                                    class="hfl-dir-tree-node__label"
                                    :title="data.label"
                                  >{{ data.label }}</span><span
                                    v-if="data.path"
                                    class="hfl-dir-tree-node__path"
                                    :title="data.path"
                                  >{{ data.path }}</span>
                                </div>
                                <span
                                  v-if="data.type === 'file' && data.sizeBytes != null"
                                  class="new-chat-scope-tree__size"
                                >{{ formatBytes(data.sizeBytes) }}</span>
                              </div>
                            </template>
                          </el-tree>
                        </div>
                      </HflPopover>
                      <span
                        class="new-chat-scope-row__summary"
                        :class="{
                          'is-waiting': ['calculating', 'waiting'].includes(selectionStateForScope(scopeEntry.id).status),
                          'is-error': selectionStateForScope(scopeEntry.id).status === 'error',
                        }"
                      ><LoaderCircle
                        v-if="['calculating', 'waiting'].includes(selectionStateForScope(scopeEntry.id).status)"
                        class="new-chat-loading-icon"
                        :class="{ 'is-waiting': selectionStateForScope(scopeEntry.id).status === 'waiting' }"
                        :size="13"
                        aria-hidden="true"
                      />{{ scopeDataSummary(scopeEntry.id) }}</span>
                      <ElButton
                        type="danger"
                        text
                        circle
                        size="small"
                        class="new-chat-scope-row__remove"
                        :disabled="backupScopeEntries.length <= 1"
                        :aria-label="t('insight.copilot.removeScope')"
                        @click="removeBackupScopeEntry(scopeEntry.id)"
                      >
                        <Trash2 :size="14" />
                      </ElButton>
                    </div>
                    <div class="new-chat-scope-stack__add">
                      <button
                        type="button"
                        :disabled="!effectiveSnapshotId || snapshotDirectories.length === 0"
                        @click="addBackupScopeEntry"
                      >
                        <CirclePlus :size="16" /> {{ t('insight.copilot.addFileFolder') }}
                      </button>
                    </div>
                  </div>
                  <p
                    v-if="effectiveSnapshotId && snapshotDirectories.length === 0"
                    class="fullscreen-form-field__hint new-chat-scope-hint new-chat-hint--warn"
                  >
                    {{ t('insight.copilot.noSnapshotEntries') }}
                  </p>
                  <p
                    v-else
                    class="fullscreen-form-field__hint new-chat-scope-hint"
                  >
                    {{ t('insight.copilot.selectScopesHint') }}
                  </p>
                  <div
                    v-if="sourceScopes.length"
                    class="new-chat-selection-summary"
                    aria-live="polite"
                  >
                    <div class="new-chat-selection-summary__head">
                      <strong>{{ t('insight.copilot.selectionSummary') }}</strong>
                      <span>{{ pathCountLabel(sourceScopes.length) }}</span>
                    </div>
                    <dl>
                      <div>
                        <dt>{{ t('insight.copilot.files') }}</dt>
                        <dd>
                          {{ selectionTotals ? n(selectionTotals.fileCount) : (selectionCalculationStatus === 'error' ? t('insight.copilot.unavailable') : t('insight.copilot.calculating')) }}
                          <span
                            v-if="selectionAdmission && selectionAdmission.selection_limits.max_files >= 0"
                            class="new-chat-selection-summary__limit"
                          >/ {{ quotaCount(selectionAdmission.selection_limits.max_files) }}</span>
                        </dd>
                      </div>
                      <div>
                        <dt>{{ t('insight.copilot.selectedSize') }}</dt>
                        <dd>
                          {{ selectionTotals ? formatBytes(selectionTotals.sizeBytes) : (selectionCalculationStatus === 'error' ? t('insight.copilot.unavailable') : t('insight.copilot.calculating')) }}
                          <span
                            v-if="selectionAdmission && selectionAdmission.selection_limits.max_bytes >= 0"
                            class="new-chat-selection-summary__limit"
                          >/ {{ quotaBytes(selectionAdmission.selection_limits.max_bytes) }}</span>
                        </dd>
                      </div>
                      <template v-if="selectionAdmission?.capacity.applicable">
                        <div>
                          <dt>{{ t('insight.copilot.usedCapacity') }}</dt>
                          <dd>{{ usedCapacityBytes(selectionAdmission.capacity) }}</dd>
                        </div>
                        <div>
                          <dt>{{ t('insight.copilot.availableNow') }}</dt>
                          <dd>
                            {{ availableCapacityBytes(
                              selectionAdmission.capacity.remaining_bytes,
                              selectionAdmission.capacity,
                            ) }}
                          </dd>
                        </div>
                        <div class="new-chat-selection-summary__after">
                          <dt>{{ t('insight.copilot.availableAfterCreation') }}</dt>
                          <dd>
                            {{ availableCapacityBytes(
                              selectionAdmission.capacity.after_create_bytes,
                              selectionAdmission.capacity,
                            ) }}
                          </dd>
                        </div>
                      </template>
                    </dl>
                    <p
                      v-if="submitBlocker?.code === 'selection_preview'"
                      class="new-chat-selection-summary__status"
                      :class="{ 'is-error': selectionCalculationStatus === 'error' || Boolean(selectionAdmissionError) || Boolean(selectionAdmission?.admission.reasons.length), 'is-waiting': selectionCalculationStatus === 'waiting' }"
                      aria-live="polite"
                    >
                      <LoaderCircle
                        v-if="['calculating', 'waiting'].includes(selectionCalculationStatus) || selectionAdmissionLoading"
                        class="new-chat-loading-icon"
                        :class="{ 'is-waiting': selectionCalculationStatus === 'waiting' }"
                        :size="14"
                        aria-hidden="true"
                      />
                      {{ submitBlocker.message }}
                    </p>
                  </div>
                </div>
                <div class="fullscreen-form-field new-chat-auto-update">
                  <div class="new-chat-auto-update__control">
                    <label
                      for="copilot-auto-update"
                      class="fullscreen-form-field__label new-chat-auto-update__label"
                    >{{ t('insight.copilot.autoUpdateLabel') }}</label>
                    <ElSwitch
                      id="copilot-auto-update"
                      v-model="autoUpdateEnabled"
                      :aria-label="t('insight.copilot.autoUpdateLabel')"
                      :disabled="submitting || !selectedSnapshot"
                    />
                  </div>
                  <p class="fullscreen-form-field__hint">
                    {{ selectedSnapshot
                      ? t('insight.copilot.autoUpdateCreateHint')
                      : t('insight.copilot.autoUpdateSelectSnapshotHint') }}
                  </p>
                </div>
              </section>
            </div>

            <div class="fullscreen-form-card">
              <section class="fullscreen-form-section">
                <div class="new-chat-section-head">
                  <div class="new-chat-section-head__copy">
                    <h2 class="fullscreen-form-section__title">
                      <span class="fullscreen-form-section__indicator" />{{ t('insight.copilot.analysisTypeLabel') }}
                    </h2>
                  </div>
                </div>
                <fieldset class="new-chat-analysis-options">
                  <legend class="sr-only">
                    {{ t('insight.copilot.analysisTypeLabel') }}
                  </legend>
                  <label
                    class="new-chat-analysis-option"
                    :class="{ 'new-chat-analysis-option--selected': selectedAnalysisType === 'knowledge_qa' }"
                  >
                    <input
                      v-model="selectedAnalysisType"
                      type="radio"
                      value="knowledge_qa"
                    >
                    <span>
                      <strong>{{ t('insight.copilot.analysisTypeKnowledgeQa') }}</strong>
                      <small>{{ t('insight.copilot.analysisTypeKnowledgeQaHint') }}</small>
                    </span>
                  </label>
                  <label
                    class="new-chat-analysis-option"
                    :class="{ 'new-chat-analysis-option--selected': selectedAnalysisType === 'code_analysis' }"
                  >
                    <input
                      v-model="selectedAnalysisType"
                      type="radio"
                      value="code_analysis"
                    >
                    <span>
                      <strong>{{ t('insight.copilot.analysisTypeCodeAnalysis') }}</strong>
                      <small>{{ t('insight.copilot.analysisTypeCodeAnalysisHint') }}</small>
                    </span>
                  </label>
                </fieldset>
              </section>
            </div>

            <div
              v-if="!managedChat"
              class="fullscreen-form-card"
            >
              <section class="fullscreen-form-section">
                <div class="new-chat-section-head">
                  <div class="new-chat-section-head__copy">
                    <h2 class="fullscreen-form-section__title">
                      <span class="fullscreen-form-section__indicator" />{{ t('insight.copilot.dataPrivacy') }}
                    </h2>
                  </div>
                </div>
                <div class="new-chat-privacy-options">
                  <label
                    class="new-chat-choice"
                    :class="{ 'new-chat-choice--selected': gatewayMode === 'auto' }"
                  ><input
                    v-model="gatewayMode"
                    type="radio"
                    value="auto"
                  ><span><strong>{{ t('insight.copilot.gatewayPublicTitle') }}</strong><small>{{ t('insight.copilot.gatewayPublicDescription') }}</small></span></label>
                  <div
                    ref="privateGatewayCardRef"
                    class="new-chat-choice new-chat-choice--private"
                    :class="{ 'new-chat-choice--selected': gatewayMode === 'manual' }"
                  >
                    <label class="new-chat-choice__radio"><input
                      v-model="gatewayMode"
                      type="radio"
                      value="manual"
                    ><span><strong>{{ t('insight.copilot.gatewayPrivateTitle') }}</strong><small>{{ t('insight.copilot.gatewayPrivateDescription') }}</small></span></label>
                    <div class="new-chat-choice__control">
                      <div class="new-chat-gateway-select-row">
                        <ElSelect
                          v-model="gatewayLinkId"
                          class="new-chat-gateway-select"
                          filterable
                          :loading="gatewayRefreshing"
                          :disabled="privateGateways.length === 0"
                          :no-data-text="t('insight.copilot.gatewayPrivateNoOnline')"
                          placement="top-start"
                          :fallback-placements="['bottom-start', 'top-end', 'bottom-end']"
                          :placeholder="t('insight.copilot.gatewayPrivateSelectPlaceholder')"
                          popper-class="new-chat-gateway-select-popper"
                          @change="gatewayMode = 'manual'"
                          @visible-change="(visible: boolean) => visible && ensurePrivateGatewayVisible()"
                        >
                          <ElOption
                            v-for="row in privateGateways"
                            :key="row.gateway_link_id"
                            :label="row.name"
                            :value="row.gateway_link_id"
                          >
                            <div class="new-chat-gateway-option">
                              <span class="new-chat-gateway-option__name">{{ row.name }}</span>
                              <span class="new-chat-gateway-option__status"><span class="new-chat-gateway-option__dot" />{{ t('insight.copilot.online') }}</span>
                            </div>
                          </ElOption>
                        </ElSelect>
                        <ElButton
                          class="hfl-refresh-button new-chat-gateway-select-row__refresh"
                          :title="t('insight.copilot.gatewayPrivateRefreshAction')"
                          :aria-label="t('insight.copilot.gatewayPrivateRefreshAction')"
                          :disabled="gatewayRefreshing"
                          @click="refreshGatewayOptions()"
                        >
                          <RefreshCw
                            :size="16"
                            :class="{ 'is-spinning': gatewayRefreshing }"
                          />
                        </ElButton>
                        <ElButton
                          class="new-chat-gateway-select-row__deploy"
                          :title="t('insight.copilot.gatewayPrivateInstallAction')"
                          :aria-label="t('insight.copilot.gatewayPrivateInstallAction')"
                          @click="openGatewayDeploy"
                        >
                          <Plus :size="14" />
                        </ElButton>
                      </div>
                      <p
                        v-if="gatewayMode === 'manual' && !gatewayRefreshing && privateGatewayStatusMessage"
                        class="new-chat-hint new-chat-hint--warn"
                      >
                        {{ privateGatewayStatusMessage }}
                        <ElButton
                          v-if="gatewayOptionsLoadFailed"
                          link
                          type="primary"
                          size="small"
                          @click="refreshGatewayOptions()"
                        >
                          {{ t('insight.copilot.gatewayOptionsRetryAction') }}
                        </ElButton>
                      </p>
                    </div>
                  </div>
                  <div
                    v-if="publicGatewayStatusMessage"
                    class="new-chat-gateway-warning"
                    role="alert"
                  >
                    <TriangleAlert
                      :size="16"
                      aria-hidden="true"
                    />
                    <span>{{ publicGatewayStatusMessage }}</span>
                    <ElButton
                      v-if="gatewayOptionsLoadFailed"
                      link
                      type="primary"
                      size="small"
                      @click="refreshGatewayOptions()"
                    >
                      {{ t('insight.copilot.gatewayOptionsRetryAction') }}
                    </ElButton>
                  </div>
                </div>
              </section>
            </div>
          </div>
        </main>

        <aside class="fullscreen-form-sidebar add-form-preview-sidebar">
          <div class="add-form-preview-card">
            <div class="add-form-preview-header">
              <div class="add-form-preview-header__icon">
                <MessageSquare
                  class="add-form-preview-header__icon-lucide"
                  :size="25"
                />
              </div><div class="add-form-preview-header__info">
                <h2 class="add-form-preview-header__name">
                  {{ t('insight.copilot.newChat') }}
                </h2><p class="add-form-preview-header__type">
                  {{ t('insight.copilot.roleAi') }}
                </p>
              </div>
            </div>
            <div class="add-form-preview-body">
              <section class="add-form-preview-section">
                <h3 class="add-form-preview-section__title">
                  {{ t('insight.copilot.detailsDataSource') }}
                </h3>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.bindingBackupSource') }}</span><span
                    class="add-form-preview-row__value"
                    :class="{ 'add-form-preview-row__value--empty': !selectedBackupSource }"
                  >{{ selectedBackupSource?.label || '—' }}</span>
                </div>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.bindingSnapshot') }}</span><span
                    class="add-form-preview-row__value"
                    :class="{ 'add-form-preview-row__value--empty': !selectedSnapshot }"
                  >{{ selectedSnapshot ? snapshotOptionLabel(selectedSnapshot) : '—' }}</span>
                </div>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.detailsFilesFolders') }}</span><span
                    class="add-form-preview-row__value"
                    :class="{ 'add-form-preview-row__value--empty': !sourceScopes.length }"
                  >{{ selectedScopeSummary }}</span>
                </div>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.snapshotUpdatePolicy') }}</span><span
                    class="add-form-preview-row__value"
                    :class="{ 'add-form-preview-row__value--empty': !selectedSnapshot }"
                  >{{ !selectedSnapshot
                    ? '—'
                    : autoUpdateEnabled
                      ? t('insight.copilot.snapshotUpdateFollowLatest')
                      : t('insight.copilot.snapshotUpdateSelectedOnly') }}</span>
                </div>
              </section>
              <section class="add-form-preview-section">
                <h3 class="add-form-preview-section__title">
                  {{ t('insight.copilot.execution') }}
                </h3>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.analysisTypeLabel') }}</span><span class="add-form-preview-row__value">{{ selectedAnalysisType === 'code_analysis' ? t('insight.copilot.analysisTypeCodeAnalysis') : t('insight.copilot.analysisTypeKnowledgeQa') }}</span>
                </div>
              </section>
              <section
                v-if="!managedChat"
                class="add-form-preview-section"
              >
                <h3 class="add-form-preview-section__title">
                  {{ t('insight.copilot.dataPrivacy') }}
                </h3>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.gatewayTypeLabel') }}</span><span class="add-form-preview-row__value">{{ gatewayMode === 'auto' ? t('insight.copilot.gatewayTypePublic') : t('insight.copilot.gatewayTypePrivate') }}</span>
                </div>
                <div class="add-form-preview-row">
                  <span class="add-form-preview-row__label">{{ t('insight.copilot.gatewayNameLabel') }}</span><span
                    class="add-form-preview-row__value"
                    :class="{ 'add-form-preview-row__value--empty': !selectedGateway }"
                  >{{ selectedGateway?.name || t('insight.copilot.gatewayNotReady') }}</span>
                </div>
              </section>
              <p
                v-if="!visualModelReady"
                class="new-chat-visual-warning"
              >
                {{ t('insight.copilot.visualUnderstandingUnavailable') }}
              </p>
            </div>
          </div>
        </aside>
      </div>

      <footer class="fullscreen-form-footer">
        <p
          v-if="footerSubmitBlockReason"
          class="form-submit-hint"
        >
          {{ footerSubmitBlockReason }}
          <RouterLink
            v-for="action in capacityGuidance?.actions"
            :key="action.location"
            :to="action.location"
            class="ml-2 underline"
          >
            {{ action.label }}
          </RouterLink>
        </p>
        <ElButton @click="router.push('/insight/copilot')">
          {{ t('common.cancel') }}
        </ElButton>
        <ElButton
          type="primary"
          :loading="submitting"
          :disabled="!canCreate"
          @click="createChat"
        >
          {{ submitting ? t('insight.copilot.startingChat') : t('insight.copilot.startChat') }}
        </ElButton>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.new-chat-auto-update {
  margin-top: 14px;
  padding-top: 16px;
  border-top: 1px solid #f2f3f5;
}
.new-chat-auto-update__control {
  display: flex;
  min-height: 28px;
  align-items: center;
  gap: 10px;
}
.new-chat-auto-update__label {
  flex: 1;
  cursor: pointer;
}
.new-chat-auto-update__control .new-chat-auto-update__label { margin-top: 0; }
.new-chat-auto-update .fullscreen-form-field__hint {
  margin: 8px 0 0;
}
.new-copilot-chat-page { padding-bottom: 104px; }
.new-copilot-chat-page .fullscreen-form-main { scroll-padding: 16px 0 32px; }
.new-copilot-chat-page .fullscreen-form-step-stack { padding-bottom: 28px; }
.new-chat-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px 24px; }
.new-chat-grid :deep(.el-select), .new-chat-gateway-select { width: 100%; }
.new-chat-source-choice { display: inline-flex; width: 100%; min-width: 0; align-items: center; gap: 8px; white-space: nowrap; }
.new-chat-source-choice svg { flex: none; color: #4e5969; }
.new-chat-source-choice__name { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.new-chat-source-choice__address { flex: 0 1 auto; max-width: 45%; min-width: 0; overflow: hidden; color: #86909c; font-size: 12px; text-overflow: ellipsis; }
.new-chat-picker-search { width: 100%; }
.new-chat-picker-search :deep(.el-input__wrapper) { border-radius: 8px; box-shadow: 0 0 0 1px rgba(203, 213, 225, .95) inset; }
.new-chat-picker-search :deep(.el-input__wrapper.is-focus) { box-shadow: 0 0 0 1px var(--color-primary, #6d5ef6) inset; }
.new-chat-picker-footer { display: flex; align-items: center; justify-content: space-between; padding: 4px 10px; color: var(--color-text-tertiary, #86909c); font-size: 12px; }
.new-chat-picker-footer button { border: 0; background: transparent; color: var(--color-primary, #6d5ef6); cursor: pointer; }
.new-chat-picker-footer button:disabled { cursor: default; opacity: .5; }
.new-chat-section-head { margin-bottom: 24px; }
.new-chat-section-head .fullscreen-form-section__title { display: flex; align-items: center; gap: 8px; margin: 0; }
.new-chat-analysis-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin: 0; padding: 0; border: 0; }
.new-chat-analysis-option { display: flex; min-height: 88px; align-items: flex-start; gap: 12px; padding: 12px 14px; border: 1px solid var(--el-border-color, #dcdfe6); border-radius: 12px; background: var(--color-card-bg, #fff); cursor: pointer; transition: border-color .15s ease, background-color .15s ease; }
.new-chat-analysis-option:hover { border-color: var(--color-primary, #6d5ef6); }
.new-chat-analysis-option--selected { border-color: var(--color-primary, #6d5ef6); background: var(--color-primary-light, #f2f0fe); }
.new-chat-analysis-option input { width: 16px; height: 16px; margin-top: 2px; accent-color: var(--color-primary, #6d5ef6); }
.new-chat-analysis-option span { display: flex; min-width: 0; flex-direction: column; gap: 6px; }
.new-chat-analysis-option strong { color: var(--color-text-title, #1c1c26); font-size: 13px; }
.new-chat-analysis-option small { color: var(--color-text-tertiary, #86909c); font-size: 12px; line-height: 1.5; }
.new-chat-source-divider { height: 1px; margin: 26px 0 22px; background: #f2f3f5; }
.new-chat-source-subsection__head { margin-bottom: 12px; }
.new-chat-source-subsection__head h3 { margin: 0; }
.new-chat-scope-stack { overflow: visible; border: 1px solid var(--el-border-color, #dcdfe6); border-radius: 8px; background: var(--color-card-bg, #fff); }
.new-chat-scope-stack__header, .new-chat-scope-row { display: grid; grid-template-columns: minmax(0, 50%) minmax(0, 1fr) 48px; gap: 10px; align-items: center; padding: 9px 14px; }
.new-chat-scope-stack__header { border-bottom: 1px solid rgba(226, 232, 240, .95); background: transparent; color: rgb(71 85 105); font-size: 12px; font-weight: 700; }
.new-chat-scope-row + .new-chat-scope-row { border-top: 1px solid var(--el-border-color-lighter, #ebeef5); }
.new-chat-scope-input { width: 100%; min-width: 0; }
.new-chat-scope-input :deep(.el-input__wrapper) { border-top-right-radius: 0; border-bottom-right-radius: 0; }
.new-chat-scope-input :deep(.el-input-group__append) { display: inline-flex; width: 40px; min-width: 40px; min-height: 32px; align-items: stretch; justify-content: stretch; overflow: hidden; padding: 0; border-radius: 0 var(--el-border-radius-base) var(--el-border-radius-base) 0; background: var(--color-card-bg, #fff); box-shadow: 0 0 0 1px var(--el-border-color) inset; }
.new-chat-scope-input :deep(.new-chat-scope-input__browse) { display: inline-flex; width: 40px; min-width: 40px; height: 32px; min-height: 32px; align-items: center; justify-content: center; padding: 0; border: 0; border-radius: 0; background: linear-gradient(180deg, rgba(239, 246, 255, .96), rgba(219, 234, 254, .86)); box-shadow: none; color: var(--color-primary, #6d5ef6); }
.new-chat-scope-input :deep(.new-chat-scope-input__browse:hover:not(:disabled)), .new-chat-scope-input :deep(.new-chat-scope-input__browse:focus-visible) { background: linear-gradient(180deg, #dbeafe, rgba(191, 219, 254, .96)); color: var(--color-primary, #6d5ef6); }
.new-chat-scope-input :deep(.new-chat-scope-input__browse:focus-visible) { outline: 2px solid var(--color-primary, #6d5ef6); outline-offset: -2px; }
.new-chat-scope-input :deep(.new-chat-scope-input__browse:active:not(:disabled)) { background: #bfdbfe; }
.new-chat-scope-input :deep(.new-chat-scope-input__browse:disabled) { background: var(--color-grey-1, #f7f8fa); color: var(--color-text-tertiary, #86909c); }
.new-chat-scope-row__summary { min-width: 0; overflow: hidden; color: #4e5969; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.new-chat-scope-row__summary.is-waiting { color: var(--el-color-primary, #409eff); }
.new-chat-loading-icon {
  display: inline-block;
  margin-right: 5px;
  vertical-align: -2px;
  color: var(--el-color-primary, #409eff);
  animation: new-chat-loading-spin .9s linear infinite;
}
.new-chat-loading-icon.is-waiting {
  color: var(--el-color-primary, #409eff);
}
.new-chat-scope-row__summary.is-error { color: var(--color-danger-text, #c45656); }
.new-chat-scope-row__remove { width: 34px; height: 34px; padding: 0; justify-self: center; }
.new-chat-scope-tree { min-width: 100%; }
.new-chat-scope-tree__size { flex: 0 0 auto; color: #86909c; font-size: 12px; font-variant-numeric: tabular-nums; }
.new-chat-scope-stack__add { display: grid; grid-template-columns: minmax(0, 50%) minmax(0, 1fr) 48px; gap: 10px; padding: 10px 14px; border-top: 1px solid var(--el-border-color-lighter, #ebeef5); }
.new-chat-scope-stack__add button { display: flex; grid-column: 1 / span 2; width: 70%; max-width: 100%; min-height: 32px; align-items: center; justify-self: center; justify-content: center; gap: 8px; margin: 0; border: 1px dashed rgba(148, 163, 184, .8); border-radius: 8px; background: rgba(248, 250, 252, .72); color: var(--color-primary, #6d5ef6); font-size: 13px; font-weight: 600; cursor: pointer; transition: border-color .16s ease, background .16s ease; }
.new-chat-scope-stack__add button:hover:not(:disabled) { border-color: var(--color-primary, #6d5ef6); background: rgba(239, 246, 255, .82); }
.new-chat-scope-stack__add button:disabled { cursor: not-allowed; opacity: .55; }
.new-chat-scope-hint { margin-top: 8px; }
.new-chat-selection-summary { margin-top: 14px; padding: 12px 14px; border: 1px solid #e5e6eb; border-radius: 8px; background: #f7f8fa; }
.new-chat-selection-summary__head { display: flex; align-items: center; justify-content: space-between; gap: 12px; color: #1d2129; font-size: 13px; }
.new-chat-selection-summary__head span { color: #86909c; font-size: 12px; }
.new-chat-selection-summary dl { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 18px; margin: 10px 0 0; }
.new-chat-selection-summary dl div { display: flex; min-width: 0; align-items: center; justify-content: space-between; gap: 10px; }
.new-chat-selection-summary dt { color: rgb(71 85 105); font-size: 12px; font-weight: 400; }
.new-chat-selection-summary dd { margin: 0; overflow: hidden; color: #1d2129; font-size: 13px; font-weight: 400; font-variant-numeric: tabular-nums; text-overflow: ellipsis; white-space: nowrap; }
.new-chat-selection-summary__limit { margin-left: 3px; color: var(--color-text-tertiary, #86909c); font-size: 12px; font-weight: 400; }
.new-chat-selection-summary__status { margin: 10px 0 0; color: #4e5969; font-size: 12px; line-height: 1.5; }
.new-chat-selection-summary__status:not(.is-error) {
  color: var(--el-color-primary, #409eff);
}
.new-chat-selection-summary__status.is-error { color: var(--color-danger-text, #c45656); }
@keyframes new-chat-loading-spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .new-chat-loading-icon {
    animation: none;
  }
}
.new-chat-hint { margin: 10px 0 0; color: #86909c; font-size: 12px; line-height: 1.5; }
.new-chat-hint--warn { color: #d46b08; }
.new-chat-gateway-warning { display: flex; width: 100%; box-sizing: border-box; align-items: flex-start; gap: 8px; margin-top: 10px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--color-warning) 35%, var(--color-card-bg)); border-radius: 8px; background: color-mix(in srgb, var(--color-warning) 10%, var(--color-card-bg)); color: var(--color-warning-text); font-size: 12px; line-height: 1.5; }
.new-chat-gateway-warning svg { flex: 0 0 auto; margin-top: 1px; color: var(--color-warning); }
.new-chat-gateway-warning span { min-width: 0; overflow-wrap: anywhere; }
.new-chat-visual-warning { margin: 14px 0 0; padding: 9px 10px; border: 1px solid #ffe7ba; border-radius: 8px; background: #fffbe6; color: #ad6800; font-size: 12px; line-height: 1.5; }
.new-chat-choice { display: flex; align-items: flex-start; gap: 12px; margin-top: 12px; padding: 12px 14px; border: 1px solid var(--el-border-color, #dcdfe6); border-radius: 12px; background: var(--color-card-bg, #fff); cursor: pointer; transition: border-color .15s ease, background-color .15s ease; }
.new-chat-choice:hover { border-color: var(--color-primary, #6d5ef6); }
.new-chat-choice--selected { border-color: var(--color-primary, #6d5ef6); background: var(--color-primary-light, #f2f0fe); }
.new-chat-choice input { accent-color: var(--color-primary, #6d5ef6); }
.new-chat-choice span { display: grid; flex: 1; gap: 3px; }
.new-chat-choice strong { color: var(--color-text-title, #1c1c26); font-size: 13px; }.new-chat-choice small { color: var(--color-text-tertiary, #86909c); font-size: 12px; }
.new-chat-privacy-options { margin-top: -12px; }
.new-chat-choice--private { display: block; cursor: default; }
.new-chat-choice__radio { display: flex; align-items: flex-start; gap: 12px; cursor: pointer; }
.new-chat-choice__control { margin: 14px 0 0 26px; padding-top: 14px; border-top: 1px solid var(--el-border-color, #dcdfe6); }
.new-chat-gateway-select-row { display: flex; align-items: center; gap: 8px; width: 100%; }
.new-chat-gateway-select { flex: 1 1 auto; min-width: 0; }
.new-chat-gateway-select-row__refresh {
  flex: 0 0 34px;
  color: var(--color-text-secondary, #4e5969);
  border-color: var(--el-border-color, #dcdfe6);
  background: var(--color-card-bg, #fff);
}
.new-chat-gateway-select-row__refresh.el-button > span {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.new-chat-gateway-select-row__refresh :deep(svg) {
  color: inherit;
  stroke: currentColor;
}
.new-chat-gateway-select-row__refresh.el-button:disabled,
.new-chat-gateway-select-row__refresh.el-button.is-disabled {
  color: var(--color-text-tertiary, #86909c) !important;
  opacity: 1;
  cursor: not-allowed;
}
.new-chat-gateway-select-row__deploy { flex: 0 0 34px; width: 34px; height: 34px; min-width: 34px; padding: 0; }
.new-chat-gateway-option { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; }
.new-chat-gateway-option__name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.new-chat-gateway-option__status { display: inline-flex; flex: 0 0 auto; align-items: center; gap: 6px; color: #00b42a; font-size: 12px; font-weight: 600; }
.new-chat-gateway-option__dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; box-shadow: 0 0 0 3px rgba(0, 180, 42, .12); }
:global(.new-chat-gateway-select-popper .el-select-dropdown__wrap) { max-height: 220px; }
:global(.new-chat-scope-popover.el-popper) {
  box-sizing: border-box;
  max-width: calc(100vw - 24px);
  padding: 8px;
}
:global(.new-chat-scope-popover .hfl-dir-tree) {
  max-height: min(36vh, 300px);
  overflow-x: hidden;
}
:global(.new-chat-scope-popover .el-tree-node__content) { min-width: 0; }
:global(.new-chat-scope-popover .hfl-dir-tree-node__text) { overflow: hidden; }
:global(.new-chat-scope-popover .hfl-dir-tree-node__label),
:global(.new-chat-scope-popover .hfl-dir-tree-node__path) {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  overflow-wrap: normal;
}
@media (max-width: 900px) {
  .new-chat-grid { grid-template-columns: 1fr; }
  .new-chat-analysis-options { grid-template-columns: 1fr; }
  .new-chat-scope-stack__header { display: none; }
  .new-chat-scope-row { grid-template-columns: minmax(0, 1fr) 40px; }
  .new-chat-scope-row__summary { grid-row: 2; grid-column: 1 / 3; }
  .new-chat-scope-row__remove { grid-row: 1; grid-column: 2; }
  .new-chat-scope-stack__add { grid-template-columns: minmax(0, 1fr) 40px; }
  .new-chat-scope-stack__add button { grid-column: 1 / -1; }
  .new-chat-selection-summary dl { grid-template-columns: 1fr; }
}
</style>
