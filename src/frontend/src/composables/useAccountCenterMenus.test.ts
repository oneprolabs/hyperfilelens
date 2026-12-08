// @vitest-environment jsdom

import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { describe, expect, it } from 'vitest'

import { useAccountCenterMenus } from './useAccountCenterMenus'

function mountMenus(showResourceUsage?: () => boolean) {
  const i18n = createI18n({
    legacy: false,
    locale: 'en',
    messages: {
      en: {
        accountUsage: { title: 'Resource Usage' },
        account: {
          groupAccountCenter: 'Account',
          sidebarProfile: 'Personal Settings',
          pageProfileTitle: 'Personal Settings',
          sidebarNotifications: 'Notifications',
          pageNotificationsTitle: 'Notifications',
        },
      },
    },
  })

  let menus: ReturnType<typeof useAccountCenterMenus> | undefined
  mount(
    defineComponent({
      setup() {
        menus = useAccountCenterMenus(showResourceUsage)
        return () => null
      },
    }),
    { global: { plugins: [i18n] } },
  )
  return menus!
}

describe('useAccountCenterMenus', () => {
  it('can omit resource usage when the subscription menu owns it', () => {
    const menus = mountMenus(() => false)
    expect(menus.value[0].children?.map(item => item.to)).toEqual([
      '/account/profile', '/account/notifications',
    ])
  })

  it('keeps personal settings and notifications together in Account', () => {
    const menus = mountMenus()

    expect(menus.value[0].label).toBe('Account')
    expect(menus.value[0].children?.map((item) => ({
      label: item.label,
      pageTitle: item.pageTitle,
      to: item.to,
    }))).toEqual([
      {
        label: 'Personal Settings',
        pageTitle: 'Personal Settings',
        to: '/account/profile',
      },
      ...(__HFL_EXTENSIONS_FRONTEND__ ? [{
        label: 'Resource Usage',
        pageTitle: 'Resource Usage',
        to: '/account/usage',
      }] : []),
      {
        label: 'Notifications',
        pageTitle: 'Notifications',
        to: '/account/notifications',
      },
    ])
  })
})
