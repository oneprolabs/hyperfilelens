import type { BackupSelectableSource, BackupSelectableRuntimeSnapshot } from '../../lib/sourceApi'
import type { BackupSourceSnapshot } from '../../lib/protectionBackupConfigApi'

const fixtureDate = '2026-11-01T18:00:00Z'
const sources: BackupSelectableSource[] = ['documents', 'workstation'].map((name, index) => {
  const id = index + 1
  const path = `/srv/${name}`
  const snapshot: BackupSelectableRuntimeSnapshot & Pick<BackupSourceSnapshot, 'directories'> = {
    id, snapshot_uid: `preview-snapshot-${id}`, source_type: 'agent', source_ref_id: id,
    backup_config_id: id, repository_id: 1, task_id: id, task_uuid: `preview-task-${id}`,
    trigger_type: 'manual', status: 'available', created_at: fixtureDate, finished_at: fixtureDate,
    directory_count: 1, successful_directory_count: 1, failed_directory_count: 0,
    kopia_snapshot_count: 1, total_size_bytes: 1024000, file_count: 10, dir_count: 1, recoverable: true,
    directories: [{
      id, backup_config_dir_id: id, source_path: path, path_type: 'directory', display_name: name,
      repository_id: 1, status: 'available', created_at: fixtureDate, size_bytes: 1024000, file_count: 10,
      dir_count: 1, kopia_snapshot_id: `preview-directory-${id}`,
    }],
  }
  return {
    id: `agent:${id}`, kind: 'agent', type: 'host', ref_id: id, name, hostname: name, node_name: name,
    node_ip: `192.0.2.${id}`, status: 'active', availability: 'online', platform: 'linux', pipeline_step: 3,
    backup_configs: {
      count: 1, ids: [id],
      configs: [{
        id, name, remark: '', source_type: 'agent', source_ref_id: id, repository_id: 1,
        repository_endpoint_type: 'external', backup_policy_id: null, file_filter_rule_id: null,
        compression_level: 'balanced', status: 'active', directory_count: 1,
        directories: [{ id, path, path_type: 'directory', display_name: name, estimated_size_bytes: 1024000, sort_order: 0 }],
        recovery_plan_enabled: false, recovery_plans: [], created_at: fixtureDate, updated_at: fixtureDate,
      }],
      repos_preview: [{
        id: 'repo:1', config_id: id, repository_id: 1, name: 'Managed Storage', repo_type: 's3',
        location: 's3://preview-backups', status: 'available', health: 'healthy',
        used_bytes: 2048000, capacity_bytes: 10240000000, last_checked_at: fixtureDate,
      }],
    },
    runtime: { latest_snapshot: snapshot, latest_restorable_snapshot: snapshot, has_restorable_snapshot: true, restorable_snapshot_count: 1 },
  }
})

export function createRecoveryPreviewFetch(hasBackups: boolean, canRestore: boolean, organizationKey: () => string): typeof fetch {
  return async (input, init) => {
    init?.signal?.throwIfAborted()
    const requestUrl = typeof input === 'string' || input instanceof URL ? input : input.url
    const url = new URL(requestUrl, 'https://preview.invalid')
    const path = url.pathname.replace(/\/$/, '')
    const method = (init?.method ?? 'GET').toUpperCase()
    const selectedSources = hasBackups ? sources : []
    if (method === 'POST' && path === '/api/v1/iam/resource-capabilities') {
      const { resources } = JSON.parse(String(init?.body ?? '{}')) as {
        resources?: Array<{ resource_type: string; resource_id: number | string }>
      }
      return Response.json({ organization_key: organizationKey(), create: {}, resources: resources?.map(resource => ({
        ...resource, view: true, browse_data: true, run_restore: canRestore && resource.resource_type === 'backup_config',
      })) ?? [] })
    }
    if (method !== 'GET' && method !== 'HEAD') return Response.json({ detail: 'Preview only' }, { status: 405 })
    if (path === '/api/v1/source/backup-selectable') {
      const step = url.searchParams.get('step')
      const ids = url.searchParams.get('ids')?.split(',')
      const search = url.searchParams.get('search')?.trim().toLowerCase()
      const rows = step && step !== '3' ? [] : selectedSources.filter(row =>
        (!ids || ids.includes(row.id)) && (!search || [row.name, row.hostname, row.node_ip].some(value => value.includes(search))),
      )
      const size = Number(url.searchParams.get('page_size')) || 10
      const offset = ((Number(url.searchParams.get('page')) || 1) - 1) * size
      return Response.json({ count: rows.length, results: rows.slice(offset, offset + size) })
    }
    if (path === '/api/v1/protection/backup-source-snapshots') {
      const sourceId = url.searchParams.get('source_ref_id')
      const results = selectedSources.filter(source => !sourceId || String(source.ref_id) === sourceId)
        .map(source => source.runtime?.latest_snapshot)
      return Response.json({ count: results.length, results })
    }
    if (path === '/api/v1/meta/deploy-profile') return Response.json({ edition: 'community', site_role: 'tenant' })
    if (path === '/api/v1/storage/repositories/1') {
      return Response.json({
        id: 1, name: 'Managed Storage', repo_type: 's3', status: 'available', health: 'healthy',
        config: { bucket: 'preview-backups' },
      })
    }
    return Response.json({ count: 0, results: [] })
  }
}
