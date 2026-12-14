<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { AlertTriangle, Check, ChevronDown, Copy, Folder, Database, Monitor, ListTodo, ExternalLink } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { copyTextToClipboard } from '../../lib/clipboard'
import { useResponsiveDrawerWidth } from '../../composables/useResponsiveDrawerWidth'
import { canAccessPersonalBilling, getEffectiveOrgKey } from '../../composables/useAuth'
import { PLATFORM_SUPPORT_MAILTO } from '../../lib/platformSupport'
import { useTenantPermissions } from '../../composables/useTenantPermissions'
import { quotaUsageRepositoryLocation } from '../../lib/protectionBackupTaskPresentation'
import {
  closeErrorDetails,
  replaceErrorDetails,
  errorDetailsCopyText,
  errorDetailsState,
  safeErrorDetailText,
  sanitizeErrorDetails,
} from '../../lib/errors/details'
import { refreshTaskDetails } from '../../lib/taskDetailsLifecycle'
import { unregisterRetainedResourceLabel } from '../../lib/unregisterCleanupDisplay'
import type { ErrorEntity } from '../../lib/errors/details'

const { t } = useI18n()
const router = useRouter()
const { drawerSize } = useResponsiveDrawerWidth()
const copied = ref(false)
const copyFailed = ref(false)
const { has } = useTenantPermissions()
const refreshing = ref(false)
const details = computed(() => errorDetailsState.current)
const usesPlatformSupport = computed(() => canAccessPersonalBilling())
watch(() => errorDetailsState.revision, async (revision) => {
  copied.value = false
  copyFailed.value = false
  const snapshot = errorDetailsState.current ? sanitizeErrorDetails(errorDetailsState.current) : null
  if (!snapshot) { refreshing.value = false; return }
  refreshing.value = Boolean(snapshot.taskUuid && snapshot.taskType || snapshot.relatedTasks?.length)
  if (snapshot.relatedTasks?.length) {
    const results = await Promise.all(snapshot.relatedTasks.map(task => refreshTaskDetails({ ...snapshot, relatedTasks: undefined, ...task }, t)))
    const { mergeUnregisterDetails } = await import('../../lib/unregisterFailureDetails')
    const merged = mergeUnregisterDetails(t, results, (snapshot.severity === 'warning' || results.every(item => item.severity === 'warning')) ? 'cleanup_warning' : 'failure')
    if (results.every(item => !item.reasons?.length && !item.resolutions?.length && !item.cleanupResidue?.hasResidue)) {
      merged.title = results.map(item => item.title).join(' / ')
      merged.summary = results.map(item => item.summary).join(' / ')
      merged.issue = undefined
    }
    replaceErrorDetails(merged, revision)
  } else {
    replaceErrorDetails(await refreshTaskDetails(snapshot, t), revision)
  }
  if (errorDetailsState.revision === revision) refreshing.value = false
}, { immediate: true })
const rawText = computed(() => safeErrorDetailText(details.value?.rawDetail))
const isWarning = computed(() => details.value?.severity === 'warning')
const isUnregister = computed(() => details.value?.taskType === 'source_unregister'
  || Boolean(details.value?.relatedTasks?.length
    && details.value.relatedTasks.every(task => task.taskType === 'source_unregister')))
const isUnregisterWarning = computed(() => isWarning.value && isUnregister.value)
// Unregister diagnostics already include cleanup failures in Reasons. Keep the
// evidence in the payload/copy, but reserve this section for retained objects.
const cleanupFailures = computed(() => isUnregister.value ? [] : details.value?.cleanupResidue?.failures || [])
const displayReasons = computed(() => {
  const reasons = [...(details.value?.reasons || [])]
  if (!isUnregister.value) return reasons
  const names = (details.value?.entities || []).flatMap(entity => [entity.name, String(entity.id)])
  for (const failure of details.value?.cleanupResidue?.failures || []) {
    const represented = reasons.includes(failure) || names.some(name =>
      reasons.includes(t('protection.backupsPage.unregisterCleanupDiagnosticNamed', { name, detail: failure })))
    if (!represented) reasons.push(failure)
  }
  return [...new Set(reasons)]
})
const hasEntities = computed(() => (details.value?.entities?.length ?? 0) > 0)
const isQuotaUsageUnavailable = computed(() => details.value?.errorCode === 'SUBSCRIPTION.QUOTA_USAGE_UNAVAILABLE')
const repositoryListHref = computed(() => {
  const org = details.value?.quotaUsageRepositoryOrg
  if (org === undefined || org !== getEffectiveOrgKey()) return undefined
  const destination = quotaUsageRepositoryLocation(has, org)
  return destination && router.resolve(destination).href
})

