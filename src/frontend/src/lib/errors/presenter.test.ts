import { beforeEach, describe, expect, it, vi } from 'vitest'
import { canAccessPersonalBilling, currentUser } from '../../composables/useAuth'
import { notifyError } from '../notify'
import { presentError, resolvePersonalBillingAction, resolveQuotaGuidance } from './presenter'
import { router } from '../../router'

vi.mock('../../composables/useAuth', () => ({
  canAccessPersonalBilling: vi.fn(),
  currentUser: { value: { id: 17, access_profile: { organization_mode: 'personal', is_organization_member: true } } },
}))
vi.mock('../impersonation', () => ({ isImpersonating: () => false }))
vi.mock('../notify', () => ({ notifyError: vi.fn() }))
vi.mock('../../router', () => ({ router: { push: vi.fn() } }))

const expired = {
  status: 403, errorCode: 'SUBSCRIPTION.RECOVERY_ONLY',
  meta: { scope: 'personal_subscription', user_id: 17 },
}
const translate = (key: string) => key

it.each([false, true])('keeps the AI reset path when upgrades are %s', (upgrade_available) => {
  vi.mocked(canAccessPersonalBilling).mockReturnValue(true)
  const error = { status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
    meta: { scope: 'personal_subscription', quota_type: 'ai_tokens', user_id: 17, upgrade_available } }
  const guidance = resolveQuotaGuidance(error, 'copilot-send', translate)
  expect(guidance?.message).toMatch(/^errors.quotaGuidance.messageNotSent /)
  expect(guidance?.actions.map(action => action.location)).toEqual(upgrade_available
    ? ['/account/subscription/usage', '/account/subscription/plans'] : ['/account/subscription/usage'])
})

it('does not treat shared gateway capacity as upgradeable', () => {
  const error = { status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
    meta: { scope: 'gateway', quota_type: 'gateway.public_capacity_bytes' } }
  expect(resolveQuotaGuidance(error, 'copilot-update', translate))
    .toEqual({ message: 'errors.quotaGuidance.chatNotUpdated errors.quotaGuidance.sharedGateway', actions: [] })
})

describe('personal subscription recovery guidance', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(canAccessPersonalBilling).mockReturnValue(true)
  })

  it('explains why the backup did not start and offers subscription options to the affected owner', () => {
    presentError(expired, { kind: 'mutation', operation: 'backup-start' }, translate)

    expect(notifyError).toHaveBeenCalledWith(expect.objectContaining({
      message: 'errors.codes.personalBackupBlockedReview',
      action: expect.objectContaining({ label: 'errors.codes.personalRecoveryViewSubscription' }),
    }))
  })

  it('does not direct another user to their own subscription', () => {
    const otherOwner = { ...expired, meta: { ...expired.meta, user_id: (currentUser.value?.id ?? 17) + 1 } }
    presentError(otherOwner, { kind: 'mutation', operation: 'backup-start' }, translate)

    expect(notifyError).toHaveBeenCalledWith('errors.codes.personalBackupBlocked')
  })

  it('does not describe other blocked operations as a backup', () => {
    presentError(expired, { kind: 'mutation' }, translate)

    expect(notifyError).toHaveBeenCalledWith(expect.objectContaining({ message: 'errors.codes.personalSubscriptionExpired' }))
  })
})

describe('personal storage quota guidance', () => {
  const meta = { scope: 'personal_subscription', user_id: 17, quota_type: 'max_storage_bytes' }
  const full = { status: 403, errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED', meta }

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(canAccessPersonalBilling).mockReturnValue(true)
  })

  it.each([false, true])('only links to usage when the storage upgrade hint is %s', async (upgradeAvailable) => {
    presentError({ ...full, meta: { ...meta, upgrade_available: upgradeAvailable } },
      { kind: 'mutation', operation: 'backup-start' }, translate)

    const notification = vi.mocked(notifyError).mock.calls[0]?.[0]
    expect(notification).toMatchObject({
      message: 'errors.codes.personalBackupQuotaFreeSpace', action: { label: 'errors.codes.personalQuotaViewUsage' },
    })
    if (typeof notification !== 'object' || !notification?.action) throw new Error('Missing quota action')
    await notification.action.onClick()
    expect(router.push).toHaveBeenCalledWith('/account/subscription/usage')
    expect(notification.secondaryAction).toBeUndefined()
  })

  it('does not link to billing when the quota belongs to another user or billing is inaccessible', () => {
    const otherOwner = { ...full, meta: { ...meta, user_id: 18, upgrade_available: true } }
    presentError(otherOwner, { kind: 'mutation', operation: 'backup-start' }, translate)
    expect(notifyError).toHaveBeenCalledWith('errors.codes.personalBackupQuotaContactOwner')
    expect(resolveQuotaGuidance(otherOwner, 'backup-task', translate)).toEqual({
      message: 'errors.quotaGuidance.backupNotCompleted errors.quotaGuidance.contactOwner',
      actions: [],
    })
    vi.mocked(canAccessPersonalBilling).mockReturnValue(false)
    expect(resolvePersonalBillingAction(full, translate)).toBeNull()
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('keeps Resource Usage available to the owner when billing is inaccessible', () => {
    vi.mocked(canAccessPersonalBilling).mockReturnValue(false)
    const error = { ...full, meta: { ...meta, upgrade_available: true } }
    for (const operation of ['backup-start', 'backup-task'] as const) {
      expect(resolveQuotaGuidance(error, operation, translate)?.actions.map(action => action.location))
        .toEqual(['/account/usage'])
    }
  })

  it('does not say a backup failed to start outside the backup-start operation', () => {
    presentError(full, { kind: 'mutation' }, translate)
    expect(notifyError).toHaveBeenCalledWith(expect.objectContaining({ message: 'errors.codes.personalBackupStorageFull' }))
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('treats a personal organization-user storage failure without an owner as the current user', () => {
    const guidance = resolveQuotaGuidance({
      status: 403,
      errorCode: 'SUBSCRIPTION.QUOTA_EXCEEDED',
      meta: { scope: 'organization_user', quota_type: 'max_storage_bytes', used: 1151951612, limit: 1000000000 },
    }, 'backup-task', translate)
    expect(guidance?.message).toBe('errors.quotaGuidance.backupNotCompleted errors.quotaGuidance.storage')
    expect(guidance?.actions.map(action => action.location)).toEqual(['/account/usage'])
  })
})
