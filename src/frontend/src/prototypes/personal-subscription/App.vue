<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElTabPane, ElTabs, ElTooltip } from 'element-plus'
import 'element-plus/es/components/tabs/style/css'
import LanguageMenu from './LanguageMenu.vue'
import SubscriptionRecords from './SubscriptionRecords.vue'
import WebsiteLogin from './WebsiteLogin.vue'
import StripeCheckoutPreview from './StripeCheckoutPreview.vue'
import StripeHostedDemo from './StripeHostedDemo.vue'
import HflToastViewport from '../../components/feedback/HflToastViewport.vue'
import OrgSwitcher from '../../components/OrgSwitcher.vue'
import OrganizationConfiguration from './OrganizationConfiguration.vue'
import ConfigurationFrame from './ConfigurationFrame.vue'
import { notifyError, notifySuccess } from '../../lib/notify'
import { copyTextToClipboard } from '../../lib/clipboard'
import { ArrowDown, ArrowLeft, ArrowUp, Bell, Building2, CalendarX, ChevronDown, ChevronLeft, ChevronRight, CircleCheck, Clock, Copy, CreditCard, FlaskConical, Gauge, HardDrive, Layers, Mail, Network, ReceiptText, RefreshCw, ShieldCheck, Sparkles, UserRound, Users, XCircle } from 'lucide-vue-next'
import logo from '../../../public/brand/images/hyperfilelens-lockup-on-dark.png'
import { advanceAccountDate, billingRecordFor, checkoutAutoRenewal, confirmDemoRenewalCard, createOrder, isAwaitingCompletion, isFailedRenewalForSubscription, nearingQuota, newAccount, nextRenewal, nextTokenResetDate, planFor, planPrice, publicPlans, publicGatewayCapacityMiB, refreshDemoPayment, renewalPaymentMethodFor, renewalReminderDays, renewalReminderFor, settle, submitDemoPayment, submitDemoRenewalCard, urgentRenewalReminderDays, walletMethods, yearlySavings } from './model'
import type { Account, Choice, Cycle, Order, Outcome, PaymentMethod, PlanId, RenewalCardSetupResult, StripePreviewCharge } from './model'
import { addDays, checkoutLifetimeMinutes, demoCheckoutTaxBreakdown, demoRecoveryDays, existingCheckoutOrder, expireCheckoutOrders, quoteCheckout, reconcileDemoPayment, recoveryFor, setOrderIssue, setScheduledChange, submitCheckoutOrder, switchToFree } from './model'
import { formatRecoveryDeadline } from './recoveryTime'
import { paymentTimestampLabel } from './subscriptionRecords'
import { isWebsiteEntry } from './websiteEntry'
import { accountPages, organizationEntry, organizationMenus, organizationPageLabels, resolveOrganizationPreviewPage, type OrganizationPreviewPage, type OrganizationPreviewRole } from './organizationConfiguration'

const WebsiteOverview = defineAsyncComponent(() => import('./WebsiteOverview.vue'))
const { t, locale } = useI18n()
const stripePreview = import.meta.env.DEV && window.location.origin === 'http://127.0.0.1:5189'
const stripeSandboxAvailable = ref(false)
const stripeActive = ref(false)
const websiteHome = computed(() => {
  const url = new URL(import.meta.env.DEV ? window.location.origin : 'https://hyperfilelens.com')
  if (import.meta.env.DEV) url.port = '5188'
  url.pathname = locale.value === 'zh' ? '/zh/' : '/'
  return url.href
})
const storageKey = 'hfl-personal-subscription-preview-v6'
const websiteAccountKey = 'hfl-personal-subscription-website-account-v6'
const organizationContextKey = 'hfl-personal-subscription-organization-context'
const profiles = ['personalA', 'organizationMember'] as const
const membershipScenes = ['personalOnlyMember', 'multiOrgMember', 'otherOrgOnlyMember', 'multiOrgAdmin'] as const
type MembershipScene = typeof membershipScenes[number]
function restoreOrganizationContext(): { scene: MembershipScene; profile: typeof profiles[number] } {
  try {
    const saved = JSON.parse(sessionStorage.getItem(organizationContextKey) ?? 'null')
    if (saved?.scene === 'otherOrgOnlyMember') return { scene: saved.scene, profile: 'organizationMember' }
    if (saved?.scene === 'multiOrgMember' || saved?.scene === 'multiOrgAdmin') return { scene: saved.scene, profile: saved.profile === 'organizationMember' ? 'organizationMember' : 'personalA' }
  } catch { }
  return { scene: 'personalOnlyMember', profile: 'personalA' }
}
type PreviewAccount = Account & { loadedScenario?: typeof scenarios[number] }
type WebsiteAccount = { profile: 'personalA'; account: PreviewAccount }
function restoreWebsiteAccount(): WebsiteAccount | null {
  try {
    const stored = sessionStorage.getItem(websiteAccountKey)
    const saved = stored ? JSON.parse(stored) as { profile: string; account: PreviewAccount } : null
    if ((saved?.profile === 'personalA' || saved?.profile === 'personalB') && Array.isArray(saved.account?.orders)) return { profile: 'personalA', account: saved.account }
  } catch { }
  return null
}
const websiteAccount = ref(restoreWebsiteAccount())
const organizationContext = restoreOrganizationContext()
const profile = ref(organizationContext.profile)
const personal = computed(() => profile.value !== 'organizationMember')
const membershipScene = ref(organizationContext.scene)
const canSwitchOrganization = computed(() => membershipScene.value === 'multiOrgMember' || membershipScene.value === 'multiOrgAdmin')
const otherOrganizationRole = computed<OrganizationPreviewRole>(() => membershipScene.value === 'multiOrgAdmin' ? 'admin' : membershipScene.value === 'otherOrgOnlyMember' ? 'account-only' : 'member')
const otherOrganizationPage = ref<OrganizationPreviewPage>('/account/profile')
const useProductConfiguration = computed(() => __HFL_EXTENSIONS_FRONTEND__ || otherOrganizationRole.value === 'account-only')
function navigateProductConfiguration(page: OrganizationPreviewPage) {
  if (!personal.value && location.hash !== `#${page}`) location.hash = page
}
const otherOrganizationMenus = computed(() => organizationMenus(otherOrganizationRole.value))
const organizationIcons = {
  '/node/organization': Building2, '/node/members': Users, '/node/resource-groups': Layers,
  '/node/roles': ShieldCheck, '/node/resources': HardDrive, '/node/subscription': Gauge,
  '/account/profile': UserRound, '/account/usage': Gauge, '/account/notifications': Bell,
}
const organizationSwitcher = ref<InstanceType<typeof OrgSwitcher>>()
const previewOrganizations = computed(() => [
  { id: 1, key: 'personalA', name: t('personal') },
  { id: 2, key: 'organizationMember', name: t('otherOrganization') },
])
const organizationSource = {
  organizations: previewOrganizations,
  currentKey: computed(() => profile.value),
  currentName: computed(() => previewOrganizations.value.find(organization => organization.key === profile.value)?.name ?? ''),
  showSwitcher: canSwitchOrganization,
  loading: ref(false),
  switching: ref(false),
  async switchOrganization(key: string) {
    if (!canSwitchOrganization.value || key === profile.value || (key !== 'personalA' && key !== 'organizationMember')) return false
    switchProfile(key)
    return true
  },
}
watch([membershipScene, profile], ([scene, activeProfile]) => {
  try { sessionStorage.setItem(organizationContextKey, JSON.stringify({ scene, profile: activeProfile })) } catch { }
})
const websiteSignIn = ref(false)
const websitePricing = computed(() => `${websiteHome.value}#personal-plans`)
type PreviewAccounts = { personalA: PreviewAccount }
function readSavedAccounts(): PreviewAccounts | undefined {
  const stored = localStorage.getItem(storageKey)
  const saved = stored ? JSON.parse(stored) as PreviewAccounts | null : null
  if (Array.isArray(saved?.personalA?.orders)) return { personalA: saved.personalA }
}
function load(): PreviewAccounts {
  try {
    const saved = readSavedAccounts()
    if (saved) return saved
  } catch { /* Local persistence is optional. */ }
  return { personalA: newAccount() }
}
const accounts = ref(load())
const account = computed({
  get: () => websiteAccount.value?.account ?? accounts.value.personalA,
  set: value => {
    if (websiteAccount.value) websiteAccount.value.account = value
    else accounts.value.personalA = value
  },
})
watch(websiteAccount, value => {
  try {
    if (value) sessionStorage.setItem(websiteAccountKey, JSON.stringify(value))
    else sessionStorage.removeItem(websiteAccountKey)
  } catch { }
}, { deep: true })
watch(accounts, value => {
  try { localStorage.setItem(storageKey, JSON.stringify(value)) } catch { /* Local persistence is optional. */ }
}, { deep: true })
const navItems = ['overview', 'protection', 'insights', 'configuration', 'operations'] as const
const supplementalUsage = [
  { key: 'sourceHosts', used: 1 },
  { key: 'sourceNas', used: 0 },
  { key: 'proxyHosts', used: 0 },
  { key: 'backupConfigurations', used: 3, limit: 100 },
  { key: 'privateGateways', used: 0 },
  { key: 'alertRules', used: 0 },
] as const
const collapsed = ref(false)
const accountNavigation = ref(true)
const subscriptionNavigation = ref(true)
const subscriptionLinks = [
  { view: 'home', label: 'currentSubscription', icon: CreditCard },
  { view: 'usage', label: 'usage', icon: Gauge },
  { view: 'plans', label: 'plansAndPricing', icon: Layers },
  { view: 'subscription-history', label: 'subscriptionHistory', icon: Clock },
  { view: 'billing', label: 'ordersAndPayments', icon: ReceiptText },
] as const
const accountMenu = ref<HTMLDetailsElement>()
const scenarios = [
  'resetDemo', 'demoMonthly', 'demoMonthlyManualRenewal',
  'demoYearlyAutoRenewalNotNearExpiry', 'demoYearlyAutoRenewal', 'demoYearlyManualRenewal', 'demoYearlyManualRenewalUrgent',
  'demoRecoveryOpen', 'demoRecoveryFreeEligible', 'demoRecoverySoon', 'demoRecoveryLastDay', 'demoRecoveryEnded', 'demoRecoveryProtected',
  'demoTokens', 'demoStorage', 'demoUsageNearLimits', 'demoOverdue', 'demoScheduled', 'demoScheduledStorageWarning', 'demoScheduledStorageBlocked',
  'demoPending', 'demoCheckoutUnavailable', 'demoMissingPaymentWebhook', 'demoActivating', 'demoActivationIssue', 'demoUsageSyncing', 'demoUsagePartial', 'demoUsageUnknown', 'demoUsageFreeExhausted', 'demoUsageFreeStorageFull',
] as const
const loadedScenario = computed(() => scenarios.find(scene => scene === account.value.loadedScenario))
const demoCheckoutUnavailable = computed(() => loadedScenario.value === 'demoCheckoutUnavailable')
const demoMissingPaymentWebhook = computed(() => loadedScenario.value === 'demoMissingPaymentWebhook')
const useStripeSandbox = computed(() => stripeSandboxAvailable.value && !demoCheckoutUnavailable.value && !demoMissingPaymentWebhook.value)
const renewalScenarios: Partial<Record<typeof scenarios[number], { cycle: Cycle; days?: number; autoRenew: boolean }>> = {
  demoMonthlyManualRenewal: { cycle: 'monthly', days: urgentRenewalReminderDays, autoRenew: false },
  demoYearlyAutoRenewalNotNearExpiry: { cycle: 'yearly', autoRenew: true },
  demoYearlyAutoRenewal: { cycle: 'yearly', days: renewalReminderDays, autoRenew: true },
  demoYearlyManualRenewal: { cycle: 'yearly', days: renewalReminderDays, autoRenew: false },
  demoYearlyManualRenewalUrgent: { cycle: 'yearly', days: urgentRenewalReminderDays, autoRenew: false },
}
const outcomes = ['paid', 'failed', 'processing', 'activating', 'activationIssue'] as const
const orderStatuses = ['pending', ...outcomes, 'cancelled', 'orderExpired', 'replaced', 'superseded'] as const
type View = 'overview' | 'home' | 'usage' | 'restore' | 'plans' | 'subscription-history' | 'billing' | 'payments' | 'checkout' | 'hosted-preview' | 'renewal-setup' | 'payment' | 'order' | 'unavailable' | 'organization-configuration'
type ProgressSource = 'bill' | 'banner'
type ProgressReturn = {
  source: ProgressSource
  profile: typeof profiles[number]
  orderId: string
  offset: number
  typeFilter: string
  statusFilter: string
}
type CheckoutSelection = Choice & { action: Order['action'] }
const route = ref<{ view: View; id: string; draft?: CheckoutSelection; returnDraft?: CheckoutSelection; renewalOnly?: boolean; selectedPlan?: PlanId; fromPayments?: boolean; recordId?: string }>({ view: 'home', id: '' })
const billingPanel = ref<HTMLElement>()
const progressReturn = ref<ProgressReturn>()
const paymentBackLabel = computed(() => progressReturn.value?.source === 'bill' ? 'backToBills' : 'back')
const standaloneViews = ['usage', 'restore', 'plans', 'subscription-history', 'billing', 'payments'] as const
function syncRoute() {
  const [path, query] = location.hash.slice(1).split('?')
  const params = new URLSearchParams(query)
  if (isWebsiteEntry(params)) {
    websiteSignIn.value = true
    return
  }
  websiteSignIn.value = false
  if (path === '/overview') {
    route.value = { view: 'overview', id: '' }
    progressReturn.value = undefined
    return
  }
  if (!personal.value) {
    const configurationPath = (path ?? '').replace(/\/+$/, '')
    const belongsToConfiguration = /^(?:\/node(?:\/|$)|\/account(?:\/|$))/.test(configurationPath)
    if (belongsToConfiguration) {
      otherOrganizationPage.value = resolveOrganizationPreviewPage(configurationPath, otherOrganizationRole.value)
      if (otherOrganizationPage.value !== configurationPath) history.replaceState(null, '', `#${otherOrganizationPage.value}`)
    }
    route.value = { view: belongsToConfiguration ? 'organization-configuration' : 'unavailable', id: '' }
    progressReturn.value = undefined
    return
  }
  const view = path === '/protection/backups' ? 'restore' : path?.endsWith('/resource-usage') ? 'usage' : params.get('view')
  const id = params.get('order') ?? ''
  expireCheckoutOrders(account.value, Date.now())
  const linkedOrder = account.value.orders.find(order => order.id === id)
  const draftCycle = params.get('cycle')
  const draftAction = params.get('intent')
  const draftPlan = params.get('plan')
  const selection = view === 'checkout' && (draftCycle === 'monthly' || draftCycle === 'yearly') &&
    (draftAction === 'purchase' || draftAction === 'upgrade' || draftAction === 'renewal') &&
    (draftPlan === 'plus' || draftPlan === 'pro' || draftPlan === 'max')
    ? { plan: draftPlan, cycle: draftCycle, action: draftAction } as const : undefined
  const draft = id ? undefined : selection
  const validHostedPreview = view === 'hosted-preview' && linkedOrder && (!useStripeSandbox.value || linkedOrder.action !== 'purchase')
  const previous = route.value
  const standaloneView = standaloneViews.find(item => item === view)
  const nextView = draft ? 'checkout'
    : linkedOrder && (view === 'checkout' || view === 'hosted-preview') && !['pending', 'failed'].includes(linkedOrder.status) ? 'payment'
    : validHostedPreview ? 'hosted-preview'
    : standaloneView ?? ((view === 'renewal-setup' && subscription.value?.status === 'active' && !subscription.value.demoRenewalCardPending) || (linkedOrder && (view === 'checkout' || view === 'payment' || view === 'order')) ? view : 'home')
  const snapshot = (history.state as { progressReturn?: ProgressReturn } | null)?.progressReturn
  const fromCurrentProfile = snapshot?.profile === profile.value ? snapshot : undefined
  const renewalOnly = nextView === 'plans' && params.get('eligible') === 'renewal' && showBlockedScheduleCard.value
  const requestedCycle = params.get('cycle')
  const selectedPlan = nextView === 'plans' && !renewalOnly
    ? publicPlans.find(plan => plan.id === params.get('plan'))?.id
    : undefined
  const enteringPlans = nextView === 'plans' && (previous.view !== 'plans' || !!previous.renewalOnly !== renewalOnly)
  if (selectedPlan && (requestedCycle === 'monthly' || requestedCycle === 'yearly')) cycle.value = requestedCycle
  else if (enteringPlans) cycle.value = (renewalOnly ? subscription.value?.scheduled?.cycle : subscription.value?.cycle) ?? 'yearly'
  const fromPayments = nextView === 'order' && params.get('return') === 'payments'
  const recordId = nextView === 'subscription-history' || (nextView === 'order' && params.get('return') === 'subscription-history')
    ? params.get('record') || undefined
    : undefined
  route.value = { view: nextView, id, draft, returnDraft: linkedOrder ? selection : undefined, renewalOnly, selectedPlan, fromPayments, recordId }
  progressReturn.value = nextView === 'payment' && fromCurrentProfile?.orderId === id ? fromCurrentProfile : undefined
  const orderDrawerTransition = (nextView === 'order' && previous.view === (recordId ? 'subscription-history' : fromPayments ? 'payments' : 'billing')) ||
    (previous.view === 'order' && nextView === (previous.recordId ? 'subscription-history' : previous.fromPayments ? 'payments' : 'billing'))
  if (previous.view === 'payment' && fromCurrentProfile && nextView === progressSourceView(fromCurrentProfile.source) && fromCurrentProfile.orderId === previous.id) {
    void restoreProgressSource(fromCurrentProfile)
  } else if (enteringPlans || (previous.view !== nextView && !orderDrawerTransition) || (nextView === 'payment' && previous.id !== id)) {
    void nextTick(() => {
      if (route.value.view === nextView && route.value.id === id && billingPanel.value) billingPanel.value.scrollTop = 0
    })
  }
}
function routeHash(view: View, id = '', renewalOnly = false) {
  if (view === 'overview') return '#/overview'
  if (view === 'restore' && personal.value) return '#/protection/backups?step=start-backup'
  const base = '#/configuration/account/'
  const params = new URLSearchParams()
  if (view !== 'home' && view !== 'usage') params.set('view', view)
  if (id) params.set('order', id)
  if (view === 'plans' && renewalOnly) params.set('eligible', 'renewal')
  return `${base}${view === 'usage' ? 'resource-usage' : 'subscription'}${params.size ? `?${params}` : ''}`
}
function go(view: View, id = '', renewalOnly = false) {
  location.hash = routeHash(view, id, renewalOnly)
  syncRoute()
}
function openOrganizationPage(path: OrganizationPreviewPage) {
  if (personal.value) return
  if (accountMenu.value) accountMenu.value.open = false
  location.hash = path
  syncRoute()
}
function openConfiguration() {
  if (personal.value) go('home')
  else openOrganizationPage(organizationEntry(otherOrganizationRole.value))
}
function plansHash(choice: Choice) {
  const params = new URLSearchParams({ view: 'plans', plan: choice.plan, cycle: choice.cycle })
  return `${routeHash('home')}?${params}`
}
function draftHash(choice: Choice, action: Order['action']) {
  const params = new URLSearchParams({ view: 'checkout', intent: action, plan: choice.plan, cycle: choice.cycle })
  return `${routeHash('home')}?${params}`
}
function completeWebsiteSelection() {
  websiteAccount.value = null
  membershipScene.value = 'personalOnlyMember'
  profile.value = 'personalA'
  history.replaceState(null, '', routeHash('overview'))
  syncRoute()
}
let checkoutExpiryTimer: number | undefined
onMounted(() => {
  if (stripePreview) {
    void fetch('/__stripe-preview/config', { signal: AbortSignal.timeout(4000) })
      .then(response => response.ok ? response.json() : null)
      .then(config => { stripeSandboxAvailable.value = config?.configured === true })
      .catch(() => { stripeSandboxAvailable.value = false })
    try {
      const saved = JSON.parse(sessionStorage.getItem('hfl-stripe-preview-return') ?? 'null')
      const returnedToken = new URLSearchParams(location.search).get('stripePreview')
      const currentCheckout = new URLSearchParams(location.hash.split('?')[1])
      if (saved?.token && (returnedToken === saved.token || (!returnedToken && currentCheckout.get('view') === 'checkout' && currentCheckout.get('order') === saved.order)) &&
        saved.variant === 'hosted' && saved.profile === 'personalA' && membershipScene.value !== 'otherOrgOnlyMember') {
        profile.value = 'personalA'
        if (account.value.orders.some(order => order.id === saved.order && order.action === 'purchase' && ['pending', 'failed'].includes(order.status))) {
          history.replaceState(history.state, '', routeHash('checkout', saved.order))
        }
      }
    } catch { /* Local persistence is optional. */ }
  }
  if (!location.hash) go('home')
  syncRoute()
  window.addEventListener('hashchange', syncRoute)
  window.addEventListener('message', onRecoveryPreviewReady)
  checkoutExpiryTimer = window.setInterval(() => {
    expireCheckoutOrders(account.value, Date.now())
    if (currentOrder.value?.status === 'orderExpired' && (view.value === 'checkout' || view.value === 'hosted-preview')) syncRoute()
  }, 1000)
})
onUnmounted(() => {
  window.removeEventListener('hashchange', syncRoute)
  window.removeEventListener('message', onRecoveryPreviewReady)
  window.clearTimeout(recoveryPreviewTimer)
  window.clearInterval(checkoutExpiryTimer)
})
const view = computed(() => route.value.view)
const activeNavItem = computed(() => view.value === 'restore' ? 'protection' : view.value === 'overview' ? 'overview' : 'configuration')
const recovery = computed(() => personal.value ? recoveryFor(account.value) : null)
const recoveryBanner = computed(() => ['soon', 'lastDay'].includes(recovery.value?.stage ?? '') && !['checkout', 'payment'].includes(view.value))
const showRecoveryPanel = computed(() => !!recovery.value && (view.value === 'usage' || (view.value === 'home' && !showBlockedScheduleCard.value)))
const recoveryTitle = computed(() => recovery.value?.stage === 'ended' ? 'recoveryEndedTitle' : recovery.value?.stage === 'protected' ? 'recoveryProtectedTitle' : view.value === 'home' ? 'recoveryTitle' : 'recoveryExpiredTitle')
const recoveryDate = computed(() => recovery.value ? formatRecoveryDeadline(recovery.value.deadline, locale.value) : '')
const recoveryNoteKey = computed(() => recovery.value?.stage === 'ended' ? 'recoveryEndedNote' : recovery.value?.stage === 'protected' ? 'recoveryProtectedNote' : 'recoveryUntil')
const recoveryNote = computed(() => t(recoveryNoteKey.value, { deadline: recoveryDate.value }))
const recoveryEmailDeadline = computed(() => recovery.value ? formatRecoveryDeadline(recovery.value.deadline, locale.value, 'UTC') : '')
const recoveryPolicy = computed(() => t('recoveryDuration', { days: demoRecoveryDays }))
const canStartRestore = computed(() => recovery.value !== null && ['open', 'soon', 'lastDay'].includes(recovery.value.stage))
const canSwitchToFree = computed(() => !!recovery.value && recovery.value.stage !== 'protected' && account.value.storage <= planFor('free').storage)
const recoveryMailKey = computed(() => !recovery.value || recovery.value.stage === 'protected' ? '' : ({ open: 'recoveryMailOpen', soon: 'recoveryMailSoon', lastDay: 'recoveryMailLastDay', ended: 'recoveryEndedTitle' } as const)[recovery.value.stage])
const recoveryPreviewUrl = computed(() => {
  const params = new URLSearchParams({ lang: locale.value, stage: recovery.value?.stage ?? 'none' })
  if (account.value.storage > 0) params.set('backups', '1')
  return `./personal-subscription-recovery.html?${params}`
})
const recoveryFrame = ref<HTMLIFrameElement>()
const recoveryPrewarmed = ref(false)
const recoveryFrameState = ref<'loading' | 'ready' | 'failed'>('loading')
const recoveryFrameAttempt = ref(0)
let recoveryPreviewTimer: number | undefined
const showRecoveryFrame = computed(() => view.value === 'restore' || (canStartRestore.value && recoveryPrewarmed.value))

