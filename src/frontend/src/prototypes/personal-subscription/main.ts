import { createApp, watch } from 'vue'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ElButton, ElEmpty, ElLoading } from 'element-plus'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/empty/style/css'
import 'element-plus/es/components/tooltip/style/css'
import { en } from '../../locales/en'
import zhHans from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import App from './App.vue'
import { messages } from './messages'
import './preview.css'

const previewMessages: Record<string, Record<string, string | object>> = {
  en: { ...messages.en, dashboard: en.dashboard, common: en.common },
  zh: { ...messages.zh, dashboard: zhHans.dashboard, common: zhHans.common },
}

const languageKey = 'hfl-personal-subscription-language'
function initialLanguage(): 'en' | 'zh' {
  const linkedLanguage = new URLSearchParams(window.location.hash.split('?')[1]).get('lang')
  if (linkedLanguage === 'en' || linkedLanguage === 'zh') return linkedLanguage
  try {
    return localStorage.getItem(languageKey) === 'zh' ? 'zh' : 'en'
  } catch {
    return 'en'
  }
}

const i18n = createI18n({
  legacy: false,
  locale: initialLanguage(),
  fallbackLocale: 'en',
  messages: previewMessages,
})
watch(i18n.global.locale, language => {
  document.documentElement.lang = language === 'zh' ? 'zh-CN' : 'en'
  try {
    localStorage.setItem(languageKey, language)
  } catch {
    return
  }
}, { immediate: true })

const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }],
})

createApp(App).use(i18n).use(router).use(ElLoading).component('ElButton', ElButton).component('ElEmpty', ElEmpty).mount('#app')
