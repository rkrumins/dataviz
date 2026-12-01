/**
 * Going to an entity: what the board must change to draw it — back out of the scope as far as it
 * and the entity's path agree, open the way down, widen a window that leaves it out, focus inside
 * past a window's cap — and where the camera goes.
 */
import { describe, expect, it } from 'vitest'
import { planIsDone, revealCamera, revealPlan, type RevealInput } from '../model/reveal'

// a ⊃ b ⊃ c ⊃ target, each holding 300 children; the target is c's 41st.
const kids = (id: string) => Array.from({ length: 300 }, (_, i) => (id === 'c' && i === 40 ? 'target' : `${id}.${i}`))
const FRAME = { window: 12, step: 24, max: 200 }

function input(over: Partial<RevealInput> = {}): RevealInput {
  return {
    path: ['a', 'b', 'c'],
    scope: [],
    expanded: new Set(['a', 'b', 'c']),
    kidsOf: (id) => (id === 'a' ? ['b', ...kids('a')] : id === 'b' ? ['c', ...kids('b')] : kids(id)),
    windowOf: () => FRAME,
    ...over,
  }
}

describe('what going to an entity changes', () => {
  it('widens the window that leaves it out, a Show more at a time', () => {
    expect(revealPlan('target', input())).toEqual({ scope: [], open: [], widen: { c: 60 } })
  })

  it('opens what is closed on the way down — and widens it once it is open', () => {
    const plan = revealPlan('target', input({ expanded: new Set(['a']), windowOf: (id) => (id === 'a' ? FRAME : null) }))
    expect(plan).toEqual({ scope: [], open: ['b', 'c'], widen: {} })
  })

  it('keeps the scope when it holds the entity, and backs out only as far as they agree', () => {
    expect(revealPlan('target', input({ scope: ['a', 'b'], windowOf: (id) => (id === 'c' ? { ...FRAME, window: 60 } : FRAME) })))
      .toEqual({ scope: ['a', 'b'], open: [], widen: {} })
    expect(revealPlan('target', input({ scope: ['a', 'x'], windowOf: () => ({ ...FRAME, window: 60 }) })).scope).toEqual(['a'])
    // Focused inside the entity itself: back out to where it is drawn.
    expect(revealPlan('c', input({ path: ['a', 'b'], scope: ['a', 'b', 'c'] })).scope).toEqual(['a', 'b'])
  })

  it('focuses inside the container no window can reach it in', () => {
    const far = { ...input(), kidsOf: (id: string) => (id === 'c' ? [...kids('c').slice(0, 40), ...kids('x').slice(0, 250), 'target'] : input().kidsOf(id)) }
    expect(revealPlan('target', { ...far, expanded: new Set() })).toEqual({ scope: ['a', 'b', 'c'], open: [], widen: {} })
  })

  it('stops at a rows card’s own cap', () => {
    const rows = { window: 12, step: 25, max: 100 }
    expect(revealPlan('target', input({ windowOf: (id) => (id === 'c' ? rows : FRAME) })).widen).toEqual({ c: 62 })
  })

  it('says when there is nothing left to change', () => {
    expect(planIsDone(revealPlan('target', input({ windowOf: () => ({ ...FRAME, window: 60 }) })), [])).toBe(true)
    expect(planIsDone(revealPlan('target', input()), [])).toBe(false)
  })
})

describe('where the camera goes', () => {
  const view = { w: 1400, h: 900, zoom: 0.5 }

  it('comes near enough to read a card, and no nearer than the reader already was', () => {
    expect(revealCamera({ x: 0, y: 0, w: 264, h: 76 }, view)).toEqual({ x: 132, y: 38, zoom: 0.85 })
    expect(revealCamera({ x: 0, y: 0, w: 264, h: 76 }, { ...view, zoom: 1.4 }).zoom).toBe(1.4)
  })

  it('backs out to show an island whole', () => {
    const cam = revealCamera({ x: 100, y: 100, w: 1600, h: 900 }, view)
    expect(cam.zoom).toBeCloseTo(0.7)
    expect([cam.x, cam.y]).toEqual([900, 550])
  })

  it('shows the top left of what no zoom down to the floor holds, where its name is', () => {
    const cam = revealCamera({ x: 0, y: 0, w: 400, h: 6000 }, view)
    expect(cam.zoom).toBe(0.4)
    expect(cam.x).toBe(200)
    expect(cam.y).toBeCloseTo((900 * 0.45) / 0.4)
  })
})
