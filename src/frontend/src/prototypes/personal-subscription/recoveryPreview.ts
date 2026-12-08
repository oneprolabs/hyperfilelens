import { createApp, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { RouterView } from 'vue-router'
import '../../index.css'
import 'element-plus/dist/index.css'
import { ElConfigProvider } from 'element-plus'
import elementEnglish from 'element-plus/dist/locale/en.mjs'
import elementChinese from 'element-plus/dist/locale/zh-cn.mjs'
import '../../styles/element-plus-tag.css'
import '../../styles/element-plus-message.css'
import '../../styles/element-plus-message-box.css'
import '../../styles/directory-tree.css'
import '../../styles/element-plus-table.css'
import '../../styles/element-plus-date-picker.css'
import '../../styles/list-page-ui.css'
import '../../styles/source-list-ui.css'
import '../../styles/repository-list-ui.css'
import '../../styles/detail-page-ui.css'
import '../../styles/nav-dropdown-panel.css'
import '../../styles/element-plus-popper.css'
import { applyConsoleThemeVars } from '../../app/layout/applyConsoleThemeVars'
import { currentUser, getEffectiveOrgKey } from '../../composables/useAuth'
import { en } from '../../locales/en'
import DataProtection from '../../pages/protection/DataProtection.vue'
import zhHans from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import { setupElementPlus } from '../../plugins/element-plus'
import { createRecoveryPreviewFetch } from './recoveryPreviewApi'
import { router } from './previewRouter'

const params = new URLSearchParams(location.search)
const lang = params.get('lang') === 'zh' ? 'zh-hans' : 'en'
const canRestore = ['open', 'soon', 'lastDay'].includes(params.get('stage') ?? '')
const wizardPath = '/protection/backups'
const landing = { path: wizardPath, query: { step: 'start-backup' } }
function previewStorage() {
  const entries = new Map([['hfl_org_key', 'subscription-preview']])
  return {
    get length() { return entries.size },
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => { entries.set(key, String(value)) },
    removeItem: (key: string) => { entries.delete(key) },
    key: (index: number) => Array.from(entries.keys())[index] ?? null,
    clear: () => entries.clear(),
  } satisfies Storage
}
Object.defineProperty(window, 'localStorage', { value: previewStorage() })
Object.defineProperty(window, 'sessionStorage', { value: previewStorage() })
window.fetch = createRecoveryPreviewFetch(params.get('backups') === '1', canRestore, getEffectiveOrgKey)
document.documentElement.lang = lang === 'zh-hans' ? 'zh-CN' : 'en'
document.documentElement.dataset.theme = 'hybrid'
document.documentElement.style.setProperty('--app-header-height', '0px')
applyConsoleThemeVars('hybrid')
currentUser.value = { id: 1, email: 'preview@example.invalid', username: 'preview' }

router.addRoute({ path: wizardPath, component: DataProtection })
router.beforeEach(to => to.path === wizardPath)

async function mount() {
  await router.push(landing)
  const app = createApp({
    render: () => h(ElConfigProvider, { locale: lang === 'zh-hans' ? elementChinese : elementEnglish }, () => h(RouterView)),
  })
  app.use(createI18n({ legacy: false, locale: lang, fallbackLocale: 'en', messages: { en, 'zh-hans': zhHans } }))
  app.use(router)
  setupElementPlus(app)
  app.mount('#app')
  await nextTick()
  if (window.parent !== window) window.parent.postMessage({ type: 'subscription-recovery-ready', search: location.search }, location.origin)
}
void mount()
