import { api } from './api'
import { unwrapApiPayload, asList } from './parse'
import { getEffectiveOrgKey } from '../composables/useAuth'
import type { BackupConfigDetail } from './protectionBackupConfigApi'
import type { BackupPolicy, FileFilterRule } from './protectionPolicyApi'
import type { NodeInstallationMode } from '../types/node'
import type { TaskErrorContract } from './taskApi'
import type { SourceTagColor } from './sourceTagColor'

export const SOURCE_DEREGISTER_CONFIRMATION = 'DEREGISTER'
export const SOURCE_FORCE_DEREGISTER_CONFIRMATION = 'FORCE DEREGISTER'

export type BackupSelectableRepositoryPreview = {
  id: string
  config_id: number
  repository_id: number
  name: string
  repo_type: string
  location: string
  health: string
  status: string
  used_bytes: number
  capacity_bytes: number
  last_checked_at: string | null
}

export type BackupSelectableRuntimeSnapshot = {
  id: number
  snapshot_uid: string
  source_type: string
  source_ref_id: number
  backup_config_id: number
  repository_id: number
  task_id: number
  task_uuid: string
  trigger_type: string
  status: string
  started_at?: string | null
  finished_at?: string | null
  created_at: string
  directory_count: number
  successful_directory_count: number
  failed_directory_count: number
  kopia_snapshot_count: number
  total_size_bytes: number
  file_count: number
  dir_count: number
  error_code?: string
  error_message?: string
  recoverable?: boolean
}

export type BackupSelectableRuntime = {
  backup?: Record<string, unknown>
  restore?: Record<string, unknown>
  latest_snapshot?: BackupSelectableRuntimeSnapshot | null
  has_restorable_snapshot?: boolean
  restorable_snapshot_count?: number
  latest_restorable_snapshot?: BackupSelectableRuntimeSnapshot | null
}

export type SourceResource = {
  id: number
  name: string
  description?: string
  resource_type: string
  resource_type_display?: string
  config?: Record<string, unknown>
  credentials?: Record<string, unknown>
  bound_node?: number | null
  bound_node_name?: string | null
  /** Bound node lifecycle state; use bound_node_availability for connectivity. */
  bound_node_status?: string | null
  bound_node_availability?: 'online' | 'offline' | null
  bound_node_ip?: string | null
  mount_status?: string
  mount_point?: string
  status?: string
  status_display?: string
  status_message?: string
  availability?: 'online' | 'offline'
  availability_updated_at?: string | null
  effective_status?: 'removing' | 'remove_failed' | 'error' | 'probing' | 'online' | 'unverified'
  effective_status_message?: string
  connection_test_status?: 'idle' | 'pending' | 'running' | 'success' | 'failed'
  connection_summary?: string
  total_size?: number
  used_size?: number
  free_size?: number
  usage_percentage?: number
  file_count?: number
  requires_mount?: boolean
  last_connection_test?: string | null
  created_at?: string
  updated_at?: string
}

export type SourceStats = {
  total: number
  active: number
  inactive: number
  error: number
  mounted: number
  by_type: Record<string, number>
  total_size: number
  total_files: number
}

export type ProductionSourceSummaryPart = {
  total: number
  available: number
  unavailable: number
}

export type ProductionSourceSummary = ProductionSourceSummaryPart & {
  hosts: ProductionSourceSummaryPart
  nas: ProductionSourceSummaryPart
}

