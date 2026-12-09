import { createHash } from 'node:crypto'
import { expect, it } from 'vitest'
import zh from '../../../../language-packs/packs/zh-hans/frontend/messages.json'
import es from '../../../../language-packs/packs/es/frontend/messages.json'
import zhLock from '../../../../language-packs/packs/zh-hans/frontend/source-lock.json'
import esLock from '../../../../language-packs/packs/es/frontend/source-lock.json'
import { en } from './en'

it.each([
  ['en', en, 'Remaining time', 'Expires'],
  [
    'zh-hans', zh,
    String.fromCodePoint(0x5269, 0x4f59, 0x65f6, 0x95f4),
    String.fromCodePoint(0x5230, 0x671f, 0x65f6, 0x95f4),
  ],
  ['es', es, 'Tiempo restante', 'Vencimiento'],
])('separates remaining duration from the existing absolute expiry label in %s', (_, messages, remaining, expiry) => {
  expect(messages.agentIntegration.remainingTime).toBe(remaining)
  expect(messages.agentIntegration.expires).toBe(expiry)
})

it.each([['zh-hans', zhLock], ['es', esLock]])('keeps the new remaining-time source lock current in %s', (_, lock) => {
  const digest = createHash('sha256').update(JSON.stringify(en.agentIntegration.remainingTime)).digest('hex')
  expect(lock['agentIntegration.remainingTime']).toBe(digest)
})
