import { describe, expect, it } from 'vitest'
import { isWebsiteEntry } from './websiteEntry'

describe('website sign-in entry', () => {
  it.each(['', '&session=guest&plan=pro&cycle=yearly', '&session=paid&plan=plus&cycle=monthly'])('requires sign-in regardless of old selection parameters: %s', query => {
    expect(isWebsiteEntry(new URLSearchParams(`view=website-entry${query}`))).toBe(true)
  })

  it.each(['', 'view=plans', 'view=checkout&order=HFL-0001'])('does not intercept product routes: %s', query => {
    expect(isWebsiteEntry(new URLSearchParams(query))).toBe(false)
  })
})
