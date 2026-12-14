export type ProblemDetails = {
  type?: string
  title?: string
  status?: number
  code?: string
  trace_id?: string
  request_id?: string
  error_code?: string
  retryable?: boolean
  errors?: Array<{ field?: string; code?: string; message?: string }>
  meta?: Record<string, unknown>
}

export type QuotaOperation = 'backup-start' | 'backup-task' | 'copilot-send' | 'copilot-clarify' | 'copilot-create' | 'copilot-update'

export type ErrorContext =
  | { kind: 'page-load' }
  | { kind: 'drawer-load' }
  | { kind: 'mutation'; operation?: QuotaOperation }
  | { kind: 'form' }
  | { kind: 'background' }
  | { kind: 'offline' }

export type AppErrorShape = {
  status: number
  message: string
  code?: string
  errorCode?: string
  traceId?: string
  retryable?: boolean
  detail?: unknown
  fields?: Record<string, string[]>
  meta?: Record<string, unknown>
}
