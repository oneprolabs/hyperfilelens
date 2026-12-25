import { canAccessPersonalBilling, currentUser } from '../../composables/useAuth'
import { isImpersonating } from '../impersonation'
import { notifyError } from '../notify'
import { isAbortError } from './normalizer'
import {
  resolveErrorCode,
  resolveErrorMessage,
  resolvePersonalQuotaAction,
  resolvePersonalRecoveryPath,
  resolvePersonalStorageQuotaOwner,
  resolveQuotaContext,
  resolveQuotaIncreaseRequestPath,
  type TranslateFn,
} from './resolver'
import type { ErrorContext, QuotaOperation } from './types'

function canManageUsageRequests(): boolean {
  if (!__HFL_EXTENSIONS_FRONTEND__) return false
  const grants = currentUser.value?.access_profile?.permissions || []
  return grants.includes('configuration.subscriptions.manage')
}

export function resolvePersonalBillingAction(err: unknown, t?: TranslateFn) {
  const userId = currentUser.value?.id
  const recovery = resolvePersonalRecoveryPath(err, userId)
  const quotaAction = resolvePersonalQuotaAction(err, userId)
  if ((!recovery && !quotaAction) || !canAccessPersonalBilling()) return null
  if (recovery) return { location: recovery, label: t ? t('errors.codes.personalRecoveryViewSubscription') : 'View subscription' }
  if (quotaAction === 'plans') {
    return { location: '/account/subscription/plans', label: t ? t('errors.codes.personalQuotaViewPlans') : 'View plans' }
  }
  if (quotaAction === 'usage') {
    return personalQuotaUsageAction(t)
  }
  return null
}

function personalQuotaUsageAction(t?: TranslateFn) {
  return { location: '/account/subscription/usage', label: t ? t('errors.codes.personalQuotaViewUsage') : 'View usage' }
}

function resolveBackupStartQuotaMessage(err: unknown, location: string | undefined, t?: TranslateFn): string | undefined {
  const owner = resolvePersonalStorageQuotaOwner(err)
  if (owner === undefined) return undefined
  if (currentUser.value?.id !== owner) {
    return t ? t('errors.codes.personalBackupQuotaContactOwner') : 'The backup did not start because the repository owner’s storage quota is full. Ask the repository owner to resolve the quota issue, then try again.'
  }
  if (location === '/account/subscription/plans') {
    return t ? t('errors.codes.personalBackupQuotaUpgrade') : 'The backup did not start because your storage quota is full. Free up backup storage and retry once the recorded usage drops below your limit, or upgrade to a plan with more storage.'
  }
  return t ? t('errors.codes.personalBackupQuotaFreeSpace') : 'The backup did not start because your storage quota is full. Free up backup storage, then try again once the recorded usage drops below your limit.'
}

const quotaResults = {
  'backup-start': ['backupNotStarted', 'The backup did not start.'],
  'backup-task': ['backupNotCompleted', 'The backup did not complete.'],
  'copilot-send': ['messageNotSent', 'The message was not sent.'],
  'copilot-clarify': ['clarificationNotSent', 'The clarification was not submitted.'],
  'copilot-create': ['chatNotReady', 'The chat could not be set up.'],
  'copilot-update': ['chatNotUpdated', 'The chat data was not updated.'],
} as const

