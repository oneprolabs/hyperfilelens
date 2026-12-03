import { USER_USAGE_METERS, type UserUsage } from '../../lib/userUsageApi'
import type { OrganizationPreviewRole } from './organizationConfiguration'

export const previewOrganizationKey = 'preview-other'
const updated = '2026-11-25T09:30:00Z'
const gib = 1024 ** 3
const meters = [...USER_USAGE_METERS]
const consumption: Record<string, number> = {
  max_source_hosts: 2, max_object_storage: 1, max_storage_bytes: 72 * gib,
  max_public_gateway_capacity_bytes: 8 * gib, ai_tokens: 24000,
}
const limits: Record<string, number> = {
  max_source_hosts: 20, max_object_storage: 10, max_storage_bytes: 1024 * gib,
  max_public_gateway_capacity_bytes: 100 * gib, ai_tokens: 500000,
}
const display = { profile: 'standard' as const, visible_meter_keys: meters }
const unit = (key: string) => key.endsWith('_bytes') ? 'bytes' : key === 'ai_tokens' ? 'tokens' : 'count'
const personalUsage: UserUsage = {
  org_key: previewOrganizationKey, user_id: 1, generated_at: updated, limit_scope: 'organization_user',
  usage_display: { ...display, scope: 'organization_user' },
  items: meters.map(key => ({
    key, unit: unit(key), limit: -1, limit_source: 'default_unlimited',
    used: consumption[key] ?? 0, known_used: consumption[key] ?? 0, status: 'complete', reason: '', measured_at: updated,
  })),
}

