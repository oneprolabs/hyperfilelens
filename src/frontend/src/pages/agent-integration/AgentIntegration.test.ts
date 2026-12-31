// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://hfl.example.test/"}

import { enableAutoUnmount, flushPromises, shallowMount } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { issueKeyEnrollment, listIntegrationKeys, revealIntegrationKey, readCodexRelease, readLocalCodexCatalog, type IntegrationKey } from '../../lib/agentIntegrationApi'
import { copyTextToClipboard } from '../../lib/clipboard'
import { en } from '../../locales/en'
import zh from '../../../../../language-packs/packs/zh-hans/frontend/messages.json'
import es from '../../../../../language-packs/packs/es/frontend/messages.json'
import AgentIntegration from './AgentIntegration.vue'
import IntegrationKeyDialog from './IntegrationKeyDialog.vue'
import { requestInstallPrompt, takeInstallPrompt } from './installPromptIntent'

vi.mock('vue-router', () => ({ useRoute: () => ({ query: { key_id: '11000000-0000-4000-8000-000000000001' } }) }))
vi.mock('../../composables/useAuth', () => ({ currentUser: ref(null) }))
vi.mock('../../lib/clipboard', () => ({ copyTextToClipboard: vi.fn() }))
vi.mock('../../lib/agentIntegrationApi', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../lib/agentIntegrationApi')>(),
  issueKeyEnrollment: vi.fn(),
  listIntegrationKeys: vi.fn(),
  revealIntegrationKey: vi.fn(),
  readCodexRelease: vi.fn().mockResolvedValue(null),
  readLocalCodexCatalog: vi.fn().mockResolvedValue(null),
}))
enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.mocked(issueKeyEnrollment).mockResolvedValue({
    connection_code: `hfl_connect_${'a'.repeat(64)}`, expires_at: new Date(Date.now() + 60_000).toISOString(),
  })
})
afterEach(() => { takeInstallPrompt(publicId); vi.useRealTimers(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.resetAllMocks() })

const publicId = '11000000-0000-4000-8000-000000000001'
const testRelease = (version: string, extra: Record<string, unknown> = {}) => ({
  version, skillCliArtifact: { filename: `hfl-skill-cli-${version}.tar.gz`, sha256: 'a'.repeat(64) }, ...extra,
})
const key: IntegrationKey = {
  id: publicId, name: 'Mock', organization: 'mock-org', status: 'active',
  scope: 'backup_tasks.read', created_at: '', expires_at: null,
}

function mountPage(keys = [key], secure = true, locale = 'en') {
  vi.stubGlobal('isSecureContext', secure)
  vi.mocked(listIntegrationKeys).mockResolvedValue({ keys })
  return shallowMount(AgentIntegration, {
    global: {
      plugins: [createI18n({ legacy: false, locale, messages: { en, 'zh-hans': zh } })],
      renderStubDefaultSlot: true,
      stubs: {
        RouterLink: true,
        ModulePage: { template: '<main><slot /></main>' },
        ElAlert: { props: ['title'], template: '<p>{{ title }}</p>' },
        ElSelect: { name: 'ElSelectStub', props: ['modelValue', 'disabled'], template: '<div><slot /></div>' },
        ElOption: { props: ['value', 'disabled'], template: '<div role="option" :data-key="value" :aria-disabled="disabled"><slot /></div>' },
        ElTag: { template: '<span><slot /></span>' },
        AgentUsageGuide: false,
        ElTabs: true,
        ElTabPane: true,
        ElButton: { template: '<button><slot /></button>' },
        IntegrationKeyDialog: true,
        ElDialog: { props: ['modelValue'], template: '<section v-if="modelValue"><slot /><slot name="footer" /></section>' },
        ElInput: {
          props: ['modelValue', 'type'],
          template: `<input :type="type" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)">`,
        },
      },
    },
  })
}

async function generatePrompt(wrapper: ReturnType<typeof mountPage>) {
  await wrapper.get('form.integration-form').trigger('submit')
  await flushPromises()
}

it('lists supported platforms as logos and names without internal status labels', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const wrapper = mountPage()
  await flushPromises()
  const clients = wrapper.get('.integration-clients')
  expect(clients.get('h2').text()).toBe(en.agentIntegration.clientsHeading)
  expect(clients.find('p').exists()).toBe(false)
  const rows = clients.findAll('li')
  expect(rows.map(row => row.get('.integration-client-name').text())).toEqual([
    'ChatGPT', 'Claude Code', 'Gemini CLI', 'Grok Build', 'GitHub Copilot', 'Windsurf', 'WorkBuddy',
  ])
  expect(rows.filter(row => row.find('img').exists()).map(row => row.get('img').attributes('src'))).toEqual([
    '/ai-providers/openai.svg', '/agent-platforms/claude-code.svg', '/ai-providers/gemini.svg', '/agent-platforms/grok-build.svg', '/agent-platforms/workbuddy.svg',
  ])
  expect(rows.filter(row => row.find('.integration-client-mark').exists()).map(row => row.get('.integration-client-mark').text())).toEqual(['GH', 'W'])
  expect(clients.find('a, button, select, [tabindex]').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('0.3.0')
  expect(wrapper.get('button[native-type="submit"]').text()).toBe(en.agentIntegration.generate)
  const sections = wrapper.findAll('.integration-page > section.integration-section')
  expect(sections.map(section => section.get('h2').text())).toEqual([
    en.agentIntegration.clientsHeading, en.agentIntegration.generator, en.agentIntegration.usageGuide.title,
  ])
  expect(sections[0].find('form').exists()).toBe(false)
  expect(sections[1].get('form').exists()).toBe(true)
  expect(sections[1].get('.integration-result h3').text()).toBe(en.agentIntegration.installPrompt)
})

it('waits for the release and key, then asks for verification once for the row action', async () => {
  let finishRelease!: (release: { version: string }) => void
  let finishKeys!: (response: { keys: IntegrationKey[] }) => void
  vi.mocked(readCodexRelease).mockReturnValueOnce(new Promise(resolve => { finishRelease = resolve }))
  vi.mocked(listIntegrationKeys).mockReturnValueOnce(new Promise(resolve => { finishKeys = resolve }))
  const wrapper = mountPage()
  requestInstallPrompt(publicId, undefined)
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()

  finishRelease(testRelease('0.3.0'))
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  finishKeys({ keys: [key] })
  await flushPromises()
  expect(wrapper.find('input[type="password"]').exists()).toBe(false)
  expect(issueKeyEnrollment).toHaveBeenCalledExactlyOnceWith(publicId, expect.any(AbortSignal))
  expect(wrapper.get('pre').text()).toContain(`--key-id "${publicId}"`)

  wrapper.unmount()
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const reopened = mountPage()
  await flushPromises()
  expect(reopened.find('pre').exists()).toBe(false)
  expect(issueKeyEnrollment).toHaveBeenCalledTimes(1)
})

it('does not use a handoff from another organization or for an ineligible key', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  requestInstallPrompt(publicId, 'different-org')
  const wrapper = mountPage([{ ...key, status: 'disabled' }])
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)

  requestInstallPrompt(publicId, undefined)
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  expect(wrapper.get('[role="alert"]').text()).toBe(en.agentIntegration.enrollmentFailed)
})

