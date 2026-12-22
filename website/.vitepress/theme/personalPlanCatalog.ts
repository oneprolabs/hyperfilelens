import { products } from '../../../tools/billing/personal-catalog.json'

export const publicPlans = [
  { id: 'free', storage: 1, tokens: 100_000, monthly: 0 },
  { id: 'plus', storage: 50, tokens: 2_000_000, monthly: products.plus_monthly.amount / 100 },
  { id: 'pro', storage: 200, tokens: 10_000_000, monthly: products.pro_monthly.amount / 100 },
] as const

export const publicGatewayCapacityMiB = 100
type PlanId = typeof publicPlans[number]['id']
type Choice = { plan: PlanId; cycle: 'monthly' | 'yearly' }
const priceCents = ({ plan, cycle }: Choice) => plan === 'free' ? 0 : products[`${plan}_${cycle}`].amount
export const planPrice = (choice: Choice) => priceCents(choice) / 100
export const yearlySavings = (plan: PlanId) =>
  (priceCents({ plan, cycle: 'monthly' }) * 12 - priceCents({ plan, cycle: 'yearly' })) / 100
