<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

defineOptions({ name: 'InsightCopilot' })
import { apiErrorMessage, type ApiError } from '../../lib/api'
import { presentError, resolveChatUpdateCapacityGuidance, resolveErrorCode } from '../../lib/errors'
import { normalizeThrownError } from '../../lib/errors'
import { formatLocalDateTime } from '../../lib/dateTime'
import {
  beginSessionRunSubmission,
  clearSessionRunSubmission,
  getSessionRunStream,
  isActiveRunStatus,
} from '../../composables/useLensRunStream'
import { useCopilotRunStore } from '../../stores/copilotRunStore'
import {
  createCopilotRun,
  createCopilotSessionFromExisting,
  submitCopilotClarification,
  deleteCopilotAttachment,
  deleteCopilotSession,
  forceDeleteCopilotSession,
  fetchCopilotReadiness,
  fetchCopilotChatDataFreshness,
  fetchCopilotSession,
  fetchCopilotShareCandidate,
  fetchLensHealth,
  listCopilotAssistants,
  listCopilotGatewayOptions,
  listCopilotSessions,
  listKnowledgeSources,
  listLensGateways,
  markCopilotSessionViewed,
  pinCopilotSession,
  renameCopilotSession,
  retryCopilotSession,
  unpinCopilotSession,
  uploadCopilotAttachment,
  type LensChatAttachment,
  type LensChatDataFreshness,
  type LensChatMessage,
  type LensCopilotActiveRun,
  type LensCopilotReadiness,
  type LensCopilotRunOutcome,
  type LensCopilotResponseState,
  type LensCopilotAssistant,
  type LensGatewayInsight,
  type LensCopilotGatewayOption,
  type LensKnowledgeSource,
  type LensSessionLink,
} from '../../lib/lensApi'
import CopilotComposer from './copilot/CopilotComposer.vue'
import { useChatComposerPreferences } from './copilot/useChatComposerPreferences'
import { currentUser, getEffectiveOrgKey } from '../../composables/useAuth'
import CopilotContextBar from './copilot/CopilotContextBar.vue'
import CopilotEmptyState, { type CopilotEmptyPhase, type CopilotReadiness } from './copilot/CopilotEmptyState.vue'
import CopilotLifecycleState from './copilot/CopilotLifecycleState.vue'
import CopilotMessageList from './copilot/CopilotMessageList.vue'
import CopilotSessionSidebar from './copilot/CopilotSessionSidebar.vue'
import CopilotShareDialog from './copilot/CopilotShareDialog.vue'
import CopilotDataUpdateDialog from './copilot/CopilotDataUpdateDialog.vue'
import CopilotChatSettingsDialog from './copilot/CopilotChatSettingsDialog.vue'
import { toSessionRows, type SessionRow } from './copilot/sessionOrdering'
import { advanceLocalReadVersion, withLocalReadState } from './copilot/localReadState'
import DangerConfirmDialog from '../../components/DangerConfirmDialog.vue'
import type {
  CopilotComposerAttachment,
  CopilotDisplayMessage,
  CopilotFeedbackUpdate,
  CopilotRetryDraft,
} from './copilot/types'
import { appendRunOutcomeMessages } from './copilot/runOutcomes'
import { Menu } from 'lucide-vue-next'
import { useResponsiveLayout } from '../../composables/useResponsiveLayout'
import { useTenantPermissions } from '../../composables/useTenantPermissions'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const copilotStore = useCopilotRunStore()
const { isPhone } = useResponsiveLayout()
const { has } = useTenantPermissions()
const canUseChat = computed(() => has('insights.chats.use'))
const mobileSessionsOpen = ref(false)
const clarificationResetToken = ref(0)
const reuseSubmittingId = ref<number | null>(null)
const reuseRequestKeys = new Map<number, string>()
const dataUpdateOpen = ref(false)
const dataUpdateTarget = ref<SessionRow | null>(null)
const chatSettingsOpen = ref(false)
const freshnessViewActive = ref(false)
const chatFreshness = ref<{ sessionId: number; update: LensChatDataFreshness } | null>(null)
const freshnessRefresh = ref(0)
let chatDataRevision = 0
const appliedChatDataRevisions = new Map<number, number>()
const dataUpdatePolling = new Map<number, number>()
let dataUpdateEpoch = 0

const bridgeReady = ref(false)
const loading = ref(false)
const bootstrapError = ref<'network' | null>(null)
const assistants = ref<LensCopilotAssistant[]>([])
const gateways = ref<LensGatewayInsight[]>([])
const copilotGatewayOptions = ref<LensCopilotGatewayOption[]>([])
const knowledgeSources = ref<LensKnowledgeSource[]>([])
const modelReadiness = ref<LensCopilotReadiness | null>(null)
const sessions = ref<SessionRow[]>([])
const locallyViewedReplies = ref(new Map<number, string>())
const sidebarSessions = computed(() => sessions.value.map(row =>
  withLocalReadState(row, locallyViewedReplies.value.get(row.id)),
))
const activeSessionId = ref<number | null>(null)
const deleteOpen = ref(false)
const deleteLoading = ref(false)
const deleteTarget = ref<SessionRow | null>(null)
const deleteMode = ref<'normal' | 'force'>('normal')
const shareOpen = ref(false)
const shareTarget = ref<SessionRow | null>(null)
const shareTargetRunUuid = ref<string | null>(null)
const sharedRunsBySession = ref<Record<number, string[]>>({})
const messagesBySession = ref<Record<number, CopilotDisplayMessage[]>>({})
const input = ref('')
const composerAttachments = ref<CopilotComposerAttachment[]>([])
const retryDraft = ref<CopilotRetryDraft | null>(null)
const composerHeight = ref(176)
const messageListRef = ref<{ scrollToBottom: () => void } | null>(null)
const lifecyclePollingEpochs = new Map<number, number>()
let componentUnmounted = false
let componentActive = false
let lifecyclePollingEpoch = 0
let composerLifecycleGeneration = 0

let idSeq = 0
function uid(prefix: string) {
  idSeq += 1
  return `${prefix}-${Date.now()}-${idSeq}`
}

function isAssistantChatReady(row: LensCopilotAssistant) {
  if (row.status && row.status !== 'active') return false
  const status = row.knowledge_source_status
  if (!status) return true
  return status === 'ready' || status === 'degraded'
}

function welcomeMessage(sessionId: number, createdAt?: string | null): CopilotDisplayMessage {
  return {
    id: `welcome-${sessionId}`,
    role: 'assistant',
    text: t('insight.copilot.welcome'),
    isWelcome: true,
    createdAt: createdAt || new Date().toISOString(),
  }
}

function withWelcomeMessage(
  sessionId: number,
  mapped: CopilotDisplayMessage[],
  createdAt?: string | null,
): CopilotDisplayMessage[] {
  const withoutWelcome = mapped.filter(
    (row) => !row.isWelcome && row.id !== `welcome-${sessionId}`,
  )
  const existingWelcome = mapped.find(
    (row) => row.isWelcome || row.id === `welcome-${sessionId}`,
  )
  const welcome = existingWelcome ?? welcomeMessage(sessionId, createdAt)
  return [welcome, ...withoutWelcome]
}

function mapApiMessage(row: LensChatMessage): CopilotDisplayMessage | null {
  if (row.role === 'system') return null
  const text = row.content || ''
  const hasPlannedEvidence = Boolean(
    row.planned_evidence && Object.keys(row.planned_evidence).length,
  )
  const hasRuntimePayload = Boolean(
    row.citations?.length
    || hasPlannedEvidence
    || row.thinking?.steps?.length
    || row.thinking?.outcome
    || Object.keys(row.thinking?.termination_detail || {}).length
    || row.thinking?.termination_detail?.request,
  )
  if (row.role !== 'user' && !text.trim() && !hasRuntimePayload) return null
  return {
    id: row.uuid || uid('m'),
    role: row.role === 'user' ? 'user' : 'assistant',
    text,
    createdAt: row.created_at,
    completedAt: row.completed_at,
    runId: row.run,
    thinking: row.thinking,
    citations: row.citations,
    plannedEvidence: row.planned_evidence,
    clarificationRequest: (() => {
      const request = row.thinking?.termination_detail?.request as Record<string, unknown> | undefined
      if (row.thinking?.clarification_answered_at || !request || typeof request.request_id !== 'string' || typeof request.question !== 'string') return undefined
      return { requestId: request.request_id, question: request.question }
    })(),
    attachments: row.attachments,
    outputFiles: row.output_files,
    feedback: row.feedback ?? null,
  }
}