export function resolveQuotaGuidance(err: unknown, operation: QuotaOperation, t?: TranslateFn) {
  const quota = resolveQuotaContext(err)
  if (!quota) return null
  const user = currentUser.value
  const personal = __HFL_EXTENSIONS_FRONTEND__ && !isImpersonating()
    && user?.access_profile?.organization_mode === 'personal' && user.access_profile.is_organization_member === true
  const ownsQuota = Boolean(user?.id && (
    user.id === quota.owner
    || (personal && quota.owner == null && quota.scope === 'organization_user')
  ))
  const billing = resolvePersonalBillingAction(err, t)
  const upgrade = billing?.location === '/account/subscription/plans' ? billing : undefined
  const usage = { location: '/account/usage', label: t ? t('errors.codes.personalQuotaViewUsage') : 'View usage' }
  const text = (key: string, fallback: string) => t ? t(`errors.quotaGuidance.${key}`) : fallback
  const [resultKey, resultFallback] = quotaResults[operation]
  const result = text(resultKey, resultFallback)
  const guidance = (reason: string, actions: Array<typeof usage> = []) => ({ message: `${result} ${reason}`, actions })

  if ((operation === 'backup-start' || operation === 'backup-task') && quota.meter === 'max_storage_bytes') {
    if (quota.scope === 'personal_subscription' && operation === 'backup-start') {
      const message = resolveBackupStartQuotaMessage(err, billing?.location, t)
      if (message) return { message, actions: billing ? [personalQuotaUsageAction(t), ...(upgrade ? [upgrade] : [])] : [] }
    }
    if (quota.scope !== 'personal_subscription' && !(personal && quota.scope === 'organization_user')) return null
    if (!ownsQuota) return guidance(text('contactOwner', 'The repository owner’s backup storage is full. Ask the owner to free up space before retrying.'))
    return guidance(text(upgrade ? 'storageWithUpgrade' : 'storage', upgrade
      ? 'Your backup storage is full. Free up space and retry once usage drops below the limit, or upgrade to a plan with more storage.'
      : 'Your backup storage is full. Free up space and retry once usage drops below the limit.'), billing
      ? [personalQuotaUsageAction(t), ...(upgrade ? [upgrade] : [])] : personal ? [usage] : [])
  }

  if ((operation === 'copilot-send' || operation === 'copilot-clarify') && quota.meter === 'ai_tokens' && ownsQuota) {
    if (quota.scope === 'personal_subscription') {
      return guidance(text(upgrade ? 'tokensWithUpgrade' : 'tokens', upgrade
        ? 'Your monthly AI Token allowance is exhausted. Check usage for the reset date, or upgrade to a plan with more tokens.'
        : 'Your monthly AI Token allowance is exhausted. Check usage for the reset date and retry after it resets.'),
      billing ? [personalQuotaUsageAction(t), ...(upgrade ? [upgrade] : [])] : [])
    }
    if (personal && quota.scope === 'organization_user') {
      return guidance(text('assignedTokens', 'Your AI Token limit has been reached. Check your usage or ask your administrator about your limit.'), [usage])
    }
  }

  if (operation === 'copilot-create' || operation === 'copilot-update') {
    if (personal && quota.scope === 'organization_user' && quota.meter === 'max_public_gateway_capacity_bytes'
      && (ownsQuota || quota.owner === undefined)) {
      return guidance(text('gatewayUsage', 'The selected data exceeds available Public Data Gateway capacity. Check your resource usage; retry with less data or once capacity is available.'), [usage])
    }
    if (quota.scope === 'gateway' || quota.meter === 'max_public_gateway_capacity_bytes') {
      return guidance(text('sharedGateway', 'The shared Data Gateway has insufficient capacity. Retry when capacity is available or contact your administrator.'))
    }
  }
  return null
}

export function resolveChatUpdateCapacityGuidance(update: { status?: string; error?: string } | null | undefined, t: TranslateFn) {
  if (update?.status !== 'failed' || update.error !== 'The snapshot exceeds Data Gateway capacity or subscription limits.') return null
  return `${t('errors.quotaGuidance.chatNotUpdated')} ${t('errors.quotaGuidance.updateCapacity')}`
}

export function presentError(
  err: unknown,
  ctx: ErrorContext,
  t?: TranslateFn,
  fallback = 'Request failed',
): string {
  if (isAbortError(err)) return ''
  if (ctx.kind === 'background') return ''

  const billingAction = ctx.kind === 'mutation' ? resolvePersonalBillingAction(err, t) : null
  const backupStart = ctx.kind === 'mutation' && ctx.operation === 'backup-start'
  const backupBlocked = backupStart && resolveErrorCode(err) === 'SUBSCRIPTION.RECOVERY_ONLY'
  const quotaGuidance = ctx.kind === 'mutation' && ctx.operation ? resolveQuotaGuidance(err, ctx.operation, t) : null
  const message = backupBlocked
    ? billingAction
      ? (t ? t('errors.codes.personalBackupBlockedReview') : 'The personal subscription has expired, so the backup did not start. You can review the available options on the subscription page.')
      : (t ? t('errors.codes.personalBackupBlocked') : 'The personal subscription has expired, so the backup did not start.')
    : quotaGuidance?.message ?? resolveErrorMessage(err, t, fallback)
  if (!message) return ''

  if (ctx.kind === 'mutation') {
    const requestPath = canManageUsageRequests()
      ? resolveQuotaIncreaseRequestPath(err)
      : null
    const requestAction = requestPath ? {
      location: requestPath,
      label: t ? t('errors.codes.subscriptionQuotaRequestAction') : 'Request Quota Increase',
    } : undefined
    const primary = quotaGuidance ? quotaGuidance.actions[0] ?? requestAction : billingAction ?? requestAction
    const secondary = quotaGuidance?.actions[1]
    const toToastAction = ({ location, label }: NonNullable<typeof primary>) => ({
      label,
      onClick: async () => {
        const { router } = await import('../../router')
        await router.push(location)
      },
    })
    if (primary) {
      notifyError({ message, action: toToastAction(primary), secondaryAction: secondary && toToastAction(secondary) })
    } else {
      notifyError(message)
    }
    return message
  }

  // page-load / drawer-load / form / offline: caller renders inline UI
  return message
}
