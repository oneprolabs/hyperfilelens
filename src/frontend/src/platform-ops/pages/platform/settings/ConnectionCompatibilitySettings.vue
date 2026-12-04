<script setup lang="ts">
import { useI18n } from 'vue-i18n'

defineProps<{ modelValue: boolean; disabled?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [enabled: boolean] }>()
const { t } = useI18n()
</script>

<template>
  <div
    class="platform-settings__setting-row"
    data-testid="sts-compatibility"
  >
    <div class="platform-settings__setting-label">
      <label for="aliyun-sts-proxy-compatibility">
        {{ t('platformOps.settings.externalAccess.aliyunStsProxyCompatibility') }}
      </label>
    </div>
    <div class="platform-settings__setting-control">
      <el-switch
        id="aliyun-sts-proxy-compatibility"
        :model-value="modelValue"
        :disabled="disabled"
        :aria-label="t('platformOps.settings.externalAccess.aliyunStsProxyCompatibility')"
        @update:model-value="emit('update:modelValue', $event)"
      />
      <p class="platform-settings__hint">
        {{ t('platformOps.settings.externalAccess.aliyunStsProxyCompatibilityHint') }}
      </p>
    </div>
  </div>
</template>