function applyFeedbackUpdate(update: CopilotFeedbackUpdate) {
  const messages = messagesBySession.value[update.sessionId]
  if (!messages) return
  messagesBySession.value = {
    ...messagesBySession.value,
    [update.sessionId]: messages.map((message) =>
      message.id === update.messageId && message.runId === update.runId
        ? {
            ...message,
            feedback: update.feedback,
          }
        : message,
    ),
  }
}

function applyMessagesFromSync(
  sessionId: number,
  rows: LensChatMessage[],
  runOutcomes: LensCopilotRunOutcome[],
  responseState?: LensCopilotResponseState,
) {
  const list = Array.isArray(rows) ? rows : []
  const mapped = appendRunOutcomeMessages(
    list.map(mapApiMessage).filter(Boolean) as CopilotDisplayMessage[],
    runOutcomes,
  )
  const pendingQuestion = responseState?.status === 'submitting'
    ? responseState.question?.trim()
    : ''
  const latestMessage = mapped.at(-1)
  if (
    pendingQuestion
    && !(
      latestMessage?.role === 'user'
      && latestMessage.text?.trim() === pendingQuestion
    )
  ) {
    mapped.push({
      id: `pending-${sessionId}`,
      role: 'user',
      text: pendingQuestion,
      createdAt: responseState?.started_at || new Date().toISOString(),
    })
  }
  const session = sessions.value.find((row) => row.id === sessionId)
  messagesBySession.value = {
    ...messagesBySession.value,
    [sessionId]: withWelcomeMessage(sessionId, mapped, session?.created_at),
  }
}

function applySessionActiveMeta(sessionId: number, activeRun: LensCopilotActiveRun | null) {
  sessions.value = sessions.value.map((row) =>
    row.id === sessionId
      ? {
          ...row,
          active_run_uuid: activeRun?.uuid ?? null,
          active_run_status: activeRun?.status ?? '',
        }
      : row,
  )
  refreshPollerSessions()
}

function applySessionSyncMeta(sessionId: number, payload: { last_assistant_message_at?: string | null; has_unread?: boolean }) {
  sessions.value = sessions.value.map((row) => row.id === sessionId
    ? {
        ...row,
        last_assistant_message_at: payload.last_assistant_message_at ?? row.last_assistant_message_at,
        has_unread: payload.has_unread ?? row.has_unread,
      }
    : row)
  // The message callback runs before metadata. Record the reply version only
  // after both have arrived, rather than marking an old sidebar snapshot read.
  if (
    componentActive
    && !componentUnmounted
    && sessionId === activeSessionId.value
    && route.path.replace(/\/+$/, '').toLowerCase() === '/insight/copilot'
    && document.visibilityState === 'visible'
  ) {
    void markSessionViewed(sessionId)
  }
  refreshPollerSessions()
}

function openChatSettings() {
  if (!activeSession.value || activeSession.value.lifecycle_status !== 'ready') return
  chatSettingsOpen.value = true
}

function applyExecutionSettings(updated: LensSessionLink) {
  const { analysis_type, selected_task } = updated
  sessions.value = sessions.value.map(row =>
    row.id === updated.id && row.knowledge_source === updated.knowledge_source
      ? { ...row, analysis_type, selected_task }
      : row,
  )
}

const syncHandlers = {
  onMessages: applyMessagesFromSync,
  onSessionMeta: applySessionActiveMeta,
  onSessionSync: applySessionSyncMeta,
}

function refreshPollerSessions() {
  const ids = sessions.value
    .filter(
      (row) => isActiveRunStatus(row.active_run_status)
        || row.active_run_status === 'awaiting_user_input'
        || getSessionRunStream(row.id).isSubmitting,
    )
    .map((row) => row.id)
  copilotStore.updatePollerSessions(ids)
}

const assistantByUuid = computed(() => new Map(assistants.value.map((row) => [row.uuid, row])))

const chatReadyAssistants = computed(() => assistants.value.filter(isAssistantChatReady))

const activeSession = computed(() =>
  sessions.value.find((row) => row.id === activeSessionId.value) ?? null,
)
const activeFreshness = computed(() => chatFreshness.value?.sessionId === activeSessionId.value
  ? chatFreshness.value?.update : null)
const automaticUpdateWaiting = computed(() =>
  activeFreshness.value?.newer_snapshot_available
  && activeSession.value?.data_update?.auto_update_enabled
  && !activeSession.value?.data_update?.auto_update_error,
)
const { showCitations, deepThinking, forgetChatPreferences } = useChatComposerPreferences({
  userId: () => currentUser.value?.id ?? null,
  orgKey: () => getEffectiveOrgKey(),
  chatId: () => activeSessionId.value,
  defaultDeepThinking: () => activeSession.value?.analysis_mode === 'deep',
})

const activeAssistant = computed((): LensCopilotAssistant | null => {
  const session = activeSession.value
  if (!session?.sl_assistant_uuid) return null
  const fromList = assistantByUuid.value.get(session.sl_assistant_uuid)
  if (fromList) {
    return {
      ...fromList,
      // SourceLens collection responses are compact; the HFL session keeps
      // the effective model selection used by this Chat.
      agent_model_ref: session.agent_model_ref,
      multimodal_model_ref: session.multimodal_model_ref ?? null,
    }
  }
  if (session.assistant_name) {
    return {
      uuid: session.sl_assistant_uuid,
      name: session.assistant_name,
      slug: '',
      status: 'active',
      selected_task: session.selected_task || undefined,
      agent_model_ref: session.agent_model_ref,
      multimodal_model_ref: session.multimodal_model_ref,
    }
  }
  return null
})

const activeMessages = computed(() => {
  const id = activeSessionId.value
  if (id == null) return []
  return messagesBySession.value[id] ?? []
})
const dataUpdatePhaseLabel = computed(() => {
  const phase = activeSession.value?.data_update?.phase
  if (phase === 'validate') return t('insight.copilot.dataUpdateValidating')
  if (phase === 'restore') return t('insight.copilot.dataUpdateRestoring')
  if (phase === 'convert') return t('insight.copilot.dataUpdateConverting')
  return t('insight.copilot.dataUpdating')
})

const activeStream = computed(() => {
  const id = activeSessionId.value
  if (id == null) return null
  return getSessionRunStream(id)
})

const runInProgress = computed(() => {
  const stream = activeStream.value
  return Boolean(
    isActiveRunStatus(activeSession.value?.active_run_status)
    || stream?.isSubmitting
    || stream?.streamAttached
    || isActiveRunStatus(stream?.runStatus),
  )
})

const clarificationPending = computed(() =>
  activeSession.value?.active_run_status === 'awaiting_user_input'
  || activeStream.value?.runStatus === 'awaiting_user_input',
)

const showLiveStream = computed(
  () => runInProgress.value || Boolean(activeStream.value?.streamError),
)

const runCanStop = computed(
  () => runInProgress.value && Boolean(activeStream.value?.runUuid),
)

const composerUnavailable = computed(() => {
  if (!canUseChat.value) return true
  if (loading.value || !bridgeReady.value || activeSessionId.value == null) return true
  const session = sessions.value.find((row) => row.id === activeSessionId.value)
  if (session && session.lifecycle_status && session.lifecycle_status !== 'ready') return true
  return false
})

const submissionBlocked = computed(
  () => composerUnavailable.value || runInProgress.value || clarificationPending.value,
)

const bubbleTag = computed(() => activeAssistant.value?.name ?? '')

const supportsImageAttachments = computed(() =>
  Boolean(activeAssistant.value?.multimodal_model_ref),
)

const supportsDocumentAttachments = computed(() =>
  activeAssistant.value?.supports_document_attachments === true
  && activeAssistant.value?.selected_task !== 'general_chat',
)

const emptyPhase = computed((): CopilotEmptyPhase => {
  if (loading.value) return 'loading'
  if (bootstrapError.value === 'network') return 'network_error'
  if (!bridgeReady.value) return 'bridge_not_ready'
  return 'onboarding'
})

const copilotReadiness = computed((): CopilotReadiness => {
  const hasDefaultAgent = Boolean(modelReadiness.value?.default_agent_model_ref)
  const readyCopilotGateways = copilotGatewayOptions.value.filter((row) => row.copilot_eligible)
  const hasAssistants = chatReadyAssistants.value.length > 0
  return {
    hasModels: hasDefaultAgent,
    hasGateways: readyCopilotGateways.length > 0,
    hasKnowledgeSources: knowledgeSources.value.length > 0,
    hasAssistants,
    canStartChat: hasDefaultAgent && readyCopilotGateways.length > 0,
  }
})

