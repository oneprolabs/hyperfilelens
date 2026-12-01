import { describe, expect, it } from 'vitest'
import {
  USAGE_CONSUMPTION_METERS, USAGE_COUNT_METERS,
  usageMeterLabelKey, usageMeterUsed, validUsageDisplay, type UsageDisplay,
} from './usageDisplay'

const personal: UsageDisplay = {
  scope: 'organization_user', profile: 'personal',
  visible_meter_keys: ['max_source_hosts', 'max_protected_sources', 'max_alert_policies', ...USAGE_CONSUMPTION_METERS],
}

describe('usage display contract', () => {
  it('accepts ordered subsets without inventing resource grants', () => {
    expect(validUsageDisplay(personal, 'organization_user')).toBe(true)
    expect(validUsageDisplay({ ...personal, visible_meter_keys: [...USAGE_CONSUMPTION_METERS] }, 'organization_user')).toBe(true)
  })

  it('keeps complete standard and organization inventory distinct', () => {
    const data = { scope: 'organization', profile: 'standard', visible_meter_keys: ['max_users', ...USAGE_COUNT_METERS, ...USAGE_CONSUMPTION_METERS] }
    expect(validUsageDisplay(data, 'organization')).toBe(true)
    expect(validUsageDisplay(data, 'organization_user')).toBe(false)
  })

  it.each([
    undefined, null, {},
    { ...personal, profile: 'unknown' },
    { ...personal, visible_meter_keys: ['max_users', ...personal.visible_meter_keys] },
    { ...personal, visible_meter_keys: ['unknown', ...personal.visible_meter_keys] },
    { ...personal, visible_meter_keys: [...personal.visible_meter_keys, 'ai_tokens'] },
    { ...personal, visible_meter_keys: ['max_proxies', ...personal.visible_meter_keys] },
    { ...personal, visible_meter_keys: ['max_gateways'] },
  ])('rejects malformed, unsupported, or incomplete metadata: %j', value => {
    expect(validUsageDisplay(value, 'organization_user')).toBe(false)
  })

  it('only renames the repository count using the response profile', () => {
    expect(usageMeterLabelKey('max_object_storage', personal)).toBe('managedStorage.repositories')
    expect(usageMeterLabelKey('max_object_storage', { ...personal, profile: 'standard' })).toBe('licenseQuota.objectStorage')
    expect(usageMeterLabelKey('max_gateways', personal)).toBe('licenseQuota.privateGateways')
  })

  it.each([undefined, null, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1, '2'])(
    'rejects an absent or invalid managed count: %j', count => {
      const data = {
        ...personal, visible_meter_keys: ['max_object_storage', ...personal.visible_meter_keys],
        managed_repository_count: count,
      }
      expect(validUsageDisplay(data, 'organization_user')).toBe(false)
    },
  )

  it.each([0, 3])('uses a proven managed count, including zero, instead of raw S3 usage: %i', count => {
    const data = {
      ...personal, visible_meter_keys: ['max_object_storage', ...personal.visible_meter_keys],
      managed_repository_count: count,
    }
    expect(validUsageDisplay(data, 'organization_user')).toBe(true)
    expect(usageMeterUsed('max_object_storage', 99, data)).toBe(count)
    expect(usageMeterUsed('max_gateways', 7, data)).toBe(7)
    expect(usageMeterUsed('max_storage_bytes', null, data)).toBe(null)
    expect(usageMeterUsed('max_object_storage', 99, { ...personal, profile: 'standard' })).toBe(99)
  })

  it('rejects a managed count on standard or hidden inventory', () => {
    expect(validUsageDisplay({ ...personal, managed_repository_count: 1 }, 'organization_user')).toBe(false)
    expect(validUsageDisplay({
      ...personal, profile: 'standard', managed_repository_count: 1,
      visible_meter_keys: ['max_object_storage', ...personal.visible_meter_keys],
    }, 'organization_user')).toBe(false)
  })
})
