import { quotaMeterLabelKey } from './licenseQuotaDisplay'

export const USAGE_COUNT_METERS = [
  'max_source_hosts', 'max_source_nas', 'max_proxies', 'max_object_storage',
  'max_target_nas', 'max_standalone_disk', 'max_protected_sources',
  'max_gateways', 'max_alert_policies',
] as const
export const USAGE_CONSUMPTION_METERS = [
  'max_storage_bytes', 'max_public_gateway_capacity_bytes', 'ai_tokens',
] as const

export interface UsageDisplay {
  scope: 'organization' | 'organization_user'
  profile: 'standard' | 'personal'
  visible_meter_keys: string[]
  managed_repository_count?: number
}

/** Display metadata is not a grant or a replacement for quota measurements. */
export function validUsageDisplay(value: unknown, scope: UsageDisplay['scope']): value is UsageDisplay {
  if (!value || typeof value !== 'object') return false
  const data = value as UsageDisplay
  if (data.scope !== scope || !['standard', 'personal'].includes(data.profile)
    || !Array.isArray(data.visible_meter_keys)) return false
  const known = new Set<string>([...USAGE_COUNT_METERS, ...USAGE_CONSUMPTION_METERS])
  if (scope === 'organization') known.add('max_users')
  const seen = new Set<string>()
  const unsupported = new Set(['max_source_nas', 'max_proxies', 'max_target_nas', 'max_standalone_disk'])
  const validKeys = data.visible_meter_keys.every(key => {
    if (!known.has(key) || seen.has(key) || (data.profile === 'personal' && unsupported.has(key))) return false
    seen.add(key)
    return true
  }) && USAGE_CONSUMPTION_METERS.every(key => seen.has(key))
    && (scope !== 'organization' || seen.has('max_users'))
  if (!validKeys) return false
  const needsManagedCount = data.profile === 'personal' && seen.has('max_object_storage')
  return needsManagedCount
    ? Number.isSafeInteger(data.managed_repository_count) && data.managed_repository_count! >= 0
    : data.managed_repository_count === undefined
}

export function usageMeterUsed(key: string, used: number, display?: UsageDisplay): number
export function usageMeterUsed(key: string, used: number | null, display?: UsageDisplay): number | null
export function usageMeterUsed(key: string, used: number | null, display?: UsageDisplay): number | null {
  return key === 'max_object_storage' && display?.profile === 'personal'
    ? display.managed_repository_count! : used
}

export function usageMeterLabelKey(key: string, display?: UsageDisplay): string {
  return key === 'max_object_storage' && display?.profile === 'personal'
    ? 'managedStorage.repositories' : quotaMeterLabelKey(key)
}
