// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { h, onMounted } from 'vue'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { desktopGrantsEndpoint } from '../../lib/desktopOAuth'
import { en } from '../../locales/en'
import DesktopAuthorizations from './DesktopAuthorizations.vue'

const mock = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../../lib/api', () => ({ api: mock.api }))

async function render(data: unknown) {
  mock.api.mockResolvedValueOnce({ code: 0, message: 'success', data })
  const wrapper = mount(DesktopAuthorizations, { global: {
    plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
    stubs: {
      ModulePage: { template: '<div><slot /></div>' },
      'el-alert': { props: ['title'], template: '<div role="alert">{{ title }}</div>' },
      'el-skeleton': { template: '<div class="skeleton" />' },
      'el-empty': { props: ['description'], template: '<div>{{ description }}</div>' },
      'el-button': { props: ['disabled', 'loading'], emits: ['click'], template: '<button :disabled="disabled || loading" @click="$emit(\'click\')"><slot /></button>' },
      'el-tooltip': { template: '<div><slot /></div>' },
      'el-table-column': true,
      'el-table': {
        props: ['data', 'emptyText'],
        emits: ['selection-change'],
        setup(props: { data: { id: string; organization: string }[]; emptyText: string }, { emit, expose }: {
          emit: (event: 'selection-change', rows: typeof props.data) => void
          expose: (value: { clearSelection: () => void }) => void
        }) {
          onMounted(() => emit('selection-change', props.data))
          expose({ clearSelection: () => emit('selection-change', []) })
          return () => props.data.length
            ? h('div', [
                ...props.data.map(row => h('article', { key: row.id }, row.organization)),
                h('button', {
                  class: 'mock-select-all',
                  onClick: () => emit('selection-change', props.data),
                }, 'Select all'),
              ])
            : h('div', props.emptyText)
        },
      },
      DangerConfirmDialog: {
        props: ['modelValue'],
        emits: ['confirm'],
        template: '<div v-if="modelValue" role="dialog"><button class="confirm-revocation" @click="$emit(\'confirm\')">Confirm</button></div>',
      },
      HflPagination: true,
    },
    directives: { loading: {} },
  } })
  await flushPromises()
  return wrapper
}

beforeEach(() => { mock.api.mockReset() })

describe('desktop authorization management', () => {
  it('unwraps the list and removes a grant only after confirming revocation', async () => {
    const id = '99eb4e08-3185-45c2-94b3-11cd3a28aba4'
    const wrapper = await render({ grants: [{ id, application: 'HyperFileLens for ChatGPT', organization: 'Company', created_at: '2026-01-01T12:00:00Z', expires_at: '2026-12-31T12:00:00Z' }], count: 1 })
    expect(wrapper.get('article').text()).toContain('Company')
    await wrapper.get('.mock-select-all').trigger('click')
    await wrapper.get('.desktop-authorizations__toolbar-actions button').trigger('click')
    expect(mock.api).toHaveBeenCalledTimes(1)
    mock.api.mockResolvedValueOnce({ code: 0, message: 'success', data: { revoked: 1 } })
    mock.api.mockResolvedValueOnce({ code: 0, message: 'success', data: { grants: [], count: 0 } })
    await wrapper.get('.confirm-revocation').trigger('click')
    await flushPromises()
    expect(mock.api).toHaveBeenNthCalledWith(2, `${desktopGrantsEndpoint}revoke/`, {
      method: 'POST', body: JSON.stringify({ grant_ids: [id] }),
    })
    expect(wrapper.text()).toContain('No active desktop authorizations.')
  })

  it('renders the error state for malformed data without throwing during render', async () => {
    const wrapper = await render({})
    expect(wrapper.get('[role=alert]').text()).toContain('Unable to read or change authorization')
  })
})
