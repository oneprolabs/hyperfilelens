import { canViewConfigurationPage, configurationPages, resolveConfigurationEntry } from '../../lib/configurationAccess'

export type OrganizationPreviewRole = 'account-only' | 'member' | 'admin'

export const organizationPageLabels = {
  '/node/organization': 'orgPageOrganization',
  '/node/members': 'orgPageMembers',
  '/node/resource-groups': 'orgPageGroups',
  '/node/roles': 'orgPageRoles',
  '/node/resources': 'orgPageResources',
  '/node/subscription': 'orgPageUsage',
  '/account/profile': 'personalSettings',
  '/account/usage': 'usage',
  '/account/notifications': 'notifications',
} as const

export type OrganizationPreviewPage = keyof typeof organizationPageLabels
export const accountPages = ['/account/profile', '/account/usage', '/account/notifications'] as const

function grants(role: OrganizationPreviewRole) {
  return (permission: string, organizationOnly?: boolean) => role === 'admin' || (
    role === 'member' && !organizationOnly && ['configuration.groups.view', 'configuration.resources.view'].includes(permission)
  )
}

export function organizationMenus(role: OrganizationPreviewRole) {
  return configurationPages.filter(({ path }) => canViewConfigurationPage(path, configurationPages, grants(role)))
}

export function organizationEntry(role: OrganizationPreviewRole): OrganizationPreviewPage {
  const path = resolveConfigurationEntry(configurationPages, grants(role))
  return organizationMenus(role).find(page => page.path === path)?.path ?? '/account/profile'
}

export function resolveOrganizationPreviewPage(path: string, role: OrganizationPreviewRole): OrganizationPreviewPage {
  return accountPages.find(page => page === path)
    ?? organizationMenus(role).find(page => page.path === path)?.path
    ?? organizationEntry(role)
}
