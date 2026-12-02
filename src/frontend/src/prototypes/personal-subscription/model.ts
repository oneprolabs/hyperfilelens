export const plans = [
  { id: 'free', storage: 1, tokens: 100_000, monthly: 0, hosts: 1, downloadGb: 1 },
  { id: 'plus', storage: 50, tokens: 2_000_000, monthly: 5.81, hosts: 3, downloadGb: 10 },
  { id: 'pro', storage: 200, tokens: 10_000_000, monthly: 24.99, hosts: 5, downloadGb: 50 },
  { id: 'max', storage: 500, tokens: 30_000_000, monthly: 44.57, hosts: 10, downloadGb: 100 },
] as const

export const publicPlans = plans.filter(plan => plan.id !== 'max')

const publicYearlyMonthsSaved = 1
const legacyMaxYearlyMonthsSaved = 2
const monthsPerYear = 12
export const publicGatewayCapacityMb = 100

export type PlanId = typeof plans[number]['id']
export type Cycle = 'monthly' | 'yearly'
export type OrderStatus = 'pending' | 'processing' | 'activating' | 'activationIssue' | 'paid' | 'failed' | 'cancelled' | 'superseded' | 'orderExpired' | 'replaced'
export type Outcome = 'paid' | 'processing' | 'activating' | 'activationIssue' | 'failed'
export const paymentMethods = ['card', 'alipay', 'wechatPay', 'unionPay'] as const
export const walletMethods = ['applePay', 'googlePay'] as const
export type WalletMethod = typeof walletMethods[number]
export type PaymentMethod = typeof paymentMethods[number] | WalletMethod
export type RenewalPaymentMethod = 'card' | WalletMethod
export type UsageStatus = 'complete' | 'syncing' | 'partial' | 'unknown'
export interface Choice { plan: PlanId; cycle: Cycle }
export interface ConfirmedCharge { source: 'demo' | 'stripe'; amount?: number; currency?: 'USD'; reference?: string }
export type StripePreviewCharge = ConfirmedCharge & { invoiceUrl?: string }
type OrderIssue = 'paymentFailedNote' | 'orderCancelledNotice' | 'supersededNote' | 'orderExpiredNote'
export interface Order extends Choice { id: string; date: string; status: OrderStatus; amount: number; action: 'purchase' | 'upgrade' | 'renewal'; effective: string; end: string; price: number; createdAt?: string; expiresAt?: number; paidAt?: string; settledOn?: string; paymentMethod?: PaymentMethod; paymentCardLast4?: string; demoConfirmOnRefresh?: boolean; demoAwaitingReconciliation?: boolean; autoRenewRequested?: boolean; charge?: ConfirmedCharge; previousChoice?: Choice; appliedOn?: string; replacedByOrderId?: string; issue?: { reason: OrderIssue; date: string }; proration?: { previousPrice: number; remainingDays: number; totalDays: number } }
type ScheduleInterruption = { date: string; reason: 'manualRenewal' | 'storage' | 'noPaymentMethod' | 'paymentFailed' | 'unknown'; orderId?: string }
export interface SubscriptionEvent { id: string; action: 'subscriptionPlanChange' | 'subscriptionEnded' | 'subscriptionSwitchToFree'; before: Choice; after?: Choice; requested?: string; expected?: string; applied?: string; end?: string; status: 'scheduled' | 'applied' | 'cancelled' | 'replaced' | 'blocked' | 'awaitingManualRenewal'; changedOn?: string; orderId?: string; interruption?: ScheduleInterruption }
export interface Subscription extends Choice { status: 'active' | 'pastDue' | 'expired'; start: string; end: string; billingDay?: number; autoRenew: boolean; scheduled?: Choice; paymentMethod?: PaymentMethod; renewalPaymentMethod?: RenewalPaymentMethod | null; renewalCardLast4?: string; demoRenewalCardPending?: string; authorizedRenewalMethods?: RenewalPaymentMethod[]; renewalBlocked?: 'storage' }
export interface Account { today: string; tokenReset: string | null; storage: number; input: number; output: number; totalTokens: number | null; usageStatus: UsageStatus; subscription: Subscription | null; orders: Order[]; subscriptionEvents?: SubscriptionEvent[] }

