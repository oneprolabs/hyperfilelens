// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, nextTick, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { currentUser } from './useAuth'
import { useSnapshotDownloadAccess } from './useSnapshotDownloadAccess'

const mocks = vi.hoisted(() => ({ api: vi.fn() }))
vi.mock('../lib/api', () => ({ api: mocks.api }))
vi.mock('./useAuth', async () => {
  const { ref } = await import('vue')
  return {
    currentUser: ref(),
    getEffectiveOrgKey: () => localStorage.getItem('hfl_org_key') || 'org-a',
  }
})

const wrappers: ReturnType<typeof mount>[] = []

function response(id = 85, download = true, org = 'org-a') {
  return {
    organization_key: org,
    resources: [{
      resource_type: 'backup_config', resource_id: id,
      browse_data: true, download_data: download,
    }],
    create: {},
  }
}

function deferred() {
  let resolve!: (value: ReturnType<typeof response>) => void
  const promise = new Promise<ReturnType<typeof response>>((done) => { resolve = done })
  return { promise, resolve }
}

function render(id = 85) {
  const snapshot = ref({ backup_config_id: id })
  let access!: ReturnType<typeof useSnapshotDownloadAccess>
  const wrapper = mount(defineComponent({
    setup() {
      access = useSnapshotDownloadAccess(snapshot)
      return access
    },
    template: '<button v-if="canDownload">Download</button>',
  }))
  wrappers.push(wrapper)
  return { wrapper, snapshot, access }
}

beforeEach(() => {
  mocks.api.mockReset()
  localStorage.clear()
  currentUser.value = {
    id: 1, username: 'member', email: 'member@example.test',
    access_profile: {
      org_key: 'org-a', role: 'operator', permissions: [], group_permissions: [],
      visible_features: ['backup'], available_platforms: [], landing_path: '/',
    },
  }
  mocks.api.mockResolvedValue(response())
})

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount())
  vi.restoreAllMocks()
})

describe.skipIf(!__HFL_EXTENSIONS_FRONTEND__)('snapshot download resource grants', () => {
  it('waits for the configuration capability, not the role name or repository access', async () => {
    const request = deferred()
    mocks.api.mockReturnValueOnce(request.promise)
    const { wrapper } = render()
    expect(wrapper.find('button').exists()).toBe(false)
    await flushPromises()
    expect(JSON.parse(mocks.api.mock.calls[0]![1].body)).toEqual({
      resources: [{ resource_type: 'backup_config', resource_id: 85 }],
    })
    request.resolve(response())
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(true)
  })

  it('does not treat Browse as Download', async () => {
    mocks.api.mockResolvedValue(response(85, false))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('accepts resource-authorized downloads even without an organization-wide grant', async () => {
    const { access } = render()
    await flushPromises()
    expect(currentUser.value?.access_profile?.permissions).toEqual([])
    expect(access.canDownload.value).toBe(true)
  })

  it.each([0, -1, 1.5, NaN])('fails closed for invalid configuration id %s', async (id) => {
    const { access } = render(id)
    await flushPromises()
    expect(access.canDownload.value).toBe(false)
  })

  it('fails closed when the capability request fails', async () => {
    mocks.api.mockRejectedValue(new Error('Request failed'))
    const { access } = render()
    await flushPromises()
    expect(access.canDownload.value).toBe(false)
  })

  it('does not carry a previous configuration grant over to a new snapshot target', async () => {
    const { snapshot, access } = render()
    await flushPromises()
    expect(access.canDownload.value).toBe(true)
    const request = deferred()
    mocks.api.mockReturnValueOnce(request.promise)
    snapshot.value = { backup_config_id: 86 }
    expect(access.canDownload.value).toBe(false)
    await flushPromises()
    request.resolve(response(86, false))
    await flushPromises()
    expect(access.canDownload.value).toBe(false)
  })

  it('ignores a stale response after switching configuration', async () => {
    const first = deferred()
    const second = deferred()
    mocks.api.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const { snapshot, access } = render()
    await flushPromises()
    snapshot.value = { backup_config_id: 86 }
    await flushPromises()
    first.resolve(response())
    await flushPromises()
    expect(access.canDownload.value).toBe(false)
    second.resolve(response(86, true))
    await flushPromises()
    expect(access.canDownload.value).toBe(true)
  })

  it('invalidates hints when switching organizations with the same configuration id', async () => {
    const { access } = render()
    await flushPromises()
    expect(access.canDownload.value).toBe(true)
    localStorage.setItem('hfl_org_key', 'org-b')
    expect(access.canDownload.value).toBe(false)
    mocks.api.mockResolvedValue(response(85, false, 'org-b'))
    await access.refresh()
    expect(access.canDownload.value).toBe(false)
  })

  it('removes a confirmed grant immediately on an authoritative recheck', async () => {
    const { access, wrapper } = render()
    await flushPromises()
    const request = deferred()
    mocks.api.mockReturnValueOnce(request.promise)
    const check = access.refresh({ invalidate: true })
    await nextTick()
    expect(wrapper.find('button').exists()).toBe(false)
    request.resolve(response(85, false))
    await check
    expect(access.canDownload.value).toBe(false)
  })
})

it.skipIf(__HFL_EXTENSIONS_FRONTEND__)('keeps Community downloads independent of the EE capability API', async () => {
  const { access } = render()
  await flushPromises()
  expect(access.canDownload.value).toBe(true)
  await access.refresh()
  expect(mocks.api).not.toHaveBeenCalled()
})
