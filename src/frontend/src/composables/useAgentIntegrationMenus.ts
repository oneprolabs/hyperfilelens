import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { KeyRound, Plug } from 'lucide-vue-next'
import type { MenuItem } from '../components/ModulePage.vue'
import { useTenantPermissions } from './useTenantPermissions'
import { isImpersonating } from '../lib/impersonation'
import {
  agentIntegrationPath,
  canUseAgentIntegration,
  integrationKeysPath,
} from '../lib/agentIntegrationNavigation'

export function useAgentIntegrationMenus() {
  const { t } = useI18n()
  const { profile } = useTenantPermissions()
  return computed<MenuItem[]>(() => {
    if (!canUseAgentIntegration(profile?.value, isImpersonating())) return []
    return [{
      label: t('agentIntegration.title'),
      children: [
        { to: agentIntegrationPath, label: t('agentIntegration.title'), icon: Plug },
        { to: integrationKeysPath, label: t('agentIntegration.keys'), icon: KeyRound },
      ],
    }]
  })
}
