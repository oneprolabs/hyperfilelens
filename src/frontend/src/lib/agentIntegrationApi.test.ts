import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import { canUseIntegrationEnrollment, createIntegrationKey, issueKeyEnrollment, listIntegrationKeyAudit, listIntegrationKeys, revealIntegrationKey, parseLocalCodexCatalog, readCodexRelease, updateIntegrationKey } from './agentIntegrationApi'

vi.mock('./api', () => ({ api: vi.fn() }))

afterEach(() => {
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

describe('createIntegrationKey', () => {
  it('sends only metadata and returns the server-generated record', async () => {
    vi.stubGlobal('isSecureContext', true)
    const key = { id: 'public-id', status: 'active' }
    vi.mocked(api).mockResolvedValue({ code: 0, data: key })
    await expect(createIntegrationKey('Codex for backups')).resolves.toEqual(key)
    expect(api).toHaveBeenCalledWith('/api/v1/agent-integration/keys/', {
      method: 'POST', body: JSON.stringify({ name: 'Codex for backups', lifetimeMonths: 1 }),
    })
  })

  it('sends a custom absolute expiry without a preset lifetime', async () => {
    vi.stubGlobal('isSecureContext', true)
    const expiresAt = '2028-02-29T10:15:00.000Z'
    vi.mocked(api).mockResolvedValue({ code: 0, data: { expires_at: expiresAt } })
    await createIntegrationKey('Custom key', { expiresAt })
    expect(api).toHaveBeenCalledExactlyOnceWith('/api/v1/agent-integration/keys/', {
      method: 'POST', body: JSON.stringify({ name: 'Custom key', expiresAt }),
    })
  })

  it('fails closed outside a secure context', async () => {
    vi.stubGlobal('isSecureContext', false)
    await expect(createIntegrationKey('Codex for backups')).rejects.toThrow('Secure browser context required')
    expect(api).not.toHaveBeenCalled()
  })
})

it('views an original only through the separate no-store POST', async () => {
  const secret = `hfl_api_${'b'.repeat(64)}`
  vi.stubGlobal('isSecureContext', true)
  vi.mocked(api).mockResolvedValue({ code: 0, data: { secret } })
  await expect(revealIntegrationKey('public-id', 'verification-fixture')).resolves.toBe(secret)
  expect(api).toHaveBeenCalledExactlyOnceWith('/api/v1/agent-integration/keys/public-id/reveal/', {
    method: 'POST', body: '{"password":"verification-fixture"}', cache: 'no-store', signal: undefined,
  })
  await updateIntegrationKey('public-id', 'disable')
  expect(api).toHaveBeenLastCalledWith('/api/v1/agent-integration/keys/public-id/', { method: 'PATCH', body: '{"operation":"disable"}' })
})

it('issues enrollment without a password in the no-store POST body', async () => {
  vi.stubGlobal('isSecureContext', true)
  const data = { connection_code: `hfl_connect_${'b'.repeat(64)}`, expires_at: '2026-12-02T08:05:00Z' }
  vi.mocked(api).mockResolvedValue({ code: 0, data })
  await expect(issueKeyEnrollment('public-id')).resolves.toEqual(data)
  expect(api).toHaveBeenCalledExactlyOnceWith('/api/v1/agent-integration/keys/public-id/enrollment/', {
    method: 'POST', body: JSON.stringify({}), cache: 'no-store', signal: undefined,
  })
})

it('only accepts shell-safe local development catalog coordinates', () => {
  const catalog = { source: '/Users/test/hfl/build/codex-plugin/local-skill-marketplace', name: 'hfl-local-dev', version: '0.2.0' }
  expect(parseLocalCodexCatalog(catalog)).toEqual(catalog)
  expect(parseLocalCodexCatalog({ ...catalog, source: '/Users/test;touch/hfl/build/codex-plugin/local-skill-marketplace' })).toBeNull()
  expect(parseLocalCodexCatalog({ ...catalog, source: '/Users/test/../build/codex-plugin/local-skill-marketplace' })).toBeNull()
  expect(parseLocalCodexCatalog({ ...catalog, name: 'anything-else' })).toBeNull()
})


it('requires an auto-enrolling Python installer along with the approved source archive', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const metadata = {
    version: '0.3.0', format: 'skill-cli-v1', enrollment: 'stdin-v1', platforms: ['macos'],
    artifacts: {
      source: { filename: 'hfl-codex-marketplace-0.3.0-source.tar.gz', sha256: 'a'.repeat(64) },
      skill_cli: { filename: 'hfl-skill-cli-0.3.0.tar.gz', sha256: 'b'.repeat(64) },
    },
  }
  fetch.mockResolvedValueOnce({ ok: true, json: async () => metadata })
  await expect(readCodexRelease()).resolves.toBeNull()
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ ...metadata, installer: 'python-v1' }) })
  await expect(readCodexRelease()).resolves.toBeNull()
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ ...metadata, installer: 'python-v1', installer_enrollment: 'stdin-v1' }) })
  await expect(readCodexRelease()).resolves.toEqual({
    version: '0.3.0', skillCliArtifact: { filename: metadata.artifacts.skill_cli.filename, sha256: metadata.artifacts.skill_cli.sha256 },
  })
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({
    ...metadata,
    installer: 'python-v1',
    installer_enrollment: 'stdin-v1',
    artifacts: { ...metadata.artifacts, skill_cli: { ...metadata.artifacts.skill_cli, filename: '../untrusted.tar.gz' } },
  }) })
  await expect(readCodexRelease()).resolves.toBeNull()
})


