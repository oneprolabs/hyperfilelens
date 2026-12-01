import type { Account, Choice, Order } from './model'

export function confirmedPayments(orders: readonly Order[]) {
  return orders.flatMap(order => {
    const confirmedAt = order.paidAt ?? order.settledOn
    return confirmedAt && ['paid', 'activating', 'activationIssue'].includes(order.status)
      ? [{ order, confirmedAt }]
      : []
  }).sort((left, right) => right.confirmedAt.localeCompare(left.confirmedAt))
}

type SubscriptionChange = Choice & {
  id: string
  action: Order['action'] | 'subscriptionPlanChange'
  effective: string
  scheduled: boolean
}

export function subscriptionChanges(account: Account): SubscriptionChange[] {
  const changes = account.orders.filter(order => order.status === 'paid').map<SubscriptionChange>(order => ({
    id: order.id,
    plan: order.plan,
    cycle: order.cycle,
    action: order.action,
    effective: order.effective,
    scheduled: order.effective > account.today,
  }))
  const subscription = account.subscription
  if (subscription?.status === 'active' && subscription.scheduled && subscription.end > account.today) {
    changes.push({ ...subscription.scheduled, id: 'scheduled', action: 'subscriptionPlanChange', effective: subscription.end, scheduled: true })
  }
  return changes.sort((left, right) => right.effective.localeCompare(left.effective))
}
