import { describe, expect, it } from 'vitest'
import { configurationPages } from '../../lib/configurationAccess'
import { accountPages, organizationEntry, organizationMenus, resolveOrganizationPreviewPage } from './organizationConfiguration'

describe('other organization Configuration preview', () => {
  it('only shows group-granted pages to an ordinary member', () => {
    expect(organizationMenus('member').map(page => page.path)).toEqual(['/node/resource-groups', '/node/resources'])
    expect(organizationEntry('member')).toBe('/node/resource-groups')
    expect(resolveOrganizationPreviewPage('/node/resources', 'member')).toBe('/node/resources')
  })

  it('routes unauthorized and unknown links to the first authorized page', () => {
    for (const path of ['/node/roles', '/node/subscription', '/node/members/new', '/account/unknown']) {
      expect(resolveOrganizationPreviewPage(path, 'member')).toBe('/node/resource-groups')
    }
    expect(organizationMenus('account-only')).toEqual([])
    expect(resolveOrganizationPreviewPage('/node/subscription', 'account-only')).toBe('/account/profile')
  })

  it('uses the product page order for the admin scenario', () => {
    expect(organizationMenus('admin')).toEqual(configurationPages)
    expect(organizationEntry('admin')).toBe('/node/organization')
    expect(resolveOrganizationPreviewPage('/node/subscription', 'admin')).toBe('/node/subscription')
  })

  it('retains account pages without granting organization pages', () => {
    for (const page of accountPages) expect(resolveOrganizationPreviewPage(page, 'account-only')).toBe(page)
  })
})
