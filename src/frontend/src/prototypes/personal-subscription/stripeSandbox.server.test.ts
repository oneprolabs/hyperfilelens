import { describe, expect, it } from 'vitest'
import { stripeSandboxParams } from './stripeSandbox.server'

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
