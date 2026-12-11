<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Order, StripePreviewCharge } from '../../personal-billing/model'

type ElementHandle = { mount: (target: HTMLElement) => void; destroy: () => void }
type ExpressElementHandle = ElementHandle & {
  on(event: 'confirm', handler: (event: unknown) => void): void
  on(event: 'ready', handler: (event: { availablePaymentMethods?: Record<string, boolean> }) => void): void
}
type Actions = { confirm: (options?: { expressCheckoutConfirmEvent: unknown }) => Promise<{ type: string; error?: { message: string } }> }
type Checkout = {
  loadActions: () => Promise<{ type: 'success'; actions: Actions } | { type: 'error' }>
  createPaymentElement: () => ElementHandle
  createBillingAddressElement: () => ElementHandle
  createExpressCheckoutElement: () => ExpressElementHandle
}
const appearance = {
  theme: 'stripe',
  variables: {
    colorPrimary: '#635bff', colorText: '#263044', colorBackground: '#fff',
    fontFamily: 'system-ui, sans-serif', fontSizeBase: '14px', borderRadius: '7px', spacingUnit: '4px',
  },
  rules: {
    '.Input': { border: '1px solid #d7dbe0', boxShadow: 'none', padding: '12px' },
    '.Input:focus': { borderColor: '#635bff', boxShadow: '0 0 0 1px #635bff' },
    '.Label': { marginBottom: '6px' },
  },
} as const
type StripeWindow = Window & { Stripe?: (key: string, options: { locale: string }) => { initCheckoutElementsSdk: (options: { clientSecret: string; elementsOptions: { appearance: typeof appearance } }) => Checkout } }
type Result = { token?: string; url?: string; clientSecret?: string; publishable?: string; configured?: boolean; hasTax?: boolean; paid?: boolean; status?: string; charge?: StripePreviewCharge; mode?: 'subscription' | 'payment' }

const props = defineProps<{ order: Order; variant: 'hosted' | 'elements'; autoRenew: boolean; profile: string; fieldsTarget?: HTMLElement; renewalNoteId: string }>()
const emit = defineEmits<{ paid: [order: Order, charge: StripePreviewCharge, autoRenew: boolean]; active: [active: boolean] }>()
const { t, locale } = useI18n()
const payment = ref<HTMLElement>()
const express = ref<HTMLElement>()
const billing = ref<HTMLElement>()
const configured = ref<boolean>()
const busy = ref(false)
const error = ref('')
const result = ref('')
const ready = ref(false)
const expressAvailable = ref(false)
const checking = ref(false)
const hasTax = ref(false)
const token = ref('')
const controller = new AbortController()
let actions: Actions | undefined
const mountedElements: ElementHandle[] = []
const returnKey = 'hfl-stripe-preview-return'

async function request(endpoint: string, input?: object): Promise<Result> {
  const response = await fetch(`/__stripe-preview/${endpoint}`, {
    ...(input ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input) } : {}),
    signal: controller.signal,
  })
  if (!response.ok) throw new Error('Stripe preview unavailable')
  return await response.json() as Result
}

async function loadStripe() {
  const target = window as StripeWindow
  if (target.Stripe) return target.Stripe
  await new Promise<void>((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://js.stripe.com/endive/stripe.js'
    const timeout = window.setTimeout(() => script.dispatchEvent(new Event('error')), 12_000)
    script.onload = () => { window.clearTimeout(timeout); resolve() }
    script.onerror = () => { window.clearTimeout(timeout); script.remove(); reject(new Error('Stripe.js unavailable')) }
    document.head.append(script)
  })
  if (!target.Stripe) throw new Error('Stripe.js unavailable')
  return target.Stripe
}

function clearReturn() {
  sessionStorage.removeItem(returnKey)
  const url = new URL(location.href)
  for (const name of ['stripePreview', 'session_id']) url.searchParams.delete(name)
  history.replaceState(history.state, '', url)
  token.value = ''
  emit('active', false)
}

async function checkStatus() {
  if (!token.value || checking.value) return
  checking.value = true
  error.value = ''
  try {
    const status = await request('status', { token: token.value })
    if (status.paid) {
      if (status.mode !== 'subscription' && status.mode !== 'payment') throw new Error('Unknown checkout mode')
      clearReturn()
      emit('paid', props.order, status.charge ?? { source: 'stripe' }, status.mode === 'subscription')
    } else if (status.status === 'expired') {
      clearReturn()
      result.value = 'stripeNotPaid'
    } else if (status.status === 'open' && !ready.value) {
      await request('close', { token: token.value })
      clearReturn()
      result.value = 'stripeNotPaid'
    } else if (status.status === 'complete') {
      ready.value = false
      result.value = 'stripeAwaitingPayment'
    }
  } catch {
    if (!controller.signal.aborted) error.value = t('stripeUnavailable')
  } finally {
    checking.value = false
  }
}

