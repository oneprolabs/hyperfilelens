import { api } from './api'
import { unwrapApiPayload } from './parse'
import type { TaskErrorContract } from './taskApi'

export type BackupTargetValidationSource = {
  key: string
  source_type: 'agent' | 'nas'
  source_ref_id: number
  repository_id: number
  repository_endpoint_type: 'external' | 'internal'
}

export type BackupTargetValidationPayload = {
  sources: BackupTargetValidationSource[]
}

export type BackupTargetValidationResult = {
  key: string
  status: 'success' | 'failed'
  code: string | null
  message: string
  task_id?: string | null
  error_details?: TaskErrorContract | null
  details?: {
    stage?: string
    repository_type?: string
    ownership_error?: string
    source_name?: string
    source_address?: string
    proxy_name?: string
    proxy_address?: string
    endpoint?: string
    address_source?: string
    port_range?: string
    remediation?: string
    dependency?: string
    helper?: string
    execution_node_name?: string
    clock_offset_estimate_seconds?: number
    clock_offset_seconds?: number
    clock_limit_seconds?: number
    execution_node_address?: string
    execution_node_os_name?: string
    os_family?: string
    os_version?: string
    charset?: string
    kernel?: string
    module?: string
  }
}

export type BackupTargetValidationResponse = {
  status: 'success' | 'failed'
  results: BackupTargetValidationResult[]
}

export async function validateProtectionBackupTargets(
  payload: BackupTargetValidationPayload,
  options: { signal?: AbortSignal } = {},
) {
  return unwrapApiPayload<BackupTargetValidationResponse>(
    await api<unknown>('/api/v1/protection/backup-target-validations/', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal: options.signal,
    }),
  )
}
