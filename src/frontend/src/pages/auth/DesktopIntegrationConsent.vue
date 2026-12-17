<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { api } from '../../lib/api'
import { desktopConsentEndpoint, isDesktopCallback } from '../../lib/desktopOAuth'
import { unwrapApiPayload } from '../../lib/parse'

const { t } = useI18n()
const route = useRoute()
const busy = ref(true)
const error = ref(false)
const orgKey = ref('')
const context = ref<{ application: string, scopes: string[], organizations: { key: string, name: string }[] }>()
const endpoint = desktopConsentEndpoint(route.query.id)
const ready = computed(() => !!context.value?.organizations.some(org => org.key === orgKey.value))

onMounted(async () => {
  try {
    if (!endpoint) throw new Error()
    const data = unwrapApiPayload<typeof context.value>(await api(endpoint))
    if (typeof data?.application !== 'string' || !Array.isArray(data.scopes) || !Array.isArray(data.organizations)
        || data.scopes.some(scope => typeof scope !== 'string')
        || data.organizations.some(org => typeof org?.key !== 'string' || typeof org.name !== 'string')) {
      throw new Error('Invalid desktop authorization response')
    }
    context.value = data
    if (data.organizations.length === 1) orgKey.value = data.organizations[0]!.key
  } catch { error.value = true } finally { busy.value = false }
})

async function decide(allow: boolean) {
  if (!endpoint || !context.value || busy.value || (allow && !ready.value)) return
  busy.value = true
  error.value = false
  try {
    const data = unwrapApiPayload<{ callback?: unknown } | null>(await api(endpoint, {
      method: 'POST', body: JSON.stringify({ allow, ...(allow ? { organization: orgKey.value } : {}) }),
    }))
    const callback = data?.callback
    if (typeof callback !== 'string' || !isDesktopCallback(callback)) throw new Error()
    window.location.replace(callback)
  } catch {
    error.value = true
    busy.value = false
  }
}
</script>

<template>
  <main class="desktop-consent" aria-labelledby="desktop-consent-title">
    <h1 id="desktop-consent-title">{{ t('desktopOAuth.consentTitle') }}</h1>
    <p v-if="error" role="alert">{{ t('desktopOAuth.consentError') }}</p>
    <p v-else-if="busy && !context" role="status">{{ t('desktopOAuth.consentLoading') }}</p>
    <template v-if="context">
      <p>{{ context.application }}</p>
      <p v-if="context.organizations.length === 0" role="status">{{ t('desktopOAuth.noOrganizations') }}</p>
      <p v-else-if="context.organizations.length === 1">{{ t('desktopOAuth.organization', { name: context.organizations[0]?.name }) }}</p>
      <label v-else>
        {{ t('desktopOAuth.chooseOrganization') }}
        <select v-model="orgKey" :disabled="busy">
          <option value="" disabled>{{ t('desktopOAuth.selectOrganization') }}</option>
          <option v-for="org in context.organizations" :key="org.key" :value="org.key">{{ org.name }}</option>
        </select>
      </label>
      <ul v-if="context.organizations.length">
        <li v-if="context.scopes.includes('hfl.integration.read')">{{ t('desktopOAuth.readScope') }}</li>
        <li v-if="context.scopes.includes('hfl.integration.write')">{{ t('desktopOAuth.writeScope') }}</li>
      </ul>
      <div class="actions">
        <button type="button" :disabled="busy" @click="decide(false)">{{ t('desktopOAuth.cancel') }}</button>
        <button type="button" :disabled="busy || !ready" @click="decide(true)">{{ t('desktopOAuth.authorize') }}</button>
      </div>
    </template>
  </main>
</template>

<style scoped>
.desktop-consent { max-width: 40rem; margin: 12vh auto 2rem; padding: 2rem; border: 1px solid var(--el-border-color); border-radius: 12px; }
h1 { margin-top: 0; font-size: 1.5rem; font-weight: 600; }
p, label, ul { margin: 1rem 0; }
select { display: block; width: 100%; margin-top: .5rem; padding: .45rem; border: 1px solid var(--el-border-color); border-radius: 6px; background: var(--el-bg-color); }
.actions { display: flex; justify-content: flex-end; gap: .75rem; }
button { padding: .45rem 1rem; border: 1px solid var(--el-border-color); border-radius: 6px; }
button:last-child:not(:disabled) { background: var(--el-color-primary); color: white; }
button:disabled { opacity: .55; cursor: not-allowed; }
</style>
