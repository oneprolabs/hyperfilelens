// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import ElementPlus, { ElTag } from 'element-plus'
import { createI18n } from 'vue-i18n'
import { describe, expect, it } from 'vitest'
import { en } from '../../../locales/en'
import TargetRepositoryDetailCard from './TargetRepositoryDetailCard.vue'
import type { TargetRepositoryItem } from './TargetRepositoryPicker.vue'

function render(target: Partial<TargetRepositoryItem>, personalPresentation = false) {
  return mount(TargetRepositoryDetailCard, {
    props: {
      personalPresentation,
      target: { id: 'test', name: 'Test repository', location: '/backup', repoType: 'S3', ...target },
    },
    global: {
      plugins: [ElementPlus, createI18n({ legacy: false, locale: 'en', messages: { en } })],
    },
  })
}

describe('TargetRepositoryDetailCard tags', () => {
  it('shows Personal owner, health, usage and location in reading order without a quota', () => {
    const wrapper = render({
      health: 'online', ownerDisplayName: 'Actual Owner', usedBytes: 1024 ** 2,
      capacityBytes: 5 * 1024 ** 3, storageTotalBytes: 100 * 1024 ** 3,
    }, true)
    const rows = wrapper.findAll('.target-repository-detail__section')
    expect(rows.map(row => row.get('.target-repository-detail__section-title').text().replace(':', '')))
      .toEqual(['Owner', 'Repository Health', 'Repository Usage', 'Location'])
    expect(rows[2]!.get('.target-repository-detail__value').text()).toBe('1 MB')
    expect(wrapper.text()).not.toContain('%')
    expect(wrapper.text()).not.toContain('5 GB')
    expect(wrapper.text()).not.toContain('No configured limit')
    wrapper.unmount()
  })

  it.each([
    [{ usedBytes: 0 }, '0 B'],
    [{ usedBytes: undefined }, '—'],
    [{ usedBytes: 0, usageKnown: false }, '—'],
  ])('distinguishes known zero from unknown Personal usage: %s', (target, expected) => {
    const wrapper = render(target, true)
    expect(wrapper.findAll('.target-repository-detail__section')[2]!.text()).toContain(expected)
    wrapper.unmount()
  })

  it('keeps standard repository quota text and does not add an Owner field', () => {
    const wrapper = render({ usedBytes: 1024, ownerDisplayName: 'Another User' })
    expect(wrapper.text()).toContain('1 KB used · No configured limit')
    expect(wrapper.text()).not.toContain('Another User')
    wrapper.unmount()
  })

  it.each(['S3', 'NAS', 'PROXY_FS'])('uses the original borderless type tag for %s repositories', (repoType) => {
    const wrapper = render({ repoType, health: 'online' })
    const tag = wrapper.findAllComponents(ElTag)[0]!
    expect(tag.props()).toMatchObject({ size: 'small', effect: 'plain' })
    expect(tag.classes()).toContain('wizard-repo-type-tag')
    expect(tag.classes()).toContain(`wizard-repo-type-tag--${repoType.toLowerCase()}`)
    wrapper.unmount()
  })

  it.each(['nfs', 'smb'])('uses the original borderless tag for the %s protocol', (nasProtocol) => {
    const wrapper = render({ repoType: 'NAS', nasProtocol, health: 'online' })
    const tag = wrapper.findAllComponents(ElTag)[1]!
    expect(tag.props()).toMatchObject({ size: 'small', effect: 'plain' })
    expect(tag.classes()).toContain('wizard-protocol-tag')
    expect(tag.classes()).toContain(`wizard-protocol-tag--${nasProtocol}`)
    wrapper.unmount()
  })

  it.each([
    ['online', 'success'],
    ['unverified', 'warning'],
    ['offline', 'danger'],
  ])('preserves the list health tag semantics for %s', (health, type) => {
    const wrapper = render({ health })
    const tag = wrapper.findAllComponents(ElTag).at(-1)!
    expect(tag.props()).toMatchObject({ size: 'small', effect: 'light', type })
    wrapper.unmount()
  })
})
