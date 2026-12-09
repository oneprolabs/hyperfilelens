<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ApiError } from '../../lib/api'
import { canUseIntegrationEnrollment, issueKeyEnrollment, revealIntegrationKey, type KeyEnrollment } from '../../lib/agentIntegrationApi'
import { copyTextToClipboard } from '../../lib/clipboard'

const props = defineProps<{ keyId?: string; enrollment?: boolean; compatibilityOrigin?: string }>()
const emit = defineEmits<{ close: []; authorized: [keyId: string, grant: KeyEnrollment] }>()
const { t } = useI18n()
const secure = computed(() => window.location.protocol === 'https:' && (window.isSecureContext
  || (props.enrollment && canUseIntegrationEnrollment(props.compatibilityOrigin))))
const value = ref('')
const password = ref('')
const error = ref('')
const copied = ref(false)
const busy = ref(false)
let controller: AbortController | undefined
const verificationErrors: Record<string, string> = {
  'INTEGRATION.REVEAL_PASSWORD_INVALID': 'revealPasswordInvalid',
  'INTEGRATION.REVEAL_PASSWORD_REQUIRED': 'revealPasswordRequired',
  'INTEGRATION.REVEAL_PASSWORD_UNAVAILABLE': 'revealPasswordUnavailable',
}

function reset() {
  controller?.abort()
  controller = undefined
  value.value = ''
  password.value = ''
  error.value = ''
  copied.value = false
  busy.value = false
}
watch(() => props.keyId, reset, { flush: 'sync' })
onBeforeUnmount(reset)

async function reveal() {
  if (!props.keyId || busy.value || !secure.value || !password.value || value.value) return
  const request = new AbortController()
  controller = request
  busy.value = true
  error.value = ''
  try {
    const keyId = props.keyId
    const currentPassword = password.value
    password.value = ''
    if (props.enrollment) {
      const grant = await issueKeyEnrollment(keyId, request.signal,
        ...(props.compatibilityOrigin ? [props.compatibilityOrigin] : []))
      if (!request.signal.aborted) {
        emit('authorized', keyId, grant)
        close()
      }
    } else {
      const secret = await revealIntegrationKey(keyId, currentPassword, request.signal)
      if (!request.signal.aborted) value.value = secret
    }
  } catch (failure) {
    if (!request.signal.aborted) {
      const failureDetails = failure as Partial<ApiError> | null
      const message = failureDetails?.status === 429
        ? (props.enrollment ? 'enrollmentRateLimited' : 'revealRateLimited')
        : (verificationErrors[failureDetails?.errorCode ?? ''] ?? (props.enrollment ? 'enrollmentFailed' : 'revealFailed'))
      error.value = t(`agentIntegration.${message}`)
    }
  } finally {
    if (controller === request) busy.value = false
  }
}

async function copy() {
  if (!value.value) return
  const request = controller
  try {
    await copyTextToClipboard(value.value)
    if (controller === request) copied.value = true
  } catch {
    if (controller === request) error.value = t('agentIntegration.copyFailed')
  }
}

function close() {
  reset()
  emit('close')
}
</script>

<template>
  <el-dialog
    :model-value="Boolean(keyId)"
    :title="t(enrollment ? 'agentIntegration.enrollmentVerifyTitle' : 'agentIntegration.reveal')"
    width="min(520px, 94vw)"
    destroy-on-close
    @update:model-value="!$event && close()"
  >
    <el-alert
      :title="t(enrollment ? 'agentIntegration.enrollmentVerifyHint' : 'agentIntegration.revealHint')"
      type="warning"
      :closable="false"
      show-icon
    />
    <p
      v-if="error || !secure"
      id="integration-key-reveal-error"
      role="alert"
    >
      {{ error || t('agentIntegration.https') }}
    </p>
    <form
      v-if="!value && secure"
      id="integration-key-reveal-form"
      class="key-verification"
      @submit.prevent="reveal"
    >
      <label for="integration-key-reveal-password">{{ t('agentIntegration.revealPassword') }}</label>
      <el-input
        id="integration-key-reveal-password"
        v-model="password"
        class="key-verification-password"
        type="password"
        autocomplete="current-password"
        maxlength="4096"
        :disabled="busy"
        :aria-describedby="error ? 'integration-key-reveal-error' : undefined"
      />
    </form>
    <code
      v-if="value"
      class="key-value"
    >{{ value }}</code>
    <template #footer>
      <el-button @click="close">
        {{ t('common.close') }}
      </el-button>
      <el-button
        v-if="value"
        type="primary"
        @click="copy"
      >
        {{ t(copied ? 'agentIntegration.copied' : 'agentIntegration.copyKey') }}
      </el-button>
      <el-button
        v-else
        type="primary"
        native-type="submit"
        form="integration-key-reveal-form"
        :disabled="!secure || !password || busy"
        :loading="busy"
      >
        {{ t(enrollment ? 'agentIntegration.generate' : 'agentIntegration.reveal') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.key-verification { display: grid; gap: 6px; margin-block-start: 12px; }
/* Match the outer input surface without suppressing password-manager autofill. */
.key-verification-password :deep(.el-input__inner:is(:autofill, :-webkit-autofill)) {
  box-shadow: 0 0 0 1000px var(--el-input-bg-color, var(--el-fill-color-blank)) inset;
  -webkit-text-fill-color: var(--el-input-text-color, var(--el-text-color-regular));
  caret-color: var(--el-input-text-color, var(--el-text-color-regular));
}
.key-verification-password.is-disabled :deep(.el-input__inner:is(:autofill, :-webkit-autofill)) {
  box-shadow: 0 0 0 1000px var(--el-disabled-bg-color) inset;
  -webkit-text-fill-color: var(--el-disabled-text-color);
}
.key-value { display: block; margin-block-start: 12px; overflow-wrap: anywhere; user-select: text; }
</style>
