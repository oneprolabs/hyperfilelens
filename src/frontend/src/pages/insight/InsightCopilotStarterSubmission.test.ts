// @vitest-environment jsdom

import { flushPromises, mount } from '@vue/test-utils'
import { ElMessage } from 'element-plus'
import { createI18n } from 'vue-i18n'
import { defineComponent, nextTick, ref, type Component, type Plugin } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../locales/en'
import InsightCopilot from './InsightCopilot.vue'
import CopilotComposer from './copilot/CopilotComposer.vue'
import CopilotMessageList from './copilot/CopilotMessageList.vue'
import { CHAT_PREFERENCES_KEY } from './copilot/useChatComposerPreferences'
import { fetchCopilotReadiness, listCopilotGatewayOptions, type LensChatDataFreshness } from '../../lib/lensApi'

const canUseChat = ref(true)
const visibilityRestores: Array<() => void> = []
function mockVisibility(value: DocumentVisibilityState) {
  const spy = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(value)
  visibilityRestores.push(() => spy.mockRestore())
  return spy
}
const mocks = vi.hoisted(() => ({
  createCopilotRun: vi.fn(),
  createCopilotSessionFromExisting: vi.fn(),
  routerReplace: vi.fn(),
  routerPush: vi.fn(),
  deleteCopilotAttachment: vi.fn(),
  forceDeleteCopilotSession: vi.fn(),
  fetchCopilotChatDataFreshness: vi.fn(),
  fetchCopilotSession: vi.fn(),
  listCopilotAssistants: vi.fn(),
  listCopilotSessions: vi.fn(),
  syncCopilotSession: vi.fn(),
  streamCopilotRun: vi.fn(),
  markCopilotSessionViewed: vi.fn(),
  uploadCopilotAttachment: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/insight/copilot', query: {} }),
  useRouter: () => ({ push: mocks.routerPush, replace: mocks.routerReplace }),
}))

vi.mock('../../composables/useTenantPermissions', () => ({
  useTenantPermissions: () => ({
    has: (key: string) => key !== 'insights.chats.use' || canUseChat.value,
  }),
}))

vi.mock('../../composables/useResponsiveLayout', () => ({
  useResponsiveLayout: () => ({ isPhone: ref(false) }),
}))

vi.mock('../../composables/useAuth', () => ({
  currentUser: ref({ id: 7, username: 'copilot-user', email: 'copilot@example.com' }),
  getEffectiveOrgKey: () => 'org-a',
}))