/** Unified backup wizard catalog item (agent + NAS). */
export type BackupSelectableSource = {
  id: string
  tags?: SourceTag[]
  kind: 'agent' | 'nas'
  ref_id: number
  type: 'host' | 'nas'
  name: string
  hostname: string
  node_name: string
  node_ip: string
  status: 'active' | 'inactive' | 'error' | 'probing' | 'removing' | 'remove_failed' | 'removed' | 'upgrading' | 'restarting' | 'verifying' | 'verification_pending' | 'cleaning_up' | 'failed' | 'upgrade_failed' | 'deregistration_failed'
  availability?: BackupSelectableAvailability
  protocol?: 'nfs' | 'smb'
  mount_options?: string
  platform?: 'linux' | 'windows' | 'macos'
  installation_mode?: NodeInstallationMode
  connection_uri?: string
  bound_node_id?: number | null
  mount_status?: string
  mount_point?: string
  registered_at?: string | null
  os_name?: string
  arch?: string
  /** Agent inventory summary; omitted for NAS sources. */
  cpu_cores?: number | null
  memory_total_bytes?: number | null
  disk_count?: number | null
  capacity_used_bytes?: number | null
  capacity_total_bytes?: number | null
  /** Protection wizard step for real sources: 1 pool / 2 config / 3 ready */
  pipeline_step?: 1 | 2 | 3
  backup_configs?: {
    count: number
    ids: number[]
    configs?: BackupConfigDetail[]
    dirs_preview?: Array<Record<string, unknown>>
    dirs_overflow_count?: number
    repos_preview?: BackupSelectableRepositoryPreview[]
    repos_overflow_count?: number
  }
  policies?: {
    count: number
    names: string[]
    items?: BackupPolicy[]
  }
  filters?: {
    count: number
    names: string[]
    items?: FileFilterRule[]
  }
  runtime?: BackupSelectableRuntime
}

export type BackupPipelineStep = 1 | 2 | 3
export type BackupSelectableSearchField = 'source_name' | 'source_hostname' | 'source_ip'
export type BackupSelectableTaskStatus = 'success' | 'failed' | 'running' | 'none'
export type BackupSelectableAvailability = 'online' | 'offline'
export type BackupSelectableQueryParams = {
  scope?: 'backup_configurations'
  page?: number
  page_size?: number
  search?: string
  search_field?: BackupSelectableSearchField
  source_name?: string
  source_hostname?: string
  source_ip?: string
  status?: BackupSelectableSource['status']
  source_status?: BackupSelectableSource['status']
  availability?: BackupSelectableAvailability
  type?: 'host' | 'nas'
  backup_task_status?: BackupSelectableTaskStatus
  restore_task_status?: BackupSelectableTaskStatus
  running_task?: 'backup' | 'restore'
  backup_running?: boolean
  restore_running?: boolean
  backup_policy_id?: number
  file_filter_rule_id?: number
  repository_id?: number
  tag_id?: number
  tag_ids?: number[]
  untagged?: boolean
  exclude?: string
  ids?: string
  step?: BackupPipelineStep
  expand?: string
}

export type BackupSourceDirectoryEntry = {
  label: string
  path: string
  isLeaf: boolean
  is_dir?: boolean
  path_type?: 'directory' | 'file' | 'unknown'
  size?: number
  mod_time?: string
  selectable?: boolean
  protected?: boolean
  protection_reason?: string
}

export type BackupSourceDirectoryList = {
  source_id: string
  source_kind: 'agent' | 'nas' | 'proxy'
  source_ref_id: number
  node_id: number
  path: string
  root_path: string
  mount_path?: string
  root?: BackupSourceDirectoryEntry
  task_id: string
  count: number
  has_more?: boolean
  next_cursor?: string
  entries: BackupSourceDirectoryEntry[]
}

export type BackupSourcePathInfo = BackupSourceDirectoryEntry & {
  source_id: string
  source_kind: 'agent' | 'nas' | 'proxy'
  source_ref_id: number
  node_id: number
  exists: boolean
  task_id: string
}

export type BackupSourceDirectoryCreatePayload = {
  source_id: string
  parent_path: string
  name: string
}

const base = '/api/v1/source/resources'
const backupSelectableBase = '/api/v1/source/backup-selectable'
const tagsBase = '/api/v1/source/tags'

export type SourceTag = {
  id: number
  name: string
  description: string
  color: SourceTagColor
  created_at?: string
  source_count?: number
  can_manage?: boolean
  can_delete?: boolean
}

