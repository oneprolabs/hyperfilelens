import { describe, expect, it } from 'vitest'
import { existingCheckoutOrder, expireCheckoutOrders, quoteCheckout, submitCheckoutOrder } from './model'
import { changePurchaseCycle, checkoutAutoRenewal, confirmDemoRenewalCard, publicPlans, reconcileDemoPayment, submitDemoRenewalCard } from './model'
import { addDays, advanceAccountDate, billingRecordFor, canManuallyRenew, changeRenewalPaymentMethod, createOrder, demoCheckoutTaxBreakdown, isFailedRenewalForSubscription, nearingQuota, newAccount, nextRenewal, nextTokenResetDate, periodEnd, planFor, planPrice, plans, recoveryFor, refreshDemoPayment, renewalPaymentMethodFor, settle, submitDemoPayment, switchToFree, willAutoRenew, renewalReminderFor, yearlySavings } from './model'

describe('personal subscription preview', () => {
  const checkoutTime = Date.parse('2026-12-01T12:00:00Z')

  it('identifies an existing order before checkout without creating or expiring any order', () => {
    const account = newAccount()
    const yearly = quoteCheckout(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    const { order } = submitCheckoutOrder(account, yearly, checkoutTime)
    const next = checkoutTime + 1
    expect(existingCheckoutOrder(account, yearly, next)).toEqual({ order, matches: true })
    expect(existingCheckoutOrder(account, { ...yearly, cycle: 'monthly' }, next)).toEqual({ order, matches: false })
    expect(existingCheckoutOrder(account, { ...yearly, plan: 'pro' }, next)).toEqual({ order, matches: false })
    expect(existingCheckoutOrder(account, { ...yearly, action: 'upgrade' }, next)).toEqual({ order, matches: false })
    expect(existingCheckoutOrder(account, yearly, order.expiresAt!)).toBeUndefined()
    expect(existingCheckoutOrder(newAccount(), yearly, next)).toBeUndefined()
    expect(account.orders).toEqual([order])
    expect(order.status).toBe('pending')
  })

  it('only creates a payable order at submission and keeps the same order on retry', () => {
    const account = newAccount()
    const quote = quoteCheckout(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    const yearly = quoteCheckout(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    expect(account.orders).toEqual([])
    expect(yearly.amount).toBeGreaterThan(quote.amount)
    const submitted = submitCheckoutOrder(account, yearly, checkoutTime)
    expect(submitted).toMatchObject({ kind: 'pay', order: { cycle: 'yearly', expiresAt: checkoutTime + 30 * 60_000 } })
    expect(submitCheckoutOrder(account, yearly, checkoutTime + 1_000).order).toBe(submitted.order)
    expect(account.orders).toHaveLength(1)
  })

  it('requires confirmation before replacing a different pending order', () => {
    const account = newAccount()
    const quote = quoteCheckout(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    const original = submitCheckoutOrder(account, quote, checkoutTime).order
    const otherQuote = quoteCheckout(account, { plan: 'pro', cycle: 'yearly' }, 'purchase')
    expect(submitCheckoutOrder(account, otherQuote, checkoutTime + 1)).toEqual({ kind: 'replace', order: original })
    expect(original.status).toBe('pending')
    expect(account.orders).toHaveLength(1)
    const next = submitCheckoutOrder(account, otherQuote, checkoutTime + 1, original.id)
    expect(next).toMatchObject({ kind: 'pay', order: { plan: 'pro', cycle: 'yearly' } })
    expect(original).toMatchObject({ status: 'replaced', replacedByOrderId: next.order.id })
    expect(account.orders.filter(order => order.status === 'pending')).toEqual([next.order])
    settle(account, original, 'paid')
    expect(original.status).toBe('replaced')
    expect(account.subscription).toBeNull()
  })

  it('requires a fresh submission if the original order expires during replacement confirmation', () => {
    const account = newAccount()
    const originalQuote = quoteCheckout(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    const nextQuote = quoteCheckout(account, { plan: 'pro', cycle: 'yearly' }, 'purchase')
    const original = submitCheckoutOrder(account, originalQuote, checkoutTime).order
    const deadline = original.expiresAt!
    expect(submitCheckoutOrder(account, nextQuote, deadline - 1)).toEqual({ kind: 'replace', order: original })
    expect(submitCheckoutOrder(account, nextQuote, deadline, original.id)).toEqual({ kind: 'expired', order: original })
    expect(original.status).toBe('orderExpired')
    expect(account.orders).toEqual([original])
    expect(submitCheckoutOrder(account, nextQuote, deadline).kind).toBe('pay')
    expect(original.status).toBe('orderExpired')
  })

  it('expires unpaid orders at the deadline and never replaces a payment in progress', () => {
    const account = newAccount()
    const quote = quoteCheckout(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    const original = submitCheckoutOrder(account, quote, checkoutTime).order
    const deadline = checkoutTime + 30 * 60_000
    expireCheckoutOrders(account, deadline)
    expect(original.status).toBe('orderExpired')
    settle(account, original, 'paid')
    expect(account.subscription).toBeNull()
    const replacement = submitCheckoutOrder(account, quote, deadline).order
    expect(replacement.id).not.toBe(original.id)
    settle(account, replacement, 'processing')
    expect(submitCheckoutOrder(account, quote, deadline + 30 * 60_000)).toEqual({ kind: 'progress', order: replacement })
  })

  it('defaults new checkout purchases to auto-renew, even for pending orders with a legacy opt-out', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    order.autoRenewRequested = false
    const replacement = changePurchaseCycle(account, order, 'yearly')!
    expect(checkoutAutoRenewal(order, null, 'card')).toBe(true)
    replacement.autoRenewRequested = checkoutAutoRenewal(replacement, null, 'card')
    settle(account, replacement, 'paid')
    expect(account.subscription).toMatchObject({ cycle: 'yearly', autoRenew: true })
  })

  it('keeps an existing renewal opt-out when paying an upgrade or renewal', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    const subscription = account.subscription!
    subscription.autoRenew = false
    const upgrade = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'upgrade')
    const renewal = createOrder(account, subscription, 'renewal')
    expect(checkoutAutoRenewal(renewal, subscription, 'card')).toBe(false)
    upgrade.autoRenewRequested = checkoutAutoRenewal(upgrade, subscription, 'card')
    settle(account, upgrade, 'paid')
    expect(account.subscription).toMatchObject({ plan: 'pro', autoRenew: false })
  })

  it('applies a verified replacement card to the next renewal without changing the paid order', () => {
    const account = newAccount()
    const original = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    original.paymentMethod = 'card'
    original.paymentCardLast4 = '4242'
    settle(account, original, 'paid')
    const subscription = account.subscription!
    const end = subscription.end

    submitDemoRenewalCard(subscription, '8888', 'failed')
    expect(subscription.renewalCardLast4).toBe('4242')
    submitDemoRenewalCard(subscription, '8888', 'pending')
    expect(subscription.renewalCardLast4).toBe('4242')
    expect(confirmDemoRenewalCard(subscription)).toBe(true)
    expect(confirmDemoRenewalCard(subscription)).toBe(false)
    expect(subscription).toMatchObject({ renewalCardLast4: '8888', end, autoRenew: true })
    expect(account.orders).toEqual([original])

    nextRenewal(account, 'paid')
    expect(account.orders[0]).toMatchObject({ action: 'renewal', status: 'paid', paymentCardLast4: '8888' })
    expect(original.paymentCardLast4).toBe('4242')
  })

  it('does not enable automatic renewal when a card is saved for a manual renewal plan', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    order.autoRenewRequested = false
    settle(account, order, 'paid')
    submitDemoRenewalCard(account.subscription!, '8888', 'verified')
    expect(account.subscription).toMatchObject({ autoRenew: false, renewalCardLast4: '8888' })
    expect(account.orders).toEqual([order])
  })
  it('keeps an unconfirmed payment pending across refreshes until reconciliation', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    expect(order.status).toBe('pending')
    submitDemoPayment(account, order, 'awaitingReconciliation')
    expect(order).toMatchObject({ status: 'processing', demoAwaitingReconciliation: true })
    expect(order.demoConfirmOnRefresh).toBeUndefined()
    submitDemoPayment(account, order, 'paid')
    expect(order.demoConfirmOnRefresh).toBeUndefined()

    const restored: typeof account = JSON.parse(JSON.stringify(account))
    const restoredOrder = restored.orders[0]!
    refreshDemoPayment(restored, restoredOrder)
    refreshDemoPayment(restored, restoredOrder)
    expect(restoredOrder.status).toBe('processing')
    expect(restoredOrder.paidAt).toBeUndefined()
    expect(restored.subscription).toBeNull()

    reconcileDemoPayment(restored, restoredOrder)
    expect(restoredOrder.status).toBe('paid')
    expect(restoredOrder.paidAt).toBeDefined()
    expect(restoredOrder.demoAwaitingReconciliation).toBeUndefined()
    const subscription = restored.subscription
    expect(subscription).toMatchObject({ status: 'active', plan: 'plus' })
    const paidAt = restoredOrder.paidAt
    restored.totalTokens = 100
    reconcileDemoPayment(restored, restoredOrder)
    refreshDemoPayment(restored, restoredOrder)
    expect(restored.subscription).toBe(subscription)
    expect(restored.totalTokens).toBe(100)
    expect(restoredOrder.paidAt).toBe(paidAt)
    expect(restored.orders).toEqual([restoredOrder])
  })

  it('replaces an unpaid first-purchase quote without changing the selected renewal method', () => {
    const account = newAccount()
    const monthly = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    monthly.autoRenewRequested = false
    const yearly = changePurchaseCycle(account, monthly, 'yearly')!
    expect(yearly).toMatchObject({ plan: 'pro', cycle: 'yearly', amount: 274.89, autoRenewRequested: false, status: 'pending' })
    expect(yearly.end).not.toBe(monthly.end)
    expect(monthly.status).toBe('superseded')
    expect(account.orders.filter(order => order.status === 'pending')).toEqual([yearly])
    expect(changePurchaseCycle(account, monthly, 'yearly')).toBeUndefined()
  })

  it('prevents switching the billing cycle for renewals and upgrades', () => {
    for (const action of ['renewal', 'upgrade'] as const) {
      const account = newAccount()
      const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, action)
      expect(changePurchaseCycle(account, order, 'yearly')).toBeUndefined()
    }
  })
  it.each([
    [274.89, 249.90, 24.99],
    [5.81, 5.28, 0.53],
    [0.06, 0.05, 0.01],
    [0, 0, 0],
  ])('splits the tax-inclusive demo total %s without increasing it', (total, subtotal, tax) => {
    const breakdown = demoCheckoutTaxBreakdown(total)
    expect(breakdown).toEqual({ subtotal, tax })
    expect(breakdown.subtotal + breakdown.tax).toBeCloseTo(total, 2)
  })

  it.each(['monthly', 'yearly'] as const)('allows manual %s renewal only after expiry', cycle => {
    const account = newAccount()
    const choice = { plan: 'plus', cycle } as const
    settle(account, createOrder(account, choice, 'purchase'), 'paid')
    const { end } = account.subscription!
    account.subscription!.autoRenew = false
    expect(canManuallyRenew(account)).toBe(false)
    const early = createOrder(account, choice, 'renewal')
    submitDemoPayment(account, early, 'paid')
    expect(early.status).toBe('pending')
    nextRenewal(account, 'paid')
    expect(recoveryFor(account)?.stage).toBe('open')
    expect(canManuallyRenew(account)).toBe(true)

    const renewal = createOrder(account, choice, 'renewal')
    expect(renewal).toMatchObject({ effective: end, end: periodEnd(end, cycle), amount: planPrice(choice) })
    submitDemoPayment(account, renewal, 'paid')
    expect(canManuallyRenew(account)).toBe(false)
    refreshDemoPayment(account, renewal)
    expect(account.subscription).toMatchObject({ start: end, end: renewal.end, autoRenew: false })
    expect(recoveryFor(account)).toBeNull()
  })

  it('escalates recovery reminders at seven and one days, but protects unresolved payments', () => {
    const account = newAccount()
    const choice = { plan: 'plus', cycle: 'monthly' } as const
    settle(account, createOrder(account, choice, 'purchase'), 'paid')
    account.subscription!.autoRenew = false
    nextRenewal(account, 'paid')
    const deadline = addDays(account.today, 30)
    for (const [offset, stage] of [[-8, 'open'], [-7, 'soon'], [-1, 'lastDay'], [0, 'ended']] as const) {
      account.today = addDays(deadline, offset)
      expect(recoveryFor(account)).toMatchObject({ deadline, stage })
    }
    settle(account, createOrder(account, choice, 'renewal'), 'activationIssue')
    expect(recoveryFor(account)?.stage).toBe('protected')
    expect(switchToFree(account)).toBe(false)
  })

  it('requires a deliberate switch to free within its storage limit without granting fresh tokens', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    account.subscription!.autoRenew = false
    account.totalTokens = 85_000
    account.storage = 2
    nextRenewal(account, 'paid')
    expect(account.totalTokens).toBe(0)
    expect(switchToFree(account)).toBe(false)
    account.storage = 1
    account.totalTokens = 5_000
    expect(switchToFree(account)).toBe(true)
    expect(account).toMatchObject({ subscription: null, totalTokens: 5_000, storage: 1 })
  })

  it('matches a failed renewal only to its overdue subscription and scheduled term', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase'), 'paid')
    const subscription = account.subscription!
    subscription.scheduled = { plan: 'plus', cycle: 'yearly' }
    nextRenewal(account, 'failed')

    const failed = account.orders[0]
    expect(isFailedRenewalForSubscription(subscription, failed)).toBe(true)
    expect(isFailedRenewalForSubscription(subscription, { ...failed, action: 'purchase' })).toBe(false)
    expect(isFailedRenewalForSubscription(subscription, { ...failed, effective: subscription.start })).toBe(false)
    expect(isFailedRenewalForSubscription(subscription, { ...failed, plan: 'pro' })).toBe(false)
    expect(isFailedRenewalForSubscription(subscription, { ...failed, status: 'processing' })).toBe(false)
    expect(isFailedRenewalForSubscription({ ...subscription, status: 'active' }, failed)).toBe(false)
  })

  it('uses the updated method for future renewals without modifying or charging an existing order', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    order.paymentMethod = 'card'
    settle(account, order, 'paid')

    expect(changeRenewalPaymentMethod(account.subscription!, 'applePay')).toBe(false)
    expect(changeRenewalPaymentMethod(account.subscription!, 'applePay', 'failed')).toBe(false)
    expect(renewalPaymentMethodFor(account.subscription)).toBe('card')
    expect(changeRenewalPaymentMethod(account.subscription!, 'applePay', 'verified')).toBe(true)
    expect(account.orders).toHaveLength(1)
    expect(order.paymentMethod).toBe('card')
    expect(renewalPaymentMethodFor(account.subscription)).toBe('applePay')

    nextRenewal(account, 'paid')
    expect(account.orders[0]).toMatchObject({ action: 'renewal', status: 'paid', paymentMethod: 'applePay' })
    expect(order.paymentMethod).toBe('card')
  })

  it('preserves manual renewal and ignores invalid replacement methods', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    order.paymentMethod = 'alipay'
    settle(account, order, 'paid')

    expect(renewalPaymentMethodFor(account.subscription)).toBeNull()
    expect(changeRenewalPaymentMethod(account.subscription!, 'card', 'verified')).toBe(true)
    expect(changeRenewalPaymentMethod(account.subscription!, 'wechatPay')).toBe(false)
    expect(account.subscription).toMatchObject({ autoRenew: false, renewalPaymentMethod: 'card' })

    nextRenewal(account, 'paid')
    expect(account.orders).toHaveLength(1)
  })

  it('can switch back to a previously authorized method without verifying again', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    order.paymentMethod = 'card'
    settle(account, order, 'paid')

    expect(changeRenewalPaymentMethod(account.subscription!, 'googlePay', 'verified')).toBe(true)
    expect(changeRenewalPaymentMethod(account.subscription!, 'card')).toBe(true)
    expect(renewalPaymentMethodFor(account.subscription)).toBe('card')
  })

  it.each([
    ['2027-10-11', true, null],
    ['2027-10-12', true, { days: 30, automatic: true, urgent: false }],
    ['2027-10-12', false, { days: 30, automatic: false, urgent: false }],
    ['2027-11-03', false, { days: 8, automatic: false, urgent: false }],
    ['2027-11-04', false, { days: 7, automatic: false, urgent: true }],
    ['2027-11-10', true, { days: 1, automatic: true, urgent: false }],
    ['2027-11-11', false, null],
  ])('shows the yearly renewal reminder on %s with auto-renewal set to %s', (today, autoRenew, expected) => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    settle(account, order, 'paid')
    account.today = today
    account.subscription!.autoRenew = autoRenew
    expect(renewalReminderFor(account)).toEqual(expected)
  })

  it('hides the yearly reminder when subscription status needs attention', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    settle(account, order, 'paid')
    account.today = '2027-11-04'
    account.subscription!.status = 'pastDue'
    expect(renewalReminderFor(account)).toBeNull()
    account.subscription!.status = 'active'
    account.subscription!.renewalBlocked = 'storage'
    expect(renewalReminderFor(account)).toBeNull()
  })

  it('shows the monthly reminder only in the final seven days with automatic renewal off', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    account.today = '2026-12-04'
    expect(renewalReminderFor(account)).toBeNull()
    account.subscription!.autoRenew = false
    expect(renewalReminderFor(account)).toEqual({ days: 7, automatic: false, urgent: true })
    account.today = '2026-12-03'
    expect(renewalReminderFor(account)).toBeNull()
  })

  it('retains a scheduled plan without charging when automatic renewal is off', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    const subscription = account.subscription!
    subscription.scheduled = { plan: 'plus', cycle: 'yearly' }
    subscription.autoRenew = false

    nextRenewal(account, 'paid')

    expect(subscription.status).toBe('expired')
    expect(subscription.scheduled).toEqual({ plan: 'plus', cycle: 'yearly' })
    expect(account.orders).toHaveLength(1)
  })

  it('pauses renewal without charging a fallback plan when a scheduled downgrade no longer fits', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    const subscription = account.subscription!
    subscription.scheduled = { plan: 'plus', cycle: 'monthly' }
    account.storage = 105

    nextRenewal(account, 'paid')
    nextRenewal(account, 'paid')

    expect(subscription).toMatchObject({ plan: 'pro', status: 'expired', renewalBlocked: 'storage', scheduled: { plan: 'plus', cycle: 'monthly' } })
    expect(account.orders).toHaveLength(1)
    expect(account.storage).toBe(105)
  })

  it('charges the scheduled renewal price when the plan still fits', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    account.subscription!.scheduled = { plan: 'plus', cycle: 'yearly' }
    account.storage = planFor('plus').storage

    nextRenewal(account, 'paid')

    expect(account.orders[0]).toMatchObject({ action: 'renewal', status: 'paid', plan: 'plus', amount: planPrice({ plan: 'plus', cycle: 'yearly' }) })
    expect(account.subscription).toMatchObject({ plan: 'plus', cycle: 'yearly', status: 'active' })
  })

  it.each(['card', 'applePay', 'googlePay'] as const)('confirms a successful %s demo payment only after refreshing its status', method => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'yearly' }, 'purchase')
    order.paymentMethod = method
    submitDemoPayment(account, order, 'paid')
    expect(order.status).toBe('processing')
    expect(order.paidAt).toBeUndefined()
    expect(account.subscription).toBeNull()

    const restored = JSON.parse(JSON.stringify(account)) as typeof account
    const restoredOrder = restored.orders[0]!
    refreshDemoPayment(restored, restoredOrder)
    expect(restoredOrder.status).toBe('paid')
    expect(restoredOrder.paidAt).toBeDefined()
    expect(restoredOrder.demoConfirmOnRefresh).toBeUndefined()
    expect(restored.subscription).toMatchObject({ plan: 'pro', status: 'active', paymentMethod: method })
  })

  it('preserves a separate activation step for explicitly processing payments', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    submitDemoPayment(account, order, 'processing')
    refreshDemoPayment(account, order)
    expect(order.status).toBe('activating')
    expect(account.subscription).toBeNull()

    refreshDemoPayment(account, order)
    expect(order.status).toBe('paid')
  })

  it('preserves this month’s AI usage when a free user starts a paid plan', () => {
    const account = newAccount()
    account.totalTokens = planFor('free').tokens
    account.input = account.totalTokens
    account.storage = 0.5

    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    expect(account).toMatchObject({ totalTokens: 100_000, input: 100_000, storage: 0.5, subscription: { plan: 'plus' } })
  })

  it.each([
    ['pending', 'billAmountDue', 'continue', 'warning'],
    ['processing', 'billPaymentUnconfirmed', 'billViewProgress', 'info'],
    ['activating', 'billAmountPaid', 'billViewProgress', 'info'],
    ['activationIssue', 'billAmountPaid', 'billViewProgress', 'warning'],
    ['paid', 'billAmountPaid', 'billViewDetails', 'success'],
    ['failed', 'billNotCharged', 'retry', 'danger'],
    ['cancelled', 'billNotCharged', 'billViewDetails', 'neutral'],
    ['superseded', 'billNotCharged', 'billViewDetails', 'neutral'],
    ['orderExpired', 'billNotCharged', 'billViewDetails', 'neutral'],
    ['replaced', 'billNotCharged', 'billViewDetails', 'neutral'],
  ] as const)('shows the appropriate amount, action and tone for %s', (status, amount, action, tone) => {
    expect(billingRecordFor(status)).toEqual({ amount, action, tone })
  })

  it.each(['alipay', 'wechatPay', 'unionPay'] as const)('keeps %s payments one-time', method => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    expect(willAutoRenew(order, account.subscription)).toBe(true)
    order.paymentMethod = method
    expect(willAutoRenew(order, account.subscription)).toBe(false)
    settle(account, order, 'paid')
    expect(account.subscription).toMatchObject({ autoRenew: false, paymentMethod: method })
    nextRenewal(account, 'paid')
    expect(account.subscription?.status).toBe('expired')
    expect(account.orders).toHaveLength(1)
  })

  it('uses trial pricing for public plans without changing allowances or Max pricing', () => {
    expect(plans.map(({ id, storage, tokens, monthly }) => [id, storage, tokens, monthly])).toEqual([
      ['free', 1, 100_000, 0], ['plus', 50, 2_000_000, 5.81], ['pro', 200, 10_000_000, 24.99], ['max', 500, 30_000_000, 44.57],
    ])
    expect(plans.map(({ id }) => planPrice({ plan: id, cycle: 'yearly' }))).toEqual([0, 63.91, 274.89, 445.70])
    expect(plans.map(({ id }) => yearlySavings(id))).toEqual([0, 5.81, 24.99, 89.14])
  })

  it('hides Max from new purchases without losing its order and renewal data', () => {
    expect(publicPlans.map(plan => plan.id)).toEqual(['free', 'plus', 'pro'])
    const account = newAccount()
    const order = createOrder(account, { plan: 'max', cycle: 'yearly' }, 'purchase')
    settle(account, order, 'paid')
    nextRenewal(account, 'paid')
    expect(account.orders).toMatchObject([{ plan: 'max', action: 'renewal', status: 'paid', amount: 445.70 }, { plan: 'max', action: 'purchase', status: 'paid', amount: 445.70 }])
  })

  it('warns from 90% up to but not including a full quota', () => {
    expect([89, 90, 99, 100, 105].map(usage => nearingQuota(usage, 100))).toEqual([false, true, true, false, false])
  })

  it('prorates a monthly upgrade and retains usage and the billing date', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    account.totalTokens = account.input = 1_900_000
    account.today = '2026-11-26'
    const upgrade = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'upgrade')
    expect(upgrade).toMatchObject({ amount: 9.59, price: 24.99, end: '2026-12-11' })
    settle(account, upgrade, 'paid')
    expect(account.totalTokens).toBe(1_900_000)
    expect(account.subscription).toMatchObject({ plan: 'pro', start: '2026-11-11', end: '2026-12-11' })
  })

  it('keeps the original monthly renewal day after a short month', () => {
    const account = newAccount()
    account.today = '2028-01-31'
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    expect(account.subscription?.end).toBe('2028-02-29')
    nextRenewal(account, 'paid')
    expect(account.subscription?.end).toBe('2028-03-31')
  })

  it.each(['applePay', 'googlePay'] as const)('simulates automatic renewals through %s when enabled', method => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    order.paymentMethod = 'alipay'
    expect(willAutoRenew(order, null)).toBe(false)
    expect(willAutoRenew(order, null, method)).toBe(true)
    order.paymentMethod = method
    settle(account, order, 'paid')
    expect(account.subscription).toMatchObject({ autoRenew: true, paymentMethod: method })
    nextRenewal(account, 'paid')
    expect(account.orders[0]).toMatchObject({ action: 'renewal', status: 'paid', paymentMethod: method })
    expect(willAutoRenew(account.orders[0], { ...account.subscription!, autoRenew: false })).toBe(false)
  })

  it('leaves access unchanged until the order is activated', () => {
    const account = newAccount()
    const other = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    for (const stage of ['failed', 'processing', 'activating'] as const) {
      settle(account, order, stage)
      expect(account.subscription).toBeNull()
    }
    settle(account, order, 'paid')
    expect(account.subscription?.plan).toBe('pro')
    expect(other.subscription).toBeNull()
    account.input = 10
    settle(account, order, 'paid')
    expect(account.input).toBe(10)
  })

  it('records payment when confirmed and preserves it through activation', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    for (const stage of ['failed', 'processing'] as const) {
      settle(account, order, stage)
      expect(order.paidAt).toBeUndefined()
    }
    settle(account, order, 'activating')
    expect(order.paidAt).toBe('2026-11-11T10:00:35.000Z')
    account.today = '2026-11-12'
    settle(account, order, 'activationIssue')
    settle(account, order, 'paid')
    expect(order.status).toBe('paid')
    expect(order.paidAt).toBe('2026-11-11T10:00:35.000Z')
  })

  it('retains the payment time when storage blocks activation', () => {
    const account = newAccount()
    account.storage = 105
    const order = createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'paid')
    expect(order).toMatchObject({ status: 'activationIssue', paidAt: '2026-11-11T10:00:35.000Z' })
    expect(account.subscription).toBeNull()
  })

  it('places payment after checkout creation for multiple orders on the same day', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'monthly' }, 'purchase'), 'paid')
    const upgrade = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'upgrade')
    settle(account, upgrade, 'paid')
    expect(Date.parse(upgrade.paidAt!)).toBeGreaterThan(Date.parse(upgrade.createdAt!))
  })

  it('refreshes AI usage independently of yearly renewal without changing storage or billing', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    settle(account, order, 'paid')
    account.input = 2500
    account.output = 500
    account.totalTokens = 3000
    account.storage = 7
    advanceAccountDate(account, '2026-12-01')
    expect(account).toMatchObject({ input: 0, output: 0, totalTokens: 0, storage: 7, subscription: { end: '2027-11-11' } })
    expect(account.orders).toHaveLength(1)
    account.totalTokens = 500
    nextRenewal(account, 'paid')
    expect(account).toMatchObject({ input: 0, output: 0, totalTokens: 0, storage: 7, subscription: { end: '2028-11-11' } })
  })

  it('keeps Free usage through the last day and refreshes it only when the UTC month advances', () => {
    const account = newAccount()
    advanceAccountDate(account, '2028-02-27')
    account.totalTokens = planFor('free').tokens
    expect(nextTokenResetDate(account.today)).toBe('2028-03-01')
    advanceAccountDate(account, '2028-02-29')
    expect(account.totalTokens).toBe(planFor('free').tokens)
    advanceAccountDate(account, '2028-03-01')
    expect(account.totalTokens).toBe(0)
    account.totalTokens = 55
    advanceAccountDate(account, '2028-03-01')
    expect(account.totalTokens).toBe(55)
  })

  it('preserves storage on failed renewal and retries the same order', () => {
    const account = newAccount()
    const choice = { plan: 'plus', cycle: 'monthly' } as const
    settle(account, createOrder(account, choice, 'purchase'), 'paid')
    account.storage = 28.6
    nextRenewal(account, 'failed')
    expect(account.subscription?.status).toBe('pastDue')
    const renewal = createOrder(account, choice, 'renewal')
    expect(renewal.status).toBe('failed')
    settle(account, renewal, 'paid')
    expect(account.storage).toBe(28.6)
    expect(account.subscription?.status).toBe('active')
    expect(account.orders).toHaveLength(2)
  })

  it('clamps end-of-month billing dates', () => {
    expect(periodEnd('2028-01-31', 'monthly')).toBe('2028-02-29')
  })

  it('prorates a late yearly upgrade and keeps the original renewal date', () => {
    const account = newAccount()
    settle(account, createOrder(account, { plan: 'plus', cycle: 'yearly' }, 'purchase'), 'paid')
    account.today = '2027-10-11'
    const upgrade = createOrder(account, { plan: 'pro', cycle: 'yearly' }, 'upgrade')
    expect(upgrade).toMatchObject({ effective: '2027-10-11', end: '2027-11-11', amount: 17.92, price: 274.89 })
    settle(account, upgrade, 'paid')
    expect(account.subscription).toMatchObject({ plan: 'pro', start: '2026-11-11', end: '2027-11-11' })
  })

  it('does not overwrite a newer paid plan when an older order arrives', () => {
    const account = newAccount()
    const old = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    const current = createOrder(account, { plan: 'max', cycle: 'monthly' }, 'purchase')
    settle(account, current, 'paid')
    settle(account, old, 'paid')
    expect(old.status).toBe('superseded')
    expect(account.subscription?.plan).toBe('max')
  })

  it('blocks new payments during activation recovery and never retries a charge', () => {
    const account = newAccount()
    const order = createOrder(account, { plan: 'pro', cycle: 'monthly' }, 'purchase')
    settle(account, order, 'activationIssue')
    expect(createOrder(account, { plan: 'max', cycle: 'monthly' }, 'purchase')).toBe(order)
    settle(account, order, 'failed')
    expect(order.status).toBe('activationIssue')
    expect(account.subscription).toBeNull()
    settle(account, order, 'paid')
    expect(account.subscription?.plan).toBe('pro')
  })
})
