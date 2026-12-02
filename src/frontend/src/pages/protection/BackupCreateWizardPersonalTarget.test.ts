// @vitest-environment jsdom
import { computed, ref } from 'vue'
import { ScriptTarget, transpile } from 'typescript'
import { describe, expect, it, vi } from 'vitest'
import editor from './BackupCreateWizard.vue?raw'

function extract(start: string, end: string) {
  const from = editor.indexOf(start)
  const to = editor.indexOf(end, from + start.length)
  expect(from).toBeGreaterThan(-1)
  expect(to).toBeGreaterThan(from)
  return transpile(editor.slice(from, to), { target: ScriptTarget.ES2022 })
}

function setup() {
  const allowed = ref(true)
  const target = ref<Record<string, { id: string; health?: string; distinct?: boolean }>>({
    'agent:1': { id: '42', health: 'online' },
  })
  const assignments = ref<Record<string, string>>({})
  const endpoints = ref<Record<string, string>>({})
  const groups = ref([
    { key: 'a', sourceId: 'agent:1', compatible: true },
    { key: 'b', sourceId: 'agent:2', compatible: false },
  ])
  const touched = new Set<string>()
  const fill = new Function(
    'canPrefillPersonalTarget', 'personalDefaultTargets', 'isSelectableTarget', 'targetHasDistinctEndpoints',
    'sourceTargetMap', 'sourceEndpointTypeMap', 'wizardSourceGroups', 'personalTargetTouchedGroups',
    'targetIncompatibilityReasonForGroup',
    extract('function prefillPersonalTarget()', 'async function loadPersonalDefaultTargets(') + '\nreturn prefillPersonalTarget;',
  )(allowed, target, (row: { health: string }) => row.health === 'online',
    (row: { distinct: boolean }) => row.distinct, assignments, endpoints, groups, touched,
    (_target: unknown, group: { compatible: boolean }) => group.compatible ? null : 'incompatible')
  return { allowed, target, assignments, endpoints, groups, touched, fill }
}

