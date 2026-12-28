// @vitest-environment jsdom

import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { afterEach, describe, expect, it } from 'vitest'
import { en } from '../../../locales/en'
import zh from '../../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import es from '../../../../../../language-packs/packs/es/frontend/messages.json'
import { currentUser } from '../../../composables/useAuth'
import { formatQuotaBytes } from '../../../lib/licenseQuotaDisplay'
import TaskEventFailureDetails from './TaskEventFailureDetails.vue'

afterEach(() => {
  currentUser.value = null
})

describe('TaskEventFailureDetails', () => {
  it('shows upgrade instructions without storage-capacity or connectivity advice', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: 'AGENT_UPGRADE_REQUIRED',
        error_message: 'The execution Agent must be upgraded to use Managed Storage.',
      } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.get('.task-event-failure__summary').text()).toContain('must be upgraded')
    expect(wrapper.get('.task-event-failure__remediation').text()).toContain('Source Hosts')
    expect(wrapper.findAll('.task-event-failure__remediation')).toHaveLength(1)
    expect(wrapper.find('.task-event-failure__terminal-box').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('capacity')
    wrapper.unmount()
  })
  it.each([false, true])('localizes the missing bucket and keeps raw evidence (terminal metadata: %s)', (projected) => {
    const raw = 'unable to read repository ownership marker: S3: GetObject, StatusCode: 404, RequestID: test-request, HostID: test-host, api error NoSuchBucket'
    const wrapper = mount(TaskEventFailureDetails, {
      props: { taskType: 'backup', metadata: projected
        ? { terminal_failure: { error_code: 'POLICY_APPLY_FAILED', message: raw } }
        : { error_code: 'POLICY_APPLY_FAILED', error_message: raw } },
      global: { plugins: [createI18n({ legacy: false, locale: 'zh', messages: { zh } })] },
    })
    const box = wrapper.get('.task-event-failure__terminal-box')
    expect(box.text()).toContain(zh.ops.task.failureDetails.reason.repositoryBucketMissing)
    expect(box.get('details pre').text()).toBe(raw)
    expect(box.get('details').attributes('open')).toBeUndefined()
    wrapper.unmount()
  })
  it.each([['en', en], ['zh-hans', zh], ['es', es]])('renders readable cache-space failures and specific advice in %s', (locale, messages) => {
    const diagnostic = 'CACHE_SPACE_INSUFFICIENT: cache "/Users/test/a-long-cache-path" has 48494751744 available bytes; backup requires 53687091200 bytes (warning 64424509440); free space, expand the volume or safely relocate cache, then run a new backup'
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: { error_code: 'CACHE_SPACE_INSUFFICIENT', error_message: diagnostic }, terminalResolutions: ['Generic backup advice'] },
      global: { plugins: [createI18n({ legacy: false, locale, messages: { [locale]: messages } })] },
    })
    const copy = messages.ops.task.failureDetails.cache
    const box = wrapper.get('.task-event-failure__terminal-box')
    expect(box.get('.task-event-failure__summary--terminal').text()).toContain(copy.insufficientTitle)
    expect(box.get('.task-event-failure__summary--terminal').text()).not.toContain('CACHE_SPACE_INSUFFICIENT')
    expect(box.get('.task-event-failure__terminal-path').text()).toContain('/Users/test/a-long-cache-path')
    expect(box.get('.task-event-failure__cache-facts').text()).toContain('45.16 GiB')
    expect(box.get('.task-event-failure__cache-facts').text()).toContain('50 GiB')
    expect(box.get('.task-event-failure__cache-facts').text()).toContain('60 GiB')
    expect(box.get('.task-event-failure__remediation-list').findAll('li').map(item => item.text()))
      .toEqual([copy.freeSpace, copy.relocate, copy.lowerBlocking, copy.retry])
    expect(box.text()).not.toContain('Generic backup advice')
    expect(box.get('.task-event-failure__technical').text()).toContain(diagnostic)
    wrapper.unmount()
  })

  it('shows an unknown check result with mount and account advice instead of disk-full guidance', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: { error_code: 'CACHE_SPACE_CHECK_FAILED', error_message: 'CACHE_SPACE_CHECK_FAILED: cannot query available space for cache "C:\\cache"; check mount and executing-account permissions', cache_space_check: { available_bytes: 0 } }, terminalResolutions: ['Generic backup advice'] },
      global: { plugins: [createI18n({ legacy: false, locale: 'zh-hans', messages: { 'zh-hans': zh } })] },
    })
    const copy = zh.ops.task.failureDetails.cache
    expect(wrapper.text()).toContain(copy.checkFailedTitle)
    expect(wrapper.text()).toContain(copy.checkMount)
    expect(wrapper.text()).toContain(copy.checkPermissions)
    expect(wrapper.get('.task-event-failure__cache-facts').text()).toContain(copy.unknown)
    expect(wrapper.get('.task-event-failure__cache-facts').text()).not.toContain('0 GiB')
    expect(wrapper.text()).not.toContain(copy.freeSpace)
    expect(wrapper.text()).not.toContain(copy.lowerBlocking)
    expect(wrapper.text()).not.toContain('Generic backup advice')
    wrapper.unmount()
  })

  it('renders offline deregistration reasons instead of a generic English error and unrelated advice', () => {
    const diagnostic = 'Agent "Test Host" is offline — remote uninstall is required in strict mode.'
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        taskType: 'source_unregister',
        metadata: {
          error_code: 'SOURCE_UNREGISTER_PREFLIGHT_FAILED',
          error_message: 'Backup source was not deleted.',
        },
        unregisterReasons: [{ code: 'agent_offline', detail: diagnostic }],
        technicalDetail: diagnostic,
        terminalResolutions: ['Review repository credentials.'],
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'zh', messages: { zh } })] },
    })
    const box = wrapper.get('.task-event-failure__terminal-box')
    expect(box.text()).toContain('Test Host')
    expect(box.text()).toContain(zh.protection.backupsPage.unregisterStrictOfflineNamed.replace('{name}', 'Test Host'))
    expect(box.text()).toContain(zh.ops.task.failureDetails.suggestion.reconnect_unregister_agent)
    expect(box.text()).not.toMatch(/Backup source was not deleted|repository credentials/)
    wrapper.unmount()
  })
  it('explains a projected missing root while keeping the secondary error in technical details', () => {
    const diagnostic = 'failed to prepare source: lstat /missing root: no such file or directory\nupload error: unsupported source'
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          error_code: 'REPOSITORY_PROCESS_DIED',
          error_message: 'upload error: unsupported source',
          terminal_failure: {
            error_code: 'SOURCE_PATH_NOT_FOUND',
            message: 'Server-side English fallback',
            path: '/missing root',
          },
        },
        technicalDetail: diagnostic,
        terminalResolutions: ['Generic repository advice'],
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    const box = wrapper.get('.task-event-failure__terminal-box')
    expect(box.text()).toContain(en.ops.task.failureDetails.reason.SOURCE_PATH_NOT_FOUND)
    expect(box.text()).toContain('/missing root')
    expect(box.text()).toContain(en.ops.task.failureDetails.suggestion.restore_backup_source_path)
    expect(box.text()).toContain(en.ops.task.failureDetails.suggestion.remove_obsolete_backup_source)
    expect(box.text()).toContain(en.ops.task.failureDetails.suggestion.retry_after_source_path_fixed)
    expect(box.get('.task-event-failure__summary--terminal').text()).not.toContain('unsupported source')
    expect(box.text()).not.toContain('Generic repository advice')
    expect(wrapper.get('.task-event-failure__technical').text()).toContain(diagnostic)
  })

  it('explains retained successful snapshots using the existing partial-result counts', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        successful_directory_count: 18,
        failed_directory_count: 1,
        backup_summary: { snapshot_id: 'bss-test', failed_directories: [{ path: '/missing' }] },
      } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.text()).toContain('Completed directories: 18; failed directories: 1. Successful snapshots were retained.')
    expect(wrapper.text()).toContain('Failed directories have no new snapshot')
  })

  it.each(['AGENT_ACK_TIMEOUT', 'RESULT_ACK_TIMEOUT'])('renders localized communication guidance for %s', (code) => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: code,
        error_message: 'Original timeout diagnostic',
        failure_details: { count: 0, items: [] },
      } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.get('.task-event-failure__summary').text()).toContain(en.ops.task.failureDetails.communicationTimeoutReason)
    expect(wrapper.get('.task-event-failure__remediation-list').text()).toContain(en.ops.task.failureDetails.communicationTimeoutResolution)
    expect(wrapper.get('details code').text()).toBe('Original timeout diagnostic')
    expect(wrapper.get('details').attributes('open')).toBeUndefined()
  })

  it('shows capacity guidance and collapsed raw errors even without file items', () => {
    const diagnostic = 'unable to write pack: no space left on device'
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_message: 'Friendly capacity message',
        error_diagnostic: diagnostic,
        failure_details: {
          category: 'BACKUP_TARGET_STORAGE_FULL', count: 0, items: [],
          remediation: ['BACKUP_TARGET_STORAGE_FULL'],
        },
      } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.text()).toContain('Backup target storage is full')
    expect(wrapper.text()).toContain('Free space, check the repository quota')
    expect(wrapper.get('details summary').text()).toBe('View original error')
    expect(wrapper.get('details').attributes('open')).toBeUndefined()
    expect(wrapper.get('details code').text()).toBe(diagnostic)
    expect(wrapper.text()).not.toContain('unreadable')
    expect(wrapper.text()).not.toContain('Correct the listed source errors')
  })

  it('renders legacy offline errors once with collapsed original details', () => {
    const diagnostic = "{'source_ref_id': ['Agent source is offline.']}"
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: { error_code: 'BACKUP_PRECHECK_FAILED', error_message: diagnostic } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.findAll('.task-event-failure__remediation')).toHaveLength(1)
    expect(wrapper.get('.task-event-failure__summary').text()).toContain('was offline')
    expect(wrapper.get('details').attributes('open')).toBeUndefined()
    expect(wrapper.get('details code').text()).toBe(diagnostic)
    expect(wrapper.text()).not.toContain('Showing 0 of')
  })

  it('shows actionable guidance and every structured failed file', async () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          source_path: 'E:\\ProgramData',
          failure_details: {
            category: 'source_file_locked',
            count: 2,
            remediation: ['enable_backup_policy', 'enable_skip_unreadable_files', 'use_vss'],
            items: [
              { path: 'Veeam/PerfCache/cpu/LOCK', error: 'locked' },
              { path: 'Veeam/PerfCache/memory/LOCK', error: 'locked' },
            ],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('2 files could not be read because another process locked them.')
    expect(wrapper.text()).toContain('How to resolve')
    expect(wrapper.text()).toContain('Use a Windows VSS or application-aware snapshot')
    expect(wrapper.find('.task-event-failure__remediation-list').exists()).toBe(true)
    const remediationItems = wrapper.findAll('.task-event-failure__remediation-list > li')
    expect(remediationItems).toHaveLength(3)
    expect(remediationItems[0].text()).toContain('First, enable the backup policy')
    expect(remediationItems[1].text()).toContain('skipped files will not be included in the snapshot')
    expect(wrapper.text()).toContain('View 2 affected items')
    expect(wrapper.text()).toContain('E:\\ProgramData\\Veeam\\PerfCache\\cpu\\LOCK')
    expect(wrapper.findAll('.task-event-failure__files li')).toHaveLength(2)
  })

  it('shows remediation before a collapsed affected-items list and omits redundant technical details', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        technicalDetail: 'Found 189 fatal error(s) while snapshotting.',
        metadata: {
          terminal_failure: { message: 'The backup could not process 189 source items.' },
          error_code: 'SOURCE_ITEMS_UNREADABLE',
          failure_details: {
            category: 'mixed_source_errors',
            count: 189,
            reported_count: 10,
            causes: [
              { code: 'permission_denied', count: 9 },
              { code: 'source_resource_busy', count: 1 },
              { code: 'snapshot_errors', count: 179 },
            ],
            remediation: ['enable_backup_policy', 'retry_backup'],
            items: Array.from({ length: 10 }, (_, index) => ({
              path: `file-${index}.txt`, error: 'permission denied',
            })),
          },
        },
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    const panel = wrapper.get('.task-event-failure')
    expect(panel.classes()).not.toContain('task-event-failure--mixed')
    expect(panel.get('.task-event-failure__summary--structured').text()).toContain('189 source items could not be processed')
    const remediation = panel.get('.task-event-failure__remediation')
    const affected = panel.get('.task-event-failure__files')
    expect(panel.element.compareDocumentPosition(remediation.element)).toBe(Node.DOCUMENT_POSITION_CONTAINED_BY | Node.DOCUMENT_POSITION_FOLLOWING)
    expect(remediation.element.compareDocumentPosition(affected.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(affected.get('summary').text()).toContain('View 10 affected items')
    expect(affected.findAll('li')).toHaveLength(10)
    expect(affected.find('.task-event-failure__causes').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('items blocked by permissions')
    expect(wrapper.text()).not.toContain('snapshot errors')
    expect(wrapper.text()).not.toContain('Technical details')
  })

  it('keeps technical details for a structured failure without path samples', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        technicalDetail: 'Found 189 fatal error(s) while snapshotting.',
        metadata: {
          failure_details: {
            category: 'mixed_source_errors', count: 189, items: [],
            remediation: ['retry_backup'],
          },
        },
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.find('.task-event-failure__files').exists()).toBe(false)
    expect(wrapper.get('.task-event-failure__technical summary').text()).toContain('Technical details')
  })

  it('renders nothing without structured failure details', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: { error_message: 'plain failure' } },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.find('.task-event-failure').exists()).toBe(false)
  })

  it('omits technical detail identical to the terminal reason but keeps distinct diagnostics', async () => {
    const message = 'Maintenance lost its execution heartbeat.'
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: { error_code: 'CONTROL_PLANE_RESTART_INTERRUPTED', error_message: message },
        technicalDetail: message,
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.get('.task-event-failure__summary--terminal').text()).toBe(message)
    expect(wrapper.find('.task-event-failure__technical').exists()).toBe(false)
    await wrapper.setProps({ technicalDetail: 'Worker exited during maintenance.' })
    expect(wrapper.get('.task-event-failure__technical pre').text()).toBe('Worker exited during maintenance.')
  })

  it('normalizes legacy maintenance timeout copy without hiding additional diagnostics', async () => {
    const legacyMessage = "Repository maintenance exceeded its execution time limit. Check the repository owner's activity and storage connectivity before retrying."
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: { error_code: 'REPOSITORY_OPERATION_TIMEOUT', error_message: legacyMessage },
        technicalDetail: legacyMessage,
        terminalResolutions: [en.ops.task.failureDetails.suggestion.investigate_repository_timeout],
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.get('.task-event-failure__summary--terminal').text()).toBe(en.ops.task.failureDetails.reason.REPOSITORY_OPERATION_TIMEOUT)
    expect(wrapper.get('.task-event-failure__remediation-list').text()).toContain('Scheduled maintenance will retry automatically')
    expect(wrapper.text()).not.toContain('Review the repository configuration')
    expect(wrapper.find('.task-event-failure__technical').exists()).toBe(false)
    await wrapper.setProps({ technicalDetail: 'Last progress: compacting indexes.' })
    expect(wrapper.get('.task-event-failure__technical pre').text()).toBe('Last progress: compacting indexes.')
    const specificMessage = 'Repository maintenance exceeded its execution time limit. Last progress: compacting indexes.'
    await wrapper.setProps({
      metadata: { error_code: 'REPOSITORY_OPERATION_TIMEOUT', error_message: specificMessage },
    })
    expect(wrapper.get('.task-event-failure__summary--terminal').text()).toBe(specificMessage)
  })

  it('shows a concise restore permission cause, remediation, and optional diagnostics', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          error_code: 'RESTORE_TARGET_PERMISSION_DENIED',
          error_message: 'Permission denied while writing restore target "/tmp/existing".',
          target_path: '/tmp/existing',
          error_remediation: 'Verify target and parent permissions.',
          error_diagnostic: 'open /tmp/existing: permission denied',
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('Permission denied while writing the restore target.')
    expect(wrapper.text()).toContain('Restore target:')
    expect(wrapper.text()).toContain('/tmp/existing')
    expect(wrapper.text()).toContain('How to resolve')
    expect(wrapper.text()).toContain('Change the restore directory to a location the restore service can write to.')
    expect(wrapper.text()).toContain('Under File conflict policy, select Skip duplicate files (keep source)')
    expect(wrapper.text()).toContain('Grant the service account used for restore permission to modify the target')
    expect(wrapper.findAll('.task-event-failure__remediation-list > li')).toHaveLength(3)
    expect(wrapper.text()).toContain('Technical details')
    expect(wrapper.text()).toContain('open /tmp/existing: permission denied')
  })

  it('does not render an empty affected-items disclosure when only the total is known', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          failure_details: {
            category: 'mixed_source_errors',
            total_count: 795,
            reported_count: 0,
            truncated: true,
            causes: [{ code: 'snapshot_errors', count: 795 }],
            items: [],
            remediation: ['retry_backup'],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('Showing 0 reported items of 795; 795 items have no detailed record.')
    expect(wrapper.find('.task-event-failure__files').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('snapshot errors')
  })

  it('identifies the snapshot and failed directories for Finalize events', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          backup_summary: {
            snapshot_id: 'bss-35ad59a1755f44089d23',
            failed_directories: [{ path: 'E:\\ProgramData', error_code: 'SOURCE_FILE_LOCKED', error_message: 'locked' }],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('Snapshot ID')
    expect(wrapper.text()).toContain('bss-35ad59a1755f44089d23')
    expect(wrapper.text()).toContain('Failed directories')
    expect(wrapper.text()).toContain('E:\\ProgramData')
  })

  it('shows skipped file and directory paths as a warning', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          source_path: 'E:\\ProgramData',
          skipped_details: {
            count: 2,
            file_count: 1,
            directory_count: 1,
            reported_count: 2,
            truncated: false,
            items: [
              { path: 'Veeam/PerfCache/cpu/LOCK', error: 'sharing violation', item_type: 'file' },
              { path: 'System Volume Information', error: 'readdir: access denied', item_type: 'directory' },
            ],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.find('.task-event-failure--warning').exists()).toBe(true)
    expect(wrapper.text()).toContain('2 source items were skipped (files: 1; directories: 1; special entries: 0).')
    expect(wrapper.text()).toContain('View 2 skipped items')
    expect(wrapper.text()).toContain('E:\\ProgramData\\Veeam\\PerfCache\\cpu\\LOCK')
    expect(wrapper.text()).toContain('readdir: access denied')
  })

  it('shows terminal failure separately from skipped source items', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        terminalResolutions: ['Wait for the active operation to finish and retry the backup.'],
        metadata: {
          error_code: 'KOPIA_PROCESS_DIED',
          error_message: 'Backup processing failed: Device or resource busy.',
          skipped_details: {
            count: 1,
            directory_count: 1,
            items: [{ path: 'Documents and Settings', error: 'permission denied', item_type: 'directory' }],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('Backup processing failed: Device or resource busy.')
    expect(wrapper.text()).toContain('Wait for the active operation to finish and retry the backup.')
    expect(wrapper.text()).toContain('1 source items were skipped')
    expect(wrapper.find('.task-event-failure--warning').exists()).toBe(false)
    expect(wrapper.find('.task-event-failure--mixed').exists()).toBe(true)
    expect(wrapper.find('.task-event-failure__summary--warning').exists()).toBe(true)
    expect(wrapper.find('.task-event-failure__summary--terminal').exists()).toBe(true)
    const summaries = wrapper.findAll('.task-event-failure__summary')
    expect(summaries.findIndex(item => item.classes('task-event-failure__summary--terminal')))
      .toBeLessThan(summaries.findIndex(item => item.classes('task-event-failure__summary--warning')))
  })

  it('can render only skipped warnings when the step owns terminal failure rendering', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        showTerminalFailure: false,
        metadata: {
          error_code: 'KOPIA_PROCESS_DIED',
          error_message: 'Backup processing failed: Device or resource busy.',
          skipped_details: {
            count: 1,
            directory_count: 1,
            items: [{ path: 'Documents and Settings', error: 'permission denied', item_type: 'directory' }],
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.find('.task-event-failure__summary--terminal').exists()).toBe(false)
    expect(wrapper.find('.task-event-failure__summary--warning').exists()).toBe(true)
  })

  it('keeps technical details collapsible inside the directory failure box', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        technicalDetail: 'exit_code=1\nupload error: device or resource busy',
        metadata: {
          error_code: 'KOPIA_PROCESS_DIED',
          error_message: 'Backup processing failed: Device or resource busy.',
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.find('.task-event-failure__technical').exists()).toBe(true)
    expect(wrapper.find('.task-event-failure__technical pre').text()).toContain('upload error')
  })

  it('shows the affected path as a compact second line', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          terminal_failure: {
            message: 'The backup source reported Device or resource busy.',
            path: '/DumpStack.log.tmp',
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })
    expect(wrapper.text()).toContain('Affected path: /DumpStack.log.tmp')
  })

  it('shows a copy-ready exact exclusion rule for a known source Busy path', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        terminalResolutions: ['Review the source and target repository.'],
        metadata: {
          terminal_failure: {
            message: 'Backup processing failed: Device or resource busy. The affected path could not be determined.',
            side: 'source',
            confidence: 'exact',
            path: '/swapfile.sys',
            filter_rule: '/swapfile.sys',
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })
    expect(wrapper.get('.task-event-failure__summary--terminal').text())
      .toContain('The backup source reported Device or resource busy.')
    expect(wrapper.text()).toContain('Affected path: /swapfile.sys')
    expect(wrapper.get('.task-event-failure__filter-rule').text()).toBe('/swapfile.sys')
    expect(wrapper.get('.task-event-failure__copy-rule').attributes('aria-label'))
      .toBe('Copy file filter rule')
    expect(wrapper.text()).not.toContain('Review the source and target repository.')
    expect(wrapper.text()).not.toContain('path could not be determined')
  })

  it('shows only skipped counts for a Finalize summary event', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          skipped_item_count: 6,
          skipped_file_count: 4,
          skipped_directory_count: 1,
          skipped_special_count: 1,
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('6 source items were skipped (files: 4; directories: 1; special entries: 1).')
    expect(wrapper.find('details').exists()).toBe(false)
  })

  it('caps legacy skipped-item payloads at ten visible items', () => {
    const wrapper = mount(TaskEventFailureDetails, {
      props: {
        metadata: {
          skipped_details: {
            count: 20,
            reported_count: 20,
            truncated: false,
            items: Array.from({ length: 20 }, (_, index) => ({
              path: `cache/item-${index}.tmp`,
              error: 'sharing violation',
            })),
          },
        },
      },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      },
    })

    expect(wrapper.text()).toContain('View 10 skipped items')
    expect(wrapper.text()).toContain('Showing 10 reported skipped items of 20; 10 items have no detailed record.')
    expect(wrapper.findAll('.task-event-failure__files li')).toHaveLength(10)
    expect(wrapper.text()).toContain('cache/item-9.tmp')
    expect(wrapper.text()).not.toContain('cache/item-10.tmp')
  })

  it('shows storage-full guidance and usage instead of backup precheck advice', () => {
    currentUser.value = {
      id: 17,
      access_profile: { organization_mode: 'personal', is_organization_member: true },
    } as typeof currentUser.value
    const used = 1_151_951_612
    const limit = 50 * 10 ** 9
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        error_meta: {
          scope: 'personal_subscription',
          quota_type: 'max_storage_bytes',
          user_id: 17,
          upgrade_available: true,
          used,
          limit,
        },
        failure_details: { category: 'backup_precheck_failed' },
      } },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
        stubs: { RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } },
      },
    })
    expect(wrapper.text()).toContain(en.errors.quotaGuidance.backupNotCompleted)
    expect(wrapper.text()).toContain(en.errors.quotaGuidance.storage)
    expect(wrapper.text()).not.toContain(en.errors.codes.personalQuotaViewPlans)
    expect(wrapper.text()).toContain(en.errors.quotaGuidance.storageUsage
      .replace('{used}', formatQuotaBytes(used))
      .replace('{limit}', formatQuotaBytes(limit)))
    expect(wrapper.text()).not.toContain('prerequisite checks')
    expect(wrapper.text()).not.toContain('backup configuration, and target repository')
    expect(wrapper.get('details code').text()).toBe('Personal Edition user quota would be exceeded.')
    if (__HFL_EXTENSIONS_FRONTEND__) {
      expect(wrapper.get('a.task-event-failure__action-link').attributes('href')).toBe('/account/usage')
    } else {
      expect(wrapper.find('a.task-event-failure__action-link').exists()).toBe(false)
    }
    expect(currentUser.value?.id).toBe(17)
    wrapper.unmount()
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('uses subscription usage as the only action for an owner with billing access', () => {
    currentUser.value = {
      id: 17,
      access_profile: {
        organization_mode: 'personal', is_organization_member: true, personal_billing_available: true,
      },
    } as typeof currentUser.value
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_meta: {
          scope: 'personal_subscription', quota_type: 'max_storage_bytes', user_id: 17, upgrade_available: true,
        },
      } },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
        stubs: { RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } },
      },
    })
    expect(wrapper.findAll('a.task-event-failure__action-link').map(link => link.attributes('href')))
      .toEqual(['/account/subscription/usage'])
    expect(wrapper.text()).not.toContain(en.errors.codes.personalQuotaViewPlans)
    wrapper.unmount()
  })

  it.runIf(__HFL_EXTENSIONS_FRONTEND__)('shows owner storage guidance for historical personal quota failures without user_id', () => {
    currentUser.value = {
      id: 17,
      access_profile: { organization_mode: 'personal', is_organization_member: true },
    } as typeof currentUser.value
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Personal Edition user quota would be exceeded.',
        error_meta: {
          scope: 'organization_user',
          quota_type: 'max_storage_bytes',
          used: 1_151_951_612,
          limit: 1_000_000_000,
        },
        failure_details: { category: 'backup_precheck_failed' },
      } },
      global: {
        plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
        stubs: { RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } },
      },
    })
    expect(wrapper.text()).toContain(en.errors.quotaGuidance.storage)
    expect(wrapper.text()).not.toContain(en.errors.quotaGuidance.contactOwner)
    expect(wrapper.get('a.task-event-failure__action-link').attributes('href')).toBe('/account/usage')
    wrapper.unmount()
  })

  it('does not show backup storage usage for a non-storage quota meter', () => {
    currentUser.value = {
      id: 17,
      access_profile: { organization_mode: 'personal', is_organization_member: true },
    } as typeof currentUser.value
    const wrapper = mount(TaskEventFailureDetails, {
      props: { metadata: {
        error_code: 'SUBSCRIPTION.QUOTA_EXCEEDED',
        error_message: 'Monthly AI Token quota exhausted.',
        error_meta: {
          scope: 'personal_subscription',
          quota_type: 'ai_tokens',
          user_id: 17,
          used: 100,
          limit: 100,
        },
      } },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    expect(wrapper.text()).not.toContain('Backup Storage usage')
    wrapper.unmount()
  })
})