function prepareRecoveryPreview() {
  if (canStartRestore.value) recoveryPrewarmed.value = true
}

function onRecoveryPreviewReady(event: MessageEvent) {
  if (event.origin !== window.location.origin || event.source !== recoveryFrame.value?.contentWindow) return
  if (event.data?.type !== 'subscription-recovery-ready' || event.data.search !== new URL(recoveryPreviewUrl.value, location.href).search) return
  window.clearTimeout(recoveryPreviewTimer)
  recoveryFrameState.value = 'ready'
}

watch([showRecoveryFrame, recoveryPreviewUrl, recoveryFrameAttempt], ([show]) => {
  window.clearTimeout(recoveryPreviewTimer)
  recoveryFrameState.value = 'loading'
  if (show) recoveryPreviewTimer = window.setTimeout(() => { recoveryFrameState.value = 'failed' }, 20_000)
}, { immediate: true })
watch(view, (next) => {
  if (next !== 'restore') recoveryPrewarmed.value = false
})
watch(canStartRestore, (allowed) => {
  if (!allowed) recoveryPrewarmed.value = false
})
const showHomeShell = computed(() => view.value === 'home')
const showPayments = computed(() => view.value === 'payments' || (view.value === 'order' && route.value.fromPayments))
const showOrders = computed(() => view.value === 'billing' || (view.value === 'order' && !route.value.fromPayments))
const activeBillingTab = computed(() => showPayments.value ? 'payments' : 'billing')
const orderColumns = ['orderNumber', 'orderDate', 'description', 'amount', 'status', 'action'] as const
const paymentOrderHref = (id: string) => `${routeHash('order', id)}&return=payments`
const subscriptionRecordHref = (id: string) => `${routeHash('subscription-history')}${id ? `&record=${encodeURIComponent(id)}` : ''}`
const subscriptionOrderHref = (id: string, recordId: string) => `${routeHash('order', id)}&return=subscription-history&record=${encodeURIComponent(recordId)}`
function selectSubscriptionRecord(id: string) {
  if (view.value !== 'subscription-history' || (route.value.recordId ?? '') === id) return
  history.replaceState(history.state, '', subscriptionRecordHref(id))
  syncRoute()
}
function openSubscriptionOrder(id: string, recordId: string) {
  history.pushState({ subscriptionOrderOrigin: location.hash }, '', subscriptionOrderHref(id, recordId))
  syncRoute()
}
function closeOrderDrawer() {
  const { recordId, fromPayments } = route.value
  if (!recordId) return go(fromPayments ? 'payments' : 'billing')
  const origin = subscriptionRecordHref(recordId)
  if (history.state?.subscriptionOrderOrigin === origin) {
    history.back()
    return
  }
  history.replaceState(null, '', origin)
  syncRoute()
}
function changeBillingTab(tab: string | number) {
  if (tab !== activeBillingTab.value && (tab === 'billing' || tab === 'payments')) go(tab)
}
const subscriptionSection = computed(() => {
  if (showOrders.value || showPayments.value || view.value === 'checkout' || view.value === 'payment') return 'billing'
  if (view.value === 'usage' || view.value === 'plans' || view.value === 'subscription-history') return view.value
  if (view.value === 'home' || view.value === 'renewal-setup') return 'home'
  return null
})
const subscriptionPageTitle = computed(() => subscriptionLinks.find(item => item.view === subscriptionSection.value)?.label ?? 'account')
watch(subscriptionSection, section => { if (section) subscriptionNavigation.value = true })
function progressSourceView(source: ProgressSource) {
  return source === 'bill' ? 'billing' : 'home'
}
const outcome = ref<Outcome>('paid')
const statusFilter = ref('')
const typeFilter = ref('')
const orderQuery = ref('')
const cancelledBillId = ref('')
function progressAnchor(panel: HTMLElement, source: ProgressSource, orderId: string) {
  return panel.querySelector<HTMLElement>(source === 'bill' ? `[data-bill-order="${CSS.escape(orderId)}"]` : `[data-progress-banner="${CSS.escape(orderId)}"]`)
}
function openPaymentProgress(order: Order, source: ProgressSource) {
  const panel = billingPanel.value
  const anchor = panel && progressAnchor(panel, source, order.id)
  if (!panel || !anchor) return openOrder(order)
  const snapshot: ProgressReturn = {
    source,
    profile: profile.value,
    orderId: order.id,
    offset: anchor.getBoundingClientRect().top - panel.getBoundingClientRect().top,
    typeFilter: typeFilter.value,
    statusFilter: statusFilter.value,
  }
  history.replaceState({ progressReturn: snapshot }, '')
  history.pushState({ progressReturn: snapshot }, '', routeHash('payment', order.id))
  syncRoute()
}
async function restoreProgressSource(snapshot: ProgressReturn) {
  if (snapshot.source === 'bill') {
    typeFilter.value = snapshot.typeFilter
    statusFilter.value = snapshot.statusFilter
  }
  await nextTick()
  const panel = billingPanel.value
  if (!panel || route.value.view !== progressSourceView(snapshot.source) || profile.value !== snapshot.profile) return
  const anchor = progressAnchor(panel, snapshot.source, snapshot.orderId)
  const fallback = snapshot.source === 'bill' ? panel.querySelector<HTMLElement>('.billing-history') : null
  const target = anchor ?? fallback
  panel.scrollTop = target
    ? panel.scrollTop + target.getBoundingClientRect().top - panel.getBoundingClientRect().top - (anchor ? snapshot.offset : 0)
    : 0
  const trigger = anchor?.querySelector<HTMLElement>('[data-progress-trigger]') ?? anchor?.querySelector<HTMLElement>('button')
  const focusTarget = trigger ?? fallback
  focusTarget?.focus({ preventScroll: true })
}
function returnFromPayment() {
  if (progressReturn.value) history.back()
  else go('billing')
}
const dialog = ref<HTMLDialogElement>()
const dialogHeading = ref<HTMLElement>()
const keepOrderButton = ref<HTMLButtonElement>()
const keepScheduleButton = ref<HTMLButtonElement>()
const replacementOrderId = ref<string>()
const modal = ref('')
const confirmingRenewal = ref(false)
const editingRenewalMethod = ref(false)
const changeRenewalMethodButton = ref<HTMLButtonElement>()
const demoRenewalVerification = ref<RenewalCardSetupResult>('verified')
const renewalMethodFeedback = ref('')
const subscriptionFeedback = ref('')
const walletAvailabilityOptions = {
  available: 'demoWalletAvailable',
  applePay: 'demoWalletAppleOnly',
  googlePay: 'demoWalletGoogleOnly',
  unavailable: 'demoWalletUnavailable',
} as const
const walletAvailability = ref<keyof typeof walletAvailabilityOptions>('available')
const availableWallets = computed(() => walletMethods.filter(method =>
  walletAvailability.value === 'available' || walletAvailability.value === method,
))
const submittingPayment = ref(false)
const scheduledPlan = ref<PlanId>('plus')
const subscription = computed(() => account.value.subscription)
const cycle = ref<Cycle>('yearly')
const current = computed(() => planFor(subscription.value?.plan ?? 'free'))
const renewalMethod = computed(() => renewalPaymentMethodFor(subscription.value))
const renewalMethodLabel = computed(() => paymentMethodLabel(renewalMethod.value, subscription.value?.renewalCardLast4))
const replacementCardLast4 = computed(() => subscription.value?.renewalCardLast4 === '8888' ? '4242' : '8888')
function paymentMethodLabel(method?: PaymentMethod | null, last4?: string) {
  return method === 'card' && last4 ? t('maskedVisa', { last4 }) : t(method ?? 'noRenewalMethod')
}
const renewalChoice = computed(() => subscription.value?.scheduled ?? subscription.value)
const renewalBlocked = computed(() => subscription.value?.renewalBlocked === 'storage')
const showBlockedScheduleCard = computed(() => renewalBlocked.value && subscription.value?.status === 'expired' && !!subscription.value.scheduled)
const renewalChoiceFits = computed(() => !renewalChoice.value || account.value.storage <= planFor(renewalChoice.value.plan).storage)
const canEnableAutoRenewal = computed(() => renewalChoiceFits.value && !!renewalMethod.value && !subscription.value?.demoRenewalCardPending)
const scheduledRenewalAtRisk = computed(() => subscription.value?.status === 'active' && subscription.value.autoRenew && !!subscription.value.scheduled && !renewalChoiceFits.value)
const canResumeScheduledRenewal = computed(() => renewalBlocked.value && !!subscription.value?.scheduled && renewalChoiceFits.value)
const visiblePlans = computed(() => publicPlans.filter(plan => route.value.renewalOnly
  ? plan.id !== 'free' && account.value.storage <= plan.storage
  : !subscription.value || plan.id !== 'free'))
