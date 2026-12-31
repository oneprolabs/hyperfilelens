<script setup lang="ts">
import { Check, Copy } from 'lucide-vue-next'
import { onBeforeUnmount, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { copyTextToClipboard } from '../../lib/clipboard'

const { t } = useI18n()
const id = useId()
const guide = 'agentIntegration.usageGuide'
const activeTab = ref('install')
const prompts = ['help', 'recentBackups', 'firstBackup', 'allFeatures'] as const
const installSteps = ['generate', 'send', 'verify'] as const
const capabilities = ['checkBackups', 'configureBackups', 'restoreFiles'] as const
type PromptKey = typeof prompts[number]
const copyResult = ref<{ key: PromptKey, success: boolean }>()
let copyAttempt = 0
let copyResetTimer: ReturnType<typeof setTimeout> | undefined

async function copyPrompt(key: PromptKey) {
  resetCopyFeedback()
  const attempt = copyAttempt
  try {
    await copyTextToClipboard(t(`${guide}.prompts.${key}`))
    if (attempt !== copyAttempt) return
    copyResult.value = { key, success: true }
    copyResetTimer = setTimeout(resetCopyFeedback, 2_000)
  } catch {
    if (attempt === copyAttempt) copyResult.value = { key, success: false }
  }
}

function resetCopyFeedback() {
  copyAttempt++
  clearTimeout(copyResetTimer)
  copyResetTimer = undefined
  copyResult.value = undefined
}

onBeforeUnmount(resetCopyFeedback)
</script>

<template>
  <section
    class="integration-section agent-usage"
    :aria-labelledby="`${id}-title`"
  >
    <header class="integration-section-header">
      <h2 :id="`${id}-title`">
        {{ t(`${guide}.title`) }}
      </h2>
    </header>
    <div class="integration-section-body">
      <el-tabs
        v-model="activeTab"
        @tab-change="resetCopyFeedback"
      >
        <el-tab-pane
          name="install"
          :label="t(`${guide}.install.title`)"
        >
          <div class="agent-usage__install-section">
            <h3>{{ t(`${guide}.install.howTo`) }}</h3>
            <ol class="agent-usage__install-steps">
              <li
                v-for="step in installSteps"
                :key="step"
              >
                {{ t(`${guide}.install.steps.${step}`) }}
              </li>
            </ol>
          </div>
          <div class="agent-usage__install-section">
            <h3>{{ t(`${guide}.install.capabilitiesTitle`) }}</h3>
            <ul class="agent-usage__capabilities">
              <li
                v-for="capability in capabilities"
                :key="capability"
              >
                {{ t(`${guide}.install.capabilities.${capability}`) }}
              </li>
            </ul>
            <p class="agent-usage__availability">
              {{ t(`${guide}.install.availability`) }}
            </p>
          </div>
        </el-tab-pane>
        <el-tab-pane
          name="use"
          :label="t(`${guide}.use.title`)"
          lazy
        >
          <p class="agent-usage__intro">
            {{ t(`${guide}.use.description`) }}
          </p>
          <ul class="agent-usage__prompts">
            <li
              v-for="prompt in prompts"
              :key="prompt"
              class="agent-usage__prompt"
            >
              <strong class="agent-usage__prompt-title">{{ t(`${guide}.promptTitles.${prompt}`) }}</strong>
              <span
                :id="`${id}-${prompt}`"
                class="agent-usage__prompt-text"
              >{{ t(`${guide}.prompts.${prompt}`) }}</span>
              <el-button
                class="agent-usage__copy-button"
                size="small"
                :aria-describedby="`${id}-${prompt}`"
                @click="copyPrompt(prompt)"
              >
                <component
                  :is="copyResult?.key === prompt && copyResult.success ? Check : Copy"
                  :size="14"
                  aria-hidden="true"
                />
                <span
                  class="agent-usage__copy-label"
                  :data-copied-label="t('agentIntegration.copied')"
                >
                  <span>{{ t(copyResult?.key === prompt && copyResult.success ? 'agentIntegration.copied' : `${guide}.copy`) }}</span>
                </span>
              </el-button>
            </li>
          </ul>
        </el-tab-pane>
      </el-tabs>
      <p
        class="sr-only"
        role="status"
      >
        {{ copyResult?.success ? t(`${guide}.copied`) : '' }}
      </p>
      <p
        v-if="copyResult && !copyResult.success"
        class="agent-usage__copy-error"
        role="alert"
      >
        {{ t('agentIntegration.copyFailed') }}
      </p>
    </div>
  </section>
</template>

<style scoped>
.agent-usage {
  /* Keep the absolute .sr-only announcement inside the page's scroll container. */
  position: relative;
  min-width: 0;
  container-type: inline-size;
}
.agent-usage :deep(.el-tabs__header) { margin-block-end: 4px; }
.agent-usage :deep(.el-tabs__item) { padding-inline: 12px; }
.agent-usage :deep(.el-tabs__item:first-child) { padding-inline-start: 0; }
.agent-usage__install-section,
.agent-usage__intro,
.agent-usage__prompt {
  color: var(--el-text-color-regular);
  font-size: 13px;
  line-height: 1.55;
}
.agent-usage__install-section { padding-block: 8px; }
.agent-usage__install-section + .agent-usage__install-section { border-block-start: 1px solid var(--el-border-color-lighter); }
.agent-usage__install-section h3 {
  margin: 0 0 4px;
  color: var(--el-text-color-primary);
  font-size: 13px;
  font-weight: 600;
}
.agent-usage__install-steps,
.agent-usage__capabilities { margin: 0; padding-inline-start: 1.5em; }
.agent-usage__install-steps { list-style: decimal; }
.agent-usage__capabilities { list-style: disc; }
.agent-usage__availability { margin: 4px 0 0; font-size: 12px; }
.agent-usage__intro { margin: 0; padding-block: 8px; }
.agent-usage__prompts { margin: 0; padding: 0; list-style: none; }
.agent-usage__prompt {
  display: grid;
  grid-template-columns: minmax(8rem, 19%) minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px 12px;
  padding-block: 8px;
  border-block-start: 1px solid var(--el-border-color-lighter);
}
.agent-usage__prompt-title {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--el-text-color-primary);
  font-weight: 600;
}
.agent-usage__prompt-text {
  min-width: 0;
  padding: 5px 8px;
  border-radius: var(--el-border-radius-base);
  background: var(--el-fill-color-lighter);
  overflow-wrap: anywhere;
  user-select: text;
}
.agent-usage__copy-button { justify-self: end; }
.agent-usage__copy-button svg { margin-inline-end: 4px; }
.agent-usage__copy-label { display: inline-grid; place-items: center; }
.agent-usage__copy-label::before,
.agent-usage__copy-label > span { grid-area: 1 / 1; }
.agent-usage__copy-label::before { content: attr(data-copied-label); visibility: hidden; }
.agent-usage__copy-error { margin: 8px 0 0; color: var(--el-color-danger); }

@container (max-width: 34rem) {
  .agent-usage__prompt { grid-template-columns: minmax(0, 1fr) auto; row-gap: 4px; }
  .agent-usage__prompt-title { grid-column: 1 / -1; }
}

@container (max-width: 25rem) {
  .agent-usage :deep(.el-tabs__nav) { width: 100%; }
  .agent-usage :deep(.el-tabs__item),
  .agent-usage :deep(.el-tabs__item:first-child) {
    flex: 1 1 0;
    min-width: 0;
    padding-inline: 6px;
    white-space: normal;
    text-align: center;
    line-height: 1.2;
  }
}
</style>