const showActiveChat = computed(() => activeSession.value != null)
const dataUpdateQuotaNotice = computed(() => resolveChatUpdateCapacityGuidance(activeSession.value?.data_update, t))

function sessionCleanupInProgress(session: LensSessionLink | SessionRow) {
  return session.lifecycle_status === 'failed'
    && session.cleanup_intent === 'reset_for_retry'
    && ['pending', 'running', 'blocked'].includes(session.cleanup_status || '')
}

function sessionNeedsLifecyclePolling(session: LensSessionLink | SessionRow) {
  return session.lifecycle_status === 'provisioning'
    || session.lifecycle_status === 'deleting'
    || sessionCleanupInProgress(session)
}

async function markSessionViewed(sessionId: number) {
  copilotStore.markSessionViewed(sessionId)
  const session = sessions.value.find(row => row.id === sessionId)
  if (!session) return
  const version = advanceLocalReadVersion(
    locallyViewedReplies.value.get(sessionId), session.last_assistant_message_at,
  )
  if (version) locallyViewedReplies.value.set(sessionId, version)
  sessions.value = sessions.value.map(row => row.id === sessionId ? { ...row, has_unread: false } : row)
  // A reader can clear the local indicator without posting a Chat mutation.
  if (!canUseChat.value) return
  try {
    const updated = await markCopilotSessionViewed(sessionId)
    sessions.value = sessions.value.map((row) => row.id === sessionId
      ? { ...row, last_viewed_at: updated.last_viewed_at, has_unread: false }
      : row)
  } catch {
    sessions.value = sessions.value.map((row) => row.id === sessionId ? { ...row, has_unread: false } : row)
  }
}

async function loadOpenChatAssistants() {
  if (!canUseChat.value) return
  assistants.value = await listCopilotAssistants().catch(() => [] as LensCopilotAssistant[])
}

async function loadEmptyChatCatalog() {
  if (!canUseChat.value) return
  const [assistantRows, readiness, gatewayRows, copilotGatewayRows, ksRows] = await Promise.all([
    listCopilotAssistants().catch(() => [] as LensCopilotAssistant[]),
    fetchCopilotReadiness().catch(() => null),
    listLensGateways().catch(() => [] as LensGatewayInsight[]),
    listCopilotGatewayOptions().catch(() => [] as LensCopilotGatewayOption[]),
    listKnowledgeSources().catch(() => [] as LensKnowledgeSource[]),
  ])
  assistants.value = assistantRows
  gateways.value = gatewayRows
  copilotGatewayOptions.value = copilotGatewayRows
  knowledgeSources.value = ksRows
  modelReadiness.value = readiness
}

async function bootstrap() {
  loading.value = true
  bootstrapError.value = null
  try {
    let health
    try {
      health = await fetchLensHealth()
    } catch {
      bootstrapError.value = 'network'
      bridgeReady.value = false
      assistants.value = []
      gateways.value = []
      copilotGatewayOptions.value = []
      knowledgeSources.value = []
      modelReadiness.value = null
      sessions.value = []
      clearComposerAttachments({ deleteDocuments: true })
      activeSessionId.value = null
      return
    }

    bridgeReady.value = Boolean(health.lens?.configured && health.lens?.authenticated)
    if (!bridgeReady.value) {
      assistants.value = []
      gateways.value = []
      copilotGatewayOptions.value = []
      knowledgeSources.value = []
      modelReadiness.value = null
      sessions.value = []
      clearComposerAttachments({ deleteDocuments: true })
      activeSessionId.value = null
      return
    }

    const revision = ++chatDataRevision
    const sessionRows = await listCopilotSessions().catch(() => [] as LensSessionLink[])
    replaceSessionList(sessionRows, revision)
    refreshPollerSessions()
    for (const session of sessions.value) {
      if (sessionNeedsLifecyclePolling(session)) {
        void pollSessionLifecycle(session.id)
      }
      if (['pending', 'running'].includes(session.data_update?.status || '') && session.knowledge_source != null) {
        void pollChatDataUpdate(session.knowledge_source)
      }
    }

    if (sessions.value.length) {
      const remembered = sessions.value.find((row) => row.id === activeSessionId.value)
      const routeSessionId = Number(route.query.session)
      const requested = Number.isFinite(routeSessionId)
        ? sessions.value.find((row) => row.id === routeSessionId)
        : null
      const nextId = requested?.id ?? remembered?.id ?? sessions.value[0]!.id
      if (activeSessionId.value !== nextId) {
        clearComposerAttachments({ deleteDocuments: true })
      }
      activeSessionId.value = nextId
      const next = sessions.value.find((row) => row.id === nextId)
      if (next && sessionNeedsLifecyclePolling(next)) {
        void pollSessionLifecycle(nextId)
      } else if (next?.lifecycle_status !== 'failed') {
        await copilotStore.syncSession(nextId, syncHandlers, nextId, { attachStream: true })
      }
      // Document attachments need the assistant catalog, but the open thread does not.
      void loadOpenChatAssistants()
    } else {
      clearComposerAttachments({ deleteDocuments: true })
      activeSessionId.value = null
      await loadEmptyChatCatalog()
    }

    copilotStore.startBackgroundPoller(syncHandlers, () => activeSessionId.value)
  } finally {
    loading.value = false
    scrollToBottom()
  }
}

async function selectSession(id: number) {
  const previousId = activeSessionId.value
  if (previousId !== id) {
    clearComposerAttachments({ deleteDocuments: true })
    retryDraft.value = null
  }
  activeSessionId.value = id
  try {
    await copilotStore.selectSession(previousId, id, syncHandlers, id)
  } catch (err) {
    ElMessage.error({ message: apiErrorMessage(err, t('errors.generic.loadFailed')), grouping: true })
  }
  scrollToBottom()
}

function openNewChatFlow() {
  if (!canUseChat.value) return
  void router.push('/insight/copilot/new')
}

async function pollSessionLifecycle(sessionId: number) {
  if (componentUnmounted || !componentActive) return
  const pollingEpoch = lifecyclePollingEpoch
  if (lifecyclePollingEpochs.get(sessionId) === pollingEpoch) return
  lifecyclePollingEpochs.set(sessionId, pollingEpoch)
  try {
    let pollDelayMilliseconds = 3000
    let unchangedPolls = 0
    let previousFingerprint = ''
    while (
      !componentUnmounted
      && componentActive
      && lifecyclePollingEpoch === pollingEpoch
    ) {
      await new Promise((resolve) => setTimeout(resolve, pollDelayMilliseconds))
      if (
        componentUnmounted
        || !componentActive
        || lifecyclePollingEpoch !== pollingEpoch
      ) return
      try {
        const revision = ++chatDataRevision
        const rows = await listCopilotSessions()
        if (
          componentUnmounted
          || !componentActive
          || lifecyclePollingEpoch !== pollingEpoch
        ) return
        replaceSessionList(rows, revision)
        refreshPollerSessions()
        const current = sessions.value.find((row) => row.id === sessionId)
        if (!current) {
          forgetChatPreferences(sessionId)
          copilotStore.detachSessionStream(sessionId)
          const copy = { ...messagesBySession.value }
          delete copy[sessionId]
          messagesBySession.value = copy
          if (activeSessionId.value === sessionId) {
            clearComposerAttachments({ deleteDocuments: false })
            activeSessionId.value = sessions.value[0]?.id ?? null
            if (activeSessionId.value != null) {
              await copilotStore.syncSession(
                activeSessionId.value,
                syncHandlers,
                activeSessionId.value,
                { attachStream: true },
              )
            }
          }
          return
        }
        if (current.lifecycle_status === 'ready') {
          if (activeSessionId.value === sessionId) {
            await copilotStore.syncSession(sessionId, syncHandlers, sessionId, { attachStream: true })
          } else {
            copilotStore.notifySessionComplete(sessionId, activeSessionId.value)
          }
          return
        }
        if (current.lifecycle_status === 'deleted') {
          forgetChatPreferences(sessionId)
          return
        }
        if (current.lifecycle_status === 'failed' && !sessionCleanupInProgress(current)) return
        const fingerprint = [
          current.lifecycle_status,
          current.provision_phase,
          current.provision_detail,
          current.cleanup_status,
          current.preparation_progress?.restore?.progress_percent,
          current.preparation_progress?.restore?.bytes_done,
          current.document_conversion?.status,
          current.document_conversion?.progress_percent,
          current.document_conversion?.progress_counts?.processed,
          current.preparation_progress?.assistant_state,
        ].join(':')
        unchangedPolls = fingerprint === previousFingerprint ? unchangedPolls + 1 : 0
        previousFingerprint = fingerprint
        if (current.cleanup_status === 'blocked' || unchangedPolls >= 20) {
          pollDelayMilliseconds = 15000
        } else if (unchangedPolls >= 5) {
          pollDelayMilliseconds = 10000
        } else {
          pollDelayMilliseconds = 3000
        }
      } catch {
        if (componentUnmounted) return
        pollDelayMilliseconds = Math.min(30000, Math.max(5000, pollDelayMilliseconds * 2))
      }
    }
  } finally {
    if (lifecyclePollingEpochs.get(sessionId) === pollingEpoch) {
      lifecyclePollingEpochs.delete(sessionId)
    }
  }
}

