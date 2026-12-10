import type { RouteLocationNormalized, Router } from 'vue-router'
import { integrationAuditPath } from '../../lib/agentIntegrationNavigation'

export function personalOverviewSection(matchedRoute: Pick<RouteLocationNormalized, 'meta' | 'params'>) {
  if (matchedRoute.meta.personalBilling !== true) return undefined
  const section = matchedRoute.params.section
  if (!section) return 'current'
  if (section === 'usage' || section === 'plans') return section
  return undefined
}

export function shellViewKey(matchedRoute: RouteLocationNormalized, router: Pick<Router, 'resolve'>): string {
  if (personalOverviewSection(matchedRoute)) return '/account/subscription/overview'

  if (matchedRoute.path === '/protection/backups'
    || matchedRoute.path === '/protection/backup-sources'
    || matchedRoute.path === '/node/repositories'
    || matchedRoute.path === '/node/managed-storage'
    || matchedRoute.path === '/ops/tasks'
    || matchedRoute.path === integrationAuditPath
    || matchedRoute.name === 'protection-backup-data-browser'
    || (matchedRoute.meta.personalBilling === true && (matchedRoute.params.section === 'billing' || matchedRoute.params.section === 'history'))) {
    return matchedRoute.path
  }

  if (matchedRoute.meta.personalBilling === true && matchedRoute.params.section === 'checkout') {
    const query = { ...matchedRoute.query }
    delete query.cycle
    return router.resolve({ path: matchedRoute.path, query, hash: matchedRoute.hash }).fullPath
  }
  return matchedRoute.fullPath
}