export type SourceTagInput = Pick<SourceTag, 'name' | 'description' | 'color'>

export async function listSourceTags(init?: RequestInit): Promise<SourceTag[]> {
  const data = unwrapApiPayload<{ results: SourceTag[] }>(
    await api<unknown>(`${tagsBase}/`, { ...init, headers: orgHeaders() }),
  )
  return data.results
}

export async function listSourceTagPage(page: number, pageSize: number, init?: RequestInit): Promise<{
  results: SourceTag[]; count: number; can_create: boolean
}> {
  return unwrapApiPayload(await api<unknown>(`${tagsBase}/?page=${page}&page_size=${pageSize}`, {
    ...init, headers: orgHeaders(),
  }))
}

export async function listSourceTagOptions(
  view: 'options' | 'filter', init?: RequestInit,
): Promise<SourceTag[]> {
  const data = unwrapApiPayload<{ results: SourceTag[] }>(
    await api<unknown>(`${tagsBase}/?view=${view}`, { ...init, headers: orgHeaders() }),
  )
  return data.results
}

export async function getUntaggedSourceCount(init?: RequestInit): Promise<number> {
  const data = unwrapApiPayload<{ untagged_source_count: number }>(
    await api<unknown>(`${tagsBase}/?view=untagged`, { ...init, headers: orgHeaders() }),
  )
  return data.untagged_source_count
}

export async function createSourceTag(input: SourceTagInput): Promise<SourceTag> {
  return unwrapApiPayload<SourceTag>(await api<unknown>(`${tagsBase}/`, {
    method: 'POST', body: JSON.stringify(input), headers: orgHeaders(),
  }))
}

export async function updateSourceTag(id: number, input: SourceTagInput): Promise<SourceTag> {
  return unwrapApiPayload<SourceTag>(await api<unknown>(`${tagsBase}/${id}/`, {
    method: 'PATCH', body: JSON.stringify(input), headers: orgHeaders(),
  }))
}

export async function deleteSourceTag(id: number): Promise<void> {
  await api<unknown>(`${tagsBase}/${id}/`, { method: 'DELETE', headers: orgHeaders() })
}

export async function getSourceTagsForSource(kind: 'agent' | 'nas', id: number): Promise<SourceTag[]> {
  const data = unwrapApiPayload<{ results: SourceTag[] }>(
    await api<unknown>(`${tagsBase}/sources/${kind}/${id}/`, { headers: orgHeaders() }),
  )
  return data.results
}

export async function listSourceTagAssignments(ids: string[], init?: RequestInit): Promise<Record<string, SourceTag[]>> {
  const data = unwrapApiPayload<{ results: Record<string, SourceTag[]> }>(
    await api<unknown>(`${tagsBase}/assignments/?ids=${encodeURIComponent(ids.join(','))}`, {
      ...init, headers: orgHeaders(),
    }),
  )
  return data.results
}

export async function bulkUpdateSourceTags(input: {
  operation: 'add' | 'remove'
  source_ids: string[]
  tag_ids: number[]
}): Promise<{ sources: number; added: number; removed: number }> {
  return unwrapApiPayload(await api<unknown>(`${tagsBase}/assignments/bulk/`, {
    method: 'POST', body: JSON.stringify(input), headers: orgHeaders(),
  }))
}

export type TaggedSource = {
  id: string
  name: string
  type: 'host' | 'nas'
  availability: 'online' | 'offline'
}

export async function listSourcesForTag(
  tagId: number,
  params: { page: number; page_size: number; search?: string },
  init?: RequestInit,
): Promise<{ count: number; results: TaggedSource[] }> {
  const qs = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') qs.set(key, String(value))
  }
  return paged<TaggedSource>(await api<unknown>(
    `${tagsBase}/${tagId}/sources/?${qs}`, { ...init, headers: orgHeaders() },
  ))
}

