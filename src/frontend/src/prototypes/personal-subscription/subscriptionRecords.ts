import type { Account, Choice, Order, SubscriptionEvent } from './model'

export const paymentTimestampLabel = (order: Order) => order.charge?.source === 'stripe' ? 'paymentConfirmedAt' : 'paymentTime'

export function confirmedPayments(orders: readonly Order[]) {
  return orders.flatMap(order => {
    const confirmedAt = order.paidAt ?? order.settledOn
    return confirmedAt && ['paid', 'activating', 'activationIssue'].includes(order.status)
      ? [{ order, confirmedAt }]
      : []
  }).sort((left, right) => right.confirmedAt.localeCompare(left.confirmedAt))
}

type SubscriptionChange = {
  id: string
  action: Order['action'] | SubscriptionEvent['action']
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

export function changeDate(change: SubscriptionChange) {
  if (change.applied) return { value: change.applied, label: 'subscriptionAppliedAt' } as const
  if (change.changedOn) return { value: change.changedOn, label: 'subscriptionStatusChangedAt' } as const
  if (change.expected) return { value: change.expected, label: 'expectedEffectiveDate' } as const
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