async function start() {
  if (busy.value || token.value || !configured.value || (props.variant === 'elements' && !props.fieldsTarget)) return
  busy.value = true
  result.value = ''
  error.value = ''
  expressAvailable.value = false
  emit('active', true)
  try {
    const session = await request('session', {
      plan: props.order.plan, cycle: props.order.cycle, variant: props.variant, automaticRenewal: props.autoRenew, language: locale.value,
    })
    if (!session.token) throw new Error('Missing session')
    token.value = session.token
    sessionStorage.setItem(returnKey, JSON.stringify({ token: session.token, order: props.order.id, profile: props.profile, variant: props.variant }))
    if (props.variant === 'hosted' && session.url) {
      location.assign(session.url)
      return
    }
    if (!session.publishable || !session.clientSecret || !payment.value || !express.value || !billing.value) throw new Error('Incomplete session')
    const stripe = (await loadStripe())(session.publishable, { locale: locale.value === 'zh' ? 'zh' : 'en' })
    if (controller.signal.aborted) return
    const checkout = stripe.initCheckoutElementsSdk({ clientSecret: session.clientSecret, elementsOptions: { appearance } })
    const loaded = await checkout.loadActions()
    if (controller.signal.aborted) return
    if (loaded.type !== 'success') throw new Error('Unable to load payment')
    actions = loaded.actions
    const billingElement = checkout.createBillingAddressElement()
    mountedElements.push(billingElement)
    billingElement.mount(billing.value)
    const paymentElement = checkout.createPaymentElement()
    mountedElements.push(paymentElement)
    paymentElement.mount(payment.value)
    const expressElement = checkout.createExpressCheckoutElement()
    mountedElements.push(expressElement)
    expressElement.on('ready', ({ availablePaymentMethods }) => {
      expressAvailable.value = Object.values(availablePaymentMethods ?? {}).some(Boolean)
    })
    expressElement.on('confirm', event => { void confirm(event) })
    expressElement.mount(express.value)
    ready.value = true
  } catch {
    if (!controller.signal.aborted) {
      error.value = t('stripeUnavailable')
      if (!token.value) emit('active', false)
    }
  } finally {
    busy.value = false
  }
}

async function confirm(expressEvent?: unknown) {
  if (!actions || busy.value || !ready.value) return
  busy.value = true
  error.value = ''
  try {
    const response = await actions.confirm(expressEvent ? { expressCheckoutConfirmEvent: expressEvent } : undefined)
    if (response.type === 'error') error.value = response.error?.message || t('stripeUnavailable')
    else await checkStatus()
  } catch {
    if (!controller.signal.aborted) error.value = t('stripeUnavailable')
  } finally {
    busy.value = false
  }
}

async function close() {
  if (busy.value || checking.value || !token.value) return
  busy.value = true
  try {
    await request('close', { token: token.value })
    for (const element of mountedElements.splice(0)) element.destroy()
    actions = undefined
    ready.value = false
    expressAvailable.value = false
    error.value = ''
    clearReturn()
  } catch {
    await checkStatus()
    if (token.value && !result.value) error.value = t('stripeUnavailable')
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  try {
    const config = await request('config')
    configured.value = !!config.configured
    hasTax.value = !!config.hasTax
    const saved = JSON.parse(sessionStorage.getItem(returnKey) ?? 'null')
    if (configured.value && saved?.order === props.order.id && saved?.profile === props.profile && saved?.variant === props.variant && typeof saved.token === 'string') {
      token.value = saved.token
      emit('active', true)
      await checkStatus()
    } else if (configured.value && props.variant === 'elements') await start()
  } catch { configured.value = false }
})

onUnmounted(() => {
  controller.abort()
  for (const element of mountedElements) element.destroy()
  emit('active', false)
})
</script>

<template>
  <section class="bc-stripe-payment" :aria-busy="busy || checking">
    <h4 v-if="variant === 'hosted'">{{ t('stripeSecurePayment') }}</h4>
    <p v-if="configured === false">{{ t('stripeSetupRequired') }}</p>
    <p v-else-if="configured && variant === 'hosted'">{{ t('stripeHostedNote') }}</p>
    <p v-if="configured && !hasTax" class="bc-checkout-note">{{ t('stripeNoTax') }}</p>
    <Teleport v-if="variant === 'elements' && fieldsTarget" :to="fieldsTarget">
      <div class="bc-inline-express" :class="{ 'bc-inline-express--hidden': !expressAvailable || !ready }">
        <h4>{{ t('checkoutExpressPayment') }}</h4>
        <div ref="express" />
        <div class="bc-inline-express-divider">{{ t('checkoutPaymentOr') }}</div>
      </div>
      <h4>{{ t('checkoutBillingInformation') }}</h4>
      <p v-if="busy && !ready" role="status">{{ t('stripeLoading') }}</p>
      <div ref="billing" />
      <h4>{{ t('stripeSecurePayment') }}</h4>
      <div ref="payment" />
    </Teleport>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="result" role="status">{{ t(result) }}</p>
    <div v-if="configured" class="bc-page-actions">
      <button v-if="!token" type="button" class="btn primary" :aria-describedby="renewalNoteId" :disabled="busy" @click="start">{{ t(busy ? 'stripeLoading' : variant === 'hosted' ? 'stripeContinue' : 'stripeLoadPayment') }}</button>
      <button v-if="ready" type="button" class="btn primary" :aria-describedby="renewalNoteId" :disabled="busy || checking" @click="confirm()">{{ t(busy ? 'paymentSubmitting' : autoRenew ? 'stripeSubscribe' : 'stripePay') }}</button>
      <button v-else-if="token && !busy" type="button" class="btn" :disabled="checking" @click="checkStatus">{{ t('refreshStatus') }}</button>
      <button v-if="token && result !== 'stripeAwaitingPayment'" type="button" class="btn" :disabled="busy || checking" @click="close">{{ t(variant === 'elements' ? 'checkoutCloseInlinePayment' : 'stripeBackToOrder') }}</button>
    </div>
  </section>
</template>

<style scoped>
.bc-stripe-payment { display: grid; gap: 12px; }
.bc-stripe-payment > :empty { display: none; }
.bc-stripe-payment .bc-page-actions { margin-block-start: 4px; }
</style>
