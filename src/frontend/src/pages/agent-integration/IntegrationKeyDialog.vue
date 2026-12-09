<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { currentUser } from '../../composables/useAuth'
import { canUseIntegrationEnrollment, createIntegrationKey, finiteKeyLifetimes, INTEGRATION_KEY_LIMIT_REACHED, type IntegrationKey, type IntegrationKeyQuota, type KeyLifetime } from '../../lib/agentIntegrationApi'

const props = defineProps<{ modelValue: boolean; compatibilityOrigin?: string }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; created: [IntegrationKey]; quotaReached: [IntegrationKeyQuota] }>()
const { t } = useI18n()
const name = ref('')
const lifetime = ref<KeyLifetime | 'custom'>(1)
const customExpiry = ref<Date>()
const invalidCustomExpiry = computed(() => lifetime.value === 'custom' && !isFutureExpiry(customExpiry.value))
const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone
// Keep the calendar footer reachable even when neither side of the field has enough room.
const expiryPopperOptions = {
  modifiers: [{ name: 'preventOverflow', options: { altAxis: true, tether: false, padding: 8 } }],
}
const result = ref<IntegrationKey>()
const busy = ref(false)
const error = ref('')
let generation = 0
const secure = computed(() => canUseIntegrationEnrollment(props.compatibilityOrigin))

function reset() {
  generation++
  result.value = undefined
  name.value = ''
  lifetime.value = 1
  customExpiry.value = undefined
  error.value = ''
}
watch(() => props.modelValue, (open) => { if (!open) reset() }, { flush: 'sync' })
watch(() => currentUser.value?.access_profile?.org_key, () => {
  reset()
  emit('update:modelValue', false)
}, { flush: 'sync' })

function isFutureExpiry(date: Date | undefined): date is Date {
  return date instanceof Date && date.getTime() > Date.now()
}

function isPastDay(date: Date) {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return date < today
}

async function create() {
  if (!secure.value || busy.value || !name.value.trim()) return
  const isCustom = lifetime.value === 'custom'
  const deadline = customExpiry.value
  const expiry = lifetime.value === 'custom'
    ? (isFutureExpiry(deadline) ? { expiresAt: deadline.toISOString() } : undefined)
    : lifetime.value
  if (expiry === undefined) {
    error.value = t('agentIntegration.customExpiryInvalid')
    return
  }
  const current = generation
  busy.value = true
  error.value = ''
  try {
    const created = await createIntegrationKey(name.value.trim(), expiry, ...(props.compatibilityOrigin ? [props.compatibilityOrigin] : []))
    if (current !== generation || !props.modelValue) return
    result.value = created
    emit('created', created)
  } catch (failure) {
    if (current === generation) {
      const response = failure as { code?: string; status?: number; meta?: IntegrationKeyQuota; fields?: Record<string, string[]> } | null
      if (response?.code === INTEGRATION_KEY_LIMIT_REACHED) {
        error.value = t('agentIntegration.quotaReached')
        const quota = response.meta
        if (quota && Number.isSafeInteger(quota.used) && Number.isSafeInteger(quota.limit)) emit('quotaReached', quota)
      } else if (isCustom && (response?.fields?.expires_at || response?.fields?.expiresAt)) {
        error.value = t('agentIntegration.customExpiryInvalid')
      } else {
        error.value = t(response?.status === 503 ? 'agentIntegration.storageUnavailable' : 'agentIntegration.createFailed')
      }
    }
  } finally {
    busy.value = false
  }
}

</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="t(result ? 'agentIntegration.created' : 'agentIntegration.create')"
    width="min(520px, 94vw)"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      :closable="false"
    />
    <form
      v-if="!result"
      id="integration-key-form"
      class="key-form"
      @submit.prevent="create"
    >
      <label for="integration-key-name">{{ t('agentIntegration.name') }}</label>
      <el-input
        id="integration-key-name"
        v-model="name"
        maxlength="100"
        autocomplete="off"
      />
      <label for="integration-key-lifetime">{{ t('agentIntegration.lifetime') }}</label>
      <el-select
        id="integration-key-lifetime"
        v-model="lifetime"
      >
        <el-option
          v-for="months in [...finiteKeyLifetimes, 0]"
          :key="months"
          :value="months"
          :label="t(`agentIntegration.lifetimes.m${months}`)"
        />
        <el-option
          value="custom"
          :label="t('agentIntegration.customLifetime')"
        />
      </el-select>
      <template v-if="lifetime === 'custom'">
        <label for="integration-key-expiry">{{ t('agentIntegration.customExpiryLabel') }}</label>
        <el-date-picker
          id="integration-key-expiry"
          v-model="customExpiry"
          class="key-expiry-picker"
          type="datetime"
          popper-class="integration-key-expiry-popper"
          placement="bottom-start"
          :fallback-placements="['top-start']"
          :popper-options="expiryPopperOptions"
          format="YYYY-MM-DD HH:mm:ss"
          :placeholder="t('agentIntegration.customExpiryLabel')"
          :disabled-date="isPastDay"
          aria-describedby="integration-key-expiry-zone"
        />
        <p
          id="integration-key-expiry-zone"
          class="key-expiry-hint"
        >
          {{ t('agentIntegration.customExpiryZone', { timeZone }) }}
        </p>
        <p
          v-if="customExpiry && invalidCustomExpiry && !error"
          class="key-expiry-error"
          role="alert"
        >
          {{ t('agentIntegration.customExpiryInvalid') }}
        </p>
      </template>
      <el-alert
        v-if="lifetime === 0"
        :title="t('agentIntegration.noExpiryWarning')"
        type="warning"
        :closable="false"
        show-icon
      />
      <p
        v-if="!secure"
        role="alert"
      >
        {{ t('agentIntegration.https') }}
      </p>
    </form>
    <div
      v-else
      class="key-form"
    >
      <p>{{ t('agentIntegration.keyStored') }}</p>
      <p>{{ t('agentIntegration.name') }}: {{ result.name }}</p>
      <p>{{ t('agentIntegration.expires') }}: {{ result.expires_at ? new Date(result.expires_at).toLocaleString() : t('agentIntegration.lifetimes.m0') }}</p>
    </div>
    <template #footer>
      <el-button
        v-if="result"
        type="primary"
        @click="emit('update:modelValue', false)"
      >
        {{ t('common.close') }}
      </el-button>
      <template v-else>
        <el-button @click="emit('update:modelValue', false)">
          {{ t('common.cancel') }}
        </el-button>
        <el-button
          type="primary"
          native-type="submit"
          form="integration-key-form"
          :loading="busy"
          :disabled="!secure || !name.trim() || invalidCustomExpiry"
        >
          {{ t('agentIntegration.create') }}
        </el-button>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
.key-form { display: grid; gap: 10px; }
.key-form p { margin: 0; }
.key-form :deep(.key-expiry-picker) { width: 100%; }
.key-expiry-hint { color: var(--el-text-color-secondary); font-size: 12px; }
.key-expiry-error { color: var(--el-color-danger); }
</style>
