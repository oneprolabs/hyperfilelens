import { describe, expect, it } from 'vitest'
import { computeNestedDetailDrawerSize, computeResponsiveDrawerWidth } from './useResponsiveDrawerWidth'

describe('computeResponsiveDrawerWidth', () => {
  it('keeps phone drawers inside the visible viewport', () => {
    expect(computeResponsiveDrawerWidth(1, 375)).toBe(359)
    expect(computeResponsiveDrawerWidth(2, 390)).toBe(374)
  })

  it('uses a comfortable tablet gutter for nested drawers', () => {
    expect(computeResponsiveDrawerWidth(1, 768)).toBe(736)
    expect(computeResponsiveDrawerWidth(2, 1023)).toBe(991)
  })

  it('preserves the desktop drawer hierarchy', () => {
    expect(computeResponsiveDrawerWidth(1, 1280)).toBe(922)
    expect(computeResponsiveDrawerWidth(2, 1280)).toBe(717)
    expect(computeResponsiveDrawerWidth(3, 1280)).toBe(589)
  })
})


it.each([
  [1392, '1002px', '820px'],
  [390, '374px', '326px'],
  [280, '264px', '264px'],
])('sizes primary and nested detail drawers at viewport %s', (viewport, outer, inner) => {
  expect(`${computeResponsiveDrawerWidth(1, viewport)}px`).toBe(outer)
  expect(computeNestedDetailDrawerSize(outer, `${computeResponsiveDrawerWidth(2, viewport)}px`)).toBe(inner)
})
