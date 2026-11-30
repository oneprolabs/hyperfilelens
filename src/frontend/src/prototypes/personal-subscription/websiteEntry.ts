import { publicPlans, type Cycle, type PlanId } from './model'

export type WebsiteSession = 'guest' | 'free' | 'paid'
export type WebsiteSelection = { session: WebsiteSession; plan: PlanId; cycle: Cycle }

export function websiteSelectionFrom(params: URLSearchParams): WebsiteSelection | null {
  if (params.get('view') !== 'website-entry') return null
  const session = params.get('session')
  const requestedPlan = params.get('plan')
  const plan = publicPlans.find(item => item.id === requestedPlan)?.id
  const cycle = params.get('cycle')
  if (!plan || (session !== 'guest' && session !== 'free' && session !== 'paid') || (cycle !== 'monthly' && cycle !== 'yearly')) return null
  return { session, plan, cycle }
}
