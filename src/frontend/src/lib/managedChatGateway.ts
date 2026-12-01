/** Only an explicit pre-create routing failure allows a fresh assignment.
 * Quota refusals, transport errors and ordinary authorization failures do not.
 */
export function isManagedChatGatewayReselectionError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const value = error as { code?: string; errorCode?: string }
  return ['INSIGHT.CHAT_GATEWAY_RESELECT_REQUIRED', 'INSIGHT.DATA_GATEWAY_UNAVAILABLE']
    .includes(value.code || value.errorCode || '')
}