const snapshotChoice = ({ plan, cycle }: Choice): Choice => ({ plan, cycle })

export function setOrderIssue(account: Account, order: Order, status: 'failed' | 'cancelled' | 'superseded' | 'orderExpired') {
  order.status = status
  const reasons = { failed: 'paymentFailedNote', cancelled: 'orderCancelledNotice', superseded: 'supersededNote', orderExpired: 'orderExpiredNote' } as const
  order.issue = { reason: reasons[status], date: account.today }
}

function recordSubscriptionEvent(account: Account, event: Omit<SubscriptionEvent, 'id'>) {
  const history = account.subscriptionEvents ??= []
  history.unshift({ ...event, id: `change-${history.length + 1}` })
}

function updateScheduledChange(account: Account, status: Exclude<SubscriptionEvent['status'], 'scheduled'>, order?: Order, reason?: ScheduleInterruption['reason']) {
  const subscription = account.subscription
  if (!subscription?.scheduled) return
  const target = subscription.scheduled
  const event = account.subscriptionEvents?.find(record => record.action === 'subscriptionPlanChange' &&
    ['scheduled', 'blocked', 'awaitingManualRenewal'].includes(record.status) && record.expected === subscription.end &&
    record.before.plan === subscription.plan && record.before.cycle === subscription.cycle &&
    record.after?.plan === target.plan && record.after.cycle === target.cycle)
  const previousInterruption = event?.interruption ?? (event?.status === 'blocked' && event.changedOn
    ? { date: event.changedOn, reason: 'unknown' as const, orderId: event.orderId }
    : undefined)
  const interruption = reason ? { reason, date: account.today, orderId: order?.id } : previousInterruption
  const outcome = { status, changedOn: account.today, applied: order?.appliedOn, end: status === 'applied' ? order?.end : undefined, orderId: order?.id, interruption }
  if (event) Object.assign(event, outcome)
  else recordSubscriptionEvent(account, { action: 'subscriptionPlanChange', before: snapshotChoice(subscription), after: snapshotChoice(target), expected: subscription.end, ...outcome })
}

export function setScheduledChange(account: Account, choice?: Choice) {
  const subscription = account.subscription
  if (subscription?.status !== 'active') return false
  if (choice && subscription.scheduled?.plan === choice.plan && subscription.scheduled.cycle === choice.cycle) return false
  updateScheduledChange(account, choice ? 'replaced' : 'cancelled')
  if (!choice) {
    delete subscription.scheduled
    return true
  }
  subscription.scheduled = snapshotChoice(choice)
  recordSubscriptionEvent(account, { action: 'subscriptionPlanChange', before: snapshotChoice(subscription), after: snapshotChoice(choice), requested: account.today, expected: subscription.end, status: 'scheduled' })
  return true
}

export type RecoveryStage = 'open' | 'soon' | 'lastDay' | 'ended' | 'protected'
export const demoRecoveryDays = 30

export const addDays = (date: string, days: number) => new Date(Date.parse(date) + days * 86_400_000).toISOString().slice(0, 10)

export function recoveryFor(account: Account): { deadline: string; days: number; stage: RecoveryStage } | null {
  const subscription = account.subscription
  if (subscription?.status !== 'expired') return null
  const deadline = addDays(subscription.end, demoRecoveryDays)
  const days = (Date.parse(deadline) - Date.parse(account.today)) / 86_400_000
  const stage = account.orders.some(isAwaitingCompletion) ? 'protected' : days <= 0 ? 'ended' : days <= 1 ? 'lastDay' : days <= 7 ? 'soon' : 'open'
  return { deadline, days, stage }
}

export function switchToFree(account: Account): boolean {
  if (!account.subscription || !recoveryFor(account) || account.storage > planFor('free').storage || account.orders.some(isAwaitingCompletion)) return false
  updateScheduledChange(account, 'cancelled')
  recordSubscriptionEvent(account, { action: 'subscriptionSwitchToFree', before: snapshotChoice(account.subscription), after: { plan: 'free', cycle: 'monthly' }, applied: account.today, status: 'applied' })
  account.subscription = null
  account.tokenReset = periodEnd(account.today, 'monthly', 1)
  for (const order of account.orders) if (order.status === 'pending' || order.status === 'failed') setOrderIssue(account, order, 'superseded')
  return true
}

