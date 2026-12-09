import { computed, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { useTenantPermissions } from './useTenantPermissions'
import { resolveInsightEntry } from '../lib/insightAccess'
import { resolveProtectionEntry } from '../lib/protectionAccess'
import { resolveOperationsEntry } from '../lib/operationsAccess'
import { hasTenantHostMonitor } from '../ops/resolveRoutes'
import { agentIntegrationPath, canUseAgentIntegration } from '../lib/agentIntegrationNavigation'
import { isImpersonating } from '../lib/impersonation'
import {
  Activity,
  LayoutDashboard,
  Plug,
  Settings,
  ShieldCheck,
  Sparkles,
} from 'lucide-vue-next'

export interface AppPrimaryNavItem {
  to: string
  label: string
  icon: Component
  active?: boolean
}

function pathMatchesPrefix(path: string, prefix: string) {
  return path === prefix || path.startsWith(`${prefix}/`)
}

const protectionRoutePrefixes = [
  '/protection/backup-sources',
  '/node/agents',
  '/node/repositories',
  '/node/managed-storage',
  '/node/snapshots',
  '/node/deployment',
]

const insightRoutePrefixes = ['/node/ai-settings', '/node/knowledge-base', '/node/gateways']

export function useAppPrimaryNav() {
  const { t } = useI18n()
  const route = useRoute()
  const { has, profile } = useTenantPermissions()
  const managedStorageEntry = () => __HFL_EXTENSIONS_FRONTEND__
    && resolveProtectionEntry(has) === '/node/managed-storage'

  const items = computed<AppPrimaryNavItem[]>(() => [
    { to: '/', label: t('nav.overview'), icon: LayoutDashboard },
    { to: managedStorageEntry() ? '/node/managed-storage' : '/protection', label: t('nav.protection'), icon: ShieldCheck },
    { to: '/insight', label: t('nav.insight'), icon: Sparkles },
    { to: '/node', label: t('nav.node'), icon: Settings },
    { to: '/ops', label: t('nav.ops'), icon: Activity },
    ...(canUseAgentIntegration(profile?.value, isImpersonating())
      ? [{ to: agentIntegrationPath, label: t('agentIntegration.title'), icon: Plug }]
      : []),
  ].filter(item => {
    if (item.to === '/insight') return resolveInsightEntry(has) !== '/'
    if (item.to === '/protection' || item.to === '/node/managed-storage') {
      return resolveProtectionEntry(has) !== '/'
    }
    if (item.to === '/ops') return resolveOperationsEntry(has, hasTenantHostMonitor()) !== '/'
    return true
  }))

  function isActive(to: string) {
    const path = route.path
    if (to === '/') return path === '/'

    if (to === '/protection') {
      if (pathMatchesPrefix(path, to)) return true
      return protectionRoutePrefixes.some((prefix) => pathMatchesPrefix(path, prefix))
    }

    if (to === '/insight') {
      if (pathMatchesPrefix(path, to)) return true
      return insightRoutePrefixes.some((prefix) => pathMatchesPrefix(path, prefix))
    }

    if (to === '/node') {
      if (route.meta?.personalBilling) return true
      if (pathMatchesPrefix(path, '/account/profile') || pathMatchesPrefix(path, '/account/notifications')) return true
      if (protectionRoutePrefixes.some((prefix) => pathMatchesPrefix(path, prefix))) return false
      if (insightRoutePrefixes.some((prefix) => pathMatchesPrefix(path, prefix))) return false
      return pathMatchesPrefix(path, to)
    }

    return pathMatchesPrefix(path, to)
  }

  const itemsWithActiveState = computed(() =>
    items.value.map((item) => ({ ...item, active: isActive(item.to) })),
  )

  return {
    items,
    itemsWithActiveState,
    isActive,
  }
}
