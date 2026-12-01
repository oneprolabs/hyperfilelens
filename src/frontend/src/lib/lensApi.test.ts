// @vitest-environment jsdom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import type { LensIngestPolicy } from './lensApi'
import {
  browseCopilotSnapshotDirectory,
  createCopilotShare,
  createKnowledgeSource,
  fetchCopilotShareCandidate,
  fetchCopilotUsageDetail,
  fetchSharedCopilotQA,
  listLensGatewayDirectory,
  patchKnowledgeSource,
  previewCopilotAdmission,
  refreshLensGatewayDirectoryStatus,
  setLensApiScope,
  setLensDefaultAgentModel,
  setLensDefaultMultimodalModel,
  testSavedLensModel,
} from './lensApi'

const ingestPolicy: LensIngestPolicy = {
  document: true,
  embedded_image: true,
  image: true,
  document_model_ref: 'document-model',
  vision_model_ref: 'vision-model',
  max_images: 20,
  max_file_size_mb: 100,
  max_pages: 200,
  pdf_extract_images: true,
  pdf_extract_images_on_text_pages: false,
  pdf_render_scanned_pages: true,
  pdf_max_pages: 200,
  pdf_max_images_per_page: 10,
  pdf_render_dpi: 144,
  pdf_min_text_chars: 80,
  pdf_min_image_area_ratio: 0.1,
}

vi.mock('./api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api')>()
  return {
    ...actual,
    api: vi.fn(),
  }
})

vi.mock('../composables/useAuth', () => ({
  getEffectiveOrgKey: vi.fn(() => 'tenant-a'),
}))

afterEach(() => {
  setLensApiScope('tenant')
  vi.clearAllMocks()
})

describe('user-scoped Chat capacity admission', () => {
  const body = { gateway_mode: 'auto' as const, file_count: 11, size_bytes: 30 }
  const payload = () => ({
    gateway_scope: 'platform',
    selection: { file_count: 11, size_bytes: 30 },
    selection_limits: { max_files: -1, max_bytes: -1 },
    capacity: {
      applicable: true, scope: 'organization_user',
      available: true, unlimited: false, used_bytes: 20, usage_incomplete: false,
      remaining_bytes: 80, after_create_bytes: 50,
    },
    admission: { allowed: true, reasons: [] as string[] },
  })

  it('preserves actor capacity and the current tenant header', async () => {
    const data = payload()
    vi.mocked(api).mockResolvedValueOnce({ code: 0, data })
    await expect(previewCopilotAdmission(body)).resolves.toEqual(data)
    expect(api).toHaveBeenCalledWith('/api/v1/lens/copilot/admission-preview/', {
      method: 'POST', headers: { 'X-Org-Key': 'tenant-a' }, signal: undefined,
      body: JSON.stringify(body),
    })
  })

  it.each([
    (data: ReturnType<typeof payload>) => { data.capacity.scope = 'organization' },
    (data: ReturnType<typeof payload>) => { data.capacity.applicable = false },
    (data: ReturnType<typeof payload>) => { delete (data as Partial<typeof data>).capacity },
    (data: ReturnType<typeof payload>) => { data.selection.size_bytes = 31 },
    (data: ReturnType<typeof payload>) => { data.capacity.available = false },
    (data: ReturnType<typeof payload>) => { data.capacity.remaining_bytes = -1 },
    (data: ReturnType<typeof payload>) => { data.capacity.after_create_bytes = 80 },
    (data: ReturnType<typeof payload>) => { data.admission.reasons = ['capacity_exceeded'] },
    (data: ReturnType<typeof payload>) => { data.capacity.usage_incomplete = true },
  ])('fails closed for an incompatible or malformed preview (%#)', async mutate => {
    const data = payload()
    mutate(data)
    vi.mocked(api).mockResolvedValueOnce(data)
    await expect(previewCopilotAdmission(body)).rejects.toThrow('Invalid Chat capacity preview.')
  })

  it('accepts a private Gateway without public capacity fields', async () => {
    vi.mocked(api).mockResolvedValueOnce({
      ...payload(), gateway_scope: 'organization', capacity: { applicable: false },
    })
    await expect(previewCopilotAdmission(body)).resolves.toMatchObject({
      capacity: { applicable: false },
    })
  })

  it.each([true, false])('accepts explicit unlimited capacity with usage completeness %s', async complete => {
    vi.mocked(api).mockResolvedValueOnce({
      ...payload(),
      capacity: {
        applicable: true, scope: 'organization_user', available: true, unlimited: true,
        used_bytes: complete ? 20 : null, usage_incomplete: !complete,
        remaining_bytes: null, after_create_bytes: null,
      },
    })
    await expect(previewCopilotAdmission(body)).resolves.toMatchObject({
      capacity: { unlimited: true },
    })
  })
})

