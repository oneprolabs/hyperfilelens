// @vitest-environment jsdom

import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { describe, expect, it } from 'vitest'
import NodeUpgradeProgress from './NodeUpgradeProgress.vue'
import type { NodeLifecycleInfo } from '../../types/nodeLifecycle'

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  messages: {
    en: {
      nodeUpgradeProgress: {
        title: 'Agent Upgrade',
        completed: 'Completed',
        inProgress: 'In Progress',
        pending: 'Pending',
        failed: 'Failed',
        noActiveUpgrade: 'No active upgrade',
        preparingDownload: 'Preparing Agent package download',
        downloadingPackage: 'Downloading Agent package',
        waitingForData: 'Waiting for download data',
        retryingDownload: 'The download was interrupted. Retrying…',
        downloadCompleted: 'Agent package downloaded',
        packageDownloadInterrupted: 'The upgrade package could not be downloaded completely. Check the host\'s network connection, then try the upgrade again. The existing Agent remains installed.',
        progressTimeout: 'Timed out waiting for upgrade progress. Please retry the upgrade.',
        downloadedAmount: '{amount} downloaded',
        elapsed: 'Elapsed {duration}',
        attempt: 'Attempt {attempt} of {max}',
        secondsShort: '{n}s',
        minutesShort: '{n}m',
        hoursMinutesShort: '{h}h {m}m',
      },
    },
  },
})

function lifecycle(
  download: NodeLifecycleInfo['download'],
  sourceVersion?: string,
): NodeLifecycleInfo {
  return {
    kind: 'upgrade',
    state: 'upgrading',
    source_version: sourceVersion,
    current_version: '0.2.11',
    target_version: '0.2.12',
    timeline: [
      {
        phase: 'upgrading',
        label: 'Upgrading',
        at: null,
        status: 'active',
      },
    ],
    download,
  }
}

function mountProgress(download: NodeLifecycleInfo['download'], sourceVersion?: string) {
  return mount(NodeUpgradeProgress, {
    props: { lifecycle: lifecycle(download, sourceVersion) },
    global: { plugins: [i18n] },
  })
}

describe('NodeUpgradeProgress download details', () => {
  it('uses the immutable source version for the upgrade path', () => {
    const wrapper = mountProgress(null, '0.2.10')

    const versions = wrapper.findAll('.node-upgrade-progress__version')
    expect(versions[0].text()).toBe('0.2.10')
    expect(versions[1].text()).toBe('0.2.12')
  })

  it('shows compact transfer metrics in the existing upgrade step', () => {
    const wrapper = mountProgress({
      state: 'downloading',
      downloaded_bytes: 8 * 1024 * 1024,
      total_bytes: 21.6 * 1024 * 1024,
      bytes_per_second: 5 * 1024 * 1024,
      elapsed_seconds: 11,
      attempt: 1,
      max_attempts: 3,
    })

    expect(wrapper.text()).toContain('Downloading Agent package')
    expect(wrapper.text()).toContain('8.00 MB / 21.6 MB')
    expect(wrapper.text()).toContain('5.00 MB/s')
    expect(wrapper.text()).toContain('Elapsed 11s')
    expect(wrapper.text()).toContain('Attempt 1 of 3')
  })

  it('shows the upcoming attempt while waiting to retry', () => {
    const wrapper = mountProgress({
      state: 'retry_wait',
      attempt: 1,
      next_attempt: 2,
      max_attempts: 3,
    })

    expect(wrapper.text()).toContain('The download was interrupted. Retrying…')
    expect(wrapper.text()).toContain('Attempt 2 of 3')
  })

  it('shows actionable guidance instead of the raw download error', () => {
    const wrapper = mount(NodeUpgradeProgress, {
      props: {
        lifecycle: {
          ...lifecycle(null),
          state: 'failed',
          failure_code: 'AGENT_PACKAGE_DOWNLOAD_INTERRUPTED',
          error: 'download stream failed: unexpected EOF',
          timeline: [{
            phase: 'failed',
            label: 'Failed',
            at: null,
            status: 'failed',
            error: 'download stream failed: unexpected EOF',
          }],
        },
      },
      global: { plugins: [i18n] },
    })

    expect(wrapper.text()).toContain('The upgrade package could not be downloaded completely.')
    expect(wrapper.text()).toContain('The existing Agent remains installed.')
    expect(wrapper.text()).not.toContain('unexpected EOF')
  })

  it('shows retry guidance for a progress timeout without claiming a download failure', () => {
    const wrapper = mount(NodeUpgradeProgress, {
      props: {
        lifecycle: {
          ...lifecycle(null),
          state: 'failed',
          failure_code: 'AGENT_UPGRADE_PROGRESS_TIMEOUT',
          error: 'watchdog timeout (no progress)',
          timeline: [{
            phase: 'failed',
            label: 'Failed',
            at: null,
            status: 'failed',
            error: 'watchdog timeout (no progress)',
          }],
        },
      },
      global: { plugins: [i18n] },
    })

    const message = 'Timed out waiting for upgrade progress. Please retry the upgrade.'
    expect(wrapper.find('.node-upgrade-progress__step-error').text()).toBe(message)
    expect(wrapper.find('.node-upgrade-progress__error').text()).toBe(message)
    expect(wrapper.text()).not.toContain('watchdog')
    expect(wrapper.text()).not.toContain('could not be downloaded')
  })
})