const billingRecordDisplay = {
  pending: { amount: 'billAmountDue', action: 'continue', tone: 'warning' },
  processing: { amount: 'billPaymentUnconfirmed', action: 'billViewProgress', tone: 'info' },
  activating: { amount: 'billAmountPaid', action: 'billViewProgress', tone: 'info' },
  activationIssue: { amount: 'billAmountPaid', action: 'billViewProgress', tone: 'warning' },
  paid: { amount: 'billAmountPaid', action: 'billViewDetails', tone: 'success' },
  failed: { amount: 'billNotCharged', action: 'retry', tone: 'danger' },
  cancelled: { amount: 'billNotCharged', action: 'billViewDetails', tone: 'neutral' },
  superseded: { amount: 'billNotCharged', action: 'billViewDetails', tone: 'neutral' },
  orderExpired: { amount: 'billNotCharged', action: 'billViewDetails', tone: 'neutral' },
  replaced: { amount: 'billNotCharged', action: 'billViewDetails', tone: 'neutral' },
} as const satisfies Record<OrderStatus, { amount: string; action: string; tone: 'warning' | 'info' | 'success' | 'danger' | 'neutral' }>

export const billingRecordFor = (status: OrderStatus) => billingRecordDisplay[status]
export function isFailedRenewalForSubscription(subscription: Subscription | null, order?: Order): boolean {
  if (subscription?.status !== 'pastDue' || order?.status !== 'failed' || order.action !== 'renewal') return false
  const target = subscription.scheduled ?? subscription
  return order.effective === subscription.end && order.plan === target.plan && order.cycle === target.cycle
}

export const planFor = (id: PlanId) => plans.find(plan => plan.id === id) ?? plans[0]
const monthlyCents = (plan: PlanId) => Math.round(planFor(plan).monthly * 100)
const yearlyMonthsSaved = (plan: PlanId) => plan === 'max' ? legacyMaxYearlyMonthsSaved : publicYearlyMonthsSaved
export const planPrice = ({ plan, cycle }: Choice) => monthlyCents(plan) * (cycle === 'yearly' ? monthsPerYear - yearlyMonthsSaved(plan) : 1) / 100
export const yearlySavings = (plan: PlanId) => monthlyCents(plan) * yearlyMonthsSaved(plan) / 100
const demoCheckoutTaxPercent = 10

export function demoCheckoutTaxBreakdown(total: number) {
  const totalCents = Math.round(total * 100)
  const taxCents = Math.round(totalCents * demoCheckoutTaxPercent / (100 + demoCheckoutTaxPercent))
  return { subtotal: (totalCents - taxCents) / 100, tax: taxCents / 100 }
}

export const nearingQuota = (used: number, limit: number) => used >= limit * 0.9 && used < limit
export const isRenewalPaymentMethod = (method?: PaymentMethod): method is RenewalPaymentMethod => method === 'card' || method === 'applePay' || method === 'googlePay'
export const supportsAutoRenewal = (method?: PaymentMethod) => !method || isRenewalPaymentMethod(method)
export function renewalPaymentMethodFor(subscription?: Subscription | null): RenewalPaymentMethod | null {
  if (!subscription) return null
  if (subscription.renewalPaymentMethod !== undefined) return subscription.renewalPaymentMethod
  return isRenewalPaymentMethod(subscription.paymentMethod) ? subscription.paymentMethod : null
}

export function isRenewalMethodAuthorized(subscription: Subscription, method: RenewalPaymentMethod): boolean {
  return renewalPaymentMethodFor(subscription) === method || (subscription.authorizedRenewalMethods?.includes(method) ?? false)
}

export function changeRenewalPaymentMethod(subscription: Subscription, method?: PaymentMethod, verification?: 'verified' | 'failed'): boolean {
  if (subscription.status !== 'active' || !isRenewalPaymentMethod(method)) return false
  if (verification === 'failed' || (!isRenewalMethodAuthorized(subscription, method) && verification !== 'verified')) return false
  const previous = renewalPaymentMethodFor(subscription)
  subscription.authorizedRenewalMethods = [...new Set([...(subscription.authorizedRenewalMethods ?? []), ...(previous ? [previous] : []), method])]
  subscription.renewalPaymentMethod = method
  if (method !== 'card') delete subscription.renewalCardLast4
  return true
}