export async function setSourceTagsForSource(kind: 'agent' | 'nas', id: number, tag_ids: number[]): Promise<SourceTag[]> {
  const data = unwrapApiPayload<{ results: SourceTag[] }>(
    await api<unknown>(`${tagsBase}/sources/${kind}/${id}/`, {
      method: 'PUT', body: JSON.stringify({ tag_ids }), headers: orgHeaders(),
    }),
  )
  return data.results
}

function orgHeaders(): Record<string, string> {
  return { 'X-Org-Key': getEffectiveOrgKey() || '' }
}

function paged<T>(raw: unknown): { count: number; results: T[] } {
  const data = unwrapApiPayload<Record<string, unknown>>(raw)
  return { count: typeof data.count === 'number' ? data.count : 0, results: asList<T>(data) }
}

export async function listSourceResources(params?: Record<string, string | number>, init?: RequestInit) {
  const qs = new URLSearchParams()
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== '' && v !== undefined) qs.set(k, String(v))
    }
  }
  const path = qs.toString() ? `${base}/?${qs}` : `${base}/`
  return paged<SourceResource>(await api<unknown>(path, { ...init, headers: orgHeaders() }))
}

export async function getSourceResource(id: number, init?: RequestInit) {
  return unwrapApiPayload<SourceResource>(
    await api<unknown>(`${base}/${id}/`, { ...init, headers: orgHeaders() }),
  )
}

export async function createSourceResource(payload: Record<string, unknown>) {
  return unwrapApiPayload<SourceResource>(
    await api<unknown>(`${base}/`, {
      method: 'POST',
      body: JSON.stringify(payload),
      headers: orgHeaders(),
    }),
  )
}

export async function updateSourceResource(id: number, payload: Record<string, unknown>) {
  return unwrapApiPayload<SourceResource>(
    await api<unknown>(`${base}/${id}/`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
      headers: orgHeaders(),
    }),
  )
}

export type SourceDeleteResult = {
  deleted: boolean
  agent_removal?: {
    uninstall_attempted?: boolean
    uninstall_task_status?: string | null
    uninstall_timed_out?: boolean
  } | null
  result?: string
  warnings?: Array<Record<string, unknown>>
}

export async function listBackupSelectableSources(params?: BackupSelectableQueryParams, init?: RequestInit) {
  const qs = new URLSearchParams()
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v === undefined || v === '') continue
      if (Array.isArray(v)) {
        if (v.length) qs.set(k, v.join(','))
      } else {
        qs.set(k, String(v))
      }
    }
  }
  const path = qs.toString() ? `${backupSelectableBase}/?${qs}` : `${backupSelectableBase}/`
  return paged<BackupSelectableSource>(await api<unknown>(path, { ...init, headers: orgHeaders() }))
}

export async function listBackupSourceDirectories(params: {
  source_id: string
  path?: string
  timeout?: number
  limit?: number
  cursor?: string
  include_files?: boolean
  include_metadata?: boolean
  restore_target?: boolean
}, init?: RequestInit) {
  const qs = new URLSearchParams()
  qs.set('source_id', params.source_id)
  if (params.path !== undefined) qs.set('path', params.path)
  if (params.timeout !== undefined) qs.set('timeout', String(params.timeout))
  if (params.limit !== undefined) qs.set('limit', String(params.limit))
  if (params.cursor !== undefined && params.cursor !== '') qs.set('cursor', params.cursor)
  if (params.include_files !== undefined) qs.set('include_files', params.include_files ? 'true' : 'false')
  if (params.include_metadata !== undefined) qs.set('include_metadata', params.include_metadata ? 'true' : 'false')
  if (params.restore_target !== undefined) qs.set('restore_target', params.restore_target ? 'true' : 'false')
  return unwrapApiPayload<BackupSourceDirectoryList>(
    await api<unknown>(`${backupSelectableBase}/directories/?${qs}`, { ...init, headers: orgHeaders() }),
  )
}

