import { describe, expect, it } from 'vitest'
import {
  resolveErrorMessage,
  resolveErrorMessageI18n,
  resolvePersonalQuotaAction,
  resolvePersonalRecoveryPath,
  resolveQuotaIncreaseRequestPath,
} from './resolver'

const messages: Record<string, string> = {
  'personalUserLimits.exceeded':
    'Your {meter} limit has been reached. Open Resource Usage for details or contact your administrator.',
  'errors.codes.backupRepositoryQuotaExceeded':
    'This repository reached its configured storage quota.',
  'errors.codes.subscriptionQuotaExceeded':
    'Organization quota is full. Open Usage for details, or contact your platform administrator.',
  'errors.codes.subscriptionQuotaExceededMeter':
    '{meter} quota is full for this organization. Open Usage for details, or contact your platform administrator.',
  'errors.codes.subscriptionQuotaExceededInstance':
    'Shared instance capacity is full. Contact your platform administrator to raise the deployment grant or free capacity from other organizations.',
  'errors.codes.subscriptionQuotaExceededInstanceMeter':
    'Shared instance {meter} capacity is full. Contact your platform administrator to raise the deployment grant or free capacity from other organizations.',
  'errors.codes.subscriptionQuotaExceededGateway':
    'The shared Data Gateway currently has insufficient capacity. Try again later or contact your platform administrator.',
  'errors.codes.subscriptionQuotaUsageUnavailable':
    'Capacity information is temporarily unavailable. Try again shortly.',
  'errors.codes.subscriptionQuotaRequestAction': 'Request Quota Increase',
  'licenseQuota.users': 'Users',
  'licenseQuota.publicGatewayCapacity': 'Public Gateway Capacity',
}

function t(key: string, params?: Record<string, unknown>) {
  const template = messages[key] || key
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (_, name: string) => String(params[name] ?? ''))
}

