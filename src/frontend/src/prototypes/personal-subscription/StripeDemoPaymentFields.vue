<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
withDefaults(defineProps<{ cardNumber?: string; billingFirst?: boolean }>(), { cardNumber: '4242 4242 4242 4242' })
</script>

<template>
  <div class="stripe-demo-fields" :class="{ 'stripe-demo-fields--inline': billingFirst }">
    <template v-if="billingFirst">
      <label>
        <span>{{ t('stripeDemoCardholder') }}</span>
        <input value="Alex Morgan" readonly>
      </label>
      <label>
        <span>{{ t('stripeDemoCountry') }}</span>
        <input :value="t('stripeDemoUnitedStates')" readonly>
      </label>
      <label>
        <span>{{ t('stripeDemoStreetAddress') }}</span>
        <input value="123 Market Street" readonly>
      </label>
      <h4>{{ t('stripeSecurePayment') }}</h4>
    </template>
    <label v-if="!billingFirst">
      <span>{{ t('stripeDemoEmail') }}</span>
      <input value="buyer@example.com" readonly>
    </label>
    <fieldset>
      <legend>{{ t('stripeDemoCardInformation') }}</legend>
      <div class="stripe-demo-card">
        <label class="stripe-demo-number">
          <input :aria-label="t('stripeDemoCardNumber')" :value="cardNumber" readonly>
          <span aria-hidden="true">VISA</span>
        </label>
        <div class="stripe-demo-card-row">
          <input :aria-label="t('stripeDemoExpiry')" value="12 / 30" readonly>
          <input :aria-label="t('stripeDemoCvc')" value="123" readonly>
        </div>
      </div>
    </fieldset>
    <label v-if="!billingFirst">
      <span>{{ t('stripeDemoCardholder') }}</span>
      <input value="Alex Morgan" readonly>
    </label>
    <fieldset v-if="!billingFirst">
      <legend>{{ t('stripeDemoRegion') }}</legend>
      <div class="stripe-demo-card stripe-demo-region">
        <input :aria-label="t('stripeDemoCountry')" :value="t('stripeDemoUnitedStates')" readonly>
        <input :aria-label="t('stripeDemoPostalCode')" value="94103" readonly>
      </div>
    </fieldset>
  </div>
</template>

<style scoped>
.stripe-demo-fields {
  --field-border: #d7dbe0;
  display: grid;
  gap: 16px;
  color: #263044;
  color-scheme: light;
  font-size: 14px;
}
.stripe-demo-fields label,
.stripe-demo-fields fieldset {
  display: grid;
  min-width: 0;
  gap: 6px;
  margin: 0;
  padding: 0;
  border: 0;
}
.stripe-demo-fields--inline h4 {
  margin: 8px 0 0;
  color: var(--ink);
  font-size: 14px;
}
.stripe-demo-fields legend {
  margin-block-end: 6px;
  padding: 0;
}
.stripe-demo-fields input {
  width: 100%;
  min-width: 0;
  min-height: 44px;
  padding: 9px 12px;
  border: 1px solid var(--field-border);
  border-radius: 7px;
  color: #263044;
  background: #fff;
  font: inherit;
}
.stripe-demo-fields input:focus-visible {
  outline: 2px solid #635bff;
  outline-offset: -2px;
}
.stripe-demo-fields .stripe-demo-card {
  border: 1px solid var(--field-border);
  border-radius: 7px;
}
.stripe-demo-fields .stripe-demo-card input {
  border: 0;
  border-radius: 0;
}
.stripe-demo-fields .stripe-demo-number {
  display: flex;
  align-items: center;
  gap: 0;
  padding-inline-end: 10px;
  background: #fff;
  border-radius: 7px 7px 0 0;
}
.stripe-demo-number span {
  padding: 1px 5px;
  border: 1px solid var(--field-border);
  border-radius: 4px;
  color: #183681;
  font-size: 11px;
  font-weight: 750;
}
.stripe-demo-card-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  border-block-start: 1px solid var(--field-border);
}
.stripe-demo-fields .stripe-demo-card-row input + input {
  border-inline-start: 1px solid var(--field-border);
}
.stripe-demo-fields .stripe-demo-region input + input {
  border-block-start: 1px solid var(--field-border);
}
</style>