describe('personal Usage request detail API', () => {
  it('always uses the tenant endpoint and org header for drawer content', async () => {
    setLensApiScope('platform')
    vi.mocked(api).mockResolvedValueOnce({ code: 0, data: { run_uuid: 'run-a', answer: 'Answer' } })
    await expect(fetchCopilotUsageDetail('run-a', true))
      .resolves.toEqual({ run_uuid: 'run-a', answer: 'Answer' })
    expect(api).toHaveBeenCalledWith('/api/v1/lens/copilot/usage/run-a/?include_content=1', {
      headers: { 'X-Org-Key': 'tenant-a' },
    })
  })

  it('preserves the default ledger-only request', async () => {
    vi.mocked(api).mockResolvedValueOnce({ run_uuid: 'run-a' })
    await fetchCopilotUsageDetail('run-a')
    expect(api).toHaveBeenCalledWith('/api/v1/lens/copilot/usage/run-a/', {
      headers: { 'X-Org-Key': 'tenant-a' },
    })
  })
})

describe('HFL-authoritative private Gateway directory API', () => {
  it('preserves pagination metadata and tenant headers even in platform scope', async () => {
    setLensApiScope('platform')
    vi.mocked(api).mockResolvedValueOnce({
      code: 0, data: { count: 15, page: 2, page_size: 10, results: [{ id: 295 }] },
    })
    const signal = new AbortController().signal
    await expect(listLensGatewayDirectory({
      page: 2, page_size: 10, search: '  My gateway  ', signal,
    })).resolves.toEqual({ count: 15, page: 2, page_size: 10, results: [{ id: 295 }] })
    expect(api).toHaveBeenCalledWith(
      '/api/v1/lens/gateways/directory/?page=2&page_size=10&search=My+gateway',
      { headers: { 'X-Org-Key': 'tenant-a' }, signal },
    )
  })

  it('posts only current-page HFL IDs and an explicit force flag, never client UUIDs', async () => {
    setLensApiScope('platform')
    vi.mocked(api).mockResolvedValueOnce({ results: [{ id: 295, sl_status: 'online' }] })
    const signal = new AbortController().signal
    await expect(refreshLensGatewayDirectoryStatus({
      gateway_ids: [295, 5], force: true, signal,
    })).resolves.toEqual([{ id: 295, sl_status: 'online' }])
    expect(api).toHaveBeenCalledWith('/api/v1/lens/gateways/directory-status/', {
      method: 'POST', headers: { 'X-Org-Key': 'tenant-a' }, signal,
      body: JSON.stringify({ gateway_ids: [295, 5], force: true }),
    })
  })
})

describe('Insight snapshot browsing', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('polls the bounded Insight task and returns its result', async () => {
    vi.mocked(api)
      .mockResolvedValueOnce({ task_id: 'browse-1', status: 'pending' })
      .mockResolvedValueOnce({
        task_id: 'browse-1',
        status: 'success',
        has_more: true,
        entries: [{ name: 'reports', path: 'reports', type: 'dir' }],
      })

    const request = browseCopilotSnapshotDirectory(31, {
      backupSourceSnapshotId: 71,
      gatewayLinkId: 17,
      path: 'docs',
      limit: 10,
    })
    await vi.runAllTimersAsync()

    await expect(request).resolves.toMatchObject({
      has_more: true,
      entries: [{ path: 'reports' }],
    })
    expect(api).toHaveBeenNthCalledWith(
      1,
      '/api/v1/lens/copilot/snapshot-browse/',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          directory_id: 31,
          backup_source_snapshot_id: 71,
          gateway_link_id: 17,
          path: 'docs',
          limit: 10,
        }),
      }),
    )
  })

  it('returns a resumable waiting state after the soft wait budget', async () => {
    vi.mocked(api).mockResolvedValue({ task_id: 'browse-stuck', status: 'pending' })

    const request = browseCopilotSnapshotDirectory(31, {
      backupSourceSnapshotId: 71,
      gatewayLinkId: 17,
    })
    await vi.advanceTimersByTimeAsync(120_000)
    await expect(request).resolves.toEqual({
      status: 'waiting',
      task_id: 'browse-stuck',
    })
    expect(api).toHaveBeenCalledTimes(121)
  })

  it('preserves the terminal task error contract', async () => {
    vi.mocked(api).mockResolvedValue({
      task_id: 'browse-failed',
      status: 'failed',
      error_code: 'INSIGHT.REPOSITORY_READER_UNAVAILABLE',
      retryable: true,
      error: 'The Repository Reader is unavailable. Check its Proxy binding and Agent status, then try again.',
    })

    await expect(
      browseCopilotSnapshotDirectory(31, {
        backupSourceSnapshotId: 71,
        gatewayLinkId: 17,
      }),
    ).rejects.toMatchObject({
      status: 503,
      errorCode: 'INSIGHT.REPOSITORY_READER_UNAVAILABLE',
      retryable: true,
      detail: { task_id: 'browse-failed', status: 'failed' },
    })
  })

  it('honors a signal that is already aborted before polling', async () => {
    vi.mocked(api).mockResolvedValue({ task_id: 'browse-1', status: 'pending' })
    const controller = new AbortController()
    controller.abort()

    await expect(
      browseCopilotSnapshotDirectory(31, {
        backupSourceSnapshotId: 71,
        gatewayLinkId: 17,
      }, controller.signal),
    ).rejects.toMatchObject({ name: 'AbortError' })
    expect(api).toHaveBeenCalledTimes(1)
  })
})

