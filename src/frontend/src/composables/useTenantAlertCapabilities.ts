import { computed, onScopeDispose, ref, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { currentUser, getEffectiveOrgKey } from './useAuth'
import { fetchMetadata } from '../lib/alertApi'

interface AlertCapabilities {
  organization_key: string
  resource_types: string[]
  resource_types_by_alert_type?: Record<string, string[]>
  restore_defaults: boolean
}

/** Advisory hints only; target validation and default restoration are server-gated. */
export function useTenantAlertCapabilities(enabled: MaybeRefOrGetter<boolean> = true) {
  const capabilities = ref<AlertCapabilities | null>(null)
  const capabilityScope = ref('')
  const scope = computed(() => JSON.stringify([
    getEffectiveOrgKey(),
    currentUser.value?.id,
    currentUser.value?.access_profile,
  ]))
  let generation = 0
  watch([scope, () => toValue(enabled)], async () => {
    capabilities.value = null
    const seq = ++generation
    if (!toValue(enabled) || !__HFL_EXTENSIONS_FRONTEND__ || !getEffectiveOrgKey()) return
    const requestScope = scope.value
    const org = getEffectiveOrgKey()
    try {
      const result = await fetchMetadata('capabilities') as AlertCapabilities | null
      if (seq === generation && requestScope === scope.value
        && result?.organization_key === org && Array.isArray(result.resource_types)) {
        capabilities.value = result
        capabilityScope.value = requestScope
      }
    } catch {
      // Failed or stale hints must never reveal organization-wide controls.
    }
  }, { immediate: true })
  onScopeDispose(() => { ++generation })
  const current = computed(() =>
    toValue(enabled) && capabilityScope.value === scope.value
      && capabilities.value?.organization_key === getEffectiveOrgKey()
      ? capabilities.value : null,
  )
  return {
    allowsResourceType: (type: string, alertType?: string) => !__HFL_EXTENSIONS_FRONTEND__
      || Boolean((alertType && current.value?.resource_types_by_alert_type
        ? current.value.resource_types_by_alert_type[alertType]
        : current.value?.resource_types)?.includes(type)),
    canRestoreDefaults: computed(() => !__HFL_EXTENSIONS_FRONTEND__
      || current.value?.restore_defaults === true),
  }
}