export type RenewalCardSetupResult = 'verified' | 'failed' | 'pending'

export function submitDemoRenewalCard(subscription: Subscription, last4: string, result: RenewalCardSetupResult) {
  if (subscription.status !== 'active' || subscription.demoRenewalCardPending || result === 'failed') return
  subscription.demoRenewalCardPending = last4
  if (result === 'verified') confirmDemoRenewalCard(subscription)
}

export function confirmDemoRenewalCard(subscription: Subscription) {
  const last4 = subscription.demoRenewalCardPending
  if (!last4 || !changeRenewalPaymentMethod(subscription, 'card', 'verified')) return false
  subscription.renewalCardLast4 = last4
  delete subscription.demoRenewalCardPending
  return true
}

export function willAutoRenew(order: Order, previous: Subscription | null, method = order.paymentMethod) {
  if (!supportsAutoRenewal(method)) return false
  if (typeof order.autoRenewRequested === 'boolean') return order.autoRenewRequested
  return order.action === 'purchase' || (previous?.autoRenew ?? true)
}
export function checkoutAutoRenewal(order: Order, previous: Subscription | null, method: PaymentMethod) {
  return supportsAutoRenewal(method) && (order.action === 'purchase' || (previous?.autoRenew ?? true))
}
const dayOfMonth = (date: string) => Number(date.slice(8, 10))
export const periodEnd = (date: string, cycle: Cycle, day = dayOfMonth(date)) => {
  const value = new Date(`${date}T00:00:00Z`)
  value.setUTCDate(1)
  value.setUTCMonth(value.getUTCMonth() + (cycle === 'monthly' ? 1 : 12))
  const last = new Date(Date.UTC(value.getUTCFullYear(), value.getUTCMonth() + 1, 0)).getUTCDate()
  value.setUTCDate(Math.min(day, last))
  return value.toISOString().slice(0, 10)
}

export function newAccount(): Account {
  const today = '2026-11-11'
  return { today, tokenReset: periodEnd(today, 'monthly', 1), storage: 0, input: 0, output: 0, totalTokens: 0, usageStatus: 'complete', subscription: null, orders: [] }
}

export const renewalReminderDays = 30
export const urgentRenewalReminderDays = 7
const dayMilliseconds = 86_400_000

export function renewalReminderFor(account: Account) {
  const { subscription, today } = account
  if (subscription?.status !== 'active' || subscription.renewalBlocked) return null
  if (subscription.cycle === 'monthly' && subscription.autoRenew) return null
  const days = (Date.parse(subscription.end) - Date.parse(today)) / dayMilliseconds
  const threshold = subscription.cycle === 'yearly' ? renewalReminderDays : urgentRenewalReminderDays
  if (!Number.isInteger(days) || days <= 0 || days > threshold) return null
  return { days, automatic: subscription.autoRenew, urgent: !subscription.autoRenew && days <= urgentRenewalReminderDays }
}

export const isAwaitingCompletion = (order: Order) => ['processing', 'activating', 'activationIssue'].includes(order.status)

export function canManuallyRenew(account: Account) {
  const { subscription, today, orders } = account
  return subscription?.status === 'expired' && today >= subscription.end && account.storage <= planFor((subscription.scheduled ?? subscription).plan).storage && !orders.some(isAwaitingCompletion)
}

function resetTokens(account: Account, start: string) {
  account.tokenReset = periodEnd(start, 'monthly', account.subscription?.billingDay ?? (account.subscription ? dayOfMonth(account.subscription.start) : 1))
  account.input = 0
  account.output = 0
  account.totalTokens = 0
  account.usageStatus = 'complete'
}

