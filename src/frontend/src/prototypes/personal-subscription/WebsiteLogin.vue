<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Eye, EyeOff, KeyRound, Lock, Mail } from 'lucide-vue-next'
import AuthBackdrop from '../../components/auth/AuthBackdrop.vue'
import AuthBrandPanel from '../../components/auth/AuthBrandPanel.vue'
import backdrop from '../../../public/assets/bg.png'
import logo from '../../../public/brand/images/hyperfilelens-lockup-on-dark.png'
import LanguageMenu from './LanguageMenu.vue'

defineProps<{ pricingUrl: string }>()
const emit = defineEmits<{ continue: [] }>()
const { t } = useI18n()
const showPassword = ref(false)
const methods = ['password', 'code'] as const
const method = ref<typeof methods[number]>('password')
const methodTabs = ref<HTMLElement>()
const email = ref<HTMLInputElement>()
const codeSent = ref(false)
const reset = ref(false)
const resetRequested = ref(false)

async function onMethodKey(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  method.value = event.key === 'Home' ? 'password' : event.key === 'End' ? 'code'
    : method.value === 'password' ? 'code' : 'password'
  await nextTick()
  methodTabs.value?.querySelector<HTMLButtonElement>('[aria-selected="true"]')?.focus()
}
</script>

<template>
  <main class="login-container website-login">
    <AuthBackdrop :image-src="backdrop" />
    <a class="left-logo" :href="pricingUrl" :aria-label="t('websiteBackToPricing')">
      <AuthBrandPanel :logo-src="logo" :description="t('authBrandDesc')" :slogan="t('authBrandSlogan')" />
    </a>
    <section class="login-form-box" aria-labelledby="website-login-title">
      <div class="login-box-title">
        <h1 id="website-login-title" class="login-box-title__copy">{{ t(reset ? 'authResetTitle' : 'authWelcome') }}</h1>
        <LanguageMenu />
      </div>
      <div class="login-box-content">
        <div v-if="!reset" ref="methodTabs" class="login-method-tabs" role="tablist" :aria-label="t('authMethodLabel')" @keydown="onMethodKey">
          <button v-for="item in methods" :id="`website-login-${item}-tab`" :key="item" type="button" class="login-method-tabs__tab"
            :class="{ 'is-active': method === item }" role="tab" :aria-selected="method === item" aria-controls="website-login-method"
            :tabindex="method === item ? 0 : -1" @click="method = item">{{ t(item === 'password' ? 'authPasswordMethod' : 'authCodeMethod') }}</button>
        </div>
        <div id="website-login-method" class="login-method-panel" :role="reset ? undefined : 'tabpanel'"
          :aria-labelledby="reset ? undefined : `website-login-${method}-tab`">
          <form class="login-password-form" autocomplete="off" :novalidate="!reset" @submit.prevent="reset ? resetRequested = true : emit('continue')">
            <div class="input-wrapper">
              <label class="visually-hidden" for="website-login-email">{{ t('authEmailLabel') }}</label>
              <div class="input-row">
                <Mail class="input-icon" :size="18" aria-hidden="true" />
                <input id="website-login-email" ref="email" type="email" :placeholder="t('authEmailPlaceholder')" required />
              </div>
            </div>
            <div v-if="!reset && method === 'password'" class="input-wrapper">
              <label class="visually-hidden" for="website-login-password">{{ t('authPasswordLabel') }}</label>
              <div class="input-row">
                <Lock class="input-icon" :size="18" aria-hidden="true" />
                <input id="website-login-password" :type="showPassword ? 'text' : 'password'" :placeholder="t('authPasswordPlaceholder')" autocomplete="off" required />
                <button type="button" class="eye-btn" :aria-label="t(showPassword ? 'authHidePassword' : 'authShowPassword')" @click="showPassword = !showPassword">
                  <EyeOff v-if="showPassword" :size="18" aria-hidden="true" />
                  <Eye v-else :size="18" aria-hidden="true" />
                </button>
              </div>
            </div>
            <div v-else-if="!reset" class="input-wrapper">
              <label class="visually-hidden" for="website-login-code">{{ t('authCodePlaceholder') }}</label>
              <div class="input-row">
                <KeyRound class="input-icon" :size="18" aria-hidden="true" />
                <input id="website-login-code" inputmode="numeric" pattern="123456" maxlength="6" :placeholder="t('authCodePlaceholder')" required />
                <button type="button" class="forgot-link" @click="codeSent = !!email?.reportValidity()">{{ t('authSendCode') }}</button>
              </div>
              <p v-if="codeSent" class="login-note" role="status">{{ t('authSampleCode') }}</p>
            </div>
            <div class="login-actions">
              <button type="submit" class="submit-btn">{{ t(reset ? 'authResetRequest' : 'authSignIn') }}</button>
            </div>
            <p v-if="reset && resetRequested" class="login-note" role="status">{{ t('authResetPreview') }}</p>
          </form>
          <div v-if="reset || method === 'password'" class="forgot-row">
            <button type="button" class="forgot-link" @click="reset = !reset; resetRequested = false">{{ t(reset ? 'authBackToLogin' : 'authForgot') }}</button>
          </div>
        </div>
        <template v-if="!reset">
          <div class="divider-row"><div class="divider-line" /><span class="divider-text">{{ t('authOr') }}</span><div class="divider-line" /></div>
          <div class="google-signin-block">
            <button type="button" class="google-btn" @click="emit('continue')">
              <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M22.56 12.25C22.56 11.47 22.49 10.73 22.36 10H12V14.26H17.92C17.66 15.63 16.89 16.8 15.72 17.58V20.34H19.28C21.36 18.42 22.56 15.6 22.56 12.25Z" fill="#4285F4" />
                <path d="M12 23C14.97 23 17.46 22.02 19.28 20.34L15.72 17.58C14.74 18.24 13.48 18.66 12 18.66C9.13999 18.66 6.70999 16.73 5.83999 14.12H2.17999V16.96C3.98999 20.55 7.7 23 12 23Z" fill="#34A853" />
                <path d="M5.84 14.12C5.62 13.46 5.49 12.75 5.49 12C5.49 11.25 5.62 10.54 5.84 9.88001V7.04001H2.18C1.43 8.53001 1 10.22 1 12C1 13.78 1.43 15.47 2.18 16.96L5.84 14.12Z" fill="#FBBC05" />
                <path d="M12 5.34001C13.62 5.34001 15.06 5.89001 16.21 6.99001L19.36 3.84001C17.46 2.07001 14.97 1 12 1C7.7 1 3.99 3.45001 2.18 7.04001L5.84 9.88001C6.71 7.27001 9.14 5.34001 12 5.34001Z" fill="#EA4335" />
              </svg>
              {{ t('authGoogle') }}
            </button>
          </div>
          <div class="login-footer">
            <div class="footer-row">
              <span class="footer-text">{{ t('authNoAccount') }}</span>
              <button type="button" class="footer-link sign-up-link" @click="emit('continue')">{{ t('authSignUp') }}</button>
            </div>
          </div>
        </template>
      </div>
    </section>
  </main>
