export const publicPlans = [
  { id: 'free', storage: 1, tokens: 100_000, monthly: 0 },
  { id: 'plus', storage: 50, tokens: 2_000_000, monthly: 5.81 },
  { id: 'pro', storage: 200, tokens: 10_000_000, monthly: 24.99 },
] as const

export const publicGatewayCapacityMiB = 100
type PlanId = typeof publicPlans[number]['id']
type Choice = { plan: PlanId; cycle: 'monthly' | 'yearly' }
const monthlyCents = (plan: PlanId) => Math.round((publicPlans.find(item => item.id === plan)?.monthly ?? 0) * 100)
export const planPrice = ({ plan, cycle }: Choice) => monthlyCents(plan) * (cycle === 'yearly' ? 11 : 1) / 100
export const yearlySavings = (plan: PlanId) => monthlyCents(plan) / 100
