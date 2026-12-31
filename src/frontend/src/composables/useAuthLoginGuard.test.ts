// @vitest-environment jsdom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

type Guard = (
  to: { path: string; query: Record<string, unknown>; meta: Record<string, unknown> },
  from: { path: string },
  next: ReturnType<typeof vi.fn>,
) => Promise<void>

const mocks = vi.hoisted(() => ({
  beforeEach: vi.fn(),
  fetchDeployProfile: vi.fn(),
  guard: null as Guard | null,
  refreshAuthToken: vi.fn(),
}))

vi.mock('../router', () => ({
  router: {
    currentRoute: { value: { path: '/login', fullPath: '/login' } },
    beforeEach: mocks.beforeEach.mockImplementation((guard: Guard) => {
      mocks.guard = guard
    }),
    replace: vi.fn(),
  },
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
}))

vi.mock('../lib/authRefresh', () => ({
  refreshAuthToken: mocks.refreshAuthToken,
}))

vi.mock('../lib/requestContext', () => ({
  getCorrelationHeaders: () => ({}),
}))

vi.mock('./useDeployProfile', () => ({
  clearDeployProfileCache: vi.fn(),
  fetchDeployProfile: mocks.fetchDeployProfile,
  resolvePostLoginPath: vi.fn().mockResolvedValue('/'),
  shouldForceDeployProfileRefresh: vi.fn().mockReturnValue(false),
}))

// These authentication contracts exercise an installed Roles page. Community
// builds otherwise register only Subscription and correctly redirect elsewhere.
vi.mock('../governance/resolveRoutes', () => ({
  resolveGovernanceRoutes: () => [{ path: 'node/roles' }, { path: 'node/subscription' }],
}))

import { clearAuth, getEffectiveOrgKey, setStoredOrgKey, setupAuthGuard } from './useAuth'
import { freezeOrganizationContext, releaseOrganizationContext } from '../lib/organizationStorage'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const tenantProfile = {
  site_role: 'tenant',
  email_signup_enabled: false,
  email_code_login_available: false,
  platform_ops_enabled: true,
  password_reset_available: true,
  tenant_public_url: 'https://tenant.example.test',
  admin_console_url: 'https://ops.example.test',
  landing_path: '/',
  admin_console_landing_path: '/platform-ops/overview',
  admin_console_entry_visible: true,
  platform_ops_access_allowed: false,
}

