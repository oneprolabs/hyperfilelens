import { describe, expect, it } from 'vitest'
import { createOrder, newAccount, settle } from './model'
import { confirmedPayments, subscriptionChanges } from './subscriptionRecords'

describe('subscription records', () => {
  it('shows confirmed charges even when activation is still pending, but excludes unpaid orders', () => {
    const account = newAccount()
    const charged = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    settle(account, charged, 'activating')
    const unpaid = createOrder(newAccount(), { plan: 'pro', cycle: 'monthly' }, 'purchase')
    account.orders.push({ ...unpaid, id: 'HFL-0002' })
    expect(confirmedPayments(account.orders)).toEqual([{ order: charged, confirmedAt: charged.paidAt }])
    expect(subscriptionChanges(account)).toEqual([])
  })

  it('keeps an effective purchase distinct from a scheduled change', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    if (!account.subscription) throw new Error('Expected an active subscription')
    account.subscription.scheduled = { plan: 'plus', cycle: 'yearly' }
    expect(subscriptionChanges(account)).toMatchObject([
      { action: 'subscriptionPlanChange', plan: 'plus', effective: account.subscription.end, scheduled: true },
      { action: 'purchase', plan: 'pro', effective: order.effective, scheduled: false },
    ])
  })

  it('does not use the order creation date as proof of a payment', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    expect(confirmedPayments([{ ...order, status: 'paid' }])).toEqual([])
    expect(confirmedPayments([{ ...order, status: 'paid', settledOn: account.today }])).toHaveLength(1)
  })
})