export async function getBackupSourcePathInfo(params: {
  source_id: string
  path: string
  timeout?: number
  include_metadata?: boolean
  restore_target?: boolean
}, init?: RequestInit) {
  const qs = new URLSearchParams()
  qs.set('source_id', params.source_id)
  qs.set('path', params.path)
  if (params.timeout !== undefined) qs.set('timeout', String(params.timeout))
  if (params.include_metadata !== undefined) qs.set('include_metadata', params.include_metadata ? 'true' : 'false')
  if (params.restore_target !== undefined) qs.set('restore_target', params.restore_target ? 'true' : 'false')
  return unwrapApiPayload<BackupSourcePathInfo>(
    await api<unknown>(`${backupSelectableBase}/path-info/?${qs}`, { ...init, headers: orgHeaders() }),
  )
}

export async function createBackupSourceDirectory(
  payload: BackupSourceDirectoryCreatePayload,
) {
  return unwrapApiPayload<BackupSourceDirectoryEntry & {
    source_id: string
    node_id: number
    task_id: string
  }>(
    await api<unknown>(`${backupSelectableBase}/directories/create/`, {
      method: 'POST',
      body: JSON.stringify(payload),
      headers: orgHeaders(),
    }),
  )
}

export async function setBackupSourcePipelineStep(
  payload: { ids: string[]; step: BackupPipelineStep }, init?: RequestInit,
) {
  return unwrapApiPayload<{ updated: string[]; step: BackupPipelineStep }>(
    await api<unknown>(`${backupSelectableBase}/pipeline/`, {
      ...init,
      method: 'POST',
      body: JSON.stringify(payload),
      headers: orgHeaders(),
    }),
  )
}

export async function revertBackupSourcePipelineStep(payload: {
  ids: string[]
  target_step: 1 | 2
  force?: boolean
}) {
  return unwrapApiPayload<{
    updated: string[]
    target_step: 1 | 2
    warnings?: Array<Record<string, unknown>>
    result?: string
  }>(
    await api<unknown>(`${backupSelectableBase}/pipeline/revert/`, {
      method: 'POST',
      body: JSON.stringify(payload),
      headers: orgHeaders(),
    }),
  )
}

export type BackupSourceDeleteReason = {
  code: string
  snapshot_id?: number
  consumers?: Array<{ type: string; status: string }>
  detail: string
  source_id?: string
  source_name?: string
  repository_id?: number
  repository_name?: string
  reference_type?: string
  reference_id?: string
  reference_task_type?: string
  blocking_task_uuid?: string
  transient?: boolean
}

export type BackupSourceDeletePreflight = {
  risks: BackupSourceDeleteReason[]
  blocking: BackupSourceDeleteReason[]
  strict_may_fail: boolean
  delete_disabled: boolean
}

export type BackupSourceDeleteResult = {
  ok: boolean
  accepted?: boolean
  result: string
  status?: string
  deleted: string[]
  pending_removals?: Array<{
    source_id: string
    node_id: number
    task_id?: string | null
    operation_id?: string | null
    state?: string
  }>
  warnings: Array<Record<string, unknown>>
  cleanup?: Record<string, number>
  sources?: Array<Record<string, unknown>>
  task_id?: number
  task_uuid?: string
  task_ids?: number[]
  task_uuids?: string[]
  group_uuid?: string
  tasks?: Array<{
    source_id: string
    task_id: number
    task_uuid: string
    status?: string
    group_uuid?: string | null
  }>
  rejected?: Array<{ source_id: string; reasons: BackupSourceDeleteReason[] }>
}

export async function preflightDeleteBackupSources(
  ids: string[], force = false, options?: { signal?: AbortSignal },
) {
  return unwrapApiPayload<BackupSourceDeletePreflight>(
    await api<unknown>(`${backupSelectableBase}/delete-preflight/`, {
      signal: options?.signal,
      method: 'POST',
      body: JSON.stringify({ ids, force }),
      headers: orgHeaders(),
    }),
  )
}

export type BackupSourceRevertPreflight = BackupSourceDeletePreflight & {
  revert_disabled?: boolean
}

