import { createApp, h } from 'vue'
import { ElConfigProvider } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import HflToastViewport from '../../components/feedback/HflToastViewport.vue'
import HflErrorDetailsDialog from '../../components/feedback/HflErrorDetailsDialog.vue'
import { createI18n } from 'vue-i18n'
import { RouterView } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import { router } from './previewRouter'
import { setupElementPlus } from '../../plugins/element-plus'
import { currentUser } from '../../composables/useAuth'
import { applyConsoleThemeVars } from '../../app/layout/applyConsoleThemeVars'
import { resolveGovernanceRoutes } from '../../governance/resolveRoutes'
import { en } from '../../locales/en'
import zhHans from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import { configurationPages } from '../../lib/configurationAccess'
import { accountPages, organizationMenus, resolveOrganizationPreviewPage } from './organizationConfiguration'
import { configurationFixtureFetch, previewOrganizationKey } from './configurationFixtures'
import { subscriptionMessage } from '../../personal-billing/messages'
import { setLocale } from '../../lib/api'
import '../../index.css'
import 'element-plus/dist/index.css'
import '../../styles/element-plus-table.css'
import '../../styles/element-plus-message-box.css'
import '../../styles/element-plus-popper.css'
import '../../styles/element-plus-tag.css'
import '../../styles/element-plus-message.css'
import '../../styles/nav-dropdown-panel.css'
import '../../styles/detail-page-ui.css'
import '../../styles/list-page-ui.css'

const query = new URLSearchParams(location.search)
const role = query.get('role') === 'admin' ? 'admin' : query.get('role') === 'member' ? 'member' : 'account-only'
const language = query.get('lang') === 'zh' ? 'zh' : 'en'
const permitted = organizationMenus(role)
const accessiblePaths: readonly string[] = [...accountPages, ...permitted.map(page => page.path)]
const target = resolveOrganizationPreviewPage(location.hash.slice(1), role)
const groups = new Set<string>(configurationPages.filter(page => !page.organizationOnly).map(page => page.permission))

window.fetch = configurationFixtureFetch(role, language)
setLocale(language)
document.documentElement.lang = language === 'zh' ? 'zh-CN' : 'en'
document.documentElement.dataset.theme = 'hybrid'
document.documentElement.style.setProperty('--app-header-height', '0px')
applyConsoleThemeVars('hybrid')

currentUser.value = {
  id: 1, email: 'alex@example.test', username: 'Alex',
  access_profile: {
    org_key: previewOrganizationKey, org_name: subscriptionMessage('otherOrganization', language),
    role: role === 'admin' ? 'admin' : 'member', organization_kind: 'tenant', organization_mode: 'team',
    is_organization_member: true, authority_source: 'role',
    permissions: permitted.filter(page => role === 'admin' || !groups.has(page.permission)).map(page => page.permission),
    group_permissions: permitted.filter(page => role === 'member' && !page.organizationOnly).map(page => page.permission),
    visible_features: ['dashboard', 'configuration'], available_platforms: [], landing_path: '/',
  },
}

for (const route of resolveGovernanceRoutes()) {
  if (route.path && accessiblePaths.includes(`/${route.path}`) && 'component' in route) {
    router.addRoute({ ...route, path: `/${route.path}` } as RouteRecordRaw)
  }
}
router.addRoute({
  path: '/account', component: () => import('../../pages/account/AccountSettingsLayout.vue'), children: [
    { path: 'profile', component: () => import('../../pages/account/AccountProfile.vue') },
    { path: 'usage', component: () => import('../../pages/account/AccountUsage.vue') },
    { path: 'notifications', component: () => import('../../pages/Notifications.vue') },
  ],
})
router.beforeEach(to => accessiblePaths.includes(to.path) || target)
router.afterEach(to => {
  if (window.parent !== window) window.parent.postMessage({ type: 'preview-configuration-route', path: to.path }, location.origin)
})
window.addEventListener('message', event => {
  if (event.origin !== location.origin || event.source !== window.parent || event.data?.type !== 'preview-configuration-navigate') return
  const path = event.data.path
  if (typeof path === 'string' && accessiblePaths.includes(path) && router.currentRoute.value.path !== path) void router.push(path)
})

const app = createApp({
  render: () => h(ElConfigProvider, { locale: language === 'zh' ? zhCn : undefined }, {
    default: () => [h(RouterView), h(HflToastViewport), h(HflErrorDetailsDialog)],
  }),
})
setupElementPlus(app)
app.use(createI18n({ legacy: false, locale: language, fallbackLocale: 'en', messages: { en, zh: zhHans } }))
app.use(router)
void router.replace(target).then(() => app.mount('#app'))