export function quoteCheckout(account: Account, choice: Choice, action: Order['action']): Order {
  const subscription = account.subscription
  const price = planPrice(choice)
  const upgrade = action === 'upgrade' && subscription
  const effective = action === 'renewal' && subscription && subscription.end > account.today ? subscription.end : account.today
  const billingDay = action === 'renewal' && subscription && effective === subscription.end ? subscription.billingDay ?? dayOfMonth(subscription.start) : dayOfMonth(effective)
  const end = upgrade ? subscription.end : periodEnd(effective, choice.cycle, billingDay)
  const duration = Math.max(1, Date.parse(end) - Date.parse(upgrade ? subscription.start : effective))
  const remaining = Math.max(0, Math.min(1, (Date.parse(end) - Date.parse(effective)) / duration))
  const amount = upgrade ? Math.round(Math.max(0, price - planPrice(subscription)) * remaining * 100) / 100 : price
  const order: Order = { plan: choice.plan, cycle: choice.cycle, id: '', date: account.today, action, status: 'pending', amount, effective, end, price }
  if (upgrade) order.proration = { previousPrice: planPrice(subscription), remainingDays: Math.round(remaining * duration / dayMilliseconds), totalDays: Math.round(duration / dayMilliseconds) }
  return order
}

function sameCheckout(order: Order, quote: Order) {
  return order.plan === quote.plan && order.cycle === quote.cycle && order.action === quote.action && (order.action !== 'upgrade' || order.date === quote.date)
}

export function createOrder(account: Account, choice: Choice, action: Order['action']): Order {
  const inFlight = account.orders.find(isAwaitingCompletion)
  if (inFlight) return inFlight
  const quote = quoteCheckout(account, choice, action)
  const existing = account.orders.find(order => ['pending', 'failed'].includes(order.status) && sameCheckout(order, quote))
  if (existing) return existing
  return insertCheckoutOrder(account, quote, `${account.today}T10:${String(Math.min(59, account.orders.length)).padStart(2, '0')}:00Z`)
}

function insertCheckoutOrder(account: Account, quote: Order, createdAt: string): Order {
  const order = { ...quote, id: `HFL-${String(account.orders.length + 1).padStart(4, '0')}`, createdAt }
  account.orders.unshift(order)
  return order
}

export const checkoutLifetimeMinutes = 30
export function expireCheckoutOrders(account: Account, now: number) {
  for (const order of account.orders) {
    if (order.expiresAt !== undefined && order.expiresAt <= now && ['pending', 'failed'].includes(order.status)) setOrderIssue(account, order, 'orderExpired')
  }
}

function unpaidCheckoutOrders(account: Account, now: number) {
  return account.orders.filter(order =>
    (order.status === 'pending' || (order.status === 'failed' && order.expiresAt !== undefined)) &&
    (order.expiresAt === undefined || order.expiresAt > now))
}

export function existingCheckoutOrder(account: Account, quote: Order, now: number) {
  const unpaid = unpaidCheckoutOrders(account, now)
  const matching = unpaid.find(order => sameCheckout(order, quote))
  const order = matching ?? unpaid[0]
  return order && { order, matches: !!matching }
}

export function submitCheckoutOrder(account: Account, quote: Order, now: number, confirmedReplacement?: string): { kind: 'progress' | 'pay' | 'replace' | 'expired'; order: Order } {
  expireCheckoutOrders(account, now)
  const inFlight = account.orders.find(isAwaitingCompletion)
  if (inFlight) return { kind: 'progress', order: inFlight }
  const pending = unpaidCheckoutOrders(account, now)
  const matching = pending.find(order => sameCheckout(order, quote))
  const previous = matching ?? pending[0]
  if (previous && !matching && previous.id !== confirmedReplacement) return { kind: 'replace', order: previous }
  const confirmedOrder = confirmedReplacement && account.orders.find(order => order.id === confirmedReplacement)
  if (!previous && confirmedOrder && confirmedOrder.status === 'orderExpired') return { kind: 'expired', order: confirmedOrder }
  const order = matching ?? insertCheckoutOrder(account, quote, new Date(now).toISOString())
  for (const other of pending) {
    if (other === order) continue
    if (other.id === confirmedReplacement && !matching) {
      other.status = 'replaced'
      other.replacedByOrderId = order.id
      delete other.issue
    } else setOrderIssue(account, other, 'superseded')
  }
  order.expiresAt ??= now + checkoutLifetimeMinutes * 60_000
  return { kind: 'pay', order }
}