async function retryProvision(row: SessionRow) {
  try {
    const updated = await retryCopilotSession(row.id)
    sessions.value = sessions.value.map((item) => item.id === row.id ? { ...updated, group: item.group } : item)
    if (activeSessionId.value !== row.id) {
      clearComposerAttachments({ deleteDocuments: true })
    }
    activeSessionId.value = row.id
    if (updated.lifecycle_status === 'ready') {
      await copilotStore.syncSession(row.id, syncHandlers, row.id, { attachStream: true })
      return
    }
    if (updated.lifecycle_status === 'provisioning') {
      void pollSessionLifecycle(row.id)
    }
  } catch (err) {
    presentError(err, { kind: 'mutation', operation: 'copilot-create' }, t, t('errors.generic.requestFailed'))
  }
}

async function newChatFromSession(row: SessionRow) {
  if (
    !canUseChat.value
    || row.lifecycle_status !== 'ready'
    || row.knowledge_source == null
    || !row.sl_assistant_uuid
    || reuseSubmittingId.value !== null
  ) return
  reuseSubmittingId.value = row.id
  const requestKey = reuseRequestKeys.get(row.id)
    || (globalThis.crypto?.randomUUID?.() ?? `reuse-${row.id}-${Date.now()}-${Math.random().toString(36).slice(2)}`)
  reuseRequestKeys.set(row.id, requestKey)
  try {
    const created = await createCopilotSessionFromExisting(row.id, {
      idempotency_key: requestKey,
    })
    const previousId = activeSessionId.value
    sessions.value = toSessionRows([...sessions.value, created])
    clearComposerAttachments({ deleteDocuments: true })
    input.value = ''
    retryDraft.value = null
    mobileSessionsOpen.value = false
    activeSessionId.value = created.id
    if (previousId != null && previousId !== created.id) {
      copilotStore.detachSessionStream(previousId)
    }
    await router.replace({ path: '/insight/copilot', query: { session: String(created.id) } })
    if (created.lifecycle_status === 'ready') {
      await copilotStore.selectSession(previousId, created.id, syncHandlers, created.id)
    } else {
      void pollSessionLifecycle(created.id)
    }
    reuseRequestKeys.delete(row.id)
  } catch (err) {
    const status = Number((err as { status?: number })?.status || 0)
    if (status >= 400 && status < 500 && status !== 408 && status !== 429) {
      reuseRequestKeys.delete(row.id)
    }
    presentError(err, { kind: 'mutation', operation: 'copilot-create' }, t, t('insight.copilot.startChatFailed'))
  } finally {
    reuseSubmittingId.value = null
  }
}

function openChatDataUpdate(row: SessionRow) {
  if (row.lifecycle_status !== 'ready' || row.knowledge_source == null) return
  dataUpdateTarget.value = row
  dataUpdateOpen.value = true
  mobileSessionsOpen.value = false
}

function acceptChatData(knowledgeSourceId: number, revision: number) {
  // All Chat data reads take a revision before starting. A successful save
  // advances it again, so neither a list nor a detail response can undo it.
  if (revision < (appliedChatDataRevisions.get(knowledgeSourceId) ?? 0)) return false
  appliedChatDataRevisions.set(knowledgeSourceId, revision)
  return true
}

function chatDataFields(row: LensSessionLink) {
  return {
    data_update: row.data_update,
    snapshot_created_at: row.snapshot_created_at,
    snapshot_size_bytes: row.snapshot_size_bytes,
    data_context: row.data_context,
    document_conversion: row.document_conversion,
  }
}

function replaceSessionList(rows: LensSessionLink[], revision: number) {
  const previous = new Map(sessions.value.map(row => [row.id, row]))
  sessions.value = toSessionRows(rows.map(row => {
    if (row.knowledge_source == null || acceptChatData(row.knowledge_source, revision)) return row
    const current = previous.get(row.id)
    return current?.knowledge_source === row.knowledge_source
      ? { ...row, ...chatDataFields(current) }
      : row
  }))
}

function applyChatFreshness(
  sessionId: number, knowledgeSourceId: number, update: LensChatDataFreshness, revision: number,
  snapshotDetails?: LensSessionLink,
) {
  if (!acceptChatData(knowledgeSourceId, revision)) return
  const dataUpdate = snapshotDetails?.data_update ?? update
  if (activeSessionId.value === sessionId) {
    chatFreshness.value = {
      sessionId,
      update: {
        ...update,
        target_snapshot_at: dataUpdate.target_snapshot_id === update.target_snapshot_id
          ? update.target_snapshot_at : null,
      },
    }
  }
  sessions.value = sessions.value.map(row => row.knowledge_source === knowledgeSourceId
    ? {
      ...row,
      ...(snapshotDetails ? chatDataFields(snapshotDetails) : { snapshot_created_at: update.applied_snapshot_at }),
      data_update: dataUpdate,
    }
    : row)
  if (['pending', 'running'].includes(dataUpdate.status)) void pollChatDataUpdate(knowledgeSourceId)
}

function onChatDataSettingsSaved(
  sessionId: number, knowledgeSourceId: number, update: LensChatDataFreshness,
) {
  const revision = ++chatDataRevision
  const row = sessions.value.find(item => item.id === sessionId && item.knowledge_source === knowledgeSourceId)
  if (!row) return
  if (row.data_update?.applied_snapshot_id === update.applied_snapshot_id) {
    applyChatFreshness(sessionId, knowledgeSourceId, update, revision)
  } else {
    // The setting was saved, but the snapshot changed too. Keep its visible
    // metadata together until the active Chat refresh reads the full details.
    acceptChatData(knowledgeSourceId, revision)
    sessions.value = sessions.value.map(item => item.knowledge_source === knowledgeSourceId && item.data_update
      ? { ...item, data_update: {
        ...item.data_update,
        auto_update_enabled: update.auto_update_enabled,
        auto_update_error: update.auto_update_error,
      } }
      : item)
  }
  freshnessRefresh.value += 1
}

function onChatDataUpdateSaved(
  knowledgeSourceId: number,
  update: NonNullable<LensSessionLink['data_update']>,
) {
  acceptChatData(knowledgeSourceId, ++chatDataRevision)
  if (update.status === 'complete' && sessions.value.some(row =>
    row.knowledge_source === knowledgeSourceId
    && row.data_update?.applied_snapshot_id !== update.applied_snapshot_id)) {
    // An idempotent manual submission can also discover an already-applied
    // snapshot. Let freshness load its metadata before changing the visible ID.
    freshnessRefresh.value += 1
    return
  }
  sessions.value = sessions.value.map((row) =>
    row.knowledge_source === knowledgeSourceId
      ? { ...row, data_update: { ...row.data_update, ...update } }
      : row,
  )
  if (['pending', 'running'].includes(update.status)) void pollChatDataUpdate(knowledgeSourceId)
}

