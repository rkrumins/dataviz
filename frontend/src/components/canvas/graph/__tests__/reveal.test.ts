/**
 * Going to an entity: what the board must change to draw it — back out of the scope as far as it
 * and the entity's path agree, open the way down, widen a window that leaves it out, keep beside
 * the window a step no window reaches (past the cap, or brought by the reveal alone) — and where
 * the camera goes.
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
    revealOnly: () => false,
    kept: () => false,
    ...over,
  }
}

describe('what going to an entity changes', () => {
  it('widens the window that leaves it out, a Show more at a time', () => {
    expect(revealPlan('target', input())).toEqual({ scope: [], open: [], widen: { c: 60 }, keep: [] })
  })

  it('opens what is closed on the way down — and widens it once it is open', () => {
    const plan = revealPlan('target', input({ expanded: new Set(['a']), windowOf: (id) => (id === 'a' ? FRAME : null) }))
    expect(plan).toEqual({ scope: [], open: ['b', 'c'], widen: {}, keep: [] })
  })

  it('keeps the scope when it holds the entity, and backs out only as far as they agree', () => {
    expect(revealPlan('target', input({ scope: ['a', 'b'], windowOf: (id) => (id === 'c' ? { ...FRAME, window: 60 } : FRAME) })))
      .toEqual({ scope: ['a', 'b'], open: [], widen: {}, keep: [] })
    expect(revealPlan('target', input({ scope: ['a', 'x'], windowOf: () => ({ ...FRAME, window: 60 }) })).scope).toEqual(['a'])
    // Focused inside the entity itself: back out to where it is drawn.
    expect(revealPlan('c', input({ path: ['a', 'b'], scope: ['a', 'b', 'c'] })).scope).toEqual(['a', 'b'])
  })

  it('keeps a step no window can reach beside its container’s window — the board stays where it is', () => {
    const far = { ...input(), kidsOf: (id: string) => (id === 'c' ? [...kids('c').slice(0, 40), ...kids('x').slice(0, 250), 'target'] : input().kidsOf(id)) }
    expect(revealPlan('target', { ...far, expanded: new Set() })).toEqual({ scope: [], open: ['a', 'b', 'c'], widen: {}, keep: [['c', 'target']] })
  })

  it('keeps every step only the reveal brought, the top one at the top of the board — before a window is known', () => {
    const brought = new Set(['a', 'b', 'target'])
    const plan = revealPlan('target', input({
      expanded: new Set(),
      windowOf: () => null,
      kidsOf: (id) => input().kidsOf(id).filter((k) => !brought.has(k)),
      revealOnly: (id) => brought.has(id),
    }))
    expect(plan).toEqual({ scope: [], open: ['a', 'b', 'c'], widen: {}, keep: [[null, 'a'], ['a', 'b'], ['c', 'target']] })
    // Drilled in: the top is the scope's own children.
    expect(revealPlan('target', input({ scope: ['a'], kidsOf: (id) => input().kidsOf(id).filter((k) => k !== 'b'), revealOnly: (id) => id === 'b' })).keep)
      .toEqual([['a', 'b']])
  })

  it('keeps nothing twice: what is kept already is drawn', () => {
    const kept = (c: string | null, id: string) => (c === 'c' && id === 'target') || (c === null && id === 'a')
    const plan = revealPlan('target', input({ kidsOf: (id) => input().kidsOf(id).filter((k) => k !== 'target'), revealOnly: (id) => id === 'target' || id === 'a', kept }))
    expect(plan).toEqual({ scope: [], open: [], widen: {}, keep: [] })
    expect(planIsDone(plan, [])).toBe(true)
  })

  it('stops at a rows card’s own cap', () => {
    const rows = { window: 12, step: 25, max: 100 }
    expect(revealPlan('target', input({ windowOf: (id) => (id === 'c' ? rows : FRAME) })).widen).toEqual({ c: 62 })
  })

  it('widens no further than the room the board has left: a step past it is kept beside its window', () => {
    expect(revealPlan('target', input({ room: 48 })).widen).toEqual({ c: 60 })
    expect(revealPlan('target', input({ room: 47 }))).toEqual({ scope: [], open: [], widen: {}, keep: [['c', 'target']] })
    // Two windows to widen share the room: the first down the way takes it first.
    const deep = (id: string) => (id === 'a' ? [...kids('a').slice(0, 20), 'b'] : input().kidsOf(id))
    expect(revealPlan('target', input({ kidsOf: deep, room: 60 }))).toEqual({ scope: [], open: [], widen: { a: 36 }, keep: [['c', 'target']] })
  })

  it('widens a table’s rows whatever the room: they take none of it', () => {
    const rows = { window: 12, step: 25, max: 100, free: true }
    expect(revealPlan('target', input({ windowOf: (id) => (id === 'c' ? rows : FRAME), room: 0 })).widen).toEqual({ c: 62 })
  })

  it('keeps a step past what a container short of room draws', () => {
    const cut = { window: 5, step: 1, max: 5 }
    expect(revealPlan('target', input({ windowOf: (id) => (id === 'c' ? cut : FRAME) })))
      .toEqual({ scope: [], open: [], widen: {}, keep: [['c', 'target']] })
    const plenty = { window: 50, step: 1, max: 50 }
    expect(planIsDone(revealPlan('target', input({ windowOf: (id) => (id === 'c' ? plenty : FRAME) })), [])).toBe(true)
  })

  it('focuses inside a first step the board cannot draw at its top — a loop — at once', () => {
    // a and b hold each other: the way to a is b, which a holds, so b is never at the top.
    const plan = revealPlan('a', input({
      path: ['b'], expanded: new Set(), kidsOf: (id) => (id === 'b' ? ['a'] : ['b']), atTop: (id) => id !== 'b',
    }))
    expect(plan).toEqual({ scope: ['b'], open: [], widen: {}, keep: [] })
    // At the top, as before.
    expect(revealPlan('a', input({ path: ['b'], expanded: new Set(), kidsOf: () => ['a'], atTop: () => true })).scope).toEqual([])
  })

  it('focuses inside what brings a step 64 levels or more below the focus within reach', () => {
    // p0 ⊃ p1 ⊃ … ⊃ p69 ⊃ target: drawn under p5, the target is 64 levels down, drawn closed.
    const path = Array.from({ length: 70 }, (_, i) => `p${i}`)
    const deep = (over: Partial<RevealInput> = {}) => input({
      path, expanded: new Set(path), kidsOf: (id) => [path[path.indexOf(id) + 1] ?? 'target'], ...over,
    })
    expect(revealPlan('target', deep({ depthMax: 64 })).scope).toEqual(path.slice(0, 6))
    // Focused deeper already, it stays.
    expect(revealPlan('target', deep({ depthMax: 64, scope: path.slice(0, 30) })).scope).toEqual(path.slice(0, 30))
    expect(revealPlan('target', deep({ depthMax: 70 })).scope).toEqual([])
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
