// @vitest-environment jsdom

import { describe, expect, it } from 'vitest'
import { agentIntegrationPath, integrationAuditPath, integrationKeysPath, integrationOAuthPath } from '../lib/agentIntegrationNavigation'
import { router } from './index'

describe('Agent Integration routes', () => {
  it('mounts both pages directly under the tenant shell, not Account or Operations', () => {
    for (const path of [agentIntegrationPath, integrationKeysPath, integrationOAuthPath]) {
      expect(router.resolve(path).matched.map(route => route.path)).toEqual(['/', path])
    }
    expect(router.resolve(integrationAuditPath).matched.at(-1)?.redirect).toBe(integrationKeysPath)
    expect(router.resolve('/agent-integration/desktop-authorizations').matched.at(-1)?.redirect).toBe(integrationOAuthPath)
    expect(router.resolve('/ops/audit-logs').meta.integrationAudit).toBeUndefined()
  })

  it('keeps bookmarks to the previous account pages working through redirects', () => {
    expect(router.resolve('/account/agent-integration').matched.at(-1)?.redirect).toBe(agentIntegrationPath)
    expect(router.resolve('/account/integration-keys').matched.at(-1)?.redirect).toBe(integrationKeysPath)
  })
})
