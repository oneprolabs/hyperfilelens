import type { IncomingMessage, ServerResponse } from 'node:http'
import { randomUUID } from 'node:crypto'
import { planPrice } from '../../personal-billing/model'
import type { StripePreviewCharge } from '../../personal-billing/model'

const api = 'https://api.stripe.com/v1/checkout/sessions'
export const stripePreviewOrigin = 'http://127.0.0.1:5189'
const sessionLifetime = 30 * 60

type StripeSession = { id: string; status: string; payment_status: string; mode?: 'subscription' | 'payment' | 'setup'; client_secret?: string; url?: string; livemode: boolean; amount_total?: number | null; currency?: string | null; payment_intent?: string | null; invoice?: string | { id?: string; hosted_invoice_url?: string | null } | null }

export function stripeConfirmedCharge(session: StripeSession): StripePreviewCharge | undefined {
  if (session.livemode || session.status !== 'complete' || session.payment_status !== 'paid') return
  const { amount_total: amount, currency, payment_intent: intent, invoice } = session
  const invoiceId = typeof invoice === 'string' ? invoice : invoice?.id
  const reference = intent && /^pi_[A-Za-z0-9]+$/.test(intent) ? intent : invoiceId && /^in_[A-Za-z0-9]+$/.test(invoiceId) ? invoiceId : undefined
  const invoiceUrl = typeof invoice === 'object' ? invoice?.hosted_invoice_url : undefined
  return {
    source: 'stripe',
    ...(currency === 'usd' && typeof amount === 'number' && Number.isSafeInteger(amount) && amount >= 0 ? { amount: amount / 100, currency: 'USD' } : {}),
    reference,
    invoiceUrl: safeStripeInvoiceUrl(invoiceUrl),
  }
}

function safeStripeInvoiceUrl(value?: string | null) {
  if (!value) return
  try {
    const url = new URL(value)
    if (url.origin === 'https://invoice.stripe.com' && !url.username && !url.password) return url.href
  } catch { return undefined }
}

export function stripeSandboxParams(value: Record<string, unknown>, token: string, taxRate?: string) {
  const { plan, cycle, variant, automaticRenewal, language } = value
  if ((plan !== 'plus' && plan !== 'pro' && plan !== 'max') || (cycle !== 'monthly' && cycle !== 'yearly') ||
    (variant !== 'hosted' && variant !== 'elements') || typeof automaticRenewal !== 'boolean') return null
  const line = 'line_items[0]'
  const price = `${line}[price_data]`
  const returnUrl = `${stripePreviewOrigin}/personal-subscription.html?stripePreview=${token}`
  const params = new URLSearchParams({
    ui_mode: variant === 'hosted' ? 'hosted_page' : 'elements',
    mode: automaticRenewal ? 'subscription' : 'payment',
    locale: language === 'zh' ? 'zh' : 'en',
    customer_email: 'buyer@example.com',
    [`${line}[quantity]`]: '1',
    [`${price}[currency]`]: 'usd',
    [`${price}[unit_amount]`]: String(Math.round(planPrice({ plan, cycle }) * 100)),
    [`${price}[product_data][name]`]: `HyperFileLens ${plan[0].toUpperCase()}${plan.slice(1)}${automaticRenewal ? '' : ` · ${cycle === 'monthly' ? 'Monthly' : 'Yearly'}`}`,
  })
  if (automaticRenewal) params.set(`${price}[recurring][interval]`, cycle === 'monthly' ? 'month' : 'year')
  if (taxRate) {
    params.set(`${price}[tax_behavior]`, 'inclusive')
    params.set(`${line}[tax_rates][0]`, taxRate)
  }
  if (variant === 'hosted') {
    params.set('success_url', returnUrl)
    params.set('cancel_url', returnUrl)
  } else {
    params.set('return_url', returnUrl)
    params.set('billing_address_collection', 'required')
  }
  return params
}

