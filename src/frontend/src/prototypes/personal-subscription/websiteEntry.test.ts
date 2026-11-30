import { describe, expect, it } from 'vitest'
import { websiteSelectionFrom } from './websiteEntry'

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