async function pollChatDataUpdate(knowledgeSourceId: number) {
  const epoch = dataUpdateEpoch
  if (dataUpdatePolling.get(knowledgeSourceId) === epoch) return
  dataUpdatePolling.set(knowledgeSourceId, epoch)
  let delay = 5000
  let unchanged = 0
  let lastState = ''
  try {
    while (!componentUnmounted && componentActive && dataUpdateEpoch === epoch) {
      await new Promise((resolve) => setTimeout(resolve, delay))
      if (componentUnmounted || !componentActive || dataUpdateEpoch !== epoch) return
      try {
        const revision = ++chatDataRevision
        const rows = await listCopilotSessions()
        if (componentUnmounted || !componentActive || dataUpdateEpoch !== epoch) return
        const incoming = rows.find((row) => row.knowledge_source === knowledgeSourceId)
        if (incoming && acceptChatData(knowledgeSourceId, revision)) {
          // This poll does not own the sidebar or other Chats' update state.
          const byId = new Map(rows.filter(row => row.knowledge_source === knowledgeSourceId)
            .map(row => [row.id, row]))
          sessions.value = sessions.value.map(row => {
            const updated = byId.get(row.id)
            return updated && row.knowledge_source === knowledgeSourceId
              ? { ...row, ...chatDataFields(updated) }
              : row
          })
        }
        const current = incoming && sessions.value.find(row => row.knowledge_source === knowledgeSourceId)
        if (!current || !['pending', 'running'].includes(current.data_update?.status || '')) return
        const state = `${current.data_update?.status}:${current.data_update?.phase}`
        unchanged = state === lastState ? unchanged + 1 : 0
        lastState = state
        delay = unchanged >= 20 ? 30000 : unchanged >= 4 ? 10000 : 5000
      } catch {
        // The durable task is polled again; a transient list failure does not stop it.
        delay = Math.min(30000, delay * 2)
      }
    }
  } finally {
    if (dataUpdatePolling.get(knowledgeSourceId) === epoch) dataUpdatePolling.delete(knowledgeSourceId)
  }
}

async function renameSession(row: SessionRow, title: string) {
  try {
    const updated = await renameCopilotSession(row.id, title)
    sessions.value = sessions.value.map((item) =>
      item.id === row.id ? { ...item, title: updated.title } : item,
    )
  } catch (err) {
    ElMessage.error({ message: apiErrorMessage(err, t('insight.copilot.renameFailed')), grouping: true })
  }
}

async function setSessionPinned(row: SessionRow, pinned: boolean) {
  try {
    const updated = pinned
      ? await pinCopilotSession(row.id)
      : await unpinCopilotSession(row.id)
    sessions.value = toSessionRows(
      sessions.value.map((item) =>
        item.id === row.id
          ? { ...item, pinned_at: updated.pinned_at ?? null }
          : item,
      ),
    )
    ElMessage.success({
      message: t(
        pinned
          ? 'insight.copilot.sessionPinned'
          : 'insight.copilot.sessionUnpinned',
      ),
      grouping: true,
    })
  } catch (err) {
    ElMessage.error({
      message: apiErrorMessage(
        err,
        t('insight.copilot.sessionActionFailed'),
      ),
      grouping: true,
    })
  }
}

function deleteActiveSession() {
  if (activeSession.value) void deleteSession(activeSession.value)
}

function retryActiveSession() {
  if (activeSession.value) void retryProvision(activeSession.value)
}

function deleteSession(row: SessionRow) {
  deleteTarget.value = row
  deleteMode.value = 'normal'
  deleteOpen.value = true
}

function forceDeleteSession(row: SessionRow) {
  deleteTarget.value = row
  deleteMode.value = 'force'
  deleteOpen.value = true
}

function forceDeleteActiveSession() {
  if (activeSession.value) forceDeleteSession(activeSession.value)
}

function shareSession(row: SessionRow) {
  shareTarget.value = row
  shareTargetRunUuid.value = null
  shareOpen.value = true
  mobileSessionsOpen.value = false
}

function shareActiveAnswer(message: CopilotDisplayMessage) {
  if (!activeSession.value || !message.runId) return
  shareTarget.value = activeSession.value
  shareTargetRunUuid.value = message.runId
  shareOpen.value = true
}

async function confirmDeleteSession() {
  const row = deleteTarget.value
  if (!row) return
  deleteLoading.value = true
  try {
    const updated = deleteMode.value === 'force'
      ? await forceDeleteCopilotSession(row.id)
      : await deleteCopilotSession(row.id)
    sessions.value = sessions.value.map((item) => item.id === row.id
      ? { ...updated, group: item.group }
      : item)
    refreshPollerSessions()
    deleteOpen.value = false
    deleteTarget.value = null
    if (deleteMode.value === 'force' || updated.lifecycle_status === 'deleted') {
      forgetChatPreferences(row.id)
      copilotStore.detachSessionStream(row.id)
      sessions.value = sessions.value.filter((item) => item.id !== row.id)
      const copy = { ...messagesBySession.value }
      delete copy[row.id]
      messagesBySession.value = copy
      if (activeSessionId.value === row.id) {
        clearComposerAttachments({ deleteDocuments: false })
        activeSessionId.value = sessions.value[0]?.id ?? null
        if (activeSessionId.value != null) {
          await copilotStore.syncSession(
            activeSessionId.value,
            syncHandlers,
            activeSessionId.value,
            { attachStream: true },
          )
        }
      }
      if (deleteMode.value === 'force') {
        ElMessage.success(t('insight.copilot.forceDeleteComplete'))
      }
    } else {
      void pollSessionLifecycle(row.id)
    }
  } catch (err) {
    ElMessage.error({ message: apiErrorMessage(err, t('errors.generic.requestFailed')), grouping: true })
  } finally {
    deleteLoading.value = false
  }
}

function scrollToBottom() {
  messageListRef.value?.scrollToBottom()
}

function updateComposerHeight(height: number) {
  if (Number.isFinite(height) && height > 0) {
    composerHeight.value = Math.ceil(height)
  }
}

function retryQuestion(draft: CopilotRetryDraft) {
  if (draft.sessionId !== activeSessionId.value) return
  retryDraft.value = draft
  input.value = draft.question
}

async function submitClarification(runUuid: string, requestId: string, answer: string) {
  const sessionId = activeSessionId.value
  if (sessionId == null) return
  try {
    const run = await submitCopilotClarification(sessionId, runUuid, requestId, answer)
    applySessionActiveMeta(sessionId, { uuid: run.uuid, status: run.status || 'queued' })
    await copilotStore.syncSession(sessionId, syncHandlers, sessionId, { attachStream: false })
    await copilotStore.startRunStream(
      sessionId,
      run.uuid,
      run.status || 'queued',
      syncHandlers,
      activeSessionId.value,
    )
  } catch (error) {
    clarificationResetToken.value += 1
    if (['SUBSCRIPTION.QUOTA_EXCEEDED', 'SUBSCRIPTION.RECOVERY_ONLY'].includes(resolveErrorCode(error))) {
      presentError(error, { kind: 'mutation', operation: 'copilot-clarify' }, t, t('insight.copilot.clarificationFailed'))
    } else {
      ElMessage.error({ message: apiErrorMessage(error, t('insight.copilot.clarificationFailed')), grouping: true })
    }
  }
}

function attachmentErrorMessage(error: unknown) {
  const fallbackMessage = apiErrorMessage(error, '')
  const diagnostic = String(normalizeThrownError(error).meta?.diagnostic || '')
  // HFL's problem-details handler keeps upstream validation reasons in
  // meta.diagnostic while exposing a generic VALIDATION.FAILED title. Prefer
  // the stable SourceLens reason here so the existing localized copy can be
  // selected without duplicating SourceLens validation rules in HFL.
  const message = [fallbackMessage, diagnostic].find((candidate) =>
    candidate.includes('ATTACHMENT_')
      || candidate.includes('DOCUMENT_ATTACHMENTS_UNSUPPORTED')
      || candidate.includes('does not accept images')
      || candidate.includes('does not accept document'),
  ) || fallbackMessage
  if (message.includes('ATTACHMENT_TOO_LARGE')) {
    return t('insight.copilot.attachmentTooLarge')
  }
  if (message.includes('ATTACHMENT_DIMENSIONS_TOO_LARGE')) {
    return t('insight.copilot.attachmentImageDimensionsTooLarge')
  }
  if (message.includes('ATTACHMENT_ASPECT_UNSUPPORTED')) {
    return t('insight.copilot.attachmentImageAspectUnsupported')
  }
  if (
    message.includes('ATTACHMENT_UNSUPPORTED_TYPE')
    || message.includes('DOCUMENT_ATTACHMENTS_UNSUPPORTED')
  ) {
    return t('insight.copilot.attachmentUnsupported')
  }
  if (message.includes('ATTACHMENT_TOO_MANY')) {
    return t('insight.copilot.attachmentTooMany')
  }
  if (message.includes('does not accept images')) {
    return t('insight.copilot.attachmentModelUnsupported')
  }
  if (message.includes('does not accept document')) {
    return t('insight.copilot.attachmentDocumentUnsupported')
  }
  return message || t('insight.copilot.attachmentUploadFailed')
}