describe('subscription quota error messages', () => {
  it('offers subscription review for the affected restore owner, but not during pending payment', () => {
    const meta = { scope: 'personal_subscription', user_id: 17 }
    const ended = { status: 403, errorCode: 'SUBSCRIPTION.RESTORE_WINDOW_ENDED', meta }
    const pending = { status: 409, errorCode: 'SUBSCRIPTION.PAYMENT_CONFIRMATION_PENDING', meta }
    expect(resolveErrorMessage(ended)).toContain('restore window has ended')
    expect(resolvePersonalRecoveryPath(ended, 17)).toBe('/account/subscription')
    expect(resolvePersonalRecoveryPath(ended, 18)).toBeNull()
    expect(resolveErrorMessage(pending)).toContain('Wait for payment confirmation')
    expect(resolvePersonalRecoveryPath(pending, 17)).toBeNull()
  })
  it('directs only the affected owner to the current subscription during recovery', () => {
    const error = { status: 403, errorCode: 'SUBSCRIPTION.RECOVERY_ONLY', meta: { scope: 'personal_subscription', user_id: 17 } }
    expect(resolveErrorMessage(error)).toContain('expired')
    expect(resolvePersonalRecoveryPath(error, 17)).toBe('/account/subscription')
    expect(resolvePersonalRecoveryPath(error, 18)).toBeNull()
    expect(resolvePersonalQuotaAction(error, 17)).toBeNull()
  })
  it('identifies user limits without offering an organization quota increase', () => {
    const error = {
      status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
      meta: { scope: 'organization_user', quota_type: 'max_public_gateway_capacity_bytes' },
    }
    expect(resolveErrorMessageI18n(error, t)).toContain('Your Public Gateway Capacity limit')
    expect(resolveErrorMessage(error)).toContain('Open Resource Usage')
    expect(resolveQuotaIncreaseRequestPath(error)).toBeNull()
  })

  it('maps repository quota errors through the registry', () => {
    const message = resolveErrorMessageI18n(
      {
        status: 403,
        errorCode: 'BACKUP.REPOSITORY_QUOTA_EXCEEDED',
        message: 'internal diagnostic',
      },
      t,
    )

    expect(message).toBe('This repository reached its configured storage quota.')
    expect(message).not.toContain('internal diagnostic')
  })

  it('uses the repository quota English fallback without a translator', () => {
    expect(
      resolveErrorMessage({
        status: 403,
        errorCode: 'BACKUP.REPOSITORY_QUOTA_EXCEEDED',
        message: 'blocked',
      }),
    ).toContain('configured Storage Quota')
  })

  it('uses organization meter copy when scope is organization', () => {
    const message = resolveErrorMessageI18n(
      {
        status: 403,
        errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        message: 'blocked',
        meta: { quota_type: 'max_users', scope: 'organization', limit: 10, used: 10 },
      },
      t,
    )
    expect(message).toContain('Users quota is full for this organization')
  })

  it('uses instance meter copy when scope is instance', () => {
    const message = resolveErrorMessageI18n(
      {
        status: 403,
        errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        message: 'blocked',
        meta: { quota_type: 'max_users', scope: 'instance', limit: 500, used: 500 },
      },
      t,
    )
    expect(message).toContain('Shared instance Users capacity is full')
  })

  it('uses gateway capacity copy for per-gateway infra limits', () => {
    const message = resolveErrorMessageI18n(
      {
        status: 403,
        errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        message: 'blocked',
        meta: { quota_type: 'gateway.public_capacity_bytes', scope: 'gateway' },
      },
      t,
    )
    expect(message).toContain('shared Data Gateway currently has insufficient capacity')
  })

  it('falls back to English without a translate function', () => {
    const message = resolveErrorMessage({
      status: 403,
      errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
      message: 'blocked',
      meta: { quota_type: 'max_object_storage', scope: 'organization' },
    })
    expect(message).toContain('Object Storage quota is full for this organization')
  })

  it('maps temporarily unavailable quota usage without exposing diagnostics', () => {
    const message = resolveErrorMessageI18n(
      {
        status: 503,
        errorCode: 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE',
        message: 'internal meter diagnostic',
        meta: { quota_type: 'max_public_gateway_capacity_bytes', scope: 'instance' },
      },
      t,
    )

    expect(message).toBe('Capacity information is temporarily unavailable. Try again shortly.')
    expect(message).not.toContain('internal meter diagnostic')
  })

  it('builds a Subscription deep link for organization quota increases', () => {
    expect(
      resolveQuotaIncreaseRequestPath({
        status: 403,
        errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        meta: { quota_type: 'max_users', scope: 'organization' },
      }),
    ).toEqual({ path: '/node/subscription', query: { request: 'max_users' } })
  })

  it('does not deep-link instance or gateway quota failures', () => {
    expect(
      resolveQuotaIncreaseRequestPath({
        status: 403,
        errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        meta: { quota_type: 'max_users', scope: 'instance' },
      }),
    ).toBeNull()
  })

  it('uses monthly personal token copy and only offers a purchasable upgrade to its owner', () => {
    const meta = { scope: 'personal_subscription', quota_type: 'ai_tokens', user_id: 17, upgrade_available: true }
    const error = { status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED', meta }
    expect(resolveErrorMessage(error)).toContain('monthly AI Token')
    expect(resolveQuotaIncreaseRequestPath(error)).toBeNull()
    expect(resolvePersonalQuotaAction(error, 17)).toBe('plans')
    expect(resolvePersonalQuotaAction(error, 18)).toBeNull()
    expect(resolvePersonalQuotaAction(error, undefined)).toBeNull()
    expect(resolvePersonalQuotaAction({ ...error, meta: { ...meta, upgrade_available: false } }, 17)).toBe('usage')
    expect(resolvePersonalQuotaAction({ ...error, meta: { ...meta, quota_type: 'max_public_gateway_capacity_bytes' } }, 17)).toBeNull()
    expect(resolveQuotaIncreaseRequestPath({ ...error, meta: { quota_type: 'ai_tokens' } })).toBeNull()
  })
})