it('sends the audit page and the chosen page size along with active filters', async () => {
  const result = { count: 24, results: [] }
  vi.mocked(api).mockResolvedValue({ code: 0, data: result })
  await expect(listIntegrationKeyAudit('public-id', { page: 2, page_size: 10, result: 'success' })).resolves.toEqual(result)
  expect(api).toHaveBeenCalledExactlyOnceWith('/api/v1/agent-integration/keys/public-id/audit-logs/?page=2&page_size=10&result=success', { signal: undefined })
})

it('reads account-wide quota alongside keys scoped to the current organization', async () => {
  const data = { keys: [{ id: 'public-id' }], quota: { used: 3, limit: 100 } }
  vi.mocked(api).mockResolvedValue({ code: 0, data })
  await expect(listIntegrationKeys()).resolves.toEqual(data)
  expect(api).toHaveBeenCalledExactlyOnceWith('/api/v1/agent-integration/keys/')
})


it('accepts only a matching HTTPS deployment opt-in for enrollment and never for raw key reveal', async () => {
  const origin = 'https://192.168.31.90:11443'
  vi.stubGlobal('location', new URL(origin))
  vi.stubGlobal('isSecureContext', false)
  expect(canUseIntegrationEnrollment(origin)).toBe(true)
  expect(canUseIntegrationEnrollment('https://other.example.test')).toBe(false)
  expect(canUseIntegrationEnrollment()).toBe(false)
  vi.mocked(api).mockResolvedValue({ code: 0, data: { id: 'public-id' } })
  await expect(createIntegrationKey('LAN', 1, origin)).resolves.toEqual({ id: 'public-id' })
  vi.mocked(api).mockClear()
  await expect(revealIntegrationKey('public-id', 'test-password-fixture')).rejects.toThrow('Secure browser context required')
  expect(api).not.toHaveBeenCalled()
  vi.stubGlobal('location', new URL('http://192.168.31.90:11443'))
  expect(canUseIntegrationEnrollment('http://192.168.31.90:11443')).toBe(false)
})

it('only selects HTTPS compatibility when both release support and the exact origin match', async () => {
  const origin = 'https://192.168.31.90:11443'
  vi.stubGlobal('location', new URL(origin))
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  for (const [version, advertisedOrigin, expectedOrigin] of [
    ['0.7.9', origin, origin], ['0.7.8', origin, undefined],
    ['0.7.9', 'https://other.example.test', undefined], ['0.7.9', undefined, undefined],
  ]) {
    const metadata = { version, format: 'skill-cli-v1', installer: 'python-v1', enrollment: 'stdin-v1',
      installer_enrollment: 'stdin-v1', unverified_tls_origin: advertisedOrigin,
      artifacts: {
        source: { filename: `hfl-codex-marketplace-${version}-source.tar.gz`, sha256: 'a'.repeat(64) },
        skill_cli: { filename: `hfl-skill-cli-${version}.tar.gz`, sha256: 'b'.repeat(64) },
      } }
    fetch.mockResolvedValueOnce({ ok: true, json: async () => metadata })
    expect(await readCodexRelease()).toEqual({
      version,
      skillCliArtifact: { filename: `hfl-skill-cli-${version}.tar.gz`, sha256: 'b'.repeat(64) },
      ...(expectedOrigin ? { compatibilityOrigin: expectedOrigin } : {}),
    })
  }
})