function isDefinitiveRunRejection(error: unknown) {
  const status = Number((error as Partial<ApiError> | null)?.status || 0)
  return status >= 400
    && status < 500
    && ![408, 409, 425, 429].includes(status)
}

function isMissingAttachmentError(error: unknown) {
  const apiError = error as Partial<ApiError> | null
  return [apiError?.errorCode, apiError?.code, apiErrorMessage(error, '')]
    .some((value) => String(value || '').includes('ATTACHMENT_NOT_FOUND'))
}

function revokeComposerAttachment(item: CopilotComposerAttachment) {
  if (item.localUrl) URL.revokeObjectURL(item.localUrl)
}

function revokeComposerAttachments(items: CopilotComposerAttachment[]) {
  for (const item of items) revokeComposerAttachment(item)
}

function clearComposerAttachments({ deleteDocuments }: { deleteDocuments: boolean }) {
  composerLifecycleGeneration += 1
  const current = composerAttachments.value
  composerAttachments.value = []
  for (const item of current) {
    revokeComposerAttachment(item)
    if (
      deleteDocuments
      && item.status === 'ready'
      && item.kind === 'document'
      && activeSessionId.value != null
    ) {
      void deleteCopilotAttachment(
        activeSessionId.value,
        item.uuid,
        item.url,
      ).catch(() => undefined)
    }
  }
}

function removeComposerAttachment(item: CopilotComposerAttachment) {
  composerAttachments.value = composerAttachments.value.filter(
    (candidate) => candidate.key !== item.key,
  )
  revokeComposerAttachment(item)
  if (
    item.status === 'ready'
    && item.kind === 'document'
    && activeSessionId.value != null
  ) {
    void deleteCopilotAttachment(
      activeSessionId.value,
      item.uuid,
      item.url,
    ).catch(() => {
      ElMessage.warning({
        message: t('insight.copilot.attachmentDeleteFailed'),
        grouping: true,
      })
    })
  }
}

async function addComposerAttachments(files: File[]) {
  const sessionId = activeSessionId.value
  if (sessionId == null || composerUnavailable.value) return
  const available = Math.max(0, 4 - composerAttachments.value.length)
  const selected = files.slice(0, available)
  if (files.length > available) {
    ElMessage.warning({
      message: t('insight.copilot.attachmentMaxCount', { max: 4 }),
      grouping: true,
    })
  }
  const drafts = selected.map((file) => {
    const key = uid('attachment')
    const kind = file.type.startsWith('image/') ? 'image' : 'document'
    const draft: CopilotComposerAttachment = {
      key,
      uuid: '',
      kind,
      mime_type: file.type,
      byte_size: file.size,
      original_name: file.name,
      localUrl: kind === 'image' ? URL.createObjectURL(file) : '',
      status: 'uploading',
    }
    return { file, draft }
  })
  composerAttachments.value = [
    ...composerAttachments.value,
    ...drafts.map(({ draft }) => draft),
  ]
  await Promise.all(drafts.map(async ({ file, draft }) => {
    try {
      const uploaded = await uploadCopilotAttachment(sessionId, file)
      const current = composerAttachments.value.find((item) => item.key === draft.key)
      if (!current || activeSessionId.value !== sessionId) {
        revokeComposerAttachment(draft)
        if (uploaded.kind === 'document') {
          void deleteCopilotAttachment(
            sessionId,
            uploaded.uuid,
            uploaded.url,
          ).catch(() => undefined)
        }
        return
      }
      composerAttachments.value = composerAttachments.value.map((item) =>
        item.key === draft.key
          ? {
              ...uploaded,
              key: draft.key,
              localUrl: draft.localUrl,
              status: 'ready',
            }
          : item,
      )
    } catch (error) {
      composerAttachments.value = composerAttachments.value.filter(
        (item) => item.key !== draft.key,
      )
      revokeComposerAttachment(draft)
      ElMessage.error({
        message: attachmentErrorMessage(error),
        grouping: true,
      })
    }
  }))
}

function apiAttachment(item: CopilotComposerAttachment): LensChatAttachment {
  return {
    uuid: item.uuid,
    url: item.url,
    kind: item.kind,
    mime_type: item.mime_type,
    width: item.width,
    height: item.height,
    byte_size: item.byte_size,
    original_name: item.original_name,
    order: item.order,
    expires_at: item.expires_at,
  }
}

async function submitQuestion(
  question: string,
  {
    clearComposer = false,
    attachments = [],
    retryOfRunUuid,
  }: {
    clearComposer?: boolean
    attachments?: CopilotComposerAttachment[]
    retryOfRunUuid?: string
  } = {},
) {
  const text = question.trim()
  const sessionId = activeSessionId.value
  const readyAttachments = attachments.filter((item) => item.status === 'ready')
  if ((!text && !readyAttachments.length) || sessionId == null || submissionBlocked.value) return
  const deepThinkingAtSubmit = deepThinking.value

  const submissionComposerGeneration = composerLifecycleGeneration
  const submissionRetryDraft = retryDraft.value
  const optimisticMessageId = uid('m')
  beginSessionRunSubmission(sessionId)
  const list = [...(messagesBySession.value[sessionId] ?? [])]
  list.push({
    id: optimisticMessageId,
    role: 'user',
    text,
    attachments: readyAttachments.map(apiAttachment),
    createdAt: new Date().toISOString(),
  })
  messagesBySession.value = { ...messagesBySession.value, [sessionId]: list }
  if (clearComposer) {
    input.value = ''
    retryDraft.value = null
  }
  if (readyAttachments.length) {
    const submittedKeys = new Set(readyAttachments.map((item) => item.key))
    composerAttachments.value = composerAttachments.value.filter(
      (item) => !submittedKeys.has(item.key),
    )
  }
  scrollToBottom()

  let runAccepted = false
  let attachmentPreviewsReleased = false
  try {
    const idempotencyKey = uid(`copilot-${sessionId}`)
    const attachmentUuids = readyAttachments.map((item) => item.uuid)
    const run = await createCopilotRun(
      sessionId,
      text,
      idempotencyKey,
      attachmentUuids,
      retryOfRunUuid,
      deepThinkingAtSubmit,
    )
    runAccepted = true
    revokeComposerAttachments(readyAttachments)
    attachmentPreviewsReleased = true
    applySessionActiveMeta(sessionId, {
      uuid: run.uuid,
      status: run.status || 'queued',
    })
    await copilotStore.startRunStream(
      sessionId,
      run.uuid,
      run.status || 'queued',
      syncHandlers,
      activeSessionId.value,
    )
  } catch (err) {
    const definitiveRejection = !runAccepted && isDefinitiveRunRejection(err)
    const missingAttachment = isMissingAttachmentError(err)
    const restoreRejectedRequest = definitiveRejection
      && activeSessionId.value === sessionId
      && !componentUnmounted
      && composerLifecycleGeneration === submissionComposerGeneration
    if (definitiveRejection) {
      clearSessionRunSubmission(sessionId)
      const currentMessages = messagesBySession.value[sessionId] ?? []
      messagesBySession.value = {
        ...messagesBySession.value,
        [sessionId]: currentMessages.filter(
          (item) => item.id !== optimisticMessageId,
        ),
      }
    }
    refreshPollerSessions()
    if (restoreRejectedRequest && clearComposer) {
      input.value = question
      if (
        retryOfRunUuid
        && submissionRetryDraft?.runId === retryOfRunUuid
        && submissionRetryDraft.question === text
      ) {
        retryDraft.value = submissionRetryDraft
      }
    }
    if (
      restoreRejectedRequest
      && readyAttachments.length
      && !missingAttachment
    ) {
      composerAttachments.value = [
        ...composerAttachments.value,
        ...readyAttachments,
      ]
    } else if (!attachmentPreviewsReleased) {
      revokeComposerAttachments(readyAttachments)
      attachmentPreviewsReleased = true
    }
    if (definitiveRejection && !restoreRejectedRequest && !missingAttachment) {
      for (const item of readyAttachments) {
        if (item.kind !== 'document') continue
        void deleteCopilotAttachment(
          sessionId,
          item.uuid,
          item.url,
        ).catch(() => undefined)
      }
    }
    if (['SUBSCRIPTION.QUOTA_EXCEEDED', 'SUBSCRIPTION.RECOVERY_ONLY'].includes(resolveErrorCode(err))) {
      presentError(err, { kind: 'mutation', operation: 'copilot-send' }, t, t('errors.generic.requestFailed'))
    } else {
      const message = apiErrorMessage(err, t('errors.generic.requestFailed'))
      ElMessage.error({ message, grouping: true })
    }
    await copilotStore.syncSession(sessionId, syncHandlers, activeSessionId.value).catch(() => undefined)
  }
}

