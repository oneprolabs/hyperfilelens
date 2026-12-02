<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Info, AlertTriangle, Unlink } from 'lucide-vue-next'
import type { TargetRepositoryHealth, TargetRepositoryItem } from './TargetRepositoryPicker.vue'

const props = withDefaults(defineProps<{
  target: TargetRepositoryItem
  hideCapacity?: boolean
  personalPresentation?: boolean
}>(), {
  hideCapacity: false,
  personalPresentation: false,
})

const { n, t } = useI18n()

function repoTypeLabel(type: string): string {
  if (type === 'S3') return t('protection.backupsPage.repoTypeS3')
  if (type === 'NAS') return 'NAS'
  if (type === 'PROXY_FS') return t('protection.backupsPage.repoTypeProxyFs')
  return type || t('protection.backupsPage.targetPickerUnknown')
}

function resolveHealth(target: TargetRepositoryItem): TargetRepositoryHealth {
  if (target.health) return target.health
  return target.status ?? 'unverified'
}

function healthLabel(health: TargetRepositoryHealth): string {
  if (health === 'online') return t('protection.backupsPage.targetHealthOnline')
  if (health === 'offline') return t('protection.backupsPage.targetHealthOffline')
  if (health === 'unverified') return t('protection.backupsPage.targetHealthUnverified')
  return t('protection.backupsPage.targetPickerUnknown')
}

function healthTagType(health: TargetRepositoryHealth): 'success' | 'warning' | 'danger' | 'info' {
  if (health === 'online') return 'success'
  if (health === 'offline') return 'danger'
  if (health === 'unverified') return 'warning'
  return 'info'
}

function nasProtocolLabel(protocol?: string | null): string {
  if (!protocol) return ''
  if (protocol === 'nfs') return 'NFS'
  if (protocol === 'smb') return 'SMB'
  return protocol.toUpperCase()
}

function isBoundToProxy(target: TargetRepositoryItem): boolean {
  return target.bindNodeType === 'proxy' && !!target.bindNodeId
}

function bindNodeLabel(target: TargetRepositoryItem): string {
  if (isBoundToProxy(target)) {
    const name = target.bindNodeName || String(target.bindNodeId)
    const ip = target.bindNodeIp
    return ip ? `${name} (${ip})` : name
  }
  return t('protection.backupsPage.targetDetailBindNodeUnbound')
}

function locationForTarget(target: TargetRepositoryItem): string {
  return target.location || '—'
}