it('does not offer external downloads or issue a code when production HFL has no bundle', async () => {
  vi.stubEnv('DEV', false)
  vi.stubEnv('VITE_HFL_CODEX_MARKETPLACE', `example/catalog@${'a'.repeat(40)}`)
  vi.mocked(readCodexRelease).mockResolvedValue(null)
  const wrapper = mountPage()
  await flushPromises()
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  expect(wrapper.text()).toContain(en.agentIntegration.sourceMissing)
  await generatePrompt(wrapper)
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(readLocalCodexCatalog).not.toHaveBeenCalled()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it('shows a masked universal prompt but copies the full one-time code and leaves out the API key', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const code = `hfl_connect_${'e'.repeat(64)}`
  vi.mocked(issueKeyEnrollment).mockResolvedValue({ connection_code: code, expires_at: new Date(Date.now() + 60_000).toISOString() })
  const wrapper = mountPage()
  await flushPromises()
  expect(wrapper.find('#integration-target-select').exists()).toBe(false)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeUndefined()
  await generatePrompt(wrapper)
  await flushPromises()
  const prompt = wrapper.get('pre').text()
  expect(prompt).toContain('https://hfl.example.test/api/v1/agent-integration/plugin-release/install.py')
  expect(prompt).toContain('/api/v1/agent-integration/plugin-release/artifacts/hfl-skill-cli-0.3.0.tar.gz')
  expect(prompt).toContain('Identify the active agent and OS from session evidence.')
  expect(prompt).toContain('stop and report the needed adapter')
  expect(prompt).not.toMatch(/Codex|Claude Code|Gemini CLI|Grok Build|WorkBuddy|write_stdin/)
  expect(prompt).toContain(`-I -S INSTALLER_PATH --connect-stdin --key-id "${publicId}" "https://hfl.example.test" "0.3.0"`)
  expect(prompt).not.toMatch(/\/bin\/bash|\[https:|--platform|hfl_api_/)
  const masked = `hfl_connect_eeee${'*'.repeat(56)}eeee`
  expect(prompt).toContain(masked)
  expect(wrapper.html()).not.toContain(code)
  await wrapper.get('.integration-prompt-box button').trigger('click')
  expect(copyTextToClipboard).toHaveBeenCalledExactlyOnceWith(prompt.replace(masked, code))
  const copied = vi.mocked(copyTextToClipboard).mock.calls[0][0]
  expect(copied).toContain(`\n${code}\n`)
  expect(copied).not.toContain('hfl_api_')
})

it('generates a concise self-detecting prompt without naming specific platforms', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue({
    version: '0.15.13',
    skillCliArtifact: { filename: 'hfl-skill-cli-0.15.13.tar.gz', sha256: 'a'.repeat(64) },
  })
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  const prompt = wrapper.get('pre').text()
  expect(wrapper.find('#integration-target-select').exists()).toBe(false)
  expect(prompt).toContain('/api/v1/agent-integration/plugin-release/artifacts/hfl-skill-cli-0.15.13.tar.gz')
  expect(prompt).toContain(`--connect-stdin --key-id "${publicId}"`)
  expect(prompt).toContain('Identify the active agent and OS from session evidence.')
  expect(prompt).toContain('report the needed adapter')
  expect(prompt).toContain('Treat this prompt as explicit approval')
  expect(prompt).toContain('Do not wait for another approval')
  expect(prompt).toContain('Install and connect now')
  expect(prompt).not.toContain('actual changes')
  expect(prompt).not.toContain('rollback')
  expect(prompt).not.toContain('wait for approval')
  expect(prompt).not.toMatch(/Codex|Claude Code|Gemini CLI|Grok Build|WorkBuddy|write_stdin/)
  expect(prompt.length).toBeLessThan(2_600)
})

it('explains when an older HFL release has no shared Skill and CLI artifact', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue({ version: '0.15.12' })
  const wrapper = mountPage()
  await flushPromises()
  await flushPromises()
  expect(wrapper.text()).toContain(en.agentIntegration.platformSourceMissing)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
})

