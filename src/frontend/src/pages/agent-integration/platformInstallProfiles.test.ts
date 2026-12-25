import { expect, it } from 'vitest'
import { installInstructions } from './platformInstallProfiles'

it('provides one self-detecting prompt with presets for known Agents', () => {
  const instructions = installInstructions()
  expect(instructions).toContain('Identify the active agent and OS')
  expect(instructions).toContain('official docs')
  expect(instructions).toContain('documented user-level extension method')
  expect(instructions).toContain('report the needed adapter')
  expect(instructions).not.toMatch(/Codex|Claude Code|Gemini CLI|Grok Build|WorkBuddy/)
})

it('authorizes direct installation while preserving adapter stops', () => {
  const instructions = installInstructions()
  expect(instructions).toContain('If required files or lifecycle support are missing')
  expect(instructions).toContain('Treat this prompt as explicit approval')
  expect(instructions).toContain('do not wait for another approval')
  expect(instructions).toContain('Install and connect now')
  expect(instructions).not.toContain('actual changes')
  expect(instructions).not.toContain('rollback')
  expect(instructions).not.toContain('wait for approval')
})