export function configurationFixtureFetch(role: OrganizationPreviewRole, language = 'en'): typeof fetch {
  const zh = language === 'zh'
  const organization = { id: 101, key: previewOrganizationKey, name: zh ? '其他组织' : 'Other Organization', owner_email: 'morgan@example.test', member_count: 3, created_at: updated }
  const groups = [
    { id: 1, name: 'Operations', description: zh ? '日常备份与存储资源' : 'Daily backup and storage resources', resources: 2, members: 2, updated_at: updated },
    { id: 2, name: 'Security', description: zh ? '安全团队专用资源' : 'Resources reserved for the security team', resources: 1, members: 1, updated_at: updated },
  ]
  const users = [
    { id: 1, name: 'Alex', email: 'alex@example.test', role: role === 'admin' ? 'admin' : 'member' },
    { id: 2, name: 'Morgan', email: 'morgan@example.test', role: 'owner' },
    { id: 3, name: 'Sam', email: 'sam@example.test', role: 'member' },
  ]
  const assignments: Record<number, number> = { 1: 1, 2: 1, 3: 2 }
  const resources = [
    { id: 'node-1', name: 'ops-backup-01', resource_id: 1, resource_type: 'node', type: 'Source Host', resource_status: 'active', resource_groups: ['Operations'], owner: users[0], created_by: users[1] },
    { id: 'repository-2', name: 'ops-backup-storage', resource_id: 2, resource_type: 'repository', type: 'Object Storage', resource_status: 'active', resource_groups: ['Operations'], owner: users[1], created_by: users[1] },
    { id: 'gateway-3', name: 'security-gateway', resource_id: 3, resource_type: 'gateway', type: 'Gateway', resource_status: 'inactive', resource_groups: ['Security'], owner: users[2], created_by: users[1] },
  ]
  const admin = role === 'admin'
  const scopedGroups = admin ? groups : groups.slice(0, 1)
  const scopedResources = admin ? resources : resources.slice(0, 2)
  const organizationMeters = ['max_users', ...meters]
  const organizationUsage = { ...consumption, max_users: users.length } as Record<string, number>
  const usageDisplay = { ...display, scope: 'organization', visible_meter_keys: organizationMeters }
  const allLimits = { ...Object.fromEntries(meters.map(key => [key, limits[key] ?? -1])), max_users: 25 } as Record<string, number>
  const json = (data: unknown, status = 200) => Response.json(data, { status })

  return async (input, init) => {
    const request = input instanceof Request ? input : undefined
    const url = new URL(request?.url ?? String(input), 'https://preview.invalid')
    const signal = init?.signal ?? request?.signal
    signal?.throwIfAborted()
    if ((init?.method ?? request?.method ?? 'GET').toUpperCase() !== 'GET') {
      return json({ message: 'Read-only preview' }, 405)
    }
    const path = url.pathname.replace(/\/$/, '')
    const query = url.searchParams
    const page = Math.max(1, Number(query.get('page')) || 1)
    const size = Math.max(1, Number(query.get('page_size')) || 30)
    const search = query.get('search')?.trim().toLowerCase()
    const matches = (...values: string[]) => !search || values.some(value => value.toLowerCase().includes(search))
    const paged = (list: unknown[]) => ({ list: list.slice((page - 1) * size, page * size), pagination: { total: list.length, page, page_size: size } })
    if (path === '/api/v1/auth/user') return json({ ...users[0], username: 'Alex', first_name: 'Alex', language, timezone: 'UTC', registered_at: updated })
    if (path === '/api/v1/meta/deploy-profile') return json({ site_role: 'business', enterprise_features: [] })
    if (path === '/api/v1/subscription/my-usage') return json(personalUsage)
    if (path === '/api/v1/notifications/inbox') return json({ count: 1, unread_count: 0, results: page === 1 ? [{
      id: 'preview-usage', kind: 'usage_notice', severity: 'info', is_read: true, occurred_at: updated, to: '/account/usage',
      title: zh ? '资源用量已更新' : 'Resource usage updated',
      summary: zh ? '可以在个人设置中查看本组织内的用量。' : 'Review your usage in this organization under your account settings.',
    }] : [] })
    if (admin) {
      if (path === '/api/v1/iam/orgs') return json([organization])
      if (path === '/api/v1/iam/memberships') return json(paged(users.filter(user => matches(user.name, user.email)).map(user => ({
        id: user.id, user: user.id, user_email: user.email, user_username: user.name, role: user.role,
        is_active: true, user_is_active: true, organization: organization.id, organization_name: organization.name, created_at: updated,
      }))))
      if (path === '/api/v1/iam/memberships/management') return json({ can_add: false, assignable_roles: [] })
      if (path === '/api/v1/subscription/resource-groups/member-assignments') return json(users.map(user => ({
        user_id: user.id, groups: groups.filter(group => group.id === assignments[user.id]).map(group => ({ id: group.id, name: group.name, role: 'member' })),
      })))
      if (path === '/api/v1/subscription/roles') return json({ ...paged([
        { id: 1, key: 'admin', name: 'Administrator', description: zh ? '管理组织配置' : 'Manage organization configuration', permissions: ['configuration.organizations.view', 'configuration.members.view'], is_active: true, member_count: 1 },
        { id: 2, key: 'member', name: 'Member', description: zh ? '访问已分配的资源' : 'Access assigned resources', permissions: ['configuration.groups.view', 'configuration.resources.view'], is_active: true, member_count: 1 },
      ].filter(item => matches(item.name, item.description))), capabilities: { can_manage: false, can_delete: false } })
      if (path === '/api/v1/subscription/licenses/current') return json({
        is_valid: true, organization_key: organization.key, usage_display: usageDisplay, usage: organizationUsage,
        limits: allLimits, enforcement_enabled: true, entitlement_source: 'license',
        license: { id: 'preview-license', license_key: 'PREVIEW', status: 'active', is_valid: true, is_perpetual: true, activated_at: updated },
      })
      if (path === '/api/v1/subscription/quotas/effective') return json({
        organization_id: organization.id, organization_key: organization.key, usage_display: usageDisplay,
        quota_usage: organizationMeters.map(key => {
          const limit = allLimits[key], used = organizationUsage[key] ?? 0
          return { key, limit, used, unit: unit(key), plan_key: 'preview-enterprise', plan_limit: limit, override_limit: null, limit_source: 'plan', overridden: false, remaining: limit < 0 ? null : limit - used, usage_percent: limit > 0 ? used / limit * 100 : null, usage_status: limit < 0 ? 'unlimited' : 'ok' }
        }),
      })
    }
    if (role !== 'account-only') {
      if (path === '/api/v1/subscription/resources') return json({
        ...paged(scopedResources.filter(item => matches(item.name, item.owner.name) &&
          (!query.get('type') || query.get('type') === item.type) &&
          (!query.get('status') || query.get('status') === item.resource_status) &&
          (!query.get('group') || item.resource_groups.includes(query.get('group')!)))),
        filters: { groups: scopedGroups.map(group => group.name), types: scopedResources.map(item => item.type), statuses: [...new Set(scopedResources.map(item => item.resource_status))] },
      })
      if (path === '/api/v1/subscription/resource-groups') return json(paged(scopedGroups.filter(group => matches(group.name, group.description))))
      const detail = path.match(/^\/api\/v1\/subscription\/resource-groups\/(\d+)(\/associations)?$/)
      const group = detail && scopedGroups.find(item => item.id === Number(detail[1]))
      if (detail && group) {
        if (!detail[2]) return json({ ...group, can_manage: false, associations_grant_access: true, my_role: 'member', can_view_members: admin, can_view_resources: true })
        if (query.get('kind') === 'resources') return json(paged(scopedResources.filter(item => item.resource_groups.includes(group.name))))
        if (query.get('kind') === 'members' && admin) return json(paged(users.filter(user => assignments[user.id] === group.id).map(user => ({ ...user, user_id: user.id, is_active: true }))))
      }
    }
    return json({ message: 'Not available in this preview' }, 404)
  }
}
