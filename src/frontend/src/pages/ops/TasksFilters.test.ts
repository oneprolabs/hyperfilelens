// @vitest-environment jsdom
import { flushPromises, shallowMount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ list: vi.fn(), replace: vi.fn(), error: vi.fn(), query: {} as Record<string, string> }))
vi.mock('vue-router', async (original) => ({ ...await original<typeof import('vue-router')>(),
  useRoute: () => ({ query: mocks.query }), useRouter: () => ({ replace: mocks.replace }), onBeforeRouteLeave: vi.fn(),
}))
vi.mock('vue-i18n', async (original) => ({ ...await original<typeof import('vue-i18n')>(), useI18n: () => ({ t: (key: string) => key, te: () => false }) }))
vi.mock('../../composables/useOpsMenus', () => ({ useOpsMenus: () => [] }))
vi.mock('../../lib/taskApi', async (original) => ({ ...await original<typeof import('../../lib/taskApi')>(), listTasks: mocks.list }))
vi.mock('element-plus', async (original) => ({ ...await original<typeof import('element-plus')>(), ElMessage: { error: mocks.error, success: vi.fn() } }))
import Tasks from './Tasks.vue'

const SearchInput = defineComponent({
  name: 'ElInput',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue', 'clear'],
  setup(props, { emit }) {
    return () => h('input', {
      value: props.modelValue,
      onInput: (event: Event) => {
        emit('update:modelValue', (event.target as HTMLInputElement).value)
      },
    })
  },
})

