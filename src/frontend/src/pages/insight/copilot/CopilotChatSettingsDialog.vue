<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { BookOpenText, Code2, Info } from 'lucide-vue-next'
import '../../../components/backupSourceFlowActionDialog.css'
import { apiErrorMessage } from '../../../lib/api'
import {
  fetchCopilotChatDataFreshness,
  patchCopilotSessionExecution,
  setCopilotChatAutoUpdate,
  type LensAnalysisType,
  type LensChatDataFreshness,
  type LensSessionLink,
} from '../../../lib/lensApi'

const props = defineProps<{
  modelValue: boolean
  session: LensSessionLink | null
}>()

const emit = defineEmits<{
  'update:modelValue': [open: boolean]
  'execution-saved': [session: LensSessionLink]
  'data-settings-saved': [sessionId: number, knowledgeSourceId: number, update: LensChatDataFreshness]
}>()

const { t } = useI18n()
const analysisType = ref<LensAnalysisType>('knowledge_qa')
const initialAnalysisType = ref<LensAnalysisType>('knowledge_qa')
const enabled = ref(false)
const status = ref<LensChatDataFreshness | null>(null)
const loading = ref(false)
const saving = ref(false)
const executionError = ref('')
const dataError = ref('')
let revision = 0

const analysisTypeOptions = [
  {
    value: 'knowledge_qa',
    labelKey: 'insight.copilot.analysisTypeKnowledgeQa',
    hintKey: 'insight.copilot.analysisTypeKnowledgeQaHint',
    icon: BookOpenText,
  },
  {
    value: 'code_analysis',
    labelKey: 'insight.copilot.analysisTypeCodeAnalysis',
    hintKey: 'insight.copilot.analysisTypeCodeAnalysisHint',
    icon: Code2,
  },
] satisfies Array<{
  value: LensAnalysisType
  labelKey: string
  hintKey: string
  icon: typeof BookOpenText
}>

const hasDataSettings = computed(() => props.session?.knowledge_source != null)
const executionChanged = computed(() => analysisType.value !== initialAnalysisType.value)
const dataChanged = computed(() => (
  status.value != null
  && (enabled.value !== status.value.auto_update_enabled || Boolean(status.value.auto_update_error))
))
const hasChanges = computed(() => executionChanged.value || dataChanged.value)

function setInitialExecution(session: LensSessionLink | null) {
  const next = session?.analysis_type
    || (session?.selected_task === 'code_analysis' ? 'code_analysis' : 'knowledge_qa')
  analysisType.value = next
  initialAnalysisType.value = next
}

watch(() => [props.modelValue, props.session?.id] as const, async ([open, id]) => {
  const current = ++revision
  setInitialExecution(props.session)
  status.value = null
  enabled.value = false
  loading.value = false
  executionError.value = ''
  dataError.value = ''
  if (!open || id == null || !hasDataSettings.value) return

  loading.value = true
  try {
    const result = await fetchCopilotChatDataFreshness(id)
    if (current !== revision) return
    if (result) {
      enabled.value = result.auto_update_enabled
      status.value = result
    } else {
      dataError.value = t('errors.generic.loadFailed')
    }
  } catch (cause) {
    if (current === revision) dataError.value = apiErrorMessage(cause, t('errors.generic.loadFailed'))
  } finally {
    if (current === revision) loading.value = false
  }
}, { immediate: true })

onBeforeUnmount(() => { revision += 1 })

async function save() {
  const session = props.session
  if (!session || saving.value || !hasChanges.value) {
    if (!hasChanges.value) emit('update:modelValue', false)
    return
  }

  const current = revision
  saving.value = true
  executionError.value = ''
  dataError.value = ''
  let failed = false
  let saved = false

  if (executionChanged.value) {
    try {
      const updated = await patchCopilotSessionExecution(session.id, { analysis_type: analysisType.value })
      if (current !== revision) {
        saving.value = false
        return
      }
      initialAnalysisType.value = updated.analysis_type
        || (updated.selected_task === 'code_analysis' ? 'code_analysis' : analysisType.value)
      emit('execution-saved', updated)
      saved = true
    } catch (cause) {
      if (current !== revision) {
        saving.value = false
        return
      }
      executionError.value = apiErrorMessage(cause, t('insight.copilot.executionSettingsFailed'))
      failed = true
    }
  }

  if (dataChanged.value && status.value && session.knowledge_source != null) {
    try {
      const updated = await setCopilotChatAutoUpdate(session.id, enabled.value)
      if (current !== revision) {
        saving.value = false
        return
      }
      status.value = updated
      emit('data-settings-saved', session.id, session.knowledge_source, updated)
      saved = true
    } catch (cause) {
      if (current !== revision) {
        saving.value = false
        return
      }
      dataError.value = apiErrorMessage(cause, t('errors.generic.requestFailed'))
      failed = true
    }
  }

  if (!failed) {
    if (saved) ElMessage.success({ message: t('insight.copilot.chatSettingsSaved'), grouping: true })
    emit('update:modelValue', false)
  }
  saving.value = false
}
</script>

