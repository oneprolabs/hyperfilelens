import { api } from './api'
import { unwrapApiPayload } from './parse'

const endpoint = '/api/v1/agent-integration/keys/'

export const finiteKeyLifetimes = [1, 3, 6, 12, 36] as const
export type KeyLifetime = typeof finiteKeyLifetimes[number] | 0
export type KeyOperation = 'enable' | 'disable' | 'delete'
export type IntegrationKey = {
  id: string
  name: string
  organization: string
  status: 'active' | 'disabled' | 'expired' | 'deleted'
  scope: string
  created_at: string
  expires_at: string | null
}
export type IntegrationKeyQuota = { used: number; limit: number }
export type IntegrationKeyList = { keys: IntegrationKey[]; quota?: IntegrationKeyQuota }
export const INTEGRATION_KEY_LIMIT_REACHED = 'AGENT_INTEGRATION.KEY_LIMIT_REACHED'

export type IntegrationKeyAuditRow = {
  id: number
  action: string
  created_at: string
  request_id: string
  result: 'success' | 'failure'
}

type IntegrationKeyAuditFilters = {
  page: number
  page_size: number
  request_id?: string
  action?: string
  result?: string
  time_range?: string
  start_date?: string
  end_date?: string
}

export async function listIntegrationKeyAudit(id: string, filters: IntegrationKeyAuditFilters, signal?: AbortSignal) {
  const query = new URLSearchParams({ page: String(filters.page), page_size: String(filters.page_size) })
  for (const field of ['request_id', 'action', 'result', 'time_range', 'start_date', 'end_date'] as const) {
    if (filters[field]) query.set(field, filters[field])
  }
  const raw = await api(`${endpoint}${encodeURIComponent(id)}/audit-logs/?${query}`, { signal })
  return unwrapApiPayload<{ count: number; results: IntegrationKeyAuditRow[] }>(raw)
}

export type IntegrationKeyAuditDetail = IntegrationKeyAuditRow & {
  request_method: string
  request_path: string
  http_status: number | null
  error_code: string
}

export async function getIntegrationKeyAuditDetail(id: string, eventId: number, signal?: AbortSignal) {
  const raw = await api(`${endpoint}${encodeURIComponent(id)}/audit-logs/${eventId}/`, { signal })
  return unwrapApiPayload<IntegrationKeyAuditDetail>(raw)
}

export async function listIntegrationKeys(): Promise<IntegrationKeyList> {
  return unwrapApiPayload<IntegrationKeyList>(await api(endpoint))
}

export function canUseIntegrationEnrollment(compatibilityOrigin?: string): boolean {
  const location = globalThis.location
  return globalThis.isSecureContext
    ? !location || location.protocol === 'https:'
    : Boolean(compatibilityOrigin && location?.protocol === 'https:' && location.origin === compatibilityOrigin)
}

export async function createIntegrationKey(
  name: string, expiry: KeyLifetime | { expiresAt: string } = 1, compatibilityOrigin?: string,
): Promise<IntegrationKey> {
  if (!canUseIntegrationEnrollment(compatibilityOrigin)) throw new Error('Secure browser context required')
  return unwrapApiPayload<IntegrationKey>(await api(endpoint, {
    method: 'POST',
    body: JSON.stringify(typeof expiry === 'number' ? { name, lifetimeMonths: expiry } : { name, expiresAt: expiry.expiresAt }),
  }))
}

export async function revealIntegrationKey(id: string, password: string, signal?: AbortSignal): Promise<string> {
  if (!globalThis.isSecureContext) throw new Error('Secure browser context required')
  const data = unwrapApiPayload<{ secret: string }>(await api(`${endpoint}${encodeURIComponent(id)}/reveal/`, {
    method: 'POST', body: JSON.stringify({ password }), cache: 'no-store', signal,
  }))
  if (!/^hfl_api_[a-f0-9]{64}$/.test(data?.secret)) throw new Error('Invalid reveal response')
  return data.secret
}

export type KeyEnrollment = { connection_code: string; expires_at: string }