describe('Personal backup target prefill', () => {
  it('requests new or authorized edit choices without sending a user-selected owner', () => {
    const personal = ref(true)
    const editing = ref(false)
    const mode = ref('single')
    const active = ref<{ backupConfigId?: number; sourceId: string } | null>({ backupConfigId: 8, sourceId: 'agent:1' })
    const checked = ref([{ backupConfigId: 9, sourceId: 'agent:2' }, { backupConfigId: 8, sourceId: 'agent:1' }])
    const configs = ref([{ id: 8 }, { id: 9 }])
    const params = new Function(
      'personalRepositoryPresentation', 'isEditMode', 'targetAssignDialogMode',
      'activeTargetAssignGroup', 'checkedTargetGroups', 'editConfigs', 'wizardSourceGroups',
      extract('function wizardTargetSelectionParams()', 'function personalTargetChoiceKey(')
      + '\nreturn wizardTargetSelectionParams;',
    )(personal, editing, mode, active, checked, configs, checked)
    expect(params()).toEqual({ backup_target_selection: 'new', backup_source_ids: 'agent:1' })
    mode.value = 'batch'
    expect(params()).toEqual({ backup_target_selection: 'new', backup_source_ids: 'agent:1,agent:2' })
    mode.value = 'single'
    editing.value = true
    expect(params()).toEqual({ backup_target_selection: 'edit', backup_config_ids: '8' })
    mode.value = 'batch'
    expect(params()).toEqual({ backup_target_selection: 'edit', backup_config_ids: '8,9' })
    checked.value = []
    expect(params().backup_config_ids).toBe('8,9')
    personal.value = false
    expect(params()).toEqual({})
  })

  it('does not treat cached foreign targets as choices and retains saved historical bindings', () => {
    const options = [{ id: 'own' }, { id: 'foreign' }, { id: 'legacy' }]
    const personal = ref(true)
    const mode = ref('single')
    const group = ref({ backupConfigId: 8 })
    const editing = ref(true)
    const allowed = ref(new Set(['own']))
    const configs = ref([{ id: 8, repository_id: 'legacy' }])
    const checked = ref([group.value])
    const choose = new Function(
      'targetAssignDialogMode', 'targetOptionsForGroup', 'activeTargetAssignGroup',
      'targetOptionsForCheckedGroups', 'personalRepositoryPresentation', 'checkedTargetGroups',
      'personalTargetChoiceIds', 'isEditMode', 'personalDefaultTargets', 'editConfigs',
      extract('function targetOptionsForBatch()', 'function onTargetSearch(') + '\nreturn targetOptionsForBatch;',
    )(mode, () => options, group, () => options, personal, checked, allowed, editing, ref({}), configs)
    expect(choose().map((row: { id: string }) => row.id)).toEqual(['own', 'legacy'])
    mode.value = 'batch'
    checked.value.push({ backupConfigId: 9 })
    configs.value.push({ id: 9, repository_id: 'different' })
    expect(choose().map((row: { id: string }) => row.id)).toEqual(['own'])
    personal.value = false
    expect(choose()).toEqual(options)
  })

  it('limits the presentation to EE Personal and hides filters by capability, not repository counts', () => {
    const user = ref({ access_profile: { organization_mode: 'personal' } })
    const capability = vi.fn(() => false)
    const create = (ee: boolean) => new Function(
      'computed', '__HFL_EXTENSIONS_FRONTEND__', 'currentUser', 'organizationCapabilityAvailable',
      extract('const personalRepositoryPresentation = computed(', 'const personalTargetTouchedGroups')
      + '\nreturn { personalRepositoryPresentation, hidePersonalRepositoryTypeFilters };',
    )(computed, ee, user, capability)
    expect(create(false).personalRepositoryPresentation.value).toBe(false)
    const personal = create(true)
    expect(personal.personalRepositoryPresentation.value).toBe(true)
    expect(personal.hidePersonalRepositoryTypeFilters.value).toBe(true)
    user.value.access_profile.organization_mode = 'standard'
    expect(personal.personalRepositoryPresentation.value).toBe(false)
    expect(personal.hidePersonalRepositoryTypeFilters.value).toBe(false)
    user.value.access_profile.organization_mode = 'personal'
    capability.mockReturnValue(true)
    expect(create(true).hidePersonalRepositoryTypeFilters.value).toBe(false)
  })

  it('keeps Personal capacity summaries free of quota claims and preserves standard summaries', () => {
    const target = { usedBytes: 1024, capacityBytes: 0, usageKnown: true }
    const personal = ref(true)
    const t = vi.fn((_key: string, values?: { used: string; limit: string }) =>
      values ? `${values.used} used · ${values.limit}` : 'No configured limit')
    const label = new Function(
      'getRealTarget', 'sourceTargetMap', 'personalRepositoryPresentation', 'formatBytes', 't',
      extract('function targetCapacityLabel(', 'function nasModeLabel(') + '\nreturn targetCapacityLabel;',
    )(() => target, ref({ a: '42' }), personal, (value: number) => `${value} B`, t)
    expect(label({ key: 'a' })).toBe('1024 B')
    expect(t).not.toHaveBeenCalled()
    target.usageKnown = false
    expect(label({ key: 'a' })).toBe('—')
    personal.value = false
    expect(label({ key: 'a' })).toBe('1024 B used · No configured limit')
  })

  it('is restricted to EE Personal new configurations on the Target step', () => {
    const user = ref({ access_profile: { organization_mode: 'personal' } })
    const open = ref(true)
    const step = ref(2)
    const phase = ref('form')
    const edit = ref(false)
    const createGate = (ee: boolean) => new Function(
      'computed', '__HFL_EXTENSIONS_FRONTEND__', 'currentUser', 'createOpen', 'createStep', 'createPhase', 'hasEditRequest',
      extract('const canPrefillPersonalTarget = computed(', 'function prefillPersonalTarget()') + '\nreturn canPrefillPersonalTarget;',
    )(computed, ee, user, open, step, phase, edit)
    const gate = createGate(true)
    expect(gate.value).toBe(true)
    edit.value = true
    expect(gate.value).toBe(false)
    edit.value = false
    step.value = 3
    expect(gate.value).toBe(false)
    step.value = 2
    user.value.access_profile.organization_mode = 'standard'
    expect(gate.value).toBe(false)
    user.value.access_profile.organization_mode = 'personal'
    expect(createGate(false).value).toBe(false)
    open.value = false
    expect(gate.value).toBe(false)
  })

  it('fills only blank compatible groups and uses the existing endpoint default', () => {
    const s = setup()
    s.fill()
    expect(s.assignments.value).toEqual({ a: '42' })
    expect(s.endpoints.value).toEqual({ a: 'external' })
    s.assignments.value.a = ''
    s.fill()
    expect(s.assignments.value.a).toBe('')
    s.groups.value.push({ key: 'c', sourceId: 'agent:1', compatible: true })
    s.fill()
    expect(s.assignments.value.c).toBe('42')
  })

  it('prefills different owners sources independently without using the actors repository', () => {
    const s = setup()
    s.groups.value[1]!.compatible = true
    s.target.value['agent:2'] = { id: '43', health: 'online' }
    s.fill()
    expect(s.assignments.value).toEqual({ a: '42', b: '43' })
    expect(s.endpoints.value).toEqual({ a: 'external', b: 'external' })
  })

  it('preserves both existing assignments and manual choices made before the response', () => {
    const s = setup()
    s.assignments.value.a = '99'
    s.fill()
    expect(s.assignments.value.a).toBe('99')
    s.assignments.value.a = ''
    s.touched.add('a')
    s.fill()
    expect(s.assignments.value.a).toBe('')
    expect(editor).toContain('personalTargetTouchedGroups.add(groupKey)')
    expect(editor).toContain('personalTargetTouchedGroups.add(group.key)')
  })

  it('does not guess an endpoint or fill unavailable storage', () => {
    const s = setup()
    s.target.value['agent:1']!.distinct = true
    s.fill()
    expect(s.assignments.value).toEqual({})
    s.target.value = { 'agent:1': { id: '42', health: 'offline' } }
    s.fill()
    expect(s.assignments.value).toEqual({})
    s.target.value = {}
    s.fill()
    expect(s.assignments.value).toEqual({})
  })

  it('loads the exact candidate outside the list and ignores stale or failed detail requests', async () => {
    const s = setup()
    const user = ref({ id: 1 })
    const cache = ref<{ id: string }[]>([{ id: '99' }])
    let org = 'personal'
    let finish!: (value: unknown) => void
    let controller: AbortController | undefined
    const get = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const fill = vi.fn()
    const load = new Function(
      'targetRequests', 'personalDefaultTargets', 'canPrefillPersonalTarget', 'getEffectiveOrgKey',
      'currentUser', 'getStorageRepository', 'mapRepository', 'isSelectableTarget', 'realTargets', 'prefillPersonalTarget',
      'wizardSourceGroups',
      extract('async function loadPersonalDefaultTargets(', 'watch(wizardSourceGroups, prefillPersonalTarget)')
      + '\nreturn loadPersonalDefaultTargets;',
    )({
      abortScope: () => controller?.abort(),
      nextSignal: () => (controller = new AbortController()).signal,
      releaseSignal: vi.fn(),
    }, s.target, s.allowed, () => org, user, get,
    (row: { id: number }) => ({ id: String(row.id) }), () => true, cache, fill, s.groups)
    const first = load({ 'agent:1': 42, 'agent:2': 42 })
    finish({ id: 42 })
    await first
    expect(get.mock.calls[0]?.[0]).toBe(42)
    expect(get).toHaveBeenCalledOnce()
    expect(s.target.value).toEqual({ 'agent:1': { id: '42' }, 'agent:2': { id: '42' } })
    expect(cache.value).toEqual([{ id: '99' }, { id: '42' }])
    expect(fill).toHaveBeenCalledOnce()
    for (const change of [
      () => { user.value.id++ },
      () => { org = 'other' },
      () => { s.allowed.value = false },
      () => { s.groups.value[0]!.sourceId = 'agent:9' },
    ]) {
      s.allowed.value = true
      const pending = load({ 'agent:1': 43 })
      change()
      finish({ id: 43 })
      await pending
    }
    expect(fill).toHaveBeenCalledOnce()
    s.allowed.value = true
    get.mockRejectedValueOnce(new Error('unavailable'))
    await expect(load({ 'agent:1': 44 })).resolves.toBeUndefined()
    expect(s.target.value).toEqual({})
    expect(fill).toHaveBeenCalledOnce()
  })
})
