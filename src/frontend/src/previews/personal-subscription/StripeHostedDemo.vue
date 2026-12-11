<script setup lang="ts">
import { ArrowLeft, LockKeyhole } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import StripeDemoPaymentFields from './StripeDemoPaymentFields.vue'
import type { PaymentMethod, WalletMethod } from '../../personal-billing/model'
import merchantLogo from '../../../public/brand/images/hyperfilelens-lockup-on-light.png'

defineProps<{ title: string; total?: string; subtotal?: string; tax?: string; renewal: string; deadline?: string; autoRenew?: boolean; upgrade?: boolean; busy?: boolean; wallets?: WalletMethod[]; setupCardNumber?: string }>()
const emit = defineEmits<{ back: []; pay: [method: PaymentMethod] }>()
const { t } = useI18n()
const heading = ref<HTMLElement>()
onMounted(() => heading.value?.focus({ preventScroll: true }))
</script>

<template>
  <main class="hosted-demo scrollbar" aria-labelledby="stripe-hosted-title">
    <div class="hosted-demo-summary">
      <div class="hosted-demo-content">
        <button type="button" class="hosted-demo-back" :aria-label="t(setupCardNumber ? 'renewalDialogBack' : 'stripeBackToOrder')" :disabled="busy" @click="emit('back')">
          <ArrowLeft aria-hidden="true" />
          <img :src="merchantLogo" alt="HyperFileLens">
        </button>
        <span class="hosted-demo-badge">{{ t('stripeDemoBadge') }}</span>
        <p v-if="upgrade" class="hosted-demo-invoice">{{ t('stripeUpgradeInvoice') }}</p>
        <h1 id="stripe-hosted-title" ref="heading" tabindex="-1">{{ title }}</h1>
        <strong v-if="!setupCardNumber" class="hosted-demo-amount">{{ total }}</strong>
        <p>{{ renewal }}</p>
        <p v-if="deadline">{{ t('checkoutDeadlineAt', { deadline }) }}</p>
        <dl v-if="!setupCardNumber">
          <div><dt>{{ t('checkoutSubtotalBeforeTax') }}</dt><dd>{{ subtotal }}</dd></div>
          <div><dt>{{ t('checkoutTax') }}</dt><dd>{{ tax }}</dd></div>
          <div><dt>{{ t('total') }}</dt><dd><strong>{{ total }}</strong></dd></div>
        </dl>
      </div>
    </div>
    <div class="hosted-demo-payment">
      <div class="hosted-demo-content">
        <div v-if="wallets?.length" class="hosted-demo-wallets">
          <button v-for="wallet in wallets" :key="wallet" type="button" :disabled="busy" @click="emit('pay', wallet)">{{ t(wallet) }}</button>
        </div>
        <p v-if="wallets?.length" class="hosted-demo-divider">{{ t('stripeDemoOrCard') }}</p>
        <h2 v-else>{{ t('paymentMethod') }}</h2>
        <StripeDemoPaymentFields :card-number="setupCardNumber" />
        <button type="button" class="hosted-demo-submit" :disabled="busy" @click="emit('pay', 'card')">
          {{ setupCardNumber ? t('stripeSaveRenewalCard') : busy ? t('paymentSubmitting') : autoRenew && !upgrade ? t('stripeSubscribe') : t('payAmount', { price: total }) }}
        </button>
        <p v-if="autoRenew && !upgrade" class="hosted-demo-fineprint">{{ t('stripeRecurringAuthorization') }}</p>
        <p class="hosted-demo-fineprint">{{ t('stripeDemoNoCharge') }}</p>
        <footer>
          <span><LockKeyhole aria-hidden="true" /> {{ t('stripeDemoPoweredBy') }}</span>
          <a href="https://oneprocloud.com/eula" target="_blank" rel="noopener noreferrer">{{ t('checkoutTerms') }}</a>
          <a href="https://oneprocloud.com/privacy-policy" target="_blank" rel="noopener noreferrer">{{ t('checkoutPrivacy') }}</a>
        </footer>
      </div>
    </div>
  </main>