export async function preflightRevertBackupSources(ids: string[], targetStep: 1 | 2) {
  return unwrapApiPayload<BackupSourceRevertPreflight>(
    await api<unknown>(`${backupSelectableBase}/revert-preflight/`, {
      method: 'POST',
      body: JSON.stringify({ ids, target_step: targetStep }),
      headers: orgHeaders(),
    }),
  )
}

export function parseBackupSourceDeleteError(err: unknown): {
  reasons: BackupSourceDeleteReason[]
  message: string
  hint?: string
} {
  const row = err as {
    detail?: unknown
    message?: string
    hint?: string
    reasons?: BackupSourceDeleteReason[]
    meta?: Record<string, unknown>
  }
  if (row.reasons?.length) {
    return {
      reasons: row.reasons,
      message: row.message || 'Delete failed',
      hint: row.hint,
    }
  }
  const payload = unwrapApiPayload<Record<string, unknown>>(row.detail ?? err)
  const nestedMeta = payload.meta as Record<string, unknown> | undefined
  const reasons =
    (payload.reasons as BackupSourceDeleteReason[] | undefined)
    || (nestedMeta?.reasons as BackupSourceDeleteReason[] | undefined)
    || []
  const message =
    (typeof payload.detail === 'string' ? payload.detail : '')
    || (typeof nestedMeta?.diagnostic === 'string' ? nestedMeta.diagnostic : '')
    || (typeof payload.message === 'string' ? payload.message : '')
    || row.message
    || 'Delete failed'
  const hint =
    (typeof payload.hint === 'string' ? payload.hint : undefined)
    || (typeof nestedMeta?.hint === 'string' ? nestedMeta.hint : undefined)
    || row.hint
  return {
    reasons,
    message,
    hint,
  }
}

export async function bulkDeleteBackupSources(
  ids: string[],
  force = false,
  confirmation = force ? SOURCE_FORCE_DEREGISTER_CONFIRMATION : SOURCE_DEREGISTER_CONFIRMATION,
  idempotencyKey = '',
) {
  return unwrapApiPayload<BackupSourceDeleteResult>(
    await api<unknown>(`${backupSelectableBase}/bulk-delete/`, {
      method: 'POST',
      body: JSON.stringify({ ids, force, confirmation }),
      headers: {
        ...orgHeaders(),
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
      },
    }),
  )
}

export type SourceUnregisterReceiptTask = {
  source_id: string
  task_uuid: string
  status?: string
}

export async function lookupSourceUnregisterReceipt(
  idempotencyKey: string,
  ids: readonly string[],
  signal?: AbortSignal,
) {
  return unwrapApiPayload<{ tasks: SourceUnregisterReceiptTask[] }>(
    await api<unknown>(`${backupSelectableBase}/bulk-delete/receipt/`, {
      method: 'POST',
      body: JSON.stringify({ idempotency_key: idempotencyKey, ids }),
      headers: orgHeaders(),
      signal,
    }),
  )
}

export async function deleteSourceResource(id: number, force = false): Promise<SourceDeleteResult> {
  const selectableId = `nas:${id}`
  const result = await bulkDeleteBackupSources(
    [selectableId],
    force,
    force ? SOURCE_FORCE_DEREGISTER_CONFIRMATION : SOURCE_DEREGISTER_CONFIRMATION,
  )
  return {
    deleted: result.deleted.includes(selectableId),
    agent_removal: null,
    result: result.result,
    warnings: result.warnings,
  }
}

export async function sourceStatistics(init?: RequestInit) {
  return unwrapApiPayload<SourceStats>(
    await api<unknown>(`${base}/statistics/`, { ...init, headers: orgHeaders() }),
  )
}

export async function productionSourceSummary(init?: RequestInit) {
  return unwrapApiPayload<ProductionSourceSummary>(
    await api<unknown>(`${base}/production-summary/`, { ...init, headers: orgHeaders() }),
  )
}

