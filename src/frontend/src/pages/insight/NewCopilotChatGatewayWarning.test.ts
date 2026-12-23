// @vitest-environment jsdom

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { defineComponent, h, nextTick, ref } from 'vue'
import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../locales/en'
import type { LensAdmissionPreview, LensCopilotGatewayOption } from '../../lib/lensApi'
import NewCopilotChat from './NewCopilotChat.vue'
import { currentUser } from '../../composables/useAuth'

enableAutoUnmount(afterEach)

const zhHans = JSON.parse(readFileSync(
  resolve(process.cwd(), '../../language-packs/packs/zh-hans/frontend/messages.json'),
  'utf8',
))

const componentSource = readFileSync(
  resolve(process.cwd(), 'src/pages/insight/NewCopilotChat.vue'),
  'utf8',
)

const mocks = vi.hoisted(() => ({
  canUseChat: true,
  createCopilotSession: vi.fn(),
  fetchCopilotReadiness: vi.fn(),
  listCopilotGatewayOptions: vi.fn(),
  selectManagedChatGateway: vi.fn(),
  routerPush: vi.fn(),
  routerReplace: vi.fn(),
  routerResolve: vi.fn(),
  useCopilotSelectionPreview: vi.fn(),
  useKnowledgeSourceForm: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: mocks.routerPush,
    replace: mocks.routerReplace,
    resolve: mocks.routerResolve,
  }),
}))

vi.mock('../../composables/useKnowledgeSourceForm', () => ({
  useKnowledgeSourceForm: mocks.useKnowledgeSourceForm,
}))

vi.mock('../../composables/useCopilotSelectionPreview', () => ({
  useCopilotSelectionPreview: mocks.useCopilotSelectionPreview,
}))
vi.mock('../../composables/useResourceCapabilities', () => ({
  useResourceCapabilities: () => ({ permitted: () => true }),
}))
vi.mock('../../composables/useTenantPermissions', () => ({
  useTenantPermissions: () => ({ has: () => mocks.canUseChat }),
}))
vi.mock('../../composables/useAuth', async () => {
  const { ref } = await import('vue')
  const currentUser = ref({
    id: 7, access_profile: { org_key: 'chat-org', role: 'operator', organization_mode: 'standard' },
  })
  return { currentUser, getEffectiveOrgKey: () => currentUser.value.access_profile.org_key }
})

vi.mock('../../lib/api', () => ({
  apiErrorMessage: (_error: unknown, fallback: string) => fallback,
}))

vi.mock('../../lib/lensApi', () => ({
  createCopilotSession: mocks.createCopilotSession,
  fetchCopilotReadiness: mocks.fetchCopilotReadiness,
  listCopilotGatewayOptions: mocks.listCopilotGatewayOptions,
  selectManagedChatGateway: mocks.selectManagedChatGateway,
}))

const HflPopoverStub = defineComponent({
  name: 'HflPopover',
  setup(_props, { slots }) {
    return () => h('div', [slots.reference?.(), slots.default?.()])
  },
})

const publicGateway: LensCopilotGatewayOption = {
  gateway_link_id: 11,
  gateway_id: 101,
  name: 'public-dg-01',
  scope: 'platform',
  is_platform_default: true,
  sidecar_status: 'online',
  online: true,
  hfl_usable: true,
  copilot_eligible: true,
  analysis_types: ['knowledge_qa', 'code_analysis'],
}

const privateGateway: LensCopilotGatewayOption = {
  gateway_link_id: 22,
  gateway_id: 202,
  name: 'private-dg-01',
  scope: 'user',
  is_platform_default: false,
  sidecar_status: 'online',
  online: true,
  hfl_usable: true,
  copilot_eligible: true,
  analysis_types: ['knowledge_qa', 'code_analysis'],
}

type FormScenario = {
  sourceReady?: boolean
  snapshotReady?: boolean
  scopeReady?: boolean
}

type MountScenario = FormScenario & {
  locale?: 'en' | 'zh-hans'
  agentModelReady?: boolean
  gatewayResponse?: Promise<LensCopilotGatewayOption[]> | LensCopilotGatewayOption[]
  selectionStatus?: 'idle' | 'calculating' | 'waiting' | 'error' | 'ready'
  selectionReasons?: string[]
  selectionLimits?: { max_files: number; max_bytes: number }
  capacity?: LensAdmissionPreview['capacity']
}

