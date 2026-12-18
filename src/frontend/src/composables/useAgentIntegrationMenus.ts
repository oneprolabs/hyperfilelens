import { computed, onMounted, ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { KeyRound, Plug, ShieldCheck } from 'lucide-vue-next'
import type { MenuItem } from '../components/ModulePage.vue'
import { useTenantPermissions } from './useTenantPermissions'
import { isImpersonating } from '../lib/impersonation'
import { readCodexRelease } from '../lib/agentIntegrationApi'
import {
  agentIntegrationPath,
  canUseAgentIntegration,
  integrationOAuthPath,
  integrationKeysPath,
} from '../lib/agentIntegrationNavigation'

export function useAgentIntegrationMenus(sharedOAuthEnabled?: Readonly<Ref<boolean>>) {
  const { t } = useI18n()
  const { profile } = useTenantPermissions()
  const localOAuthEnabled = ref(false)
  const oauthEnabled = sharedOAuthEnabled ?? localOAuthEnabled
  if (!sharedOAuthEnabled) {
    onMounted(async () => { localOAuthEnabled.value = (await readCodexRelease())?.desktopOAuthEnabled === true })
  }
  return computed<MenuItem[]>(() => {
    if (!canUseAgentIntegration(profile?.value, isImpersonating())) return []
    return [{
      label: t('agentIntegration.title'),
      children: [
        { to: agentIntegrationPath, label: t('agentIntegration.title'), icon: Plug },
        { to: integrationKeysPath, label: t('agentIntegration.keys'), icon: KeyRound },
        ...(oauthEnabled.value ? [{ to: integrationOAuthPath, label: t('agentIntegration.oauth'), icon: ShieldCheck }] : []),
      ],
    }]
  })
}