function quotaRepositoryHref(entity: ErrorEntity) {
  const id = Number(entity.id)
  if (!isQuotaUsageUnavailable.value || entity.type !== 'repository' || !Number.isSafeInteger(id) || id <= 0) return undefined
  const org = details.value?.quotaUsageRepositoryOrg
  if (org !== undefined && org !== getEffectiveOrgKey()) return undefined
  const destination = entity.repositoryTab
    ? quotaUsageRepositoryLocation(has, org || '', { id, repo_type: entity.repositoryTab })
    : { path: '/node/repositories', query: { focus: String(id) } }
  return destination && router.resolve(destination).href
}

const taskLinks = computed(() => {
  const payload = details.value
  const tasks = [...(payload?.taskUuid ? [{ taskUuid: payload.taskUuid }] : []), ...(payload?.relatedTasks || [])]
  return [...new Map(tasks.filter(task => task.taskUuid && task.taskUuid !== errorDetailsState.currentTaskUuid)
    .map(task => [task.taskUuid, task])).values()]
})

function taskHref(taskUuid: string) {
  return router.resolve({ path: '/ops/tasks', query: { taskUuid } }).href
}

async function copyDetails() {
  if (!details.value) return
  copyFailed.value = false
  try {
    await copyTextToClipboard(errorDetailsCopyText(details.value))
    copied.value = true
    window.setTimeout(() => { copied.value = false }, 1600)
  } catch {
    copied.value = false
    copyFailed.value = true
  }
}

function entityIcon(type: ErrorEntity['type']) {
  if (type === 'repository') return Database
  if (type === 'node') return Monitor
  if (type === 'child_task') return ListTodo
  return Folder
}
</script>

