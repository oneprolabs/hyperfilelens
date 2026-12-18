<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

const { t } = useI18n()
const route = useRoute()
const copy = computed(() => {
  if (route.query.status === 'received') return { title: 'resultReceived', detail: 'resultReturnToChat' }
  if (route.query.status === 'cancelled') return { title: 'resultCancelled', detail: 'resultCancelledHint' }
  return { title: 'resultUnknown', detail: 'resultReturnToChat' }
})
</script>

<template>
  <main class="desktop-result" aria-labelledby="desktop-result-title">
    <p class="desktop-result-brand">HyperFileLens</p>
    <h1 id="desktop-result-title">{{ t(`desktopOAuth.${copy.title}`) }}</h1>
    <p>{{ t(`desktopOAuth.${copy.detail}`) }}</p>
    <p class="desktop-result-hint">{{ t('desktopOAuth.resultCloseTab') }}</p>
  </main>
</template>

<style scoped>
.desktop-result { max-width: 40rem; margin: 12vh auto 2rem; padding: 2rem; border: 1px solid var(--el-border-color); border-radius: 12px; }
.desktop-result-brand { color: var(--el-color-primary); font-size: .875rem; font-weight: 600; }
h1 { margin: .75rem 0 1rem; font-size: 1.5rem; font-weight: 600; }
p { margin: .75rem 0; line-height: 1.6; }
.desktop-result-hint { color: var(--el-text-color-secondary); }
</style>