function formState({
  sourceReady = true,
  snapshotReady = true,
  scopeReady = true,
}: FormScenario = {}) {
  const selectedBackupConfigId = ref<number | null>(sourceReady ? 7 : null)
  const effectiveSnapshotId = ref<number | null>(snapshotReady ? 17 : null)
  return {
    loading: ref(false),
    snapshotLoading: ref(false),
    selectedBackupConfigId,
    snapshotPickerValue: ref<number | string | null>(snapshotReady ? 17 : null),
    backupSourceOptions: ref(sourceReady
      ? [{ backupConfigId: 7, label: 'Production Documents' }]
      : []),
    snapshotsForSelectedBackupSource: ref(snapshotReady
      ? [{
          id: 17,
          snapshot_uid: 'bss-00214df23034b288b9c',
          created_at: '2026-08-03T08:00:00Z',
          total_size_bytes: 1024,
        }]
      : []),
    SNAPSHOT_PICKER_LATEST: 'latest',
    effectiveSnapshotId,
    snapshotDirectories: ref(snapshotReady ? [{ id: 31 }] : []),
    backupScopeEntries: ref([{
      id: 'scope-1',
      path: scopeReady ? '/documents/contracts' : '',
      directoryId: scopeReady ? 31 : null,
      pathType: 'dir',
      knownFileCount: scopeReady ? 4 : null,
      knownSizeBytes: scopeReady ? 1024 : null,
    }]),
    openBackupScopePickerId: ref<string | null>(null),
    backupScopeTreeRevision: ref(0),
    backupScopeBrowseLoading: ref(false),
    loadSnapshots: vi.fn().mockResolvedValue(undefined),
    searchPickerSources: vi.fn(),
    searchPickerSnapshots: vi.fn(),
    loadBackupScopePickerNode: vi.fn(),
    setBackupScopePickerOpen: vi.fn(),
    addBackupScopeEntry: vi.fn(),
    removeBackupScopeEntry: vi.fn(),
    updateBackupScopeEntryInput: vi.fn(),
    validateBackupScopeEntry: vi.fn(),
    validateBackupScopeEntryOnBlur: vi.fn(),
    validateAllBackupScopeEntries: vi.fn().mockResolvedValue(true),
    pickBackupScopeForEntry: vi.fn(),
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

async function mountNewChat({
  locale = 'en',
  agentModelReady = true,
  gatewayResponse = [],
  sourceReady = true,
  snapshotReady = true,
  scopeReady = true,
  selectionStatus = scopeReady ? 'ready' : 'idle',
  selectionReasons = [],
  selectionLimits = { max_files: -1, max_bytes: -1 },
  capacity = {
    applicable: true,
    scope: 'organization_user',
    available: true,
    unlimited: true,
    usage_incomplete: false,
    used_bytes: 0,
    remaining_bytes: null,
    after_create_bytes: null,
  },
}: MountScenario = {}): Promise<VueWrapper> {
  mocks.useKnowledgeSourceForm.mockReturnValue(formState({
    sourceReady,
    snapshotReady,
    scopeReady,
  }))
  mocks.useCopilotSelectionPreview.mockReturnValue({
    admission: ref({
      gateway_scope: 'platform',
      selection: { file_count: 4, size_bytes: 1024 },
      selection_limits: selectionLimits,
      capacity,
      admission: { allowed: selectionReasons.length === 0, reasons: selectionReasons },
    }),
    admissionError: ref(''),
    admissionLoading: ref(false),
    calculationStatus: ref(selectionStatus),
    ready: ref(scopeReady && selectionStatus === 'ready' && selectionReasons.length === 0),
    stateForScope: () => ({
      status: scopeReady ? 'ready' : 'idle',
      summary: scopeReady ? { path_type: 'dir', file_count: 4, size_bytes: 1024, skipped_special_count: 0 } : null,
      error: '',
      retryable: false,
      coveredBy: '',
    }),
    totals: ref(scopeReady ? { fileCount: 4, sizeBytes: 1024 } : null),
  })
  mocks.fetchCopilotReadiness.mockResolvedValue({
    active_models: [],
    default_agent_model_ref: agentModelReady ? 'agent-model-ref' : null,
    default_multimodal_model_ref: 'multimodal-model-ref',
  })
  mocks.listCopilotGatewayOptions.mockReturnValue(Promise.resolve(gatewayResponse))

  const i18n = createI18n({
    legacy: false,
    locale,
    messages: { en, 'zh-hans': zhHans },
    missingWarn: false,
    fallbackWarn: false,
  })
  const wrapper = mount(NewCopilotChat, {
    global: {
      plugins: [i18n, ElementPlus],
      stubs: {
        HflPopover: HflPopoverStub,
      },
    },
  })
  await flushPromises()
  await nextTick()
  return wrapper
}

function footerHint(wrapper: VueWrapper) {
  return wrapper.find('.fullscreen-form-footer .form-submit-hint')
}

function startChatButton(wrapper: VueWrapper) {
  return wrapper.get('.fullscreen-form-footer .el-button--primary')
}

describe('New Chat Public Data Gateway warning', () => {
  it('marks a selected Partial snapshot in the field and dropdown and explains successful paths', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    const form = mocks.useKnowledgeSourceForm.mock.results.at(-1)?.value
    form.snapshotsForSelectedBackupSource.value = form.snapshotsForSelectedBackupSource.value.map(
      (row: { status?: string }) => ({ ...row, status: 'partial' }),
    )
    await flushPromises()
    const select = wrapper.findAll('.new-chat-grid .el-select__wrapper')[1]
    expect(select.get('.hfl-snapshot-choice__partial').text()).toBe('Partial')
    expect(select.get('.hfl-snapshot-choice__partial').find('.el-tag--warning').exists()).toBe(true)
    expect(wrapper.text()).toContain(en.insight.copilot.snapshotPartialHint)
    await select.trigger('click')
    await flushPromises()
    expect(document.querySelector('.el-select-dropdown__item .hfl-snapshot-choice__partial')?.textContent?.trim()).toBe('Partial')
    form.snapshotsForSelectedBackupSource.value = form.snapshotsForSelectedBackupSource.value.map(
      (row: { status?: string }) => ({ ...row, status: 'available' }),
    )
    await flushPromises()
    expect(select.get('.hfl-snapshot-choice__available').text()).toBe('Available')
    expect(select.get('.hfl-snapshot-choice__available').find('.el-tag--success').exists()).toBe(true)
    wrapper.unmount()
  })

  it('exposes search inputs in both dropdown menus', async () => {
    const wrapper = await mountNewChat()
    const form = mocks.useKnowledgeSourceForm.mock.results.at(-1)?.value
    await wrapper.findAll('.new-chat-grid .el-select__wrapper')[0].trigger('click')
    await flushPromises()
    const sourceInput = document.querySelector<HTMLInputElement>(
      '.new-chat-picker-search input[aria-label="Search name or IP / NAS address"]',
    )
    expect(sourceInput).not.toBeNull()
    expect(sourceInput!.closest('.el-input__wrapper')).not.toBeNull()
    expect(document.querySelector('.el-select-dropdown__item .new-chat-source-choice')?.hasAttribute('title')).toBe(false)
    expect(wrapper.findAll('.new-chat-grid .new-chat-source-choice')[0].attributes('title')).toBeUndefined()
    sourceInput!.value = '192.168.31.86'
    sourceInput!.dispatchEvent(new Event('input', { bubbles: true }))
    expect(form.searchPickerSources).toHaveBeenCalledWith('192.168.31.86')

    await wrapper.findAll('.new-chat-grid .el-select__wrapper')[1].trigger('click')
    await flushPromises()
    const snapshotInput = document.querySelector<HTMLInputElement>(
      '.new-chat-picker-search input[aria-label="Search Snapshot ID"]',
    )
    expect(snapshotInput).not.toBeNull()
    expect(snapshotInput!.closest('.el-input__wrapper')).not.toBeNull()
    expect(document.querySelector('.el-select-dropdown__item[title]')).toBeNull()
    expect(snapshotInput!.inputMode).toBe('text')
    snapshotInput!.value = 'bss-00214'
    snapshotInput!.dispatchEvent(new Event('input', { bubbles: true }))
    expect(form.searchPickerSnapshots).toHaveBeenCalledWith('bss-00214')
    expect(wrapper.findAll('.new-chat-grid .el-select__wrapper')[1].text()).toContain('bss-00214df23034b288b9c')
    expect(wrapper.findAll('.new-chat-grid .el-select__wrapper')[1].text()).not.toContain('Snapshot ID 17')
    wrapper.unmount()
  })

  beforeEach(() => {
    vi.clearAllMocks()
    mocks.canUseChat = true
    currentUser.value!.access_profile!.organization_mode = 'standard'
    currentUser.value!.access_profile!.role = 'operator'
    mocks.selectManagedChatGateway.mockResolvedValue({
      gateway_link_id: 22, gateway_selection_token: 'signed-chat-context', expires_in: 7200,
    })
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      unobserve() {}
      disconnect() {}
    })
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: vi.fn(),
    })
    mocks.routerResolve.mockReturnValue({ href: '/node/nodes/deploy?role=gateway' })
    mocks.routerPush.mockResolvedValue(undefined)
    mocks.routerReplace.mockResolvedValue(undefined)
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.unstubAllGlobals()
  })

  it('does not submit without Chat use permission even when resource capabilities allow it', async () => {
    mocks.canUseChat = false
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    await startChatButton(wrapper).trigger('click')
    expect(mocks.createCopilotSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('does not announce an unavailable Gateway before the first request resolves', async () => {
    const gatewayRequest = deferred<LensCopilotGatewayOption[]>()
    const wrapper = await mountNewChat({ gatewayResponse: gatewayRequest.promise })

    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(false)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)

    gatewayRequest.resolve([])
    await flushPromises()

    expect(wrapper.get('.new-chat-gateway-warning').attributes('role')).toBe('alert')
    wrapper.unmount()
  })

  it('uses the Chinese locale for the new Chat form while preserving dynamic names', async () => {
    const wrapper = await mountNewChat({ locale: 'zh-hans', gatewayResponse: [publicGateway] })

    expect(wrapper.text()).toContain(zhHans.insight.copilot.newChat)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.detailsDataSource)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.bindingBackupSource)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.detailsFilesFolders)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.analysisTypeLabel)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.analysisTypeKnowledgeQa)
    expect(wrapper.get('.new-chat-analysis-option input[value="knowledge_qa"] + span strong').text()).toBe(zhHans.insight.copilot.analysisTypeKnowledgeQa)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.analysisTypeCodeAnalysis)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.dataPrivacy)
    expect(wrapper.text()).toContain(zhHans.insight.copilot.pathCountOne.replace('{count}', '1'))
    expect(wrapper.text()).toContain('public-dg-01')
    expect(wrapper.text()).not.toContain('Data Source')
    expect(wrapper.text()).not.toContain('Backup Source')
    expect(wrapper.text()).not.toContain('Advanced options')
    wrapper.unmount()
  })

  it('shows one consistent selection hint before and after choosing a snapshot', async () => {
    for (const snapshotReady of [false, true]) {
      const wrapper = await mountNewChat({
        gatewayResponse: [publicGateway],
        sourceReady: snapshotReady,
        snapshotReady,
        scopeReady: snapshotReady,
      })

      const hints = wrapper.findAll('.new-chat-scope-hint')
      expect(hints).toHaveLength(1)
      expect(hints[0].text()).toBe(en.insight.copilot.selectScopesHint)
      expect(wrapper.text()).toContain(en.insight.copilot.backupSourceHint)
      expect(wrapper.text()).toContain(en.insight.copilot.snapshotHint)
      expect(wrapper.text()).not.toContain(en.insight.copilot.documentFormatHint)
      expect(wrapper.text()).not.toContain(en.insight.copilot.dataOriginHint)
      wrapper.unmount()
    }
  })

  it('keeps the snapshot in the preview without a redundant origin row', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    const preview = wrapper.get('.add-form-preview-body')

    expect(preview.text()).toContain(en.insight.copilot.bindingSnapshot)
    expect(preview.text()).not.toContain(en.insight.copilot.dataOriginLabel)
    expect(preview.text()).not.toContain(en.insight.copilot.dataOriginProtected)
    wrapper.unmount()
  })

  it('shows Knowledge Q&A without the recommendation suffix', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    expect(wrapper.get('.new-chat-analysis-option input[value="knowledge_qa"] + span strong').text()).toBe('Knowledge Q&A')
    expect(wrapper.get('.new-chat-analysis-option input[value="knowledge_qa"]').element).toHaveProperty('checked', true)
    wrapper.unmount()
  })

  it('shows one accessible warning in Data Privacy without repeating it in the footer', async () => {
    const wrapper = await mountNewChat()
    const message = en.insight.copilot.gatewayPublicUnavailable
    const warning = wrapper.get('.new-chat-privacy-options .new-chat-gateway-warning')

    expect(warning.attributes('role')).toBe('alert')
    expect(warning.text()).toBe(message)
    expect(warning.get('svg').attributes('aria-hidden')).toBe('true')
    expect(wrapper.text().split(message)).toHaveLength(2)
    expect(footerHint(wrapper).exists()).toBe(false)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('removes the warning when a Public Data Gateway becomes available', async () => {
    const wrapper = await mountNewChat()
    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(true)

    mocks.listCopilotGatewayOptions.mockResolvedValue([publicGateway])
    await wrapper.get('.new-chat-gateway-select-row__refresh').trigger('click')
    await flushPromises()

    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(false)
    expect(footerHint(wrapper).exists()).toBe(false)
    expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('shows capability synchronization rather than reporting an online Gateway as absent', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [
        { ...publicGateway, copilot_eligible: false, readiness_reason: 'capabilities_syncing' },
        { ...privateGateway, copilot_eligible: false, readiness_reason: 'capabilities_syncing' },
      ],
    })
    expect(wrapper.get('.new-chat-gateway-warning').text()).toBe(
      en.insight.copilot.gatewayPublicCapabilitiesSyncing,
    )
    await wrapper.get('input[value="manual"]').setValue(true)
    expect(wrapper.get('.new-chat-choice--private .new-chat-hint').text()).toBe(en.insight.copilot.gatewayPrivateCapabilitiesSyncing)
    expect(footerHint(wrapper).exists()).toBe(false)
    expect(wrapper.findAll('.new-chat-gateway-option')).toHaveLength(0)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('distinguishes offline and unconfigured Private Data Gateways', async () => {
    const offline = await mountNewChat({
      gatewayResponse: [{ ...privateGateway, online: false, hfl_usable: false, copilot_eligible: false, readiness_reason: 'agent_offline' }],
    })
    expect(offline.text()).not.toContain(en.insight.copilot.gatewayPrivateNotReady)
    expect(offline.get('.new-chat-gateway-warning').text()).toBe(en.insight.copilot.gatewayPublicUnavailable)
    await offline.get('input[value="manual"]').setValue(true)
    expect(offline.get('.new-chat-choice--private .new-chat-hint').text()).toBe(en.insight.copilot.gatewayPrivateNotReady)
    expect(footerHint(offline).exists()).toBe(false)
    expect(offline.find('.new-chat-gateway-warning').exists()).toBe(false)
    offline.unmount()

    const missing = await mountNewChat()
    expect(missing.text()).not.toContain(en.insight.copilot.gatewayPrivateNotConfigured)
    await missing.get('input[value="manual"]').setValue(true)
    expect(missing.get('.new-chat-choice--private .new-chat-hint').text()).toBe(en.insight.copilot.gatewayPrivateNotConfigured)
    expect(missing.text().split(en.insight.copilot.gatewayPrivateNotConfigured)).toHaveLength(2)
    expect(footerHint(missing).exists()).toBe(false)
    expect(missing.get('.new-chat-gateway-select .el-select__wrapper').classes()).toContain('is-disabled')
    expect(missing.get('.new-chat-gateway-select-row__refresh').attributes('disabled')).toBeUndefined()
    expect(missing.get('.new-chat-gateway-select-row__deploy').attributes('aria-label')).toBe(en.insight.copilot.gatewayPrivateInstallAction)
    expect(startChatButton(missing).attributes('disabled')).toBeDefined()
    missing.unmount()
  })

  it('shows request errors separately from empty results and retries only Gateway options', async () => {
    mocks.listCopilotGatewayOptions.mockRejectedValueOnce(new Error('network unavailable'))
    const wrapper = await mountNewChat()
    // An initial request failure must not be presented as an empty Gateway list.
    expect(wrapper.get('.new-chat-gateway-warning').text()).toContain(
      en.insight.copilot.gatewayOptionsLoadFailed,
    )
    expect(wrapper.text()).not.toContain(en.insight.copilot.gatewayPrivateNotConfigured)
    mocks.listCopilotGatewayOptions.mockResolvedValueOnce([publicGateway])
    await wrapper.get('.new-chat-gateway-warning .el-button').trigger('click')
    await flushPromises()

    expect(mocks.listCopilotGatewayOptions).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(false)
    expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('shows one inline load error for Private Gateway and clears it after refresh', async () => {
    mocks.listCopilotGatewayOptions.mockRejectedValueOnce(new Error('network unavailable'))
    const wrapper = await mountNewChat()
    await wrapper.get('input[value="manual"]').setValue(true)

    expect(wrapper.get('.new-chat-choice--private .new-chat-hint').text()).toContain(
      en.insight.copilot.gatewayOptionsLoadFailed,
    )
    expect(wrapper.text()).not.toContain(en.insight.copilot.gatewayPrivateNotConfigured)
    expect(footerHint(wrapper).exists()).toBe(false)
    expect(wrapper.get('.new-chat-gateway-select .el-select__wrapper').classes()).toContain('is-disabled')

    mocks.listCopilotGatewayOptions.mockResolvedValueOnce([privateGateway])
    await wrapper.get('.new-chat-gateway-select-row__refresh').trigger('click')
    await flushPromises()

    await vi.waitFor(() => expect(
      wrapper.find('.new-chat-choice--private .new-chat-hint').exists(),
    ).toBe(false))
    expect(wrapper.get('.new-chat-gateway-select .el-select__wrapper').classes()).not.toContain('is-disabled')
    wrapper.unmount()
  })

  it('switches to the Private Gateway blocker without retaining the Public warning', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [privateGateway] })
    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(true)

    await wrapper.get('input[value="manual"]').setValue(true)

    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(false)
    expect(footerHint(wrapper).text()).toBe(en.insight.copilot.gatewayPrivateRequired)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not repeat the Backup Source placeholder in the footer', async () => {
    const wrapper = await mountNewChat({ sourceReady: false, snapshotReady: false, scopeReady: false })

    expect(footerHint(wrapper).exists()).toBe(false)
    expect(wrapper.get('.new-chat-grid .el-select__placeholder').text()).toBe(en.insight.copilot.backupSourcePlaceholder)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.get('.fullscreen-form-footer .el-button:not(.el-button--primary)').text()).toBe('Cancel')
    wrapper.unmount()
  })

  it.each([
    {
      name: 'Agent model',
      scenario: { agentModelReady: false },
      message: 'No default Agent model is configured. Contact your administrator.',
    },
    {
      name: 'Snapshot',
      scenario: { snapshotReady: false },
      message: 'Select a snapshot to continue.',
    },
    {
      name: 'file or folder scope',
      scenario: { scopeReady: false },
      message: 'Select at least one file or folder to continue.',
    },
  ])('keeps the $name blocker in the footer', async ({ scenario, message }) => {
    const wrapper = await mountNewChat(scenario)

    expect(wrapper.get('.new-chat-gateway-warning').text()).toBe(
      en.insight.copilot.gatewayPublicUnavailable,
    )
    expect(footerHint(wrapper).text()).toBe(message)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('enables Start Chat when the form and Public Data Gateway are ready', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })

    expect(wrapper.find('.new-chat-gateway-warning').exists()).toBe(false)
    expect(footerHint(wrapper).exists()).toBe(false)
    expect(wrapper.text()).toContain('1 path')
    expect(wrapper.text()).not.toContain('1 paths')
    expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('opts in to future updates without replacing the selected initial snapshot', async () => {
    mocks.createCopilotSession.mockResolvedValue({ id: 7 })
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    const toggle = wrapper.get('.new-chat-auto-update [role="switch"]')
    expect(toggle.attributes('aria-checked')).toBe('false')
    expect(wrapper.text()).toContain('Manual Updates Only')

    await toggle.trigger('click')
    expect(wrapper.text()).toContain('Automatic Updates')
    await startChatButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.createCopilotSession).toHaveBeenCalledWith(expect.objectContaining({
      auto_update_enabled: true,
      backup_source_snapshot_id: 17,
    }))
  })

  it('keeps both analysis types available regardless of the Gateway task snapshot', async () => {
    mocks.createCopilotSession.mockResolvedValue({ id: 91 })
    const gatewayWithNoAdvertisedTasks = {
      ...publicGateway,
      analysis_types: [],
    }
    const wrapper = await mountNewChat({ gatewayResponse: [gatewayWithNoAdvertisedTasks] })

    const knowledgeOption = wrapper.get('input[value="knowledge_qa"]')
    const codeOption = wrapper.get('input[value="code_analysis"]')
    expect(knowledgeOption.attributes('disabled')).toBeUndefined()
    expect(codeOption.attributes('disabled')).toBeUndefined()
    await codeOption.setValue(true)
    await vi.waitFor(() => expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined())
    await startChatButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.createCopilotSession).toHaveBeenCalledWith(
      expect.objectContaining({ analysis_type: 'code_analysis' }),
    )
    wrapper.unmount()
  })

  it('preserves Code Analysis when switching from Public to Private Gateway mode', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway, { ...privateGateway, analysis_types: [] }],
    })

    const codeOption = wrapper.get('input[value="code_analysis"]')
    await codeOption.setValue(true)
    await wrapper.get('input[value="manual"]').setValue(true)
    await nextTick()

    expect((codeOption.element as HTMLInputElement).checked).toBe(true)
    wrapper.unmount()
  })

  it('disables Start Chat while the selected data is being calculated', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionStatus: 'calculating',
    })

    expect(wrapper.get('.new-chat-selection-summary__status').text()).toContain('Calculating')
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it.each([
    ['selection_file_limit', 'per-Chat file limit'],
    ['selection_size_limit', 'per-Chat size limit'],
    ['capacity_exceeded', 'You do not have enough'],
  ])('disables Start Chat when admission reports %s', async (reason, message) => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionReasons: [reason],
    })

    expect(wrapper.get('.new-chat-selection-summary__status').text()).toContain(message)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('hides unlimited per-Chat denominators without exposing organization usage', async () => {
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })
    const summary = wrapper.get('.new-chat-selection-summary')

    expect(summary.text().match(/Unlimited/g)).toHaveLength(2)
    expect(summary.findAll('.new-chat-selection-summary__limit')).toHaveLength(0)
    expect(summary.text()).toContain('Used Capacity')
    expect(summary.text()).not.toContain('Organization Usage')
    expect(summary.text()).not.toContain('Gateway capacity')
    expect(summary.text()).not.toContain('Instance')
    wrapper.unmount()
  })

  it('keeps available-after-creation in one summary column and retains the mobile layout', () => {
    expect(componentSource).not.toMatch(/\.new-chat-selection-summary__after\s*\{[^}]*grid-column:\s*1\s*\/\s*-1/)
    expect(componentSource).toContain('grid-template-columns: repeat(2, minmax(0, 1fr))')
    expect(componentSource).toContain('.new-chat-selection-summary dl { grid-template-columns: 1fr; }')
  })

  it.each(['standard', 'personal'] as const)('shows actor capacity in %s organizations', async mode => {
    currentUser.value!.access_profile!.organization_mode = mode
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionLimits: { max_files: 100, max_bytes: 10240 },
      capacity: {
        applicable: true, scope: 'organization_user', available: true, unlimited: false,
        used_bytes: 1024, usage_incomplete: false, remaining_bytes: 4096, after_create_bytes: 3072,
      },
    })
    try {
      const summary = wrapper.get('.new-chat-selection-summary')
      expect(summary.findAll('.new-chat-selection-summary__limit').map(node => node.text()))
        .toEqual(['/ 100', '/ 10.0 KB'])
      expect(summary.text()).toContain('Used Capacity')
      expect(summary.text()).not.toContain('Organization Usage')
      expect(summary.text()).not.toContain('Unlimited')
      expect(summary.get('.new-chat-selection-summary__after').text()).toContain('3.00 KB')
      expect(summary.find('.new-chat-selection-summary__hint').exists()).toBe(false)
      expect(summary.text()).not.toContain(en.insight.copilot.capacityEstimateHint)
    } finally {
      wrapper.unmount()
    }
  })

  it('omits public capacity for a private Gateway', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway], capacity: { applicable: false },
    })
    const summary = wrapper.get('.new-chat-selection-summary')
    expect(summary.text()).toContain('Selected Files')
    expect(summary.text()).not.toContain('Used Capacity')
    expect(summary.text()).not.toContain('Available Now')
    expect(summary.find('.new-chat-selection-summary__hint').exists()).toBe(false)
    wrapper.unmount()
  })

  it('does not label temporarily unknown available capacity as Unlimited', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionReasons: ['capacity_unavailable'],
      capacity: {
        applicable: true,
        scope: 'organization_user',
        available: false,
        unlimited: false,
        used_bytes: 1024,
        usage_incomplete: false,
        remaining_bytes: null,
        after_create_bytes: null,
      },
    })
    const summary = wrapper.get('.new-chat-selection-summary')

    expect(summary.text().match(/Unavailable/g)).toHaveLength(2)
    expect(summary.text()).toContain('temporarily unavailable')
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not present partial user usage as an exact value', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionReasons: ['capacity_unavailable'],
      capacity: {
        applicable: true,
        scope: 'organization_user',
        available: false,
        unlimited: false,
        used_bytes: 1024,
        remaining_bytes: null,
        after_create_bytes: null,
        usage_incomplete: true,
      },
    })
    const summary = wrapper.get('.new-chat-selection-summary')

    expect(summary.text().match(/Unavailable/g)).toHaveLength(3)
    expect(summary.text()).not.toContain('1 KB')
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not promise automatic recovery for an attribution conflict', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      selectionReasons: ['capacity_unavailable'],
      capacity: {
        applicable: true, scope: 'organization_user', available: false, unlimited: false,
        used_bytes: null, remaining_bytes: null, after_create_bytes: null, usage_incomplete: true,
        unavailable_reason: 'workspace_attribution',
      },
    })
    expect(wrapper.text()).toContain(en.accountUsage.reasons.workspace_attribution)
    expect(wrapper.text()).not.toContain('The system will update automatically.')
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('keeps explicit unlimited capacity clear when usage is incomplete', async () => {
    const wrapper = await mountNewChat({
      gatewayResponse: [publicGateway],
      capacity: {
        applicable: true,
        scope: 'organization_user',
        available: true,
        unlimited: true,
        used_bytes: null,
        remaining_bytes: null,
        after_create_bytes: null,
        usage_incomplete: true,
      },
    })
    const summary = wrapper.get('.new-chat-selection-summary')

    expect(summary.text().match(/Unlimited/g)).toHaveLength(2)
    expect(summary.text().match(/Unavailable/g)).toHaveLength(1)
    expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('uses the first ready platform Gateway as the Auto-mode snapshot preview', async () => {
    const firstReadyGateway: LensCopilotGatewayOption = {
      ...publicGateway,
      gateway_link_id: 12,
      gateway_id: 102,
      name: 'public-dg-02',
      is_platform_default: false,
    }
    const wrapper = await mountNewChat({
      gatewayResponse: [firstReadyGateway, publicGateway],
    })

    const options = mocks.useKnowledgeSourceForm.mock.calls[0][2]
    expect(options.snapshotGatewayLinkId.value).toBe(firstReadyGateway.gateway_link_id)
    wrapper.unmount()
  })

  it('reuses the create request key after an uncertain transport failure', async () => {
    mocks.createCopilotSession
      .mockRejectedValueOnce(new Error('network unavailable'))
      .mockResolvedValueOnce({ id: 91 })
    const wrapper = await mountNewChat({ gatewayResponse: [publicGateway] })

    await startChatButton(wrapper).trigger('click')
    await flushPromises()
    await startChatButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.createCopilotSession).toHaveBeenCalledTimes(2)
    const firstKey = mocks.createCopilotSession.mock.calls[0][0].idempotency_key
    const secondKey = mocks.createCopilotSession.mock.calls[1][0].idempotency_key
    expect(firstKey).toBeTruthy()
    expect(secondKey).toBe(firstKey)
    expect(mocks.routerReplace).toHaveBeenCalledWith({
      path: '/insight/copilot',
      query: { session: '91' },
    })
    wrapper.unmount()
  })

  it('keeps the warning theme-aware and safe to wrap on narrow screens', () => {
    expect(componentSource).toContain(
      'background: color-mix(in srgb, var(--color-warning) 10%, var(--color-card-bg))',
    )
    expect(componentSource).toContain(
      'border: 1px solid color-mix(in srgb, var(--color-warning) 35%, var(--color-card-bg))',
    )
    expect(componentSource).toContain('width: 100%')
    expect(componentSource).toContain('box-sizing: border-box')
    expect(componentSource).toContain('overflow-wrap: anywhere')
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__).each(['owner', 'admin', 'operator'])(
    'hides the entire privacy card and summary for Personal Edition %s and submits the bound context',
    async role => {
      currentUser.value!.access_profile!.organization_mode = 'personal'
      currentUser.value!.access_profile!.role = role
      mocks.createCopilotSession.mockResolvedValue({ id: 91 })
      const wrapper = await mountNewChat()
      expect(wrapper.text()).not.toContain(en.insight.copilot.dataPrivacy)
      expect(wrapper.text()).not.toContain(en.insight.copilot.gatewayPrivateTitle)
      expect(wrapper.text()).toContain(en.insight.copilot.detailsDataSource)
      expect(mocks.listCopilotGatewayOptions).not.toHaveBeenCalled()
      expect(mocks.selectManagedChatGateway).toHaveBeenCalledWith('knowledge_qa', expect.any(AbortSignal))
      const formOptions = mocks.useKnowledgeSourceForm.mock.calls.at(-1)![2]
      const previewOptions = mocks.useCopilotSelectionPreview.mock.calls.at(-1)![0]
      expect(formOptions.snapshotGatewayLinkId.value).toBe(22)
      expect(formOptions.snapshotGatewaySelectionToken.value).toBe('signed-chat-context')
      expect(previewOptions.gatewaySelectionToken.value).toBe('signed-chat-context')
      await vi.waitFor(() => expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined())
      await startChatButton(wrapper).trigger('click')
      await flushPromises()
      expect(mocks.createCopilotSession).toHaveBeenCalledWith(expect.objectContaining({
        gateway_mode: 'auto', gateway_link_id: null,
        gateway_selection_token: 'signed-chat-context',
      }))
      wrapper.unmount()
    },
  )

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('offers a service retry instead of Gateway controls when Personal processing is unavailable', async () => {
    currentUser.value!.access_profile!.organization_mode = 'personal'
    mocks.selectManagedChatGateway.mockRejectedValueOnce(new Error('unavailable'))
    const wrapper = await mountNewChat()
    expect(wrapper.text()).toContain(en.insight.copilot.managedChatUnavailable)
    expect(wrapper.text()).not.toContain(en.insight.copilot.dataPrivacy)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    await wrapper.get('.el-alert button').trigger('click')
    await flushPromises()
    expect(startChatButton(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('reselects only after explicit Retry and preserves the create request identity', async () => {
    currentUser.value!.access_profile!.organization_mode = 'personal'
    mocks.createCopilotSession
      .mockRejectedValueOnce({ status: 409, code: 'INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED' })
      .mockResolvedValue({ id: 91 })
    const wrapper = await mountNewChat()
    await startChatButton(wrapper).trigger('click')
    await flushPromises()
    const originalKey = mocks.createCopilotSession.mock.calls[0][0].idempotency_key
    expect(mocks.selectManagedChatGateway).toHaveBeenCalledTimes(1)
    expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(en.insight.copilot.managedChatUnavailable)
    mocks.selectManagedChatGateway.mockResolvedValue({
      gateway_link_id: 11, gateway_selection_token: 'refreshed-context', expires_in: 7200,
    })
    await wrapper.get('.el-alert button').trigger('click')
    await flushPromises()
    expect(mocks.createCopilotSession).toHaveBeenCalledTimes(1)
    await startChatButton(wrapper).trigger('click')
    await flushPromises()
    expect(mocks.createCopilotSession).toHaveBeenLastCalledWith(expect.objectContaining({
      idempotency_key: originalKey, gateway_selection_token: 'refreshed-context',
    }))
    expect(mocks.routerReplace).toHaveBeenCalledWith({ path: '/insight/copilot', query: { session: '91' } })
    wrapper.unmount()
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__).each(['form', 'preview'])(
    'offers service recovery for current %s errors, ignoring stale contexts and quota refusals',
    async source => {
      currentUser.value!.access_profile!.organization_mode = 'personal'
      const wrapper = await mountNewChat()
      const callback = source === 'form'
        ? mocks.useKnowledgeSourceForm.mock.calls.at(-1)![2].onSnapshotGatewayError
        : mocks.useCopilotSelectionPreview.mock.calls.at(-1)![0].onGatewayError
      const error = { status: 409, code: 'INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED' }
      expect(callback(error, 'older-context')).toBe(false)
      expect(callback({ status: 403, code: 'AUTH.FORBIDDEN' }, 'signed-chat-context')).toBe(false)
      expect(callback({ status: 400, code: 'SUBSCRIPTION.QUOTA_EXCEEDED' }, 'signed-chat-context')).toBe(false)
      expect(callback(error, 'signed-chat-context')).toBe(true)
      await flushPromises()
      expect(startChatButton(wrapper).attributes('disabled')).toBeDefined()
      expect(wrapper.find('.el-alert button').exists()).toBe(true)
      expect(mocks.selectManagedChatGateway).toHaveBeenCalledTimes(1)
      wrapper.unmount()
    },
  )

  it.runIf(__HFL_EXTENSIONS_FRONTEND__).each([
    { status: 400, code: 'SUBSCRIPTION.QUOTA_EXCEEDED' },
    { status: 503, code: 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE' },
    { status: 403, code: 'AUTH.FORBIDDEN' },
  ])('never reselects to evade quota or authorization failure: %j', async error => {
    currentUser.value!.access_profile!.organization_mode = 'personal'
    mocks.createCopilotSession.mockRejectedValue(error)
    const wrapper = await mountNewChat()
    await startChatButton(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.find('.el-alert button').exists()).toBe(false)
    expect(mocks.selectManagedChatGateway).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