<template>
  <ElDrawer
    :model-value="Boolean(details)"
    direction="rtl"
    :size="drawerSize"
    class="hfl-detail-drawer hfl-error-details"
    :class="{ 'hfl-error-details--warning': isWarning }"
    modal-class="hfl-error-details-overlay"
    append-to-body
    destroy-on-close
    @update:model-value="(open: boolean) => { if (!open) closeErrorDetails() }"
  >
    <template
      v-if="details"
      #header="{ titleId }"
    >
      <div class="hfl-error-details__header">
        <span
          class="hfl-error-details__icon"
          :class="{ 'hfl-error-details__icon--warning': isWarning }"
          aria-hidden="true"
        ><AlertTriangle :size="24" /></span>
        <div class="hfl-error-details__heading">
          <div class="hfl-error-details__title-line">
            <h2 :id="titleId" class="hfl-detail-drawer__title m-0">
              {{ details.title }}
            </h2>
            <span
              v-if="details.errorCode"
              class="hfl-error-details__code"
              :class="{ 'hfl-error-details__code--warning': isWarning }"
            >{{ details.errorCode }}</span>
          </div>
          <p>{{ details.summary }}</p>
        </div>
      </div>
    </template>

    <div class="hfl-detail-drawer__body scrollbar">
      <p
        v-if="refreshing"
        role="status"
      >
        {{ t('common.loading') }}
      </p>
      <template v-if="details && !refreshing">
        <p
          v-if="details.lifecycleMessage"
          role="status"
        >
          {{ details.lifecycleMessage }}
        </p>
        <section
          v-if="details.issue"
          class="hfl-error-details__section"
        >
          <h3>{{ t('feedback.errorDetails.issue') }}</h3>
          <div class="hfl-error-details__issue">
            {{ details.issue }}
          </div>
        </section>

        <section
          v-if="displayReasons.length"
          class="hfl-error-details__section"
        >
          <h3>{{ t('feedback.errorDetails.reasons') }}</h3>
          <ol class="hfl-error-details__list">
            <li
              v-for="reason in displayReasons"
              :key="reason"
            >
              {{ reason }}
            </li>
          </ol>
        </section>

        <section
          v-if="details.resolutions?.length"
          class="hfl-error-details__section"
        >
          <h3>{{ t(isUnregisterWarning ? 'protection.backupsPage.unregisterSuggestedActions' : 'feedback.errorDetails.resolutions') }}</h3>
          <ul class="hfl-error-details__list hfl-error-details__list--resolve">
            <li
              v-for="resolution in details.resolutions"
              :key="resolution"
            >
              {{ resolution }}
            </li>
          </ul>
        </section>

        <section
          v-if="hasEntities"
          class="hfl-error-details__section"
        >
          <h3>{{ t('feedback.errorDetails.affectedEntities') }}</h3>
          <ul
            class="hfl-error-details__entities scrollbar"
            tabindex="0"
            :aria-label="t('feedback.errorDetails.affectedEntities')"
          >
            <li
              v-for="entity in details.entities"
              :key="`${entity.type}:${entity.id}`"
              class="hfl-error-details__entity"
            >
              <span
                class="hfl-error-details__entity-icon"
                aria-hidden="true"
              ><component
                :is="entityIcon(entity.type)"
                :size="16"
              /></span>
              <div class="hfl-error-details__entity-body">
                <a
                  v-if="quotaRepositoryHref(entity)"
                  class="hfl-error-details__entity-name hfl-error-details__entity-link"
                  :href="quotaRepositoryHref(entity)"
                  target="_blank"
                  rel="noopener noreferrer"
                  :aria-label="t('repositoriesPage.quotaUsageOpenRepository', { name: entity.name })"
                >
                  {{ entity.name }}
                  <ExternalLink
                    :size="14"
                    aria-hidden="true"
                  />
                </a>
                <span
                  v-else
                  class="hfl-error-details__entity-name"
                >{{ entity.name }}</span>
                <span
                  v-if="entity.error"
                  class="hfl-error-details__entity-error"
                >{{ entity.error }}</span>
              </div>
            </li>
          </ul>
        </section>

        <section
          v-if="repositoryListHref && !hasEntities"
          class="hfl-error-details__section"
        >
          <a
            class="hfl-error-details__copy"
            :href="repositoryListHref"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ t('repositoriesPage.quotaUsageViewRepositories') }}
            <ExternalLink :size="14" aria-hidden="true" />
          </a>
        </section>

        <section
          v-if="isQuotaUsageUnavailable"
          class="hfl-error-details__section hfl-error-details__handoff"
        >
          <h3>{{ t(usesPlatformSupport ? 'platformSupport.assistance' : 'repositoriesPage.quotaUsageAdminAssistance') }}</h3>
          <p>{{ t(usesPlatformSupport ? 'platformSupport.shareDiagnostics' : 'repositoriesPage.quotaUsageShareDiagnostics') }}</p>
          <div class="hfl-error-details__handoff-actions">
            <ElButton size="small" @click="copyDetails">
              <Copy :size="14" aria-hidden="true" class="mr-1.5" />
              {{ t('repositoriesPage.quotaUsageCopyDiagnostics') }}
            </ElButton>
            <ElButton v-if="usesPlatformSupport" tag="a" size="small" :href="PLATFORM_SUPPORT_MAILTO">
              {{ t('platformSupport.contact') }}
            </ElButton>
            <span v-if="copied || copyFailed" role="status">
              {{ t(copied ? 'feedback.toast.copied' : 'common.copyFailed') }}
            </span>
          </div>
        </section>

        <section
          v-if="details.cleanupResidue?.skippedItems?.length"
          class="hfl-error-details__section hfl-error-details__skipped"
        >
          <h3>{{ t('ops.task.failureDetails.skippedItems') }}</h3>
          <ul class="hfl-error-details__list">
            <li
              v-for="item in details.cleanupResidue.skippedItems"
              :key="`skipped:${item}`"
            >
              {{ item }}
            </li>
          </ul>
        </section>

        <section
          v-if="cleanupFailures.length || details.cleanupResidue?.retainedResources?.length"
          class="hfl-error-details__section"
        >
          <h3>{{ t(isUnregister ? 'protection.backupsPage.unregisterPendingResources' : 'feedback.errorDetails.cleanup') }}</h3>
          <ul class="hfl-error-details__list">
            <li
              v-for="item in cleanupFailures"
              :key="`failure:${item}`"
            >
              {{ item }}
            </li>
            <li
              v-for="item in details.cleanupResidue.retainedResources"
              :key="`retained:${item}`"
            >
              {{ unregisterRetainedResourceLabel(item, t) }}
              <p v-if="isUnregisterWarning && item === 'agent_installation'">
                {{ t('protection.backupsPage.unregisterAgentInstallationNote') }}
              </p>
            </li>
          </ul>
        </section>

        <section
          v-if="taskLinks.length > 1"
          class="hfl-error-details__section"
        >
          <h3>{{ t('feedback.errorDetails.relatedTasks') }}</h3>
          <ul class="hfl-error-details__tasks">
            <li
              v-for="task in taskLinks"
              :key="task.taskUuid"
            >
              <a
                class="hfl-error-details__task-row"
                :href="taskHref(task.taskUuid)"
                target="_blank"
                rel="noopener noreferrer"
                :aria-label="t('feedback.errorDetails.openTaskNewTab', { taskUuid: task.taskUuid })"
              >
                <ListTodo
                  :size="18"
                  class="hfl-error-details__task-icon"
                  aria-hidden="true"
                />
                <code class="hfl-error-details__task-id">{{ task.taskUuid }}</code>
                <span class="hfl-error-details__task-action">
                  {{ t('feedback.errorDetails.openTask') }}
                  <ExternalLink
                    :size="14"
                    aria-hidden="true"
                  />
                </span>
              </a>
            </li>
          </ul>
        </section>

        <details
          v-if="details.traceId || rawText"
          class="hfl-error-details__section hfl-error-details__technical-disclosure"
        >
          <summary class="hfl-error-details__technical-summary">
            <span>{{ t('feedback.errorDetails.technical') }}</span>
            <ChevronDown
              :size="17"
              aria-hidden="true"
            />
          </summary>
          <div class="hfl-error-details__technical-content">
            <div
              v-if="details.traceId"
              class="hfl-error-details__trace"
            >
              <span>{{ t('errors.generic.traceId') }}</span>
              <code>{{ details.traceId }}</code>
            </div>
            <pre
              v-if="rawText"
              class="hfl-error-details__raw"
            >{{ rawText }}</pre>
          </div>
        </details>
      </template>
    </div>

    <template
      v-if="details"
      #footer
    >
      <div class="el-drawer__footer-main flex-wrap">
        <button
          v-if="!isQuotaUsageUnavailable"
          type="button"
          class="hfl-error-details__copy"
          @click="copyDetails"
        >
          <Check
            v-if="copied"
            :size="15"
          />
          <Copy
            v-else
            :size="15"
          />
          {{ copied ? t('feedback.toast.copied') : t('feedback.errorDetails.copy') }}
        </button>
        <span v-if="!isQuotaUsageUnavailable && copyFailed" role="status">{{ t('common.copyFailed') }}</span>
        <div class="el-drawer__footer-actions ml-auto flex-wrap justify-end">
          <a
            v-if="taskLinks.length === 1"
            class="hfl-error-details__task-link"
            :href="taskHref(taskLinks[0].taskUuid)"
            target="_blank"
            rel="noopener noreferrer"
            :aria-label="t('feedback.errorDetails.openTaskNewTab', { taskUuid: taskLinks[0].taskUuid })"
          >
            {{ t('feedback.errorDetails.openTask') }}
            <ExternalLink
              :size="14"
              aria-hidden="true"
            />
          </a>
          <ElButton
            type="primary"
            @click="closeErrorDetails"
          >
            {{ t('common.confirm') }}
          </ElButton>
        </div>
      </div>
    </template>
  </ElDrawer>
