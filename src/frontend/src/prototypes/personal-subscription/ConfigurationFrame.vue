<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { resolveOrganizationPreviewPage, type OrganizationPreviewPage, type OrganizationPreviewRole } from './organizationConfiguration'

const props = defineProps<{ page: OrganizationPreviewPage; role: OrganizationPreviewRole; language: string; title: string }>()
const emit = defineEmits<{ navigate: [page: OrganizationPreviewPage] }>()
const frame = ref<HTMLIFrameElement>()
const query = new URLSearchParams({ role: props.role, lang: props.language })
const source = `./personal-subscription-configuration.html?${query}#${props.page}`

function navigateFrame() {
  frame.value?.contentWindow?.postMessage({ type: 'preview-configuration-navigate', path: props.page }, location.origin)
}

function onRoute(event: MessageEvent) {
  if (event.origin !== location.origin || event.source !== frame.value?.contentWindow || event.data?.type !== 'preview-configuration-route') return
  const path = event.data.path
  if (typeof path === 'string' && path !== props.page) {
    const page = resolveOrganizationPreviewPage(path, props.role)
    if (page === path) emit('navigate', page)
  }
}

watch(() => props.page, navigateFrame)
onMounted(() => window.addEventListener('message', onRoute))
onUnmounted(() => window.removeEventListener('message', onRoute))
</script>

<template>
  <iframe ref="frame" class="bc-configuration-frame" :src="source" :title="title" @load="navigateFrame" />
</template>