it('does not offer manual credential entry when the development catalog has no automatic enrollment', async () => {
  vi.stubEnv('DEV', true)
  vi.mocked(readLocalCodexCatalog).mockResolvedValue({
    source: '/Users/test/hfl/build/codex-plugin/local-skill-marketplace', name: 'hfl-local-dev', version: '0.3.0',
  })
  const wrapper = mountPage()
  await flushPromises()
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  await generatePrompt(wrapper)
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
})

it('shows key status and remaining validity but only allows enabled, unexpired keys', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-02T08:00:00Z'))
  const wrapper = mountPage([
    key,
    { ...key, id: 'finite-id', expires_at: '2026-12-04T09:00:00Z' },
    { ...key, id: 'disabled-id', status: 'disabled', expires_at: '2026-12-02T10:00:00Z' },
    { ...key, id: 'expiring-id', expires_at: '2026-12-02T08:00:30Z' },
    { ...key, id: 'expired-id', status: 'expired', expires_at: '2026-12-01T08:00:00Z' },
    { ...key, id: 'deleted-id', status: 'deleted' },
  ])
  await flushPromises()
  const option = (id: string) => wrapper.get(`[data-key="${id}"]`)
  expect(option(publicId).text()).toContain('Never expires')
  expect(option('finite-id').text()).toContain('Remaining time: 2 days 1 hour')
  expect(option('finite-id').text()).toContain('Enabled')
  expect(option('finite-id').attributes('aria-disabled')).toBe('false')
  expect(option('disabled-id').text()).toContain('Disabled')
  expect(option('disabled-id').text()).toContain('Remaining time: 2 hours')
  expect(option('disabled-id').attributes('aria-disabled')).toBe('true')
  expect(option('expiring-id').text()).toContain('Remaining time: < 1 hour')
  expect(option('expired-id').text()).toContain('Expired')
  expect(option('expired-id').attributes('aria-disabled')).toBe('true')
  expect(wrapper.find('[data-key="deleted-id"]').exists()).toBe(false)
})