async function sendMessage() {
  const text = input.value.trim()
  const retryOfRunUuid = (
    retryDraft.value?.sessionId === activeSessionId.value
    && retryDraft.value?.question === text
    && composerAttachments.value.length === 0
  )
    ? retryDraft.value.runId
    : undefined
  await submitQuestion(input.value, {
    clearComposer: true,
    attachments: [...composerAttachments.value],
    retryOfRunUuid,
  })
}

async function stopStreaming() {
  const sessionId = activeSessionId.value
  const stream = activeStream.value
  if (sessionId == null || !stream?.runUuid) {
    copilotStore.detachSessionStream(sessionId ?? -1)
    return
  }
  try {
    await copilotStore.cancelActiveRun(
      sessionId,
      stream.runUuid,
      syncHandlers,
      activeSessionId.value,
    )
  } catch (err) {
    ElMessage.error({ message: apiErrorMessage(err, t('errors.generic.requestFailed')), grouping: true })
  }
}

onMounted(() => {
  componentUnmounted = false
  componentActive = true
  freshnessViewActive.value = true
  void bootstrap()
})

watch(
  [
    freshnessViewActive,
    () => activeSession.value?.id,
    () => activeSession.value?.lifecycle_status,
    () => activeSession.value?.knowledge_source,
    () => activeSession.value?.data_update?.auto_update_enabled !== undefined,
    () => activeSession.value?.data_update?.applied_snapshot_id,
    () => getEffectiveOrgKey(),
    () => currentUser.value?.id,
    freshnessRefresh,
  ],
  ([visible, sessionId, lifecycle, knowledgeSourceId, supported], _, onCleanup) => {
    chatFreshness.value = null
    if (!visible || sessionId == null || knowledgeSourceId == null || lifecycle !== 'ready' || !supported) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    onCleanup(() => {
      disposed = true
      clearTimeout(timer)
    })
    function viewingSameChat() {
      return !disposed && activeSessionId.value === sessionId
        && activeSession.value?.knowledge_source === knowledgeSourceId
    }

    async function refresh() {
      const revision = ++chatDataRevision
      try {
        const update = await fetchCopilotChatDataFreshness(sessionId)
        if (!update || !viewingSameChat()) return
        let snapshotDetails: LensSessionLink | undefined
        if (activeSession.value?.data_update?.applied_snapshot_id !== update.applied_snapshot_id) {
          // A small update can complete between polls. Read the matching Chat
          // once so its time, size and conversion details advance together.
          snapshotDetails = await fetchCopilotSession(sessionId)
          if (!viewingSameChat() || snapshotDetails.knowledge_source !== knowledgeSourceId
            || snapshotDetails.lifecycle_status !== 'ready'
            || snapshotDetails.data_update?.applied_snapshot_id !== update.applied_snapshot_id) return
        }
        applyChatFreshness(sessionId, knowledgeSourceId, update, revision, snapshotDetails)
      } catch {
        // A readiness check must never prevent the user opening the Chat.
      } finally {
        if (!disposed) timer = setTimeout(refresh, 30000)
      }
    }
    void refresh()
  },
)

watch(
  () => route.query.session,
  () => {
    if (bridgeReady.value) void bootstrap()
  },
)

const sharedRunIds = computed(() => {
  const id = activeSessionId.value
  if (id == null) return []
  return sharedRunsBySession.value[id] ?? []
})

function applyShareState(state: { sessionId: number; runUuid: string | null; isShared: boolean; sharedRunUuids?: string[] }) {
  const runs = new Set(state.sharedRunUuids ?? sharedRunsBySession.value[state.sessionId] ?? [])
  if (state.runUuid) {
    if (state.isShared) runs.add(state.runUuid)
    else runs.delete(state.runUuid)
  }
  sharedRunsBySession.value = {
    ...sharedRunsBySession.value,
    [state.sessionId]: [...runs],
  }
}

async function refreshSharedRun(sessionId: number) {
  try {
    const candidate = await fetchCopilotShareCandidate(sessionId)
    if (!candidate || activeSessionId.value !== sessionId) return
    applyShareState({
      sessionId,
      runUuid: candidate.share?.run_uuid || null,
      isShared: Boolean(candidate.share),
      sharedRunUuids: candidate.shared_run_uuids,
    })
  } catch {
    // Sharing state is decorative; the thread stays usable if SourceLens is unavailable.
  }
}

watch(
  [() => activeSessionId.value, () => activeSession.value?.analysis_mode],
  ([sessionId]) => {
    retryDraft.value = null
    if (typeof sessionId !== 'number') return
    void refreshSharedRun(sessionId)
  },
)

onActivated(() => {
  componentUnmounted = false
  componentActive = true
  freshnessViewActive.value = true
  if (bridgeReady.value) {
    copilotStore.startBackgroundPoller(syncHandlers, () => activeSessionId.value)
    const id = activeSessionId.value
    if (id != null) {
      void copilotStore.syncSession(id, syncHandlers, id, { attachStream: true })
    }
    for (const session of sessions.value) {
      if (sessionNeedsLifecyclePolling(session)) {
        void pollSessionLifecycle(session.id)
      }
      if (['pending', 'running'].includes(session.data_update?.status || '') && session.knowledge_source != null) {
        void pollChatDataUpdate(session.knowledge_source)
      }
    }
  }
})

onDeactivated(() => {
  componentActive = false
  freshnessViewActive.value = false
  dataUpdateEpoch += 1
  lifecyclePollingEpoch += 1
  clearComposerAttachments({ deleteDocuments: true })
  copilotStore.detachSessionStream(activeSessionId.value ?? -1)
})

onUnmounted(() => {
  componentUnmounted = true
  dataUpdateEpoch += 1
  componentActive = false
  freshnessViewActive.value = false
  lifecyclePollingEpoch += 1
  clearComposerAttachments({ deleteDocuments: true })
  copilotStore.teardown()
})
</script>

