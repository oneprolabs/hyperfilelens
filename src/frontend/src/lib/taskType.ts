export const RESTORE_TASK_TYPES = ['restore', 'insight_workspace_restore'] as const

export function isRestoreTaskType(taskType?: string | null): boolean {
  return RESTORE_TASK_TYPES.includes(
    String(taskType || '') as typeof RESTORE_TASK_TYPES[number],
  )
}

// When raw task details are withheld the API uses the type code as the name.
// Keep genuine display names intact and translate only that fallback.
export function taskDisplayName(
  task: { display_name?: string | null; task_type: string },
  typeLabel: (type: string) => string,
): string {
  const name = task.display_name || ''
  return name && name === task.task_type ? typeLabel(task.task_type) : name
}
