import type { Account, Choice, Order, SubscriptionEvent } from './model'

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

export function subscriptionPlanSummary(change: SubscriptionChange, label: (choice: Choice) => string) {
  const before = change.before && label(change.before)
  const after = change.after && label(change.after)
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

export function subscriptionRecordListDate(change: SubscriptionChange) {
  return change.changedOn ? { value: change.changedOn, label: 'subscriptionRecordedAt' } as const : changeDate(change)
}

export function changeDate(change: SubscriptionChange) {
  if (change.applied) return { value: change.applied, label: 'subscriptionAppliedAt' } as const
  if (change.changedOn) return { value: change.changedOn, label: change.status === 'applied' ? 'subscriptionRecordedAt' : 'subscriptionStatusChangedAt' } as const
  if (change.expected) return { value: change.expected, label: 'expectedEffectiveDate' } as const
  if (change.requested) return { value: change.requested, label: 'subscriptionRequestedAt' } as const
  return undefined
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
  return changes.sort((left, right) => (changeDate(right)?.value ?? '').localeCompare(changeDate(left)?.value ?? ''))
}