const scheduledStorageExcess = computed(() => Math.max(0, Math.round((account.value.storage - planFor(renewalChoice.value?.plan ?? 'free').storage) * 100) / 100))
const nextRenewalDialogPlan = computed(() => ({ plan: scheduledPlan.value, cycle: cycle.value }))
const modalTitle = computed(() => {
  if (modal.value === 'manage') {
    if (!confirmingRenewal.value) return 'renewalSettings'
    return subscription.value?.autoRenew ? 'disableRenewal' : 'enableRenewal'
  }
  if (modal.value === 'schedule') return subscription.value?.scheduled ? 'replaceScheduleTitle' : 'scheduledTitle'
  if (modal.value === 'unschedule') return 'unschedule'
  if (modal.value === 'replaceCheckoutOrder') return 'replaceUpgradeOrderTitle'
  if (modal.value === 'scope') return 'demoOnly'
  return modal.value || 'scenarios'
})
const checkoutDraft = computed(() => route.value.draft && quoteCheckout(account.value, route.value.draft, route.value.draft.action))
const replacementExpiredNotice = ref(false)
watch(checkoutDraft, () => { replacementExpiredNotice.value = false })
const currentOrder = computed(() => checkoutDraft.value ?? account.value.orders.find(order => order.id === route.value.id))
const unpaidCheckout = computed(() => {
  if (view.value !== 'checkout' || inFlight.value) return
  const quote = checkoutDraft.value
  if (quote) return existingCheckoutOrder(account.value, quote, Date.now())
  const order = currentOrder.value
  if (order?.id && ['pending', 'failed'].includes(order.status)) return { order, matches: true }
})
const replacementOrder = computed(() => account.value.orders.find(order => order.id === replacementOrderId.value))
const replacedByOrder = computed(() => {
  const id = currentOrder.value?.replacedByOrderId
  return id ? account.value.orders.find(order => order.id === id) : undefined
})
const checkoutRequiresReplacement = computed(() => !!checkoutDraft.value && !!unpaidCheckout.value && !unpaidCheckout.value.matches)
const checkoutNextStepNote = computed(() => {
  if (inFlight.value || stripeSandboxCheckout.value || checkoutUnavailable.value) return
  if (!checkoutDraft.value || unpaidCheckout.value?.matches) return 'checkoutResumeOrderNext'
  return checkoutRequiresReplacement.value ? 'checkoutConfirmReplacementNext' : 'checkoutCreateOrderNext'
})
const checkoutTax = computed(() => demoCheckoutTaxBreakdown(currentOrder.value?.amount ?? 0))
const configuredSupportEmail = String(import.meta.env.VITE_BILLING_SUPPORT_EMAIL ?? '').trim()
const hasConfiguredSupportEmail = /^[^\s@?&:]+@[^\s@?&:]+\.[^\s@?&:]+$/.test(configuredSupportEmail)
const billingSupportEmail = hasConfiguredSupportEmail ? configuredSupportEmail : 'billing@example.invalid'
const billingSupportSubject = computed(() => t('billingSupportSubject', { order: currentOrder.value?.id ?? '—' }))
const billingSupportBody = computed(() => {
  const order = currentOrder.value
  return order?.id ? t('billingSupportBody', { order: order.id, plan: orderTitle(order), amount: billingMoney(order.amount), status: t(order.status) }) : ''
})
const billingSupportFields = computed(() => [
  { label: 'billingSupportEmail', value: billingSupportEmail, action: 'copyBillingSupportEmail' },
  { label: 'billingSupportSubjectLabel', value: billingSupportSubject.value, action: 'copyBillingSupportSubject' },
  { label: 'billingSupportBodyLabel', value: billingSupportBody.value, action: 'copyBillingSupportBody' },
] as const)
type BillingSupportField = (typeof billingSupportFields.value)[number]
const billingSupportFeedback = ref<{ label: BillingSupportField['label']; failed: boolean }>()
const awaitingReconciliation = computed(() => account.value.orders.find(order => order.status === 'processing' && order.demoAwaitingReconciliation))
const paymentStillPending = ref(false)
watch([view, currentOrder, () => currentOrder.value?.status], () => { paymentStillPending.value = false })
function refreshPaymentStatus(order: Order) {
  refreshDemoPayment(account.value, order)
  paymentStillPending.value = order.status === 'processing' && !!order.demoAwaitingReconciliation
}
function runDemoReconciliation() {
  const order = awaitingReconciliation.value
  if (!order) return
  reconcileDemoPayment(account.value, order)
  dialog.value?.close()
}
async function copyBillingSupport(field: BillingSupportField) {
  try {
    await copyTextToClipboard(field.value, dialog.value ?? undefined)
    billingSupportFeedback.value = { label: field.label, failed: false }
  } catch {
    billingSupportFeedback.value = { label: field.label, failed: true }
  }
}
async function copyOrderNumber(orderId: string) {
  try {
    await copyTextToClipboard(orderId)
    notifySuccess({ message: t('billingSupportCopied', { field: t('orderNumber') }), dedupeKey: 'subscription:copy-order-number:success' })
  } catch {
    notifyError({ message: t('billingSupportCopyFailed', { field: t('orderNumber') }), dedupeKey: 'subscription:copy-order-number:error' })
  }
}
watch([view, currentOrder, () => currentOrder.value?.demoConfirmOnRefresh], ([currentView, order, autoConfirm], _previous, onCleanup) => {
  if (currentView !== 'payment' || !order || !autoConfirm) return
  const timer = window.setTimeout(() => refreshDemoPayment(account.value, order), 2500)
  onCleanup(() => window.clearTimeout(timer))
})
const checkoutOrder = computed(() => {
  const order = currentOrder.value
  return (view.value === 'checkout' || view.value === 'hosted-preview') && order && ['pending', 'failed'].includes(order.status) ? order : undefined
})
const checkoutUnavailable = ref(false)
watch([view, checkoutOrder, demoCheckoutUnavailable], () => { checkoutUnavailable.value = false })
const stripeSandboxCheckout = computed(() => useStripeSandbox.value && view.value === 'checkout' && !!checkoutOrder.value?.id && checkoutOrder.value.action === 'purchase')
const hostedContinue = ref<HTMLButtonElement>()
function continueToHostedPayment() {
  const order = checkoutOrder.value
  if (!order || view.value !== 'checkout') return
  if (checkoutDraft.value) return submitDraft()
  if (!ensurePayable(order)) return
  openHostedPayment(order)
}
function openHostedPayment(order: Order) {
  if (useStripeSandbox.value && order.action === 'purchase' && route.value.id !== order.id) return go('checkout', order.id)
  if (demoCheckoutUnavailable.value) {
    if (route.value.id !== order.id || view.value !== 'checkout') go('checkout', order.id)
    checkoutUnavailable.value = true
    return
  }
  go('hosted-preview', order.id)
}
function ensurePayable(order: Order) {
  expireCheckoutOrders(account.value, Date.now())
  if (order.id && ['pending', 'failed'].includes(order.status) && !inFlight.value) return true
  if (inFlight.value) openOrder(inFlight.value)
  else if (order.id) go('payment', order.id)
  return false
}
const checkoutCycles = ['monthly', 'yearly'] as const
function selectCheckoutCycle(order: Order, interval: Cycle) {
  if (view.value !== 'checkout' || checkoutOrder.value !== order || submittingPayment.value || stripeActive.value) return
  if (!checkoutDraft.value || order.action !== 'purchase' || order.cycle === interval) return
  const choice = { plan: order.plan, cycle: interval }
  const existing = existingCheckoutOrder(account.value, quoteCheckout(account.value, choice, order.action), Date.now())
  const hash = existing?.matches ? routeHash('checkout', existing.order.id) : draftHash(choice, order.action)
  history.replaceState(history.state, '', hash)
  syncRoute()
}
function backFromHostedPreview(order: Order) {
  history.replaceState(history.state, '', routeHash('checkout', order.id))
  syncRoute()
  void nextTick(() => hostedContinue.value?.focus())
}
const stripeInvoices = new WeakMap<Order, string>()
function completeStripePreview(order: Order, charge: StripePreviewCharge, autoRenew: boolean) {
  if (checkoutOrder.value !== order) return
  const { invoiceUrl, ...payment } = charge
  order.autoRenewRequested = autoRenew
  settle(account.value, order, 'paid', payment)
  if (invoiceUrl && order.charge?.source === 'stripe') stripeInvoices.set(order, invoiceUrl)
  go('payment', order.id)
}
const canChangeCheckoutPlan = computed(() => !!checkoutDraft.value && checkoutDraft.value.action !== 'renewal')
function changeCheckoutPlan() {
  const order = checkoutOrder.value
  if (!order || !canChangeCheckoutPlan.value || submittingPayment.value) return
  location.hash = plansHash(order)
  syncRoute()
}
function submitDraft(confirmedReplacement?: string) {
  const quote = checkoutDraft.value
  if (!quote || submittingPayment.value) return
  if (inFlight.value) return openOrder(inFlight.value)
  const active = subscription.value?.status === 'active'
  if (account.value.storage > planFor(quote.plan).storage ||
    (quote.action === 'purchase' && (!!subscription.value || quote.plan === 'max')) ||
    (quote.action === 'upgrade' && (!active || quote.cycle !== subscription.value?.cycle || planFor(quote.plan).storage <= current.value.storage || quote.plan === 'max')) ||
    (quote.action === 'renewal' && (!subscription.value || active || (quote.plan === 'max' && (subscription.value.scheduled ?? subscription.value).plan !== 'max')))) return go('plans')
  const result = submitCheckoutOrder(account.value, quote, Date.now(), confirmedReplacement)
  if (result.kind === 'replace') {
    replacementOrderId.value = result.order.id
    openModal('replaceCheckoutOrder')
    return
  }
  if (result.kind === 'progress') return openOrder(result.order)
  if (result.kind === 'expired') {
    replacementExpiredNotice.value = true
    return
  }
  openHostedPayment(result.order)
}
const standardMethod: PaymentMethod = 'card'
const standardAutoRenew = computed(() => !!checkoutOrder.value && checkoutAutoRenewal(checkoutOrder.value, subscription.value, standardMethod))
const orderPayment = computed(() => {
  if (!currentOrder.value) return null
  const { status } = currentOrder.value
  switch (billingRecordFor(status).amount) {
    case 'billAmountDue': return { amountLabel: 'amountDue', status: 'pending', tone: 'warning' }
    case 'billAmountPaid': return { amountLabel: 'amountPaid', status: 'paid', tone: 'success' }
    case 'billPaymentUnconfirmed': return { amountLabel: null, status: 'billPaymentUnconfirmed', tone: 'info' }
    case 'billNotCharged': return { amountLabel: null, status: 'billNotCharged', tone: 'neutral' }
  }
})
const paymentResultTitle = computed(() => {
  const order = currentOrder.value
  if (!order) return ''
  switch (order.status) {
    case 'paid': return order.action === 'upgrade' ? 'upgradeSuccess' : 'success'
    case 'failed': return 'failedTitle'
    case 'activating': return 'opening'
    case 'processing': return 'confirmPayment'
    default: return order.status
  }
})
const orderPeriod = computed(() => {
  const status = currentOrder.value?.status
  if (status === 'paid') return { start: 'effectiveDate', end: 'periodEnd' }
  if (status === 'pending' || status === 'processing' || status === 'activating' || status === 'activationIssue') {
    return { start: 'expectedEffectiveDate', end: 'expectedPeriodEnd' }
  }
  return null
})
const inFlight = computed(() => account.value.orders.find(isAwaitingCompletion))
const tokenResetDate = computed(() => nextTokenResetDate(account.value.today))
const canDemoTokenReset = computed(() => !account.value.orders.some(order => order.status === 'pending' || isAwaitingCompletion(order)) && (
  !subscription.value || (subscription.value.status === 'active' && tokenResetDate.value < subscription.value.end)
))
const pending = computed(() => inFlight.value ?? account.value.orders.find(order => ['pending', 'failed'].includes(order.status)))
const mergedRenewalFailure = computed(() => isFailedRenewalForSubscription(subscription.value, pending.value))
const orderBannerCopy: Partial<Record<Order['status'], { title: string; action: string; note?: string }>> = {
  pending: { title: 'orderAwaitingPayment', action: 'stripeContinue' },
  processing: { title: 'confirmPayment', action: 'billViewProgress' },
  activating: { title: 'opening', action: 'billViewProgress' },
  activationIssue: { title: 'activationIssue', action: 'viewActivationProgress', note: 'billDoNotPayAgain' },
  failed: { title: 'orderPaymentFailed', action: 'retryOrderPayment', note: 'billNotCharged' },
}
const pendingBanner = computed(() => pending.value && orderBannerCopy[pending.value.status])
const renewalReminder = computed(() => scheduledRenewalAtRisk.value || inFlight.value || pending.value?.action === 'renewal' ? null : renewalReminderFor(account.value))
const renewalReminderText = computed(() => {
  const reminder = renewalReminder.value
  if (!reminder) return ''
  const when = t('renewalInDays', reminder.days)
  return t(reminder.automatic ? 'autoRenewalSoon' : 'manualRenewalSoon', { when })
})
const filteredOrders = computed(() => {
  const query = orderQuery.value.trim().toUpperCase()
  return account.value.orders.filter(order => (!query || order.id.toUpperCase().includes(query)) &&
    (!statusFilter.value || order.status === statusFilter.value) && (!typeFilter.value || order.action === typeFilter.value))
})
function refreshBilling() {
  const dedupeKey = `subscription:refresh-billing:${profile.value}`
  try {
    const saved = readSavedAccounts()
    if (saved && Array.isArray(saved.personalA?.orders)) accounts.value = saved
    else if (saved) throw new Error('Invalid saved accounts')
    notifySuccess({ message: t('billingRefreshed'), dedupeKey: `${dedupeKey}:success` })
  } catch {
    notifyError({ message: t('billingRefreshFailed'), dedupeKey: `${dedupeKey}:error` })
  }
}
function clearBillingFilters() {
  orderQuery.value = ''
  statusFilter.value = ''
  typeFilter.value = ''
}
async function returnToCancelledBill(order: Order) {
  const currentProfile = profile.value
  cancelledBillId.value = order.id
  if (statusFilter.value && statusFilter.value !== order.status) statusFilter.value = ''
  if (typeFilter.value && typeFilter.value !== order.action) typeFilter.value = ''
  history.replaceState(null, '', routeHash('billing'))
  syncRoute()
  await nextTick()
  const panel = billingPanel.value
  if (!panel || view.value !== 'billing' || profile.value !== currentProfile) return
  const row = progressAnchor(panel, 'bill', order.id)
  row?.scrollIntoView({ block: 'center', inline: 'nearest' })
  row?.querySelector('button')?.focus({ preventScroll: true })
}
function createUsageSnapshot() {
  const { storage, totalTokens, input, output, usageStatus } = account.value
  return { storage, totalTokens, input, output, usageStatus, generatedAt: new Date().toISOString() }
}
const usageSnapshot = ref(createUsageSnapshot())
const usageRenewalStorageNote = computed(() => {
  const scheduled = subscription.value?.scheduled
  if (!showBlockedScheduleCard.value || !scheduled) return ''
  const limit = planFor(scheduled.plan).storage
  const excess = usageSnapshot.value.storage - limit
  return excess > 0 ? t('usageRenewalStorageLimit', { plan: t(scheduled.plan), limit: size(limit), excess: size(excess) }) : ''
})
function refreshUsage() {
  usageSnapshot.value = createUsageSnapshot()
}
watch([view, createUsageSnapshot], ([currentView, snapshot]) => {
  if (currentView === 'usage') usageSnapshot.value = snapshot
})
const inactive = computed(() => subscription.value !== null && subscription.value.status !== 'active')
const number = (value: number) => new Intl.NumberFormat(locale.value).format(value)
const usd = computed(() => new Intl.NumberFormat(locale.value, { style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol' }))
const money = (value: number) => usd.value.format(value)
const billingMoney = money
const orderPaymentAmountIsConfirmed = (order: Order) => billingRecordFor(order.status).amount === 'billAmountPaid'
function paidAmount(order: Order) {
  const charge = order.charge
  return charge?.amount !== undefined && charge.currency
    ? new Intl.NumberFormat(locale.value, { style: 'currency', currency: charge.currency, currencyDisplay: 'code' }).format(charge.amount)
    : t('paymentAmountUnavailable')
}
const orderIssueReason = computed(() => {
  const order = currentOrder.value
  if (order?.issue) return order.issue.reason
  if (order?.status === 'failed') return 'paymentFailedNote'
  if (order?.status === 'cancelled') return 'orderCancelledNotice'
  if (order?.status === 'superseded') return 'supersededNote'
  if (order?.status === 'orderExpired') return 'orderExpiredNote'
  return undefined
})
const size = (value: number) => value === 0 ? '0 B' : value === 1000 ? '1 TB' : `${number(value)} GB`
const date = (value: string) => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(`${value}T00:00Z`))
const dateTime = (value: string) => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'medium', hour12: false, timeZone: 'UTC' }).format(new Date(value))
const paymentDeadline = (value: number) => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(value)
const orderCreatedAt = (order: Order) => order.createdAt ? dateTime(order.createdAt) : date(order.date)
const orderPaidAt = (order: Order) => order.paidAt ? dateTime(order.paidAt) : order.settledOn ? date(order.settledOn) : ''
const orderTitle = (choice: Choice) => `${t(choice.plan)} · ${t(choice.cycle)}`
const scheduleFeedback = computed(() => ['scheduleSaved', 'scheduleReplaced'].includes(subscriptionFeedback.value))
const subscriptionFeedbackText = computed(() => {
  const feedback = subscriptionFeedback.value
  if (feedback !== 'scheduleSaved' && feedback !== 'scheduleReplaced') return feedback ? t(feedback) : ''
  const currentSubscription = subscription.value
  if (currentSubscription?.status !== 'active' || !currentSubscription.scheduled) return ''
  return t(feedback, {
    plan: orderTitle(currentSubscription.scheduled),
    timing: t(currentSubscription.autoRenew ? 'scheduleSavedAutomaticTiming' : 'scheduleSavedManualTiming', { date: date(currentSubscription.end) }),
  })
})
const formatCyclePrice = (value: number, cycle: Cycle) => `${billingMoney(value)} ${t(cycle === 'yearly' ? 'yearRate' : 'monthRate')}`
const checkoutUpgrade = computed(() => checkoutOrder.value?.action === 'upgrade')
const upgradeComparison = computed(() => {
  if (!checkoutUpgrade.value || !checkoutOrder.value || !subscription.value) return []
  const target = planFor(checkoutOrder.value.plan)
  return [
    { label: 'planStorageCapacity', previous: size(current.value.storage), target: size(target.storage) },
    { label: 'checkoutTokenQuota', previous: number(current.value.tokens), target: number(target.tokens) },
  ]
})
const recurringPrice = (choice: Choice) => formatCyclePrice(planPrice(choice), choice.cycle)
const comparisonDelta = (difference: number, format: (value: number) => string) =>
  difference === 0 ? undefined : { increased: difference > 0, amount: format(Math.abs(difference)) }
const scheduledComparison = computed(() => {
  const previous = subscription.value
  const scheduled = previous?.scheduled
  if (!previous || !scheduled) return []
  const target = planFor(scheduled.plan)
  const priceDifference = Math.round((planPrice(scheduled) - planPrice(previous)) * 100) / 100
  return [
    {
      label: 'billingCyclePrice', previous: recurringPrice(previous), scheduled: recurringPrice(scheduled),
      delta: scheduled.cycle === previous.cycle ? comparisonDelta(priceDifference, value => formatCyclePrice(value, scheduled.cycle)) : undefined,
    },
    {
      label: 'planStorageCapacity', previous: size(current.value.storage), scheduled: size(target.storage),
      delta: comparisonDelta(target.storage - current.value.storage, size),
    },
    {
      label: 'checkoutTokenQuota', previous: number(current.value.tokens), scheduled: number(target.tokens),
      delta: comparisonDelta(target.tokens - current.value.tokens, number),
    },
  ]
})
const renewalSchedule = (order: Order) => t('checkoutRenewalSchedule', {
  date: date(order.end), price: billingMoney(order.price), interval: t(order.cycle === 'yearly' ? 'yearRate' : 'monthRate'),
})
const checkoutRenewalNote = (order: Order) => order.action === 'upgrade'
  ? standardAutoRenew.value ? `${t('checkoutUpgradeKeepsPeriod')} ${renewalSchedule(order)}` : t('checkoutUpgradeKeepsRenewalOff')
  : standardAutoRenew.value ? renewalSchedule(order) : t('oneTimePayment')
const meters = computed(() => {
  const { storage, totalTokens, input, output, usageStatus } = view.value === 'usage' ? usageSnapshot.value : account.value
  const tokens = usageStatus === 'complete' || usageStatus === 'partial' ? totalTokens : null
  const complete = usageStatus === 'complete' && tokens !== null
  const remaining = complete ? t('remaining', { count: number(Math.max(0, current.value.tokens - tokens)) }) : ''
  const tokenNote = !complete ? t(`usage_${usageStatus === 'complete' ? 'unknown' : usageStatus}`)
    : remaining
  const storageRemaining = size(Math.max(0, Math.round((current.value.storage - storage) * 100) / 100))
  const upgradeAction = subscription.value ? 'viewHigherPlans' : 'viewPaidPlans'
  const storageFull = storage >= current.value.storage
  const tokensFull = complete && tokens >= current.value.tokens
  const canUpgradeStorage = publicPlans.some(plan => plan.storage > Math.max(current.value.storage, storage))
  const canUpgradeTokens = publicPlans.some(plan => plan.tokens > current.value.tokens && plan.storage >= storage)
  const percent = (used: number, limit: number) => used >= limit ? 100 : Math.floor(used / limit * 100)
  const storageNotice = storageFull ? 'storageLimit' : nearingQuota(storage, current.value.storage) ? 'storageNearLimit' : null
  const storageUpgradeAction = !inactive.value && canUpgradeStorage && storageNotice
    ? storageFull ? upgradeAction : 'viewLargerStoragePlans'
    : null
  const tokenNotice = !complete ? null : tokensFull
    ? !subscription.value ? 'freeTokenLimit' : canUpgradeTokens ? 'tokenLimit' : 'maxTokenLimit'
    : nearingQuota(tokens, current.value.tokens) ? 'tokenNearLimit' : null
  const tokenUpgradeAction = canUpgradeTokens && tokenNotice
    ? tokensFull ? upgradeAction : 'viewHigherAITokenPlans'
    : null
  return [
    { key: 'storage', label: t('usedStorage'), used: size(storage), limit: inactive.value ? null : size(current.value.storage), percent: inactive.value ? null : percent(storage, current.value.storage), full: storageFull, notice: inactive.value ? null : storageNotice, upgradeAction: storageUpgradeAction, note: inactive.value ? null : t('capacity', { remaining: storageRemaining }) },
    ...(!inactive.value ? [{ key: 'gateway', label: t('publicGatewayCapacity'), used: '0 MiB', limit: `${publicGatewayCapacityMiB} MiB`, percent: 0, full: false, note: null }] : []),
    inactive.value
      ? { key: 'token', label: t('aiAccess'), used: t('aiAccessPaused'), limit: null, percent: null, full: false, note: null }
      : { key: 'token', label: t('tokenUsage'), used: tokens === null ? '—' : number(tokens), limit: number(current.value.tokens), percent: complete ? percent(tokens, current.value.tokens) : null, full: tokensFull, notice: tokenNotice, upgradeAction: tokenUpgradeAction, note: tokenNote, breakdown: { input: tokens === null ? '—' : number(input), output: tokens === null ? '—' : number(output) } },
  ]
})
function openModal(key: string) {
  if (accountMenu.value) accountMenu.value.open = false
  if (key === 'billingSupport') billingSupportFeedback.value = undefined
  subscriptionFeedback.value = ''
  confirmingRenewal.value = false
  editingRenewalMethod.value = false
  renewalMethodFeedback.value = ''
  modal.value = key
  dialog.value?.showModal()
  if (key === 'cancelOrder' || key === 'replaceCheckoutOrder') void nextTick(() => keepOrderButton.value?.focus())
  if (key === 'schedule') void nextTick(() => keepScheduleButton.value?.focus())
}
function setRenewalConfirmation(confirming: boolean) {
  confirmingRenewal.value = confirming
  editingRenewalMethod.value = false
  void nextTick(() => dialogHeading.value?.focus())
}
function setRenewalMethodEditing(editing: boolean) {
  renewalMethodFeedback.value = ''
  editingRenewalMethod.value = editing
  if (!editing) void nextTick(() => changeRenewalMethodButton.value?.focus())
}
function startHostedRenewalSetup() {
  if (subscription.value?.status !== 'active' || subscription.value.demoRenewalCardPending) return
  const returnToEnableRenewal = confirmingRenewal.value && !subscription.value.autoRenew
  dialog.value?.close()
  location.hash = `${routeHash('renewal-setup')}${returnToEnableRenewal ? '&return=enable-renewal' : ''}`
  syncRoute()
}
function returnFromRenewalSetup(feedback: string) {
  const returnToEnableRenewal = new URLSearchParams(location.hash.split('?')[1]).get('return') === 'enable-renewal'
  history.replaceState(null, '', routeHash('home'))
  syncRoute()
  void nextTick(() => {
    openModal('manage')
    confirmingRenewal.value = returnToEnableRenewal && subscription.value?.autoRenew === false
    renewalMethodFeedback.value = feedback
    dialogHeading.value?.focus()
  })
}
function saveHostedRenewalCard() {
  if (view.value !== 'renewal-setup' || subscription.value?.status !== 'active') return
  const result = demoRenewalVerification.value
  demoRenewalVerification.value = 'verified'
  submitDemoRenewalCard(subscription.value, replacementCardLast4.value, result)
  returnFromRenewalSetup(result === 'failed' ? 'renewalVerificationFailed' : result === 'verified' ? 'renewalMethodUpdated' : '')
}
function refreshRenewalCard() {
  if (subscription.value && confirmDemoRenewalCard(subscription.value)) {
    renewalMethodFeedback.value = 'renewalMethodUpdated'
    void nextTick(() => changeRenewalMethodButton.value?.focus())
  }
}
function openOrder(order: Order) {
  go(['pending', 'failed'].includes(order.status) ? 'checkout' : isAwaitingCompletion(order) ? 'payment' : 'order', order.id)
}
function viewOriginalOrder(order: Order) {
  const draft = route.value.draft
  if (!draft) return openOrder(order)
  const params = new URLSearchParams({ plan: draft.plan, cycle: draft.cycle, intent: draft.action })
  location.hash = `${routeHash('checkout', order.id)}&${params}`
  syncRoute()
}
function backFromCheckout() {
  const draft = route.value.draft
  const restore = route.value.returnDraft
  if (restore) {
    location.hash = draftHash(restore, restore.action)
    syncRoute()
  } else if (draft) {
    location.hash = plansHash(draft)
    syncRoute()
  } else go('home')
}
const unavailablePlanActions = ['current', 'alreadyScheduled', 'insufficientStorage']
function planAction(plan: PlanId) {
  const active = subscription.value?.status === 'active' ? subscription.value : undefined
  if (plan === 'free' || (active?.plan === plan && active.cycle === cycle.value)) return 'current'
  const switchesNextPeriod = active && (planFor(plan).storage < current.value.storage || cycle.value !== active.cycle)
  if (switchesNextPeriod && active.scheduled?.plan === plan && active.scheduled.cycle === cycle.value) return 'alreadyScheduled'
  if (account.value.storage > planFor(plan).storage) return 'insufficientStorage'
  if (inFlight.value) return 'check'
  if (active) return switchesNextPeriod ? 'switchNextPeriod' : 'upgradeNow'
  return subscription.value ? 'renew' : 'subscribe'
}
function planCheckoutAction(action: ReturnType<typeof planAction>): Order['action'] {
  return action === 'upgradeNow' ? 'upgrade' : action === 'renew' ? 'renewal' : 'purchase'
}
function planButton(plan: PlanId) {
  const action = planAction(plan)
  const name = t(plan)
  const disabled = unavailablePlanActions.includes(action)
  if (action === 'subscribe' || action === 'renew' || action === 'upgradeNow') {
    const quote = quoteCheckout(account.value, { plan, cycle: cycle.value }, planCheckoutAction(action))
    if (existingCheckoutOrder(account.value, quote, Date.now())?.matches) {
      return { disabled, label: t('continue'), accessibleName: t('planButtonLabel', { action: t('continue'), plan: name }) }
    }
    if (action === 'subscribe') {
      const label = t('chooseSubscriptionPlan', { plan: name })
      return { disabled, label, accessibleName: label }
    }
  }
  const label = t(action)
  return { disabled, label, accessibleName: t('planButtonLabel', { action: label, plan: name }) }
}
function pick(plan: PlanId) {
  if (!publicPlans.some(item => item.id === plan)) return
  const action = planAction(plan)
  if (unavailablePlanActions.includes(action)) return
  if (inFlight.value) {
    openOrder(inFlight.value)
    return
  }
  if (action === 'switchNextPeriod') {
    scheduledPlan.value = plan
    openModal('schedule')
    return
  }
  openPlanCheckout({ plan, cycle: cycle.value }, planCheckoutAction(action))
}
function openPlanCheckout(choice: Choice, action: Order['action']) {
  const existing = existingCheckoutOrder(account.value, quoteCheckout(account.value, choice, action), Date.now())
  if (existing?.matches) return openOrder(existing.order)
  location.hash = draftHash(choice, action)
  syncRoute()
}
function renew() {
  if (!subscription.value || subscription.value.status === 'active') return
  if (inFlight.value) return openOrder(inFlight.value)
  if (!renewalChoiceFits.value || (renewalBlocked.value && !canResumeScheduledRenewal.value)) return go('plans')
  const choice = subscription.value.scheduled ?? subscription.value
  openPlanCheckout(choice, 'renewal')
}
function cancelledBillAction(order: Order) {
  if (order.status !== 'cancelled' || order.id !== cancelledBillId.value) return null
  if (inFlight.value || order.cycle !== cycle.value) return 'viewEligiblePlans'
  const choice = renewalChoice.value
  if (order.action === 'renewal' && choice?.plan === order.plan && choice.cycle === order.cycle && renewalChoiceFits.value && (!renewalBlocked.value || canResumeScheduledRenewal.value)) return 'renew'
  if (!publicPlans.some(plan => plan.id === order.plan)) return 'viewEligiblePlans'
  const action = planAction(order.plan)
  if ((order.action === 'purchase' && action === 'subscribe') || (order.action === 'upgrade' && action === 'upgradeNow') || (order.action === 'renewal' && action === 'renew')) return 'reorder'
  return 'viewEligiblePlans'
}
function reorderCancelledBill(order: Order) {
  const action = cancelledBillAction(order)
  if (!action) return
  cancelledBillId.value = ''
  if (action === 'renew') renew()
  else if (action === 'reorder') pick(order.plan)
  else go('plans')
}
async function payHostedDemo(order: Order, method: PaymentMethod) {
  if (view.value !== 'hosted-preview') return false
  if (submittingPayment.value || !ensurePayable(order)) return false
  submittingPayment.value = true
  try {
    await nextTick()
    if (checkoutOrder.value !== order || !ensurePayable(order)) return false
    order.autoRenewRequested = checkoutAutoRenewal(order, subscription.value, method)
    order.paymentMethod = method
    submitDemoPayment(account.value, order, demoMissingPaymentWebhook.value ? 'awaitingReconciliation' : outcome.value)
    go('payment', order.id)
    return true
  } finally {
    submittingPayment.value = false
  }
}