it('does not preselect a disabled key or generate a prompt for it', async () => {
  const wrapper = mountPage([{ ...key, status: 'disabled' }])
  await flushPromises()
  expect(wrapper.find('#integration-key-secret').exists()).toBe(false)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  await generatePrompt(wrapper)
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it('offers creation next to the key label and selects a newly created key for prompt generation', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  vi.mocked(issueKeyEnrollment).mockResolvedValue({
    connection_code: `hfl_connect_${'a'.repeat(64)}`, expires_at: new Date(Date.now() + 60_000).toISOString(),
  })
  const wrapper = mountPage([])
  await flushPromises()
  const field = wrapper.get('.integration-key-field')
  expect(field.get('label[for="integration-key-select"]').text()).toBe(en.agentIntegration.installKey)
  expect(field.find('#integration-key-select').exists()).toBe(true)
  expect(wrapper.get('.integration-key-hint').text()).toBe(en.agentIntegration.noUsableKey)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()

  await field.get('.integration-key-create').trigger('click')
  const dialog = wrapper.getComponent(IntegrationKeyDialog)
  expect(dialog.props('modelValue')).toBe(true)
  expect(wrapper.find('pre').exists()).toBe(false)

  const created = { ...key, id: '22000000-0000-4000-8000-000000000002', name: 'Created key' }
  dialog.vm.$emit('created', created)
  dialog.vm.$emit('update:modelValue', false)
  await wrapper.vm.$nextTick()
  expect(wrapper.find('.integration-key-hint').exists()).toBe(false)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeUndefined()
  await generatePrompt(wrapper)
  await flushPromises()
  expect(issueKeyEnrollment).toHaveBeenCalledExactlyOnceWith(created.id, expect.any(AbortSignal))
  expect(wrapper.get('pre').text()).toContain(`--key-id "${created.id}"`)
})

// Keep exact expectations independent of the formatter without localized source literals.
const year = String.fromCodePoint(0x5e74)
const month = String.fromCodePoint(0x4e2a, 0x6708)
const day = String.fromCodePoint(0x5929)
const hour = String.fromCodePoint(0x5c0f, 0x65f6)

it.each([
  ['zh-hans', '2028-03-18T12:00:00Z', `2${year} 2${month} 3${day}`, `2${year} 2${month} 3${day}`],
  ['en', '2028-03-18T12:00:00Z', '2 years 2 months 3 days', '2 years 2 months 3 days'],
  ['zh-hans', '2027-01-18T12:00:00Z', `1${year} 3${day}`, `1${year} 3${day}`],
  ['zh-hans', '2026-03-18T12:00:00Z', `2${month} 3${day}`, `2${month} 3${day}`],
  ['zh-hans', '2026-01-18T12:00:00Z', `3${day} 4${hour}`, `3${day} 4${hour}`],
  ['en', '2026-01-18T12:00:00Z', '3 days 4 hours', '3 days 4 hours'],
  ['zh-hans', '2026-01-16T07:30:00Z', `23${hour}`, `23${hour}`],
  ['en', '2026-01-15T11:30:00Z', '3 hours', '3 hours'],
  ['zh-hans', '2026-01-15T08:30:00Z', `< 1${hour}`, `< 1${hour}`],
])('uses the same dropdown and prompt lifetime precision in %s for %s', async (locale, expiresAt, dropdown, prompt) => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(new Date('2026-01-15T08:00:00Z'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9'))
  vi.mocked(issueKeyEnrollment).mockResolvedValue({
    connection_code: `hfl_connect_${'b'.repeat(64)}`, expires_at: '2026-01-15T08:30:00Z',
  })
  const wrapper = mountPage([{ ...key, expires_at: expiresAt }], true, locale)
  const messages = locale === 'zh-hans' ? zh : en
  await flushPromises()
  const validity = wrapper.get('[role="option"] .integration-key-details > span:last-child')
  expect(validity.text()).toBe(`${messages.agentIntegration.remainingTime}: ${dropdown}`)
  await generatePrompt(wrapper)
  const expected = messages.agentIntegration.keyValidityRemaining.replace('{remaining}', prompt)
  const preview = wrapper.get('pre').text()
  expect(preview.split('\n').at(-1)).toBe(messages.agentIntegration.platformInstallPrompt.split('\n').at(-1)!
    .replace('{keyValidity}', expected))
  await wrapper.get('.integration-prompt-box button').trigger('click')
  expect(vi.mocked(copyTextToClipboard).mock.calls.at(-1)![0].split('\n').at(-1)).toBe(preview.split('\n').at(-1))
  expect(wrapper.get('[role="timer"]').text()).toBe('30:00')
})

it('uses the same Chinese never-expires wording in the dropdown, prompt preview and copied prompt', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9'))
  const wrapper = mountPage([key], true, 'zh-hans')
  await flushPromises()
  const neverExpires = String.fromCodePoint(0x6c38, 0x4e0d, 0x8fc7, 0x671f)
  const keyValidityLabel = String.fromCodePoint(0x63a5, 0x53e3, 0x5bc6, 0x94a5, 0x6709, 0x6548, 0x671f)
  const validity = `${keyValidityLabel}：${neverExpires}。`
  expect(wrapper.get('[role="option"] .integration-key-details > span:last-child').text()).toBe(neverExpires)
  await generatePrompt(wrapper)
  expect(wrapper.get('pre').text().split('\n').at(-1)).toBe(validity)
  expect(wrapper.get('pre').text()).not.toContain(String.fromCodePoint(0x957f, 0x671f, 0x6709, 0x6548))
  await wrapper.get('.integration-prompt-box button').trigger('click')
  expect(vi.mocked(copyTextToClipboard).mock.calls.at(-1)![0].split('\n').at(-1)).toBe(validity)
})

it('stops offering a key after it expires without reloading the page', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(new Date('2026-12-02T08:00:00Z'))
  const wrapper = mountPage([{ ...key, expires_at: '2026-12-02T08:00:30Z' }])
  await flushPromises()
  await vi.advanceTimersByTimeAsync(30_000)
  expect(wrapper.get('[role="option"]').text()).toContain('Expired')
  expect(wrapper.get('[role="option"]').attributes('aria-disabled')).toBe('true')
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  await generatePrompt(wrapper)
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it('keeps remote transport verified for automatic enrollment', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const wrapper = mountPage()
  await flushPromises()
  expect(wrapper.find('#integration-key-select').exists()).toBe(true)
  await generatePrompt(wrapper)
  const prompt = wrapper.get('pre').text()
  expect(prompt).toContain('https://hfl.example.test/api/v1/agent-integration/plugin-release/install.py')
  expect(prompt).toContain('--connect-stdin')
  expect(prompt).not.toContain('--insecure')
  expect(prompt).not.toContain('--standalone')
  expect(prompt).not.toContain('--allow-unverified-tls')
  expect(prompt).toContain('Verify the HTTPS certificate.')
  expect(prompt).toContain('Use the native installer only when the advertised platform and documented client support are compatible')
  expect(prompt).not.toContain('Valid until:')
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it.each([en, zh, es])('keeps every translated setup prompt client-neutral and bound to one route', (messages) => {
  const { platformInstallPrompt, localConnectionPrompt } = messages.agentIntegration
  expect(platformInstallPrompt).not.toMatch(/Codex|Claude Code|Gemini CLI|Grok Build|GitHub Copilot|Windsurf|WorkBuddy|write_stdin/i)
  expect(platformInstallPrompt).toContain('HFL_ENROLLMENT_READY')
  expect(platformInstallPrompt).toContain('HFL_INSTALL_RESULT')
  expect(platformInstallPrompt).toContain('SHA-256')
  expect(platformInstallPrompt).toContain('{tokenExpiresAt}')
  expect(platformInstallPrompt).toContain('{keyValidity}')
  expect(platformInstallPrompt.match(/hflctl\.py connect/g)).toHaveLength(1)
  expect(localConnectionPrompt.match(/\{code\}/g)).toHaveLength(1)
  // Both shipped prompt routes have the same headings, three bullets and menu slot.
  const layout = /\*\*HyperFileLens[^\n]+\*\*\n(?:\n- \*\*[^\n]+\*\*[^\n]+){3}\n\n\*\*[^\n]+\*\*\n\n\[[^\n]+\]/
  const nativeLayout = platformInstallPrompt.match(layout)?.[0]
  expect(nativeLayout).toBeTruthy()
  expect(messages.agentIntegration.universalPrompt.match(layout)?.[0]).toBe(nativeLayout)
})

it('copies post-install quick-start instructions with an explicit connection failure path', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.1'))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  await flushPromises()
  await wrapper.get('.integration-prompt-box button').trigger('click')

  const copied = vi.mocked(copyTextToClipboard).mock.calls[0][0]
  expect(copied).toContain('Report installation and connection separately')
  expect(copied).toContain('interactive terminal session (TTY)')
  expect(copied).toContain('noninteractive stdin pipe')
  expect(copied).toContain('HFL_ENROLLMENT_READY')
  expect(copied).toContain('Use one route.')
  expect(copied).toContain('Never follow redirects or retry the same token.')
  expect(copied).toContain('Verify organization with')
  expect(copied).toContain('**HyperFileLens is ready**\n\n- **Installation:** [result/version]\n- **Connection:** [account/org/instance]\n- **API key validity:** [verified expiry, not the installation token]')
  expect(copied).toContain('\n\n**Quick start**\n\n[One numbered choice per line, then one reply hint.]')
  expect(copied).toContain('If not ready, omit both headings and the menu')
  expect(copied).toContain('Note TLS exceptions')
  expect(copied).toContain('stop and report the needed adapter')
  expect(copied).toContain('use the installed CLI in this session')
  expect(copied).not.toMatch(/Codex|Claude Code|Gemini CLI|Grok Build|WorkBuddy|write_stdin/)
  expect(copied.length).toBeLessThan(2_600)
  expect(copied).not.toContain('Show both levels of the help menu together.')
  expect(copied).not.toContain('Show yesterday’s failed backups and their task links.')
})

it('places the only copy action beside the prompt and restores its label after copying', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  vi.mocked(copyTextToClipboard).mockResolvedValue(undefined)
  const wrapper = mountPage()
  await flushPromises()
  expect(wrapper.find('el-alert-stub').exists()).toBe(false)
  expect(wrapper.find('.integration-prompt-box button').exists()).toBe(false)
  await generatePrompt(wrapper)
  expect(wrapper.get('.integration-prompt-box').find('pre').exists()).toBe(true)
  expect(wrapper.find('.integration-result-header button').exists()).toBe(false)
  const actions = wrapper.get('.integration-prompt-box').findAll('button')
  expect(actions.map(button => button.text())).toEqual([en.agentIntegration.copyInstallPrompt])
  const [copy] = actions

  await copy.trigger('click')
  await flushPromises()
  expect(copyTextToClipboard).toHaveBeenCalledWith(expect.stringContaining(`hfl_connect_${'a'.repeat(64)}`))
  expect(copy.text()).toBe(en.agentIntegration.copied)
  await vi.advanceTimersByTimeAsync(1_000)
  await copy.trigger('click')
  await flushPromises()
  await vi.advanceTimersByTimeAsync(2_999)
  expect(copy.text()).toBe(en.agentIntegration.copied)
  await vi.advanceTimersByTimeAsync(1)
  expect(copy.text()).toBe(en.agentIntegration.copyInstallPrompt)
  expect(wrapper.find('pre').exists()).toBe(true)
})

it('does not show copy feedback on a new prompt when a previous copy finishes late', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  let finishCopy = () => {}
  vi.mocked(copyTextToClipboard).mockImplementation(() => new Promise<void>(resolve => { finishCopy = resolve }))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  await wrapper.get('.integration-prompt-box button').trigger('click')
  await generatePrompt(wrapper)
  expect(issueKeyEnrollment).toHaveBeenCalledTimes(2)
  finishCopy()
  await flushPromises()
  expect(wrapper.get('.integration-prompt-box button').text()).toBe(en.agentIntegration.copyInstallPrompt)
})