export function changePurchaseCycle(account: Account, order: Order, cycle: Cycle): Order | undefined {
  if (order.action !== 'purchase' || order.cycle === cycle || !account.orders.includes(order) ||
      !['pending', 'failed'].includes(order.status) || account.orders.some(isAwaitingCompletion)) return
  const replacement = createOrder(account, { plan: order.plan, cycle }, 'purchase')
  replacement.autoRenewRequested = order.autoRenewRequested
  if (order.status === 'pending') setOrderIssue(account, order, 'superseded')
  return replacement
}

export function settle(account: Account, order: Order, outcome: Outcome, charge?: ConfirmedCharge): void {
  if (order.action === 'renewal' && account.subscription?.status === 'active' && account.today < account.subscription.end) return
  const position = account.orders.indexOf(order)
  if (position < 0 || ['cancelled', 'paid', 'superseded', 'orderExpired', 'replaced'].includes(order.status)) return
  if (account.orders.slice(0, position).some(entry => entry.status === 'paid')) {
    setOrderIssue(account, order, 'superseded')
    return
  }
  if (account.orders.some(entry => entry.id !== order.id && isAwaitingCompletion(entry))) return
  if (['activating', 'activationIssue'].includes(order.status) && !['paid', 'activationIssue'].includes(outcome)) return
  if (order.action === 'upgrade' && ['pending', 'failed'].includes(order.status) && order.date !== account.today) {
    setOrderIssue(account, order, 'superseded')
    return
  }
  if (outcome === 'failed') {
    setOrderIssue(account, order, 'failed')
    return
  }
  delete order.issue
  if (['paid', 'activating', 'activationIssue'].includes(outcome) && !order.paidAt && !order.settledOn) {
    const createdAt = Date.parse(order.createdAt ?? `${order.date}T10:00:00Z`)
    const simulatedTime = Date.parse(`${account.today}T10:00:35Z`)
    order.paidAt = new Date(charge?.source === 'stripe' ? Date.now() : Math.max(createdAt + 35_000, simulatedTime)).toISOString()
    order.charge = charge ?? { source: 'demo', amount: order.amount, currency: 'USD' }
  }
  order.status = outcome === 'paid' && account.storage > planFor(order.plan).storage ? 'activationIssue' : outcome
  if (order.status !== 'paid') return
  const previous = account.subscription
  order.previousChoice = previous ? snapshotChoice(previous) : { plan: 'free', cycle: 'monthly' }
  order.appliedOn = account.today > order.effective ? account.today : order.effective
  const target = previous?.scheduled
  if (target) {
    const matches = order.action === 'renewal' && order.plan === target.plan && order.cycle === target.cycle
    updateScheduledChange(account, matches ? 'applied' : 'replaced', matches ? order : undefined)
  }
  const extendsCurrent = order.action === 'renewal' && previous?.status === 'active' && order.effective > account.today && order.effective === previous.end && order.plan === previous.plan && order.cycle === previous.cycle
  const start = previous && (order.action === 'upgrade' || extendsCurrent) ? previous.start : order.effective
  const billingDay = previous && (order.action === 'upgrade' || (order.action === 'renewal' && order.effective === previous.end)) ? previous.billingDay ?? dayOfMonth(previous.start) : dayOfMonth(start)
  const paymentMethod = order.paymentMethod ?? 'card'
  if (order.charge?.source !== 'stripe') {
    order.paymentMethod = paymentMethod
    if (paymentMethod === 'card') order.paymentCardLast4 ??= '4242'
  }
  const autoRenew = willAutoRenew(order, previous, paymentMethod)
  const previousRenewalMethod = renewalPaymentMethodFor(previous)
  const keepRenewalMethod = order.action === 'upgrade' && !!previousRenewalMethod
  const useOrderMethod = !keepRenewalMethod && autoRenew && isRenewalPaymentMethod(paymentMethod)
  const renewalPaymentMethod = useOrderMethod ? paymentMethod : previousRenewalMethod
  const renewalCardLast4 = renewalPaymentMethod === 'card' ? (useOrderMethod ? order.paymentCardLast4 : previous?.renewalCardLast4) : undefined
  const authorizedRenewalMethods = [...new Set([...(previous?.authorizedRenewalMethods ?? []), ...(previousRenewalMethod ? [previousRenewalMethod] : []), ...(renewalPaymentMethod ? [renewalPaymentMethod] : [])])]
  account.subscription = {
    plan: order.plan, cycle: order.cycle, status: 'active', start, end: order.end, billingDay,
    autoRenew, paymentMethod, renewalPaymentMethod, renewalCardLast4, demoRenewalCardPending: previous?.demoRenewalCardPending, authorizedRenewalMethods,
  }
  if (!extendsCurrent && order.action !== 'upgrade' && start <= account.today) resetTokens(account, start)
  for (const other of account.orders) {
    if (other.id !== order.id && ['pending', 'failed'].includes(other.status)) setOrderIssue(account, other, 'superseded')
  }
}