<template>
  <ElDialog
    :model-value="modelValue"
    class="hfl-flow-action-dialog hfl-flow-action-dialog--form copilot-chat-settings-dialog"
    :title="t('insight.copilot.chatSettingsTitle')"
    width="min(720px, calc(100vw - 32px))"
    align-center
    append-to-body
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="copilot-chat-settings">
      <section class="copilot-chat-settings__section">
        <fieldset class="copilot-chat-settings__fieldset">
          <legend>{{ t('insight.copilot.analysisTypeLabel') }}</legend>
          <div class="copilot-chat-settings__options">
            <label
              v-for="option in analysisTypeOptions"
              :key="option.value"
              class="copilot-chat-settings__option"
              :class="{ 'is-selected': analysisType === option.value }"
            >
              <input
                v-model="analysisType"
                class="copilot-chat-settings__input"
                type="radio"
                name="chat-analysis-type"
                :value="option.value"
                :disabled="saving"
              >
              <span class="copilot-chat-settings__option-icon">
                <component
                  :is="option.icon"
                  :size="18"
                  aria-hidden="true"
                />
              </span>
              <span class="copilot-chat-settings__option-copy">
                <strong>{{ t(option.labelKey) }}</strong>
                <small>{{ t(option.hintKey) }}</small>
              </span>
              <span
                class="copilot-chat-settings__radio"
                aria-hidden="true"
              >
                <span />
              </span>
            </label>
          </div>
        </fieldset>
        <div
          v-if="executionError"
          class="copilot-chat-settings__error"
          role="alert"
        >
          {{ executionError }}
        </div>
      </section>

      <section
        v-if="hasDataSettings"
        v-loading="loading"
        class="copilot-chat-settings__section copilot-chat-settings__section--data"
      >
        <div class="copilot-chat-settings__switch-row">
          <div>
            <strong>{{ t('insight.copilot.autoUpdateLabel') }}</strong>
            <p>{{ t('insight.copilot.autoUpdateSettingsHint') }}</p>
          </div>
          <ElSwitch
            id="chat-auto-update-setting"
            v-model="enabled"
            :aria-label="t('insight.copilot.autoUpdateLabel')"
            :disabled="!status || loading || saving"
          />
        </div>
        <p
          v-if="status && status.shared_chat_count > 1"
          class="copilot-chat-settings__hint"
        >
          {{ t('insight.copilot.dataUpdateScope', { count: status.shared_chat_count }) }}
        </p>
        <div
          v-if="dataError || status?.auto_update_error"
          class="copilot-chat-settings__error"
          role="alert"
        >
          {{ dataError || status?.auto_update_error }}
        </div>
      </section>

      <div class="copilot-chat-settings__note">
        <Info
          :size="16"
          aria-hidden="true"
        />
        <p>{{ t('insight.copilot.executionSettingsApplyHint') }}</p>
      </div>
    </div>
    <template #footer>
      <ElButton
        :disabled="saving"
        @click="emit('update:modelValue', false)"
      >
        {{ t('insight.copilot.btnCancel') }}
      </ElButton>
      <ElButton
        type="primary"
        :loading="saving"
        :disabled="loading || !hasChanges"
        @click="save"
      >
        {{ t('insight.copilot.btnSave') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.copilot-chat-settings { display: grid; gap: 20px; }
.copilot-chat-settings__section { display: grid; gap: 14px; }
.copilot-chat-settings__section + .copilot-chat-settings__section { padding-top: 20px; border-top: 1px solid var(--color-border-light); }
.copilot-chat-settings__fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
.copilot-chat-settings__fieldset legend { margin-bottom: 10px; color: var(--color-text-primary); font-size: 13px; font-weight: 600; }
.copilot-chat-settings__options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.copilot-chat-settings__option { position: relative; display: grid; grid-template-columns: 36px minmax(0, 1fr) 18px; gap: 12px; align-items: center; min-height: 80px; box-sizing: border-box; padding: 12px 14px; border: 1px solid var(--color-border); border-radius: 10px; background: var(--color-card-bg); cursor: pointer; transition: border-color .16s ease, background-color .16s ease, box-shadow .16s ease; }
.copilot-chat-settings__input { position: absolute; width: 1px; height: 1px; overflow: hidden; margin: -1px; padding: 0; border: 0; clip: rect(0 0 0 0); clip-path: inset(50%); white-space: nowrap; }
.copilot-chat-settings__option:hover { border-color: color-mix(in srgb, var(--color-primary) 48%, var(--color-border)); background: color-mix(in srgb, var(--color-primary) 3%, var(--color-card-bg)); }
.copilot-chat-settings__option:focus-within { outline: 2px solid color-mix(in srgb, var(--color-primary) 32%, transparent); outline-offset: 2px; }
.copilot-chat-settings__option.is-selected { border-color: var(--color-primary); background: color-mix(in srgb, var(--color-primary) 6%, var(--color-card-bg)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--color-primary) 12%, transparent); }
.copilot-chat-settings__option-icon { display: inline-flex; width: 36px; height: 36px; align-items: center; justify-content: center; border-radius: 9px; background: color-mix(in srgb, var(--color-primary) 10%, var(--color-card-bg)); color: var(--color-primary); }
.copilot-chat-settings__option-copy { display: grid; min-width: 0; gap: 4px; }
.copilot-chat-settings__option-copy strong { color: var(--color-text-title); font-size: 14px; font-weight: 600; line-height: 1.4; }
.copilot-chat-settings__option-copy small { color: var(--color-text-secondary); font-size: 12px; line-height: 1.5; }
.copilot-chat-settings__radio { display: inline-flex; width: 16px; height: 16px; align-items: center; justify-content: center; border: 1.5px solid var(--color-text-tertiary); border-radius: 50%; background: var(--color-card-bg); transition: border-color .16s ease, box-shadow .16s ease; }
.copilot-chat-settings__radio span { width: 8px; height: 8px; border-radius: 50%; background: transparent; }
.copilot-chat-settings__option.is-selected .copilot-chat-settings__radio { border-color: var(--color-primary); box-shadow: 0 0 0 2px color-mix(in srgb, var(--color-primary) 10%, transparent); }
.copilot-chat-settings__option.is-selected .copilot-chat-settings__radio span { background: var(--color-primary); }
.copilot-chat-settings__switch-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.copilot-chat-settings__switch-row strong { color: var(--color-text-title); font-size: 13px; font-weight: 600; }
.copilot-chat-settings__switch-row p,.copilot-chat-settings__hint { margin: 6px 0 0; color: var(--color-text-secondary); font-size: 12px; line-height: 1.5; }
.copilot-chat-settings__hint { margin-top: 0; }
.copilot-chat-settings__note { display: flex; gap: 8px; align-items: flex-start; margin: 0; padding: 10px 12px; border-radius: 8px; background: color-mix(in srgb, var(--color-primary) 4%, var(--color-card-bg)); color: var(--color-text-secondary); font-size: 12px; line-height: 1.5; }
.copilot-chat-settings__note svg { flex: 0 0 auto; margin-top: 1px; color: var(--color-primary); }
.copilot-chat-settings__note p { margin: 0; }
.copilot-chat-settings__error { padding: 9px 10px; border-radius: 8px; background: var(--color-error-light); color: var(--color-error-text); font-size: 12px; line-height: 1.5; }

@media (max-width: 480px) {
  .copilot-chat-settings__options { grid-template-columns: 1fr; }
  .copilot-chat-settings__option { grid-template-columns: 32px minmax(0, 1fr) 18px; gap: 10px; padding: 12px; }
  .copilot-chat-settings__option-icon { width: 32px; height: 32px; }
}
</style>
