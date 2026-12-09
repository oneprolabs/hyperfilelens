<script setup lang="ts">
import { Check, Copy } from 'lucide-vue-next'
import { ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { copyTextToClipboard } from '../../lib/clipboard'

const { t } = useI18n()
const id = useId()
const guide = 'agentIntegration.usageGuide'
const topics = [
  { id: 'setup', prompts: ['install', 'connect'] },
  { id: 'access', prompts: ['verify', 'scope'] },
  { id: 'backups', prompts: ['runConfigured', 'configuredPaths', 'editPaths', 'recent', 'successful'] },
  { id: 'troubleshoot', prompts: ['failed', 'cannotConnect'] },
  { id: 'onboarding', prompts: ['newHost', 'configure'] },
  { id: 'restore', prompts: ['restoreOnce', 'restorePlan'] },
  { id: 'rules', prompts: ['editPolicy', 'editFilter'] },
] as const
const activeTopic = ref<string>(topics[0].id)
const copyResult = ref<{ key: string, success: boolean }>()
let copyAttempt = 0

async function copyExample(key: string) {
  const attempt = ++copyAttempt
  copyResult.value = undefined
  try {
    await copyTextToClipboard(t(`${guide}.prompts.${key}`))
    if (attempt === copyAttempt) copyResult.value = { key, success: true }
  } catch {
    if (attempt === copyAttempt) copyResult.value = { key, success: false }
  }
}

function resetCopyFeedback() {
  copyAttempt++
  copyResult.value = undefined
}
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
        v-model="activeTopic"
        @tab-change="resetCopyFeedback"
      >
        <el-tab-pane
          v-for="topic in topics"
          :key="topic.id"
          :name="topic.id"
          :label="t(`${guide}.topics.${topic.id}.title`)"
          lazy
        >
          <ul class="agent-usage__prompts">
            <li
              v-for="prompt in topic.prompts"
              :key="prompt"
              class="agent-usage__prompt"
            >
              <span :id="`${id}-${prompt}`">{{ t(`${guide}.prompts.${prompt}`) }}</span>
              <el-button
                size="small"
                :aria-describedby="`${id}-${prompt}`"
                @click="copyExample(prompt)"
              >
                <component
                  :is="copyResult?.key === prompt && copyResult.success ? Check : Copy"
                  :size="14"
                  aria-hidden="true"
                />
                <span>{{ t(copyResult?.key === prompt && copyResult.success ? 'agentIntegration.copied' : `${guide}.copy`) }}</span>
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
.agent-usage { min-width: 0; }
.agent-usage__prompts { margin: 0; padding: 0; list-style: none; }
.agent-usage :deep(.el-tabs__header) { margin-block-end: 4px; }
.agent-usage :deep(.el-tabs__item) { padding-inline: 12px; }
.agent-usage :deep(.el-tabs__item:first-child) { padding-inline-start: 0; }
.agent-usage__prompt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 8px 0;
  color: var(--el-text-color-regular);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.agent-usage__prompt + .agent-usage__prompt { border-block-start: 1px solid var(--el-border-color-lighter); }
.agent-usage__prompt .el-button { flex: none; }
.agent-usage__prompt .el-button svg { margin-inline-end: 4px; }
.agent-usage__copy-error { margin: 8px 0 0; color: var(--el-color-danger); }
</style>
