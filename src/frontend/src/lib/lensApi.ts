import { getEffectiveOrgKey } from '../composables/useAuth'
import { api, isAbortError } from './api'
import type { DocumentConversion, SessionDataContext } from './conversionSummary'
import type { AppErrorShape } from './errors'
import type { BackupSnapshotBrowserEntry } from './protectionBackupConfigApi'
import { asList, unwrapApiPayload } from './parse'

const API_BASE = import.meta.env.VITE_API_BASE?.toString() || ''
// The first read is immediate; bounded backoff keeps the picker responsive
// without continuously polling a busy Reader.
const COPILOT_SNAPSHOT_BROWSE_POLL_DELAYS_MS = [150, 300, 500]
// The backend NodeTask watchdog is the terminal timeout. The browser must not
// turn a slow but healthy Reader task into a false failure.
const COPILOT_SNAPSHOT_BROWSE_SOFT_WAIT_POLLS = 120
const COPILOT_SNAPSHOT_BROWSE_SLOW_POLL_AFTER = 120
const COPILOT_SNAPSHOT_BROWSE_SLOW_POLL_DELAY_MS = 2000

export type LensApiScope = 'tenant' | 'platform'

let lensApiScope: LensApiScope = 'tenant'

export function setLensApiScope(scope: LensApiScope) {
  lensApiScope = scope
}

export function getLensApiScope(): LensApiScope {
  return lensApiScope
}