export async function issueKeyEnrollment(
  id: string, signal?: AbortSignal, compatibilityOrigin?: string,
): Promise<KeyEnrollment> {
  if (!canUseIntegrationEnrollment(compatibilityOrigin)) throw new Error('Secure browser context required')
  const data = unwrapApiPayload<KeyEnrollment>(await api(`${endpoint}${encodeURIComponent(id)}/enrollment/`, {
    method: 'POST', body: JSON.stringify({}), cache: 'no-store', signal,
  }))
  if (!/^hfl_connect_[a-f0-9]{64}$/.test(data?.connection_code) || !Number.isFinite(Date.parse(data?.expires_at))) {
    throw new Error('Invalid connection code response')
  }
  return data
}

export async function updateIntegrationKey(id: string, operation: KeyOperation): Promise<void> {
  const path = `${endpoint}${encodeURIComponent(id)}/`
  await api(path, operation === 'delete'
    ? { method: 'DELETE' }
    : { method: 'PATCH', body: JSON.stringify({ operation }) })
}

export function parseLocalCodexCatalog(value: unknown) {
  if (typeof value !== 'object' || value === null) return null
  const { source, name, version } = value as Record<string, unknown>
  const safePath = /^(?:\/[A-Za-z0-9_-][A-Za-z0-9._-]*)+$/
  if (typeof source !== 'string' || !safePath.test(source) || !source.endsWith('/build/codex-plugin/local-skill-marketplace')
    || name !== 'hfl-local-dev' || typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) return null
  return { source, name, version }
}

export async function readLocalCodexCatalog() {
  if (!import.meta.env.DEV) return null
  try {
    const response = await fetch('/__hfl_dev/codex-catalog.json', { credentials: 'same-origin', redirect: 'error' })
    return response.ok ? parseLocalCodexCatalog(await response.json()) : null
  } catch {
    return null
  }
}

const releasePath = '/api/v1/agent-integration/plugin-release/'

export type AgentPluginRelease = {
  version: string
  skillCliArtifact?: { filename: string; sha256: string }
  compatibilityOrigin?: string
  desktopOAuthEnabled?: boolean
}

export async function readCodexRelease(): Promise<AgentPluginRelease | null> {
  try {
    const response = await fetch(releasePath, { credentials: 'omit', redirect: 'error', cache: 'no-store' })
    if (!response.ok) return null
    const value = await response.json()
    const skillCliArtifact = value?.artifacts?.skill_cli
    if (typeof value?.version !== 'string' || !/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(value.version)
      || value.format !== 'skill-cli-v1' || value.installer !== 'python-v1'
      || value.enrollment !== 'stdin-v1' || value.installer_enrollment !== 'stdin-v1'
      || value.artifacts?.source?.filename !== `hfl-codex-marketplace-${value.version}-source.tar.gz`
      || typeof value.artifacts.source.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.artifacts.source.sha256)
      || (skillCliArtifact !== undefined && (skillCliArtifact.filename !== `hfl-skill-cli-${value.version}.tar.gz`
        || typeof skillCliArtifact.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(skillCliArtifact.sha256)))) return null
    const origin = globalThis.location?.origin
    const [major, minor, patch] = value.version.split('.').map(Number)
    const supportsCompatibility = major > 0 || minor > 7 || (minor === 7 && patch >= 9)
    return {
      version: value.version,
      ...(skillCliArtifact ? { skillCliArtifact: { filename: skillCliArtifact.filename, sha256: skillCliArtifact.sha256 } } : {}),
      ...(value.desktop_oauth_enabled === true ? { desktopOAuthEnabled: true } : {}),
      ...(supportsCompatibility && origin?.startsWith('https://') && value.unverified_tls_origin === origin ? { compatibilityOrigin: origin } : {}),
    }
  } catch {
    return null
  }
}

export function codexInstallerURL(origin: string): string | null {
  const safeOrigin = /^https:\/\/([A-Za-z0-9][A-Za-z0-9.-]*|\[[A-Fa-f0-9:]+\])(:[0-9]{1,5})?$/
  return safeOrigin.test(origin) ? `${origin}${releasePath}install.py` : null
}