function formatBytes(value: number | null | undefined): string {
  if (value == null || value < 0) return '—'
  if (value === 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let v = value
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${n(v, { maximumFractionDigits: 2 })} ${units[i]}`
}

function usagePercent(target: TargetRepositoryItem): number | null {
  if (!target.capacityBytes || target.capacityBytes <= 0) return null
  if (!target.usedBytes || target.usedBytes < 0) return null
  return Math.min(100, Math.round((target.usedBytes / target.capacityBytes) * 100))
}

const health = computed(() => resolveHealth(props.target))
const unverifiedReason = computed(() =>
  t('protection.backupsPage.targetHealthUnverifiedReason'),
)
</script>

<template>
  <div
    class="target-repository-detail"
    :class="{ 'target-repository-detail--personal': personalPresentation }"
  >
    <div class="target-repository-detail__head">
      <div class="target-repository-detail__title">
        {{ target.name }}
      </div>
      <span class="target-repository-detail__title-tags">
        <el-tag
          size="small"
          effect="plain"
          :class="`wizard-repo-type-tag wizard-repo-type-tag--${target.repoType.toLowerCase()}`"
        >
          {{ repoTypeLabel(target.repoType) }}
        </el-tag>
        <el-tag
          v-if="target.repoType === 'NAS' && target.nasProtocol"
          size="small"
          effect="plain"
          :class="`wizard-protocol-tag wizard-protocol-tag--${target.nasProtocol}`"
        >
          {{ nasProtocolLabel(target.nasProtocol) }}
        </el-tag>
      </span>
    </div>

    <ElAlert
      v-if="target.disabledReason"
      type="warning"
      :closable="false"
      class="target-repository-detail__disabled-alert"
      :aria-label="target.disabledReason"
    >
      <ol class="target-repository-detail__disabled-list">
        <li
          v-for="(item, index) in target.disabledReasonItems?.length
            ? target.disabledReasonItems
            : [target.disabledReason]"
          :key="item"
          class="target-repository-detail__disabled-item"
        >
          <span class="target-repository-detail__disabled-index">{{ index + 1 }}</span>
          <span class="target-repository-detail__disabled-text">{{ item }}</span>
        </li>
      </ol>
    </ElAlert>

    <div class="target-repository-detail__sections">
      <section
        v-if="personalPresentation"
        class="target-repository-detail__section target-repository-detail__section--line"
      >
        <span class="target-repository-detail__section-title">{{ t('settings.resourcesPage.owner') }}</span>
        <span class="target-repository-detail__value">{{ target.ownerDisplayName || '—' }}</span>
      </section>
      <section
        class="target-repository-detail__section target-repository-detail__section--line"
      >
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailHealth') }}</span>
        <span class="target-repository-detail__tag-row">
          <el-tag
            size="small"
            :type="healthTagType(health)"
            effect="light"
          >
            {{ healthLabel(health) }}
          </el-tag>
          <el-tooltip
            v-if="health === 'unverified'"
            :content="unverifiedReason"
            placement="top"
            :show-after="300"
            teleported
          >
            <AlertTriangle
              :size="13"
              class="target-repository-detail__hint-icon"
            />
          </el-tooltip>
        </span>
      </section>

      <div
        v-if="health === 'unverified'"
        class="target-repository-detail__reason"
      >
        <Info
          :size="13"
          class="target-repository-detail__reason-icon"
        />
        <span>{{ unverifiedReason }}</span>
      </div>

      <section v-if="!personalPresentation" class="target-repository-detail__section target-repository-detail__section--line">
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailLocation') }}</span>
        <span class="target-repository-detail__value target-repository-detail__value--mono">
          {{ locationForTarget(target) }}
        </span>
      </section>

      <section
        v-if="target.repoType === 'NAS' || target.repoType === 'PROXY_FS'"
        class="target-repository-detail__section target-repository-detail__section--line"
      >
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailBindNode') }}:</span>
        <span
          class="target-repository-detail__value"
          :class="{ 'target-repository-detail__value--unbound-proxy': !isBoundToProxy(target) }"
        >
          <Unlink
            v-if="!isBoundToProxy(target)"
            :size="14"
            stroke-width="2.2"
            aria-hidden="true"
          />
          <span>{{ bindNodeLabel(target) }}</span>
        </span>
      </section>

      <section
        v-if="!props.hideCapacity"
        class="target-repository-detail__section target-repository-detail__section--line"
      >
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailRepositoryUsage') }}<template v-if="!personalPresentation">:</template></span>
        <span v-if="personalPresentation" class="target-repository-detail__value">
          {{ formatBytes(target.usageKnown === false ? undefined : target.usedBytes) }}
        </span>
        <span v-else class="target-repository-detail__value">
          {{ formatBytes(target.usedBytes) }} {{ t('protection.backupsPage.targetUsed') }} ·
          {{ target.capacityBytes ? t('protection.backupsPage.targetLimitValue', { limit: formatBytes(target.capacityBytes) }) : t('protection.backupsPage.targetNoConfiguredLimit') }}
          <span
            v-if="usagePercent(target) !== null"
            class="target-repository-detail__usage"
          >
            ({{ usagePercent(target) }}%)
          </span>
        </span>
      </section>

      <section
        v-if="!personalPresentation && !props.hideCapacity && target.storageTotalBytes"
        class="target-repository-detail__section target-repository-detail__section--line"
      >
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailBackingStorage') }}:</span>
        <span class="target-repository-detail__value">
          {{ t('protection.backupsPage.targetBackingStorageValue', {
            available: formatBytes(target.storageAvailableBytes),
            total: formatBytes(target.storageTotalBytes),
          }) }}
        </span>
      </section>
      <section
        v-if="personalPresentation"
        class="target-repository-detail__section target-repository-detail__section--line target-repository-detail__section--location"
      >
        <span class="target-repository-detail__section-title">{{ t('protection.backupsPage.targetDetailLocation') }}</span>
        <span class="target-repository-detail__value target-repository-detail__value--mono">
          {{ locationForTarget(target) }}
        </span>
      </section>
    </div>
  </div>
</template>

<style scoped>
.target-repository-detail {
  display: grid;
  gap: 12px;
  color: var(--el-text-color-regular);
  font-size: 12px;
  line-height: 1.45;
}

.target-repository-detail__head {
  display: flex;
  min-width: 0;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--el-border-color);
}

.target-repository-detail__title {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--el-text-color-primary);
  font-size: 13px;
  font-weight: 650;
  line-height: 20px;
}

.target-repository-detail__title-tags {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.target-repository-detail__disabled-alert {
  border-color: var(--color-warning-border) !important;
  border-radius: 6px !important;
  background: var(--color-warning-light) !important;
}

.target-repository-detail__disabled-alert :deep(.el-alert__content) {
  min-width: 0;
  padding: 0 2px;
}

.target-repository-detail__disabled-list {
  display: grid;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.target-repository-detail__disabled-item {
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr);
  align-items: flex-start;
  gap: 8px;
}

.target-repository-detail__disabled-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border: 1px solid var(--color-warning-border);
  border-radius: 999px;
  background: var(--el-bg-color-overlay);
  color: var(--color-warning);
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}

.target-repository-detail__disabled-text {
  min-width: 0;
  color: var(--el-color-warning);
  font-size: 12px;
  line-height: 1.55;
}

.target-repository-detail__sections {
  display: grid;
  min-width: 0;
  gap: 12px;
}

.target-repository-detail--personal {
  container-type: inline-size;
}

.target-repository-detail--personal .target-repository-detail__section--line {
  grid-template-columns: 140px minmax(0, 1fr);
  align-items: center;
  column-gap: 12px;
}

.target-repository-detail--personal .target-repository-detail__section-title {
  white-space: nowrap;
}

.target-repository-detail--personal .target-repository-detail__section--location {
  align-items: start;
}

@container (max-width: 300px) {
  .target-repository-detail--personal .target-repository-detail__section--line {
    grid-template-columns: minmax(0, 1fr);
    row-gap: 4px;
  }
}

.target-repository-detail__section {
  display: grid;
  min-width: 0;
  gap: 8px;
}

.target-repository-detail__section--line {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr);
  align-items: baseline;
  column-gap: 8px;
}

.target-repository-detail__section-title {
  color: var(--el-text-color-regular);
  font-size: 12px;
  font-weight: 650;
  line-height: 16px;
}

.target-repository-detail__value {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--el-text-color-primary);
  font-size: 13px;
  line-height: 1.5;
}

.target-repository-detail__value--mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace;
}

.target-repository-detail__value--unbound-proxy {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}

.target-repository-detail__value--unbound-proxy svg {
  flex: 0 0 auto;
  color: var(--color-warning);
}

.target-repository-detail__tag-row {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.target-repository-detail__reason {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  border: 1px solid rgba(245, 158, 11, 0.26);
  border-radius: 6px;
  background: rgba(245, 158, 11, 0.09);
  color: var(--el-color-warning);
  font-size: 12px;
  line-height: 1.45;
  padding: 7px 8px;
}

.target-repository-detail__reason-icon {
  flex: 0 0 auto;
  margin-top: 1px;
  color: var(--el-color-warning);
}

.target-repository-detail__hint-icon {
  flex: 0 0 auto;
  cursor: help;
  color: var(--el-color-warning);
}

.target-repository-detail__usage {
  margin-left: 4px;
  color: var(--el-text-color-secondary);
}
</style>