</template>

<style>
.hfl-error-details__header {
  display: flex;
  min-width: 0;
  gap: 12px;
  overflow-wrap: anywhere;
}
.hfl-error-details__icon {
  display: inline-flex;
  flex: 0 0 auto;
  width: 36px;
  height: 36px;
  align-items: center;
  justify-content: center;
  color: var(--color-error);
  background: var(--color-error-light);
  border-radius: 10px;
}
.hfl-error-details__icon--warning {
  color: var(--color-warning-text);
  background: var(--color-warning-light);
}
.hfl-error-details__heading {
  min-width: 0;
  padding-top: 1px;
}
.hfl-error-details__title-line {
  display: flex;
  flex-wrap: wrap;
  gap: 9px;
  align-items: center;
}
.hfl-error-details__heading p {
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}
.hfl-error-details__code {
  padding: 3px 7px;
  color: var(--color-error);
  background: var(--color-error-light);
  border-radius: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  overflow-wrap: anywhere;
}
.hfl-error-details__code--warning {
  color: var(--color-warning-text);
  background: var(--color-warning-light);
}
.hfl-error-details--warning .hfl-error-details__issue {
  color: var(--color-warning-text);
  background: color-mix(in srgb, var(--color-warning-light) 45%, transparent);
  border-color: color-mix(in srgb, var(--color-warning-text) 20%, transparent);
}
.hfl-error-details__section + .hfl-error-details__section {
  margin-top: 20px;
}
.hfl-error-details__section h3 {
  margin: 0 0 8px;
  color: var(--color-text-tertiary);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .09em;
  text-transform: uppercase;
}
.hfl-error-details__handoff {
  padding: 12px 14px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 8px;
  background: var(--el-fill-color-lighter);
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.hfl-error-details__handoff h3 {
  margin-bottom: 4px;
  color: var(--el-text-color-primary);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: normal;
  text-transform: none;
}
.hfl-error-details__handoff p { margin: 0 0 10px; }
.hfl-error-details__handoff-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.hfl-error-details__handoff-actions > :deep(.el-button + .el-button) { margin-left: 0; }
.hfl-error-details__skipped {
  padding: 12px 14px;
  background: var(--color-warning-light);
  border: 1px solid color-mix(in srgb, var(--color-warning-text) 24%, transparent);
  border-radius: 11px;
}
.hfl-error-details__skipped h3,
.hfl-error-details__skipped .hfl-error-details__list li {
  color: var(--color-warning-text);
}
.hfl-error-details__issue {
  padding: 12px 14px;
  color: var(--color-error);
  background: color-mix(in srgb, var(--color-error-light) 76%, transparent);
  border: 1px solid color-mix(in srgb, var(--color-error) 20%, transparent);
  border-radius: 11px;
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}
.hfl-error-details__list {
  display: grid;
  gap: 10px;
  padding: 0;
  margin: 0;
  list-style: none;
  counter-reset: detail-item;
}
.hfl-error-details__list li {
  position: relative;
  min-height: 20px;
  padding-left: 31px;
  color: var(--color-text-primary);
  font-size: 13px;
  line-height: 20px;
  counter-increment: detail-item;
}
.hfl-error-details__list li::before {
  position: absolute;
  top: 0;
  left: 0;
  display: inline-flex;
  width: 20px;
  height: 20px;
  align-items: center;
  justify-content: center;
  content: counter(detail-item);
  color: var(--color-text-primary);
  background: var(--color-grey-2);
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
}
.hfl-error-details__list--resolve li::before {
  content: '✓';
  color: var(--color-success);
  background: var(--color-success-light);
  border-radius: 50%;
}
.hfl-error-details__trace {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.hfl-error-details__trace code {
  color: var(--color-text-title);
  user-select: text;
}
.hfl-error-details__raw {
  max-height: 220px;
  padding: 12px 14px;
  margin: 0;
  overflow: auto;
  color: var(--color-text-primary);
  background: var(--color-grey-2);
  border: 1px solid var(--color-border-light);
  border-radius: 10px;
  font: 12px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}

.hfl-error-details__tasks {
  display: grid;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;
}
.hfl-error-details__task-row {
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr) auto;
  min-height: 44px;
  gap: 10px;
  padding: 10px 12px;
  align-items: center;
  color: var(--color-text-primary);
  background: var(--color-grey-2);
  border: 1px solid var(--color-border-light);
  border-radius: 9px;
  text-decoration: none;
}
.hfl-error-details__task-row:hover {
  background: var(--color-grey-1);
  border-color: var(--color-primary);
}
.hfl-error-details__task-icon {
  color: var(--color-text-tertiary);
}
.hfl-error-details__task-id {
  min-width: 0;
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.hfl-error-details__task-action,
.hfl-error-details__task-link {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: var(--color-primary);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.hfl-error-details__task-link {
  min-height: 36px;
  margin-left: auto;
  padding: 0 12px;
  background: var(--color-grey-1);
  border: 1px solid var(--color-border-light);
  border-radius: 8px;
  text-decoration: none;
}
.hfl-error-details__task-link:hover {
  border-color: var(--color-primary);
}
.hfl-error-details__task-row:focus-visible,
.hfl-error-details__task-link:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 3px;
}

.hfl-error-details__copy {
  display: inline-flex;
  gap: 7px;
  padding: 8px 0;
  align-items: center;
  color: var(--color-text-primary);
  background: transparent;
  border: 0;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.hfl-error-details__copy:hover {
  color: var(--color-primary);
}
.hfl-error-details__copy:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 3px;
}
.hfl-error-details__entities {
  display: grid;
  max-height: min(260px, 32vh);
  gap: 8px;
  padding: 4px;
  margin: 0;
  overflow-y: auto;
  scrollbar-gutter: stable;
  list-style: none;
}
.hfl-error-details__entities:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
  border-radius: 10px;
}
.hfl-error-details__entity {
  display: flex;
  min-height: 44px;
  box-sizing: border-box;
  gap: 10px;
  padding: 10px 12px;
  align-items: center;
  background: var(--color-grey-2);
  border: 1px solid var(--color-border-light);
  border-radius: 9px;
}
.hfl-error-details__entity-icon {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  color: var(--color-text-secondary);
  font-size: 15px;
  line-height: 20px;
}
.hfl-error-details__entity-body {
  display: grid;
  flex: 1;
  min-width: 0;
  gap: 2px;
}
.hfl-error-details__entity-name {
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.hfl-error-details__entity-link {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--color-primary);
  text-decoration: none;
}
.hfl-error-details__entity-link svg {
  flex-shrink: 0;
}
.hfl-error-details__entity-link:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.hfl-error-details__entity-link:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 3px;
  border-radius: 2px;
}
.hfl-error-details__entity-error {
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.hfl-error-details__technical-disclosure {
  display: block;
}

.hfl-error-details__technical-summary {
  display: flex;
  min-height: 44px;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--color-text-tertiary);
  cursor: pointer;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .09em;
  list-style: none;
  text-transform: uppercase;
}

.hfl-error-details__technical-summary::-webkit-details-marker {
  display: none;
}

.hfl-error-details__technical-summary svg {
  flex: 0 0 auto;
  transition: transform var(--transition-fast);
}

.hfl-error-details__technical-disclosure[open] .hfl-error-details__technical-summary svg {
  transform: rotate(180deg);
}

.hfl-error-details__technical-content {
  padding-bottom: 4px;
}

@media (max-width: 640px), (max-height: 600px) {
  .hfl-error-details__entities {
    max-height: none;
    overflow: visible;
    scrollbar-gutter: auto;
  }
}

@media (max-width: 640px) {
  .hfl-error-details__task-row {
    grid-template-columns: 18px minmax(0, 1fr);
  }

  .hfl-error-details__task-action {
    grid-column: 2;
  }

  .hfl-error-details__task-link {
    min-height: 44px;
  }

  .hfl-error-details__heading p {
    margin-top: 2px;
  }

  .hfl-error-details__section + .hfl-error-details__section {
    margin-top: 16px;
  }

  .hfl-error-details__technical-disclosure {
    display: block;
  }

  .hfl-error-details__copy {
    min-height: 44px;
  }
}
</style>
