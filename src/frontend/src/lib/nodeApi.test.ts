// @vitest-environment jsdom

import { createHash } from 'node:crypto'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import {
  buildEnrollmentInstallCommand,
  buildGatewayEnrollmentInstallCommand,
  buildWindowsEnrollmentInstallCommand,
  auditPlatformGatewayEnrollmentCopy,
  fetchLifecycleWatch,
  getGatewayNode,
  fetchNodeMaintenanceRelease,
  issueGatewayEnrollmentInstall,
  issueEnrollmentInstall,
  issuePlatformGatewayEnrollmentInstall,
  previewNodeOperationsBatch,
  revokePlatformGatewayEnrollment,
  startNodeOperation,
  startNodeOperationsBatch,
  updateNode,
  fetchMinimalInstallerManifest,
  publicApiBase,
} from './nodeApi'
import {
  clearDeployProfileCache,
  fetchDeployProfile,
} from '../composables/useDeployProfile'

vi.mock('./api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api')>()
  return {
    ...actual,
    api: vi.fn(),
  }
})

vi.mock('../composables/useAuth', () => ({
  getEffectiveOrgKey: vi.fn(() => 'tenant-a'),
}))

afterEach(() => {
  clearDeployProfileCache()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

describe('public API origin', () => {
  it('uses the administrator override after the deploy profile is loaded', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        site_role: 'tenant',
        tenant_public_url: 'https://public.example.com',
        tenant_public_url_source: 'runtime',
      }),
    }))
    await fetchDeployProfile(true)

    expect(publicApiBase()).toBe('https://public.example.com')
  })
})

const installerManifest = {
  schema_version: 1,
  artifacts: {
    'linux-amd64': { filename: '0.1.0/hfl-installer-linux-amd64.tar.gz', sha256: 'a'.repeat(64), size: 100 },
    'linux-arm64': { filename: '0.1.0/hfl-installer-linux-arm64.tar.gz', sha256: 'b'.repeat(64), size: 100 },
    'darwin-amd64': { filename: '0.1.0/hfl-installer-darwin-amd64.tar.gz', sha256: 'c'.repeat(64), size: 100 },
    'darwin-arm64': { filename: '0.1.0/hfl-installer-darwin-arm64.tar.gz', sha256: 'd'.repeat(64), size: 100 },
    'windows-amd64': { filename: '0.1.0/hfl-installer-windows-amd64.zip', sha256: 'e'.repeat(64), size: 100 },
  },
}

describe('Minimal installer metadata', () => {
  it('accepts the standard API envelope used by local and production consoles', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        code: 0,
        message: 'success',
        data: installerManifest,
      }),
    }))

    await expect(fetchMinimalInstallerManifest()).resolves.toEqual(installerManifest)
  })

  it('rejects malformed artifact metadata before issuing a command', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...installerManifest,
        artifacts: {
          ...installerManifest.artifacts,
          'linux-amd64': {
            filename: '../unexpected.tar.gz',
            sha256: 'invalid',
            size: 0,
          },
        },
      }),
    }))

    await expect(fetchMinimalInstallerManifest()).rejects.toThrow(
      'Minimal installer metadata is invalid',
    )
  })
})

