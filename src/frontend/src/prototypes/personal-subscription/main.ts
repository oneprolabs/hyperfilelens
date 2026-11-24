import { createApp, watch } from 'vue'
import { createI18n } from 'vue-i18n'
import App from './App.vue'
import { messages } from './messages'
import './preview.css'

const languageKey = 'hfl-personal-subscription-language'
function initialLanguage(): 'en' | 'zh' {
  try {
    return localStorage.getItem(languageKey) === 'zh' ? 'zh' : 'en'
  } catch {
    return 'en'
  }
}

const i18n = createI18n({ legacy: false, locale: initialLanguage(), fallbackLocale: 'en', messages })
watch(i18n.global.locale, language => {
  document.documentElement.lang = language === 'zh' ? 'zh-CN' : 'en'
  try {
    localStorage.setItem(languageKey, language)
  } catch {
    return
  }
}, { immediate: true })

createApp(App).use(i18n).mount('#app')
