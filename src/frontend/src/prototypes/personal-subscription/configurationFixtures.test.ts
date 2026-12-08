import { describe, expect, it } from 'vitest'
import { validUsageDisplay } from '../../lib/usageDisplay'
import { validUserUsage } from '../../lib/userUsageApi'
import { configurationFixtureFetch, previewOrganizationKey } from './configurationFixtures'

describe('configuration fixtures', () => {
  const subscription = '/api/v1/subscription'

  it('uses valid but distinct account and organization usage scopes', async () => {
    const fetch = configurationFixtureFetch('admin')
    const account = await (await fetch(`${subscription}/my-usage/`)).json()
    const organization = await (await fetch(`${subscription}/quotas/effective/`)).json()
    expect(validUserUsage(account, previewOrganizationKey, 1)).toBe(true)
    expect(validUsageDisplay(organization.usage_display, 'organization')).toBe(true)
    expect(organization.quota_usage).toContainEqual(expect.objectContaining({ key: 'max_users', used: 3, limit: 25 }))
  })

  it('scopes list and direct reads to the selected role', async () => {
    const member = configurationFixtureFetch('member')
    const accountOnly = configurationFixtureFetch('account-only')
    const scoped = await (await member(`${subscription}/resources/?group=Operations&page_size=1`)).json()
    expect(scoped.list).toHaveLength(1)
    expect(scoped.pagination.total).toBe(2)
    expect(scoped.filters.groups).toEqual(['Operations'])
    expect((await member(`${subscription}/resource-groups/2/`)).status).toBe(404)
    expect((await member(`${subscription}/quotas/effective/`)).status).toBe(404)
    expect((await accountOnly(`${subscription}/resources/`)).status).toBe(404)
  })

  it('rejects writes and unstubbed reads locally', async () => {
    const fetch = configurationFixtureFetch('admin')
    expect((await fetch(new Request('https://preview.invalid/api/v1/iam/memberships/', { method: 'POST' }))).status).toBe(405)
    expect((await fetch('/api/v1/unknown/')).status).toBe(404)
    await expect(fetch(`${subscription}/my-usage/`, { signal: AbortSignal.abort() })).rejects.toHaveProperty('name', 'AbortError')
  })
})