function switchProfile(value: typeof profiles[number]) {
  if (value === profile.value) return
  subscriptionFeedback.value = ''
  cancelledBillId.value = ''
  profile.value = value
  cycle.value = 'yearly'
  outcome.value = 'paid'
  walletAvailability.value = 'available'
  clearBillingFilters()
  dialog.value?.close()
  go('overview')
}
function selectMembershipScene(value: MembershipScene) {
  membershipScene.value = value
  switchProfile(value === 'otherOrgOnlyMember' ? 'organizationMember' : 'personalA')
  if (canSwitchOrganization.value) dialog.value?.close()
}
async function requestPersonalOrganization() {
  if (await organizationSwitcher.value?.chooseOrganization('personalA')) go('home')
}
function changePlan() {
  go('plans')
}
function selectScenario(scene: typeof scenarios[number]) {
  if (scene !== loadedScenario.value) loadScenario(scene)
}
function reloadScenario() {
  if (loadedScenario.value) loadScenario(loadedScenario.value)
}
function loadScenario(scene: typeof scenarios[number]) {
  subscriptionFeedback.value = ''
  cancelledBillId.value = ''
  const next = newAccount()
  if (scene === 'demoCheckoutUnavailable' || scene === 'demoMissingPaymentWebhook') {
    const order = createOrder(next, { plan: 'plus', cycle: 'yearly' }, 'purchase')
    account.value = { ...next, loadedScenario: scene }
    checkoutUnavailable.value = false
    cycle.value = 'yearly'
    outcome.value = 'paid'
    dialog.value?.close()
    go('checkout', order.id)
    return
  }
  if (scene === 'demoUsageFreeExhausted') {
    next.totalTokens = planFor('free').tokens
    next.input = next.totalTokens
  } else if (scene === 'demoUsageFreeStorageFull') {
    next.storage = planFor('free').storage
  } else if (scene !== 'resetDemo') {
    const scheduledStorageExceeded = scene === 'demoScheduledStorageWarning' || scene === 'demoScheduledStorageBlocked'
    const scheduled = scene === 'demoScheduled' || scheduledStorageExceeded
    const renewal = renewalScenarios[scene]
    const order = createOrder(next, { plan: scheduled ? 'pro' : 'plus', cycle: renewal?.cycle ?? 'monthly' }, 'purchase')
    if (scene === 'demoActivating' || scene === 'demoActivationIssue') settle(next, order, scene === 'demoActivating' ? 'activating' : 'activationIssue')
    else if (scene !== 'demoPending') {
      settle(next, order, 'paid')
      if (renewal && next.subscription) next.subscription.autoRenew = renewal.autoRenew
      if (renewal?.days !== undefined && next.subscription) {
        const reminderDate = new Date(next.subscription.end)
        reminderDate.setUTCDate(reminderDate.getUTCDate() - renewal.days)
        advanceAccountDate(next, reminderDate.toISOString().slice(0, 10))
      }
      const plan = planFor(order.plan)
      next.storage = scheduledStorageExceeded ? 105 : scene === 'demoStorage' ? plan.storage + 5 : scene === 'demoUsageNearLimits' ? plan.storage * 0.95 : 28.6
      if (scene === 'demoTokens' || scene === 'demoUsageNearLimits') {
        next.totalTokens = scene === 'demoTokens' ? plan.tokens : Math.floor(plan.tokens * 0.95)
        next.input = Math.floor(next.totalTokens * 0.7)
        next.output = next.totalTokens - next.input
      } else {
        next.input = 80_000
        next.output = 32_000
        next.totalTokens = 116_000
      }
      if (scene === 'demoUsagePartial') next.usageStatus = 'partial'
      if (scene === 'demoUsageSyncing' || scene === 'demoUsageUnknown') {
        next.usageStatus = scene === 'demoUsageSyncing' ? 'syncing' : 'unknown'
        next.totalTokens = null
      }
      if (scheduled) setScheduledChange(next, { plan: 'plus', cycle: 'monthly' })
      if (scene === 'demoScheduledStorageBlocked') nextRenewal(next, 'paid')
      if (scene === 'demoOverdue') nextRenewal(next, 'failed')
      const recoveryOffset: Partial<Record<typeof scenarios[number], number>> = { demoRecoveryOpen: 0, demoRecoverySoon: 23, demoRecoveryLastDay: 29, demoRecoveryEnded: 30, demoRecoveryProtected: 23, demoRecoveryFreeEligible: 0 }
      const offset = recoveryOffset[scene]
      if (offset !== undefined && next.subscription) {
        next.subscription.autoRenew = false
        nextRenewal(next, 'paid')
        advanceAccountDate(next, addDays(next.today, offset))
        if (scene === 'demoRecoveryProtected') settle(next, createOrder(next, next.subscription, 'renewal'), 'activationIssue')
        if (scene === 'demoRecoveryFreeEligible') next.storage = 0.8
      }
    }
  }
  account.value = { ...next, loadedScenario: scene }
  cycle.value = 'yearly'
  outcome.value = 'paid'
  dialog.value?.close()
  go(scene.startsWith('demoUsage') ? 'usage' : 'home')
}
function confirmModal() {
  const activeSubscription = subscription.value
  if (modal.value === 'replaceCheckoutOrder') {
    dialog.value?.close()
    submitDraft(replacementOrderId.value)
    return
  } else if (modal.value === 'schedule' && activeSubscription?.status === 'active' && !inFlight.value) {
    const choice = nextRenewalDialogPlan.value
    if (account.value.storage > planFor(choice.plan).storage) return
    const feedback = activeSubscription.scheduled ? 'scheduleReplaced' : 'scheduleSaved'
    if (!setScheduledChange(account.value, choice)) {
      dialog.value?.close()
      return
    }
    subscriptionFeedback.value = feedback
  } else if (modal.value === 'manage' && confirmingRenewal.value && activeSubscription?.status === 'active') {
    if (!activeSubscription.autoRenew && !canEnableAutoRenewal.value) return
    activeSubscription.autoRenew = !activeSubscription.autoRenew
    subscriptionFeedback.value = activeSubscription.autoRenew ? 'renewalEnabled' : 'renewalDisabled'
  } else if (modal.value === 'unschedule' && activeSubscription?.scheduled) {
    setScheduledChange(account.value)
    subscriptionFeedback.value = ''
    notifySuccess({ message: t('scheduleRemoved'), dedupeKey: `subscription:schedule-removed:${profile.value}` })
  } else if (modal.value === 'cancelOrder' && checkoutOrder.value?.id && !submittingPayment.value) {
    const order = checkoutOrder.value
    setOrderIssue(account.value, order, 'cancelled')
    dialog.value?.close()
    void returnToCancelledBill(order)
    return
  } else if (modal.value === 'switchFree' && canSwitchToFree.value) {
    if (!switchToFree(account.value)) return
  } else {
    return
  }
  dialog.value?.close()
  go('home')
}
</script>

