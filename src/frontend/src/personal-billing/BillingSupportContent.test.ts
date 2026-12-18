// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import BillingSupportContent from './BillingSupportContent.vue'
import { PLATFORM_SUPPORT_EMAIL } from '../lib/platformSupport'

describe('BillingSupportContent', () => {
  it('uses the billing-only support address without changing general support', () => {
    const composer = { t: (key: string) => key } as never
    const wrapper = mount(BillingSupportContent, {
      props: { composer, order: { order: 'order-1', plan: 'Plus', amount: '$5.99', status: 'Paid' } },
    })

    expect(wrapper.text()).toContain('enquiry@oneprocloud.com')
    expect(wrapper.get('a.primary').attributes('href')).toContain('mailto:enquiry@oneprocloud.com?')
    expect(PLATFORM_SUPPORT_EMAIL).toBe('oneprolabs@oneprocloud.com')
  })
})
