// @vitest-environment jsdom

import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { ElAlert, ElButton, ElEmpty, ElInput, ElOption, ElPagination, ElSelect, ElTag } from 'element-plus'
import { defineComponent } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, expect, it, vi } from 'vitest'
import HflDateTimeRangePicker from '../../components/HflDateTimeRangePicker.vue'
import HflPagination from '../../components/HflPagination.vue'
import { getIntegrationKeyAuditDetail, listIntegrationKeyAudit, type IntegrationKey } from '../../lib/agentIntegrationApi'
import { en } from '../../locales/en'
import IntegrationKeyAuditDrawer from './IntegrationKeyAuditDrawer.vue'

vi.mock('../../lib/agentIntegrationApi', () => ({ getIntegrationKeyAuditDetail: vi.fn(), listIntegrationKeyAudit: vi.fn() }))
enableAutoUnmount(afterEach)
afterEach(() => { vi.useRealTimers(); vi.resetAllMocks(); vi.unstubAllGlobals() })

const key: IntegrationKey = {
  id: 'key-a', name: 'Primary key', organization: 'test-org', status: 'active', scope: 'backup_tasks.read',
  created_at: '2026-12-01T12:00:00Z', expires_at: null,
}

const DrawerStub = defineComponent({
  props: ['modelValue', 'title', 'size'],
  emits: ['update:modelValue', 'closed'],
  template: `<section v-if="modelValue" role="dialog" :aria-label="title" :data-size="size">
    <button class="stub-close" @click="$emit('update:modelValue', false); $emit('closed')">Close</button>
    <slot />
  </section>`,
})

const event = {
  id: 1, request_id: 'fixture-request', action: 'agent_integration.key_created', result: 'success' as const,
  created_at: key.created_at,
}

function mountDrawer() {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  return mount(IntegrationKeyAuditDrawer, {
    props: { apiKey: key },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      components: { ElAlert, ElButton, ElEmpty, ElInput, ElOption, ElPagination, ElSelect, ElTag },
      stubs: { ElDrawer: DrawerStub, ElDialog: DrawerStub },
      directives: { loading: () => {} },
    },
  })
}

it('uses empty-state placeholders with accessible filter labels and keeps audit entries on two rows', async () => {
  vi.mocked(listIntegrationKeyAudit).mockResolvedValue({ count: 1, results: [event] })
  const wrapper = mountDrawer()
  await flushPromises()
  const form = wrapper.get('.key-audit-filters')
  expect(form.find('label').exists()).toBe(false)
  expect(form.find('.key-audit-filter-prefix').exists()).toBe(false)
  expect(form.get('input[maxlength="100"]').attributes('placeholder')).toBe(en.ops.audit.detailRequestId)
  const [action, result, time] = form.findAllComponents(ElSelect)
  expect(action.get('.el-select__wrapper').text()).toBe(en.ops.audit.colAction)
  expect(result.get('.el-select__wrapper').text()).toBe(en.ops.audit.colResult)
  expect(time.get('.el-select__wrapper').text()).toBe(en.ops.audit.dateAll)
  expect(form.findAll('input').map(input => input.attributes('aria-label'))).toEqual([
    en.ops.audit.detailRequestId, en.ops.audit.colAction, en.ops.audit.colResult, en.ops.monitorPage.timeRange,
  ])
  const row = wrapper.get('.key-audit-event-row')
  expect(row.get('.key-audit-event-name').text()).toBe(en.agentIntegration.auditActions.key_created)
  expect(row.get('.key-audit-event-result').text()).toBe(en.ops.audit.resultSuccess)
  expect(row.get('.key-audit-id').attributes('title')).toBe(event.request_id)
  expect(row.get('.key-audit-event-time').attributes('datetime')).toBe(event.created_at)
})