<template>
  <WebsiteLogin v-if="websiteSignIn" :pricing-url="websitePricing" @continue="completeWebsiteSelection" />
  <StripeHostedDemo
    v-else-if="view === 'renewal-setup' && subscription"
    :title="t('changeRenewalMethodTitle')"
    :renewal="t('stripeRenewalSetupNote')"
    :setup-card-number="`•••• •••• •••• ${replacementCardLast4}`"
    @back="returnFromRenewalSetup('renewalMethodUnchanged')"
    @pay="saveHostedRenewalCard"
  />
  <StripeHostedDemo
    v-else-if="view === 'hosted-preview' && checkoutOrder"
    :title="orderTitle(checkoutOrder)"
    :total="billingMoney(checkoutOrder.amount)"
    :subtotal="billingMoney(checkoutTax.subtotal)"
    :tax="billingMoney(checkoutTax.tax)"
    :renewal="checkoutRenewalNote(checkoutOrder)"
    :auto-renew="standardAutoRenew"
    :upgrade="checkoutOrder.action === 'upgrade'"
    :deadline="checkoutOrder.expiresAt ? paymentDeadline(checkoutOrder.expiresAt) : undefined"
    :busy="submittingPayment"
    :wallets="availableWallets"
    @back="backFromHostedPreview(checkoutOrder)"
    @pay="payHostedDemo(checkoutOrder, $event)"
  />
  <template v-else>
  <header class="topbar" :class="{ 'topbar--checkout': checkoutOrder, 'topbar--multi-org': canSwitchOrganization }">
    <a class="brand" :href="websiteHome"><img :src="logo" alt="HyperFileLens"></a>
    <nav class="topnav" :aria-label="t('configuration')">
      <button v-for="item in navItems" :key="item" type="button" :class="{ active: item === activeNavItem }" :aria-current="item === activeNavItem ? 'page' : undefined" @click="item === 'overview' ? go('overview') : item === 'configuration' ? openConfiguration() : item === 'protection' && recovery ? go('restore') : openModal('scope')">{{ t(item) }}</button>
    </nav>
    <div class="toptools">
      <OrgSwitcher v-if="canSwitchOrganization" ref="organizationSwitcher" :organization-source="organizationSource" />
      <button
        type="button"
        class="scenario-trigger"
        :title="t('scenarios')"
        :aria-label="t('scenarios')"
        aria-haspopup="dialog"
        aria-controls="preview-dialog"
        @click="openModal('scenarios')"
      >
        <FlaskConical aria-hidden="true" />
        <span>{{ t('scenarios') }}</span>
      </button>
      <LanguageMenu />
      <button type="button" class="notification-trigger" :title="t('notifications')" :aria-label="t('notifications')" @click="personal ? openModal('notifications') : openOrganizationPage('/account/notifications')"><Bell /></button>
      <details ref="accountMenu" class="account-menu" @keydown.esc="accountMenu?.removeAttribute('open')">
        <summary class="user-chip" :aria-label="t('account')"><UserRound v-if="checkoutOrder" class="checkout-account-icon" aria-hidden="true" /><span>{{ t('account') }}</span><ChevronDown aria-hidden="true" /></summary>
        <div class="account-menu-items">
          <button type="button" @click="personal ? openModal('personalSettings') : openOrganizationPage('/account/profile')"><UserRound />{{ t('personalSettings') }}</button>
        </div>
      </details>
    </div>
  </header>
  <div class="bc-console">
  <div v-if="recoveryBanner && recovery" class="bc-recovery-strip" :data-urgent="recovery.stage === 'lastDay'" role="status">
    <Clock class="icon" aria-hidden="true" />
    <div class="bc-recovery-strip-content">
      <div class="bc-recovery-strip-action">
        <i18n-t keypath="recoveryCountdown" :plural="recovery.days" tag="span" scope="global">
          <template #days><strong>{{ recovery.days }}</strong></template>
          <template #deadline><strong>{{ recoveryDate }}</strong></template>
        </i18n-t>
        <a v-if="view !== 'restore'" :href="routeHash('restore')" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview">{{ t('restoreBackups') }}</a>
        <span v-else-if="account.storage > 0">{{ t('recoverySelectSourceHint') }}</span>
      </div>
    </div>
  </div>
  <div v-else-if="(view === 'overview' || view === 'restore') && recovery?.stage === 'open'" class="bc-recovery-strip bc-recovery-strip--quiet" role="status">
    <ShieldCheck class="icon" aria-hidden="true" />
    <div class="bc-recovery-strip-content">
      <strong>{{ t('recoveryTitle') }}</strong>
      <div class="bc-recovery-strip-action">
        <span>{{ t('recoveryDeadlineAction', { deadline: recoveryDate }) }}</span>
        <a v-if="view !== 'restore'" :href="routeHash('restore')" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview">{{ t('restoreBackups') }}</a>
        <span v-else-if="account.storage > 0">{{ t('recoverySelectSourceHint') }}</span>
      </div>
    </div>
  </div>
  <main v-if="showRecoveryFrame" v-show="view === 'restore'" class="bc-recovery-product-content">
    <div v-if="recoveryFrameState !== 'ready'" class="bc-recovery-preview-status">
      <p role="status">{{ t(recoveryFrameState === 'failed' ? 'recoveryPreviewFailed' : 'recoveryPreviewLoading') }}</p>
      <button v-if="recoveryFrameState === 'failed'" type="button" class="btn" @click="recoveryFrameAttempt++">{{ t('recoveryPreviewRetry') }}</button>
    </div>
    <iframe v-show="recoveryFrameState === 'ready'" :key="`${recoveryPreviewUrl}:${recoveryFrameAttempt}`" ref="recoveryFrame" class="bc-recovery-product-preview" :src="recoveryPreviewUrl" :title="t('protection')" />
  </main>
  <div v-if="view !== 'restore'" class="app">
    <aside v-if="view !== 'overview' && !(view === 'organization-configuration' && useProductConfiguration)" class="sidebar" :class="{ collapsed }">
      <div v-if="!personal" class="bc-sidebar-navigation">
        <nav v-if="otherOrganizationMenus.length" :aria-label="t('orgManagement')">
          <h2><button type="button" :aria-expanded="subscriptionNavigation || collapsed" aria-controls="org-links" @click="subscriptionNavigation = !subscriptionNavigation">{{ t('orgManagement') }} <ChevronDown /></button></h2>
          <div v-show="subscriptionNavigation || collapsed" id="org-links" class="bc-sidebar-links">
            <a v-for="{ path } in otherOrganizationMenus" :key="path" :href="`#${path}`" :title="t(organizationPageLabels[path])" :aria-label="t(organizationPageLabels[path])" :aria-current="view === 'organization-configuration' && otherOrganizationPage === path ? 'page' : undefined"><component :is="organizationIcons[path]" aria-hidden="true" /><span>{{ t(organizationPageLabels[path]) }}</span></a>
          </div>
        </nav>
        <nav :aria-label="t('account')">
          <h2><button type="button" :aria-expanded="accountNavigation || collapsed" aria-controls="org-account-links" @click="accountNavigation = !accountNavigation">{{ t('account') }} <ChevronDown /></button></h2>
          <div v-show="accountNavigation || collapsed" id="org-account-links" class="bc-sidebar-links">
            <a v-for="path in accountPages" :key="path" :href="`#${path}`" :title="t(organizationPageLabels[path])" :aria-label="t(organizationPageLabels[path])" :aria-current="view === 'organization-configuration' && otherOrganizationPage === path ? 'page' : undefined"><component :is="organizationIcons[path]" aria-hidden="true" /><span>{{ t(organizationPageLabels[path]) }}</span></a>
          </div>
        </nav>
      </div>
      <div v-else class="bc-sidebar-navigation">
        <nav :aria-label="t('account')">
          <h2><button type="button" :aria-expanded="accountNavigation || collapsed" aria-controls="account-links" @click="accountNavigation = !accountNavigation">{{ t('account') }} <ChevronDown /></button></h2>
          <div v-show="accountNavigation || collapsed" id="account-links" class="bc-sidebar-links">
            <button type="button" :title="t('personalSettings')" :aria-label="t('personalSettings')" @click="openModal('personalSettings')"><UserRound /><span>{{ t('personalSettings') }}</span></button>
            <button type="button" :title="t('notifications')" :aria-label="t('notifications')" @click="openModal('notifications')"><Bell /><span>{{ t('notifications') }}</span></button>
          </div>
        </nav>
        <nav v-if="personal" :aria-label="t('subscription')">
          <h2><button type="button" :aria-expanded="subscriptionNavigation || collapsed" aria-controls="subscription-links" @click="subscriptionNavigation = !subscriptionNavigation">{{ t('subscription') }} <ChevronDown /></button></h2>
          <div v-show="subscriptionNavigation || collapsed" id="subscription-links" class="bc-sidebar-links">
            <a v-for="item in subscriptionLinks" :key="item.view" :href="routeHash(item.view)" :title="t(item.label)" :aria-label="t(item.label)" :aria-current="subscriptionSection === item.view ? 'page' : undefined"><component :is="item.icon" aria-hidden="true" /><span>{{ t(item.label) }}</span></a>
          </div>
        </nav>
      </div>
      <button type="button" class="sidebar-footer" :aria-label="t(collapsed ? 'expandSidebar' : 'collapseSidebar')" :title="t(collapsed ? 'expandSidebar' : 'collapseSidebar')" @click="collapsed = !collapsed"><ChevronRight v-if="collapsed" /><ChevronLeft v-else /></button>
    </aside>
    <WebsiteOverview v-if="view === 'overview'" :plan="current" :account="account" :personal="personal" @subscription="go('home')" @plans="go('plans')" @usage="go('usage')" @order="openOrder" @scope="openModal('scope')" />
    <ConfigurationFrame v-else-if="view === 'organization-configuration' && useProductConfiguration" :key="`${otherOrganizationRole}:${locale}`" :page="otherOrganizationPage" :role="otherOrganizationRole" :language="locale" :title="t('configuration')" @navigate="navigateProductConfiguration" />
    <OrganizationConfiguration v-else-if="view === 'organization-configuration'" :key="otherOrganizationPage" :page="otherOrganizationPage" :role="otherOrganizationRole" />
    <main v-else class="main">
      <div v-if="view === 'usage'" class="bc-usage-page-heading">
        <h1 class="page-title">{{ t('usage') }}</h1>
        <button type="button" class="btn" :class="{ link: !subscription }" @click="go(subscription ? 'home' : 'plans')">{{ t(subscription ? 'manage' : 'comparePlans') }}</button>
      </div>
      <h1 v-else class="page-title">{{ t(subscriptionPageTitle) }}</h1>
      <div ref="billingPanel" class="panel billing-panel" :class="{ 'usage-panel': view === 'usage', 'checkout-panel': checkoutOrder }"><div class="billing-page" :class="{ 'usage-page': view === 'usage' }">
        <section v-if="view === 'unavailable'" class="billing-card">
          <h3>{{ t('personalOnly') }}</h3><p>{{ t('personalOnlyNote') }}</p>
          <div v-if="canSwitchOrganization" class="bc-page-actions"><button type="button" class="btn primary" @click="requestPersonalOrganization">{{ t('switchToPersonal') }}</button></div>
        </section>
        <section v-if="showRecoveryPanel && recovery" class="billing-card bc-recovery-card" aria-labelledby="recovery-heading">
          <span class="billing-icon"><ShieldCheck class="icon" aria-hidden="true" /></span>
          <div class="bc-recovery-content">
            <h3 id="recovery-heading">{{ t(recoveryTitle) }}</h3>
            <i18n-t v-if="canStartRestore" keypath="recoveryUntil" tag="p" scope="global"><template #deadline><strong>{{ recoveryDate }}</strong></template></i18n-t>
            <p v-else>{{ recoveryNote }}</p>
            <p v-if="recovery.stage === 'ended'">{{ t('recoveryNoDataPromise') }}</p>
            <div v-if="recovery.stage !== 'protected'" class="bc-recovery-actions">
              <button v-if="canStartRestore" type="button" class="btn primary" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview" @click="go('restore')">{{ t('restoreBackups') }}</button>
              <button type="button" class="btn" @click="go('plans')">{{ t('renewPlan') }}</button>
            </div>
          </div>
        </section>
        <div v-if="showHomeShell && subscriptionFeedbackText" class="bc-order-banner" :class="{ 'bc-schedule-success-banner': scheduleFeedback }" role="status">
          <span><CircleCheck class="icon" aria-hidden="true" />{{ subscriptionFeedbackText }}</span>
          <button type="button" class="btn icon-only" :aria-label="t('close')" @click="subscriptionFeedback = ''">×</button>
        </div>
        <section v-if="showHomeShell && showBlockedScheduleCard && renewalChoice" class="billing-card bundle-current bc-blocked-renewal-summary" aria-labelledby="blocked-renewal-title">
          <div class="billing-notice bc-scheduled-storage-warning" role="status">
            <h3 id="blocked-renewal-title">{{ t(canResumeScheduledRenewal ? 'scheduledRenewalReadyTitle' : 'scheduledRenewalBlockedTitle', { plan: t(renewalChoice.plan) }) }}</h3>
            <i18n-t v-if="!renewalChoiceFits" keypath="scheduledRenewalBlockedReason" tag="p" scope="global">
              <template #used><strong>{{ size(account.storage) }}</strong></template>
              <template #limit><strong>{{ size(planFor(renewalChoice.plan).storage) }}</strong></template>
            </i18n-t>
            <p v-else>{{ t('scheduledRenewalReadyNote') }}</p>
            <i18n-t v-if="canStartRestore" keypath="recoveryUntil" tag="p" scope="global"><template #deadline><strong>{{ recoveryDate }}</strong></template></i18n-t>
            <p v-else-if="recovery">{{ recoveryNote }}</p>
            <p v-else>{{ t('scheduledRenewalAccessPaused') }}</p>
            <p v-if="canStartRestore" class="bc-recovery-policy"><a :href="routeHash('restore')" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview">{{ t('restoreBackups') }}</a></p>
          </div>
          <div v-if="!renewalChoiceFits" class="bc-renewal-options">
            <div class="bc-renewal-option">
              <h4>{{ t('keepScheduledPlanOption', { plan: t(renewalChoice.plan) }) }}</h4>
              <i18n-t keypath="keepScheduledPlanNote" tag="p" scope="global">
                <template #excess><strong>{{ size(scheduledStorageExcess) }}</strong></template>
              </i18n-t>
              <button type="button" class="btn" @click="go('usage')">{{ t('viewBackupStorageUsage') }}</button>
            </div>
            <div class="bc-renewal-option">
              <h4>{{ t('keepUsageOption') }}</h4>
              <p>{{ t('keepUsageOptionNote') }}</p>
              <button type="button" class="btn" @click="go('plans', '', true)">{{ t('viewEligibleRenewalPlans') }}</button>
            </div>
          </div>
          <div v-else-if="canResumeScheduledRenewal" class="bc-scheduled-renewal-ready-actions">
            <button type="button" class="btn primary" @click="renew()">{{ t('resumeScheduledRenewal', { plan: t(renewalChoice.plan) }) }}</button>
            <a class="btn link" :href="routeHash('usage')">{{ t('viewUsage') }}</a>
          </div>
        </section>
        <div v-else-if="showHomeShell && renewalBlocked && renewalChoice" class="bc-alert warning" role="status">
          <div>
            <strong>{{ t('renewalPausedTitle') }}</strong>
            <p v-if="!renewalChoiceFits">{{ t('renewalStorageBlockedNote', { plan: t(renewalChoice.plan), used: size(account.storage), limit: size(planFor(renewalChoice.plan).storage), excess: size(account.storage - planFor(renewalChoice.plan).storage) }) }}</p>
            <p v-else>{{ t('renewalPausedNote') }}</p>
            <p v-if="recovery && !showRecoveryPanel">{{ recoveryNote }} <a v-if="canStartRestore" :href="routeHash('restore')" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview">{{ t('restoreBackups') }}</a></p>
            <p v-if="inactive" class="bc-renewal-usage">
              <span v-if="renewalChoiceFits">{{ t('usedStorageSummary', { used: size(account.storage) }) }}</span>
              <a :href="routeHash('usage')">{{ t('viewUsage') }}</a>
            </p>
          </div>
          <button type="button" class="btn primary" @click="go('plans')">{{ t(!renewalChoiceFits ? 'viewLargerPlans' : 'reviewRenewalPlans') }}</button>
        </div>
        <div v-else-if="showHomeShell && subscription?.status === 'pastDue'" class="bc-alert danger" role="status">
          <div>
            <strong>{{ t(mergedRenewalFailure ? 'renewalPaymentFailedTitle' : subscription.status === 'pastDue' ? 'overdueTitle' : 'expiredTitle') }}</strong>
            <p v-if="!recovery">{{ t('renewalRetryAccess') }}</p>
            <p class="bc-renewal-usage">
              <span>{{ t('usedStorageSummary', { used: size(account.storage) }) }}</span>
              <a :href="routeHash('usage')">{{ t('viewUsage') }}</a>
            </p>
          </div>
          <button type="button" class="btn primary" @click="renew">{{ t(mergedRenewalFailure ? 'retryOrderPayment' : subscription.status === 'pastDue' ? 'resolve' : 'renew') }}</button>
        </div>
        <div v-if="showHomeShell && pending && pendingBanner && !mergedRenewalFailure" class="bc-order-banner bc-order-status-banner" :data-progress-banner="pending.id" :data-tone="billingRecordFor(pending.status).tone" :data-order-status="pending.status">
          <div class="bc-order-status-content" role="status">
            <ReceiptText class="icon" aria-hidden="true" />
            <div>
              <strong>{{ t(pendingBanner.title) }}</strong>
              <p>{{ orderTitle(pending) }}<template v-if="pendingBanner.note"> · {{ t(pendingBanner.note) }}</template></p>
              <p v-if="pending.status === 'pending' && pending.expiresAt">{{ t('checkoutDeadlineSentence', { deadline: paymentDeadline(pending.expiresAt) }) }} {{ t('checkoutUnpaidExpiry') }}</p>
            </div>
          </div>
          <button type="button" class="btn" data-progress-trigger @click="isAwaitingCompletion(pending) ? openPaymentProgress(pending, 'banner') : openOrder(pending)">{{ t(pendingBanner.action) }}</button>
        </div>

        <section v-if="view === 'plans'" class="billing-shop" aria-labelledby="plans-title">
          <div class="bc-page-head"><button type="button" class="btn icon-only" :aria-label="t('back')" @click="go('home')"><ArrowLeft class="icon" /></button><h2>{{ t(route.renewalOnly ? 'renewalPlanSelection' : subscription ? 'change' : 'comparePlans') }}</h2></div>
          <div class="billing-shop-heading">
            <div class="billing-shop-intro">
              <h2 id="plans-title">{{ t(route.renewalOnly ? 'eligibleRenewalPlans' : 'plans') }}</h2>
              <p>{{ route.renewalOnly ? t('eligibleRenewalPlansNote', { used: size(account.storage) }) : t('planSharedCapabilities') }}</p>
              <p>{{ t('usdTaxInclusive') }} · {{ t('turnOffRenewalAnytime') }}</p>
            </div>
            <fieldset class="billing-cycle-picker">
              <legend class="billing-sr">{{ t('interval') }}</legend>
              <label v-for="interval in ['monthly', 'yearly'] as const" :key="interval">
                <input v-model="cycle" type="radio" name="cycle" :value="interval">
                <span>
                  <span class="billing-cycle-name">{{ t(interval) }}</span>
                  <small v-if="interval === 'yearly'" class="yearly-savings-badge">{{ t('yearlySavingsBadge') }}</small>
                </span>
              </label>
            </fieldset>
          </div>
          <p v-if="route.renewalOnly && !visiblePlans.length" class="billing-notice">{{ t('noEligibleRenewalPlans', { used: size(account.storage) }) }}</p>
          <div v-else class="billing-shop-grid" :class="{ 'paid-plans': subscription && !route.renewalOnly, 'bc-eligible-plans': route.renewalOnly }">
            <article v-for="plan in visiblePlans" :key="plan.id" class="billing-card billing-shop-plan" :class="{ 'is-free': plan.id === 'free', 'is-recommended': plan.id === (route.selectedPlan ?? 'plus') }">
              <div class="billing-shop-plan-heading"><h3>{{ t(plan.id) }}</h3><span v-if="plan.id === current.id && (route.renewalOnly || !subscription || cycle === subscription.cycle)" class="billing-state neutral">{{ t(route.renewalOnly ? 'previousPlanLabel' : 'current') }}</span><span v-else-if="plan.id === route.selectedPlan" class="bundle-popular">{{ t('selectedPlan') }}</span><span v-else-if="!route.selectedPlan && plan.id === 'plus'" class="bundle-popular">{{ t('recommended') }}</span></div>
              <p class="billing-shop-description">{{ t(`${plan.id}Copy`) }}</p>
              <div class="billing-shop-price">{{ plan.id !== 'free' && cycle === 'yearly' ? billingMoney(planPrice({ plan: plan.id, cycle }) / 12) : money(plan.monthly) }}<span v-if="plan.id !== 'free'">&nbsp;{{ t('monthRate') }}</span></div>
              <div class="billing-shop-interval">
                <p>{{ plan.id !== 'free' && cycle === 'yearly' ? t('annually', { price: billingMoney(planPrice({ plan: plan.id, cycle })) }) : t(plan.id === 'free' ? 'noMethod' : 'monthlyBill') }}</p>
                <p v-if="cycle === 'yearly' && yearlySavings(plan.id) > 0" class="plan-yearly-savings">{{ t('yearlySavingsAmount', { price: money(yearlySavings(plan.id)) }) }}</p>
              </div>
              <ul class="billing-shop-core">
                <li><strong>{{ size(plan.storage) }}</strong> {{ t('planStorageCapacity') }}
                  <i18n-t v-if="account.storage > plan.storage" keypath="planStorageOver" tag="span" scope="global" :id="`storage-${plan.id}`" class="plan-storage-fit over-capacity">
                    <template #used>{{ size(account.storage) }}</template>
                    <template #excess><strong>{{ size(account.storage - plan.storage) }}</strong></template>
                  </i18n-t>
                  <span v-else-if="account.storage > 0" :id="`storage-${plan.id}`" class="plan-storage-fit">{{ t('planStorageFits', { used: size(account.storage), remaining: size(Math.round((plan.storage - account.storage) * 100) / 100) }) }}</span>
                </li>
                <li>
                  <strong>{{ number(plan.tokens) }}</strong> {{ t('checkoutTokenQuota') }}
                </li>
                <li><strong>{{ publicGatewayCapacityMiB }} MiB</strong> {{ t('publicGatewayCapacity') }}</li>
              </ul>
              <button v-if="plan.id !== 'free' || !subscription" type="button" class="btn" :class="{ primary: plan.id === (route.selectedPlan ?? 'plus') && !planButton(plan.id).disabled, 'billing-free-current': plan.id === 'free' }" :disabled="planButton(plan.id).disabled" :aria-label="planButton(plan.id).accessibleName" :aria-describedby="account.storage > 0 ? `storage-${plan.id}` : undefined" @click="pick(plan.id)">{{ planButton(plan.id).label }}</button>
              <p v-if="plan.id === 'free'" class="billing-shop-credit"><button type="button" class="btn link" @click="go('usage')">{{ t('viewUsage') }}</button></p>
            </article>
          </div>
          <div class="billing-shop-notes">
            <i18n-t keypath="gatewayNote" tag="p" scope="global">
              <template #title><strong>{{ t('publicGatewayCapacity') }}</strong></template>
            </i18n-t>
            <i18n-t keypath="storageNote" tag="p" scope="global">
              <template #title><strong>{{ t('planStorageCapacity') }}</strong></template>
            </i18n-t>
            <i18n-t keypath="aiNote" tag="p" scope="global">
              <template #title><strong>{{ t('tokens') }}</strong></template>
            </i18n-t>
            <i18n-t keypath="cancellationNote" tag="p" scope="global">
              <template #title><strong>{{ t('renewal') }}</strong></template>
            </i18n-t>
          </div>
        </section>

        <section v-if="showHomeShell" class="billing-card bundle-current">
          <header><span class="billing-icon"><CreditCard class="icon" /></span><h3>{{ t(inactive ? 'previousPlanLabel' : 'current') }}</h3></header>
          <div class="bundle-current-grid"><div>
            <div class="bundle-plan-name">
              {{ t(current.id) }}
              <template v-if="subscription">
                <span class="bundle-plan-cycle">{{ t(subscription.cycle) }}</span>
                <span class="billing-state" :class="{ neutral: subscription.status !== 'active', 'bc-plan-expired': subscription.status === 'expired' }">{{ t(subscription.status) }}</span>
              </template>
            </div>
            <p v-if="subscription && showBlockedScheduleCard" class="bc-original-plan-expiry">{{ t('originalPlanEndedOn', { date: date(subscription.end) }) }}</p>
            <template v-else>
              <div v-if="subscription" class="billing-price">{{ money(planPrice(subscription)) }}<span> {{ t(subscription.cycle === 'yearly' ? 'yearRate' : 'monthRate') }}</span></div>
              <p v-else class="bc-free-plan-note">{{ t('freeNoPayment') }}</p>
              <div class="bundle-inclusions">
                <div><HardDrive class="icon" /><span><strong>{{ size(current.storage) }}</strong> {{ t('planStorageCapacity') }}</span></div>
                <div><Sparkles class="icon" /><span><strong>{{ number(current.tokens) }}</strong> {{ t('checkoutTokenQuota') }}</span></div>
                <div v-if="!inactive"><Network class="icon" aria-hidden="true" /><span><strong>{{ publicGatewayCapacityMiB }} MiB</strong> {{ t('publicGatewayCapacity') }}</span></div>
                <div><ShieldCheck class="icon" /><span>{{ t('included') }}</span></div>
              </div>
            </template>
          </div><div v-if="subscription" class="bundle-plan-meta">
            <div v-if="renewalReminder" class="bc-renewal-reminder" :class="{ 'bc-alert warning': renewalReminder.urgent }">
              <div class="bc-renewal-reminder-content">
                <Clock :size="14" aria-hidden="true" />
                <div>
                  <strong>{{ renewalReminderText }}</strong>
                  <p v-if="!renewalReminder.automatic">{{ t('manualRenewalNextSteps') }}</p>
                </div>
              </div>
              <button v-if="!renewalReminder.automatic" type="button" class="btn" @click="openModal('manage')">{{ t('renewalSettings') }}</button>
            </div>
            <dl class="billing-facts">
              <template v-if="showBlockedScheduleCard && subscription.scheduled">
                <div><dt>{{ t('scheduledPlanLabel') }}</dt><dd>{{ orderTitle(subscription.scheduled) }}</dd></div>
                <div><dt>{{ t('scheduledPlanStatus') }}</dt><dd>{{ t('scheduledPlanRetainedInactive') }}</dd></div>
              </template>
              <template v-else-if="subscription.status === 'active' && subscription.autoRenew && renewalChoice">
                <div><dt>{{ t(scheduledRenewalAtRisk ? 'nextScheduledPlan' : 'nextRenewalPlan') }}</dt><dd>{{ orderTitle(renewalChoice) }}</dd></div>
                <div>
                  <dt>{{ t(scheduledRenewalAtRisk ? 'plannedRenewalDate' : 'nextRenewalDate') }}</dt>
                  <dd>{{ scheduledRenewalAtRisk ? date(subscription.end) : t('automaticRenewalDate', { date: date(subscription.end) }) }}</dd>
                </div>
                <div v-if="scheduledRenewalAtRisk"><dt>{{ t('renewal') }}</dt><dd class="bc-renewal-risk-status">{{ t('renewalNeedsStorageCapacity') }}</dd></div>
                <div v-else><dt>{{ t('estimatedRenewalCharge') }}</dt><dd>{{ recurringPrice(renewalChoice) }}</dd></div>
              </template>
              <template v-else-if="subscription.status === 'active'">
                <div><dt>{{ t('accessUntil') }}</dt><dd>{{ date(subscription.end) }}</dd></div>
                <div><dt>{{ t('renewal') }}</dt><dd>{{ t(renewalReminder?.automatic === false ? 'manualRenewalShort' : 'manualRenewalRequired') }}</dd></div>
              </template>
              <template v-else>
                <div><dt>{{ t('ended') }}</dt><dd>{{ date(subscription.end) }}</dd></div>
                <div><dt>{{ t('renewal') }}</dt><dd>{{ t(renewalBlocked ? 'renewalNotCharged' : subscription.status === 'pastDue' ? 'pastDue' : 'noAutomaticCharge') }}</dd></div>
              </template>
            </dl>
            <div v-if="subscription.status === 'active'" class="billing-card-actions">
              <button type="button" class="btn primary" @click="changePlan">{{ t('change') }}</button>
              <button v-if="renewalReminder?.automatic !== false" type="button" class="btn" @click="openModal('manage')">{{ t('renewalSettings') }}</button>
            </div>
          </div>
          <div v-else class="bc-free-plan-actions">
            <button type="button" class="btn primary" @click="changePlan">{{ t('upgradePlan') }}</button>
          </div></div>
          <section v-if="view === 'home' && showRecoveryPanel && (canStartRestore || canSwitchToFree)" class="bc-plan-next-options" aria-labelledby="plan-next-options-heading">
            <h4 id="plan-next-options-heading">{{ t('planNextOptions') }}</h4>
            <p>{{ canSwitchToFree ? t('freePlanAlternative') : t('switchFreeOverCapacity', { capacity: size(planFor('free').storage) }) }}</p>
            <p v-if="canSwitchToFree" class="bc-free-plan-allowance">
              {{ t('freePlanAllowanceLabel') }}
              <i18n-t keypath="freePlanStorageAllowance" tag="span" scope="global">
                <template #capacity><strong>{{ size(planFor('free').storage) }}</strong></template>
              </i18n-t>
              <span class="bc-free-plan-token-allowance"><span aria-hidden="true">· </span><i18n-t keypath="freePlanTokenAllowance" tag="span" scope="global">
                <template #tokens><strong>{{ number(planFor('free').tokens) }}</strong></template>
              </i18n-t></span>
            </p>
            <div>
              <button v-if="canSwitchToFree" type="button" class="btn" @click="openModal('switchFree')">{{ t('switchFree') }}</button>
              <a v-else class="checkout-text-link" :href="routeHash('usage')">{{ t('viewBackupStorageUsage') }}</a>
            </div>
          </section>
          <section v-if="subscription?.scheduled" class="bc-scheduled-notice" aria-labelledby="scheduled-comparison-title">
            <div class="bc-scheduled-heading">
              <h4 id="scheduled-comparison-title">{{ t('scheduledComparisonTitle') }}</h4>
              <button type="button" class="btn bc-schedule-cancel" @click="openModal('unschedule')">
                <CalendarX class="icon" aria-hidden="true" />{{ t('unschedule') }}
              </button>
            </div>
            <div v-if="scheduledRenewalAtRisk" class="billing-notice bc-scheduled-storage-warning" role="status">
              <strong>{{ t('scheduledRenewalRiskTitle') }}</strong>
              <i18n-t keypath="scheduledRenewalStorageWarning" tag="p" scope="global">
                <template #used><strong>{{ size(account.storage) }}</strong></template>
                <template #plan>{{ t(subscription.scheduled.plan) }}</template>
                <template #limit><strong>{{ size(planFor(subscription.scheduled.plan).storage) }}</strong></template>
              </i18n-t>
              <i18n-t keypath="scheduledRenewalRiskEffect" tag="p" scope="global">
                <template #date>{{ date(subscription.end) }}</template>
                <template #outcome><strong>{{ t('scheduledRenewalRiskOutcome', { current: t(subscription.plan) }) }}</strong></template>
                <template #plan>{{ t(subscription.scheduled.plan) }}</template>
              </i18n-t>
              <div class="bc-scheduled-risk-options">
                <div class="bc-dialog-alternative">
                  <p>{{ t('scheduledRenewalRiskAction', { plan: t(subscription.scheduled.plan), limit: size(planFor(subscription.scheduled.plan).storage) }) }}</p>
                  <a class="bc-dialog-link" :href="routeHash('usage')">{{ t('viewBackupStorageUsage') }}<ChevronRight class="icon" aria-hidden="true" /></a>
                </div>
                <div v-if="account.storage <= current.storage && renewalMethod" class="bc-dialog-alternative">
                  <p>{{ t('scheduledRenewalKeepCurrentAction', { plan: t(subscription.plan) }) }}</p>
                  <button type="button" class="bc-dialog-link" @click="openModal('unschedule')">{{ t('unschedule') }}<ChevronRight class="icon" aria-hidden="true" /></button>
                </div>
              </div>
            </div>
            <p v-else-if="!showBlockedScheduleCard">{{ !subscription.autoRenew || inactive ? t('scheduleManualEffect') : t('scheduled', { plan: t(subscription.scheduled.plan), cycle: t(subscription.scheduled.cycle), date: date(subscription.end) }) }}</p>
            <table class="bc-scheduled-comparison" aria-labelledby="scheduled-comparison-title">
              <thead>
                <tr>
                  <th scope="col">{{ t('comparisonMetric') }}</th>
                  <th scope="col"><span>{{ t(inactive ? 'previousPlanLabel' : 'current') }}</span>{{ orderTitle(subscription) }}</th>
                  <th scope="col"><span>{{ t('scheduledPlanLabel') }}</span>{{ orderTitle(subscription.scheduled) }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in scheduledComparison" :key="row.label">
                  <th scope="row">{{ t(row.label) }}</th>
                  <td>{{ row.previous }}</td>
                  <td>
                    <div class="bc-scheduled-value">
                      <strong>{{ row.scheduled }}</strong>
                      <span v-if="row.delta" class="bc-scheduled-delta">
                        <component :is="row.delta.increased ? ArrowUp : ArrowDown" aria-hidden="true" />
                        <span class="billing-sr">{{ t(row.delta.increased ? 'comparisonIncrease' : 'comparisonDecrease') }} </span>
                        <span>{{ row.delta.amount }}</span>
                      </span>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </section>
        </section>

        <p v-if="view === 'usage' && inactive && !recovery" class="bc-usage-access-note">{{ t('renewalRetryAccess') }}</p>
        <section v-if="view === 'usage' || (showHomeShell && !inactive)" class="billing-card bundle-included" :class="{ 'bundle-usage-overview': view === 'usage', 'bc-usage-compact': inactive }" :aria-label="view === 'usage' ? t(inactive ? 'usage' : 'usageForPlan', { plan: t(current.id) }) : undefined">
          <header v-if="view !== 'usage'">
            <h3>{{ t('usageForPlan', { plan: t(current.id) }) }}</h3>
            <button type="button" class="btn link" @click="go('usage')">{{ t('viewUsage') }}</button>
          </header>
          <div v-for="meter in meters" :key="meter.key" class="bundle-meter">
            <div class="bundle-meter-heading"><strong>{{ meter.label }}</strong><span :class="{ 'billing-state neutral': inactive && meter.key === 'token' }">{{ meter.used }}<template v-if="meter.limit !== null"> / {{ meter.limit }}</template></span></div>
            <div v-if="meter.percent !== null" class="bundle-track" :class="{ 'is-full': meter.full }" role="progressbar" :aria-label="meter.label" :aria-valuenow="meter.percent" aria-valuemin="0" aria-valuemax="100"><span :style="{ width: `${meter.percent}%` }" /></div>
            <p v-if="meter.note">{{ meter.note }}</p>
            <p v-if="view === 'usage' && !inactive && meter.key === 'token'">{{ t('nextTokenReset', { date: date(tokenResetDate) }) }}</p>
            <p v-if="view === 'usage' && meter.key === 'storage' && usageRenewalStorageNote">{{ usageRenewalStorageNote }}</p>
            <div v-if="meter.notice" :class="[meter.full ? 'billing-notice' : 'bc-usage-near-limit', { 'bc-quota-notice-with-action': meter.upgradeAction }]">
              <span>{{ t(meter.notice) }}</span>
              <a v-if="meter.upgradeAction" class="bc-dialog-link" :href="routeHash('plans')">{{ t(meter.upgradeAction) }}<ChevronRight class="icon" aria-hidden="true" /></a>
            </div>
            <div v-if="view === 'usage' && meter.breakdown" class="bundle-token-detail">
              <span>{{ t('input') }} <strong>{{ meter.breakdown.input }}</strong></span>
              <span>{{ t('output') }} <strong>{{ meter.breakdown.output }}</strong></span>
            </div>
          </div>
          <a v-if="showHomeShell" class="bc-dialog-link" :href="routeHash('usage')">{{ t('viewUsageDetails') }}<ChevronRight class="icon" aria-hidden="true" /></a>
          <footer v-if="view === 'usage'" class="bc-usage-meta">
            <span role="status">{{ t('usageGeneratedAt', { time: dateTime(usageSnapshot.generatedAt) }) }}</span>
            <button type="button" class="btn link" @click="refreshUsage">
              <RefreshCw class="bc-usage-refresh-icon" aria-hidden="true" />
              {{ t('refreshUsage') }}
            </button>
          </footer>
        </section>
        <section v-if="view === 'usage'" class="supplemental-usage" aria-labelledby="other-usage-title">
          <h3 id="other-usage-title">{{ t('otherUsage') }}</h3>
          <div v-for="metric in supplementalUsage" :key="metric.key" class="supplemental-usage-card">
            <span>{{ t(metric.key) }}</span>
            <strong>{{ number(metric.used) }}{{ 'unit' in metric ? ` ${metric.unit}` : '' }}{{ 'limit' in metric ? ` / ${number(metric.limit)}${'unit' in metric ? ` ${metric.unit}` : ''}` : '' }}</strong>
            <template v-if="'limit' in metric">
              <div class="supplemental-usage-track" aria-hidden="true"><span :style="{ width: `${metric.used / metric.limit * 100}%` }" /></div>
              <span class="supplemental-usage-status">{{ `${Math.round(metric.used / metric.limit * 100)}%` }}</span>
            </template>
          </div>
        </section>

        <SubscriptionRecords v-if="view === 'subscription-history'" :key="profile" kind="subscription-history" :account="account" :payment-order-href="paymentOrderHref" :record-id="route.recordId" :order-href="subscriptionOrderHref" @select-record="selectSubscriptionRecord" @open-order="openSubscriptionOrder" />
        <ElTabs v-if="showOrders || showPayments" class="bc-billing-tabs" :model-value="activeBillingTab" @update:model-value="changeBillingTab">
          <ElTabPane name="billing" :label="t('ordersTab')">
          <section v-if="showOrders" class="billing-history" :aria-label="t('ordersTab')" tabindex="-1">
            <div v-if="account.orders.length" class="bc-billing-tools">
              <input v-model="orderQuery" class="control bc-order-search" type="search" :placeholder="t('orderNumberSearch')" :aria-label="t('orderNumberSearch')" />
              <select v-model="typeFilter" class="control" :aria-label="t('allTypes')"><option value="">{{ t('allTypes') }}</option><option v-for="item in ['purchase', 'upgrade', 'renewal']" :key="item" :value="item">{{ t(item) }}</option></select>
              <select v-model="statusFilter" class="control" :aria-label="t('allStatuses')"><option value="">{{ t('allStatuses') }}</option><option v-for="item in orderStatuses" :key="item" :value="item">{{ t(item) }}</option></select>
              <button type="button" class="btn icon-only" :title="t('refreshBilling')" :aria-label="t('refreshBilling')" @click="refreshBilling">
                <RefreshCw :size="15" aria-hidden="true" />
              </button>
            </div>
            <div class="billing-table-scroll">
              <table :class="{ 'billing-table--empty': !filteredOrders.length }" :aria-label="t('ordersTab')">
                <thead><tr><th v-for="column in orderColumns" :key="column" scope="col">{{ t(column) }}</th></tr></thead>
                <tbody>
                  <tr v-if="!filteredOrders.length">
                    <td :colspan="orderColumns.length">
                      <div class="billing-table-empty">
                        <p role="status">{{ t(account.orders.length ? 'noMatchingBills' : 'noBills') }}</p>
                        <button v-if="account.orders.length" type="button" class="btn link" @click="clearBillingFilters">{{ t('clearBillingFilters') }}</button>
                      </div>
                    </td>
                  </tr>
                  <tr v-for="order in filteredOrders" :key="order.id" :data-bill-order="order.id">
                    <td>
                      <div class="billing-record-actions billing-order-number">
                        <a class="btn link" :href="routeHash('order', order.id)">{{ order.id }}</a>
                        <button type="button" class="btn icon-only" :aria-label="t('copyOrderNumberFor', { order: order.id })" :title="t('copyOrderNumber')" @click="copyOrderNumber(order.id)"><Copy :size="14" aria-hidden="true" /></button>
                      </div>
                    </td>
                    <td>{{ date(order.date) }}</td>
                    <td>{{ orderTitle(order) }} · {{ t(order.action) }}</td>
                    <td>{{ orderPaymentAmountIsConfirmed(order) ? paidAmount(order) : t(billingRecordFor(order.status).amount, { price: billingMoney(order.amount) }) }}</td>
                    <td>
                      <span class="billing-state" :class="billingRecordFor(order.status).tone">{{ t(order.status) }}</span>
                      <small v-if="order.status === 'activationIssue'" class="billing-record-hint">{{ t('billDoNotPayAgain') }}</small>
                      <small v-else-if="order.status === 'cancelled' && order.id === cancelledBillId" class="billing-record-hint" role="status">{{ t('orderCancelledNotice') }}</small>
                    </td>
                    <td>
                      <div class="billing-record-actions">
                        <button v-if="billingRecordFor(order.status).action !== 'billViewDetails'" type="button" class="btn link" data-progress-trigger @click="isAwaitingCompletion(order) ? openPaymentProgress(order, 'bill') : openOrder(order)">{{ t(billingRecordFor(order.status).action) }}</button>
                        <button type="button" class="btn link" @click="go('order', order.id)">{{ t('billViewDetails') }}</button>
                        <button v-if="cancelledBillAction(order)" type="button" class="btn link" @click="reorderCancelledBill(order)">{{ t(cancelledBillAction(order) === 'viewEligiblePlans' ? 'billViewEligiblePlans' : 'billReorder') }}</button>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
          </ElTabPane>
          <ElTabPane name="payments" :label="t('paymentHistory')">
            <SubscriptionRecords v-if="showPayments" kind="payments" :account="account" :payment-order-href="paymentOrderHref" />
          </ElTabPane>
        </ElTabs>

        <template v-if="currentOrder && ['checkout', 'payment', 'order'].includes(view)">
          <div v-if="view !== 'order'" class="bc-page-head">
            <button type="button" class="btn icon-only" :aria-label="t(view === 'payment' ? paymentBackLabel : route.returnDraft ? 'checkoutBackToNewSelection' : checkoutDraft ? 'checkoutBackToPlans' : 'back')" @click="view === 'payment' ? returnFromPayment() : backFromCheckout()"><ArrowLeft class="icon" /></button>
            <div>
              <h2>{{ t(view === 'checkout' ? (!checkoutDraft ? 'reviewOrderTitle' : checkoutUpgrade ? 'reviewUpgradeTitle' : 'reviewSubscriptionTitle') : view) }}</h2>
              <div v-if="view === 'checkout' && !checkoutDraft && checkoutOrder" class="bc-order-review-meta">
                <span class="billing-state" :class="billingRecordFor(checkoutOrder.status).tone">{{ t(checkoutOrder.status) }}</span>
                <span v-if="checkoutOrder.expiresAt">{{ t('checkoutLabeledValue', { label: t('checkoutDeadline'), value: paymentDeadline(checkoutOrder.expiresAt) }) }}</span>
              </div>
              <p v-else-if="view === 'checkout'">{{ t(checkoutUpgrade ? 'reviewUpgradeNote' : 'review') }}</p>
            </div>
          </div>
          <aside v-if="checkoutDraft && unpaidCheckout && !unpaidCheckout.matches" class="bc-unpaid-checkout" aria-labelledby="unpaid-checkout-title">
            <ReceiptText class="bc-unpaid-checkout__icon" aria-hidden="true" />
            <div class="bc-unpaid-checkout__body">
              <div class="bc-unpaid-checkout__summary">
                <h3 id="unpaid-checkout-title">{{ t(unpaidCheckout.order.status === 'failed' ? 'checkoutExistingRetryOrder' : 'checkoutOriginalOrder') }}</h3>
                <span>{{ orderTitle(unpaidCheckout.order) }}</span>
                <span>{{ t('checkoutOriginalAmount', { amount: billingMoney(unpaidCheckout.order.amount) }) }}</span>
              </div>
              <p class="bc-unpaid-checkout__meta"><span>{{ t('orderNumber') }} {{ unpaidCheckout.order.id }}</span><span v-if="unpaidCheckout.order.expiresAt">{{ t('checkoutLabeledValue', { label: t('checkoutDeadline'), value: paymentDeadline(unpaidCheckout.order.expiresAt) }) }}</span></p>
              <p class="bc-unpaid-checkout__state">{{ t(unpaidCheckout.order.status === 'failed' ? 'checkoutExistingRetryState' : 'checkoutExistingPendingState') }}</p>
              <p class="bc-unpaid-checkout__effect">{{ t('checkoutReplacementEffect') }}</p>
              <details class="bc-unpaid-checkout__rules">
                <summary>{{ t('checkoutViewPaymentRules') }}</summary>
                <dl class="bc-unpaid-checkout__outcomes">
                  <div>
                    <dt>{{ t('checkoutPayOriginal') }}</dt>
                    <dd>{{ t('checkoutPayOriginalOutcome') }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('checkoutChooseNewPlan') }}</dt>
                    <dd>{{ t('checkoutChooseNewPlanOutcome') }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('checkoutPayNeither') }}</dt>
                    <dd>{{ t(unpaidCheckout.order.expiresAt ? 'checkoutPayNeitherOutcome' : 'checkoutPayNeitherWithoutDeadline') }}</dd>
                  </div>
                </dl>
              </details>
            </div>
            <button type="button" class="btn" @click="viewOriginalOrder(unpaidCheckout.order)">{{ t('checkoutViewExistingOrder') }}</button>
          </aside>
          <p v-if="checkoutDraft && replacementExpiredNotice" class="billing-notice bc-replacement-expired" role="status">{{ t('replaceUpgradeOrderExpired') }}</p>
          <div v-if="checkoutOrder" class="billing-card bc-checkout-grid bc-checkout-grid--historical">
            <section class="bc-checkout-options" aria-labelledby="checkout-plan-title">
              <div v-if="currentOrder.status === 'failed'" class="bc-alert danger" role="alert"><div><strong>{{ t('failedTitle') }}</strong><p>{{ t('unchanged') }}</p></div></div>
              <div class="bc-checkout-plan-heading">
                <h3 id="checkout-plan-title">
                  <template v-if="checkoutUpgrade && subscription">{{ t('upgradeComparisonTitle') }}</template>
                  <template v-else>{{ currentOrder.action === 'purchase' ? t(currentOrder.plan) : orderTitle(currentOrder) }}</template>
                </h3>
                <button v-if="canChangeCheckoutPlan" type="button" class="btn bc-checkout-change-plan" :disabled="submittingPayment || stripeActive" @click="changeCheckoutPlan">{{ t('checkoutChangePlan') }}</button>
              </div>
              <table v-if="checkoutUpgrade && subscription" class="bc-scheduled-comparison bc-upgrade-comparison" aria-labelledby="checkout-plan-title">
                <thead>
                  <tr>
                    <th scope="col">{{ t('comparisonMetric') }}</th>
                    <th scope="col"><span>{{ t('current') }}</span>{{ orderTitle(subscription) }}</th>
                    <th scope="col"><span>{{ t('upgradeTargetPlan') }}</span>{{ orderTitle(currentOrder) }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in upgradeComparison" :key="row.label">
                    <th scope="row">{{ t(row.label) }}</th>
                    <td>{{ row.previous }}</td>
                    <td><strong>{{ row.target }}</strong></td>
                  </tr>
                </tbody>
              </table>
              <section v-else class="bc-checkout-benefits" aria-labelledby="checkout-benefits-title">
                <h4 id="checkout-benefits-title">{{ t('checkoutBenefits') }}</h4>
                <dl class="billing-summary">
                  <div class="bc-checkout-quota">
                    <dt>{{ t('planStorageCapacity') }}</dt>
                    <dd>{{ size(planFor(currentOrder.plan).storage) }}</dd>
                    <dd class="bc-checkout-quota-note">{{ t('checkoutStorageNote') }}</dd>
                  </div>
                  <div class="bc-checkout-quota">
                    <dt>{{ t('checkoutTokenQuota') }}</dt>
                    <dd>{{ number(planFor(currentOrder.plan).tokens) }}</dd>
                    <dd class="bc-checkout-quota-note">{{ t('checkoutQuotaNote') }}</dd>
                  </div>
                  <div class="bc-checkout-quota">
                    <dt>{{ t('publicGatewayCapacity') }}</dt>
                    <dd>{{ publicGatewayCapacityMiB }} MiB</dd>
                  </div>
                </dl>
              </section>
              <fieldset v-if="checkoutDraft && currentOrder.action === 'purchase'" class="bc-checkout-renewal-choice bc-checkout-cycles" :disabled="submittingPayment || stripeActive">
                <legend>{{ t('interval') }}</legend>
                <label v-for="interval in checkoutCycles" :key="interval">
                  <span class="bc-checkout-cycle-heading">
                    <input type="radio" name="checkout-cycle" :value="interval" :checked="currentOrder.cycle === interval" @change="selectCheckoutCycle(currentOrder, interval)">
                    <strong>{{ t(interval) }}</strong>
                    <small v-if="interval === 'yearly'" class="yearly-savings-badge">{{ t('yearlySavingsBadge') }}</small>
                  </span>
                  <span class="bc-checkout-cycle-price"><strong>{{ billingMoney(planPrice({ plan: currentOrder.plan, cycle: interval }) / (interval === 'yearly' ? 12 : 1)) }}</strong> {{ t('monthRate') }}</span>
                  <span class="bc-checkout-cycle-note">{{ interval === 'yearly' ? t('annually', { price: billingMoney(planPrice({ plan: currentOrder.plan, cycle: interval })) }) : t('monthlyBill') }}</span>
                </label>
              </fieldset>
              <div v-if="checkoutUpgrade" class="bc-upgrade-notes">
                <i18n-t keypath="checkoutProrationNote" tag="p" class="bc-checkout-note" scope="global">
                  <template #difference><strong>{{ t('checkoutUpgradeDifference') }}</strong></template>
                </i18n-t>
              </div>
              <p v-if="recovery?.stage === 'ended'" class="bc-checkout-note">{{ t('recoveryNoDataPromise') }}</p>
            </section>
            <section class="bc-checkout-summary" aria-labelledby="checkout-summary-title">
              <h3 id="checkout-summary-title" class="bc-checkout-summary-heading">{{ t('checkoutPaymentSummary') }}</h3>
              <div class="bc-checkout-order-meta">
                <h4>{{ t(checkoutDraft ? 'subscriptionDetails' : 'orderDetails') }}</h4>
                <dl class="billing-summary">
                  <div><dt>{{ t('orderType') }}</dt><dd>{{ t(currentOrder.action) }}</dd></div>
                  <div v-if="currentOrder.id"><dt>{{ t('orderNumber') }}</dt><dd>{{ currentOrder.id }}</dd></div>
                  <div v-if="currentOrder.id"><dt>{{ t('interval') }}</dt><dd>{{ t(currentOrder.cycle) }}</dd></div>
                  <div><dt>{{ t('expectedEffectiveDate') }}</dt><dd>{{ date(currentOrder.effective) }}</dd></div>
                  <div><dt>{{ t(checkoutUpgrade ? 'periodEnd' : 'expectedPeriodEnd') }}</dt><dd>{{ date(currentOrder.end) }}</dd></div>
                  <div v-if="checkoutUpgrade"><dt>{{ t('upgradeRenewalPrice') }}</dt><dd>{{ formatCyclePrice(currentOrder.price, currentOrder.cycle) }}</dd></div>
                </dl>
              </div>
              <div class="bc-checkout-payment-actions">
                <dl v-if="!stripeSandboxCheckout" class="billing-summary bc-checkout-payment-totals" aria-live="polite">
                  <div><dt>{{ t('checkoutSubtotalBeforeTax') }}</dt><dd>{{ billingMoney(checkoutTax.subtotal) }}</dd></div>
                  <div><dt>{{ t('checkoutTax') }}</dt><dd>{{ billingMoney(checkoutTax.tax) }}</dd></div>
                </dl>
                <p v-if="stripeSandboxCheckout" class="bc-checkout-note bc-checkout-tax">{{ t('stripeTaxAtCheckout') }}</p>
                <div class="bc-checkout-review-actions">
                  <dl class="bc-checkout-total" aria-live="polite">
                    <dt>{{ t(stripeSandboxCheckout ? 'checkoutEstimatedTotal' : checkoutUpgrade ? 'upgradeOrderTotal' : 'checkoutTotalWithTax') }}</dt>
                    <dd><strong>{{ billingMoney(currentOrder.amount) }}</strong></dd>
                  </dl>
                  <div id="checkout-renewal-note" class="bc-review-renewal" aria-live="polite">
                    <p v-if="checkoutUpgrade" class="bc-checkout-note"><strong>{{ t('upgradeAfterPayment') }}</strong></p>
                    <p v-if="checkoutUpgrade && subscription?.scheduled" class="bc-checkout-note">{{ t('upgradeClearsSchedule') }}</p>
                    <p class="bc-checkout-note">{{ checkoutRenewalNote(currentOrder) }}</p>
                  </div>
                  <button v-if="!stripeSandboxCheckout" ref="hostedContinue" type="button" class="btn primary" :aria-haspopup="checkoutRequiresReplacement ? 'dialog' : undefined" :aria-describedby="['checkout-renewal-note', checkoutNextStepNote && 'checkout-next-step-note', checkoutUnavailable && 'checkout-unavailable-note'].filter(Boolean).join(' ')" @click="continueToHostedPayment">{{ t(checkoutUnavailable ? 'checkoutRetryOpening' : 'stripeContinue') }}</button>
                  <p v-if="checkoutNextStepNote" id="checkout-next-step-note" class="bc-checkout-note bc-checkout-next-step">{{ t(checkoutNextStepNote) }}</p>
                </div>
                <StripeCheckoutPreview v-if="stripeSandboxCheckout" :key="`${profile}:${currentOrder.id}`" :order="currentOrder" variant="hosted" renewal-note-id="checkout-renewal-note" :auto-renew="standardAutoRenew" :profile="profile" @active="stripeActive = $event" @paid="completeStripePreview" />
                <div role="status">
                  <p v-if="checkoutUnavailable" id="checkout-unavailable-note" class="bc-checkout-note bc-checkout-unavailable">{{ t('checkoutUnavailableNote') }}</p>
                </div>
                <div class="bc-checkout-secondary-actions">
                  <button v-if="checkoutDraft" type="button" class="bc-checkout-secondary-button" aria-haspopup="dialog" @click="openModal('checkoutBillingHelp')">{{ t('checkoutBillingHelp') }}</button>
                  <button v-if="currentOrder.id" type="button" class="bc-checkout-secondary-button" aria-haspopup="dialog" :disabled="submittingPayment || stripeActive" @click="openModal('cancelOrder')">{{ t('cancelOrder') }}</button>
                  <button v-if="currentOrder.id" type="button" class="bc-checkout-secondary-button bc-checkout-support-button" aria-haspopup="dialog" @click="openModal('billingSupport')">
                    <Mail class="icon" aria-hidden="true" />
                    <span>{{ t('billingSupport') }}</span>
                  </button>
                </div>
              </div>
            </section>
          </div>
          <template v-else-if="view === 'order'">
            <div class="bc-order-drawer-backdrop" aria-hidden="true" @click="closeOrderDrawer" />
            <aside class="bc-order-drawer" aria-labelledby="order-drawer-title" aria-modal="true" role="dialog">
              <header class="bc-order-drawer-header">
                <div>
                  <span class="bc-order-drawer-kicker">{{ t('orderDetails') }}</span>
                  <h2 id="order-drawer-title">{{ orderTitle(currentOrder) }}</h2>
                  <p>{{ currentOrder.id }}</p>
                </div>
                <button type="button" class="btn icon-only" :aria-label="t('close')" @click="closeOrderDrawer">×</button>
              </header>
              <div class="bc-order-drawer-content">
                <div class="bc-order-drawer-status-row">
                  <span class="billing-state" :class="billingRecordFor(currentOrder.status).tone">{{ t(currentOrder.status) }}</span>
                </div>
                <div class="bc-order-drawer-amount" :class="{ 'is-quoted': !orderPayment?.amountLabel }">
                  <span>{{ t(orderPayment?.amountLabel ?? 'quotedAmount') }}</span>
                  <strong>{{ orderPaymentAmountIsConfirmed(currentOrder) ? paidAmount(currentOrder) : billingMoney(currentOrder.amount) }}</strong>
                  <small v-if="currentOrder.action === 'upgrade'">{{ t('orderProrationNote') }}</small>
                </div>
                <section class="bc-order-drawer-section" aria-labelledby="order-info-title">
                  <h3 id="order-info-title">{{ t('orderInfo') }}</h3>
                  <dl class="billing-summary">
                    <div><dt>{{ t('plan') }}</dt><dd>{{ t(currentOrder.plan) }}</dd></div>
                    <div><dt>{{ t('interval') }}</dt><dd>{{ t(currentOrder.cycle) }}</dd></div>
                    <div><dt>{{ t('orderType') }}</dt><dd>{{ t(currentOrder.action) }}</dd></div>
                    <div><dt>{{ t('orderTime') }}</dt><dd>{{ orderCreatedAt(currentOrder) }}</dd></div>
                    <div v-if="currentOrder.status === 'pending' && currentOrder.expiresAt"><dt>{{ t('checkoutDeadline') }}</dt><dd>{{ paymentDeadline(currentOrder.expiresAt) }}</dd></div>
                    <template v-if="orderPeriod">
                      <div v-if="currentOrder.status === 'paid' && currentOrder.appliedOn && currentOrder.appliedOn !== currentOrder.effective"><dt>{{ t('expectedEffectiveDate') }}</dt><dd>{{ date(currentOrder.effective) }}</dd></div>
                      <div><dt>{{ t(orderPeriod.start) }}</dt><dd>{{ date(currentOrder.status === 'paid' ? currentOrder.appliedOn ?? currentOrder.effective : currentOrder.effective) }}</dd></div>
                      <div><dt>{{ t(orderPeriod.end) }}</dt><dd>{{ date(currentOrder.end) }}</dd></div>
                    </template>
                    <div v-if="currentOrder.proration"><dt>{{ t('orderProrationPeriod') }}</dt><dd>{{ date(currentOrder.effective) }} – {{ date(currentOrder.end) }}</dd></div>
                    <div v-if="currentOrder.proration"><dt>{{ t('orderProrationCalculation') }}</dt><dd>{{ t('orderProrationFormula', { before: billingMoney(currentOrder.proration.previousPrice), after: billingMoney(currentOrder.price), remaining: currentOrder.proration.remainingDays, total: currentOrder.proration.totalDays }) }}</dd></div>
                    <div v-if="currentOrder.issue"><dt>{{ t('orderIssueDate') }}</dt><dd>{{ date(currentOrder.issue.date) }}</dd></div>
                  </dl>
                </section>
                <section class="bc-order-drawer-section" aria-labelledby="payment-info-title">
                  <h3 id="payment-info-title">{{ t('paymentInfo') }}</h3>
                  <dl class="billing-summary">
                    <div v-if="orderPayment"><dt>{{ t('paymentStatus') }}</dt><dd><span class="billing-state" :class="orderPayment.tone">{{ t(orderPayment.status) }}</span></dd></div>
                    <div v-if="currentOrder.paymentMethod"><dt>{{ t('paymentMethod') }}</dt><dd>{{ paymentMethodLabel(currentOrder.paymentMethod, currentOrder.paymentCardLast4) }}</dd></div>
                    <div v-if="orderPaidAt(currentOrder)"><dt>{{ t(paymentTimestampLabel(currentOrder)) }}</dt><dd>{{ orderPaidAt(currentOrder) }}</dd></div>
                    <div v-if="currentOrder.charge?.reference"><dt>{{ t('paymentReference') }}</dt><dd class="bc-payment-reference">{{ currentOrder.charge.reference }}</dd></div>
                    <div v-if="stripeInvoices.has(currentOrder)"><dt>{{ t('paymentDocument') }}</dt><dd><a class="btn link" :href="stripeInvoices.get(currentOrder)" target="_blank" rel="noopener noreferrer">{{ t('paymentViewInvoice') }}</a></dd></div>
                  </dl>
                </section>
                <p v-if="currentOrder.status === 'activationIssue'" class="billing-notice">{{ t('activationIssueProgressNote') }}</p>
                <p v-if="orderIssueReason" class="billing-notice">{{ t(orderIssueReason) }}</p>
                <p v-else-if="replacedByOrder" class="billing-notice">{{ t('orderReplacedNote', { order: replacedByOrder.id }) }}</p>
              </div>
              <footer class="bc-order-drawer-footer">
                <button type="button" class="btn" aria-haspopup="dialog" @click="openModal('billingSupport')">{{ t('billingSupport') }}</button>
                <button v-if="replacedByOrder" type="button" class="btn primary" @click="openOrder(replacedByOrder)">{{ t('viewReplacementOrder') }}</button>
                <button v-if="billingRecordFor(currentOrder.status).action !== 'billViewDetails'" type="button" class="btn primary" @click="openOrder(currentOrder)">{{ t(billingRecordFor(currentOrder.status).action) }}</button>
              </footer>
            </aside>
          </template>
          <section v-else class="billing-card bc-result" aria-labelledby="payment-result-title" aria-live="polite">
            <span class="bc-result-icon" :class="billingRecordFor(currentOrder.status).tone" aria-hidden="true"><component :is="currentOrder.status === 'paid' ? CircleCheck : ['failed', 'cancelled'].includes(currentOrder.status) ? XCircle : Clock" class="icon" /></span>
            <h2 id="payment-result-title">{{ t(paymentResultTitle) }}</h2>
            <p v-if="currentOrder.status === 'processing'">{{ t(paymentStillPending ? 'paymentStillPending' : 'paymentPendingNote') }}</p>
            <p v-if="currentOrder.status === 'activating'">{{ t('activationPendingNote') }}</p>
            <p v-if="currentOrder.status === 'failed'">{{ t('paymentFailedNote') }}</p>
            <p v-if="currentOrder.status === 'cancelled'">{{ t('orderCancelledNotice') }}</p>
            <p v-if="currentOrder.status === 'activationIssue'">{{ t('activationIssueProgressNote') }}</p>
            <p v-if="currentOrder.status === 'superseded'">{{ t('supersededNote') }}</p>
            <p v-if="currentOrder.status === 'orderExpired'">{{ t('orderExpiredNote') }}</p>
            <p v-if="replacedByOrder">{{ t('orderReplacedNote', { order: replacedByOrder.id }) }}</p>
            <dl class="billing-summary bc-payment-result-summary">
              <div>
                <dt>{{ t('orderNumber') }}</dt>
                <dd class="bc-payment-result-order-number">
                  <span>{{ currentOrder.id }}</span>
                  <ElTooltip :content="t('copyOrderNumber')" :trigger="['hover', 'focus']" placement="top" effect="dark" :show-after="250">
                    <button type="button" class="bc-order-number-copy" :aria-label="t('copyOrderNumber')" @click="copyOrderNumber(currentOrder.id)">
                      <Copy aria-hidden="true" />
                    </button>
                  </ElTooltip>
                </dd>
              </div>
              <div><dt>{{ t('plan') }}</dt><dd>{{ orderTitle(currentOrder) }}</dd></div>
              <div><dt>{{ t(orderPayment?.amountLabel ?? 'orderAmount') }}</dt><dd><strong>{{ orderPaymentAmountIsConfirmed(currentOrder) ? paidAmount(currentOrder) : billingMoney(currentOrder.amount) }}</strong></dd></div>
              <div v-if="currentOrder.paymentMethod"><dt>{{ t('paymentMethod') }}</dt><dd>{{ paymentMethodLabel(currentOrder.paymentMethod, currentOrder.paymentCardLast4) }}</dd></div>
              <div v-if="currentOrder.status === 'paid'"><dt>{{ t('periodEnd') }}</dt><dd>{{ date(currentOrder.end) }}</dd></div>
            </dl>
            <div class="bc-page-actions">
              <button v-if="currentOrder.status !== 'paid'" type="button" class="btn" @click="returnFromPayment">{{ t(paymentBackLabel) }}</button>
              <button type="button" class="btn" @click="go('order', currentOrder.id)">{{ t('viewOrderDetails') }}</button>
              <button v-if="currentOrder.status === 'paid'" type="button" class="btn primary" @click="returnFromPayment">{{ t(progressReturn ? paymentBackLabel : 'viewSubscription') }}</button>
              <button v-if="currentOrder.status === 'failed' || currentOrder.status === 'pending'" type="button" class="btn primary" @click="openOrder(currentOrder)">{{ t(currentOrder.status === 'failed' ? 'retry' : 'continue') }}</button>
              <button v-if="currentOrder.status === 'orderExpired'" type="button" class="btn primary" @click="go('plans')">{{ t('overviewViewPlans') }}</button>
              <button v-if="replacedByOrder" type="button" class="btn primary" @click="openOrder(replacedByOrder)">{{ t('viewReplacementOrder') }}</button>
              <button v-if="currentOrder.status === 'activationIssue' || currentOrder.demoAwaitingReconciliation" type="button" class="btn" aria-haspopup="dialog" @click="openModal('billingSupport')">{{ t('billingSupport') }}</button>
              <button v-if="isAwaitingCompletion(currentOrder)" type="button" class="btn primary" @click="refreshPaymentStatus(currentOrder)">{{ t('refreshStatus') }}</button>
            </div>
          </section>
        </template>
      </div>
      </div>
    </main>
  </div>
  </div>
  <dialog id="preview-dialog" ref="dialog" class="preview-dialog" aria-labelledby="modal-title">
    <div class="dialog-title"><h2 id="modal-title" ref="dialogHeading" tabindex="-1">{{ t(modalTitle) }}</h2><button type="button" class="btn icon-only" :aria-label="t('close')" @click="dialog?.close()">×</button></div>
    <div class="dialog-content">
      <template v-if="modal === 'scenarios'">
        <fieldset class="scenario-profiles"><legend>{{ t('demoMembership') }}</legend><button v-for="item in membershipScenes" :key="item" type="button" class="btn" :aria-pressed="membershipScene === item" @click="selectMembershipScene(item)">{{ t(item) }}</button></fieldset>
        <p v-if="canSwitchOrganization" class="scenario-profile-note">{{ t('multiOrgSceneNote') }}</p>
        <p v-else-if="!personal" class="scenario-profile-note">{{ t('personalOnlyNote') }}</p>
        <template v-if="personal">
        <p>{{ t('demoHint') }}</p>
        <div v-if="loadedScenario" class="scenario-reload">
          <span>{{ t('demoLoadedScenario', { scenario: t(loadedScenario) }) }}</span>
          <button type="button" class="btn" :aria-description="t('demoReloadScenarioNote')" @click="reloadScenario">{{ t('demoReloadScenario') }}</button>
        </div>
        <div class="scenario-grid">
          <button v-for="scene in scenarios" :key="scene" type="button" class="btn scenario-option" :aria-current="scene === loadedScenario ? 'true' : undefined" :aria-disabled="scene === loadedScenario || undefined" @click="selectScenario(scene)">
            {{ t(scene) }}<CircleCheck v-if="scene === loadedScenario" class="icon" aria-hidden="true" />
          </button>
        </div>
        <div v-if="recoveryMailKey" class="bc-page-actions"><button type="button" class="btn" @click="openModal('recoveryEmail')">{{ t('recoveryEmail') }}</button></div>
        <label v-if="!demoMissingPaymentWebhook" class="scenario-outcome">{{ t('nextResult') }}<select v-model="outcome" class="control"><option v-for="result in outcomes" :key="result" :value="result">{{ t(result) }}</option></select></label>
        <div v-if="awaitingReconciliation" class="bc-page-actions"><button type="button" class="btn" @click="runDemoReconciliation">{{ t('demoReconcilePayment') }}</button></div>
        <label class="scenario-outcome">{{ t('demoRenewalVerification') }}<select v-model="demoRenewalVerification" class="control"><option value="verified">{{ t('renewalVerificationSuccess') }}</option><option value="pending">{{ t('renewalMethodConfirming') }}</option><option value="failed">{{ t('failed') }}</option></select></label>
        <label class="scenario-outcome">
          {{ t('demoWalletAvailability') }}
          <select v-model="walletAvailability" class="control">
            <option v-for="(label, value) in walletAvailabilityOptions" :key="value" :value="value">{{ t(label) }}</option>
          </select>
        </label>
        <div v-if="canDemoTokenReset || (subscription?.status === 'active' && !inFlight)" class="bc-page-actions">
          <button v-if="canDemoTokenReset" type="button" class="btn" @click="advanceAccountDate(account, tokenResetDate); refreshUsage(); dialog?.close(); go('usage')">{{ t('demoAdvanceTokenMonth') }}</button>
          <template v-if="subscription?.status === 'active' && !inFlight">
            <button type="button" class="btn" @click="nextRenewal(account, 'paid'); dialog?.close(); go('home')">{{ t('demoRenewal') }}</button>
            <button type="button" class="btn" @click="nextRenewal(account, 'failed'); dialog?.close(); go('home')">{{ t('demoFailedRenewal') }}</button>
          </template>
        </div>
        </template>
      </template>
      <template v-else-if="modal === 'cancelOrder' && checkoutOrder">
        <p class="bc-dialog-note">{{ t('cancelOrderEffect') }}</p>
        <p v-if="subscription" class="bc-dialog-note">{{ t(subscription.scheduled ? 'cancelOrderKeepsSchedule' : 'cancelOrderKeepsSubscription') }}</p>
        <dl class="billing-summary bc-dialog-summary">
          <div><dt>{{ t('plan') }}</dt><dd>{{ orderTitle(checkoutOrder) }}</dd></div>
          <div><dt>{{ t('orderNumber') }}</dt><dd>{{ checkoutOrder.id }}</dd></div>
          <div><dt>{{ t('billAmountDue') }}</dt><dd>{{ billingMoney(checkoutOrder.amount) }}</dd></div>
        </dl>
        <div class="bc-page-actions">
          <button ref="keepOrderButton" type="button" class="btn" @click="dialog?.close()">{{ t('keepOrder') }}</button>
          <button type="button" class="btn bc-confirm-cancel-order" @click="confirmModal">{{ t('confirmCancelOrder') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'replaceCheckoutOrder' && replacementOrder && checkoutDraft">
        <div class="bc-checkout-replacement-summary">
          <section>
            <h3>{{ t('checkoutOriginalOrder') }}</h3>
            <p>{{ orderTitle(replacementOrder) }}</p>
            <strong>{{ t('checkoutOriginalAmount', { amount: billingMoney(replacementOrder.amount) }) }}</strong>
            <p class="bc-replacement-order-meta">{{ t('orderNumber') }} {{ replacementOrder.id }}<template v-if="replacementOrder.expiresAt"><br />{{ t('checkoutDeadlineAt', { deadline: paymentDeadline(replacementOrder.expiresAt) }) }}</template></p>
          </section>
          <section>
            <h3>{{ t('checkoutNewSelection') }}</h3>
            <p>{{ orderTitle(checkoutDraft) }}</p>
            <strong>{{ t('checkoutNewAmount', { amount: billingMoney(checkoutDraft.amount) }) }}</strong>
            <p class="bc-replacement-order-meta">{{ t('checkoutNewOrderOnConfirm') }}</p>
          </section>
        </div>
        <div class="bc-replacement-effects bc-dialog-summary">
          <p>{{ t('replaceUpgradeOrderCreates') }} <strong>{{ t('replaceUpgradeOrderCloses') }}</strong></p>
          <p>{{ t('replaceUpgradeOrderNoCharge') }}</p>
        </div>
        <div class="bc-page-actions">
          <button ref="keepOrderButton" type="button" class="btn" @click="dialog?.close()">{{ t('checkoutKeepOriginalOrder') }}</button>
          <button type="button" class="btn primary" @click="confirmModal">{{ t('replaceUpgradeOrderContinue') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'checkoutBillingHelp' && checkoutDraft">
        <div class="bc-billing-help">
          <section class="bc-billing-help__cost">
            <div class="bc-billing-help__total">
              <h3>{{ t('checkoutTotalWithTax') }}</h3>
              <strong>{{ billingMoney(checkoutDraft.amount) }}</strong>
            </div>
            <dl class="billing-summary">
              <div><dt>{{ t('checkoutSubtotalBeforeTax') }}</dt><dd>{{ billingMoney(checkoutTax.subtotal) }}</dd></div>
              <div><dt>{{ t('checkoutTax') }}</dt><dd>{{ billingMoney(checkoutTax.tax) }}</dd></div>
            </dl>
            <p v-if="checkoutUpgrade" class="bc-dialog-note">{{ t('checkoutBillingHelpUpgrade') }}</p>
          </section>
          <section class="bc-billing-help__renewal">
            <h3>{{ t('checkoutBillingHelpRenewal') }}</h3>
            <template v-if="standardAutoRenew">
              <p><strong>{{ t('checkoutLabeledValue', { label: t('nextChargeDate'), value: `${date(checkoutDraft.end)} · ${formatCyclePrice(checkoutDraft.price, checkoutDraft.cycle)}` }) }}</strong></p>
              <p>{{ t('checkoutBillingHelpManage') }}</p>
            </template>
            <p v-else>{{ checkoutRenewalNote(checkoutDraft) }}</p>
          </section>
          <p class="bc-billing-help__payment">{{ t('checkoutBillingHelpExpiry', { minutes: checkoutLifetimeMinutes }) }}</p>
        </div>
        <div class="bc-page-actions">
          <button type="button" class="btn primary" @click="dialog?.close()">{{ t('checkoutBillingHelpDone') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'manage' && subscription && renewalChoice">
        <template v-if="!confirmingRenewal">
          <p class="bc-dialog-note"><strong>{{ t(subscription.autoRenew ? 'autoRenewalOn' : 'autoRenewalOff') }}</strong></p>
          <p v-if="!subscription.autoRenew" class="bc-dialog-note">{{ t('disableRenewalNoCharge') }} {{ t('disableRenewalEffect', { date: date(subscription.end) }) }}</p>
        </template>
        <template v-else-if="subscription.autoRenew">
          <p class="bc-dialog-note"><strong>{{ t('disableRenewalNoCharge') }}</strong> {{ t('disableRenewalEffect', { date: date(subscription.end) }) }}</p>
          <p class="bc-dialog-note">{{ t('disableRenewalExpiryNote', { days: demoRecoveryDays }) }}</p>
          <p v-if="subscription.scheduled" class="bc-dialog-note">{{ t('scheduleRetained', { plan: orderTitle(subscription.scheduled) }) }}</p>
        </template>
        <p v-else class="bc-dialog-note"><strong>{{ t('enableRenewalEffect') }}</strong></p>
        <template v-if="!confirmingRenewal || !subscription.autoRenew">
          <p v-if="renewalMethodFeedback" class="bc-dialog-note" role="status">{{ t(renewalMethodFeedback) }}</p>
          <p v-if="subscription.demoRenewalCardPending" class="billing-notice bc-dialog-summary" role="status">{{ t(confirmingRenewal ? 'enableRenewalMethodPendingNote' : 'renewalMethodPendingNote') }}</p>
          <dl class="billing-summary bc-dialog-summary">
            <template v-if="subscription.autoRenew || confirmingRenewal">
              <div><dt>{{ t('nextChargeDate') }}</dt><dd>{{ date(subscription.end) }}</dd></div>
              <div><dt>{{ t('nextChargeAmount') }}</dt><dd><strong>{{ recurringPrice(renewalChoice) }}</strong></dd></div>
              <div><dt>{{ t('nextRenewalPlan') }}</dt><dd>{{ orderTitle(renewalChoice) }}</dd></div>
            </template>
            <div>
              <dt>{{ t(subscription.autoRenew || confirmingRenewal ? 'nextChargeMethod' : 'renewalChargeMethod') }}</dt>
              <dd class="bc-renewal-method-value">
                <span>{{ renewalMethodLabel }}</span>
                <button v-if="subscription.demoRenewalCardPending" type="button" class="btn link" @click="refreshRenewalCard">{{ t('refreshStatus') }}</button>
                <button v-else ref="changeRenewalMethodButton" type="button" class="btn link" :aria-expanded="editingRenewalMethod" aria-controls="renewal-method-handoff" @click="setRenewalMethodEditing(!editingRenewalMethod)">{{ t(renewalMethod ? 'changeRenewalMethod' : 'setRenewalMethod') }}</button>
              </dd>
            </div>
          </dl>
          <div v-show="editingRenewalMethod" id="renewal-method-handoff" class="bc-renewal-method-handoff">
            <p class="bc-dialog-note">{{ t(subscription.autoRenew ? 'stripeRenewalHandoff' : 'changeRenewalMethodOffNote') }}</p>
            <div class="bc-page-actions">
              <button type="button" class="btn" @click="setRenewalMethodEditing(false)">{{ t('cancel') }}</button>
              <button type="button" class="btn primary" @click="startHostedRenewalSetup">{{ t('stripeContinueRenewalSetup') }}</button>
            </div>
          </div>
          <div v-if="(subscription.autoRenew || confirmingRenewal) && !renewalChoiceFits" class="billing-notice bc-dialog-summary bc-renewal-storage-notice">
            <p>{{ t(subscription.autoRenew ? 'upcomingRenewalStorageNote' : 'enableRenewalStorageNote', { used: size(account.storage), limit: size(planFor(renewalChoice.plan).storage) }) }}</p>
            <div class="bc-dialog-alternative">
              <a class="bc-dialog-link" :href="routeHash('usage')" @click.exact="dialog?.close()">{{ t('viewBackupStorageUsage') }}<ChevronRight class="icon" aria-hidden="true" /></a>
              <a v-if="subscription.scheduled" class="bc-dialog-link" :href="routeHash('plans')" @click.exact="dialog?.close()">{{ t('changeScheduledPlan') }}<ChevronRight class="icon" aria-hidden="true" /></a>
            </div>
          </div>
        </template>
        <p v-if="confirmingRenewal && !subscription.autoRenew && !renewalMethod && !subscription.demoRenewalCardPending && !editingRenewalMethod" class="billing-notice bc-dialog-summary">{{ t('renewalMethodRequired') }}</p>
        <div v-if="confirmingRenewal && !editingRenewalMethod" class="bc-page-actions">
          <button type="button" class="btn" @click="setRenewalConfirmation(false)">{{ t('renewalDialogBack') }}</button>
          <button type="button" class="btn primary" :disabled="!subscription.autoRenew && !canEnableAutoRenewal" @click="confirmModal">{{ t(subscription.autoRenew ? 'confirmDisableRenewal' : 'confirmEnableRenewal') }}</button>
        </div>
        <div v-else-if="!editingRenewalMethod" class="bc-page-actions">
          <button type="button" class="btn" @click="setRenewalConfirmation(true)">{{ t(subscription.autoRenew ? 'disableRenewal' : 'enableRenewal') }}</button>
          <button type="button" class="btn primary" @click="dialog?.close()">{{ t('renewalDialogDone') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'schedule' && subscription">
        <div class="bc-schedule-dialog-summary">
          <dl class="billing-summary">
            <div><dt>{{ t('current') }}</dt><dd>{{ orderTitle(subscription) }}</dd></div>
            <div v-if="subscription.scheduled"><dt>{{ t('existingScheduledPlan') }}</dt><dd>{{ orderTitle(subscription.scheduled) }}</dd></div>
            <div><dt>{{ t(subscription.scheduled ? 'newScheduledPlan' : 'nextPeriodSchedule') }}</dt><dd><strong>{{ orderTitle(nextRenewalDialogPlan) }}</strong></dd></div>
            <div class="bc-schedule-dialog-renewal">
              <dt>{{ t(subscription.autoRenew ? 'estimatedScheduledRenewal' : 'estimatedNextPeriodPrice') }}</dt>
              <dd>
                <strong v-if="subscription.autoRenew">{{ t('scheduledRenewalDateAndPrice', { date: date(subscription.end), price: recurringPrice(nextRenewalDialogPlan) }) }}</strong>
                <strong v-else>{{ recurringPrice(nextRenewalDialogPlan) }}</strong>
              </dd>
            </div>
          </dl>
          <p class="bc-dialog-note">{{ t(subscription.autoRenew ? 'scheduleAutomaticEffect' : 'scheduleManualEffect') }}</p>
        </div>
        <div class="bc-schedule-dialog-guidance">
          <i18n-t keypath="scheduleEffect" tag="p" class="bc-dialog-note" scope="global">
            <template #noCharge><strong>{{ t('scheduleNoCharge') }}</strong></template>
          </i18n-t>
          <p v-if="subscription.scheduled" class="bc-dialog-note bc-schedule-replacement-note">{{ t('replaceScheduleEffect') }}</p>
        </div>
        <div class="bc-page-actions">
          <button ref="keepScheduleButton" type="button" class="btn" @click="dialog?.close()">{{ t('cancel') }}</button>
          <button type="button" class="btn primary" @click="confirmModal">{{ t(subscription.scheduled ? 'replaceSchedule' : 'confirmSchedule') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'unschedule' && subscription?.scheduled">
        <p class="bc-dialog-note">{{ t('removeScheduleEffect', { plan: orderTitle(subscription.scheduled) }) }}</p>
        <template v-if="subscription.autoRenew && subscription.status === 'active'">
          <p v-if="account.storage > current.storage" class="bc-dialog-note">{{ t('removeScheduleStorageEffect') }}</p>
          <template v-else>
            <p class="bc-dialog-note">{{ t('removeScheduleAutoEffect') }}</p>
            <dl class="billing-summary bc-dialog-summary">
              <div><dt>{{ t('nextRenewalPlan') }}</dt><dd>{{ orderTitle(subscription) }}</dd></div>
              <div><dt>{{ t('nextRenewal') }}</dt><dd>{{ date(subscription.end) }}</dd></div>
              <div><dt>{{ t('nextPayment') }}</dt><dd><strong>{{ recurringPrice(subscription) }}</strong></dd></div>
            </dl>
          </template>
        </template>
        <p v-else-if="subscription.status === 'expired'" class="bc-dialog-note">{{ t('removeScheduleExpiredEffect') }}</p>
        <p v-else class="bc-dialog-note">{{ t('removeScheduleManualEffect') }}</p>
        <p v-if="showBlockedScheduleCard && !renewalChoiceFits" class="bc-dialog-note bc-dialog-alternative">
          <a class="bc-dialog-link" :href="routeHash('plans', '', true)" aria-describedby="renewal-browse-note" @click.exact="dialog?.close()">
            {{ t('viewEligibleRenewalPlans') }}<ChevronRight class="icon" aria-hidden="true" />
          </a>
          <span id="renewal-browse-note">{{ t('browsePlansKeepsSchedule') }}</span>
        </p>
        <div class="bc-page-actions">
          <button type="button" class="btn" @click="dialog?.close()">{{ t('keepScheduledChange') }}</button>
          <button type="button" class="btn primary" @click="confirmModal">{{ t('confirmRemoveSchedule') }}</button>
        </div>
      </template>
      <p v-else-if="modal === 'scope'">{{ t('previewScope') }}</p>
      <template v-else-if="modal === 'switchFree'">
        <p class="bc-dialog-note">{{ t('switchFreeNote') }}</p>
        <dl class="billing-summary bc-dialog-summary">
          <div><dt>{{ t('usedStorage') }}</dt><dd>{{ size(account.storage) }} / {{ size(planFor('free').storage) }}</dd></div>
          <div><dt>{{ t('checkoutTokenQuota') }}</dt><dd>{{ number(planFor('free').tokens) }}</dd></div>
        </dl>
        <p class="bc-dialog-note">{{ t('switchFreeEffect') }}</p>
        <p v-if="subscription?.scheduled" class="bc-dialog-note">{{ t('switchFreeClearsSchedule') }}</p>
        <div class="bc-page-actions"><button type="button" class="btn" @click="dialog?.close()">{{ t('stayOnCurrentPlan') }}</button><button type="button" class="btn primary" :disabled="!canSwitchToFree" @click="confirmModal">{{ t('confirmSwitchFree') }}</button></div>
      </template>
      <template v-else-if="(modal === 'recoveryEmail' || modal === 'notifications') && recoveryMailKey">
        <div v-if="modal === 'recoveryEmail'" class="bc-recovery-mail">
          <h3>{{ t(recoveryMailKey) }}</h3>
          <template v-if="canStartRestore">
            <p v-if="recovery?.stage === 'open'">{{ t('recoveryMailOpenNote', { days: demoRecoveryDays }) }}</p>
            <div class="bc-recovery-mail-callout" :class="{ 'is-urgent': recovery?.stage === 'lastDay' }">
              <Clock class="icon" aria-hidden="true" />
              <i18n-t keypath="recoveryDeadlineAction" tag="p" scope="global">
                <template #deadline><strong>{{ recoveryEmailDeadline }}</strong></template>
              </i18n-t>
            </div>
            <p>{{ t('recoveryDeadlineEffect') }}</p>
            <p>{{ t('recoveryUnavailableFeatures') }}</p>
          </template>
          <template v-else>
            <div class="bc-recovery-mail-callout is-ended">
              <CalendarX class="icon" aria-hidden="true" />
              <p>{{ t('recoveryEndedNote') }}</p>
            </div>
            <p>{{ t('recoveryNoDataPromise') }}</p>
          </template>
        </div>
        <template v-else>
          <h3>{{ t(recoveryMailKey) }}</h3>
          <p>{{ recoveryNote }}</p>
          <p v-if="recovery?.stage === 'open'">{{ recoveryPolicy }}</p>
          <p v-if="recovery?.stage === 'ended'">{{ t('recoveryNoDataPromise') }}</p>
        </template>
        <div class="bc-page-actions" :class="{ 'bc-recovery-mail-actions': modal === 'recoveryEmail' }">
          <button v-if="canStartRestore" type="button" class="btn primary" @pointerenter="prepareRecoveryPreview" @focus="prepareRecoveryPreview" @click="dialog?.close(); go('restore')">{{ t('recoveryMailRestore') }}</button>
          <button type="button" class="btn" :class="{ primary: !canStartRestore }" @click="dialog?.close(); go('plans')">{{ t('recoveryMailRenewal') }}</button>
        </div>
      </template>
      <template v-else-if="modal === 'billingSupport'">
        <div class="bc-billing-support-fields">
          <div v-for="field in billingSupportFields.slice(hasConfiguredSupportEmail ? 0 : 2)" :key="field.label" class="bc-billing-support-field">
            <div class="bc-billing-support-field-heading">
              <h3>{{ t(field.label) }}</h3>
              <button type="button" class="btn" @click="copyBillingSupport(field)">{{ t(field.action) }}</button>
            </div>
            <p class="bc-billing-support-value" :class="{ 'is-template': field.label === 'billingSupportBodyLabel' }">{{ field.value }}</p>
            <p role="status" class="bc-billing-support-feedback" :class="{ 'is-error': billingSupportFeedback?.failed }">{{ billingSupportFeedback?.label === field.label ? t(billingSupportFeedback.failed ? 'billingSupportCopyFailed' : 'billingSupportCopied', { field: t(field.label) }) : '' }}</p>
          </div>
        </div>
        <p class="bc-dialog-note bc-billing-support-note">{{ t(hasConfiguredSupportEmail ? 'billingSupportNote' : 'billingSupportSafety') }}</p>
      </template>
      <p v-else-if="modal === 'personalSettings' || modal === 'notifications'">{{ t('previewAccountScope') }}</p>
    </div>
  </dialog>
  <HflToastViewport />
  </template>
</template>