describe('login route authentication guard', () => {
  it('shows the desktop OAuth receipt without requiring a session or switching organization', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const next = vi.fn()
    await mocks.guard?.({
      path: '/auth/hfl-integration/result', query: { status: 'received', org: 'other-org' }, meta: {},
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
    expect(fetch).not.toHaveBeenCalled()
    expect(mocks.fetchDeployProfile).not.toHaveBeenCalled()
  })

  it.each(['confirm', 'continue'])('lets a signed-out %s subscription link reach its own authorization check', async (mode) => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    setStoredOrgKey('personal')
    const next = vi.fn()
    await mocks.guard?.({
      path: `/auth/${mode}-subscription/10000000-0000-4000-8000-000000000001`,
      query: { org: 'untrusted-org' }, meta: { pluginSubscriptionEntry: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
    expect(fetch).not.toHaveBeenCalled()
    expect(getEffectiveOrgKey()).toBe('personal')
  })

  it.each([
    '/auth/continue-subscription/not-an-intent',
    '/account/subscription',
  ])('never turns %s into a public checkout route', async (path) => {
    mocks.fetchDeployProfile.mockResolvedValue(null)
    const next = vi.fn()
    await mocks.guard?.({ path, query: {}, meta: { pluginSubscriptionEntry: true } }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('returns a signed-out Plans & Pricing visitor there after ordinary login', async () => {
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      data: { user: null, refresh_available: false },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/account/subscription/plans', query: {}, meta: { personalBilling: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith({
      path: '/login', query: { redirect: '/account/subscription/plans' },
    })
  })

  it('sends a signed-out Stripe Checkout return to a public, order-free status hint instead of login', async () => {
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      data: { user: null, refresh_available: false },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/account/subscription/billing', query: { stripe_return: '1', order: '10000000-0000-4000-8000-000000000001' },
      meta: { personalBilling: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith({ path: '/auth/subscription-payment-return', replace: true })
  })

  it('renders the Stripe return hint without loading a session or acting on query parameters', async () => {
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const next = vi.fn()
    setStoredOrgKey('personal')
    await mocks.guard?.({
      path: '/auth/subscription-payment-return', query: { org: 'untrusted-org' }, meta: { pluginSubscriptionEntry: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
    expect(fetch).not.toHaveBeenCalled()
    expect(getEffectiveOrgKey()).toBe('personal')
  })

  it('does not make the private billing route public without a Stripe Checkout return', async () => {
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ data: { user: null } })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/account/subscription/billing', query: { order: '10000000-0000-4000-8000-000000000001' },
      meta: { personalBilling: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('retains the operations-site boundary for a subscription link', async () => {
    mocks.fetchDeployProfile.mockResolvedValue({
      ...tenantProfile, site_role: 'ops', landing_path: '/platform-ops/overview',
    })
    const next = vi.fn()
    await mocks.guard?.({
      path: '/auth/continue-subscription/10000000-0000-4000-8000-000000000001',
      query: {}, meta: { pluginSubscriptionEntry: true },
    }, { path: '/platform-ops/overview' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/platform-ops/overview')
  })

  it('accepts a verified installation context without an invented tenant role', async () => {
    const fetch = vi.fn().mockResolvedValue(jsonResponse({
      user: {
        id: 1, email: 'root@test.local', is_staff: true,
        access_profile: {
          org_key: 'target-org', role: '', authority_source: 'installation_admin',
          permissions: ['configuration.roles.manage', 'configuration.roles.view'],
          visible_features: ['settings'], landing_path: '/',
        },
      },
    }))
    vi.stubGlobal('fetch', fetch)
    const next = vi.fn()
    await mocks.guard?.({
      path: '/node/roles', query: { org: 'target-org' }, meta: {},
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(getEffectiveOrgKey()).toBe('target-org')
    // Selecting another organization in another tab must not retarget this tab.
    localStorage.setItem('hfl_org_key', 'another-tab-org')
    expect(getEffectiveOrgKey()).toBe('target-org')
  })

  it('does not enter an organization that the server did not verify', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      user: {
        id: 8, email: 'member@test.local',
        access_profile: {
          org_key: 'actual-org', role: 'member', permissions: [],
          visible_features: [], landing_path: '/',
        },
      },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/', query: { org: 'unavailable-org' }, meta: {},
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledWith('/')
    expect(getEffectiveOrgKey()).toBe('actual-org')
  })

  it('applies the target on the new document through the backend-verified org query', async () => {
    setStoredOrgKey('original-org')
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    const requestedOrganizations: string[] = []
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => {
      requestedOrganizations.push(getEffectiveOrgKey())
      return Promise.resolve(jsonResponse({
        user: {
          id: 8, email: 'member@test.local',
          access_profile: {
            org_key: 'target-org', role: 'reader', permissions: [],
            visible_features: ['dashboard'], available_platforms: [], landing_path: '/',
          },
        },
      }))
    }))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/', query: { org: 'target-org' }, meta: {},
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
    expect(requestedOrganizations).toEqual(['target-org'])
    expect(sessionStorage.getItem('hfl_org_key')).toBe('target-org')
    expect(getEffectiveOrgKey()).toBe('target-org')
    localStorage.setItem('hfl_org_key', 'another-tab')
    expect(getEffectiveOrgKey()).toBe('target-org')
  })

  it('keeps tab context writable when shared storage writes fail', () => {
    const setItem = Storage.prototype.setItem
    const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
      if (this === localStorage) throw new Error('Shared storage denied')
      setItem.call(this, key, value)
    })
    try {
      setStoredOrgKey('tab-only-org')
      expect(sessionStorage.getItem('hfl_org_key')).toBe('tab-only-org')
      expect(getEffectiveOrgKey()).toBe('tab-only-org')
    } finally {
      write.mockRestore()
    }
  })

  it('does not let cached document callbacks overwrite or clear the later tab context', () => {
    setStoredOrgKey('cached-org')
    freezeOrganizationContext()
    try {
      sessionStorage.setItem('hfl_org_key', 'later-org')
      localStorage.setItem('hfl_org_key', 'later-org')
      // Delayed session checks may still finish while a restored document reloads.
      setStoredOrgKey('cached-org')
      clearAuth()
      expect(getEffectiveOrgKey()).toBe('cached-org')
      expect(sessionStorage.getItem('hfl_org_key')).toBe('later-org')
      expect(localStorage.getItem('hfl_org_key')).toBe('later-org')
    } finally {
      releaseOrganizationContext()
    }
  })

  it('clears both the tab context and stored default on logout', () => {
    setStoredOrgKey('tenant-context')
    expect(sessionStorage.getItem('hfl_org_key')).toBe('tenant-context')
    clearAuth()
    expect(sessionStorage.getItem('hfl_org_key')).toBeNull()
    expect(localStorage.getItem('hfl_org_key')).toBeNull()
  })

  beforeEach(() => {
    clearAuth()
    mocks.beforeEach.mockClear()
    mocks.fetchDeployProfile.mockReset()
    mocks.guard = null
    setupAuthGuard()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    clearAuth()
  })

  it('redirects a pending account to password setup before any business route', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      code: '0000', data: { user: {
        id: 91, email: 'pending@test.local', requires_password_change: true,
        access_profile: { org_key: 'tenant-a', role: 'member', visible_features: [], landing_path: '/' },
      } },
    })))
    const next = vi.fn()
    await mocks.guard?.({ path: '/protection/backups', query: {}, meta: {} }, { path: '/login' }, next)
    expect(next).toHaveBeenCalledWith('/account/setup')
    next.mockClear()
    await mocks.guard?.({ path: '/account/setup', query: {}, meta: {} }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
  })

  it.each([
    ['/account/profile', '/platform-ops/account/profile'],
    ['/protection/backups', '/platform-ops/overview'],
    ['/insight/copilot', '/platform-ops/overview'],
    ['/node/members', '/platform-ops/overview'],
    ['/ops/tasks', '/platform-ops/overview'],
    ['/account/notifications', '/platform-ops/overview'],
    ['/account/organizations/new', '/platform-ops/overview'],
  ])('redirects ops-site visits to %s before tenant context or page loading', async (path, target) => {
    mocks.fetchDeployProfile.mockResolvedValue({
      ...tenantProfile, site_role: 'ops', landing_path: '/platform-ops/overview',
    })
    setStoredOrgKey('original-org')
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const next = vi.fn()
    await mocks.guard?.({ path, query: { org: 'other-org' }, meta: {} }, { path: '/platform-ops/overview' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith(target)
    expect(fetch).not.toHaveBeenCalled()
    expect(getEffectiveOrgKey()).toBe('original-org')
  })

  it('does not mount a business shell when the site profile cannot be loaded', async () => {
    mocks.fetchDeployProfile.mockResolvedValue(null)
    const next = vi.fn()
    await mocks.guard?.({ path: '/account/profile', query: {}, meta: {} }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('allows a platform-only administrator to open their own settings without a tenant Role', async () => {
    mocks.fetchDeployProfile.mockResolvedValue({
      ...tenantProfile, site_role: 'ops', platform_ops_access_allowed: true,
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      user: { id: 71, email: 'platform@example.test', is_staff: true },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/platform-ops/account/profile', query: {}, meta: { requiresPlatformOps: true },
    }, { path: '/platform-ops/overview' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
  })

  it('preserves mandatory password setup on the operations site', async () => {
    mocks.fetchDeployProfile.mockResolvedValue({
      ...tenantProfile, site_role: 'ops', platform_ops_access_allowed: true,
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      user: {
        id: 71, email: 'platform@example.test', is_staff: true, requires_password_change: true,
      },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/platform-ops/account/profile', query: {}, meta: { requiresPlatformOps: true },
    }, { path: '/login' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/account/setup')
    next.mockClear()
    await mocks.guard?.({
      path: '/account/setup', query: {}, meta: {},
    }, { path: '/platform-ops/account/profile' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith()
  })

  it('still refuses Admin Console personal settings for an actor without platform access', async () => {
    mocks.fetchDeployProfile.mockResolvedValue({
      ...tenantProfile, site_role: 'ops', platform_ops_access_allowed: false, tenant_public_url: '',
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      user: { id: 71, email: 'member@example.test', is_staff: false },
    })))
    const next = vi.fn()
    await mocks.guard?.({
      path: '/platform-ops/account/profile', query: {}, meta: { requiresPlatformOps: true },
    }, { path: '/' }, next)
    expect(next).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('holds the login route until session inspection redirects an authenticated user', async () => {
    let resolveSession!: (response: Response) => void
    const sessionResponse = new Promise<Response>((resolve) => {
      resolveSession = resolve
    })
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(sessionResponse))
    mocks.fetchDeployProfile.mockResolvedValue(tenantProfile)
    const next = vi.fn()

    const navigation = mocks.guard?.(
      { path: '/login', query: {}, meta: {} },
      { path: '/' },
      next,
    )

    await Promise.resolve()
    expect(next).not.toHaveBeenCalled()

    resolveSession(jsonResponse({
      data: {
        user: { id: 7, email: 'person@example.com', username: 'person' },
        refresh_available: false,
      },
    }))
    await navigation

    expect(next).toHaveBeenCalledOnce()
    expect(next).toHaveBeenCalledWith('/')
  })

  it('allows the login page after the backend confirms there is no session', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      data: { user: null, refresh_available: false },
    })))
    const next = vi.fn()

    await mocks.guard?.(
      { path: '/login', query: {}, meta: {} },
      { path: '/' },
      next,
    )

    expect(next).toHaveBeenCalledOnce()
    expect(next).toHaveBeenCalledWith()
    expect(mocks.fetchDeployProfile).not.toHaveBeenCalled()
  })

  it('redirects an authenticated role away from restricted governance routes', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      data: {
        user: {
          id: 9,
          email: 'operator@example.com',
          username: 'operator',
          access_profile: {
            org_key: 'acme',
            role: 'operator',
            visible_features: ['dashboard'],
            available_platforms: [],
            landing_path: '/',
          },
        },
        refresh_available: false,
      },
    })))
    const next = vi.fn()

    await mocks.guard?.(
      {
        path: '/node/roles',
        query: {},
        meta: { requiredRoles: ['owner', 'admin', 'manager', 'auditor'] },
      },
      { path: '/' },
      next,
    )

    // Enterprise route guards use the explicit permission catalog; the
    // community fallback keeps the legacy module landing behavior.
    expect(next).toHaveBeenCalledWith(__HFL_EXTENSIONS_FRONTEND__ ? '/' : '/node')
  })
})