function lensUrl(relative: string): string {
  const clean = relative.replace(/^\//, '')
  if (lensApiScope === 'platform') {
    // platform-ops routes are registered without a trailing slash.
    const noTrailing = clean.replace(/\/+$/, '')
    return `/api/v1/platform-ops/lens/${noTrailing}`
  }
  return `/api/v1/lens/${clean}`
}

function lensHeaders(extra?: Record<string, string>): Record<string, string> {
  if (lensApiScope === 'platform') {
    return { ...(extra || {}) }
  }
  return orgHeaders(extra)
}

function orgHeaders(extra?: Record<string, string>): Record<string, string> {
  return {
    'X-Org-Key': getEffectiveOrgKey(),
    ...(extra || {}),
  }
}

function lensPayload<T>(raw: unknown): T {
  return unwrapApiPayload<T>(raw)
}

function lensList<T>(raw: unknown): T[] {
  return asList<T>(unwrapApiPayload(raw))
}

export type LensHealth = {
  app: string
  status: string
  lens: {
    configured: boolean
    reachable: boolean
    authenticated?: boolean
    base_url?: string
  }
}

export type LensLlmConfig = {
  uuid: string
  provider?: string
  name?: string
  config?: {
    model?: string
    api_base?: string
    api_key?: string
    [key: string]: unknown
  }
  is_active?: boolean
  is_default?: boolean
  is_default_agent?: boolean
  is_default_multimodal?: boolean
  order?: number
  scope?: string
}

export type LensCopilotReadiness = {
  active_models: LensLlmConfig[]
  default_agent_model_ref: string | null
  default_multimodal_model_ref: string | null
}

export type LensAnalysisType = 'knowledge_qa' | 'code_analysis'
export type LensAnalysisMode = 'fast' | 'standard' | 'deep'

export type LensCopilotUsageSummary = {
  estimated_cost: number | null
  cost_currency: string
  total_tokens: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  reasoning_tokens: number
  model_calls: number
  q_and_a_requests: number
  average_cost_per_q_and_a: number | null
}

export type LensCopilotUsageTrend = {
  bucket: string | null
  total_calls: number
  total_prompt_tokens: number
  total_completion_tokens: number
  total_tokens: number
  total_cached_tokens: number
  total_reasoning_tokens: number
  total_cost: number | null
}

export type LensCopilotUsageItem = {
  run_uuid: string
  time: string
  chat_id: number | null
  chat_title: string
  chat_available: boolean
  backup_source_name: string
  scope_summary: string
  question: string
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  reasoning_tokens: number
  total_tokens: number
  model_calls: number
  estimated_cost: number | null
  cost_currency: string
  status: string
}

export type LensCopilotUsageOverview = {
  period: { start_date: string; end_date: string }
  summary: LensCopilotUsageSummary
  trend: LensCopilotUsageTrend[]
  by_backup_source: Array<{
    backup_source_name: string
    q_and_a_requests: number
    model_calls: number
    total_tokens: number
    estimated_cost: number | null
  }>
  backup_sources?: string[]
  results: LensCopilotUsageItem[]
  total: number
  page: number
  page_size: number
  data_freshness: {
    last_source_sync_at: string | null
    pending_runs: number
  }
}

export type LensCopilotUsageDetail = LensCopilotUsageItem & {
  answer?: string
  models_used?: string[]
  content_available?: boolean
  snapshot_created_at: string | null
  source_scopes: Array<{
    source_path: string
    backup_snapshot_directory_id?: number
    path_type?: 'dir' | 'file' | 'unknown'
  }>
  gateway_mode: 'auto' | 'manual' | string
  gateway_name: string
  started_at: string | null
  finished_at: string | null
  error: string
  call_details: Array<{
    call: number
    prompt_tokens: number
    completion_tokens: number
    cached_tokens: number
    reasoning_tokens: number
    total_tokens: number
    estimated_cost: number | null
  }>
}

export type LensIngestPolicy = {
  document: boolean
  embedded_image: boolean
  image: boolean
  document_model_ref?: string | null
  vision_model_ref?: string | null
  max_images: number
  max_file_size_mb: number
  max_pages: number
  pdf_extract_images: boolean
  pdf_extract_images_on_text_pages: boolean
  pdf_render_scanned_pages: boolean
  pdf_max_pages: number
  pdf_max_images_per_page: number
  pdf_render_dpi: number
  pdf_min_text_chars: number
  pdf_min_image_area_ratio: number
}

export type LensKnowledgeSource = {
  id: number
  name: string
  organization_id?: number
  organization_key?: string
  organization_name?: string
  gateway: number
  gateway_name: string
  backup_source_snapshot_id: number | null
  backup_snapshot_directory_id: number | null
  source_path: string
  source_scopes_json?: KnowledgeSourceScope[]
  mount_path_on_gateway: string
  workspace_path_on_lensnode: string
  linked_version_mode: 'latest' | 'pinned'
  pinned_snapshot_id: number | null
  sl_assistant_uuid: string | null
  sl_datasource_uuid: string | null
  sl_lensnode_uuid: string | null
  status: 'syncing' | 'ready' | 'degraded' | 'error' | 'paused' | string
  status_detail: string
  sync_phase?: string
  sync_state_json?: Record<string, unknown>
  document_conversion?: DocumentConversion | null
  last_restore_record_id?: number | null
  ingest_policy?: LensIngestPolicy
  ingest_summary?: string
  scan_enabled: boolean
  created_at: string
  updated_at: string
}

export type LensGatewayInsight = {
  id: number
  name: string
  role: string
  status: string
  ip_address: string | null
  ai_enabled: boolean
  sl_lensnode_uuid: string | null
  lensnode_status: string | null
  knowledge_source_count: number
  workspace_root: string
  sidecar_status: string
  scope?: string
  origin?: 'user' | 'platform' | 'external' | 'system' | string
  gateway_link_id?: number | null
  managed_by_hfl?: boolean
  hfl_agent_online?: boolean
  hfl_managed?: boolean
  hfl_agent_capabilities_ready?: boolean
  hfl_sidecar_online?: boolean
  hfl_usable?: boolean
  copilot_eligible?: boolean
  readiness_reason?: string
  sl_runtime_status?: string
  owner_user_id?: number | null
  owner_username?: string
  created_by_id?: number | null
  created_by_username?: string
  owner_organization_id?: number | null
  organization_key?: string
  organization_name?: string
  is_platform_default?: boolean
  organization?: number
  metadata?: Record<string, unknown>
  version?: string | null
  os_name?: string
  created_at?: string
  updated_at?: string
  routable?: boolean
  availability?: import('../types/node').Availability
  availability_updated_at?: string | null
  last_seen_at?: string | null
  lifecycle?: unknown
  workload?: unknown
  sl_name?: string
  sl_status?: string
  sl_workspace_path?: string
  sl_agent_version?: string
  sl_last_heartbeat_at?: string | null
  sl_registered_at?: string | null
  sl_tasks?: { name: string; title: string }[]
  agent_release?: import('../types/node').AgentReleaseStatus | null
}

export type LensGatewayDirectoryPage = {
  count: number
  page: number
  page_size: number
  results: LensGatewayInsight[]
}

export const GATEWAY_DIRECTORY_STATUS_FIELDS = [
  'ai_enabled', 'lensnode_status', 'sidecar_status',
  'hfl_managed', 'hfl_agent_online', 'hfl_agent_capabilities_ready',
  'hfl_sidecar_online', 'hfl_usable', 'copilot_eligible', 'readiness_reason',
  'sl_runtime_status', 'sl_name', 'sl_status', 'sl_workspace_path',
  'sl_agent_version', 'sl_last_heartbeat_at', 'sl_registered_at', 'sl_tasks',
  'availability', 'availability_updated_at', 'routable', 'last_seen_at',
] as const satisfies readonly (keyof LensGatewayInsight)[]

export type LensGatewayDirectoryStatus = Pick<
  LensGatewayInsight, 'id' | 'gateway_link_id' | 'sl_lensnode_uuid'
> & Partial<Pick<LensGatewayInsight, typeof GATEWAY_DIRECTORY_STATUS_FIELDS[number]>>

export type SlLensnodeTask = {
  name: string
  title: string
}

export type LensAssistant = {
  uuid: string
  name: string
  slug: string
  status: string
  visibility_scope?: 'user' | 'organization'
  lensnode_uuid?: string | null
  selected_task?: string
  selected_task_title?: string
  selected_dir?: string
  datasource_bindings?: Array<{
    datasource_uuid?: string
    mount_name?: string
    required?: boolean
  }>
  agent_model_ref?: string | null
  multimodal_model_ref?: string | null
  deep_thinking?: boolean
  supports_document_attachments?: boolean
  knowledge_source_id?: number | null
  knowledge_source_name?: string | null
  knowledge_source_status?: string | null
  gateway_name?: string | null
  organization_id?: number
  organization_key?: string
  organization_name?: string
}

export type LensCopilotAssistant = LensAssistant & {
  gateway_name?: string
  source_path?: string
}

export type LensSessionLink = {
  id: number
  title: string
  knowledge_source: number | null
  knowledge_source_name: string | null
  sl_session_uuid: string | null
  sl_assistant_uuid: string | null
  assistant_name?: string | null
  selected_task?: string | null
  agent_model_ref: string | null
  multimodal_model_ref?: string | null
  analysis_type?: LensAnalysisType | null
  analysis_mode?: LensAnalysisMode
  backup_config_id: number | null
  backup_source_name: string | null
  backup_source_snapshot_id: number | null
  snapshot_created_at: string | null
  snapshot_size_bytes: number | null
  source_scopes_json: Array<{
    backup_snapshot_directory_id: number
    source_path: string
    path_type?: 'dir' | 'file' | 'unknown'
  }>
  gateway_link: number | null
  gateway_selection_mode: 'auto' | 'manual' | string
  gateway_name: string | null
  gateway_scope: string | null
  status: string
  lifecycle_status?: 'provisioning' | 'ready' | 'failed' | 'deleting' | 'deleted' | string
  lifecycle_error?: string
  lifecycle_error_code?: string
  lifecycle_error_message?: string
  lifecycle_error_retryable?: boolean
  lifecycle_error_meta?: Record<string, unknown>
  provision_phase?: string
  provision_detail?: string
  queue_position?: number
  queue_ahead?: number
  cleanup_intent?: 'none' | 'reset_for_retry' | 'delete_session' | string
  cleanup_status?: 'none' | 'pending' | 'running' | 'blocked' | 'complete' | string
  force_delete_available?: boolean
  force_delete_reason?: string
  preparation_progress?: {
    reused_data: boolean
    assistant_state?: 'waiting' | 'configuring' | 'opening_session' | 'retrying' | null
    restore: {
      status: string
      phase: string
      progress_percent: number | null
      bytes_done: number | null
      bytes_total: number | null
      eta_seconds: number | null
    } | null
  } | null
  document_conversion?: DocumentConversion | null
  data_context?: SessionDataContext | null
  data_update?: {
    status: 'idle' | 'pending' | 'running' | 'failed' | 'complete' | string
    phase: string
    applied_snapshot_id: number | null
    target_snapshot_id: number | null
    error: string
    auto_update_enabled?: boolean
    auto_update_error?: string
  } | null
  last_message_at: string | null
  last_assistant_message_at: string | null
  last_viewed_at: string | null
  has_unread: boolean
  has_shareable_answer?: boolean
  pinned_at?: string | null
  active_run_uuid?: string | null
  active_run_status?: string | null
  created_at: string
  updated_at: string
}

export type LensChatDataFreshness = NonNullable<LensSessionLink['data_update']> & {
  auto_update_enabled: boolean
  newer_snapshot_available: boolean
  applied_snapshot_at: string | null
  target_snapshot_at: string | null
  shared_chat_count: number
}

export type LensCopilotActiveRun = {
  uuid: string
  status: string
  partial_content?: string
  thinking?: LensChatThinkingStep[]
  thinking_detail?: LensChatMessage['thinking']
  citations?: LensCitation[]
  planned_evidence?: LensPlannedEvidence
  outcome?: string | null
  termination_detail?: Record<string, unknown>
  error?: string
  started_at?: string | null
  elapsed_anchor_at?: string | null
}

export type LensCopilotResponseState = {
  status: 'idle' | 'submitting' | 'queued' | 'running' | 'streaming' | 'awaiting_user_input' | string
  started_at?: string | null
  question?: string
}

export type LensCopilotSyncResponse = {
  session_id: number
  messages: LensChatMessage[]
  active_run: LensCopilotActiveRun | null
  response_state?: LensCopilotResponseState
  run_outcomes: LensCopilotRunOutcome[]
  lifecycle_status?: string
  lifecycle_error?: string
  lifecycle_error_code?: string
  lifecycle_error_message?: string
  lifecycle_error_retryable?: boolean
  lifecycle_error_meta?: Record<string, unknown>
  last_assistant_message_at?: string | null
  has_unread?: boolean
}

export type LensCopilotRunOutcome = {
  run_uuid: string
  status: 'failed' | 'cancelled' | string
  error_code: string
  message: string
  finished_at?: string | null
}

export type LensRun = {
  uuid: string
  status: string
  error?: string
}

export type LensChatThinkingStep = {
  ts?: string
  delegated_run_uuid?: string
  id?: string
  type?: string
  kind?: string
  stage_kind?: string
  structured?: boolean
  visibility?: string
  status?: string
  outcome?: string
  termination_detail?: Record<string, unknown>
  agent_event?: string
  activity?: string
  message?: string
  display_message?: string
  summary?: string
  path?: string
  query?: string
  plan?: string
  tokens?: number
  input_tokens?: number
  output_tokens?: number
  duration_ms?: number
  tool_name?: string
  error?: string
  event_type?: string
  payload?: Record<string, unknown>
  assistant_name?: string
  delegated_task?: string
  parent_id?: string
}

export type LensChatAttachment = {
  uuid: string
  url?: string
  kind: 'image' | 'document' | string
  mime_type?: string
  width?: number | null
  height?: number | null
  byte_size?: number
  original_name?: string
  order?: number
  expires_at?: string
}

export type LensRunOutputFile = {
  uuid: string
  url?: string
  filename: string
  content_type?: string
  byte_size?: number
}

export type LensRunFeedback = 'positive' | 'negative'

export type LensRunFeedbackResponse = {
  feedback: LensRunFeedback | ''
  feedback_updated_at: string | null
}

export type LensCitation = {
  id: string
  project?: string
  repository?: string
  revision?: string
  path?: string
  symbol?: string
  supports?: string
  start_line?: number
  end_line?: number
  highlight_start_line?: number
  highlight_end_line?: number
  [key: string]: unknown
}

export type LensPlannedEvidence = {
  sufficient?: boolean
  planner_rejection_reason?: string
  gap_categories?: string[]
  [key: string]: unknown
}

export type LensSharedQAFile = {
  uuid: string
  url: string
  filename: string
  content_type?: string
  byte_size?: number
  order?: number
}

export type LensSharedQA = {
  uuid?: string
  run_uuid?: string
  title: string
  question: string
  answer: string
  assistant_name?: string
  assistant_slug?: string
  input_attachments?: LensSharedQAFile[]
  output_files?: LensSharedQAFile[]
  published_at?: string
  view_count?: number
  share_path?: string
  pdf_url?: string
}

export type LensCopilotShareCandidate = {
  shared_run_uuids?: string[]
  shareable: boolean
  run_uuid?: string
  question?: string
  answer?: string
  share?: LensSharedQA | null
}

export type LensChatMessage = {
  uuid?: string
  role: 'user' | 'assistant' | 'system'
  content?: string
  sequence?: number
  run?: string
  created_at?: string
  completed_at?: string | null
  thinking?: {
    duration_seconds?: number | null
    steps?: LensChatThinkingStep[]
    outcome?: string | null
    status?: string
    clarification_answered_at?: string | null
    termination_detail?: Record<string, unknown>
  }
  citations?: LensCitation[]
  planned_evidence?: LensPlannedEvidence
  attachments?: LensChatAttachment[]
  output_files?: LensRunOutputFile[]
  feedback?: LensRunFeedback | null
  feedback_updated_at?: string | null
}

export async function fetchLensHealth(params?: { signal?: AbortSignal }): Promise<LensHealth> {
  // Bridge connectivity is global — always use the tenant lens_bridge health endpoint,
  // even when Engine UI is in platform API scope.
  return api<LensHealth>('/api/v1/lens/health', { headers: orgHeaders(), signal: params?.signal })
}

export async function listLensModels(): Promise<LensLlmConfig[]> {
  const raw = await api(lensUrl('models/'), { headers: lensHeaders() })
  return lensList<LensLlmConfig>(raw)
}

export async function fetchCopilotReadiness(): Promise<LensCopilotReadiness> {
  const raw = await api(lensUrl('copilot/readiness/'), { headers: lensHeaders() })
  return lensPayload<LensCopilotReadiness>(raw)
}

export type LensOrgSettings = {
  default_agent_model_ref: string | null
  default_multimodal_model_ref: string | null
}

export async function fetchLensOrgSettings(): Promise<LensOrgSettings> {
  const raw = await api(lensUrl('settings/'), { headers: lensHeaders() })
  return lensPayload<LensOrgSettings>(raw)
}

export async function setLensDefaultAgentModel(modelRef: string | null): Promise<LensOrgSettings> {
  const raw = await api(lensUrl('settings/'), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify({ default_agent_model_ref: modelRef }),
  })
  return lensPayload<LensOrgSettings>(raw)
}