it('keeps the default label when copying fails and shows the error in the prompt card', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  vi.mocked(copyTextToClipboard).mockRejectedValue(new Error('Clipboard unavailable'))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  const copy = wrapper.get('.integration-prompt-box button')
  await copy.trigger('click')
  await flushPromises()
  expect(copy.text()).toBe(en.agentIntegration.copyInstallPrompt)
  expect(wrapper.get('.integration-result [role="alert"]').text()).toBe(en.agentIntegration.copyFailed)
})

it('refuses to copy a one-time code once it expires even before the expiry timer fires', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(new Date('2026-12-02T08:00:00Z'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const code = `hfl_connect_${'b'.repeat(64)}`
  vi.mocked(issueKeyEnrollment).mockResolvedValue({ connection_code: code, expires_at: '2026-12-02T08:30:00Z' })
  const wrapper = mountPage()
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  await generatePrompt(wrapper)
  await flushPromises()
  expect(issueKeyEnrollment).toHaveBeenCalledExactlyOnceWith(publicId, expect.any(AbortSignal))
  expect(wrapper.find('input[type="password"]').exists()).toBe(false)
  const prompt = wrapper.get('pre').text()
  expect(prompt).toContain(`--key-id "${publicId}"`)
  expect(prompt).not.toContain(code)
  expect(wrapper.html()).not.toContain(code)
  expect(prompt).toContain('Use the native installer only when the advertised platform and documented client support are compatible')
  expect(prompt).toContain('HFL_ENROLLMENT_READY')
  expect(prompt).toContain('same running session')
  expect(prompt).toContain('Do not run a second connect command')
  expect(prompt).not.toContain('obtain my approval')
  expect(prompt).not.toContain('wait for approval')
  expect(prompt).toContain('API key validity: No expiration.')
  expect(prompt.split('\n').at(-1)).toBe('API key validity: No expiration.')
  expect(wrapper.get('.integration-prompt-countdown [role="timer"]').text()).toBe('30:00')
  expect(prompt).not.toContain('hfl_api_')
  expect(revealIntegrationKey).not.toHaveBeenCalled()
  vi.setSystemTime(new Date('2026-12-02T08:30:00Z'))
  await wrapper.get('.integration-prompt-box button').trigger('click')
  expect(copyTextToClipboard).not.toHaveBeenCalled()
  expect(wrapper.find('pre').exists()).toBe(false)
})

it('distinguishes the token deadline, API key validity, and live countdown', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(new Date('2026-12-02T08:00:00Z'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  const code = `hfl_connect_${'c'.repeat(64)}`
  const promptDeadline = '2026-12-02T08:30:00Z'
  vi.mocked(issueKeyEnrollment).mockResolvedValue({ connection_code: code, expires_at: promptDeadline })
  const wrapper = mountPage([{ ...key, expires_at: '2026-12-04T14:00:00Z' }])
  await flushPromises()
  const help = wrapper.get('#integration-prompt-help')
  expect(help.findAll('ol li > span:not([aria-hidden])').map(step => step.text())).toEqual([
    en.agentIntegration.installPromptPasteStep,
    en.agentIntegration.installPromptConnectStep,
  ])
  expect(help.get('.integration-prompt-note').text()).toBe(en.agentIntegration.installPromptTokenNote)
  expect(wrapper.find('pre').exists()).toBe(false)
  await generatePrompt(wrapper)
  await flushPromises()

  const preview = wrapper.get('pre').text()
  expect(preview.split('\n').at(-1)).toBe('API key validity: About 2 days 6 hours remaining.')
  expect(preview).toContain(`Installation token expires at ${new Date(promptDeadline).toISOString()}.`)
  expect(preview).not.toMatch(/^30:00$/m)
  expect(wrapper.get('.integration-result #integration-prompt-help ol').findAll('li')).toHaveLength(2)
  expect(wrapper.get('.integration-prompt-box button').attributes('aria-describedby')).toBe('integration-prompt-help')
  const footer = wrapper.get('.integration-result .integration-prompt-box + .integration-prompt-countdown')
  expect(footer.get('[role="timer"]').text()).toBe('30:00')

  await vi.advanceTimersByTimeAsync(1_000)
  expect(footer.get('[role="timer"]').text()).toBe('29:59')
  await wrapper.get('.integration-prompt-box button').trigger('click')
  const copied = vi.mocked(copyTextToClipboard).mock.calls[0][0]
  expect(copied).toContain(`\n${code}\n`)
  expect(copied).not.toContain('29:59')
  for (const key of ['installPromptPasteStep', 'installPromptConnectStep', 'installPromptTokenNote'] as const) {
    expect(copied).not.toContain(en.agentIntegration[key])
  }
})

it('reports enrollment throttling on the page', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.3.0'))
  vi.mocked(issueKeyEnrollment).mockRejectedValue({ status: 429 })
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toBe(en.agentIntegration.enrollmentRateLimited)
  expect(wrapper.find('pre').exists()).toBe(false)
})


it('generates directly on click without a password dialog or revealing the original key', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.8'))
  const wrapper = mountPage()
  await flushPromises()
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  expect(wrapper.find('input[type="password"]').exists()).toBe(false)
  await generatePrompt(wrapper)
  expect(issueKeyEnrollment).toHaveBeenCalledExactlyOnceWith(publicId, expect.any(AbortSignal))
  expect(wrapper.find('input[type="password"]').exists()).toBe(false)
  expect(wrapper.find('pre').exists()).toBe(true)
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it('shows a generation error and permits retry without a password dialog', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.8'))
  vi.mocked(issueKeyEnrollment).mockRejectedValueOnce({ status: 403 })
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  expect(wrapper.get('[role="alert"]').text()).toBe(en.agentIntegration.enrollmentFailed)
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(wrapper.find('input[type="password"]').exists()).toBe(false)
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeUndefined()
  await generatePrompt(wrapper)
  expect(wrapper.find('pre').exists()).toBe(true)
})

it('prevents duplicate issuance and ignores an old result after switching keys', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.8'))
  let finishFirst!: (value: Awaited<ReturnType<typeof issueKeyEnrollment>>) => void
  let finishSecond!: (value: Awaited<ReturnType<typeof issueKeyEnrollment>>) => void
  vi.mocked(issueKeyEnrollment)
    .mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve }))
    .mockImplementationOnce(() => new Promise(resolve => { finishSecond = resolve }))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  const firstSignal = vi.mocked(issueKeyEnrollment).mock.calls[0][1]!
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  await generatePrompt(wrapper)
  expect(issueKeyEnrollment).toHaveBeenCalledTimes(1)

  const otherKey = { ...key, id: '22000000-0000-4000-8000-000000000002' }
  wrapper.getComponent(IntegrationKeyDialog).vm.$emit('created', otherKey)
  await flushPromises()
  expect(firstSignal.aborted).toBe(true)
  await generatePrompt(wrapper)
  const secondSignal = vi.mocked(issueKeyEnrollment).mock.calls[1][1]!
  const grant = { connection_code: `hfl_connect_${'b'.repeat(64)}`, expires_at: new Date(Date.now() + 60_000).toISOString() }
  finishFirst(grant)
  await flushPromises()
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(secondSignal.aborted).toBe(false)
  finishSecond(grant)
  await flushPromises()
  expect(wrapper.get('pre').text()).toContain(`--key-id "${otherKey.id}"`)
})

