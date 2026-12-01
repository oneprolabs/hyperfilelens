import { describe, expect, it } from 'vitest'
import { isManagedChatGatewayReselectionError } from './managedChatGateway'

describe('managed Chat reselection boundary', () => {
  it.each(['code', 'errorCode'])('recognizes the explicit %s contract', key => {
    expect(isManagedChatGatewayReselectionError({
      [key]: 'INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED', status: 409,
    })).toBe(true)
    expect(isManagedChatGatewayReselectionError({
      [key]: 'INSIGHT.DATA_GATEWAY_UNAVAILABLE',
    })).toBe(true)
  })

  it.each([
    null, 'Gateway offline', { status: 409 },
    { status: 403, code: 'AUTH.FORBIDDEN' },
    { status: 400, code: 'SUBSCRIPTION.QUOTA_EXCEEDED' },
    { status: 503, code: 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE' },
    { status: 0, code: 'NETWORK.UNAVAILABLE' },
    { status: 500, message: 'HFL Gateway Agent is offline or not routable.' },
  ])('does not route around other failures: %j', error => {
    expect(isManagedChatGatewayReselectionError(error)).toBe(false)
  })
})
