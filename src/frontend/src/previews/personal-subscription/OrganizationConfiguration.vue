<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { organizationPageLabels, type OrganizationPreviewPage, type OrganizationPreviewRole } from './organizationConfiguration'

const props = defineProps<{ page: OrganizationPreviewPage; role: OrganizationPreviewRole }>()
const { t, locale } = useI18n()

const admin = computed(() => props.role === 'admin')
const format = computed(() => new Intl.NumberFormat(locale.value))
const resources = computed(() => [
  ['ops-backup-01', t('orgSourceHost'), t('orgGroupOperations'), t('orgEnabled')],
  ['ops-repository', t('orgRepository'), t('orgGroupOperations'), t('orgEnabled')],
  ...(admin.value ? [
    ['security-gateway', t('orgDataGateway'), t('orgGroupSecurity'), t('orgEnabled')],
  ] : []),
])

const directory = computed(() => {
  switch (props.page) {
    case '/node/members': return {
      headers: ['orgMember', 'orgPageRoles', 'orgStatus'], rows: [
        ['alex@example.test', t('orgAdmin'), t('orgEnabled')],
        ['li@example.test', t('orgMember'), t('orgEnabled')],
        ['sam@example.test', t('orgMember'), t('orgEnabled')],
      ],
    }
    case '/node/roles': return {
      headers: ['orgRole', 'orgPermissionSummary'], rows: [
        [t('orgAdmin'), t('orgAdminPermissions')],
        [t('orgMember'), t('orgMemberPermissions')],
      ],
    }
    case '/node/resource-groups': return {
      headers: ['orgGroup', 'orgPageMembers', 'orgPageResources'], rows: [
        [t('orgGroupOperations'), format.value.format(2), 'ops-backup-01, ops-repository'],
        ...(admin.value ? [[t('orgGroupSecurity'), format.value.format(1), 'security-gateway']] : []),
      ],
    }
    case '/node/resources': return {
      headers: ['orgResource', 'orgResourceType', 'orgGroup', 'orgStatus'], rows: resources.value,
    }
    case '/node/subscription': return {
      headers: ['orgResource', 'orgUsed', 'orgLimit'], rows: [
        [t('usedStorage'), '160 GiB', '500 GiB'],
        [t('sourceHosts'), format.value.format(1), format.value.format(25)],
        [t('publicGatewayCapacity'), '640 MiB', '5 GiB'],
        [t('tokens'), format.value.format(340_000), format.value.format(2_000_000)],
      ],
    }
    case '/account/usage': return {
      headers: ['orgResource', 'orgUsed'], rows: [
        [t('tokens'), format.value.format(24_000)],
        [t('sourceHosts'), format.value.format(1)],
      ],
    }
    default: return null
  }
})

const facts = computed(() => {
  switch (props.page) {
    case '/node/organization': return [
      { title: 'orgName', value: t('otherOrganization') }, { title: 'orgStatus', value: t('orgEnabled') },
      { title: 'orgPageMembers', value: format.value.format(3) }, { title: 'orgPageGroups', value: format.value.format(2) },
    ]
    case '/account/profile': return [
      { title: 'orgAccountName', value: 'Alex' }, { title: 'orgAccountEmail', value: 'alex@example.test' },
    ]
    default: return []
  }
})
</script>

<template>
  <main class="main" data-preview-organization="other">
    <h1 class="page-title">{{ t(organizationPageLabels[page]) }}</h1>
    <div class="panel billing-panel">
      <div class="billing-page org-preview-page">
        <section class="billing-card org-preview-card" aria-labelledby="org-preview-scope">
          <h2 id="org-preview-scope">{{ t(page === '/account/profile' ? 'account' : 'otherOrganization') }}</h2>
          <p v-if="page === '/node/subscription'" class="org-preview-note">{{ t('orgQuotaScope') }}</p>
          <p v-else-if="page === '/account/usage'" class="org-preview-note">{{ t('orgUserUsageScope') }}</p>
          <p v-else-if="page === '/account/profile'" class="org-preview-note">{{ t('orgProfileScope') }}</p>
          <p v-else-if="page === '/node/resources' || page === '/node/resource-groups'" class="org-preview-note">{{ t('orgResourceScope') }}</p>
          <p v-if="page === '/node/subscription'" class="org-preview-license"><strong>{{ t('orgLicense') }}</strong> {{ t('orgEnterpriseLicense') }} · {{ t('active') }}</p>
          <dl v-if="facts.length" class="billing-summary">
            <div v-for="fact in facts" :key="fact.title"><dt>{{ t(fact.title) }}</dt><dd>{{ fact.value }}</dd></div>
          </dl>
          <div v-if="directory" class="org-preview-table" tabindex="0" :aria-label="t(organizationPageLabels[page])">
            <table class="billing-table" :aria-label="t(organizationPageLabels[page])">
              <thead><tr><th v-for="header in directory.headers" :key="header" scope="col">{{ t(header) }}</th></tr></thead>
              <tbody><tr v-for="row in directory.rows" :key="row[0]"><th scope="row">{{ row[0] }}</th><td v-for="(cell, index) in row.slice(1)" :key="index">{{ cell }}</td></tr></tbody>
            </table>
          </div>
          <p v-if="page === '/account/notifications'" class="org-preview-note">{{ t('orgNoNotifications') }}</p>
        </section>
      </div>
    </div>
  </main>
</template>

<style scoped>
.org-preview-card { min-width: 0; }
.org-preview-card h2 { font-size: 16px; }
.org-preview-note { margin-block: 4px 16px; color: var(--muted); }
.org-preview-license { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 8px 16px; }
.org-preview-table { max-width: 100%; overflow-x: auto; }
.org-preview-table .billing-table { margin: 0; }
.org-preview-table .billing-table tbody th { font-weight: 600; }
</style>