</template>

<style scoped src="../../pages/auth/login.css"></style>
<style scoped>
.website-login {
  --app-safe-top: env(safe-area-inset-top, 0px);
  --color-primary: var(--purple);
  --color-brand-violet-soft: #a99bff;
  --color-brand-gold: #f5a623;
  --shadow-brand-glow: 0 0 28px rgb(109 94 246 / 42%);
  font-family: Inter, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', sans-serif;
  color-scheme: dark;
}

.left-logo { text-decoration: none; }
.input-row input { width: 100%; min-width: 0; }
.login-note { color: #d6cdf6; font-size: 12px; }
.forgot-link, .sign-up-link { border: 0; background: none; }
.sign-up-link { padding: 0; }
.input-row .forgot-link { flex: none; }

.submit-btn {
  border: 1px solid var(--color-primary);
  background: var(--color-primary);
  color: #fff;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.submit-btn:hover { border-color: #897df8; background: #897df8; }
.submit-btn:focus-visible { outline-color: var(--color-brand-violet-soft); }

.website-login :deep(.subscription-language-trigger) {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 34px;
  padding: 5px 9px;
  color: rgb(255 255 255 / 90%);
  font-weight: 500;
  white-space: nowrap;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 8px;
}

.website-login :deep(.subscription-language-trigger svg) { width: 15px; height: 15px; }
.website-login :deep(.subscription-language-trigger:hover),
.website-login :deep(.subscription-language-trigger:focus-visible) {
  background: rgb(255 255 255 / 8%);
  border-color: rgb(255 255 255 / 16%);
}

.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
</style>
