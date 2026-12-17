const base = '/api/v1/agent-integration/oauth/'
export const desktopConsentPath = '/auth/hfl-integration'
export const desktopResultPath = `${desktopConsentPath}/result`
const flowId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const resumeStorage = 'hfl.desktop-oauth.login-return'

export function desktopConsentEndpoint(id: unknown): string | null {
  return typeof id === 'string' && flowId.test(id) ? `${base}consent/${id}/` : null
}

export const desktopGrantsEndpoint = `${base}grants/`

export function isDesktopCallback(value: string) {
  const prefix = /^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})\/callback\?([^#]+)$/.exec(value)
  if (!prefix || Number(prefix[1]) < 1024 || Number(prefix[1]) > 65535) return false
  const qs = new URLSearchParams(prefix[2])
  const state = qs.get('state') ?? ''
  const code = qs.get('code')
  const error = qs.get('error')
  let parameterCount = 0
  qs.forEach(() => { parameterCount += 1 })
  return parameterCount === 2 && /^[A-Za-z0-9_-]{32,128}$/.test(state)
    && (code !== null ? /^hfl_oauth_code_[0-9a-f]{64}$/.test(code) : error === 'access_denied')
}

export function preserveDesktopLoginReturn(redirect: unknown) {
  try {
    sessionStorage.removeItem(resumeStorage)
    if (typeof redirect !== 'string') return
    const id = redirect.startsWith(`${desktopConsentPath}?id=`) ? redirect.split('=')[1] : ''
    if (desktopConsentEndpoint(id) && redirect === `${desktopConsentPath}?id=${id}`) {
      sessionStorage.setItem(resumeStorage, JSON.stringify({ id, expiresAt: Date.now() + 600_000 }))
    }
  } catch { /* unavailable storage must not break ordinary HFL login */ }
}

export function takeDesktopLoginReturn(): string | null {
  try {
    const raw = sessionStorage.getItem(resumeStorage)
    sessionStorage.removeItem(resumeStorage)
    if (!raw) return null
    const saved = JSON.parse(raw)
    return desktopConsentEndpoint(saved.id) && saved.expiresAt > Date.now()
      ? `${desktopConsentPath}?id=${saved.id}` : null
  } catch { return null }
}