export async function setLensDefaultMultimodalModel(modelRef: string | null): Promise<LensOrgSettings> {
  const raw = await api(lensUrl('settings/'), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify({ default_multimodal_model_ref: modelRef }),
  })
  return lensPayload<LensOrgSettings>(raw)
}

export async function fetchLensModelProviders(): Promise<unknown> {
  const raw = await api(lensUrl('models/providers/'), { headers: lensHeaders() })
  return lensPayload(raw)
}

export async function fetchLensModelCatalog(): Promise<unknown> {
  const raw = await api(lensUrl('models/catalog/'), { headers: lensHeaders() })
  return lensPayload(raw)
}

export async function fetchLensModelDetail(uuid: string): Promise<LensLlmConfig> {
  const raw = await api(lensUrl(`models/${uuid}/`), { headers: lensHeaders() })
  return lensPayload<LensLlmConfig>(raw)
}

export async function createLensModel(body: Record<string, unknown>): Promise<LensLlmConfig> {
  const raw = await api(lensUrl('models/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensLlmConfig>(raw)
}

export async function updateLensModel(uuid: string, body: Record<string, unknown>): Promise<LensLlmConfig> {
  const raw = await api(lensUrl(`models/${uuid}/`), {
    method: 'PUT',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensLlmConfig>(raw)
}

export async function patchLensModel(uuid: string, body: Record<string, unknown>): Promise<LensLlmConfig> {
  const raw = await api(lensUrl(`models/${uuid}/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensLlmConfig>(raw)
}

export async function deleteLensModel(uuid: string): Promise<void> {
  await api(lensUrl(`models/${uuid}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export async function testLensModel(body: Record<string, unknown>): Promise<unknown> {
  const raw = await api(lensUrl('models/test/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload(raw)
}

export async function testSavedLensModel(uuid: string): Promise<unknown> {
  const raw = await api(lensUrl(`models/${uuid}/test-call/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify({}),
  })
  return lensPayload(raw)
}

export async function listKnowledgeSources(): Promise<LensKnowledgeSource[]> {
  const raw = await api(lensUrl('knowledge-sources/'), { headers: lensHeaders() })
  return lensList<LensKnowledgeSource>(raw)
}

export async function listLensBackupSourceSnapshots(params: {
  organization_key: string
  page?: number
  page_size?: number
  status?: string
  ordering?: string
  backup_config_id?: number
  snapshot_id?: number
  snapshot_uid?: string
  picker_sources?: boolean
  search?: string
}): Promise<{ count: number; results: import('./protectionBackupConfigApi').BackupSourceSnapshot[] }> {
  const qs = new URLSearchParams()
  qs.set('organization_key', params.organization_key.trim())
  if (params.page) qs.set('page', String(params.page))
  if (params.page_size) qs.set('page_size', String(params.page_size))
  if (params.status) qs.set('status', params.status)
  if (params.ordering) qs.set('ordering', params.ordering)
  if (params.backup_config_id) qs.set('backup_config_id', String(params.backup_config_id))
  if (params.snapshot_id) qs.set('snapshot_id', String(params.snapshot_id))
  if (params.snapshot_uid) qs.set('snapshot_uid', params.snapshot_uid)
  if (params.picker_sources) qs.set('picker_sources', '1')
  if (params.search) qs.set('search', params.search)
  const raw = await api(lensUrl(`backup-source-snapshots?${qs.toString()}`), {
    headers: lensHeaders(),
  })
  const data = unwrapApiPayload<Record<string, unknown>>(raw)
  const results = asList<import('./protectionBackupConfigApi').BackupSourceSnapshot>(data)
  const count = typeof data.count === 'number' ? data.count : results.length
  return { count, results }
}

export async function listLensBackupSourcePickerSources(params: {
  organization_key: string
  page: number
  page_size: number
  search?: string
}): Promise<{
  count: number
  results: import('./protectionBackupConfigApi').BackupSourcePickerSource[]
}> {
  const qs = new URLSearchParams({
    organization_key: params.organization_key.trim(),
    picker_sources: '1',
    page: String(params.page),
    page_size: String(params.page_size),
  })
  if (params.search) qs.set('search', params.search)
  const raw = await api(lensUrl(`backup-source-snapshots?${qs.toString()}`), {
    headers: lensHeaders(),
  })
  const data = unwrapApiPayload<Record<string, unknown>>(raw)
  return {
    count: typeof data.count === 'number' ? data.count : 0,
    results: asList<import('./protectionBackupConfigApi').BackupSourcePickerSource>(data),
  }
}

export async function getLensBackupSourceSnapshot(
  id: number,
  organizationKey: string,
): Promise<import('./protectionBackupConfigApi').BackupSourceSnapshot> {
  const qs = new URLSearchParams()
  qs.set('organization_key', organizationKey.trim())
  const raw = await api(lensUrl(`backup-source-snapshots/${id}?${qs.toString()}`), {
    headers: lensHeaders(),
  })
  return lensPayload(raw)
}

export type KnowledgeSourceScope = {
  source_path: string
  backup_snapshot_directory_id: number
}

function knowledgeSourceRequestBody<
  T extends { ingest_policy?: LensIngestPolicy },
>(body: T): T {
  if (!body.ingest_policy) return body
  const tenantPolicy = { ...body.ingest_policy }
  delete tenantPolicy.document_model_ref
  delete tenantPolicy.vision_model_ref
  return { ...body, ingest_policy: tenantPolicy } as T
}

export async function createKnowledgeSource(body: {
  name: string
  gateway: number
  source_path: string
  backup_source_snapshot_id?: number | null
  backup_snapshot_directory_id?: number | null
  source_scopes?: KnowledgeSourceScope[]
  linked_version_mode?: 'latest' | 'pinned'
  pinned_snapshot_id?: number | null
  scan_enabled?: boolean
  ingest_policy?: LensIngestPolicy
  organization_key?: string
}): Promise<LensKnowledgeSource> {
  const raw = await api(lensUrl('knowledge-sources/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(knowledgeSourceRequestBody(body)),
  })
  return lensPayload<LensKnowledgeSource>(raw)
}

export async function fetchKnowledgeSource(id: number): Promise<LensKnowledgeSource> {
  const raw = await api(lensUrl(`knowledge-sources/${id}/`), { headers: lensHeaders() })
  return lensPayload<LensKnowledgeSource>(raw)
}

export async function patchKnowledgeSource(
  id: number,
  body: {
    name?: string
    linked_version_mode?: 'latest' | 'pinned'
    pinned_snapshot_id?: number | null
    scan_enabled?: boolean
    ingest_policy?: LensIngestPolicy
  },
): Promise<LensKnowledgeSource> {
  const raw = await api(lensUrl(`knowledge-sources/${id}/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(knowledgeSourceRequestBody(body)),
  })
  return lensPayload<LensKnowledgeSource>(raw)
}

export async function syncKnowledgeSource(id: number): Promise<LensKnowledgeSource> {
  const raw = await api(lensUrl(`knowledge-sources/${id}/sync/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensKnowledgeSource>(raw)
}

export async function deleteKnowledgeSource(id: number): Promise<void> {
  await api(lensUrl(`knowledge-sources/${id}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export async function listLensGateways(params?: {
  organization_key?: string
  signal?: AbortSignal
}): Promise<LensGatewayInsight[]> {
  const qs = new URLSearchParams()
  if (params?.organization_key?.trim()) qs.set('organization_key', params.organization_key.trim())
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const raw = await api(lensUrl(`gateways${suffix}`), {
    headers: lensHeaders(), signal: params?.signal,
  })
  return lensList<LensGatewayInsight>(raw)
}

export async function listLensGatewayDirectory(params: {
  page: number
  page_size: number
  search?: string
  signal?: AbortSignal
}): Promise<LensGatewayDirectoryPage> {
  const qs = new URLSearchParams({
    page: String(params.page),
    page_size: String(params.page_size),
  })
  if (params.search?.trim()) qs.set('search', params.search.trim())
  // The authoritative private directory is always tenant scoped, even if a
  // background platform request changed the module's compatibility scope.
  const raw = await api(`/api/v1/lens/gateways/directory/?${qs.toString()}`, {
    headers: orgHeaders(),
    signal: params.signal,
  })
  const data = unwrapApiPayload<Record<string, unknown>>(raw)
  const results = asList<LensGatewayInsight>(data)
  return {
    count: Number(data.count) || 0,
    page: Number(data.page) || params.page,
    page_size: Number(data.page_size) || params.page_size,
    results,
  }
}

export async function refreshLensGatewayDirectoryStatus(params: {
  gateway_ids: number[]
  force?: boolean
  signal?: AbortSignal
}): Promise<LensGatewayDirectoryStatus[]> {
  const raw = await api('/api/v1/lens/gateways/directory-status/', {
    method: 'POST',
    headers: orgHeaders(),
    signal: params.signal,
    body: JSON.stringify({
      gateway_ids: params.gateway_ids,
      force: params.force === true,
    }),
  })
  return lensList<LensGatewayDirectoryStatus>(raw)
}

export async function enableGatewayAi(
  gatewayId: number,
  name?: string,
): Promise<GatewayAiStatus> {
  const raw = await api(lensUrl(`gateways/${gatewayId}/enable-ai/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(name ? { name } : {}),
  })
  return lensPayload<GatewayAiStatus>(raw)
}

export type GatewayAiStatus = {
  gateway_id: number
  ai_enabled?: boolean
  sl_lensnode_uuid: string | null
  sidecar_status: string
  workspace_root: string
  sl_name?: string
  sl_status?: string
  sl_workspace_path?: string
  sl_agent_version?: string
  sl_last_heartbeat_at?: string | null
  sl_registered_at?: string | null
  sl_tasks?: SlLensnodeTask[]
  lensnode_token?: string | null
}

export type GatewayChatWorkload = {
  gateway_link_id: number
  gateway_id: number
  gateway_name: string
  gateway_scope: 'platform' | 'organization' | 'user' | string
  chat_prepare_concurrency: number
  chat_queue_capacity: number
  active_chat_preparations: number
  queued_chat_preparations: number
  oldest_queued_at: string | null
}

export async function fetchGatewayAiStatus(gatewayId: number): Promise<GatewayAiStatus> {
  const raw = await api(lensUrl(`gateways/${gatewayId}/ai/`), { headers: lensHeaders() })
  return lensPayload<GatewayAiStatus>(raw)
}

export async function fetchGatewayChatWorkload(
  gatewayId: number,
  options?: { signal?: AbortSignal },
): Promise<GatewayChatWorkload> {
  const raw = await api(lensUrl(`gateways/${gatewayId}/chat-workload/`), {
    headers: lensHeaders(),
    signal: options?.signal,
  })
  return lensPayload<GatewayChatWorkload>(raw)
}

export async function patchGatewayChatWorkload(
  gatewayId: number,
  settings: Pick<GatewayChatWorkload, 'chat_prepare_concurrency' | 'chat_queue_capacity'>,
): Promise<GatewayChatWorkload> {
  const raw = await api(lensUrl(`gateways/${gatewayId}/chat-workload/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(settings),
  })
  return lensPayload<GatewayChatWorkload>(raw)
}

export type GatewayDirectoryBrowserEntry = {
  name: string
  path: string
  type: 'dir' | 'file' | string
  size_bytes: number
  modified_at?: string | null
  downloadable: boolean
  has_children?: boolean | null
}

export type GatewayDirectoryBrowseResult = {
  gateway_id: number
  path: string
  root_path: string
  parent_path: string
  entries: GatewayDirectoryBrowserEntry[]
  has_more: boolean
  next_cursor: string
}

export async function browseGatewayDirectory(
  gatewayId: number,
  params?: { path?: string; limit?: number; organization_key?: string },
): Promise<GatewayDirectoryBrowseResult> {
  const qs = new URLSearchParams()
  if (params?.path) qs.set('path', params.path)
  if (params?.limit != null) qs.set('limit', String(params.limit))
  if (params?.organization_key?.trim()) qs.set('organization_key', params.organization_key.trim())
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const raw = await api(lensUrl(`gateways/${gatewayId}/browse/${suffix}`), { headers: lensHeaders() })
  return lensPayload<GatewayDirectoryBrowseResult>(raw)
}

export async function listLensAssistants(): Promise<LensAssistant[]> {
  const raw = await api(lensUrl('assistants/'), { headers: lensHeaders() })
  return lensList<LensAssistant>(raw)
}

export async function fetchLensAssistant(uuid: string): Promise<Record<string, unknown>> {
  const raw = await api(lensUrl(`assistants/${uuid}/`), { headers: lensHeaders() })
  return lensPayload<Record<string, unknown>>(raw)
}

export type LensAssistantKnowledgeSourceOption = {
  id: number
  name: string
  gateway_name: string
  status: string
  lensnode_uuid: string
  workspace_path_on_lensnode: string
  scope_paths: string[]
  indexed_paths: string[]
  sl_assistant_uuid: string | null
  sl_datasource_uuid: string | null
}

export type LensAssistantFormOptions = {
  lensnodes: { uuid: string; name?: string; dirs?: { path: string }[] }[]
  gateways: {
    gateway_id: number
    gateway_name: string
    lensnode_uuid: string
    workspace_root: string
    tasks: { name: string; title: string }[]
  }[]
  knowledge_sources: LensAssistantKnowledgeSourceOption[]
  skills: { uuid: string; name: string; slug: string; enabled: boolean }[]
  mcps: { uuid: string; name: string; transport: string; endpoint: string; enabled: boolean }[]
}

export async function fetchLensAssistantFormOptions(
  assistantUuid?: string | null,
  options?: { organization_key?: string },
): Promise<LensAssistantFormOptions> {
  const qs = new URLSearchParams()
  if (assistantUuid) qs.set('assistant_uuid', assistantUuid)
  if (options?.organization_key?.trim()) qs.set('organization_key', options.organization_key.trim())
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const path = assistantUuid || options?.organization_key
    ? `assistants/form-options${suffix}`
    : 'assistants/form-options/'
  const raw = await api(lensUrl(path), { headers: lensHeaders() })
  return lensPayload<LensAssistantFormOptions>(raw)
}

export async function createLensAssistant(body: Record<string, unknown>): Promise<Record<string, unknown>> {
  const raw = await api(lensUrl('assistants/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<Record<string, unknown>>(raw)
}

export async function updateLensAssistant(
  uuid: string,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const raw = await api(lensUrl(`assistants/${uuid}/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<Record<string, unknown>>(raw)
}

export async function deleteLensAssistant(uuid: string): Promise<void> {
  await api(lensUrl(`assistants/${uuid}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export type LensSkillDefinition = {
  content?: string
  description?: string
  markdown?: string
  skill_md?: string
}

export type LensSkill = {
  uuid: string
  name: string
  slug: string
  enabled: boolean
  definition?: string | LensSkillDefinition
}

export type LensMcpServer = {
  uuid: string
  name: string
  transport: string
  endpoint?: string
  config?: Record<string, unknown>
  enabled: boolean
}

export async function listLensSkills(): Promise<LensSkill[]> {
  const raw = await api(lensUrl('skills/'), { headers: lensHeaders() })
  return lensList<LensSkill>(raw)
}

export async function fetchLensSkill(uuid: string): Promise<LensSkill> {
  const raw = await api(lensUrl(`skills/${uuid}/`), { headers: lensHeaders() })
  return lensPayload<LensSkill>(raw)
}

export async function createLensSkill(body: Record<string, unknown>): Promise<LensSkill> {
  const raw = await api(lensUrl('skills/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSkill>(raw)
}

export async function updateLensSkill(uuid: string, body: Record<string, unknown>): Promise<LensSkill> {
  const raw = await api(lensUrl(`skills/${uuid}/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSkill>(raw)
}

export async function deleteLensSkill(uuid: string): Promise<void> {
  await api(lensUrl(`skills/${uuid}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export async function beautifyLensSkill(body: {
  name?: string
  content?: string
}): Promise<{ content: string }> {
  const raw = await api(lensUrl('skills/beautify/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<{ content: string }>(raw)
}

export async function listLensMcpServers(): Promise<LensMcpServer[]> {
  const raw = await api(lensUrl('mcp-servers/'), { headers: lensHeaders() })
  return lensList<LensMcpServer>(raw)
}

export async function fetchLensMcpServer(uuid: string): Promise<LensMcpServer> {
  const raw = await api(lensUrl(`mcp-servers/${uuid}/`), { headers: lensHeaders() })
  return lensPayload<LensMcpServer>(raw)
}

export async function createLensMcpServer(body: Record<string, unknown>): Promise<LensMcpServer> {
  const raw = await api(lensUrl('mcp-servers/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensMcpServer>(raw)
}

export async function updateLensMcpServer(
  uuid: string,
  body: Record<string, unknown>,
): Promise<LensMcpServer> {
  const raw = await api(lensUrl(`mcp-servers/${uuid}/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensMcpServer>(raw)
}

export async function deleteLensMcpServer(uuid: string): Promise<void> {
  await api(lensUrl(`mcp-servers/${uuid}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export async function listCopilotAssistants(): Promise<LensCopilotAssistant[]> {
  const raw = await api(lensUrl('copilot/assistants/'), { headers: lensHeaders() })
  return lensList<LensCopilotAssistant>(raw)
}

export async function listCopilotKnowledgeSources(): Promise<LensKnowledgeSource[]> {
  const raw = await api(lensUrl('copilot/knowledge-sources/'), { headers: lensHeaders() })
  return lensList<LensKnowledgeSource>(raw)
}

export async function listCopilotSessions(): Promise<LensSessionLink[]> {
  const raw = await api(lensUrl('copilot/sessions/'), { headers: lensHeaders() })
  return lensList<LensSessionLink>(raw)
}

export async function fetchCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/`), { headers: lensHeaders() })
  return lensPayload<LensSessionLink>(raw)
}

export async function fetchCopilotUsage(
  params: Record<string, string | number | undefined> = {},
): Promise<LensCopilotUsageOverview> {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value))
  }
  const suffix = query.size ? `?${query.toString()}` : ''
  const raw = await api(lensUrl(`copilot/usage/${suffix}`), { headers: lensHeaders() })
  return lensPayload<LensCopilotUsageOverview>(raw)
}

export async function fetchCopilotUsageDetail(
  runUuid: string,
  includeContent = false,
): Promise<LensCopilotUsageDetail> {
  const suffix = includeContent ? '?include_content=1' : ''
  // Request history is personal; never route detail reads through Admin APIs.
  const raw = await api(`/api/v1/lens/copilot/usage/${runUuid}/${suffix}`, { headers: orgHeaders() })
  return lensPayload<LensCopilotUsageDetail>(raw)
}

export type CreateCopilotSessionPayload = {
  idempotency_key: string
  title?: string
  backup_config_id: number
  backup_source_snapshot_id: number
  auto_update_enabled?: boolean
  source_scopes: Array<{
    backup_snapshot_directory_id: number
    source_path: string
    path_type?: 'dir' | 'file' | 'unknown'
  }>
  gateway_mode: 'auto' | 'manual'
  gateway_link_id?: number | null
  gateway_selection_token?: string
  analysis_type?: LensAnalysisType
  analysis_mode?: LensAnalysisMode
  agent_model_ref?: string | null
}

export async function createCopilotSession(body: CreateCopilotSessionPayload): Promise<LensSessionLink> {
  const raw = await api(lensUrl('copilot/sessions/'), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function createCopilotSessionFromExisting(
  sessionId: number,
  body: { idempotency_key: string; title?: string },
): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/new/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function updateCopilotChatData(
  sessionId: number,
  snapshotId: number,
): Promise<NonNullable<LensSessionLink['data_update']>> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/update-data/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify({ snapshot_id: snapshotId }),
  })
  return lensPayload<NonNullable<LensSessionLink['data_update']>>(raw)
}

export async function fetchCopilotChatDataFreshness(sessionId: number): Promise<LensChatDataFreshness | null> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/data-update-settings/`), { headers: lensHeaders() })
  return lensPayload<LensChatDataFreshness | null>(raw)
}

export async function setCopilotChatAutoUpdate(sessionId: number, enabled: boolean): Promise<LensChatDataFreshness> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/data-update-settings/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify({ auto_update_enabled: enabled }),
  })
  return lensPayload<LensChatDataFreshness>(raw)
}

export async function abandonCopilotChatDataUpdate(
  sessionId: number,
): Promise<NonNullable<LensSessionLink['data_update']>> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/abandon-update/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<NonNullable<LensSessionLink['data_update']>>(raw)
}

export type LensSnapshotBrowseTask = {
  task_id: string
  status: 'pending' | 'running' | 'success' | 'failed' | 'timeout' | 'canceled' | string
  error?: string
  error_code?: string
  retryable?: boolean
  entries?: BackupSnapshotBrowserEntry[]
  has_more?: boolean
  skipped_special_count?: number
}

export type LensSnapshotBrowseResult = {
  status: 'success'
  entries: BackupSnapshotBrowserEntry[]
  has_more: boolean
  skipped_special_count: number
} | {
  status: 'waiting'
  task_id: string
}

export async function startCopilotSnapshotBrowse(
  directoryId: number,
  params: {
    backupSourceSnapshotId: number
    gatewayLinkId: number
    gatewaySelectionToken?: string
    path?: string
    limit?: number
    organization_key?: string
  },
  signal?: AbortSignal,
): Promise<LensSnapshotBrowseTask> {
  const body: Record<string, unknown> = {
    directory_id: directoryId,
    backup_source_snapshot_id: params.backupSourceSnapshotId,
    gateway_link_id: params.gatewayLinkId,
    ...(params.gatewaySelectionToken ? { gateway_selection_token: params.gatewaySelectionToken } : {}),
    path: params?.path || '',
    limit: Math.max(1, Math.min(params?.limit || 500, 500)),
  }
  if (params.organization_key?.trim()) {
    body.organization_key = params.organization_key.trim()
  }
  const raw = await api(lensUrl('copilot/snapshot-browse/'), {
    method: 'POST',
    headers: lensHeaders(),
    signal,
    body: JSON.stringify(body),
  })
  return lensPayload<LensSnapshotBrowseTask>(raw)
}

export async function fetchCopilotSnapshotBrowse(
  taskId: string,
  signal?: AbortSignal,
  organizationKey?: string,
): Promise<LensSnapshotBrowseTask> {
  const qs = new URLSearchParams()
  if (organizationKey?.trim()) qs.set('organization_key', organizationKey.trim())
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const raw = await api(lensUrl(`copilot/snapshot-browse/${taskId}/${suffix}`), {
    headers: lensHeaders(),
    signal,
  })
  return lensPayload<LensSnapshotBrowseTask>(raw)
}

async function pollCopilotSnapshotBrowseTask(
  initialTask: LensSnapshotBrowseTask,
  signal?: AbortSignal,
  organizationKey?: string,
): Promise<LensSnapshotBrowseResult> {
  let task = initialTask
  let polls = 0
  while (task.status === 'pending' || task.status === 'running') {
    if (polls >= COPILOT_SNAPSHOT_BROWSE_SOFT_WAIT_POLLS && task.task_id) {
      return { status: 'waiting', task_id: task.task_id }
    }
    if (polls > 0) {
      const delay = polls >= COPILOT_SNAPSHOT_BROWSE_SLOW_POLL_AFTER
        ? COPILOT_SNAPSHOT_BROWSE_SLOW_POLL_DELAY_MS
        : COPILOT_SNAPSHOT_BROWSE_POLL_DELAYS_MS[
            Math.min(polls - 1, COPILOT_SNAPSHOT_BROWSE_POLL_DELAYS_MS.length - 1)
          ]
      await new Promise<void>((resolve, reject) => {
        if (signal?.aborted) {
          reject(new DOMException('Aborted', 'AbortError'))
          return
        }
        const onAbort = () => {
          window.clearTimeout(timer)
          reject(new DOMException('Aborted', 'AbortError'))
        }
        const timer = window.setTimeout(() => {
          signal?.removeEventListener('abort', onAbort)
          resolve()
        }, delay)
        signal?.addEventListener('abort', onAbort, { once: true })
      })
    }
    polls += 1
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError')
    }
    if (!task.task_id) {
      return { status: 'waiting', task_id: '' }
    }
    task = await fetchCopilotSnapshotBrowse(task.task_id, signal, organizationKey)
  }
  if (task.status !== 'success') {
    const errorCode = task.error_code || 'INSIGHT.SNAPSHOT_BROWSE_FAILED'
    throw <AppErrorShape>{
      status: task.retryable ? 503 : 409,
      message: task.error || 'Unable to browse the selected snapshot. Try again.',
      code: errorCode,
      errorCode,
      retryable: Boolean(task.retryable),
      detail: { task_id: task.task_id, status: task.status },
    }
  }
  return {
    status: 'success',
    entries: (task.entries || []).slice(0, 500),
    has_more: Boolean(task.has_more),
    skipped_special_count: Math.max(0, Number(task.skipped_special_count || 0)),
  }
}

export async function resumeCopilotSnapshotBrowse(
  taskId: string,
  signal?: AbortSignal,
  organizationKey?: string,
): Promise<LensSnapshotBrowseResult> {
  return pollCopilotSnapshotBrowseTask(
    await fetchCopilotSnapshotBrowse(taskId, signal, organizationKey),
    signal,
    organizationKey,
  )
}

export async function browseCopilotSnapshotDirectory(
  directoryId: number,
  params: {
    backupSourceSnapshotId: number
    gatewayLinkId: number
    gatewaySelectionToken?: string
    path?: string
    limit?: number
    organization_key?: string
  },
  signal?: AbortSignal,
): Promise<LensSnapshotBrowseResult> {
  const result = await pollCopilotSnapshotBrowseTask(
    await startCopilotSnapshotBrowse(directoryId, params, signal),
    signal,
    params.organization_key,
  )
  if (result.status === 'success') {
    return {
      ...result,
      entries: result.entries.slice(0, params?.limit || 500),
    }
  }
  return result
}

export type LensScopeSummary = {
  path_type: 'file' | 'dir'
  file_count: number
  size_bytes: number
  skipped_special_count: number
}

export type LensScopePreviewTask = {
  task_id: string | null
  status: 'pending' | 'running' | 'success' | 'failed' | 'timeout' | 'canceled' | string
  error?: string
  error_code?: string
  retryable?: boolean
  summary?: LensScopeSummary
}

export async function startCopilotScopePreview(body: {
  directory_id: number
  backup_source_snapshot_id: number
  gateway_link_id: number
  gateway_selection_token?: string
  source_path: string
  request_token: string
  attempt?: number
}, signal?: AbortSignal): Promise<LensScopePreviewTask> {
  const raw = await api(lensUrl('copilot/selection-preview/'), {
    method: 'POST',
    headers: lensHeaders(),
    signal,
    body: JSON.stringify(body),
  })
  return lensPayload<LensScopePreviewTask>(raw)
}

export async function fetchCopilotScopePreview(
  taskId: string,
  signal?: AbortSignal,
): Promise<LensScopePreviewTask> {
  const raw = await api(lensUrl(`copilot/selection-preview/${taskId}/`), {
    headers: lensHeaders(),
    signal,
  })
  return lensPayload<LensScopePreviewTask>(raw)
}

export async function cancelCopilotScopePreview(
  taskId: string,
  signal?: AbortSignal,
): Promise<void> {
  await api(lensUrl(`copilot/selection-preview/${taskId}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
    signal,
  })
}

export type LensAdmissionPreview = {
  gateway_scope: 'platform' | 'organization' | 'user' | string
  selection: {
    file_count: number
    size_bytes: number
  }
  selection_limits: {
    max_files: number
    max_bytes: number
  }
  capacity: {
    applicable: boolean
    scope?: 'organization_user'
    available?: boolean
    unlimited?: boolean
    used_bytes?: number | null
    remaining_bytes?: number | null
    after_create_bytes?: number | null
    usage_incomplete?: boolean
    unavailable_reason?: 'workspace_attribution'
  }
  admission: {
    allowed: boolean
    reasons: string[]
  }
}

export async function previewCopilotAdmission(body: {
  gateway_mode: 'auto' | 'manual'
  gateway_link_id?: number | null
  gateway_selection_token?: string
  file_count: number
  size_bytes: number
}, signal?: AbortSignal): Promise<LensAdmissionPreview> {
  const raw = await api(lensUrl('copilot/admission-preview/'), {
    method: 'POST',
    headers: lensHeaders(),
    signal,
    body: JSON.stringify(body),
  })
  const result = lensPayload<LensAdmissionPreview>(raw)
  const capacity = result?.capacity
  const nonnegative = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0
  const validLimit = (value: unknown) => value === -1 || nonnegative(value)
  if (
    !capacity || typeof capacity.applicable !== 'boolean'
    || !['platform', 'organization', 'user'].includes(result.gateway_scope)
    || capacity.applicable !== (result.gateway_scope === 'platform')
    || result.selection?.file_count !== body.file_count
    || result.selection?.size_bytes !== body.size_bytes
    || !validLimit(result.selection_limits?.max_files)
    || !validLimit(result.selection_limits?.max_bytes)
    || typeof result.admission?.allowed !== 'boolean'
    || !Array.isArray(result.admission?.reasons)
    || !result.admission.reasons.every((reason) => typeof reason === 'string')
    || result.admission.allowed !== (result.admission.reasons.length === 0)
    || (capacity.applicable && (
      capacity.scope !== 'organization_user'
      || typeof capacity.available !== 'boolean'
      || typeof capacity.unlimited !== 'boolean'
      || typeof capacity.usage_incomplete !== 'boolean'
      || (capacity.usage_incomplete ? capacity.used_bytes !== null : !nonnegative(capacity.used_bytes))
      || (capacity.available && !capacity.unlimited
        ? !nonnegative(capacity.remaining_bytes) || !nonnegative(capacity.after_create_bytes)
          || capacity.after_create_bytes !== Math.max(0, capacity.remaining_bytes! - body.size_bytes)
          || (result.admission.allowed && (
            body.size_bytes > capacity.remaining_bytes!
            || (body.size_bytes === 0 && capacity.remaining_bytes === 0)
          ))
        : capacity.remaining_bytes !== null || capacity.after_create_bytes !== null)
      || (!capacity.available && (capacity.unlimited || result.admission.allowed))
    ))
  ) {
    // An old/malformed deployment response must never become an implicit
    // Unlimited grant or enable creation without user-aware admission.
    throw new Error('Invalid Chat capacity preview.')
  }
  return result
}

export async function retryCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/retry/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function patchCopilotSession(
  sessionId: number,
  body: { agent_model_ref: string | null },
): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/model/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function patchCopilotSessionExecution(
  sessionId: number,
  body: {
    analysis_type?: LensAnalysisType
    analysis_mode?: LensAnalysisMode
    agent_model_ref?: string | null
  },
): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/execution/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify(body),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function renameCopilotSession(
  sessionId: number,
  title: string,
): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/title/`), {
    method: 'PATCH',
    headers: lensHeaders(),
    body: JSON.stringify({ title }),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function pinCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/pin/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function unpinCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/unpin/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function fetchCopilotShareCandidate(
  sessionId: number,
  runUuid?: string,
): Promise<LensCopilotShareCandidate> {
  const query = runUuid ? `?run_uuid=${encodeURIComponent(runUuid)}` : ''
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/share/${query}`), {
    headers: lensHeaders(),
  })
  return lensPayload<LensCopilotShareCandidate>(raw)
}

export async function createCopilotShare(
  sessionId: number,
  title: string,
  runUuid: string,
): Promise<LensSharedQA> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/share/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify({ title, run_uuid: runUuid }),
  })
  return lensPayload<LensSharedQA>(raw)
}

export async function updateCopilotShare(
  sessionId: number,
  shareUuid: string,
  title: string,
): Promise<LensSharedQA> {
  const raw = await api(
    lensUrl(`copilot/sessions/${sessionId}/shares/${shareUuid}/`),
    {
      method: 'PATCH',
      headers: lensHeaders(),
      body: JSON.stringify({ title }),
    },
  )
  return lensPayload<LensSharedQA>(raw)
}

export async function revokeCopilotShare(
  sessionId: number,
  shareUuid: string,
): Promise<void> {
  await api(lensUrl(`copilot/sessions/${sessionId}/shares/${shareUuid}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
}

export async function fetchSharedCopilotQA(access: string): Promise<LensSharedQA> {
  const query = new URLSearchParams({ access })
  const raw = await api(lensUrl(`copilot/shared-qa/?${query.toString()}`), {
    headers: lensHeaders(),
  })
  return lensPayload<LensSharedQA>(raw)
}

export async function fetchSharedCopilotFile(
  url: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`${API_BASE}${url}`, {
    credentials: 'include',
    signal,
    headers: { Accept: '*/*', ...lensHeaders() },
  })
  if (!response.ok) {
    throw new Error(response.statusText || 'Unable to download shared file.')
  }
  return {
    blob: await response.blob(),
    filename: attachmentFilename(response.headers.get('Content-Disposition')),
  }
}

export async function markCopilotSessionViewed(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/viewed/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function fetchCopilotMessages(sessionId: number): Promise<LensChatMessage[]> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/messages/`), {
    headers: lensHeaders(),
  })
  return lensList<LensChatMessage>(raw)
}

export async function uploadCopilotAttachment(
  sessionId: number,
  file: File,
): Promise<LensChatAttachment> {
  const body = new FormData()
  body.append('file', file)
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/attachments/`), {
    method: 'POST',
    headers: lensHeaders(),
    body,
  })
  return lensPayload<LensChatAttachment>(raw)
}

export async function deleteCopilotAttachment(
  sessionId: number,
  attachmentUuid: string,
  attachmentUrl?: string,
): Promise<void> {
  await api(
    attachmentUrl
      || lensUrl(`copilot/sessions/${sessionId}/attachments/${attachmentUuid}/`),
    {
      method: 'DELETE',
      headers: lensHeaders(),
    },
  )
}

function attachmentFilename(disposition: string | null): string {
  if (!disposition) return ''
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  if (encoded) return decodeURIComponent(encoded)
  return disposition.match(/filename="?([^";]+)"?/i)?.[1] || ''
}

export async function fetchCopilotAttachmentBlob(
  sessionId: number,
  attachmentUuid: string,
  attachmentUrl?: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const path = attachmentUrl
    || lensUrl(`copilot/sessions/${sessionId}/attachments/${attachmentUuid}/`)
  const response = await fetch(`${API_BASE}${path}`, {
    credentials: 'include',
    signal,
    headers: {
      Accept: '*/*',
      ...lensHeaders(),
    },
  })
  if (!response.ok) {
    let message = response.statusText || 'Unable to load attachment.'
    try {
      const body = await response.json()
      message = String(
        body?.data?.error?.message
          || body?.error?.message
          || body?.message
          || message,
      )
    } catch {
      // Keep the HTTP status text for a non-JSON response.
    }
    throw new Error(message)
  }
  return {
    blob: await response.blob(),
    filename: attachmentFilename(response.headers.get('Content-Disposition')),
  }
}

export async function createCopilotRun(
  sessionId: number,
  question: string,
  idempotencyKey?: string,
  attachmentUuids: string[] = [],
  retryOfRunUuid?: string,
  deepThinking = false,
): Promise<LensRun> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/runs/`), {
    method: 'POST',
    headers: lensHeaders(),
    body: JSON.stringify({
      question,
      ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
      ...(attachmentUuids.length ? { attachment_uuids: attachmentUuids } : {}),
      ...(retryOfRunUuid ? { retry_of_run_uuid: retryOfRunUuid } : {}),
      deep_thinking: deepThinking,
    }),
  })
  return lensPayload<LensRun>(raw)
}

export async function fetchCopilotRunPdf(
  sessionId: number,
  runUuid: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(
    `${API_BASE}${lensUrl(`copilot/sessions/${sessionId}/runs/${runUuid}/pdf/`)}`,
    {
      credentials: 'include',
      signal,
      headers: {
        Accept: 'application/pdf',
        ...lensHeaders(),
      },
    },
  )
  if (!response.ok) {
    throw new Error(response.statusText || 'Unable to download answer PDF.')
  }
  return {
    blob: await response.blob(),
    filename: attachmentFilename(response.headers.get('Content-Disposition')),
  }
}

export async function updateCopilotRunFeedback(
  sessionId: number,
  runUuid: string,
  feedback: LensRunFeedback | '',
): Promise<LensRunFeedbackResponse> {
  const raw = await api(
    lensUrl(`copilot/sessions/${sessionId}/runs/${runUuid}/feedback/`),
    {
      method: 'PATCH',
      headers: lensHeaders(),
      body: JSON.stringify({ feedback }),
    },
  )
  return lensPayload<LensRunFeedbackResponse>(raw)
}

export async function fetchCopilotCitation(
  sessionId: number,
  runUuid: string,
  citationId: string,
): Promise<LensCitation & { lines?: Array<{ number: number; content: string }> }> {
  const raw = await api(
    lensUrl(
      `copilot/sessions/${sessionId}/runs/${runUuid}/citations/${encodeURIComponent(citationId)}/`,
    ),
    { headers: lensHeaders() },
  )
  return lensPayload(raw)
}

export async function submitCopilotClarification(
  sessionId: number,
  runUuid: string,
  requestId: string,
  answer: string,
): Promise<LensRun> {
  const raw = await api(
    lensUrl(`copilot/sessions/${sessionId}/runs/${runUuid}/clarification/`),
    {
      method: 'POST',
      headers: lensHeaders(),
      body: JSON.stringify({ request_id: requestId, answer, enqueue: true }),
    },
  )
  return lensPayload<LensRun>(raw)
}

export async function syncCopilotSession(sessionId: number): Promise<LensCopilotSyncResponse> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/sync/`), {
    headers: lensHeaders(),
  })
  return lensPayload<LensCopilotSyncResponse>(raw)
}

export async function fetchCopilotActiveRun(
  sessionId: number,
): Promise<LensCopilotActiveRun | null> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/active-run/`), {
    headers: lensHeaders(),
  })
  const payload = lensPayload<{ active_run: LensCopilotActiveRun | null }>(raw)
  return payload.active_run ?? null
}

export async function cancelCopilotRun(sessionId: number, runUuid: string): Promise<LensRun> {
  const raw = await api(
    lensUrl(`copilot/sessions/${sessionId}/runs/${runUuid}/cancel/`),
    {
      method: 'POST',
      headers: lensHeaders(),
    },
  )
  return lensPayload<LensRun>(raw)
}

export async function streamCopilotRun(
  sessionId: number,
  runUuid: string,
  onData: (payload: unknown) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(
    `${API_BASE}${lensUrl(`copilot/sessions/${sessionId}/runs/${runUuid}/stream/`)}`,
    {
      credentials: 'include',
      headers: {
        Accept: 'text/event-stream',
        ...lensHeaders(),
      },
      signal,
    },
  )
  if (!res.ok || !res.body) {
    let detail = `Stream failed (${res.status})`
    try {
      const body = await res.json()
      const data = (body as { data?: { meta?: { diagnostic?: string } } })?.data
      detail = data?.meta?.diagnostic || detail
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      if (signal?.aborted) return
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split('\n\n')
      buffer = parts.pop() ?? ''
      for (const part of parts) {
        const line = part
          .split('\n')
          .find((l) => l.startsWith('data:'))
        if (!line) continue
        const raw = line.slice(line.indexOf(':') + 1).trim()
        if (!raw) continue
        try {
          onData(JSON.parse(raw))
        } catch {
          onData(raw)
        }
      }
    }
  } catch (err) {
    if (signal?.aborted || isAbortError(err)) return
    throw err
  } finally {
    reader.cancel().catch(() => undefined)
  }
}

export async function deleteCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/`), {
    method: 'DELETE',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export async function forceDeleteCopilotSession(sessionId: number): Promise<LensSessionLink> {
  const raw = await api(lensUrl(`copilot/sessions/${sessionId}/force-delete/`), {
    method: 'POST',
    headers: lensHeaders(),
  })
  return lensPayload<LensSessionLink>(raw)
}

export type LensChatBinding = {
  id: number
  backup_config_id: number
  backup_source_snapshot_id: number
  backup_snapshot_directory_id: number | null
  source_path: string
  gateway_link_id: number
  gateway_name: string
  gateway_scope: string
  knowledge_source_id: number | null
  knowledge_source_status: string | null
  sl_assistant_uuid: string | null
  is_active: boolean
  ready_for_chat?: boolean
}

export type LensCopilotGatewayOption = {
  gateway_link_id: number
  gateway_id: number
  name: string
  scope: string
  is_platform_default: boolean
  sidecar_status: string
  online: boolean
  hfl_usable: boolean
  copilot_eligible: boolean
  readiness_reason?: (
    | 'ready'
    | 'not_managed'
    | 'agent_offline'
    | 'lensnode_offline'
    | 'capabilities_syncing'
    | 'not_copilot_eligible'
  )
  analysis_types?: LensAnalysisType[]
}

function tenantLensUrl(relative: string): string {
  const prev = lensApiScope
  lensApiScope = 'tenant'
  const url = lensUrl(relative)
  lensApiScope = prev
  return url
}

export async function fetchActiveCopilotBinding(): Promise<LensChatBinding | null> {
  const raw = await api(tenantLensUrl('copilot/bindings/'), { headers: orgHeaders() })
  const payload = lensPayload<{ binding: LensChatBinding | null }>(raw)
  return payload.binding ?? null
}

export async function ensureCopilotBinding(body: {
  backup_config_id: number
  backup_source_snapshot_id: number
  backup_snapshot_directory_id?: number | null
  source_path?: string
  gateway_link_id?: number | null
}): Promise<LensChatBinding> {
  const raw = await api(tenantLensUrl('copilot/bindings/'), {
    method: 'POST',
    headers: orgHeaders(),
    body: JSON.stringify(body),
  })
  const payload = lensPayload<{ binding: LensChatBinding }>(raw)
  return payload.binding
}

export async function listCopilotGatewayOptions(): Promise<LensCopilotGatewayOption[]> {
  const raw = await api(tenantLensUrl('copilot/gateway-options/'), { headers: orgHeaders() })
  return lensList<LensCopilotGatewayOption>(raw)
}

export interface ManagedChatGatewaySelection {
  gateway_link_id: number
  gateway_selection_token: string
  expires_in: number
}

export async function selectManagedChatGateway(
  analysisType: LensAnalysisType, signal?: AbortSignal,
): Promise<ManagedChatGatewaySelection> {
  const raw = await api(tenantLensUrl('copilot/gateway-selection/'), {
    method: 'POST', headers: orgHeaders(), signal,
    body: JSON.stringify({ analysis_type: analysisType }),
  })
  const data = lensPayload<ManagedChatGatewaySelection>(raw)
  if (!Number.isSafeInteger(data?.gateway_link_id) || data.gateway_link_id <= 0
    || typeof data.gateway_selection_token !== 'string' || !data.gateway_selection_token
    || !Number.isSafeInteger(data.expires_in) || data.expires_in <= 0) {
    throw new Error('Invalid Chat preparation context.')
  }
  return data
}

export async function setPlatformLensGatewayDefault(gatewayId: number): Promise<void> {
  const prev = lensApiScope
  lensApiScope = 'platform'
  try {
    await api(lensUrl(`gateways/${gatewayId}/set-default`), {
      method: 'POST',
      headers: lensHeaders(),
    })
  } finally {
    lensApiScope = prev
  }
}
