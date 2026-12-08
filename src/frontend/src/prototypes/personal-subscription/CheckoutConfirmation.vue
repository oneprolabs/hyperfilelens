<script setup lang="ts">
import { ShieldCheck } from 'lucide-vue-next'
import { ref } from 'vue'
import { useI18n, type Composer } from 'vue-i18n'

const props = defineProps<{ autoRenew: boolean; renewalSchedule?: string; renewalSummaryId?: string; composer?: Composer }>()
const renewalAccepted = defineModel<boolean>({ required: true })
const renewalCheckbox = ref<HTMLInputElement>()
const renewalConsent = ref<HTMLLabelElement>()
const globalComposer = useI18n({ useScope: 'global' })
const t = (key: string) => (props.composer ?? globalComposer).t(key)
let renewalAttention: Animation | undefined

function focusRenewalConsent() {
  renewalCheckbox.value?.scrollIntoView({ block: 'center', inline: 'nearest' })
  renewalCheckbox.value?.focus({ preventScroll: true })
  renewalAttention?.cancel()
  if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    renewalAttention = renewalConsent.value?.animate(
      [0, -3, 3, -2, 0].map(offset => ({ transform: `translateX(${offset}px)` })),
      { duration: 240, easing: 'ease-in-out' },
    )
  }
}

defineExpose({ focusRenewalConsent })
</script>

<template>
  <div class="bc-checkout-confirmation">
    <div v-if="autoRenew || !renewalSummaryId" class="bc-renewal-choice bc-checkout-renewal">
      <ShieldCheck v-if="!renewalSummaryId" class="icon" aria-hidden="true" />
      <div v-if="autoRenew">
        <strong v-if="!renewalSummaryId">{{ t('checkoutAutoRenewal') }}</strong>
        <p v-if="renewalSummaryId" class="bc-renewal-summary-note">
          <ShieldCheck class="icon" aria-hidden="true" />
          <span>{{ t('checkoutRenewalSeeSummary') }}</span>
        </p>
        <p v-else>{{ renewalSchedule }}</p>
        <label ref="renewalConsent" class="bc-renewal-consent">
          <input ref="renewalCheckbox" v-model="renewalAccepted" type="checkbox" :aria-describedby="renewalSummaryId">
          <span>{{ t('checkoutRenewalConsent') }}</span>
        </label>
      </div>
      <p v-else>{{ t('oneTimePayment') }}</p>
    </div>
    <i18n-t keypath="checkoutLegalNotice" tag="p" class="bc-checkout-terms" scope="global" :i18n="composer">
      <template #terms>
        <a class="checkout-text-link" href="https://oneprocloud.com/eula" target="_blank" rel="noopener noreferrer">{{ t('checkoutTerms') }}</a>
      </template>
      <template #privacy>
        <a class="checkout-text-link" href="https://oneprocloud.com/privacy-policy" target="_blank" rel="noopener noreferrer">{{ t('checkoutPrivacy') }}</a>
      </template>
    </i18n-t>
  </div>
</template>
