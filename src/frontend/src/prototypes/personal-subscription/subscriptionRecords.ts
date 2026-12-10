import type { Account, Choice, Order, SubscriptionEvent } from './model'

export function formatBillingRecordDate(value: string, locale: string) {
  const dateOnly = value.length === 10
  return new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium', timeStyle: dateOnly ? undefined : 'medium', hour12: false, timeZone: dateOnly ? 'UTC' : undefined,
  }).format(new Date(dateOnly ? `${value}T00:00Z` : value))
}

const changeStatus = {
  scheduled: { label: 'subscriptionChangeScheduled', tone: 'info' },
  applied: { label: 'subscriptionChangeApplied', tone: 'success' },
  cancelled: { label: 'cancelled', tone: 'neutral' },
  replaced: { label: 'subscriptionChangeReplaced', tone: 'neutral' },
  blocked: { label: 'subscriptionChangeBlocked', tone: 'warning' },
  awaitingManualRenewal: { label: 'subscriptionChangeAwaitingManual', tone: 'info' },
} as const

export function billingChangeStatus(change: SubscriptionChange) {
  return subscriptionChangeAction(change) === 'subscriptionScheduleCancelled'
    ? { label: 'subscriptionCancellationCompleted', tone: 'success' } as const
    : changeStatus[change.status]
}

export type PaymentOrder = Pick<Order, 'id' | 'plan' | 'cycle' | 'status' | 'paidAt' | 'settledOn' | 'charge' | 'paymentMethod' | 'paymentCardLast4'> & { amount?: number; currency?: string; paymentConfirmed?: boolean }

export const paymentTimestampLabel = (order: PaymentOrder) => order.charge?.source === 'stripe' || order.currency ? 'paymentConfirmedAt' : 'paymentTime'

export function confirmedPayments(orders: readonly PaymentOrder[]) {
  return orders.flatMap(order => {
    const confirmedAt = order.paidAt ?? order.settledOn
    return (order.paymentConfirmed ?? (Boolean(confirmedAt) && ['paid', 'activating', 'activationIssue'].includes(order.status)))
      ? [{ order, confirmedAt }]
      : []
  }).sort((left, right) => (right.confirmedAt ?? '').localeCompare(left.confirmedAt ?? ''))
}

export type SubscriptionChange = {
  id: string
  action: string
  before?: Choice
  after?: Choice
  cancelledTarget?: Choice
  requested?: string
  expected?: string
  applied?: string
  end?: string
  changedOn?: string
  orderId?: string
  interruption?: SubscriptionEvent['interruption']
  status: SubscriptionEvent['status']
}

const subscriptionChangeActions = new Set([
  'purchase', 'upgrade', 'renewal', 'subscriptionPlanChange', 'subscriptionEnded', 'subscriptionSwitchToFree', 'subscriptionEntitlementRestored',
  'subscriptionChangeRenewalOn', 'subscriptionChangeRenewalOff', 'subscriptionPlanUpgrade', 'subscriptionPlanDowngrade',
  'subscriptionCycleChanged', 'subscriptionScheduleCreated', 'subscriptionScheduleCancelled',
])

export function subscriptionChangeAction(change: SubscriptionChange) {
  if (change.action === 'subscriptionChangeApplied') return 'subscriptionPlanChange'
  if (change.action === 'subscriptionChangeScheduled') return 'subscriptionScheduleCreated'
  if (change.action === 'subscriptionChangeCleared') return 'subscriptionScheduleCancelled'
  if (change.action === 'subscriptionChangeEnded') return 'subscriptionEnded'
  return subscriptionChangeActions.has(change.action) ? change.action : 'subscriptionChangeGeneric'
}

export function subscriptionPlanSummary(change: SubscriptionChange, label: (choice: Choice) => string, targetLabel: (plan: string) => string) {
  if (subscriptionChangeAction(change) === 'subscriptionScheduleCancelled') {
    return change.cancelledTarget ? label(change.cancelledTarget) : '—'
  }
  const before = change.before && label(change.before)
  const after = change.after && label(change.after)
  if (!before && after && subscriptionChangeAction(change) === 'subscriptionScheduleCreated') return targetLabel(after)
  return before && after && before !== after ? `${before} → ${after}` : after ?? before ?? '—'
}

export function subscriptionEffectiveStatus(change: SubscriptionChange) {
  if (change.status === 'scheduled' && change.expected) {
    return { label: 'subscriptionStatusExpectedAt', value: change.expected } as const
  }
  if (change.status !== 'applied' || subscriptionChangeAction(change) === 'subscriptionEnded') return
  if (change.applied) return { label: 'subscriptionStatusEffectiveAt', value: change.applied } as const
  if (['subscriptionChangeApplied', 'subscriptionEntitlementRestored', 'subscriptionPlanChange', 'subscriptionPlanUpgrade',
    'subscriptionPlanDowngrade', 'subscriptionCycleChanged'].includes(change.action)) {
    return { label: 'subscriptionAppliedAtUnavailable' } as const
  }
}

export function subscriptionChanges(account: Account): SubscriptionChange[] {
  const events = account.subscriptionEvents ?? []
  const linkedOrders = new Set(events.filter(event => event.status === 'applied').map(event => event.orderId))
  const changes = account.orders.filter(order => order.status === 'paid' && !linkedOrders.has(order.id)).map<SubscriptionChange>(order => ({
    id: order.id,
    action: order.action,
    before: order.previousChoice,
    after: { plan: order.plan, cycle: order.cycle },
    requested: order.createdAt ?? order.date,
    expected: order.effective,
    applied: order.appliedOn && order.appliedOn <= account.today ? order.appliedOn : undefined,
    end: order.end,
    orderId: order.id,
    status: order.effective > account.today ? 'scheduled' : 'applied',
  }))
  changes.push(...events)
  const subscription = account.subscription
  if (subscription?.status === 'active' && subscription.scheduled && subscription.end > account.today && !events.some(event => event.status === 'scheduled')) {
    changes.push({ before: { plan: subscription.plan, cycle: subscription.cycle }, after: subscription.scheduled, id: 'scheduled', action: 'subscriptionPlanChange', expected: subscription.end, status: 'scheduled' })
  }
  return changes.sort((left, right) => (right.changedOn ?? '').localeCompare(left.changedOn ?? ''))
}