export const SOURCE_CONNECTION_TEST_TIMEOUT_MS = 195_000
export const SOURCE_CONNECTION_TEST_MIN_FEEDBACK_MS = 900
export const SOURCE_CONNECTION_TEST_RESULT_TOAST_MS = 6000

export type SourceConnectionTestResult = {
  success: boolean
  message?: string
  error_code?: string
  details?: Record<string, unknown>
  task_id?: string
  error_details?: TaskErrorContract | null
  gatewayTimeout?: boolean
}

function isGatewayTimeoutMessage(message: string): boolean {
  const normalized = message.trim().toLowerCase()
  return normalized.includes('gateway time') || normalized === '504'
}

function parseConnectionTestResult(data: unknown): SourceConnectionTestResult | null {
  const row = unwrapApiPayload<Record<string, unknown>>(data)
  if (!row || typeof row !== 'object') return null
  if (typeof row.success !== 'boolean') return null
  const result: SourceConnectionTestResult = {
    success: row.success,
    message: typeof row.message === 'string' ? row.message : undefined,
    error_code: typeof row.error_code === 'string' ? row.error_code : undefined,
    details: row.details && typeof row.details === 'object'
      ? row.details as Record<string, unknown>
      : undefined,
  }
  if (typeof row.task_id === 'string') result.task_id = row.task_id
  if (row.error_details && typeof row.error_details === 'object') {
    result.error_details = row.error_details as TaskErrorContract
  }
  return result
}

function connectionTestResultFromThrown(err: unknown): SourceConnectionTestResult | null {
  if (!err || typeof err !== 'object') return null
  const apiErr = err as { detail?: unknown; message?: string; status?: number }
  if (apiErr.status === 504) {
    return { success: false, gatewayTimeout: true }
  }
  const fromDetail = parseConnectionTestResult(apiErr.detail)
  if (fromDetail) return fromDetail
  const message = typeof apiErr.message === 'string' ? apiErr.message.trim() : ''
  if (message && isGatewayTimeoutMessage(message)) {
    return { success: false, gatewayTimeout: true }
  }
  if (message && message !== 'Bad Request' && message !== 'Request failed') {
    return { success: false, message }
  }
  return null
}

export async function testSourceConnection(id: number, init?: RequestInit): Promise<SourceConnectionTestResult> {
  try {
    const parsed = parseConnectionTestResult(
      await api<unknown>(`${base}/${id}/test-connection/`, {
        method: 'POST',
        headers: orgHeaders(),
        ...init,
      }),
    )
    if (parsed) return parsed
    return { success: false, message: 'Invalid connection test response.' }
  } catch (err) {
    const fromError = connectionTestResultFromThrown(err)
    if (fromError) return fromError
    throw err
  }
}

export async function testSourceDraft(payload: Record<string, unknown>): Promise<SourceConnectionTestResult> {
  try {
    const parsed = parseConnectionTestResult(
      await api<unknown>(`${base}/test-draft/`, {
        method: 'POST',
        body: JSON.stringify(payload),
        headers: orgHeaders(),
      }),
    )
    if (parsed) return parsed
    return { success: false, message: 'Invalid connection test response.' }
  } catch (err) {
    const fromError = connectionTestResultFromThrown(err)
    if (fromError) return fromError
    throw err
  }
}

export async function mountSource(id: number) {
  return unwrapApiPayload<{
    success: boolean
    message?: string
    error_code?: string
    mount_point?: string
    task_id?: string
    error_details?: TaskErrorContract | null
  }>(
    await api<unknown>(`${base}/${id}/mount/`, { method: 'POST', headers: orgHeaders() }),
  )
}

export async function unmountSource(id: number) {
  return unwrapApiPayload<{
    success: boolean
    message?: string
    task_id?: string
    error_details?: TaskErrorContract | null
  }>(
    await api<unknown>(`${base}/${id}/unmount/`, { method: 'POST', headers: orgHeaders() }),
  )
}
