<script setup lang="ts">
import { computed, provide, ref } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import ModulePage from '../../components/ModulePage.vue'
import { useNodeSideNav } from '../../composables/useNodeSideNav'

const configurationMenus = useNodeSideNav()
const route = useRoute()
const billingList = computed(() => Boolean(route.meta.personalBilling) && route.params.section === 'billing')
const subscriptionList = computed(() => Boolean(route.meta.personalBilling)
  && (route.params.section === 'billing' || route.params.section === 'history'))
const bodyFill = computed(() => route.path === '/account/notifications' || subscriptionList.value)
const billingTitleActions = ref<HTMLElement | null>(null)
provide('account-billing-title-actions', billingTitleActions)
</script>

<template>
  <ModulePage
    :menus="configurationMenus"
    :body-fill="bodyFill"
    :hide-page-title="Boolean(route.meta.hidePageTitle) && !subscriptionList"
  >
    <template v-if="billingList" #title-actions>
      <div ref="billingTitleActions" />
    </template>
    <RouterView v-slot="{ Component }">
      <Transition
        name="account-route"
        mode="out-in"
      >
        <component :is="Component" />
      </Transition>
    </RouterView>
  </ModulePage>
</template>

<style scoped>
.account-route-enter-active,
.account-route-leave-active {
  transition: opacity 0.2s ease;
}

.account-route-enter-from,
.account-route-leave-to {
  opacity: 0;
}
</style>
