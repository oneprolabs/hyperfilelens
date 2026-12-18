<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../../lib/api'
import { desktopGrantsEndpoint } from '../../lib/desktopOAuth'
import { unwrapApiPayload } from '../../lib/parse'

const { t } = useI18n()
const rows = ref<{id: string, application: string, organization: string, expires_at: string}[]>([])
const error = ref(false)
const busy = ref(true)
const selected = ref('')
onMounted(async () => {
  try {
    const data = unwrapApiPayload<{ grants: typeof rows.value } | null>(await api(desktopGrantsEndpoint))
    if (!Array.isArray(data?.grants) || data.grants.some(row => typeof row?.id !== 'string'
        || typeof row.application !== 'string' || typeof row.organization !== 'string' || typeof row.expires_at !== 'string')) {
      throw new Error('Invalid desktop authorizations response')
    }
    rows.value = data.grants
  } catch { error.value = true } finally { busy.value = false }
})
async function revoke() {
  if (!selected.value || busy.value) return
  const id = selected.value
  busy.value = true
  error.value = false
  try {
    await api(`${desktopGrantsEndpoint}${encodeURIComponent(id)}/`, { method: 'DELETE' })
    rows.value = rows.value.filter(row => row.id !== id)
    selected.value = ''
  } catch { error.value = true } finally { busy.value = false }
}
</script>

<template>
  <main class="desktop-authorizations">
    <h1>{{ t('desktopOAuth.authorizationsTitle') }}</h1>
    <p>{{ t('desktopOAuth.revokeHint') }}</p>
    <p v-if="error" role="alert">{{ t('desktopOAuth.managementError') }}</p>
    <p v-else-if="!busy && !rows.length">{{ t('desktopOAuth.noAuthorizations') }}</p>
    <ul>
      <li v-for="row in rows" :key="row.id">
        {{ row.application }} · {{ row.organization }} · <time :datetime="row.expires_at">{{ new Date(row.expires_at).toLocaleString() }}</time>
        <button type="button" :disabled="busy" @click="selected = row.id">{{ t('desktopOAuth.revoke') }}</button>
        <span v-if="selected === row.id" role="group">
          <button type="button" :disabled="busy" @click="revoke">{{ t('desktopOAuth.confirmRevocation') }}</button>
          <button type="button" :disabled="busy" @click="selected = ''">{{ t('desktopOAuth.cancel') }}</button>
        </span>
      </li>
    </ul>
  </main>
</template>

<style scoped>
.desktop-authorizations { padding: 2rem; }
h1 { font-size: 1.5rem; font-weight: 600; }
p, li { margin: .75rem 0; }
button { margin-left: .75rem; text-decoration: underline; }
</style>
