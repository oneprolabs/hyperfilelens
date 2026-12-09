// @vitest-environment jsdom

import { enableAutoUnmount, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { en } from '../locales/en'
import OrgSwitcher from './OrgSwitcher.vue'

vi.mock('../composables/useAuth', () => ({
  currentUser: ref({ access_profile: { organization_mode: 'personal' } }),
}))
vi.mock('../composables/useOrganizationSwitcher', () => ({
  useOrganizationSwitcher: () => ({
    organizations: ref([
      { id: 1, key: 'active', name: 'Stored active name', organization_mode: 'personal' },
      { id: 2, key: 'team', name: 'Example team' },
      { id: 3, key: 'other', name: 'Stored option name', organization_mode: 'personal' },
    ]),
    loading: ref(false),
    switching: ref(false),
    currentKey: ref('active'),
    currentName: ref('Stored active name'),
    showSwitcher: ref(true),
    switchOrganization: vi.fn(),
  }),
}))

enableAutoUnmount(afterEach)

it('takes personal organization labels from app navigation i18n', async () => {
  const localizedLabel = 'Localized personal organization'
  const i18n = createI18n({
    legacy: false,
    locale: 'en',
    messages: { en: { nav: en.nav }, es: { nav: { ...en.nav, personalOrganization: localizedLabel } } },
  })
  const wrapper = mount(OrgSwitcher, {
    global: {
      plugins: [i18n],
      stubs: {
        ElDropdown: { template: '<div><slot /><slot name="dropdown" /></div>' },
        ElDropdownMenu: { template: '<div><slot /></div>' },
        ElDropdownItem: { template: '<div><slot /></div>' },
      },
    },
  })

  expect(wrapper.get('.org-switcher__name').text()).toBe('Personal')
  expect(wrapper.findAll('.org-switcher__option-label').map(label => label.text())).toEqual([
    'Personal', 'Example team', 'Personal',
  ])

  i18n.global.locale.value = 'es'
  await nextTick()
  expect(wrapper.get('.org-switcher__name').text()).toBe(localizedLabel)
  expect(wrapper.findAll('.org-switcher__option-label').map(label => label.text())).toEqual([
    localizedLabel, 'Example team', localizedLabel,
  ])
})
