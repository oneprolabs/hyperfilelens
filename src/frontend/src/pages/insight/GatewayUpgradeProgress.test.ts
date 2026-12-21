// @vitest-environment jsdom

import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { en } from '../../locales/en'
import type { NodeLifecycleInfo } from '../../types/nodeLifecycle'
import GatewayUpgradeProgress from './GatewayUpgradeProgress.vue'

const now = new Date('2026-12-16T10:30:00Z')

function mountProgress(sample?: NodeLifecycleInfo['sidecar_progress']) {
  return mount(GatewayUpgradeProgress, {
    props: {
      lifecycle: {
        kind: 'upgrade', state: 'upgrading', phase: 'sidecar_upgrade',
        started_at: '2026-12-16T10:24:00Z', sidecar_progress: sample,
      },
    },
    global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
  })
}

describe('Gateway upgrade progress', () => {
  beforeEach(() => vi.useFakeTimers({ now }))
  afterEach(() => vi.useRealTimers())

  it('uses measured rate for a download-only ETA and hides it once stale', async () => {
    const wrapper = mountProgress({
      phase: 'download', artifact: 'image', bytes_done: 1024, bytes_total: 4096,
      bytes_per_second: 128, reported_at: '2026-12-16T10:29:55Z',
    })
    expect(wrapper.text()).toContain('Downloading AI engine image')
    expect(wrapper.text()).toContain('Elapsed 6m')
    expect(wrapper.text()).toContain('Download: about 24s left')
    expect(wrapper.text()).toContain('Last update:')
    await vi.advanceTimersByTimeAsync(80_000)
    expect(wrapper.text()).not.toContain('about 24s left')
    wrapper.unmount()
  })

  it('does not treat image import heartbeat counters as bytes or as an ETA', () => {
    const wrapper = mountProgress({ phase: 'load_image', bytes_done: 7, percent: 100 })
    expect(wrapper.text()).toContain('Importing AI engine image')
    expect(wrapper.text()).not.toMatch(/100%|7 B|left/)
    wrapper.unmount()
  })

  it('continues to show reuse after configuration begins, without an ETA', async () => {
    const wrapper = mountProgress({ phase: 'reuse_image' })
    expect(wrapper.text()).toContain('Reusing local AI engine image')
    await wrapper.setProps({ lifecycle: {
      ...wrapper.props('lifecycle'),
      sidecar_image_reused: true,
      sidecar_progress: { phase: 'install_script' },
    } })
    expect(wrapper.text()).toContain('Applying AI engine configuration')
    expect(wrapper.text()).toContain('Local AI engine image reused')
    expect(wrapper.text()).not.toContain('left')
    wrapper.unmount()
  })
})