const wrappers: VueWrapper[] = []
function result(total = 36) {
  return { count: total, results: [], stats: { total, running: 4, success: 5, failed: 6, timeout: 7, cancelled: 8,
    waiting: 2, blocked: 3, by_status: { pending: 1, waiting: 2, blocked: 3 } } }
}
function mount() {
  const wrapper = shallowMount(Tasks, { global: { directives: { loading: vi.fn(), 'table-column-resize': vi.fn(), 'table-overflow-title': vi.fn() }, stubs: {
    ...Object.fromEntries(['ElOption', 'ElButton', 'ElTag', 'ElEmpty', 'ElAlert', 'ElTooltip', 'ElTabs', 'ElTabPane', 'ElDrawer', 'ElSkeleton', 'HflPagination'].map(name => [name, true])),
    ElTable: { template: '<div />' },
    ElTableColumn: { template: '<div />' },
    ModulePage: { template: '<main><slot /></main>' },
    HflTablePanel: { template: '<div><slot name="toolbar-utility" /><slot name="table" :tableMaxHeight="400" /></div>' },
    OpsStatCard: { props: ['value'], template: '<span class="card">{{ value }}</span>' },
    ElInput: SearchInput,
    ElSelect: { name: 'ElSelect', props: ['modelValue'], emits: ['update:modelValue'], template: '<select />' },
  } } })
  wrappers.push(wrapper)
  return wrapper
}
beforeEach(() => { vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} }); vi.clearAllMocks(); mocks.query = {}; mocks.list.mockResolvedValue(result()) })
afterEach(() => { wrappers.splice(0).forEach(w => w.unmount()); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('Tenant Tasks simplified filters and synchronized cards', () => {
  it('loads cards and list once, using an activity window and all queued states', async () => {
    const wrapper = mount()
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledOnce()
    expect(mocks.list.mock.calls[0][0]).toMatchObject({ include_stats: 'true', ordering: '-started_at' })
    expect(mocks.list.mock.calls[0][0].active_after).toBeTruthy()
    expect(mocks.list.mock.calls[0][0].created_after).toBeUndefined()
    expect(wrapper.findAll('.card').map(card => Number(card.text()))).toEqual([4, 6, 5, 13, 8])
    expect(wrapper.findAll('select')).toHaveLength(3)
    expect(wrapper.findComponent({ name: 'HflDateTimeRangePicker' }).exists()).toBe(true)
    expect(wrapper.find('.hfl-filter-button').exists()).toBe(false)
    expect(wrapper.find('.hfl-task-filter-drawer').exists()).toBe(false)
  })

  it('debounces typing in the unified search without a search-field selector', async () => {
    vi.useFakeTimers()
    const wrapper = mount()
    await flushPromises()
    const input = wrapper.get('input.tasks-tools__search')
    await input.setValue('maintenance')
    await vi.advanceTimersByTimeAsync(899)
    expect(mocks.list).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(1)
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(2)
    const params = mocks.list.mock.calls[1][0]
    expect(params.search).toBe('maintenance')
    expect(params.search_field).toBeUndefined()
  })

  it.each(['Quick maintenance', '00000000-0000-4000-8000-000000000001'])(
    'applies unified search immediately on Enter for %s and cancels its debounce',
    async (search) => {
      vi.useFakeTimers()
      const wrapper = mount()
      await flushPromises()
      const input = wrapper.get('input.tasks-tools__search')
      await input.setValue(` ${search} `)
      expect(mocks.list).toHaveBeenCalledOnce()
      await input.trigger('keyup', { key: 'Enter' })
      await flushPromises()
      expect(mocks.list).toHaveBeenCalledTimes(2)
      expect(mocks.list.mock.calls[1][0].search).toBe(search)
      expect(mocks.list.mock.calls[1][0].search_field).toBeUndefined()
      await vi.advanceTimersByTimeAsync(1000)
      expect(mocks.list).toHaveBeenCalledTimes(2)
    },
  )

  it('clears unified search immediately and cancels any pending typed search', async () => {
    vi.useFakeTimers()
    mocks.query = { search: 'maintenance' }
    const wrapper = mount()
    await flushPromises()
    expect(mocks.list.mock.calls[0][0].search).toBe('maintenance')
    await wrapper.get('input.tasks-tools__search').setValue('pending search')
    const input = wrapper.findComponent(SearchInput)
    // Element Plus updates the model and emits clear in the same event turn.
    input.vm.$emit('update:modelValue', '')
    input.vm.$emit('clear')
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(mocks.list.mock.calls[1][0].search).toBe('')
    expect(mocks.replace).toHaveBeenLastCalledWith({ query: {} })
    await vi.advanceTimersByTimeAsync(1000)
    expect(mocks.list).toHaveBeenCalledTimes(2)
  })

  it('applies inline custom dates and restores them from the URL without losing other filters', async () => {
    mocks.query = { status: 'failed', task_type: 'backup' }
    const wrapper = mount()
    await flushPromises()
    wrapper.findComponent({ name: 'HflDateTimeRangePicker' }).vm.$emit(
      'apply', '2026-12-01T08:00:00+08:00', '2026-12-02T08:00:00+08:00',
    )
    await flushPromises()
    const expected = {
      status: 'failed', task_type: 'backup',
      active_after: '2026-12-01T00:00:00.000Z',
      active_before: '2026-12-02T00:00:00.999Z',
    }
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(mocks.list.mock.calls[1][0]).toMatchObject(expected)
    const query = {
      status: 'failed', task_type: 'backup', time_mode: 'custom',
      since: expected.active_after, until: expected.active_before,
    }
    expect(mocks.replace).toHaveBeenLastCalledWith({ query })
    wrapper.unmount()
    mocks.query = query
    mocks.list.mockClear()
    const reopened = mount()
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledOnce()
    expect(mocks.list.mock.calls[0][0]).toMatchObject(expected)
    expect(reopened.findComponent({ name: 'HflDateTimeRangePicker' }).props('selectedPreset')).toBe('custom')
  })

  it('returns an Overview time context to activity filtering when selecting a preset or clearing dates', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-04T01:00:00Z'))
    mocks.query = {
      status: 'failed', time_field: 'finished', terminal_only: 'true',
      time_mode: 'range', finished_after: '2026-12-02T16:00:00Z',
      finished_before: '2026-12-03T16:00:00Z',
    }
    const wrapper = mount()
    await flushPromises()
    const picker = wrapper.findComponent({ name: 'HflDateTimeRangePicker' })
    picker.vm.$emit('preset', '24h', 24)
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(mocks.list.mock.calls[1][0]).toMatchObject({
      status: 'failed', active_after: '2026-12-03T01:00:00.000Z',
      active_before: '2026-12-04T01:00:00.000Z',
    })
    expect(mocks.list.mock.calls[1][0].finished_after).toBeUndefined()
    expect(mocks.list.mock.calls[1][0].finished_before).toBeUndefined()
    expect(mocks.list.mock.calls[1][0].terminal_only).toBeUndefined()
    expect(mocks.replace).toHaveBeenLastCalledWith({ query: { status: 'failed', time_mode: '24h' } })
    picker.vm.$emit('clear')
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(3)
    const params = mocks.list.mock.calls[2][0]
    expect(params.status).toBe('failed')
    for (const field of ['active_after', 'active_before', 'finished_after', 'finished_before', 'terminal_only']) {
      expect(params[field]).toBeUndefined()
    }
    expect(picker.props('selectedPreset')).toBe('')
    expect(picker.props('start')).toBe('')
    expect(picker.props('end')).toBe('')
    expect(mocks.replace).toHaveBeenLastCalledWith({ query: { status: 'failed', time_mode: 'all' } })
  })

  it('ignores an older response even when the transport does not honor cancellation', async () => {
    let finishOld!: (value: ReturnType<typeof result>) => void
    mocks.list.mockReturnValueOnce(new Promise(resolve => { finishOld = resolve }))
    const wrapper = mount()
    await flushPromises()
    wrapper.findAllComponents({ name: 'ElSelect' })[0].vm.$emit('update:modelValue', 'backup')
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(2)
    finishOld({ ...result(), stats: { ...result().stats, running: 999 } })
    await flushPromises()
    expect(wrapper.findAll('.card')[0].text()).toBe('4')
  })

  it('preserves exact Overview outcome filters without a time-field selector', async () => {
    mocks.query = { time_field: 'finished', time_mode: 'range', terminal_only: 'true',
      finished_after: '2026-12-02T16:00:00Z', finished_before: '2026-12-03T16:00:00Z' }
    mount()
    await flushPromises()
    expect(mocks.list.mock.calls[0][0]).toMatchObject({
      finished_after: '2026-12-02T16:00:00.000Z', terminal_only: 'true',
    })
    expect(mocks.list.mock.calls[0][0].active_after).toBeUndefined()
  })

  it('does not retain old cards when the latest list request fails', async () => {
    const wrapper = mount()
    await flushPromises()
    mocks.list.mockRejectedValueOnce(new Error('unavailable'))
    wrapper.findAllComponents({ name: 'ElSelect' })[0].vm.$emit('update:modelValue', 'restore')
    await flushPromises()
    expect(wrapper.findAll('.card').map(card => Number(card.text()))).toEqual([0, 0, 0, 0, 0])
    expect(mocks.error).toHaveBeenCalled()
  })
})
