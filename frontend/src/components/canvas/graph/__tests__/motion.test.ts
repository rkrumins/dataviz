/**
 * The board's glides: a box moves in board coordinates — straight across, even into a container
 * or out of one — each node drawn relative to its container's box in the same frame; what does not
 * move keeps its identity; and past what a glide may carry, the boxes nearest the reader's eye
 * glide while the rest jump.
 */
import { describe, expect, it } from 'vitest'
import { absoluteBoxes } from '../lines/geometry'
import { easeOut, glideSet, tweenFrame, type Rect } from '../motion'
import type { BoardNode } from '../toFlow'

const node = (id: string, x: number, y: number, w: number, h: number, parentId?: string): BoardNode =>
  ({ id, position: { x, y }, width: w, height: h, ...(parentId ? { parentId } : {}), data: { kind: 'skeleton', index: 0 } }) as BoardNode

describe('a glide', () => {
  // Islands → Tree: a card held in a frame at (100, 50) inside it, becoming a card of its own.
  const before = [node('f', 0, 0, 600, 400), node('c', 100, 50, 200, 80, 'f'), node('still', 900, 0, 200, 80)]
  const after = [node('f', 200, 0, 260, 76), node('c', 50, 300, 200, 80), node('still', 900, 0, 200, 80)]
  const from = absoluteBoxes(before)
  const to = absoluteBoxes(after)
  const moved = new Map([...to].flatMap(([id, b]) => {
    const f = from.get(id)!
    return f.x !== b.x || f.y !== b.y || f.w !== b.w || f.h !== b.h ? [[id, f] as const] : []
  }))

  it('moves a box straight across in board coordinates, out of its container too', () => {
    const half = absoluteBoxes(tweenFrame(after, to, moved, new Set(moved.keys()), 0.5))
    expect(half.get('c')).toEqual({ x: 75, y: 175, w: 200, h: 80 })
    expect(half.get('f')).toEqual({ x: 100, y: 0, w: 430, h: 238 })
    expect(absoluteBoxes(tweenFrame(after, to, moved, new Set(moved.keys()), 0)).get('c')).toEqual(from.get('c'))
  })

  it('draws a node relative to its container as it is in the same frame', () => {
    // Tree → Islands: the card goes back into the frame, which grows from its card box.
    const back = absoluteBoxes(before)
    const into = new Map([...back.keys()].flatMap((id) => (id === 'still' ? [] : [[id, to.get(id)!] as const])))
    const frame = tweenFrame(before, back, into, new Set(into.keys()), 0.25)
    const c = frame.find((n) => n.id === 'c')!
    const f = frame.find((n) => n.id === 'f')!
    expect(c.parentId).toBe('f')
    const at = absoluteBoxes(frame).get('c')!
    expect(at.x).toBeCloseTo(50 + (100 - 50) * 0.25)
    expect(c.position.x).toBeCloseTo(at.x - f.position.x)
  })

  it('keeps every node that does not move', () => {
    const frame = tweenFrame(after, to, moved, new Set(moved.keys()), 0.5)
    expect(frame[2]).toBe(after[2])
  })

  it('arrives gently, and never overshoots', () => {
    expect(easeOut(0)).toBe(0)
    expect(easeOut(1)).toBe(1)
    expect(easeOut(0.5)).toBeGreaterThan(0.5)
  })
})

describe('what glides', () => {
  const ring = new Map<string, Rect>(Array.from({ length: 300 }, (_, i) => [`n${i}`, { x: i * 10, y: 0, w: 10, h: 10 }]))

  it('is every moved box, when they are few', () => {
    expect(glideSet(new Map([...ring].slice(0, 20)), { x: 0, y: 0 }).size).toBe(20)
  })

  it('is the ones nearest the middle of the view, when they are many', () => {
    const set = glideSet(ring, { x: 1500, y: 0 }, 100)
    expect(set.size).toBe(100)
    expect(set.has('n150')).toBe(true)
    expect(set.has('n0')).toBe(false)
  })
})