vi.mock('../../lib/lensApi', () => ({
  cancelCopilotRun: vi.fn(),
  createCopilotRun: mocks.createCopilotRun,
  createCopilotSessionFromExisting: mocks.createCopilotSessionFromExisting,
  deleteCopilotAttachment: mocks.deleteCopilotAttachment,
  deleteCopilotSession: vi.fn(),
  forceDeleteCopilotSession: mocks.forceDeleteCopilotSession,
  fetchCopilotChatDataFreshness: mocks.fetchCopilotChatDataFreshness,
  fetchCopilotSession: mocks.fetchCopilotSession,
  fetchCopilotReadiness: vi.fn().mockResolvedValue({
    default_agent_model_ref: 'agent-model',
    default_multimodal_model_ref: null,
    active_models: [],
  }),
  fetchLensHealth: vi.fn().mockResolvedValue({
    app: 'lens-bridge',
    status: 'ok',
    lens: { configured: true, reachable: true, authenticated: true },
  }),
  listCopilotAssistants: mocks.listCopilotAssistants,
  listCopilotGatewayOptions: vi.fn().mockResolvedValue([]),
  listCopilotSessions: mocks.listCopilotSessions,
  listKnowledgeSources: vi.fn().mockResolvedValue([]),
  listLensGateways: vi.fn().mockResolvedValue([]),
  markCopilotSessionViewed: mocks.markCopilotSessionViewed,
  pinCopilotSession: vi.fn(),
  renameCopilotSession: vi.fn(),
  retryCopilotSession: vi.fn(),
  streamCopilotRun: mocks.streamCopilotRun,
  syncCopilotSession: mocks.syncCopilotSession,
  unpinCopilotSession: vi.fn(),
  uploadCopilotAttachment: mocks.uploadCopilotAttachment,
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, reject, resolve }
}

const SimpleStub = defineComponent({ template: '<div />' })
const DeleteTriggerSidebar = defineComponent({
  props: {
    sessions: { type: Array, default: () => [] },
  },
  emits: ['delete'],
  template: '<button class="delete-chat-trigger" @click="$emit(\'delete\', sessions[0])">Delete</button>',
})
const NewFromTriggerSidebar = defineComponent({
  props: {
    sessions: { type: Array, default: () => [] },
  },
  emits: ['newFrom'],
  template: '<button class="new-from-trigger" @click="$emit(\'newFrom\', sessions[0])">New From</button>',
})
const UnreadProbeSidebar = defineComponent({
  props: { sessions: { type: Array, default: () => [] } },
  emits: ['select'],
  template: '<aside><button v-for="row in sessions" :key="row.id" :data-session="row.id" :data-unread="Boolean(row.has_unread)" @click="$emit(\'select\', row.id)">{{ row.title }}</button></aside>',
})
const DangerConfirmDialogStub = defineComponent({
  props: {
    modelValue: Boolean,
    title: String,
    message: String,
    items: Array,
    cancelText: String,
    confirmText: String,
    confirmMode: String,
    confirmKeyword: String,
    confirmationContext: String,
  },
  emits: ['update:modelValue', 'confirm', 'cancel'],
  template: '<section v-if="modelValue" class="delete-chat-dialog">{{ title }} {{ message }} {{ cancelText }} {{ confirmText }}</section>',
})
const ForceDeleteLifecycle = defineComponent({
  props: { session: { type: Object, required: true } },
  emits: ['forceDelete'],
  template: '<button class="force-delete-trigger" @click="$emit(\'forceDelete\')">Force Delete</button>',
})

const ShareDialogStub = defineComponent({
  props: ['modelValue', 'session', 'runUuid'],
  emits: ['shareState'],
  template: '<aside class="share-dialog-stub" />',
})

const ChatSettingsDialogStub = defineComponent({
  emits: ['executionSaved', 'dataSettingsSaved'],
  template: '<div />',
})
const ChatDataProbeSidebar = defineComponent({
  props: { sessions: { type: Array, default: () => [] } },
  template: `
    <div v-for="row in sessions" :key="row.id" :data-chat-id="row.id"
      :data-auto="row.data_update?.auto_update_enabled"
      :data-status="row.data_update?.status"
      :data-snapshot="row.snapshot_created_at"
      :data-context-snapshot="row.data_context?.backup_source_snapshot_id"
      :data-size="row.snapshot_size_bytes"
      :data-converted="row.document_conversion?.counts?.success"
      :data-analysis-type="row.analysis_type" />
  `,
})

function sessionRow(
  activeRun: { uuid: string; status: string } | null = null,
  lifecycleStatus = 'ready',
  id = 444,
  createdAt = '2026-08-11T08:00:00Z',
) {
  return {
    id,
    title: 'Chat',
    lifecycle_status: lifecycleStatus,
    status: 'active',
    knowledge_source: lifecycleStatus === 'ready' ? 12 : null,
    sl_session_uuid: `session-${id}`,
    sl_assistant_uuid: 'assistant-1',
    last_message_at: null,
    last_assistant_message_at: null,
    last_viewed_at: null,
    has_unread: false,
    active_run_uuid: activeRun?.uuid ?? null,
    active_run_status: activeRun?.status ?? '',
    created_at: createdAt,
    updated_at: createdAt,
  }
}

function mountCopilot(
  i18n: Plugin,
  sessionSidebar: Component = SimpleStub,
  dangerConfirmDialog: Component = SimpleStub,
  lifecycleState: Component = SimpleStub,
) {
  return mount(InsightCopilot, {
    global: {
      plugins: [i18n],
      stubs: {
        CopilotSessionSidebar: sessionSidebar,
        CopilotContextBar: SimpleStub,
        CopilotLifecycleState: lifecycleState,
        CopilotEmptyState: SimpleStub,
        CopilotShareDialog: ShareDialogStub,
        CopilotDataUpdateDialog: SimpleStub,
        CopilotChatSettingsDialog: ChatSettingsDialogStub,
        DangerConfirmDialog: dangerConfirmDialog,
        ElDrawer: SimpleStub,
        ElImage: SimpleStub,
      },
    },
  })
}

describe('InsightCopilot question submission', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.removeItem(CHAT_PREFERENCES_KEY)
    canUseChat.value = true
    mocks.routerReplace.mockResolvedValue(undefined)
    mocks.listCopilotSessions.mockResolvedValue([sessionRow()])
    mocks.fetchCopilotChatDataFreshness.mockReset().mockResolvedValue(null)
    mocks.fetchCopilotSession.mockReset()
    mocks.listCopilotAssistants.mockResolvedValue([{
      uuid: 'assistant-1',
      name: 'Backup Assistant',
      slug: 'backup-assistant',
      status: 'active',
      selected_task: 'backup_qa',
      agent_model_ref: 'agent-model',
      multimodal_model_ref: null,
      supports_document_attachments: true,
    }])
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444,
      messages: [],
      active_run: null,
      run_outcomes: [],
    })
    mocks.markCopilotSessionViewed.mockResolvedValue({
      id: 444,
      last_viewed_at: '2026-08-11T08:01:00Z',
    })
    mocks.streamCopilotRun.mockResolvedValue(undefined)
    mocks.forceDeleteCopilotSession.mockResolvedValue({
      ...sessionRow(null, 'deleting'),
      cleanup_intent: 'delete_session',
      cleanup_status: 'pending',
    })
    mocks.deleteCopilotAttachment.mockResolvedValue(undefined)
    mocks.uploadCopilotAttachment.mockResolvedValue({
      uuid: '00000000-0000-4000-8000-000000000001',
      url: '/api/v1/lens/copilot/sessions/444/attachments/document/?token=signed',
      kind: 'document',
      mime_type: 'application/pdf',
      original_name: 'report.pdf',
      byte_size: 3,
    })
  })

  afterEach(() => {
    visibilityRestores.splice(0).forEach(restore => restore())
    vi.useRealTimers()
    localStorage.removeItem(CHAT_PREFERENCES_KEY)
  })

  it('keeps saved Chat data settings when an older list poll returns late', async () => {
    vi.useFakeTimers()
    const oldSnapshot = '2026-08-11T08:00:00Z'
    const oldRow = {
      ...sessionRow(),
      snapshot_created_at: oldSnapshot,
      data_update: {
        status: 'pending', phase: 'validate', applied_snapshot_id: 10, target_snapshot_id: 11,
        error: '', auto_update_enabled: true,
      },
    }
    const polled = deferred<Array<typeof oldRow>>()
    mocks.listCopilotSessions.mockResolvedValue([oldRow]).mockResolvedValueOnce([oldRow])
      .mockImplementationOnce(() => polled.promise)
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, ChatDataProbeSidebar)
    try {
      await flushPromises()
      await vi.advanceTimersByTimeAsync(5000)
      expect(mocks.listCopilotSessions).toHaveBeenCalledTimes(2)

      const saved: LensChatDataFreshness = {
        ...oldRow.data_update, status: 'idle', phase: '', target_snapshot_id: null,
        auto_update_enabled: false, applied_snapshot_at: oldSnapshot,
        target_snapshot_at: null, newer_snapshot_available: false, shared_chat_count: 1,
      }
      wrapper.getComponent(ChatSettingsDialogStub).vm.$emit('dataSettingsSaved', 444, 12, saved)
      await nextTick()
      const probe = wrapper.get('[data-chat-id="444"]')
      expect(probe.attributes('data-auto')).toBe('false')

      polled.resolve([oldRow])
      await flushPromises()
      expect(probe.attributes('data-auto')).toBe('false')
      expect(probe.attributes('data-status')).toBe('idle')
      expect(probe.attributes('data-snapshot')).toBe(oldSnapshot)
    } finally {
      wrapper.unmount()
    }
  })

  it('refreshes all snapshot details when automatic completion is first seen by freshness', async () => {
    const before = {
      ...sessionRow(),
      analysis_type: 'knowledge_qa',
      snapshot_created_at: '2026-08-11T08:00:00Z',
      snapshot_size_bytes: 10,
      data_context: { backup_source_snapshot_id: 10 },
      document_conversion: { counts: { success: 1 } },
      data_update: {
        status: 'idle', phase: '', applied_snapshot_id: 10, target_snapshot_id: null,
        error: '', auto_update_enabled: true,
      },
    }
    const completed = {
      ...before,
      snapshot_created_at: '2026-08-12T08:00:00Z',
      snapshot_size_bytes: 20,
      data_context: { backup_source_snapshot_id: 11 },
      document_conversion: { counts: { success: 2 } },
      data_update: { ...before.data_update, status: 'complete', phase: 'complete', applied_snapshot_id: 11 },
    }
    const detail = deferred<typeof completed>()
    mocks.listCopilotSessions.mockResolvedValue([before])
    mocks.fetchCopilotChatDataFreshness.mockResolvedValueOnce({
      ...completed.data_update, applied_snapshot_at: completed.snapshot_created_at,
      target_snapshot_at: null, newer_snapshot_available: false, shared_chat_count: 1,
    })
    mocks.fetchCopilotSession.mockReturnValueOnce(detail.promise)
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, ChatDataProbeSidebar)
    try {
      await flushPromises()
      expect(mocks.fetchCopilotSession).toHaveBeenCalledExactlyOnceWith(444)
      const probe = wrapper.get('[data-chat-id="444"]')
      expect(probe.attributes('data-snapshot')).toBe(before.snapshot_created_at)
      expect(probe.attributes('data-size')).toBe('10')

      detail.resolve(completed)
      await flushPromises()
      expect(probe.attributes('data-status')).toBe('complete')
      expect(probe.attributes('data-snapshot')).toBe(completed.snapshot_created_at)
      expect(probe.attributes('data-size')).toBe('20')
      expect(probe.attributes('data-converted')).toBe('2')
      expect(probe.attributes('data-context-snapshot')).toBe('11')
      expect(mocks.listCopilotSessions).toHaveBeenCalledOnce()

      // The response to an earlier Analysis Settings save still contains the
      // old snapshot, but only the execution fields belong to that response.
      wrapper.getComponent(ChatSettingsDialogStub).vm.$emit('executionSaved', {
        ...before,
        analysis_type: 'code_analysis',
      })
      await nextTick()
      expect(probe.attributes('data-analysis-type')).toBe('code_analysis')
      expect(probe.attributes('data-status')).toBe('complete')
      expect(probe.attributes('data-snapshot')).toBe(completed.snapshot_created_at)
      expect(probe.attributes('data-size')).toBe('20')
    } finally {
      wrapper.unmount()
    }
  })

  it('ignores earlier Chat freshness after a newer list poll applies a terminal state', async () => {
    vi.useFakeTimers()
    const snapshot = '2026-08-11T08:00:00Z'
    const oldRow = {
      ...sessionRow(),
      snapshot_created_at: snapshot,
      data_update: {
        status: 'running', phase: 'convert', applied_snapshot_id: 10, target_snapshot_id: 11,
        error: '', auto_update_enabled: true,
      },
    }
    const freshness = deferred<LensChatDataFreshness>()
    mocks.fetchCopilotChatDataFreshness.mockReturnValueOnce(freshness.promise)
    mocks.listCopilotSessions.mockResolvedValue([{
      ...oldRow, data_update: { ...oldRow.data_update, status: 'failed' },
    }]).mockResolvedValueOnce([oldRow])
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, ChatDataProbeSidebar)
    try {
      await flushPromises()
      expect(mocks.fetchCopilotChatDataFreshness).toHaveBeenCalledOnce()
      await vi.advanceTimersByTimeAsync(5000)
      const probe = wrapper.get('[data-chat-id="444"]')
      expect(probe.attributes('data-status')).toBe('failed')

      freshness.resolve({
        ...oldRow.data_update, applied_snapshot_at: snapshot, target_snapshot_at: null,
        newer_snapshot_available: false, shared_chat_count: 1,
      })
      await flushPromises()
      expect(probe.attributes('data-status')).toBe('failed')
    } finally {
      wrapper.unmount()
    }
  })

  it('does not request creation-only catalogs or navigate to New Chat for a read-only empty history', async () => {
    canUseChat.value = false
    mocks.listCopilotSessions.mockResolvedValue([])
    const sidebar = defineComponent({
      emits: ['newChat'],
      template: '<button class="new-chat-trigger" @click="$emit(\'newChat\')">New Chat</button>',
    })
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, sidebar)
    await flushPromises()
    expect(mocks.listCopilotSessions).toHaveBeenCalledOnce()
    expect(fetchCopilotReadiness).not.toHaveBeenCalled()
    expect(listCopilotGatewayOptions).not.toHaveBeenCalled()
    expect(mocks.listCopilotAssistants).not.toHaveBeenCalled()
    await wrapper.get('.new-chat-trigger').trigger('click')
    expect(mocks.routerPush).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps existing history read-only and refuses New Chat From even if a stale UI emits it', async () => {
    canUseChat.value = false
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, NewFromTriggerSidebar)
    await flushPromises()
    expect(wrapper.findComponent(CopilotComposer).props('disabled')).toBe(true)
    expect(mocks.markCopilotSessionViewed).not.toHaveBeenCalled()
    await wrapper.get('.new-from-trigger').trigger('click')
    expect(mocks.createCopilotSessionFromExisting).not.toHaveBeenCalled()
    expect(mocks.listCopilotAssistants).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('clears an initially unread Chat locally without sending a viewed mutation', async () => {
    canUseChat.value = false
    mockVisibility('visible')
    const replyAt = '2026-10-21T01:00:00.000001Z'
    mocks.listCopilotSessions.mockResolvedValue([{
      ...sessionRow(), has_unread: true, last_assistant_message_at: replyAt,
    }])
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444, messages: [], active_run: null, run_outcomes: [],
      has_unread: true, last_assistant_message_at: replyAt,
    })
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, UnreadProbeSidebar)
    await flushPromises()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('false')
    expect(mocks.markCopilotSessionViewed).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps known replies read after list refresh, but does not hide new offscreen replies', async () => {
    canUseChat.value = false
    mockVisibility('visible')
    const originalReplyAt = '2026-10-21T01:00:00.000001Z'
    const newReplyAt = '2026-10-21T01:00:00.000002Z'
    const replies = new Map([[444, originalReplyAt], [445, originalReplyAt]])
    mocks.listCopilotSessions.mockResolvedValue([
      { ...sessionRow(), has_unread: true, last_assistant_message_at: originalReplyAt },
      { ...sessionRow(null, 'ready', 445, '2026-08-10T08:00:00Z'), last_assistant_message_at: originalReplyAt },
    ])
    mocks.syncCopilotSession.mockImplementation(async (id: number) => ({
      session_id: id, messages: [], active_run: null, run_outcomes: [],
      has_unread: true, last_assistant_message_at: replies.get(id),
    }))
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, UnreadProbeSidebar)
    const page = wrapper.vm as unknown as {
      bootstrap(): Promise<void>
      applySessionSyncMeta(id: number, payload: { has_unread: boolean; last_assistant_message_at: string }): void
    }
    await flushPromises()
    await wrapper.get('[data-session="445"]').trigger('click')
    await flushPromises()
    await page.bootstrap()
    await flushPromises()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('false')
    replies.set(444, newReplyAt)
    page.applySessionSyncMeta(444, { has_unread: true, last_assistant_message_at: newReplyAt })
    await nextTick()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('true')
    await wrapper.get('[data-session="444"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('false')
    expect(mocks.markCopilotSessionViewed).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('does not mark a newly synchronized reply read while the document is hidden', async () => {
    canUseChat.value = false
    const visibility = mockVisibility('visible')
    const originalReplyAt = '2026-10-21T01:00:00Z'
    const newReplyAt = '2026-10-21T01:00:01Z'
    mocks.listCopilotSessions.mockResolvedValue([{
      ...sessionRow(), has_unread: true, last_assistant_message_at: originalReplyAt,
    }])
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444, messages: [], active_run: null, run_outcomes: [],
      has_unread: true, last_assistant_message_at: originalReplyAt,
    })
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, UnreadProbeSidebar)
    await flushPromises()
    const page = wrapper.vm as unknown as {
      applySessionSyncMeta(id: number, payload: { has_unread: boolean; last_assistant_message_at: string }): void
    }
    visibility.mockReturnValue('hidden')
    page.applySessionSyncMeta(444, { has_unread: true, last_assistant_message_at: newReplyAt })
    await nextTick()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('true')
    visibility.mockReturnValue('visible')
    page.applySessionSyncMeta(444, { has_unread: true, last_assistant_message_at: newReplyAt })
    await nextTick()
    expect(wrapper.get('[data-session="444"]').attributes('data-unread')).toBe('false')
    expect(mocks.markCopilotSessionViewed).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('passes the clicked answer Run to the dialog and retains other shared answer states', async () => {
    const i18n = createI18n({
      legacy: false, locale: 'en', messages: { en },
      missingWarn: false, fallbackWarn: false,
    })
    const sidebar = defineComponent({
      props: ['sessions'],
      emits: ['share'],
      template: '<button class="session-share" @click="$emit(\'share\', sessions[0])">Share Chat</button>',
    })
    const wrapper = mountCopilot(i18n, sidebar)
    await flushPromises()
    const messages = wrapper.findComponent(CopilotMessageList)
    messages.vm.$emit('shareAnswer', {
      id: 'older-answer', role: 'assistant', runId: 'older-run',
      text: 'Older answer', completedAt: '2026-10-08T07:00:00Z',
    })
    await nextTick()
    const dialog = wrapper.findComponent(ShareDialogStub)
    expect(dialog.props('runUuid')).toBe('older-run')
    expect(dialog.props('session').id).toBe(444)
    dialog.vm.$emit('shareState', {
      sessionId: 444, runUuid: 'older-run', isShared: true,
    })
    dialog.vm.$emit('shareState', {
      sessionId: 444, runUuid: 'newer-run', isShared: true,
    })
    await nextTick()
    expect(messages.props('sharedRunIds')).toEqual(['older-run', 'newer-run'])
    dialog.vm.$emit('shareState', {
      sessionId: 444, runUuid: 'older-run', isShared: false,
    })
    await nextTick()
    expect(messages.props('sharedRunIds')).toEqual(['newer-run'])
    await wrapper.get('.session-share').trigger('click')
    await flushPromises()
    await vi.waitFor(() => expect(dialog.props('runUuid')).toBeNull(), { timeout: 5000 })
    expect(dialog.props('session').id).toBe(444)
    wrapper.unmount()
  })

  it('matches SourceLens defaults for a new standard Chat: citations on and deep thinking off', async () => {
    mocks.listCopilotSessions.mockResolvedValue([{ ...sessionRow(), analysis_mode: 'standard' }])
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    expect(wrapper.getComponent(CopilotComposer).props('deepThinking')).toBe(false)
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('false')
    expect(wrapper.get('.copilot-citations-toggle').attributes('aria-pressed')).toBe('true')
    expect(wrapper.getComponent(CopilotMessageList).props('showCitations')).toBe(true)
    expect(mocks.createCopilotRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps both choices independent across Chat switches and restores them after remounting', async () => {
    mocks.listCopilotSessions.mockResolvedValue([
      sessionRow(null, 'ready', 444, '2026-08-11T08:00:00Z'),
      sessionRow(null, 'ready', 445, '2026-08-11T07:00:00Z'),
    ])
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, UnreadProbeSidebar)
    await flushPromises()
    const list = wrapper.getComponent(CopilotMessageList)
    expect(list.props('showCitations')).toBe(true)

    await wrapper.get('.copilot-citations-toggle').trigger('click')
    await wrapper.get('.deep-thinking-toggle').trigger('click')
    expect(list.props('showCitations')).toBe(false)
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('true')
    expect(JSON.parse(localStorage.getItem(CHAT_PREFERENCES_KEY)!)).toEqual([
      expect.objectContaining({ userId: 7, orgKey: 'org-a', chatId: 444, showCitations: false, deepThinking: true }),
    ])
    await wrapper.get('[data-session="445"]').trigger('click')
    await flushPromises()
    expect(wrapper.getComponent(CopilotMessageList).props('showCitations')).toBe(true)
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('false')
    await wrapper.get('[data-session="444"]').trigger('click')
    await flushPromises()
    expect(wrapper.getComponent(CopilotMessageList).props('showCitations')).toBe(false)
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('true')
    expect(mocks.createCopilotRun).not.toHaveBeenCalled()
    wrapper.unmount()

    const restored = mountCopilot(i18n)
    await flushPromises()
    expect(restored.getComponent(CopilotMessageList).props('showCitations')).toBe(false)
    expect(restored.get('.copilot-citations-toggle').attributes('aria-pressed')).toBe('false')
    expect(restored.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('true')
    restored.unmount()
  })

  it('reserves the measured composer height below the conversation', async () => {
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    wrapper.findComponent(CopilotComposer).vm.$emit('resize', 248)
    await nextTick()

    expect(wrapper.get('.copilot-chat-stage').attributes('style')).toContain(
      '--copilot-composer-height: 248px',
    )
    wrapper.unmount()
  })

  it('keeps long lifecycle polling active and stops it after unmount', async () => {
    vi.useFakeTimers()
    mocks.listCopilotSessions.mockResolvedValue([
      sessionRow(null, 'provisioning'),
    ])
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    await vi.advanceTimersByTimeAsync(2_400_000)
    await flushPromises()

    expect(mocks.listCopilotSessions.mock.calls.length).toBeGreaterThan(121)
    wrapper.unmount()
    const callsAfterUnmount = mocks.listCopilotSessions.mock.calls.length

    await vi.advanceTimersByTimeAsync(60_000)
    await flushPromises()

    expect(mocks.listCopilotSessions).toHaveBeenCalledTimes(callsAfterUnmount)
  })

  it('shows a single welcome message without starter question cards', async () => {
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    expect(wrapper.get('.message-card--welcome').text()).toBe(en.insight.copilot.welcome)
    expect(wrapper.find('.copilot-chip-grid').exists()).toBe(false)
    expect(wrapper.find('.copilot-chip-box').exists()).toBe(false)
    expect(mocks.createCopilotRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('uses the Chat model selection when the Assistant list is compact', async () => {
    mocks.listCopilotSessions.mockResolvedValue([{
      ...sessionRow(),
      agent_model_ref: 'agent-model',
      multimodal_model_ref: 'vision-model',
    }])
    mocks.listCopilotAssistants.mockResolvedValue([{
      uuid: 'assistant-1',
      name: 'Backup Assistant',
      slug: 'backup-assistant',
      status: 'active',
      selected_task: 'backup_qa',
      supports_document_attachments: true,
    }])
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })

    const wrapper = mountCopilot(i18n)
    await flushPromises()

    const composer = wrapper.getComponent(CopilotComposer)
    expect(composer.props('supportsImages')).toBe(true)
    expect(composer.props('supportsDocuments')).toBe(true)
    wrapper.unmount()
  })

  it('uses a compact Chat-specific delete confirmation', async () => {
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n, DeleteTriggerSidebar, DangerConfirmDialogStub)
    await flushPromises()

    await wrapper.get('.delete-chat-trigger').trigger('click')
    await nextTick()
    const dialog = wrapper.findComponent(DangerConfirmDialogStub)

    expect(dialog.props('title')).toBe('Delete “Chat”?')
    expect(dialog.props('message')).toBe(en.insight.copilot.deleteConfirmMessage)
    expect(dialog.props('items')).toBeUndefined()
    expect(dialog.props('cancelText')).toBe('Cancel')
    expect(dialog.props('confirmText')).toBe('Delete Chat')
    expect(dialog.props('confirmMode')).toBe('keyword')
    expect(dialog.props('confirmKeyword')).toBe('DELETE')
    expect(dialog.props('confirmationContext')).toBe('444:normal')
    wrapper.unmount()
  })

  it('opens a fresh Chat from the selected one without retaining its draft', async () => {
    mocks.createCopilotSessionFromExisting.mockResolvedValue(
      sessionRow(null, 'ready', 445),
    )
    mocks.syncCopilotSession.mockImplementation(async (id: number) => ({
      session_id: id,
      messages: [],
      active_run: null,
      run_outcomes: [],
    }))
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n, NewFromTriggerSidebar)
    await flushPromises()
    wrapper.findComponent(CopilotComposer).vm.$emit('update:modelValue', 'Old draft')
    await nextTick()

    await wrapper.get('.new-from-trigger').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotSessionFromExisting).toHaveBeenCalledWith(
      444,
      { idempotency_key: expect.any(String) },
    )
    expect(mocks.routerReplace).toHaveBeenCalledWith({
      path: '/insight/copilot',
      query: { session: '445' },
    })
    expect(wrapper.vm.$.setupState.activeSessionId).toBe(445)
    expect(wrapper.vm.$.setupState.input).toBe('')
    expect(mocks.syncCopilotSession).toHaveBeenCalledWith(445)
    wrapper.unmount()
  })

  it('confirms force deletion for a blocked private Chat cleanup', async () => {
    localStorage.setItem(CHAT_PREFERENCES_KEY, JSON.stringify([{
      userId: 7, orgKey: 'org-a', chatId: 444,
      showCitations: false, deepThinking: true, updatedAt: Date.now(),
    }]))
    mocks.listCopilotSessions.mockResolvedValue([{
      ...sessionRow(null, 'deleting'),
      cleanup_intent: 'delete_session',
      cleanup_status: 'blocked',
      force_delete_available: true,
    }])
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(
      i18n,
      SimpleStub,
      DangerConfirmDialogStub,
      ForceDeleteLifecycle,
    )
    await flushPromises()

    await wrapper.get('.force-delete-trigger').trigger('click')
    await nextTick()
    const dialog = wrapper.findComponent(DangerConfirmDialogStub)
    expect(dialog.props('title')).toBe('Force Delete “Chat”?')
    expect(dialog.props('confirmText')).toBe('Force Delete')
    expect(dialog.props('confirmMode')).toBe('keyword')
    expect(dialog.props('confirmKeyword')).toBe('FORCE DELETE')
    expect(dialog.props('confirmationContext')).toBe('444:force')
    expect(dialog.props('message')).toBe(en.insight.copilot.forceDeleteConfirmMessage)

    dialog.vm.$emit('confirm')
    await flushPromises()
    expect(mocks.forceDeleteCopilotSession).toHaveBeenCalledWith(444)
    expect(localStorage.getItem(CHAT_PREFERENCES_KEY)).toBeNull()
    wrapper.unmount()
  })

  it('keeps the composer unavailable while the initial synchronization is pending', async () => {
    const syncRequest = deferred<{
      session_id: number
      messages: never[]
      active_run: null
      run_outcomes: never[]
    }>()
    mocks.listCopilotSessions.mockResolvedValue([
      sessionRow({ uuid: 'run-active', status: 'running' }),
    ])
    mocks.syncCopilotSession.mockReturnValue(syncRequest.promise)
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })

    const wrapper = mountCopilot(i18n)
    await flushPromises()

    expect(wrapper.get('.copilot-input-field').attributes('disabled')).toBeDefined()
    expect(wrapper.find('.copilot-send-btn--stop').exists()).toBe(true)
    expect(mocks.createCopilotRun).not.toHaveBeenCalled()

    syncRequest.resolve({
      session_id: 444,
      messages: [],
      active_run: null,
      run_outcomes: [],
    })
    await flushPromises()
    wrapper.unmount()
  })

  it('restores a pending question and thinking feedback after synchronization', async () => {
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444,
      messages: [],
      active_run: null,
      response_state: {
        status: 'submitting',
        started_at: '2026-08-11T08:00:01Z',
        question: 'Recover my pending question',
      },
      run_outcomes: [],
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })

    const wrapper = mountCopilot(i18n)
    await flushPromises()

    expect(wrapper.text()).toContain('Recover my pending question')
    expect(wrapper.find('.live-status-card').exists()).toBe(true)
    expect(wrapper.find('.thinking-panel-live').exists()).toBe(false)
    expect(wrapper.get('.copilot-input-field').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.copilot-send-btn--stop').exists()).toBe(true)
    wrapper.unmount()
  })

  it.each([
    { mode: 'standard', selected: true, status: 'queued' },
    { mode: 'standard', selected: true, status: 'done' },
    { mode: 'deep', selected: false, status: 'queued' },
    { mode: 'deep', selected: false, status: 'done' },
  ])('preserves deep thinking=$selected in a $mode Chat after a $status Run is sent and synchronized', async ({ mode, selected, status }) => {
    mocks.listCopilotSessions.mockResolvedValue([{ ...sessionRow(), analysis_mode: mode }])
    mocks.createCopilotRun.mockResolvedValue({ uuid: 'thinking-run', status })
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    const toggle = wrapper.get('.deep-thinking-toggle')
    await toggle.trigger('click')
    expect(toggle.attributes('aria-pressed')).toBe(String(selected))

    await wrapper.get('textarea').setValue('Analyze this backup')
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledWith(
      444, 'Analyze this backup', expect.any(String), [], undefined, selected,
    )
    expect(mocks.syncCopilotSession).toHaveBeenCalledTimes(2)
    expect(toggle.attributes('aria-pressed')).toBe(String(selected))

    await wrapper.get('textarea').setValue('Analyze the next file')
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()
    expect(mocks.createCopilotRun).toHaveBeenLastCalledWith(
      444, 'Analyze the next file', expect.any(String), [], undefined, selected,
    )
    wrapper.unmount()
  })

  it('still initializes deep thinking from the selected Chat when switching Chats', async () => {
    mocks.listCopilotSessions.mockResolvedValue([
      { ...sessionRow(null, 'ready', 444, '2026-08-11T08:00:00Z'), analysis_mode: 'standard' },
      { ...sessionRow(null, 'ready', 445, '2026-08-11T07:00:00Z'), analysis_mode: 'deep' },
    ])
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const wrapper = mountCopilot(i18n, UnreadProbeSidebar)
    await flushPromises()

    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('false')
    await wrapper.get('[data-session="445"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('true')

    await wrapper.get('[data-session="444"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('.deep-thinking-toggle').attributes('aria-pressed')).toBe('false')
    wrapper.unmount()
  })

  it('synchronizes a terminal idempotent run without opening a stream', async () => {
    mocks.createCopilotRun.mockResolvedValue({ uuid: 'run-complete', status: 'done' })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    const composer = wrapper.findComponent(CopilotComposer)
    composer.vm.$emit('update:modelValue', 'Summarize this backup')
    await nextTick()
    composer.vm.$emit('send')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledTimes(1)
    expect(mocks.streamCopilotRun).not.toHaveBeenCalled()
    expect(mocks.syncCopilotSession).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('forwards the original SourceLens Run when regenerating an unchanged question', async () => {
    const originalRunUuid = 'c42dfb76-3afd-4ad7-b896-472f71f38586'
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444,
      messages: [
        {
          uuid: '00000000-0000-4000-8000-000000000001',
          role: 'user',
          content: 'Original question',
        },
        {
          uuid: '00000000-0000-4000-8000-000000000002',
          role: 'assistant',
          content: 'Original answer',
          run: originalRunUuid,
          completed_at: '2026-08-20T02:00:00Z',
        },
      ],
      active_run: null,
      run_outcomes: [],
    })
    mocks.createCopilotRun.mockResolvedValue({ uuid: 'retry-run', status: 'queued' })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    await wrapper.get('button[aria-label="Regenerate answer"]').trigger('click')
    expect(wrapper.get('.copilot-input-field').element).toHaveProperty(
      'value',
      'Original question',
    )
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledWith(
      444,
      'Original question',
      expect.stringMatching(/^copilot-444-/),
      [],
      originalRunUuid,
      false,
    )
    wrapper.unmount()
  })

  it('does not reuse a retry Run after switching to another Chat', async () => {
    const originalRunUuid = 'c42dfb76-3afd-4ad7-b896-472f71f38586'
    mocks.listCopilotSessions.mockResolvedValue([
      sessionRow(null, 'ready', 444, '2026-08-11T08:00:00Z'),
      sessionRow(null, 'ready', 445, '2026-08-11T07:00:00Z'),
    ])
    mocks.syncCopilotSession.mockImplementation(async (sessionId: number) => ({
      session_id: sessionId,
      messages: sessionId === 444
        ? [
            {
              uuid: '00000000-0000-4000-8000-000000000001',
              role: 'user',
              content: 'Original question',
            },
            {
              uuid: '00000000-0000-4000-8000-000000000002',
              role: 'assistant',
              content: 'Original answer',
              run: originalRunUuid,
              completed_at: '2026-08-20T02:00:00Z',
            },
          ]
        : [],
      active_run: null,
      run_outcomes: [],
    }))
    mocks.createCopilotRun.mockResolvedValue({ uuid: 'new-run', status: 'queued' })
    const SessionSwitchStub = defineComponent({
      emits: ['select'],
      template: '<button class="switch-session" @click="$emit(\'select\', 445)">Switch</button>',
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n, SessionSwitchStub)
    await flushPromises()

    await wrapper.get('button[aria-label="Regenerate answer"]').trigger('click')
    await wrapper.find('.switch-session').trigger('click')
    await flushPromises()

    expect(wrapper.get('.copilot-input-field').element).toHaveProperty(
      'value',
      'Original question',
    )
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledWith(
      445,
      'Original question',
      expect.stringMatching(/^copilot-445-/),
      [],
      undefined,
      false,
    )
    wrapper.unmount()
  })

  it('starts a new Run when a regenerated question adds a new attachment', async () => {
    const originalRunUuid = 'c42dfb76-3afd-4ad7-b896-472f71f38586'
    mocks.syncCopilotSession.mockResolvedValue({
      session_id: 444,
      messages: [
        {
          uuid: '00000000-0000-4000-8000-000000000001',
          role: 'user',
          content: 'Original question',
        },
        {
          uuid: '00000000-0000-4000-8000-000000000002',
          role: 'assistant',
          content: 'Original answer',
          run: originalRunUuid,
          completed_at: '2026-08-20T02:00:00Z',
        },
      ],
      active_run: null,
      run_outcomes: [],
    })
    mocks.createCopilotRun.mockResolvedValue({ uuid: 'new-run', status: 'queued' })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()

    await wrapper.get('button[aria-label="Regenerate answer"]').trigger('click')
    const fileInput = wrapper.get('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', {
      configurable: true,
      value: [new File(['pdf'], 'report.pdf', { type: 'application/pdf' })],
    })
    await fileInput.trigger('change')
    await flushPromises()
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledWith(
      444,
      'Original question',
      expect.stringMatching(/^copilot-444-/),
      ['00000000-0000-4000-8000-000000000001'],
      undefined,
      false,
    )
    wrapper.unmount()
  })

  it('does not poll an in-flight submission before its request resolves', async () => {
    vi.useFakeTimers()
    const runRequest = deferred<{ uuid: string; status: string }>()
    mocks.createCopilotRun.mockReturnValue(runRequest.promise)
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()
    await wrapper.get('.copilot-input-field').setValue('Wait for acceptance')

    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(12_000)
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledTimes(1)
    expect(mocks.syncCopilotSession).toHaveBeenCalledTimes(1)

    runRequest.reject({ status: 400, message: 'Request rejected.' })
    await flushPromises()
    wrapper.unmount()
  })

  it('restores text and reusable attachments after a definitive rejection', async () => {
    mocks.createCopilotRun.mockRejectedValue({
      status: 400,
      message: 'The selected model cannot run this request.',
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()
    const fileInput = wrapper.get('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', {
      configurable: true,
      value: [new File(['pdf'], 'report.pdf', { type: 'application/pdf' })],
    })
    await fileInput.trigger('change')
    await flushPromises()
    const composer = wrapper.get('.copilot-input-field')
    await composer.setValue('Summarize this report')

    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(mocks.createCopilotRun).toHaveBeenCalledWith(
      444,
      'Summarize this report',
      expect.stringMatching(/^copilot-444-/),
      ['00000000-0000-4000-8000-000000000001'],
      undefined,
      false,
    )
    expect(wrapper.get('.copilot-input-field').element).toHaveProperty(
      'value',
      'Summarize this report',
    )
    expect(wrapper.get('.copilot-attachment-card__name').text()).toBe('report.pdf')
    wrapper.unmount()
    expect(mocks.deleteCopilotAttachment).toHaveBeenCalledWith(
      444,
      '00000000-0000-4000-8000-000000000001',
      '/api/v1/lens/copilot/sessions/444/attachments/document/?token=signed',
    )
  })

  it('localizes a SourceLens document attachment diagnostic', async () => {
    const errorMessage = vi.spyOn(ElMessage, 'error')
    mocks.uploadCopilotAttachment.mockRejectedValue({
      status: 400,
      message: 'Validation failed.',
      code: 'VALIDATION.FAILED',
      errorCode: 'VALIDATION.FAILED',
      meta: {
        diagnostic: 'DOCUMENT_ATTACHMENTS_UNSUPPORTED_BY_LENSNODE',
      },
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    try {
      await flushPromises()
      const fileInput = wrapper.get('input[type="file"]')
      Object.defineProperty(fileInput.element, 'files', {
        configurable: true,
        value: [new File(['pdf'], 'report.pdf', { type: 'application/pdf' })],
      })

      await fileInput.trigger('change')
      await flushPromises()

      expect(errorMessage).toHaveBeenCalledWith(expect.objectContaining({
        message: en.insight.copilot.attachmentUnsupported,
      }))
    } finally {
      errorMessage.mockRestore()
      wrapper.unmount()
    }
  })

  it('removes the optimistic message when rejection reconciliation also fails', async () => {
    mocks.createCopilotRun.mockRejectedValue({
      status: 400,
      message: 'The selected model cannot run this request.',
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()
    mocks.syncCopilotSession.mockRejectedValueOnce(
      new Error('Reconciliation unavailable'),
    )
    const composer = wrapper.get('.copilot-input-field')
    await composer.setValue('Question rejected by the API')

    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.message-row-user')).toHaveLength(0)
    expect(composer.element).toHaveProperty(
      'value',
      'Question rejected by the API',
    )
    expect(composer.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('cleans up a rejected document after the component is unmounted', async () => {
    const runRequest = deferred<{ uuid: string; status: string }>()
    mocks.createCopilotRun.mockReturnValue(runRequest.promise)
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()
    const fileInput = wrapper.get('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', {
      configurable: true,
      value: [new File(['pdf'], 'report.pdf', { type: 'application/pdf' })],
    })
    await fileInput.trigger('change')
    await flushPromises()
    await wrapper.get('.copilot-input-field').setValue('Summarize this report')
    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    wrapper.unmount()
    runRequest.reject({
      status: 400,
      message: 'The selected model cannot run this request.',
    })
    await flushPromises()

    expect(mocks.deleteCopilotAttachment).toHaveBeenCalledWith(
      444,
      '00000000-0000-4000-8000-000000000001',
      '/api/v1/lens/copilot/sessions/444/attachments/document/?token=signed',
    )
  })

  it('preserves an optimistic attachment submission after an uncertain failure', async () => {
    mocks.createCopilotRun.mockRejectedValue({
      status: 503,
      message: 'The submission result is temporarily unavailable.',
    })
    const i18n = createI18n({
      legacy: false,
      locale: 'en',
      messages: { en },
      missingWarn: false,
      fallbackWarn: false,
    })
    const wrapper = mountCopilot(i18n)
    await flushPromises()
    mocks.syncCopilotSession.mockRejectedValueOnce(
      new Error('Reconciliation unavailable'),
    )
    const fileInput = wrapper.get('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', {
      configurable: true,
      value: [new File(['pdf'], 'report.pdf', { type: 'application/pdf' })],
    })
    await fileInput.trigger('change')
    await flushPromises()
    await wrapper.get('.copilot-input-field').setValue('Summarize this report')

    await wrapper.get('.copilot-send-btn').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.message-row-user')).toHaveLength(1)
    expect(wrapper.text()).toContain('Summarize this report')
    expect(wrapper.get('.copilot-input-field').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.copilot-send-btn--stop').exists()).toBe(true)
    expect(mocks.deleteCopilotAttachment).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
