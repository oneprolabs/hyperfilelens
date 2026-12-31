import { expect, it } from 'vitest'
import source from './AgentIntegration.vue?raw'
import guideSource from './AgentUsageGuide.vue?raw'

function rule(selector: string, stylesheet = source) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = stylesheet.match(new RegExp(`${escaped}\\s*\\{([^}]+)\\}`))
  expect(match, `Missing CSS rule for ${selector}`).not.toBeNull()
  return match![1]
}

it('floats the copy action at the prompt box top-right without reserving a side column', () => {
  const box = rule('.integration-prompt-box')
  const action = rule('.integration-prompt-copy')
  expect(box).toMatch(/position:\s*relative/)
  expect(box).not.toMatch(/grid-template-columns|display:\s*(grid|flex)/)
  expect(action).toMatch(/position:\s*absolute/)
  expect(action).toMatch(/inset-block-start:\s*10px/)
  expect(action).toMatch(/inset-inline-end:\s*12px/)
})

it('keeps a top action strip so the full-width scrollable prompt is not covered', () => {
  expect(rule('.integration-prompt-box')).toMatch(/padding:\s*44px 12px 10px/)
  const prompt = rule('.integration-prompt-box pre')
  expect(prompt).toMatch(/overflow:\s*auto/)
  expect(prompt).toMatch(/white-space:\s*pre-wrap/)
  expect(prompt).toMatch(/overflow-wrap:\s*anywhere/)
  expect(prompt).not.toMatch(/padding-inline-end|max-inline-size|grid-column/)
})

it('contains the visually hidden copy announcement inside the quick-start card', () => {
  expect(rule('.agent-usage', guideSource)).toMatch(/position:\s*relative/)
})