it('defaults to ten audit rows, supports paging, and returns to page one when the page size changes', async () => {
  const events = Array.from({ length: 24 }, (_, index) => ({ ...event, id: index + 1 }))
  const list = vi.mocked(listIntegrationKeyAudit)
  list.mockImplementation(async (_id, { page, page_size }) => ({
    count: events.length,
    results: events.slice((page - 1) * page_size, page * page_size),
  }))
  const wrapper = mountDrawer()
  await flushPromises()
  const pagination = wrapper.getComponent(HflPagination)
  expect(pagination.props('pageSize')).toBe(10)
  expect(pagination.props('layout')).toContain('sizes')
  expect(wrapper.findAll('.key-audit-event-row')).toHaveLength(10)
  expect(list.mock.lastCall?.[1]).toMatchObject({ page: 1, page_size: 10 })

  await pagination.get('.btn-next').trigger('click')
  await flushPromises()
  expect(pagination.props('currentPage')).toBe(2)
  expect(list.mock.lastCall?.[1]).toMatchObject({ page: 2, page_size: 10 })

  pagination.vm.$emit('update:pageSize', 20)
  await flushPromises()
  expect(pagination.props('currentPage')).toBe(1)
  expect(wrapper.findAll('.key-audit-event-row')).toHaveLength(20)
  expect(list.mock.lastCall?.[1]).toMatchObject({ page: 1, page_size: 20 })
})

it('searches only the selected key and resets filters when the key changes', async () => {
  const list = vi.mocked(listIntegrationKeyAudit)
  list.mockResolvedValue({ count: 1, results: [event] })
  const wrapper = mountDrawer()
  await flushPromises()
  expect(wrapper.get('[role="dialog"]').attributes('aria-label')).toBe(`${key.name} — Audit logs`)
  expect(wrapper.get('.key-audit-events').text()).toContain(en.agentIntegration.auditActions.key_created)
  expect(list.mock.calls[0]?.[0]).toBe(key.id)

  await wrapper.get('input[maxlength="100"]').setValue(' fixture-request ')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(list.mock.lastCall?.slice(0, 2)).toEqual([key.id, {
    page: 1, page_size: 10, request_id: 'fixture-request', action: '', result: '',
  }])

  await wrapper.setProps({ apiKey: { ...key, id: 'key-b', name: 'Other selected key' } })
  await flushPromises()
  expect(list.mock.lastCall?.slice(0, 2)).toEqual(['key-b', {
    page: 1, page_size: 10, request_id: '', action: '', result: '',
  }])
  expect(wrapper.get('[role="dialog"]').attributes('aria-label')).toBe('Other selected key — Audit logs')
})


it('opens detail only from the event name and closes only the second drawer, preserving filters', async () => {
  vi.mocked(listIntegrationKeyAudit).mockResolvedValue({ count: 1, results: [event] })
  vi.mocked(getIntegrationKeyAuditDetail).mockResolvedValue({
    ...event, http_status: 201, request_method: 'POST', request_path: '/api/v1/agent-integration/keys/', error_code: '',
  })
  const wrapper = mountDrawer()
  await flushPromises()
  await wrapper.get('input[maxlength="100"]').setValue('fixture-request')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  const row = wrapper.get('.key-audit-event-row')
  await row.trigger('click')
  await row.get('.key-audit-id').trigger('click')
  await row.get('.key-audit-event-result').trigger('click')
  await row.get('.key-audit-event-time').trigger('click')
  expect(getIntegrationKeyAuditDetail).not.toHaveBeenCalled()
  await wrapper.get('button.key-audit-event-name').trigger('click')
  await flushPromises()
  expect(getIntegrationKeyAuditDetail).toHaveBeenCalledWith(key.id, event.id, expect.any(AbortSignal))
  const drawers = wrapper.findAll('[role="dialog"]')
  expect(drawers.map(drawer => drawer.attributes('aria-label'))).toEqual([`${key.name} — Audit logs`, en.ops.audit.detailTitle])
  expect(drawers[1].text()).toContain('POST /api/v1/agent-integration/keys/')
  expect(drawers[1].text()).toContain('201')
  await drawers[1].get('.stub-close').trigger('click')
  expect(wrapper.findAll('[role="dialog"]')).toHaveLength(1)
  expect(wrapper.get<HTMLInputElement>('input[maxlength="100"]').element.value).toBe('fixture-request')
  expect(wrapper.emitted('close')).toBeUndefined()
})

