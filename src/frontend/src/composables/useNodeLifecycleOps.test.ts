// @vitest-environment jsdom

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { ElMessage } from 'element-plus'
import { fetchLifecycleWatch, previewNodeOperationsBatch, startNodeOperationsBatch } from '../lib/nodeApi'
import type { ApiNode } from '../types/node'
import { formatWorkloadBlockedMessage, useNodeLifecycleOps } from './useNodeLifecycleOps'

vi.mock('../lib/nodeApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/nodeApi')>()
  return {
    ...actual,
    fetchLifecycleWatch: vi.fn(),
    previewNodeOperationsBatch: vi.fn(),
    startNodeOperationsBatch: vi.fn(),
  }
})

describe('useNodeLifecycleOps batch start', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.sessionStorage.clear()
  })

  it('distinguishes AI engine work and verification from installation failure', () => {
    let lifecycleOps!: ReturnType<typeof useNodeLifecycleOps>
    const wrapper = mount(defineComponent({
      setup() {
        lifecycleOps = useNodeLifecycleOps({ role: 'gateway', t: vi.fn((key: string) => key) })
        return () => h('div')
      },
    }))
    const node: ApiNode = {
      id: 50, organization: 1, name: 'gateway', role: 'gateway', status: 'upgrading',
      is_deleted: false, ip_address: null,
      lifecycle: { kind: 'upgrade', state: 'upgrading', phase: 'sidecar_upgrade' },
    }
    expect(lifecycleOps.resolveDisplayStatus(node).labelKey).toBe('nodeLifecycle.state.upgrading_ai_engine')
    node.lifecycle = { ...node.lifecycle!, source_version: '0.3.24', target_version: '0.3.25' }
    expect(lifecycleOps.resolveVersionDisplay(node, '0.3.25')).toEqual({
      upgrading: true, versionLabel: '0.3.24', targetVersion: '0.3.25',
    })
    node.lifecycle = { kind: 'upgrade', state: 'verification_pending', verification_status: 'pending' }
    expect(lifecycleOps.resolveDisplayStatus(node).labelKey).toBe('nodeLifecycle.state.verification_pending')
    node.lifecycle = { kind: 'upgrade', state: 'failed', host_upgrade_status: 'success', verification_status: 'failed' }
    expect(lifecycleOps.resolveDisplayStatus(node).labelKey).toBe('nodeLifecycle.state.upgrade_verification_failed')
    node.lifecycle.host_upgrade_status = 'failed'
    expect(lifecycleOps.resolveDisplayStatus(node).labelKey).toBe('nodeLifecycle.state.upgrade_failed')
    wrapper.unmount()
  })

  it('does not report success when HTTP 202 contains per-node errors', async () => {
    const node = {
      id: 21,
      name: 'offline-proxy',
      role: 'proxy',
      status: 'offline',
    } as ApiNode
    vi.mocked(previewNodeOperationsBatch).mockResolvedValue({
      kind: 'remove',
      requested: 1,
      eligible: [{ node_id: node.id, name: node.name }],
      skipped_offline: [],
      skipped_workload: [],
      skipped_in_progress: [],
      skipped_not_upgradeable: [],
      skipped_proxy_bound: [],
      missing_node_ids: [],
      max_concurrent: 5,
    })
    vi.mocked(startNodeOperationsBatch).mockResolvedValue({
      kind: 'remove',
      requested: 1,
      eligible: [{ node_id: node.id, name: node.name }],
      skipped_offline: [],
      skipped_workload: [],
      skipped_in_progress: [],
      skipped_not_upgradeable: [],
      skipped_proxy_bound: [],
      missing_node_ids: [],
      max_concurrent: 5,
      started: [],
      queued: [],
      errors: [{
        node_id: node.id,
        code: 'node_offline',
        error: 'Node is offline. Strict Cleanup requires the Agent to be reachable.',
      }],
    })
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const errorMessage = vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
    const wrapper = mount(defineComponent({
      setup() {
        lifecycle = useNodeLifecycleOps({
          role: 'proxy',
          t: ((key: string, args?: Record<string, unknown>) =>
            `${key}:${args?.name || ''}`) as never,
        })
        return () => h('div')
      },
    }))

    try {
      const started = await lifecycle.runBatch('remove', [node], { skipConfirm: true })

      expect(started).toBe(false)
      expect(lifecycle.lastStartErrors.value).toEqual([
        expect.objectContaining({ code: 'node_offline', node_id: node.id }),
      ])
      expect(errorMessage).toHaveBeenCalledWith(expect.objectContaining({
        message: `nodeLifecycle.batchStartFailed:${node.name}`,
      }))
    } finally {
      errorMessage.mockRestore()
      wrapper.unmount()
    }
  })

  it('keeps preview-blocked nodes as batch errors when eligible nodes start', async () => {
    const startedNode = {
      id: 31,
      name: 'ready-proxy',
      role: 'proxy',
      status: 'online',
    } as ApiNode
    const blockedNode = {
      id: 32,
      name: 'busy-proxy',
      role: 'proxy',
      status: 'online',
    } as ApiNode
    vi.mocked(previewNodeOperationsBatch).mockResolvedValue({
      kind: 'remove',
      requested: 2,
      eligible: [{ node_id: startedNode.id, name: startedNode.name }],
      skipped_offline: [],
      skipped_workload: [{
        node_id: blockedNode.id,
        name: blockedNode.name,
        reason: 'node_workload_active',
      }],
      skipped_in_progress: [],
      skipped_not_upgradeable: [],
      skipped_proxy_bound: [],
      missing_node_ids: [],
      max_concurrent: 5,
    })
    vi.mocked(startNodeOperationsBatch).mockResolvedValue({
      kind: 'remove',
      requested: 1,
      eligible: [{ node_id: startedNode.id, name: startedNode.name }],
      skipped_offline: [],
      skipped_workload: [],
      skipped_in_progress: [],
      skipped_not_upgradeable: [],
      skipped_proxy_bound: [],
      missing_node_ids: [],
      max_concurrent: 5,
      started: [{
        operation_id: 'offline-remove:31',
        task_id: null,
        node_id: startedNode.id,
        kind: 'remove',
        state: 'completed',
        purged: true,
      }],
      queued: [],
      errors: [],
    })
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const errorMessage = vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
    const wrapper = mount(defineComponent({
      setup() {
        lifecycle = useNodeLifecycleOps({
          role: 'proxy',
          t: ((key: string) => key) as never,
        })
        return () => h('div')
      },
    }))

    try {
      const succeeded = await lifecycle.runBatch(
        'remove',
        [startedNode, blockedNode],
        { skipConfirm: true, force: true },
      )

      expect(succeeded).toBe(false)
      expect(lifecycle.lastStartErrors.value).toEqual([
        expect.objectContaining({
          code: 'node_workload_active',
          node_id: blockedNode.id,
        }),
      ])
      expect(lifecycle.completed.value).toEqual([
        expect.objectContaining({ nodeId: startedNode.id }),
      ])
      expect(errorMessage).not.toHaveBeenCalled()
    } finally {
      errorMessage.mockRestore()
      wrapper.unmount()
    }
  })

  it('explains an offline-only upgrade preview after connectivity becomes stale', async () => {
    const node = {
      id: 33,
      organization: 1,
      name: 'stale-source',
      role: 'agent',
      status: 'active',
      availability: 'online',
      routable: true,
    } as ApiNode
    vi.mocked(previewNodeOperationsBatch).mockResolvedValue({
      kind: 'upgrade',
      requested: 1,
      eligible: [],
      skipped_offline: [{ node_id: node.id, name: node.name, reason: 'offline' }],
      skipped_workload: [],
      skipped_in_progress: [],
      skipped_not_upgradeable: [],
      skipped_proxy_bound: [],
      missing_node_ids: [],
      max_concurrent: 5,
    })
    const warning = vi.spyOn(ElMessage, 'warning').mockImplementation(() => undefined as never)
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const wrapper = mount(defineComponent({
      setup() {
        lifecycle = useNodeLifecycleOps({
          role: 'agent',
          t: ((key: string) => key) as never,
        })
        return () => h('div')
      },
    }))

    try {
      await expect(lifecycle.runBatch('upgrade', [node])).resolves.toBe(false)
      expect(warning).toHaveBeenCalledWith(expect.objectContaining({
        message: 'nodeLifecycle.nothingEligibleOffline',
      }))
    } finally {
      warning.mockRestore()
      wrapper.unmount()
    }
  })

  it('reports a host that becomes offline after confirmation', async () => {
    const node = { id: 44, name: 'race-host', role: 'agent', availability: 'online', routable: true } as ApiNode
    vi.mocked(previewNodeOperationsBatch).mockResolvedValueOnce({
      kind: 'upgrade', requested: 1, eligible: [{ node_id: node.id, name: node.name }],
      skipped_offline: [], skipped_workload: [], skipped_in_progress: [], skipped_not_upgradeable: [], skipped_proxy_bound: [], missing_node_ids: [], max_concurrent: 5,
    })
    vi.mocked(startNodeOperationsBatch).mockResolvedValue({
      kind: 'upgrade', requested: 1, eligible: [], skipped_offline: [{ node_id: node.id, name: node.name, reason: 'offline' }], skipped_workload: [], skipped_in_progress: [], skipped_not_upgradeable: [], skipped_proxy_bound: [], missing_node_ids: [], max_concurrent: 5, started: [], queued: [], errors: [],
    })
    const warning = vi.spyOn(ElMessage, 'warning').mockImplementation(() => undefined as never)
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const wrapper = mount(defineComponent({ setup() { lifecycle = useNodeLifecycleOps({ role: 'agent', t: ((key: string) => key) as never }); return () => h('div') } }))
    try {
      await expect(lifecycle.runBatch('upgrade', [node], { skipConfirm: true })).resolves.toBe(false)
      expect(lifecycle.skipped.value).toEqual([expect.objectContaining({ nodeId: node.id, reason: 'offline' })])
      expect(warning).toHaveBeenCalledWith(expect.objectContaining({ message: 'nodeLifecycle.nothingEligibleOffline' }))
    } finally { warning.mockRestore(); wrapper.unmount() }
  })

  it('formats workload blockers according to their detailed dependency', () => {
    const translate = ((key: string) => key) as never
    const base = {
      id: 45,
      name: 'gateway',
      workload: { blocked: true, reasons: [] },
    } as ApiNode

    expect(formatWorkloadBlockedMessage(translate, {
      ...base,
      workload: {
        blocked: true,
        reasons: [{ code: 'knowledge_source_bound', task_uuid: 'knowledge_source:1', task_type: 'lens_knowledge_source', label: 'source' }],
      },
    })).toBe('nodeLifecycle.workloadBlockedKnowledgeSource')
    expect(formatWorkloadBlockedMessage(translate, {
      ...base,
      workload: {
        blocked: true,
        reasons: [{ code: 'workspace_cleanup_pending', task_uuid: 'workspace_binding:1', task_type: 'lens_workspace_binding', label: 'workspace' }],
      },
    })).toBe('nodeLifecycle.workloadBlockedWorkspace')
    expect(formatWorkloadBlockedMessage(translate, {
      ...base,
      workload: {
        blocked: true,
        reasons: [{ code: 'node_task_running', task_uuid: 'task:1', task_type: 'maintenance', label: 'maintenance' }],
      },
    })).toBe('nodeLifecycle.workloadBlockedNodeTask')
  })
})