</template>

<style scoped>
.hosted-demo {
  position: fixed;
  inset: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  overflow: auto;
  color: #263044;
  background: #fff;
  color-scheme: light;
}
.hosted-demo-summary,
.hosted-demo-payment {
  display: flex;
  min-width: 0;
  padding: clamp(24px, 7vw, 104px) clamp(20px, 5vw, 72px) 36px;
}
.hosted-demo-summary {
  justify-content: flex-end;
  border-inline-end: 1px solid #e3e7ec;
  background: #f6f8fb;
}
.hosted-demo-content {
  width: min(100%, 390px);
}
.hosted-demo-back {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  margin: 0 0 16px;
  padding: 0;
  border: 0;
  color: inherit;
  background: transparent;
  font-weight: 650;
  cursor: pointer;
}
.hosted-demo-back:hover {
  color: #463bdb;
}
.hosted-demo-back img {
  width: auto;
  height: 22px;
}
.hosted-demo-invoice {
  margin-block-start: 18px;
  color: #56616f;
  font-size: 13px;
}
.hosted-demo-invoice + h1 {
  margin-block-start: 4px;
}
.hosted-demo svg {
  width: 16px;
  height: 16px;
}
.hosted-demo-badge {
  display: table;
  padding: 3px 8px;
  border-radius: 4px;
  color: #704109;
  background: #ffedce;
  font-size: 12px;
  font-weight: 650;
}
.hosted-demo h1 {
  margin: 18px 0 4px;
  font-size: 19px;
  font-weight: 650;
}
.hosted-demo h2 {
  margin: 0 0 18px;
  font-size: 20px;
}
.hosted-demo-amount {
  display: block;
  font-size: clamp(32px, 5vw, 44px);
  font-weight: 700;
  letter-spacing: -.03em;
}
.hosted-demo p {
  line-height: 1.55;
}
.hosted-demo dl {
  display: grid;
  gap: 10px;
  margin-block-start: 24px;
  border-block-start: 1px solid #dce1e7;
  padding-block-start: 16px;
}
.hosted-demo dl div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
}
.hosted-demo dd {
  margin: 0;
  white-space: nowrap;
}
.hosted-demo-wallets {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.hosted-demo-wallets button,
.hosted-demo-submit {
  flex: 1;
  min-height: 44px;
  padding: 9px 12px;
  border: 0;
  border-radius: 7px;
  color: #fff;
  background: #171923;
  font: inherit;
  font-weight: 650;
  cursor: pointer;
}
.hosted-demo-divider {
  margin: 18px 0;
  color: #56616f;
  text-align: center;
  font-size: 13px;
}
.hosted-demo-submit {
  width: 100%;
  margin-block-start: 20px;
  background: #5146e5;
}
.hosted-demo-submit:hover:not(:disabled) {
  background: #463bdb;
}
.hosted-demo button:disabled {
  opacity: .65;
  cursor: wait;
}
.hosted-demo button:focus-visible {
  outline: 2px solid #5146e5;
  outline-offset: 3px;
}
.hosted-demo-fineprint,
.hosted-demo footer {
  color: #56616f;
  text-align: center;
  font-size: 12px;
}
.hosted-demo-fineprint {
  margin-block-start: 10px;
}
.hosted-demo footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: center;
  gap: 6px 12px;
  margin-block-start: 28px;
}
.hosted-demo footer span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.hosted-demo footer a {
  color: inherit;
  text-underline-offset: 2px;
}
@media (max-width: 700px) {
  .hosted-demo {
    grid-template-columns: minmax(0, 1fr);
  }
  .hosted-demo-summary,
  .hosted-demo-payment {
    justify-content: center;
  }
  .hosted-demo-summary {
    border-inline-end: 0;
    border-block-end: 1px solid #e3e7ec;
  }
}
</style>