it('aborts detail loading when the key changes and ignores the old response', async () => {
  vi.mocked(listIntegrationKeyAudit).mockResolvedValue({ count: 1, results: [event] })
  const detail = { ...event, http_status: 200, request_method: 'POST', request_path: '/stale-detail', error_code: '' }
  let finish!: (value: typeof detail) => void
  vi.mocked(getIntegrationKeyAuditDetail).mockReturnValue(new Promise(resolve => { finish = resolve }))
  const wrapper = mountDrawer()
  await flushPromises()
  await wrapper.get('button.key-audit-event-name').trigger('click')
  const signal = vi.mocked(getIntegrationKeyAuditDetail).mock.lastCall?.[2]
  await wrapper.setProps({ apiKey: { ...key, id: 'key-b' } })
  expect(signal?.aborted).toBe(true)
  finish(detail)
  await flushPromises()
  expect(wrapper.findAll('[role="dialog"]')).toHaveLength(1)
  expect(wrapper.text()).not.toContain('/stale-detail')
})


it('automatically applies text and dropdown filters and reloads with the same filters on refresh', async () => {
  const list = vi.mocked(listIntegrationKeyAudit)
  list.mockResolvedValue({ count: 1, results: [event] })
  const wrapper = mountDrawer()
  await flushPromises()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await wrapper.get('input[maxlength="100"]').setValue('  fixture-request  ')
  expect(list).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(350)
  expect(list.mock.lastCall?.[1]).toMatchObject({ request_id: 'fixture-request', page: 1 })

  const [action, result] = wrapper.findAllComponents(ElSelect)
  action.vm.$emit('update:modelValue', 'agent_integration.key_created')
  action.vm.$emit('change', 'agent_integration.key_created')
  result.vm.$emit('update:modelValue', 'success')
  result.vm.$emit('change', 'success')
  const current = { page: 1, page_size: 10, request_id: 'fixture-request', action: 'agent_integration.key_created', result: 'success' }
  expect(list.mock.lastCall?.[1]).toEqual(current)
  await wrapper.vm.$nextTick()
  expect(action.get('.el-select__wrapper').text()).toBe(en.agentIntegration.auditActions.key_created)
  expect(result.get('.el-select__wrapper').text()).toBe(en.ops.audit.resultSuccess)
  expect(wrapper.get('.key-audit-filters').findAll('button')).toHaveLength(1)
  await wrapper.get('form').trigger('submit')
  expect(list.mock.lastCall?.[1]).toEqual(current)
})

it('offers presets in one dropdown and only opens the date picker for Custom', async () => {
  const list = vi.mocked(listIntegrationKeyAudit)
  list.mockResolvedValue({ count: 1, results: [event] })
  const wrapper = mountDrawer()
  await flushPromises()
  const time = wrapper.findAllComponents(ElSelect)[2]
  expect(time.props('modelValue')).toBe('all')
  expect(time.findAllComponents(ElOption).map(option => option.props('value'))).toEqual(['all', '1h', '24h', '7d', '30d', 'custom'])
  expect(wrapper.findComponent(HflDateTimeRangePicker).exists()).toBe(false)
  time.vm.$emit('change', '24h')
  expect(list.mock.lastCall?.[1]).toMatchObject({ page: 1, time_range: '24h' })
  const before = list.mock.calls.length
  time.vm.$emit('change', 'custom')
  await wrapper.vm.$nextTick()
  expect(list.mock.calls).toHaveLength(before)
  await wrapper.get(`[aria-label="${en.ops.audit.dateCustom}"] .stub-close`).trigger('click')
  expect(time.props('modelValue')).toBe('24h')
  time.vm.$emit('change', 'custom')
  await wrapper.vm.$nextTick()
  wrapper.getComponent(HflDateTimeRangePicker).vm.$emit('apply', '2026-12-03T09:00:00', '2026-12-03T10:00:00')
  await wrapper.vm.$nextTick()
  const iso = (value: string) => new Date(value).toISOString()
  expect(list.mock.lastCall?.[1]).toEqual({
    page: 1, page_size: 10, request_id: '', action: '', result: '',
    start_date: iso('2026-12-03T09:00:00'), end_date: iso('2026-12-03T10:00:00.999'),
  })
  expect(wrapper.findComponent(HflDateTimeRangePicker).exists()).toBe(false)
  time.vm.$emit('change', 'all')
  expect(list.mock.lastCall?.[1]).toEqual({ page: 1, page_size: 10, request_id: '', action: '', result: '' })
})
