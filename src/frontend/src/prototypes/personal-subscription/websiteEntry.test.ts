import { describe, expect, it } from 'vitest'
import { websiteLandingView, websiteSelectionFrom, type WebsiteSelection } from './websiteEntry'
import type { Choice } from './model'

describe('websiteSelectionFrom', () => {
  it.each([
    ['guest', 'free', 'yearly'],
    ['free', 'pro', 'yearly'],
    ['paid', 'plus', 'monthly'],
  ])('keeps the %s scenario, %s plan, and %s cycle', (session, plan, cycle) => {
    const params = new URLSearchParams({ view: 'website-entry', session, plan, cycle })
    expect(websiteSelectionFrom(params)).toEqual({ session, plan, cycle })
  })

  it.each([
    ['view', 'plans'],
    ['session', 'organizationMember'],
    ['plan', 'unknown'],
    ['plan', 'max'],
    ['cycle', 'weekly'],
  ])('rejects invalid or missing %s values', (key, value) => {
    const params = new URLSearchParams('view=website-entry&session=guest&plan=pro&cycle=yearly')
    params.set(key, value)
    expect(websiteSelectionFrom(params)).toBeNull()
    params.delete(key)
    expect(websiteSelectionFrom(params)).toBeNull()
  })
})

describe('websiteLandingView', () => {
  const plusMonthly = { plan: 'plus', cycle: 'monthly' } as const
  const cases: [WebsiteSelection, Choice | null, string][] = [
    [{ session: 'guest', plan: 'free', cycle: 'yearly' }, null, 'home'],
    [{ session: 'guest', plan: 'plus', cycle: 'yearly' }, null, 'plans'],
    [{ session: 'guest', plan: 'pro', cycle: 'monthly' }, null, 'plans'],
    [{ session: 'free', plan: 'free', cycle: 'monthly' }, null, 'home'],
    [{ session: 'free', plan: 'pro', cycle: 'yearly' }, null, 'plans'],
    [{ session: 'paid', plan: 'plus', cycle: 'monthly' }, plusMonthly, 'home'],
    [{ session: 'paid', plan: 'plus', cycle: 'yearly' }, plusMonthly, 'plans'],
    [{ session: 'paid', plan: 'pro', cycle: 'monthly' }, plusMonthly, 'plans'],
    [{ session: 'paid', plan: 'free', cycle: 'monthly' }, plusMonthly, 'plans'],
  ]
  it.each(cases)('routes %j with current plan %j to %s', (selection, currentPlan, expected) => {
    expect(websiteLandingView(selection, currentPlan)).toBe(expected)
  })
})
