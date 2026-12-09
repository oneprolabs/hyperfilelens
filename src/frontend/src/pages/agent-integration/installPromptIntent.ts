import { readonly, shallowRef } from 'vue'

// Issuing a code replaces the outstanding code for this key. Only an explicit
// row action may request this handoff; an ordinary URL or reload must not do it.
interface InstallPromptIntent {
  keyId: string
  organization: string | undefined
}

const pending = shallowRef<InstallPromptIntent>()
export const pendingInstallPrompt = readonly(pending)

export function requestInstallPrompt(keyId: string, organization: string | undefined) {
  pending.value = { keyId, organization }
}

export function takeInstallPrompt(keyId: unknown) {
  const intent = pending.value
  if (!intent || intent.keyId !== keyId) return
  pending.value = undefined
  return intent
}
