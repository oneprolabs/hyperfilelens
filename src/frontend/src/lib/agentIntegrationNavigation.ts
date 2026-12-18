export const agentIntegrationPath = '/agent-integration'
export const integrationKeysPath = '/agent-integration/keys'
export const integrationOAuthPath = '/agent-integration/oauth'
export const integrationAuditPath = '/agent-integration/audit-logs'
export const integrationAuditPermission = 'operations.audit_logs.view'

interface MembershipProfile {
  is_organization_member?: boolean
  authority_source?: string
}

export function canUseAgentIntegration(profile: MembershipProfile | null | undefined, impersonating: boolean) {
  return profile?.is_organization_member === true && profile.authority_source !== 'support_readonly' && !impersonating
}

export function agentIntegrationRouteRedirect(path: string, canUse: boolean, canAudit: boolean): string | undefined {
  const normalized = path.replace(/\/+$/, '').toLowerCase()
  if (normalized !== agentIntegrationPath && !normalized.startsWith(`${agentIntegrationPath}/`)) return
  if (!canUse) return '/'
  if (normalized === integrationAuditPath && !canAudit) return agentIntegrationPath
}