async function readInput(request: IncomingMessage): Promise<Record<string, unknown>> {
  let body = ''
  for await (const chunk of request) {
    body += String(chunk)
    if (body.length > 4096) throw new Error('Request is too large')
  }
  const parsed: unknown = JSON.parse(body)
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Invalid request')
  return parsed as Record<string, unknown>
}

export function stripeSandboxMiddleware(env: Record<string, string | undefined>) {
  const secret = env.HFL_STRIPE_PREVIEW_SECRET_KEY ?? ''
  const publishable = env.HFL_STRIPE_PREVIEW_PUBLISHABLE_KEY ?? ''
  const taxRate = env.HFL_STRIPE_PREVIEW_INCLUSIVE_TAX_RATE
  const configured = /^(sk|rk)_test_[A-Za-z0-9]+$/.test(secret) && /^pk_test_[A-Za-z0-9]+$/.test(publishable) && (!taxRate || /^txr_[A-Za-z0-9]+$/.test(taxRate))
  const sessions = new Map<string, { id: string; expiresAt: number }>()
  async function stripe(path: string, body?: URLSearchParams) {
    const result = await fetch(`${api}${path}`, {
      method: body ? 'POST' : 'GET',
      headers: { Authorization: `Bearer ${secret}`, 'Stripe-Version': '2026-11-18.endive' },
      body,
      signal: AbortSignal.timeout(12_000),
    })
    if (!result.ok) throw new Error('Stripe request failed')
    return await result.json() as StripeSession
  }
  return async (request: IncomingMessage, response: ServerResponse, next: () => void) => {
    const route = request.url?.split('?')[0]
    if (!route?.startsWith('/__stripe-preview/')) return next()
    const send = (status: number, data: object) => {
      response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
      response.end(JSON.stringify(data))
    }
    if (request.headers.host !== new URL(stripePreviewOrigin).host || !['127.0.0.1', '::ffff:127.0.0.1'].includes(request.socket.remoteAddress ?? '')) return send(403, {})
    if (route === '/__stripe-preview/config' && request.method === 'GET') return send(200, { configured, hasTax: !!taxRate })
    if (!configured) return send(503, {})
    if (request.method !== 'POST' || request.headers.origin !== stripePreviewOrigin || request.headers['content-type'] !== 'application/json') return send(403, {})
    try {
      const input = await readInput(request)
      const now = Math.floor(Date.now() / 1000)
      for (const [token, saved] of sessions) if (saved.expiresAt + sessionLifetime < now) sessions.delete(token)
      if (route === '/__stripe-preview/session') {
        const token = randomUUID()
        const params = stripeSandboxParams(input, token, taxRate)
        if (!params || sessions.size >= 100) return send(400, {})
        const session = await stripe('', params)
        if (session.livemode || !/^cs_test_[A-Za-z0-9]+$/.test(session.id)) return send(502, {})
        sessions.set(token, { id: session.id, expiresAt: now + 86_400 })
        if (input.variant === 'hosted' && session.url && new URL(session.url).origin === 'https://checkout.stripe.com') return send(200, { token, url: session.url })
        if (input.variant === 'elements' && session.client_secret) return send(200, { token, clientSecret: session.client_secret, publishable })
        return send(502, {})
      }
      const saved = typeof input.token === 'string' ? sessions.get(input.token) : undefined
      if (!saved) return send(404, {})
      const session = await stripe(`/${saved.id}${route === '/__stripe-preview/status' ? '?expand%5B%5D=invoice' : ''}`)
      if (session.livemode) return send(502, {})
      const paid = session.status === 'complete' && session.payment_status === 'paid'
      if (route === '/__stripe-preview/status') return send(200, { paid, status: session.status, mode: session.mode, charge: stripeConfirmedCharge(session) })
      if (route === '/__stripe-preview/close') {
        if (session.status === 'open') await stripe(`/${saved.id}/expire`, new URLSearchParams())
        else if (session.status !== 'expired') return send(409, { paid })
        sessions.delete(String(input.token))
        return send(200, {})
      }
      return send(404, {})
    } catch {
      return send(502, {})
    }
  }
}