<template>
  <div class="copilot-root">
    <CopilotSessionSidebar
      v-if="!isPhone"
      :can-create-chat="canUseChat"
      :sessions="sidebarSessions"
      :active-id="activeSessionId"
      :loading="loading"
      :pending-notifications="copilotStore.pendingNotifications.value"
      :new-from-id="reuseSubmittingId"
      @select="selectSession"
      @share="shareSession"
      @delete="deleteSession"
      @rename="renameSession"
      @retry="retryProvision"
      @new-from="newChatFromSession"
      @update-data="openChatDataUpdate"
      @pin="setSessionPinned"
      @new-chat="openNewChatFlow"
    />

    <ElDrawer
      v-else
      v-model="mobileSessionsOpen"
      class="copilot-session-drawer"
      direction="ltr"
      size="min(88vw, 360px)"
      :title="t('insight.copilot.sessions')"
      append-to-body
    >
      <CopilotSessionSidebar
        :can-create-chat="canUseChat"
        :sessions="sidebarSessions"
        :active-id="activeSessionId"
        :loading="loading"
        :pending-notifications="copilotStore.pendingNotifications.value"
        :new-from-id="reuseSubmittingId"
        @select="selectSession($event); mobileSessionsOpen = false"
        @share="shareSession"
        @delete="deleteSession"
        @rename="renameSession"
        @retry="retryProvision"
        @new-from="newChatFromSession"
        @update-data="openChatDataUpdate"
        @pin="setSessionPinned"
        @new-chat="mobileSessionsOpen = false; openNewChatFlow()"
      />
    </ElDrawer>

    <div class="copilot-main flex min-h-0 min-w-0 flex-1 flex-col bg-[var(--color-card-bg)]">
      <div class="copilot-mobile-navigation">
        <button
          type="button"
          :aria-label="t('insight.copilot.sessions')"
          @click="mobileSessionsOpen = true"
        >
          <Menu
            :size="20"
            aria-hidden="true"
          />
          <span>{{ t('insight.copilot.sessions') }}</span>
        </button>
      </div>
      <template v-if="showActiveChat">
        <CopilotContextBar
          v-if="activeSession"
          :session="activeSession"
          @edit-settings="openChatSettings"
        />
        <p
          v-if="['failed', 'abandoned'].includes(activeSession?.data_update?.status || '')"
          class="chat-data-update-note"
          role="status"
        >
          {{ dataUpdateQuotaNotice ?? t('insight.copilot.dataUpdateFailedNotice') }}
          <template v-if="!dataUpdateQuotaNotice && activeSession?.data_update?.error">
            {{ activeSession.data_update.error }}
          </template>
          <button
            v-if="canUseChat && activeSession?.lifecycle_status === 'ready' && activeSession.knowledge_source != null"
            type="button"
            class="ml-2 underline"
            @click="openChatDataUpdate(activeSession)"
          >
            {{ t(activeSession.data_update?.status === 'failed'
              ? 'insight.copilot.retryDataUpdate' : 'insight.copilot.updateChatData') }}
          </button>
        </p>
        <p
          v-else-if="activeSession?.data_update?.status === 'running'"
          class="chat-data-update-note"
          role="status"
        >
          {{ dataUpdatePhaseLabel }}
          <template v-if="activeFreshness?.target_snapshot_at">
            · {{ t('insight.copilot.dataUpdateTargetAt', { time: formatLocalDateTime(activeFreshness.target_snapshot_at) }) }}
          </template>
          · {{ t('insight.copilot.dataUpdateConsistency') }}
        </p>
        <p
          v-else-if="activeSession?.data_update?.status === 'pending' || automaticUpdateWaiting"
          class="chat-data-update-note"
          role="status"
        >
          {{ t('insight.copilot.dataUpdateWaiting') }}
        </p>
        <p
          v-else-if="activeSession?.data_update?.auto_update_error"
          class="chat-data-update-note"
          role="status"
        >
          {{ t('insight.copilot.autoUpdatePaused') }} {{ activeSession.data_update.auto_update_error }}
        </p>
        <p
          v-else-if="activeFreshness?.newer_snapshot_available && activeSession"
          class="chat-data-update-note"
          role="status"
        >
          {{ t('insight.copilot.newerSnapshotAvailable') }}
          <button
            v-if="canUseChat"
            type="button"
            class="ml-2 underline"
            @click="openChatDataUpdate(activeSession)"
          >
            {{ t('insight.copilot.updateChatData') }}
          </button>
        </p>

        <CopilotLifecycleState
          v-if="activeSession && activeSession.lifecycle_status !== 'ready'"
          :session="activeSession"
          @retry="retryActiveSession"
          @delete="deleteActiveSession"
          @force-delete="forceDeleteActiveSession"
        />

        <div
          v-if="activeSession?.lifecycle_status === 'ready'"
          class="copilot-chat-stage flex min-h-0 flex-1 flex-col overflow-hidden"
          :style="{ '--copilot-composer-height': `${composerHeight}px` }"
        >
          <CopilotMessageList
            :key="activeSessionId"
            ref="messageListRef"
            :session-id="activeSessionId ?? 0"
            :messages="activeMessages"
            :show-citations="showCitations"
            :streaming="showLiveStream"
            :streaming-content="activeStream?.partialAnswer ?? ''"
            :streaming-thinking="activeStream?.thinkingSteps ?? []"
            :streaming-elapsed-seconds="activeStream?.thinkingElapsedSeconds ?? 0"
            :streaming-run-status="activeStream?.runStatus ?? null"
            :streaming-queue-position="activeStream?.queuePosition ?? null"
            :streaming-resume-by="activeStream?.resumeBy ?? null"
            :stream-error="activeStream?.streamError ?? ''"
            :bubble-tag="bubbleTag"
            :starter-disabled="submissionBlocked"
            :clarification-reset-token="clarificationResetToken"
            :shared-run-ids="sharedRunIds"
            @retry-question="retryQuestion"
            @feedback-updated="applyFeedbackUpdate"
            @clarification-submitted="submitClarification"
            @share-answer="shareActiveAnswer"
          />

          <CopilotComposer
            v-model="input"
            v-model:show-citations="showCitations"
            :attachments="composerAttachments"
            :sending="runInProgress"
            :can-stop="runCanStop"
            :disabled="composerUnavailable"
            :supports-images="supportsImageAttachments"
            :supports-documents="supportsDocumentAttachments"
            :deep-thinking="deepThinking"
            @update:deep-thinking="deepThinking = $event"
            @send="sendMessage"
            @stop="stopStreaming"
            @attach="addComposerAttachments"
            @remove-attachment="removeComposerAttachment"
            @resize="updateComposerHeight"
          />
        </div>
      </template>

      <CopilotEmptyState
        v-else
        :can-create-chat="canUseChat"
        :phase="emptyPhase"
        :readiness="copilotReadiness"
        @retry="bootstrap"
        @new-chat="openNewChatFlow"
      />
    </div>
    <DangerConfirmDialog
      v-model="deleteOpen"
      :title="t(
        deleteMode === 'force'
          ? 'insight.copilot.forceDeleteConfirm'
          : 'insight.copilot.deleteConfirm',
        { name: deleteTarget?.title || t('insight.copilot.newChatTitle') },
      )"
      :message="deleteMode === 'force'
        ? t('insight.copilot.forceDeleteConfirmMessage')
        : t('insight.copilot.deleteConfirmMessage')"
      confirm-mode="keyword"
      :confirmation-context="`${deleteTarget?.id ?? ''}:${deleteMode}`"
      :confirm-keyword="deleteMode === 'force' ? 'FORCE DELETE' : 'DELETE'"
      :confirm-keyword-placeholder="deleteMode === 'force' ? 'FORCE DELETE' : 'DELETE'"
      :confirm-keyword-hint="t('common.dangerConfirmKeywordHint', { keyword: deleteMode === 'force' ? 'FORCE DELETE' : 'DELETE' })"
      :cancel-text="t('insight.copilot.btnCancel')"
      :confirm-text="deleteMode === 'force'
        ? t('insight.copilot.forceDelete')
        : t('insight.copilot.deleteSession')"
      :loading="deleteLoading"
      @confirm="confirmDeleteSession"
      @cancel="deleteTarget = null"
    />
    <CopilotShareDialog
      v-model="shareOpen"
      :session="shareTarget"
      :run-uuid="shareTargetRunUuid"
      @share-state="applyShareState"
      @closed="shareTarget = null"
    />
    <CopilotChatSettingsDialog
      v-model="chatSettingsOpen"
      :session="activeSession"
      @execution-saved="applyExecutionSettings"
      @data-settings-saved="onChatDataSettingsSaved"
    />
    <CopilotDataUpdateDialog
      v-model="dataUpdateOpen"
      :session="dataUpdateTarget"
      :shared-count="sessions.filter((row) => row.knowledge_source != null && row.knowledge_source === dataUpdateTarget?.knowledge_source).length"
      @saved="onChatDataUpdateSaved"
    />
  </div>
</template>

<style scoped>
.chat-data-update-note {
  margin: 0;
  padding: 8px 16px;
  color: var(--color-text-secondary);
  background: var(--color-warning-bg, rgba(245, 158, 11, 0.1));
  font-size: 13px;
}

.copilot-root {
  display: flex;
  flex-direction: row;
  align-items: stretch;
  width: 100%;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.copilot-main {
  min-height: 0;
}

.copilot-chat-stage {
  position: relative;
  isolation: isolate;
}

.copilot-chat-stage :deep(.copilot-thread) {
  padding-bottom: calc(var(--copilot-composer-height, 176px) + 24px);
}

.copilot-chat-stage :deep(.scroll-to-latest) {
  bottom: calc(var(--copilot-composer-height, 176px) + 12px);
}

.copilot-mobile-navigation {
  display: none;
}

@media (max-width: 767.98px) {
  .copilot-chat-stage :deep(.scroll-to-latest) {
    bottom: calc(var(--copilot-composer-height, 160px) + 8px);
  }

  .copilot-mobile-navigation {
    display: flex;
    min-height: 52px;
    flex: 0 0 auto;
    align-items: center;
    padding: 4px 10px;
    border-bottom: 1px solid var(--color-border-light);
    background: var(--color-card-bg);
  }

  .copilot-mobile-navigation button {
    display: inline-flex;
    min-height: 44px;
    align-items: center;
    gap: 8px;
    padding: 0 12px;
    border: 0;
    border-radius: 9px;
    background: var(--el-fill-color-light);
    color: var(--color-text-title);
    font: inherit;
    font-weight: 600;
  }
}

:global(.copilot-session-drawer .el-drawer__body) {
  padding: 0 !important;
}

:global(.copilot-session-drawer .copilot-aside) {
  width: 100%;
  height: 100%;
  border-right: 0;
}
</style>
