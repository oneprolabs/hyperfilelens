<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Composer } from 'vue-i18n'
import { copyTextToClipboard } from '../lib/clipboard'
import { PLATFORM_SUPPORT_EMAIL as email } from '../lib/platformSupport'

const props = defineProps<{
  composer: Composer
  order?: { order: string; plan: string; amount: string; status: string }
}>()
const { t } = props.composer
const content = ref<HTMLElement>()
const feedback = ref<{ field: string; failed: boolean }>()
const subject = computed(() => props.order ? t('billingSupportSubject', props.order) : t('billingSupportGeneralSubject'))
const body = computed(() => props.order ? t('billingSupportBody', props.order) : '')
const mailto = computed(() => {
  const draft = `mailto:${email}?subject=${encodeURIComponent(subject.value)}`
  return body.value ? `${draft}&body=${encodeURIComponent(body.value.replace(/\n/g, '\r\n'))}` : draft
})

async function copy(text: string, field: string) {
  try {
    await copyTextToClipboard(text, content.value)
    feedback.value = { field, failed: false }
  } catch {
    feedback.value = { field, failed: true }
    if (text === body.value) content.value?.querySelector('details')?.setAttribute('open', '')
  }
}
</script>

<template>
  <div ref="content" class="bc-billing-support-fields">
    <p>{{ t('billingSupportIntro') }}</p>
    <div class="bc-billing-support-contact">
      <span class="bc-billing-support-value">{{ email }}</span>
      <button type="button" class="btn" @click="copy(email, 'billingSupportEmail')">{{ t('copyBillingSupportEmail') }}</button>
    </div>
    <p v-if="order" class="bc-billing-support-note">{{ t('billingSupportDraftIncludesOrder', { order: order.order }) }}</p>
    <p v-else class="bc-billing-support-note">{{ t('billingSupportOrderHint') }}</p>
    <details v-if="order">
      <summary>{{ t('billingSupportPreviewBody') }}</summary>
      <p class="bc-billing-support-value is-template">{{ body }}</p>
    </details>
    <p class="bc-billing-support-note">{{ t('billingSupportSafety') }}</p>
    <p role="status" class="bc-billing-support-feedback" :class="{ 'is-error': feedback?.failed }">{{ feedback ? t(feedback.failed ? 'billingSupportCopyFailed' : 'billingSupportCopied', { field: t(feedback.field) }) : '' }}</p>
    <div class="bc-page-actions bc-billing-support-actions">
      <button v-if="order" type="button" class="btn" @click="copy(body, 'billingSupportBodyLabel')">{{ t('copyBillingSupportBody') }}</button>
      <a class="btn primary" :href="mailto">{{ t('billingSupportCompose') }}</a>
    </div>
  </div>
</template>

<style scoped>
.bc-billing-support-fields > p { margin: 0; }
.bc-billing-support-contact {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.bc-billing-support-contact .bc-billing-support-value { min-width: 0; font-weight: 600; }
.bc-billing-support-note { color: var(--muted); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.bc-billing-support-fields .bc-billing-support-actions { margin: 0; padding-block-start: 12px; }
.bc-billing-support-feedback:empty { position: absolute; }
.bc-billing-support-fields summary { cursor: pointer; width: fit-content; color: var(--muted); }
</style>
