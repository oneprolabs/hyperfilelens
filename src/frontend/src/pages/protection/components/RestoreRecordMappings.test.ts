// @vitest-environment jsdom

import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { createI18n } from 'vue-i18n'
import type { RestoreRecord, RestoreRecordItem } from '../../../lib/restoreApi'
import { enProtectionPages } from '../../../locales/enProtectionPages'
import RestoreRecordMappings from './RestoreRecordMappings.vue'

const item: RestoreRecordItem = {
  id: 1, source_snapshot_directory_id: 1, backup_config_dir_id: 1, repository_id: 1,
  kopia_snapshot_id: 'snapshot', source_path: '/data', selected_paths: ['a.txt', 'b.txt'],
  target_path: '/restore/item', conflict_mode: 'skip', status: 'skipped', created_at: '', updated_at: '',
  result_payload: { skip_reason: 'target_exists' },
}

const record: RestoreRecord = {
  id: 1, restore_uid: 'restore-fixture', source_mode: 'manual', plan_id: null, task_id: 1, task_uuid: 'task-fixture',
  source_type: 'agent', source_ref_id: 11, backup_config_id: 1, source_snapshot_id: 12, source_snapshot_uid: 'snapshot',
  target_type: 'nas', target_ref_id: 13, target_path: '/restore', scope: 'paths', conflict_mode: 'skip',
  created_at: '', updated_at: '', items: [item], task_summary: null,
}

function render(overrides: Partial<RestoreRecord> = {}) {
  return mount(RestoreRecordMappings, {
    props: { record: { ...record, ...overrides }, sourceEndpoint: 'QA Host', targetEndpoint: 'QA NAS' },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en: { protection: enProtectionPages } } })],
      stubs: { ElTag: true, TaskStatusTag: { props: ['status'], template: '<span>{{ status }}</span>' } },
    },
  })
}

describe('restore record mapping cards', () => {
  it('groups paths and renders the item destination, status, and skip reason once', () => {
    const wrapper = render()
    expect(wrapper.findAll('.restore-record-structure-entry')).toHaveLength(1)
    expect(wrapper.findAll('.restore-record-mapping__path').map(path => path.text()))
      .toEqual(['/data/a.txt', '/data/b.txt', '/restore/item'])
    expect(wrapper.get('.restore-record-mapping__status').text()).toBe('skipped')
    expect(wrapper.get('.restore-record-mapping .restore-record-mapping__skip-note').text())
      .toBe(enProtectionPages.backupsPage.flowRestoreRecordTargetExistsSkipped)
    expect(wrapper.find('.restore-record-structure-entry__error').exists()).toBe(false)
    expect(wrapper.find('.restore-record-mapping__policy').exists()).toBe(false)
  })

  it('shows a policy only on items that override the record default', () => {
    const wrapper = render({ items: [item, {
      ...item, id: 2, status: 'success', conflict_mode: 'overwrite', result_payload: null,
    }] })
    const cards = wrapper.findAll('.restore-record-mapping')
    expect(cards[0]?.find('.restore-record-mapping__policy').exists()).toBe(false)
    expect(cards[1]?.get('.restore-record-mapping__policy').text())
      .toContain(enProtectionPages.backupsPage.flowRestoreRecordConflictOverwrite)
  })

  it('keeps failures in the diagnostic panel instead of the skip note', () => {
    const wrapper = render({ items: [{
      ...item, status: 'failed', result_payload: null,
      error_code: 'RESTORE_TEST_FAILURE', error_message: 'Restore failed.',
    }] })
    expect(wrapper.find('.restore-record-mapping__skip-note').exists()).toBe(false)
    const diagnostic = wrapper.get('.restore-record-structure-entry__error')
    expect(diagnostic.get('code').text()).toBe('[RESTORE_TEST_FAILURE]')
    expect(diagnostic.get('.restore-record-structure-entry__error-message').text()).toBe('Restore failed.')
  })

  it('renders a snapshot parent but does not reconstruct redacted details', async () => {
    const wrapper = render({ scope: 'snapshot' })
    expect(wrapper.findAll('.restore-record-mapping--snapshot')).toHaveLength(1)
    expect(wrapper.findAll('.restore-record-structure-entry--child')).toHaveLength(1)
    await wrapper.setProps({ record: {
      ...record, scope: 'snapshot', source_ref_id: null, target_ref_id: null, source_snapshot_id: null,
      source_snapshot_uid: '', target_path: '',
      items: [{ ...item, source_path: '', selected_paths: [], target_path: '', result_payload: null }],
    } })
    expect(wrapper.find('.restore-record-mappings').exists()).toBe(false)
    expect(wrapper.text()).not.toMatch(/QA Host|QA NAS/)
  })
})
