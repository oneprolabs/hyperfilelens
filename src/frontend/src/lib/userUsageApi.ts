import { api } from './api'
import { unwrapApiPayload } from './parse'
import { PERSONAL_USER_QUOTA_METERS } from './personalUserQuota'
import { validUsageDisplay, type UsageDisplay } from './usageDisplay'

export const USER_USAGE_METERS = [
  'max_source_hosts', 'max_source_nas', 'max_proxies', 'max_object_storage',
  'max_target_nas', 'max_standalone_disk', 'max_protected_sources',
  'max_storage_bytes', 'max_gateways', 'max_public_gateway_capacity_bytes',
  'ai_tokens', 'max_alert_policies',
] as const

export interface UserUsageItem {
  key: string
  unit: 'count' | 'bytes' | 'tokens'
  limit: number | null
  limit_source: 'default_unlimited' | 'personal_default' | 'personal_unconfigured'
  used: number | null
  known_used: number
  status: 'complete' | 'partial' | 'unknown'
  reason: string
  measured_at?: string | null
  period?: 'monthly'
  writes_paused?: boolean
  access_paused?: boolean
}

export function isMonthlyAiUsage(item: UserUsageItem): boolean {
  return item.key === 'ai_tokens' && item.period === 'monthly'
}

export function userUsagePauseLabel(item: UserUsageItem): string | undefined {
  if (item.key === 'max_storage_bytes' && item.writes_paused === true) return 'dashboard.personalBackupPaused'
  if (isMonthlyAiUsage(item) && item.access_paused === true) return 'dashboard.personalAiPaused'
}
export interface UserUsage {
  org_key: string
  user_id: number
  generated_at: string
  limit_scope: 'organization_user'
  items: UserUsageItem[]
  usage_display: UsageDisplay
}

/** Fail closed: a malformed or cross-context response is not a zero-usage view. */
export function validUserUsage(data: UserUsage, orgKey: string, userId: number): boolean {
  if (!data || data.org_key !== orgKey || data.user_id !== userId
    || data.limit_scope !== 'organization_user' || !Array.isArray(data.items)
    || data.items.length !== USER_USAGE_METERS.length
    || !validUsageDisplay(data.usage_display, 'organization_user')) return false
  const remaining = new Set<string>(USER_USAGE_METERS)
  const nonnegative = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value >= 0
  return data.items.every(item => {
    if (!item || !remaining.delete(item.key) || typeof item.reason !== 'string'
      || !nonnegative(item.known_used)) return false
    if (item.period !== undefined && !isMonthlyAiUsage(item)) return false
    if (item.writes_paused !== undefined && (item.key !== 'max_storage_bytes' || typeof item.writes_paused !== 'boolean')) return false
    if (item.access_paused !== undefined && (!isMonthlyAiUsage(item) || typeof item.access_paused !== 'boolean')) return false
    const finitePersonalLimit = item.limit_source === 'personal_default'
      && PERSONAL_USER_QUOTA_METERS.some(key => key === item.key)
      && item.limit !== null && Number.isSafeInteger(item.limit) && item.limit >= 0
    const unconfiguredPersonalLimit = item.limit === null && item.limit_source === 'personal_unconfigured'
      && PERSONAL_USER_QUOTA_METERS.some(key => key === item.key)
    if (!(item.limit === -1 && item.limit_source === 'default_unlimited')
      && !finitePersonalLimit && !unconfiguredPersonalLimit) return false
    const unit = item.key.endsWith('_bytes') ? 'bytes' : item.key === 'ai_tokens' ? 'tokens' : 'count'
    if (item.unit !== unit) return false
    if (item.status === 'complete') return nonnegative(item.used) && item.used === item.known_used
    return ['partial', 'unknown'].includes(item.status) && item.used === null
  })
}

export async function fetchUserUsage(userId: number | undefined, signal: AbortSignal): Promise<UserUsage> {
  const path = userId === undefined
    ? '/api/v1/subscription/my-usage/'
    : `/api/v1/subscription/member-usage/${userId}/`
  return unwrapApiPayload<UserUsage>(await api(path, { signal }))
}