export function submitDemoPayment(account: Account, order: Order, outcome: Outcome | 'awaitingReconciliation') {
  if (order.status !== 'pending' && order.status !== 'failed') return
  settle(account, order, outcome === 'paid' || outcome === 'awaitingReconciliation' ? 'processing' : outcome)
  if (outcome === 'awaitingReconciliation' && isAwaitingCompletion(order)) order.demoAwaitingReconciliation = true
  if (outcome === 'paid' && isAwaitingCompletion(order)) order.demoConfirmOnRefresh = true
}

export function refreshDemoPayment(account: Account, order: Order) {
  if (order.status === 'processing' && order.demoAwaitingReconciliation) return
  if (order.status === 'processing') {
    settle(account, order, order.demoConfirmOnRefresh ? 'paid' : 'activating')
    if (!isAwaitingCompletion(order) || order.paidAt || order.settledOn) delete order.demoConfirmOnRefresh
  } else if (order.status === 'activating' || order.status === 'activationIssue') {
    settle(account, order, 'paid')
  }
}

export function reconcileDemoPayment(account: Account, order: Order) {
  if (order.status !== 'processing' || !order.demoAwaitingReconciliation) return
  settle(account, order, 'paid')
  if (order.paidAt || order.settledOn || !isAwaitingCompletion(order)) delete order.demoAwaitingReconciliation
}

export function nextRenewal(account: Account, result: 'paid' | 'failed') {
  const subscription = account.subscription
  if (!subscription || subscription.status !== 'active' || account.orders.some(isAwaitingCompletion)) return
  account.today = subscription.end
  if (!subscription.autoRenew) {
    updateScheduledChange(account, 'awaitingManualRenewal', undefined, 'manualRenewal')
    recordSubscriptionEvent(account, { action: 'subscriptionEnded', before: snapshotChoice(subscription), applied: account.today, status: 'applied' })
    subscription.status = 'expired'
    return
  }
  const choice = subscription.scheduled ?? subscription
  if (account.storage > planFor(choice.plan).storage) {
    updateScheduledChange(account, 'blocked', undefined, 'storage')
    recordSubscriptionEvent(account, { action: 'subscriptionEnded', before: snapshotChoice(subscription), applied: account.today, status: 'applied' })
    subscription.status = 'expired'
    subscription.renewalBlocked = 'storage'
    return
  }
  const method = renewalPaymentMethodFor(subscription)
  if (!method) {
    updateScheduledChange(account, 'blocked', undefined, 'noPaymentMethod')
    subscription.status = 'pastDue'
    return
  }
  const order = createOrder(account, choice, 'renewal')
  order.paymentMethod = method
  if (method === 'card') order.paymentCardLast4 = subscription.renewalCardLast4 ?? '4242'
  settle(account, order, result)
  if (result === 'failed') {
    updateScheduledChange(account, 'blocked', order, 'paymentFailed')
    subscription.status = 'pastDue'
  }
}

export function nextTokenResetDate(account: Account) {
  const { subscription, tokenReset } = account
  if (!subscription) return periodEnd(account.today, 'monthly', 1)
  return subscription?.status === 'active' && tokenReset && tokenReset < subscription.end ? tokenReset : null
}

export function nextTokenPeriod(account: Account) {
  const resetDate = nextTokenResetDate(account)
  if (!resetDate || account.orders.some(isAwaitingCompletion)) return
  account.today = resetDate
  resetTokens(account, account.today)
}