describe('saved AI model connectivity', () => {
  it('uses the Admin Console test-call route without sending credentials', async () => {
    setLensApiScope('platform')
    vi.mocked(api).mockResolvedValue({ ok: true })

    await testSavedLensModel('model-uuid')

    expect(api).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/models/model-uuid/test-call',
      expect.objectContaining({
        method: 'POST',
        body: '{}',
      }),
    )
  })
})

describe('Copilot shared Q&A adapter', () => {
  it('requests a specific answer through the owning Chat', async () => {
    vi.mocked(api).mockResolvedValue({ shareable: false, share: null })
    const runUuid = '56ed8b87-b754-45d1-aaaf-e9134d52b756'
    await fetchCopilotShareCandidate(7, runUuid)
    expect(api).toHaveBeenCalledWith(
      `/api/v1/lens/copilot/sessions/7/share/?run_uuid=${runUuid}`,
      expect.objectContaining({ headers: expect.any(Object) }),
    )
  })
  it('loads and creates shares through the owning HFL session', async () => {
    vi.mocked(api)
      .mockResolvedValueOnce({
        shareable: true,
        question: 'Question',
        answer: 'Answer',
        share: null,
      })
      .mockResolvedValueOnce({
        uuid: 'a05bce34-1199-4a5e-8917-d61e541ca71b',
        token: 'share-token',
        run_uuid: '56ed8b87-b754-45d1-aaaf-e9134d52b756',
        title: 'Shared answer',
        share_path: '/insight/copilot/shared?access=signed',
      })

    await fetchCopilotShareCandidate(7)
    await createCopilotShare(7, 'Shared answer', '56ed8b87-b754-45d1-aaaf-e9134d52b756')

    expect(api).toHaveBeenNthCalledWith(
      1,
      '/api/v1/lens/copilot/sessions/7/share/',
      expect.objectContaining({ headers: expect.any(Object) }),
    )
    expect(api).toHaveBeenNthCalledWith(
      2,
      '/api/v1/lens/copilot/sessions/7/share/',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ title: 'Shared answer', run_uuid: '56ed8b87-b754-45d1-aaaf-e9134d52b756' }),
      }),
    )
  })

  it('keeps the signed organization access token on the HFL proxy', async () => {
    vi.mocked(api).mockResolvedValue({
      token: 'source-lens-token',
      question: 'Question',
      answer: 'Answer',
    })

    await fetchSharedCopilotQA('hfl-signed-access')

    expect(api).toHaveBeenCalledWith(
      '/api/v1/lens/copilot/shared-qa/?access=hfl-signed-access',
      expect.objectContaining({ headers: expect.any(Object) }),
    )
  })
})

describe('AI model role defaults', () => {
  it('updates the tenant Agent default through org settings', async () => {
    vi.mocked(api).mockResolvedValue({
      default_agent_model_ref: 'agent-uuid',
      default_multimodal_model_ref: null,
    })

    await setLensDefaultAgentModel('agent-uuid')

    expect(api).toHaveBeenCalledWith(
      '/api/v1/lens/settings/',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ default_agent_model_ref: 'agent-uuid' }),
      }),
    )
  })

  it('updates the platform multimodal default through Admin Console settings', async () => {
    setLensApiScope('platform')
    vi.mocked(api).mockResolvedValue({
      default_agent_model_ref: null,
      default_multimodal_model_ref: 'multimodal-uuid',
    })

    await setLensDefaultMultimodalModel('multimodal-uuid')

    expect(api).toHaveBeenCalledWith(
      '/api/v1/platform-ops/lens/settings',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({
          default_multimodal_model_ref: 'multimodal-uuid',
        }),
      }),
    )
  })
})

describe('knowledge source ingest policy', () => {
  it.each([
    ['create', () => createKnowledgeSource({
      name: 'Documents',
      gateway: 42,
      source_path: '/documents',
      ingest_policy: ingestPolicy,
    })],
    ['patch', () => patchKnowledgeSource(7, { ingest_policy: ingestPolicy })],
  ])('keeps model references out of %s requests', async (_operation, request) => {
    vi.mocked(api).mockResolvedValue({ id: 7 })

    await request()

    const options = vi.mocked(api).mock.calls[0]?.[1]
    const body = JSON.parse(String(options?.body))
    expect(body.ingest_policy).not.toHaveProperty('document_model_ref')
    expect(body.ingest_policy).not.toHaveProperty('vision_model_ref')
    expect(body.ingest_policy.document).toBe(true)
    expect(ingestPolicy.document_model_ref).toBe('document-model')
    expect(ingestPolicy.vision_model_ref).toBe('vision-model')
  })
})