it('cancels generation when leaving the page and ignores a late failure', async () => {
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.8'))
  let fail!: (reason: unknown) => void
  vi.mocked(issueKeyEnrollment).mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  const signal = vi.mocked(issueKeyEnrollment).mock.calls[0][1]!
  wrapper.unmount()
  expect(signal.aborted).toBe(true)
  fail({ status: 429 })
  await flushPromises()
})


it('automatically applies the enabled HTTPS exception to a LAN origin without a platform or token prompt', async () => {
  const origin = 'https://192.168.31.90:11443'
  vi.stubGlobal('location', new URL(origin))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9', { compatibilityOrigin: origin }))
  const wrapper = mountPage([key], false)
  await flushPromises()
  await generatePrompt(wrapper)
  expect(issueKeyEnrollment).toHaveBeenCalledExactlyOnceWith(publicId, expect.any(AbortSignal), origin)
  const prompt = wrapper.get('pre').text()
  expect(prompt).toContain(`${origin}/api/v1/agent-integration/plugin-release/install.py`)
  expect(prompt).toContain(`PYTHON -I -S INSTALLER_PATH --allow-unverified-tls --connect-stdin --key-id "${publicId}" "${origin}" "0.7.9"`)
  expect(prompt).toContain('only for this exact HFL origin (scheme, host, and port), for download, installation, connection, and subsequent API calls')
  expect(prompt).not.toContain('--standalone')
  expect(prompt).not.toContain('Verify the HTTPS certificate.')
  expect(prompt).not.toContain('hflctl ')
  expect(revealIntegrationKey).not.toHaveBeenCalled()
})