describe('useNodeLifecycleOps remote upgrade eligibility', () => {
  function mountLifecycle() {
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const wrapper = mount(defineComponent({
      setup() {
        lifecycle = useNodeLifecycleOps({
          role: 'agent',
          t: ((key: string) => key) as never,
        })
        return () => h('div')
      },
    }))
    return { lifecycle, wrapper }
  }

  function node(overrides: Partial<ApiNode> = {}): ApiNode {
    return {
      id: 41,
      organization: 1,
      name: 'source-host',
      role: 'agent',
      status: 'active',
      availability: 'online',
      routable: true,
      version: '1.0.0',
      ...overrides,
    }
  }

  it('requires the node to be online and routable', () => {
    const { lifecycle, wrapper } = mountLifecycle()
    const versionEligible = vi.fn(() => true)

    try {
      expect(lifecycle.canUpgradeNode(node(), versionEligible)).toBe(true)
      expect(lifecycle.canUpgradeNode(node({ availability: 'offline' }), versionEligible)).toBe(false)
      expect(lifecycle.canUpgradeNode(node({ routable: false }), versionEligible)).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('still rejects busy, workload-blocked, and version-ineligible nodes', () => {
    const { lifecycle, wrapper } = mountLifecycle()

    try {
      expect(lifecycle.canUpgradeNode(node({
        lifecycle: { kind: 'upgrade', state: 'upgrading' },
      }), () => true)).toBe(false)
      expect(lifecycle.canUpgradeNode(node({
        workload: { blocked: true, reasons: [] },
      }), () => true)).toBe(false)
      expect(lifecycle.canUpgradeNode(node(), () => false)).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })
})

describe('useNodeLifecycleOps persisted queue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.sessionStorage.clear()
  })

  function mountLifecycle(
    translate = (key: string, args?: Record<string, unknown>) =>
      args?.error ? `${key}:${args.error}` : key,
  ) {
    let lifecycle!: ReturnType<typeof useNodeLifecycleOps>
    const wrapper = mount(defineComponent({
      setup() {
        lifecycle = useNodeLifecycleOps({
          role: 'agent',
          t: translate as never,
        })
        return () => h('div')
      },
    }))
    return { lifecycle, wrapper }
  }

  it('uses localized retry guidance when a polled upgrade times out', async () => {
    window.sessionStorage.setItem('hfl-node-lifecycle-queue', JSON.stringify({
      batchId: 'batch-timeout',
      kind: 'upgrade',
      role: 'agent',
      scope: 'tenant',
      maxConcurrent: 5,
      savedAt: Date.now(),
      running: [{ nodeId: 1, name: 'source-host', kind: 'upgrade', state: 'upgrading' }],
      queued: [],
    }))
    vi.mocked(fetchLifecycleWatch).mockResolvedValue([{
      id: 1,
      status: 'upgrade_failed',
      availability: 'online',
      routable: true,
      version: '0.3.16',
      lifecycle: {
        kind: 'upgrade',
        state: 'failed',
        failure_code: 'AGENT_UPGRADE_PROGRESS_TIMEOUT',
        error: 'watchdog timeout (no progress)',
      },
    }])
    const errorMessage = vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
    const { lifecycle, wrapper } = mountLifecycle()

    try {
      lifecycle.restorePersisted()
      await flushPromises()

      expect(lifecycle.failed.value).toEqual([
        expect.objectContaining({ failureCode: 'AGENT_UPGRADE_PROGRESS_TIMEOUT' }),
      ])
      expect(errorMessage).toHaveBeenCalledExactlyOnceWith(
        'nodeLifecycle.upgradeFailedNoIp:nodeUpgradeProgress.progressTimeout',
      )
      expect(lifecycle.running.value).toEqual([])
    } finally {
      errorMessage.mockRestore()
      wrapper.unmount()
    }
  })

  it('clears a restored restarting upgrade when the server reports completion', async () => {
    window.sessionStorage.setItem('hfl-node-lifecycle-queue', JSON.stringify({
      batchId: 'batch-1',
      kind: 'upgrade',
      role: 'agent',
      scope: 'tenant',
      maxConcurrent: 5,
      savedAt: Date.now(),
      running: [{
        nodeId: 1,
        name: 'hfl-agent3--1',
        kind: 'upgrade',
        state: 'restarting',
        targetVersion: '1.0.1',
        taskId: 'task-1',
      }],
      queued: [],
    }))
    vi.mocked(fetchLifecycleWatch).mockResolvedValue([{
      id: 1,
      status: 'active',
      availability: 'online',
      routable: true,
      version: '1.0.1',
      lifecycle: null,
    }])
    const { lifecycle, wrapper } = mountLifecycle()

    try {
      lifecycle.restorePersisted()
      await Promise.resolve()
      await nextTick()

      expect(lifecycle.running.value).toEqual([])
      expect(lifecycle.activeKind.value).toBeNull()
      expect(window.sessionStorage.getItem('hfl-node-lifecycle-queue')).toBeNull()
      expect(lifecycle.resolveDisplayStatus({
        id: 1,
        organization: 1,
        name: 'hfl-agent3--1',
        role: 'agent',
        status: 'active',
        availability: 'online',
        routable: true,
        version: '1.0.1',
        lifecycle: null,
      }).labelKey).toBe('nodeLifecycle.state.active')
    } finally {
      wrapper.unmount()
    }
  })

  it('drops an expired persisted queue before polling the server', () => {
    window.sessionStorage.setItem('hfl-node-lifecycle-queue', JSON.stringify({
      batchId: 'batch-1',
      kind: 'upgrade',
      role: 'agent',
      scope: 'tenant',
      maxConcurrent: 5,
      savedAt: Date.now() - 30 * 60 * 1000 - 1,
      running: [],
      queued: [{ nodeId: 1, name: 'queued-agent', kind: 'upgrade', state: 'queued' }],
    }))
    const { lifecycle, wrapper } = mountLifecycle()

    try {
      lifecycle.restorePersisted()

      expect(lifecycle.queued.value).toEqual([])
      expect(fetchLifecycleWatch).not.toHaveBeenCalled()
      expect(window.sessionStorage.getItem('hfl-node-lifecycle-queue')).toBeNull()
    } finally {
      wrapper.unmount()
    }
  })

  it('presents verification pending as an in-progress upgrade', () => {
    const { lifecycle, wrapper } = mountLifecycle()

    try {
      const display = lifecycle.resolveDisplayStatus({
        id: 1,
        organization: 1,
        name: 'gateway-1',
        role: 'agent',
        status: 'active',
        availability: 'online',
        version: '1.0.0',
        lifecycle: {
          kind: 'upgrade',
          state: 'verification_pending',
          target_version: '1.0.1',
        },
      })

      expect(display.labelKey).toBe('nodeLifecycle.state.upgrading')
      expect(display.tagType).toBe('info')
      expect(display.spinning).toBe(true)
    } finally {
      wrapper.unmount()
    }
  })
})