describe('Data Gateway enrollment', () => {
  it('loads Public Gateway details from the platform-scoped endpoint', async () => {
    vi.mocked(api).mockResolvedValue({ id: 42, role: 'gateway' })

    await expect(getGatewayNode(42, 'platform')).resolves.toMatchObject({ id: 42 })
    expect(vi.mocked(api)).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/gateways/42',
      undefined,
    )
  })

  it('updates Public Gateway settings through the platform-scoped endpoint', async () => {
    vi.mocked(api).mockResolvedValue({ id: 42, role: 'gateway', name: 'gateway-b' })

    await expect(updateNode(42, { name: 'gateway-b' }, 'platform')).resolves.toMatchObject({
      name: 'gateway-b',
    })
    expect(vi.mocked(api)).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/gateways/42',
      { method: 'PATCH', body: JSON.stringify({ name: 'gateway-b' }) },
    )
  })

  it('uses an existing-node maintenance endpoint for signed release downloads', async () => {
    vi.mocked(api).mockResolvedValue({
      version: '1.0.1',
      platform: 'linux',
      arch: 'amd64',
      download_url: 'https://console.example/media/agent-releases/1.0.1/agent.tar.gz?t=signed',
      expires_in: 600,
      tls_verify: true,
    })

    await expect(fetchNodeMaintenanceRelease({ nodeId: 42, scope: 'platform' })).resolves.toMatchObject({
      version: '1.0.1',
      tls_verify: true,
    })
    expect(vi.mocked(api)).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/gateways/42/maintenance-release',
      { method: 'POST', body: JSON.stringify({}) },
    )
  })

  it('uses a short bootstrap one-liner with strict TLS for tenant Gateways', async () => {
    vi.stubGlobal('window', {
      location: { origin: 'https://hyperfilelens.com' },
    })
    vi.mocked(api).mockResolvedValue({
      id: 18,
      token: 'tenant-token',
      role: 'gateway',
      is_active: true,
      tls_verify: true,
    })

    const result = await issueGatewayEnrollmentInstall({ orgKey: 'tenant-a' })

    expect(result.command).toContain("curl --proto '=https' --tlsv1.2")
    expect(result.command).toContain('/api/v1/node/enrollment/bootstrap-gateway?')
    expect(result.command).toMatch(/^curl /)
    expect(result.command).not.toContain('cd /')
    expect(result.command).toContain('--silent --show-error')
    expect(result.command).toContain('| sudo bash -s')
    expect(result.command).not.toContain('curl -k')
    expect(result.command).not.toContain('--progress-bar')
    expect(result.command).not.toContain('installer.tar.gz')
    expect(result.command.split('\n')).toHaveLength(1)
    expect(result.tlsVerify).toBe(true)
  })

  it('uses the tenant API base returned by the Admin Console API', async () => {
    vi.stubGlobal('window', {
      location: { origin: 'https://console.example.com:11444' },
    })
    vi.mocked(api).mockResolvedValue({
      token: 'platform-token',
      token_id: 17,
      org_key: 'platform:hfl',
      gateway_scope: 'platform',
      api_base: 'https://console.example.com:11443',
      tls_verify: true,
      expires_at: '2026-07-28T06:00:00Z',
    })

    const result = await issuePlatformGatewayEnrollmentInstall()

    expect(result.command).toContain("curl --proto '=https' --tlsv1.2")
    expect(result.command).toContain('api_base=https%3A%2F%2Fconsole.example.com%3A11443')
    expect(result.command).toContain('/api/v1/node/enrollment/bootstrap-gateway?')
    expect(result.command).not.toContain('curl -k')
    expect(result.tlsVerify).toBe(true)
    expect(result.expiresAt).toBe('2026-07-28T06:00:00Z')
    expect(result.orgKey).toBe('platform:hfl')
    expect(result.apiBase).toBe('https://console.example.com:11443')
    expect(result.command).not.toContain('11444')
    expect(vi.mocked(api)).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/gateways/enrollment',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ note: 'deploy:platform-gateway' }),
      }),
    )
  })

  it('keeps the explicit insecure mode for self-hosted deployments', async () => {
    vi.mocked(api).mockResolvedValue({
      token: 'platform-token',
      token_id: 17,
      org_key: '__platform_lens__',
      gateway_scope: 'platform',
      api_base: 'https://console.example.com:11443',
      tls_verify: false,
    })

    const result = await issuePlatformGatewayEnrollmentInstall()

    expect(result.command).toMatch(/^curl -k --fail --silent --show-error --location '/)
    expect(result.command).not.toContain('cd /')
    expect(result.command).toContain('| sudo bash -s')
    expect(result.command).not.toContain('--progress-bar')
    expect(result.command).not.toContain('WARNING:')
    expect(result.command.split('\n')).toHaveLength(1)
    expect(result.tlsVerify).toBe(false)
  })

  it('rejects an incomplete response instead of falling back to the Admin origin', async () => {
    vi.stubGlobal('window', {
      location: { origin: 'https://console.example.com:11444' },
    })
    vi.mocked(api).mockResolvedValue({
      token: 'platform-token',
      token_id: 17,
      org_key: '__platform_lens__',
      gateway_scope: 'platform',
      tls_verify: true,
    })

    await expect(issuePlatformGatewayEnrollmentInstall()).rejects.toThrow(
      'Public Data Gateway enrollment response is incomplete',
    )
  })

  it('uses dedicated platform endpoints to revoke and audit command copies', async () => {
    vi.mocked(api).mockResolvedValue({})

    await auditPlatformGatewayEnrollmentCopy(17)
    await revokePlatformGatewayEnrollment(17)

    expect(vi.mocked(api).mock.calls).toEqual([
      ['/api/v1/platform-ops/lens/gateways/enrollment/17/copied', { method: 'POST' }],
      ['/api/v1/platform-ops/lens/gateways/enrollment/17', { method: 'DELETE' }],
    ])
  })

  it('does not disable certificate validation in strict Windows commands', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'windows',
      tlsVerify: true,
    })

    expect(command).toMatch(/^powershell -NoProfile -ExecutionPolicy Bypass -Command "/)
    expect(command).toContain('DownloadFile')
    expect(command).toContain('hfl-bootstrap.ps1')
    expect(command).toContain('/api/v1/node/enrollment/bootstrap?')
    expect(command).not.toContain('ServerCertificateValidationCallback')
    expect(command).not.toContain('Write-Warning')
    expect(command.split('\n')).toHaveLength(1)
  })

  it('keeps Windows enrollment as a single PowerShell one-liner', () => {
    const command = buildWindowsEnrollmentInstallCommand(
      'https://console.example.com/api/v1/node/enrollment/bootstrap?type=windows',
      true,
    )

    expect(command).toMatch(/^powershell -NoProfile -ExecutionPolicy Bypass -Command "/)
    expect(command).toContain('DownloadFile')
    expect(command).toContain('& (')
    expect(command).toContain('hfl-bootstrap.ps1')
    expect(command).not.toContain('\n')
  })

  it('keeps the Linux copy-paste command as a single curl one-liner', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      tlsVerify: true,
    })

    expect(command).toMatch(/^curl --proto '=https' --tlsv1\.2 --fail --silent --show-error --location '/)
    expect(command).not.toContain('cd /')
    expect(command).toContain('/api/v1/node/enrollment/bootstrap?')
    expect(command).toContain('| bash -s')
    expect(command).not.toContain('| sudo bash -s')
    expect(command).not.toContain('--progress-bar')
    expect(command).not.toContain('installer.tar.gz')
    expect(command).not.toContain('mktemp')
    expect(command).not.toContain('WARNING:')
    expect(command.split('\n')).toHaveLength(1)
  })

  it('does not change the caller working directory for POSIX enrollments', () => {
    const linuxAgent = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      tlsVerify: true,
    })
    const macosAgent = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'macos',
      tlsVerify: true,
    })
    const proxy = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'proxy',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      tlsVerify: true,
    })
    const gateway = buildGatewayEnrollmentInstallCommand({
      org: 'tenant-a',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      tlsVerify: true,
    })

    expect(linuxAgent).toMatch(/^curl --proto '=https' --tlsv1\.2 /)
    expect(macosAgent).toMatch(/^curl --proto '=https' --tlsv1\.2 /)
    expect(macosAgent).toContain('type=macos')
    expect(proxy).toMatch(/^curl --proto '=https' --tlsv1\.2 /)
    expect(proxy).toContain('role=proxy')
    expect(proxy).toContain('| sudo bash -s')
    expect(gateway).toMatch(/^curl --proto '=https' --tlsv1\.2 /)
    expect(gateway).toContain('/api/v1/node/enrollment/bootstrap-gateway?')
    expect(gateway).toContain('| sudo bash -s')
    for (const command of [linuxAgent, macosAgent, proxy, gateway]) {
      expect(command).not.toContain('cd /')
    }
  })

  it('keeps infrastructure enrollment elevated when no mode is provided', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'gateway',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      tlsVerify: true,
    })

    expect(command).toContain('| sudo bash -s')
  })

  it('issues a platform-bound automatic token for a new Source Agent', async () => {
    vi.mocked(api).mockResolvedValue({
      id: 19,
      token: 'agent-token',
      role: 'agent',
      installation_mode: 'system',
      installation_mode_policy: 'auto',
      target_platform: 'linux',
      is_active: true,
      status: 'active',
      tls_verify: true,
    })

    const result = await issueEnrollmentInstall({ role: 'agent', os: 'linux' })

    expect(vi.mocked(api)).toHaveBeenCalledWith(
      '/api/v1/node/node-tokens/',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          role: 'agent',
          installation_mode_policy: 'auto',
          target_platform: 'linux',
        }),
      }),
    )
    expect(result.command).toContain('| bash -s')
    expect(result.command).not.toContain('| sudo bash -s')
  })

  // Fingerprints generated by the actual builder in the pre-integration Git baseline (e2d00eb8).
  it.each([
    ['https://hfl.example.test:11443', true, '0b03827f88c176e063bb16f5f5b51fd5ca327ef50f120c6b31ea239bc3f9034f'],
    ['https://hfl.example.test:11443', false, 'f364fbd14e2f7d0fa2c5d3891b17094ccae5f2a91de194fe2266baa4b0037eef'],
    ['https://[2001:0db8:0:0::1]:443', true, '19ea41203b0c828e5d0956669ab767939c72be5a3b365642270234e9604d16e2'],
    ['https://[2001:0db8:0:0::1]:443', false, 'cdd12b761609fd76fe9aabacdb5c8a2dc9e84a906c813124562b9c1a39e7082a'],
  ])('issues the original console Windows command for %s (verify TLS: %s)', async (origin, tlsVerify, digest) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ site_role: 'tenant', tenant_public_url: origin, tenant_public_url_source: 'runtime' }),
    }))
    await fetchDeployProfile(true)
    // A transitional backend may send a different command. The page ignores it.
    vi.mocked(api).mockResolvedValueOnce({ id: 29, token: 'a'.repeat(64), tls_verify: tlsVerify,
      install_commands: { windows: 'unexpected server-generated command' } })
    const result = await issueEnrollmentInstall({ role: 'agent', os: 'windows' })
    expect(result.command).toMatch(/^powershell -NoProfile -ExecutionPolicy Bypass -Command "/)
    expect(createHash('sha256').update(result.command).digest('hex')).toBe(digest)
    expect(api).toHaveBeenCalledTimes(1)
  })

  it('does not elevate a user-level Linux installation command', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      installationMode: 'user',
      tlsVerify: true,
    })

    expect(command).toContain('| bash -s')
    expect(command).not.toContain('sudo')
  })

  it('starts Linux user-continuous installation as the ordinary user', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'linux',
      installationMode: 'user_continuous',
      tlsVerify: true,
    })

    expect(command).toContain('| bash -s')
    expect(command).not.toContain('| sudo bash -s')
  })

  it('retains the explicit Windows bypass for self-hosted deployments', () => {
    const command = buildEnrollmentInstallCommand({
      org: 'tenant-a',
      role: 'agent',
      token: 'token-a',
      apiBase: 'https://console.example.com',
      os: 'windows',
      tlsVerify: false,
    })

    expect(command).toMatch(/^powershell -NoProfile -ExecutionPolicy Bypass -Command "/)
    expect(command).toContain('ServerCertificateValidationCallback')
    expect(command).toContain('Write-Warning')
    expect(command).toContain('/api/v1/node/enrollment/bootstrap?')
    expect(command.split('\n')).toHaveLength(1)
  })

  it('keeps TLS bypass inside the single Windows command when verification is disabled', () => {
    const command = buildWindowsEnrollmentInstallCommand(
      'https://self-signed.example.com/api/v1/node/enrollment/bootstrap?type=windows',
      false,
    )

    expect(command).toContain('ServerCertificateValidationCallback')
    expect(command).toContain('Write-Warning')
    expect(command).toContain('DownloadFile')
    expect(command).toContain('& (')
    expect(command).not.toContain('\n')
  })
})

describe('platform Data Gateway lifecycle', () => {
  it('routes every lifecycle request through Platform Operations', async () => {
    vi.mocked(api).mockResolvedValue({ nodes: [] })

    await previewNodeOperationsBatch({
      kind: 'remove',
      nodeIds: [17],
      scope: 'platform',
    })
    await startNodeOperationsBatch({
      kind: 'remove',
      nodeIds: [17],
      scope: 'platform',
    })
    await startNodeOperation(17, 'remove', { scope: 'platform' })
    await fetchLifecycleWatch([17], 'platform')

    expect(vi.mocked(api).mock.calls.map(([path]) => path)).toEqual([
      '/api/v1/platform-ops/lens/gateways/operations/preview',
      '/api/v1/platform-ops/lens/gateways/operations/batch',
      '/api/v1/platform-ops/lens/gateways/17/operations',
      '/api/v1/platform-ops/lens/gateways/lifecycle-watch',
    ])
  })
})
