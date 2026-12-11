import { describe, expect, it } from 'vitest'
import { stripeConfirmedCharge, stripeSandboxParams } from './stripeSandbox.server'

const purchase = { plan: 'plus', cycle: 'yearly', automaticRenewal: true, language: 'zh' }
const price = 'line_items[0][price_data]'

describe('Stripe comparison session parameters', () => {
  it('uses the same currency, amount, cycle and inclusive tax in both versions', () => {
    for (const variant of ['hosted', 'elements']) {
      const params = stripeSandboxParams({ ...purchase, variant }, 'preview-token', 'txr_test')!
      expect(params.get(`${price}[unit_amount]`)).toBe('6391')
      expect(params.get(`${price}[currency]`)).toBe('usd')
      expect(params.get(`${price}[recurring][interval]`)).toBe('year')
      expect(params.get(`${price}[tax_behavior]`)).toBe('inclusive')
      expect(params.get('line_items[0][tax_rates][0]')).toBe('txr_test')
      expect(params.get('mode')).toBe('subscription')
      expect(params.get('locale')).toBe('zh')
    }
  })

  it('keeps manual renewals one-time, with mode-specific returns', () => {
    const input = { ...purchase, automaticRenewal: false, cycle: 'monthly' }
    const hosted = stripeSandboxParams({ ...input, variant: 'hosted' }, 'preview-token')!
    const elements = stripeSandboxParams({ ...input, variant: 'elements' }, 'preview-token')!
    expect(hosted.get('ui_mode')).toBe('hosted_page')
    expect(elements.get('ui_mode')).toBe('elements')
    expect(hosted.get('billing_address_collection')).toBeNull()
    expect(elements.get('billing_address_collection')).toBe('required')
    expect(hosted.get('success_url')).toBe(elements.get('return_url'))
    expect(hosted.get('cancel_url')).toBe(hosted.get('success_url'))
    expect(elements.get('success_url')).toBeNull()
    expect(hosted.get('mode')).toBe('payment')
    expect(hosted.get(`${price}[unit_amount]`)).toBe('581')
    expect(hosted.get(`${price}[recurring][interval]`)).toBeNull()
  })

  it('ignores client amounts and rejects unsupported checkout requests', () => {
    expect(stripeSandboxParams({ ...purchase, variant: 'hosted', amount: 1 }, 'token')?.get(`${price}[unit_amount]`)).toBe('6391')
    expect(stripeSandboxParams({ ...purchase, variant: 'hosted', plan: 'free' }, 'token')).toBeNull()
    expect(stripeSandboxParams({ ...purchase, variant: 'other' }, 'token')).toBeNull()
    expect(stripeSandboxParams({ ...purchase, variant: 'hosted', automaticRenewal: 'true' }, 'token')).toBeNull()
  })
})

describe('Stripe sandbox reconciliation', () => {
  const session = { id: 'cs_test_ABC', status: 'complete', payment_status: 'paid', livemode: false }

  it('uses the confirmed amount and a reference from the checkout session', () => {
    expect(stripeConfirmedCharge({ ...session, amount_total: 614, currency: 'usd', payment_intent: 'pi_123' }))
      .toMatchObject({ source: 'stripe', amount: 6.14, currency: 'USD', reference: 'pi_123' })
  })

  it('omits unsupported, unavailable or untrusted details', () => {
    expect(stripeConfirmedCharge({ ...session, livemode: true })).toBeUndefined()
    expect(stripeConfirmedCharge({ ...session, payment_status: 'unpaid' })).toBeUndefined()
    expect(stripeConfirmedCharge({ ...session, amount_total: 614, currency: 'eur' })?.amount).toBeUndefined()
    expect(stripeConfirmedCharge({ ...session, invoice: { id: 'in_123', hosted_invoice_url: 'https://invoice.stripe.com.example.com/i/123' } }))
      .toMatchObject({ reference: 'in_123', invoiceUrl: undefined })
    expect(stripeConfirmedCharge({ ...session, invoice: { id: 'in_123', hosted_invoice_url: 'https://invoice.stripe.com/i/123' } })?.invoiceUrl)
      .toBe('https://invoice.stripe.com/i/123')
  })
})
