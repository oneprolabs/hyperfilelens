import { describe, expect, it } from 'vitest'
import { addDays, createOrder, newAccount, nextRenewal, setOrderIssue, setScheduledChange, settle, type Choice } from './model'
import { changeDate, confirmedPayments, paymentTimestampLabel, subscriptionChangeAction, subscriptionChanges, subscriptionEffectiveStatus, subscriptionPlanSummary, subscriptionRecordListDate } from './subscriptionRecords'

describe('subscription records', () => {
  it('keeps the recorded time in the list even when an effective time exists', () => {
    const change = { id: 'change', action: 'subscriptionChangeApplied', status: 'applied', applied: '2026-11-14', changedOn: '2026-11-15' } as const
    expect(subscriptionRecordListDate(change)).toEqual({ value: '2026-11-15', label: 'subscriptionRecordedAt' })
    expect(subscriptionRecordListDate({ ...change, changedOn: undefined })).toEqual({ value: '2026-11-14', label: 'subscriptionAppliedAt' })
  })

  it('shows effective-time context only where it applies to the status', () => {
    const legacy = { id: 'legacy', action: 'subscriptionChangeApplied', status: 'applied', changedOn: '2026-11-15' } as const
    expect(subscriptionEffectiveStatus(legacy)).toEqual({ label: 'subscriptionAppliedAtUnavailable' })
    expect(changeDate(legacy)?.label).toBe('subscriptionRecordedAt')
    expect(subscriptionEffectiveStatus({ ...legacy, action: 'subscriptionChangeRenewalOff' })).toBeUndefined()
    expect(subscriptionEffectiveStatus({ ...legacy, action: 'subscriptionEnded', applied: '2026-11-14' })).toBeUndefined()
    expect(subscriptionEffectiveStatus({ ...legacy, status: 'scheduled' })).toBeUndefined()
    expect(subscriptionEffectiveStatus({ ...legacy, status: 'cancelled', expected: '2026-11-16' })).toBeUndefined()
    expect(subscriptionEffectiveStatus({ ...legacy, status: 'blocked', expected: '2026-11-16' })).toBeUndefined()
    expect(subscriptionEffectiveStatus({ ...legacy, status: 'scheduled', expected: '2026-11-16' })).toEqual({ label: 'subscriptionStatusExpectedAt', value: '2026-11-16' })
    expect(subscriptionEffectiveStatus({ ...legacy, action: 'upgrade', applied: '2026-11-14' })).toEqual({ label: 'subscriptionStatusEffectiveAt', value: '2026-11-14' })
  })

  it('labels actual, expected and status dates according to the source field', () => {
    const base = { id: 'test', action: 'subscriptionPlanChange', expected: '2026-11-11' } as const
    expect(changeDate({ ...base, status: 'scheduled' })).toEqual({ value: '2026-11-11', label: 'expectedEffectiveDate' })
    expect(changeDate({ ...base, status: 'blocked', changedOn: '2026-11-12' })).toEqual({ value: '2026-11-12', label: 'subscriptionStatusChangedAt' })
    expect(changeDate({ ...base, status: 'applied', changedOn: '2026-11-14' })).toEqual({ value: '2026-11-14', label: 'subscriptionRecordedAt' })
    expect(changeDate({ ...base, status: 'applied', changedOn: '2026-11-14', applied: '2026-11-13' })).toEqual({ value: '2026-11-13', label: 'subscriptionAppliedAt' })
    expect(changeDate({ ...base, status: 'applied' })?.label).toBe('expectedEffectiveDate')
    expect(changeDate({ ...base, expected: undefined, status: 'scheduled', requested: '2026-11-01' })).toEqual({ value: '2026-11-01', label: 'subscriptionRequestedAt' })
  })

  it('keeps the change type separate from a status-only or unknown source action', () => {
    const change = { id: 'test', status: 'applied' } as const
    expect(subscriptionChangeAction({ ...change, action: 'upgrade' })).toBe('upgrade')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionChangeApplied' })).toBe('subscriptionPlanChange')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionEntitlementRestored' })).toBe('subscriptionEntitlementRestored')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionChangeScheduled' })).toBe('subscriptionScheduleCreated')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionChangeCleared' })).toBe('subscriptionScheduleCancelled')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionChangeEnded' })).toBe('subscriptionEnded')
    expect(subscriptionChangeAction({ ...change, action: 'subscriptionChangeRenewalOff' })).toBe('subscriptionChangeRenewalOff')
    expect(subscriptionChangeAction({ ...change, action: 'unknown' })).toBe('subscriptionChangeGeneric')
  })

  it('only shows a transition when both plan labels are present and differ', () => {
    const base = { id: 'test', action: 'renewal', status: 'applied' } as const
    const monthly = { plan: 'plus', cycle: 'monthly' } as const
    const yearly = { plan: 'plus', cycle: 'yearly' } as const
    const label = (choice: Choice) => `${choice.plan} · ${choice.cycle}`
    expect(subscriptionPlanSummary({ ...base, before: monthly, after: yearly }, label)).toBe('plus · monthly → plus · yearly')
    expect(subscriptionPlanSummary({ ...base, before: monthly, after: { ...monthly } }, label)).toBe('plus · monthly')
    expect(subscriptionPlanSummary({ ...base, after: monthly }, label)).toBe('plus · monthly')
    expect(subscriptionPlanSummary({ ...base, before: monthly }, label)).toBe('plus · monthly')
    expect(subscriptionPlanSummary(base, label)).toBe('—')
  })

  it('keeps explicitly confirmed payments with no timestamp after dated payments', () => {
    const order = createOrder(newAccount(), { plan: 'plus', cycle: 'monthly' }, 'purchase')
    const undated = { ...order, status: 'paid', paymentConfirmed: true } as const
    const dated = { ...undated, id: 'dated', paidAt: '2026-12-01T00:00:00Z' }
    const unconfirmed = { ...dated, id: 'unconfirmed', paymentConfirmed: false }
    expect(confirmedPayments([undated, dated, unconfirmed])).toEqual([
      { order: dated, confirmedAt: dated.paidAt }, { order: undated, confirmedAt: undefined },
    ])
  })

  it('shows confirmed charges even when activation is still pending, but excludes unpaid orders', () => {
    const account = newAccount()
    const charged = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    settle(account, charged, 'activating')
    const unpaid = createOrder(newAccount(), { plan: 'pro', cycle: 'monthly' }, 'purchase')
    account.orders.push({ ...unpaid, id: 'HFL-0002' })
    expect(confirmedPayments(account.orders)).toEqual([{ order: charged, confirmedAt: charged.paidAt }])
    expect(charged.charge).toEqual({ source: 'demo', amount: charged.amount, currency: 'USD' })
    expect(paymentTimestampLabel(charged)).toBe('paymentTime')
    expect(subscriptionChanges(account)).toEqual([])
  })

  it('keeps an effective purchase distinct from a scheduled change', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    if (!account.subscription) throw new Error('Expected an active subscription')
    account.subscription.scheduled = { plan: 'plus', cycle: 'yearly' }
    expect(subscriptionChanges(account)).toMatchObject([
      { action: 'subscriptionPlanChange', after: { plan: 'plus', cycle: 'yearly' }, expected: account.subscription.end, status: 'scheduled' },
      { action: 'purchase', before: { plan: 'free' }, after: { plan: 'pro' }, applied: order.effective, status: 'applied' },
    ])
  })

  it('does not use the order creation date as proof of a payment', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    expect(confirmedPayments([{ ...order, status: 'paid' }])).toEqual([])
    expect(confirmedPayments([{ ...order, status: 'paid', settledOn: account.today }])).toHaveLength(1)
  })

  it('does not replace or duplicate an identical scheduled change', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    const choice = { plan: 'plus', cycle: 'yearly' } as const
    expect(setScheduledChange(account, choice)).toBe(true)
    expect(setScheduledChange(account, { ...choice })).toBe(false)
    expect(subscriptionChanges(account).filter(change => change.action === 'subscriptionPlanChange')).toMatchObject([{ after: choice, status: 'scheduled' }])
  })

  it('preserves replaced, cancelled and applied schedule records without duplicating the linked renewal', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    setScheduledChange(account, { plan: 'plus', cycle: 'monthly' })
    setScheduledChange(account)
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    nextRenewal(account, 'paid')
    const changes = subscriptionChanges(account)
    expect(changes.filter(change => change.action === 'subscriptionPlanChange').map(change => change.status)).toEqual(['applied', 'cancelled', 'replaced'])
    expect(changes.filter(change => change.orderId === account.orders[0]?.id)).toMatchObject([{ action: 'subscriptionPlanChange', applied: account.today }])
  })

  it('retains a storage-blocked scheduled change and links its eventual manual renewal', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    account.storage = 105
    nextRenewal(account, 'paid')
    expect(subscriptionChanges(account)).toEqual(expect.arrayContaining([
      expect.objectContaining({ action: 'subscriptionPlanChange', status: 'blocked', interruption: { date: account.today, reason: 'storage' } }),
      expect.objectContaining({ action: 'subscriptionEnded', status: 'applied', applied: account.today }),
    ]))
    expect(confirmedPayments(account.orders)).toHaveLength(1)
    const original = account.subscriptionEvents?.find(event => event.action === 'subscriptionPlanChange')
    account.today = addDays(account.today, 2)
    account.storage = 10
    const renewal = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'renewal')
    settle(account, renewal, 'paid')
    expect(subscriptionChanges(account).filter(change => change.action === 'subscriptionPlanChange' || change.action === 'renewal')).toMatchObject([
      { id: original?.id, status: 'applied', expected: addDays(account.today, -2), applied: account.today, orderId: renewal.id, interruption: { reason: 'storage', date: addDays(account.today, -2) } },
    ])
  })

  it('shows waiting for manual renewal as distinct from a blocked renewal', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    if (!account.subscription) throw new Error('Expected an active subscription')
    account.subscription.autoRenew = false
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    nextRenewal(account, 'paid')
    expect(subscriptionChanges(account).find(change => change.action === 'subscriptionPlanChange')).toMatchObject({
      status: 'awaitingManualRenewal', interruption: { reason: 'manualRenewal', date: account.today },
    })
    expect(confirmedPayments(account.orders)).toHaveLength(1)
    const renewal = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'renewal')
    settle(account, renewal, 'paid')
    expect(subscriptionChanges(account).find(change => change.action === 'subscriptionPlanChange')).toMatchObject({
      status: 'applied', orderId: renewal.id, interruption: { reason: 'manualRenewal' },
    })
  })

  it('preserves the failed automatic payment when the same renewal order succeeds on retry', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    nextRenewal(account, 'failed')
    const order = account.orders[0]!
    const failedOn = account.today
    const planChanges = () => subscriptionChanges(account).filter(change => change.action === 'subscriptionPlanChange' || change.action === 'renewal')
    expect(planChanges()).toMatchObject([{ status: 'blocked', orderId: order.id, interruption: { reason: 'paymentFailed', date: failedOn } }])
    account.today = addDays(account.today, 1)
    settle(account, order, 'paid')
    expect(planChanges()).toMatchObject([{
      status: 'applied', orderId: order.id, applied: account.today,
      interruption: { reason: 'paymentFailed', date: failedOn, orderId: order.id },
    }])
  })

  it('does not mark an interrupted schedule as applied when a different plan is purchased', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    setScheduledChange(account, { plan: 'plus', cycle: 'yearly' })
    nextRenewal(account, 'failed')
    const purchase = createOrder(account, { plan: 'pro', cycle: 'yearly' }, 'purchase')
    settle(account, purchase, 'paid')
    const changes = subscriptionChanges(account)
    expect(changes.find(change => change.action === 'subscriptionPlanChange')).toMatchObject({ status: 'replaced', interruption: { reason: 'paymentFailed' } })
    expect(changes.find(change => change.orderId === purchase.id)).toMatchObject({ status: 'applied', action: 'purchase' })
  })

  it('keeps sandbox charge facts separate from the quote and the delayed activation date', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    const charge = { source: 'stripe', amount: 10.14, currency: 'USD', reference: 'pi_123' } as const
    settle(account, order, 'activating', charge)
    const paidAt = order.paidAt
    expect(paymentTimestampLabel(order)).toBe('paymentConfirmedAt')
    expect(subscriptionChanges(account)).toEqual([])
    account.today = addDays(account.today, 1)
    settle(account, order, 'paid')
    expect(order).toMatchObject({ charge, paidAt, appliedOn: account.today })
    expect(order.amount).not.toBe(charge.amount)
    expect(order.paymentCardLast4).toBeUndefined()
    expect(order.paymentMethod).toBeUndefined()
  })

  it('records an order issue without implying a confirmed charge', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'failed')
    expect(order.issue).toEqual({ reason: 'paymentFailedNote', date: account.today })
    account.today = addDays(account.today, 1)
    setOrderIssue(account, order, 'cancelled')
    expect(order.issue).toEqual({ reason: 'orderCancelledNotice', date: account.today })
    expect(confirmedPayments(account.orders)).toEqual([])
  })
})
