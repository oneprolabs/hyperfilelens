<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { formatBytes } from '../../lib/kopiaProgress'
import type { NodeLifecycleInfo } from '../../types/nodeLifecycle'

const props = defineProps<{ lifecycle: NodeLifecycleInfo }>()
const { t, locale } = useI18n()
const now = ref(Date.now())
let timer: ReturnType<typeof setInterval> | undefined

onMounted(() => {
  timer = setInterval(() => { now.value = Date.now() }, 5_000)
})
onUnmounted(() => clearInterval(timer))

const active = computed(() => !['completed', 'failed', 'queued'].includes(props.lifecycle.state))
const progress = computed(() => props.lifecycle.phase === 'sidecar_upgrade'
  ? props.lifecycle.sidecar_progress
  : undefined)
const stage = computed(() => {
  switch (progress.value?.phase) {
    case 'download':
      return progress.value.artifact === 'installer' ? 'gatewayPreparing' : 'gatewayDownloading'
    case 'reuse_image': return 'gatewayReusing'
    case 'load_image': return 'gatewayImporting'
    case 'install_script': return 'gatewayConfiguring'
    case 'sidecar_upgrade': return 'gatewayPreparing'
    default: return ''
  }
})
const download = computed(() => {
  const sample = progress.value
  if (sample?.phase !== 'download' || sample.artifact === 'installer') return null
  const bytes = sample.bytes_done ?? 0
  const total = sample.bytes_total ?? 0
  if (!Number.isFinite(bytes) || bytes <= 0 || !Number.isFinite(total) || total < bytes) return null
  return { bytes, total, rate: sample.bytes_per_second ?? 0 }
})

function duration(seconds: number) {
  if (!Number.isFinite(seconds) || seconds < 1) return ''
  if (seconds < 60) return t('nodeUpgradeProgress.secondsShort', { n: Math.floor(seconds) })
  if (seconds < 3600) return t('nodeUpgradeProgress.minutesShort', { n: Math.floor(seconds / 60) })
  return t('nodeUpgradeProgress.hoursMinutesShort', {
    h: Math.floor(seconds / 3600), m: Math.floor((seconds % 3600) / 60),
  })
}

const elapsed = computed(() => duration((now.value - Date.parse(props.lifecycle.started_at ?? '')) / 1000))
const updatedAt = computed(() => Date.parse(progress.value?.reported_at ?? ''))
const updated = computed(() => Number.isFinite(updatedAt.value)
  ? new Date(updatedAt.value).toLocaleTimeString(locale.value)
  : '')
const remaining = computed(() => {
  const sample = download.value
  // Samples older than the normal reporting/poll window cannot support an ETA.
  if (!sample || !(sample.rate > 0) || !Number.isFinite(sample.rate)
    || !(now.value - updatedAt.value >= 0 && now.value - updatedAt.value < 75_000)) return ''
  return duration(Math.ceil((sample.total - sample.bytes) / sample.rate))
})
</script>

<template>
  <div
    v-if="active && (stage || elapsed)"
    class="gateway-upgrade-progress"
  >
    <span v-if="stage">{{ t(`nodeUpgradeProgress.${stage}`) }}</span>
    <span v-if="lifecycle.sidecar_image_reused && stage !== 'gatewayReusing'">
      {{ t('nodeUpgradeProgress.gatewayImageReused') }}
    </span>
    <span v-if="download">{{ formatBytes(download.bytes) }} / {{ formatBytes(download.total) }}</span>
    <span v-if="remaining">{{ t('nodeUpgradeProgress.gatewayDownloadEta', { duration: remaining }) }}</span>
    <span v-if="elapsed">{{ t('nodeUpgradeProgress.elapsed', { duration: elapsed }) }}</span>
    <span v-if="updated">{{ t('nodeUpgradeProgress.gatewayLastProgress', { time: updated }) }}</span>
  </div>
</template>

<style scoped>
.gateway-upgrade-progress {
  display: grid;
  gap: 2px;
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.35;
  color: var(--el-text-color-secondary);
}
</style>
