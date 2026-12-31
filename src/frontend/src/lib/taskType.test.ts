import { describe, expect, it } from 'vitest'
import { isRestoreTaskType, taskDisplayName } from './taskType'

describe('task type families', () => {
  it.each(['restore', 'insight_workspace_restore'])(
    'treats %s as a restore task',
    (taskType) => {
      expect(isRestoreTaskType(taskType)).toBe(true)
    },
  )

  it.each(['backup', 'snapshot_download', '', null])(
    'does not treat %s as a restore task',
    (taskType) => {
      expect(isRestoreTaskType(taskType)).toBe(false)
    },
  )
})

describe('task display name', () => {
  it.each([
    ['snapshot_delete', 'Localized snapshot removal'],
    ['Delete snapshot test-snapshot', 'Delete snapshot test-snapshot'],
    ['', ''],
  ])('translates only the type-code placeholder: %s', (displayName, expected) => {
    expect(taskDisplayName(
      { display_name: displayName, task_type: 'snapshot_delete' },
      type => type === 'snapshot_delete' ? 'Localized snapshot removal' : 'Unknown',
    )).toBe(expected)
  })
})