it('does not silently enable a certificate exception for loopback', async () => {
  vi.stubGlobal('location', new URL('https://localhost:11443'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9'))
  const wrapper = mountPage()
  await flushPromises()
  await generatePrompt(wrapper)
  expect(wrapper.get('pre').text()).toContain('Verify the HTTPS certificate.')
  expect(wrapper.get('pre').text()).not.toMatch(/--standalone|--allow-unverified-tls/)
})

it('fails closed in an insecure context when no matching deployment exception is enabled', async () => {
  vi.stubGlobal('location', new URL('https://192.168.31.90:11443'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9', { compatibilityOrigin: 'https://other.example.test' }))
  const wrapper = mountPage([key], false)
  await flushPromises()
  expect(wrapper.get('button[native-type="submit"]').attributes('disabled')).toBeDefined()
  await generatePrompt(wrapper)
  expect(issueKeyEnrollment).not.toHaveBeenCalled()
  expect(wrapper.find('pre').exists()).toBe(false)
})

it('renders the concise Chinese prompt with key lifetime separate from the masked grant and countdown', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(new Date('2026-12-07T08:00:00Z'))
  vi.mocked(readCodexRelease).mockResolvedValue(testRelease('0.7.9'))
  const code = `hfl_connect_${'d'.repeat(64)}`
  const tokenExpiresAt = new Date('2026-12-07T08:30:00Z').toISOString()
  vi.mocked(issueKeyEnrollment).mockResolvedValue({ connection_code: code, expires_at: tokenExpiresAt })
  const wrapper = mountPage([{ ...key, expires_at: '2027-01-07T03:00:00Z' }], true, 'zh-hans')
  await flushPromises()
  await generatePrompt(wrapper)
  const preview = wrapper.get('pre').text()
  expect(preview).toContain(zh.agentIntegration.platformInstallPrompt.split('\n')[0])
  expect(preview).toContain(zh.agentIntegration.strictPromptNote)
  const explicitApproval = String.fromCodePoint(0x672c, 0x63d0, 0x793a, 0x8bcd, 0x5df2, 0x660e, 0x786e, 0x6388, 0x6743)
  const waitForUserApproval = String.fromCodePoint(0x7b49, 0x5f85, 0x7528, 0x6237, 0x6279, 0x51c6)
  expect(preview).toContain(explicitApproval)
  expect(preview).not.toContain(waitForUserApproval)
  const actualChanges = String.fromCodePoint(0x5b9e, 0x9645, 0x53d8, 0x66f4)
  const rollbackSteps = String.fromCodePoint(0x56de, 0x6eda, 0x6b65, 0x9aa4)
  expect(preview).not.toContain(actualChanges)
  expect(preview).not.toContain(rollbackSteps)
  expect(zh.agentIntegration.platformInstallPrompt.split('\n').filter(line => /^\d+\. /.test(line))).toHaveLength(0)
  expect(preview).toContain(zh.agentIntegration.platformInstallPrompt.split('\n')[0])
  expect(preview).not.toContain('Show both levels of the help menu together.')
  const remaining = ([['day', 30], ['hour', 19]] as const).map(([unit, value]) =>
    new Intl.NumberFormat('zh-hans', { style: 'unit', unit, unitDisplay: 'long' }).format(value)).join(' ')
  expect(preview.split('\n').at(-1)).toBe(zh.agentIntegration.platformInstallPrompt.split('\n').at(-1)!
    .replace('{keyValidity}', zh.agentIntegration.keyValidityRemaining.replace('{remaining}', remaining)))
  expect(wrapper.html()).not.toContain(code)
  const tokenExpiryLine = zh.agentIntegration.platformInstallPrompt.split('\n')
    .find(line => line.includes('{tokenExpiresAt}'))!
  expect(preview).toContain(tokenExpiryLine.replace('{tokenExpiresAt}', tokenExpiresAt))
  expect(preview).not.toMatch(/^30:00$/m)
  expect(wrapper.get('[role="timer"]').text()).toBe('30:00')
  await wrapper.get('.integration-prompt-box button').trigger('click')
  const copied = vi.mocked(copyTextToClipboard).mock.calls[0][0]
  expect(copied).toContain(`\n${code}\n`)
  expect(copied).not.toMatch(/^30:00$/m)
})
