/**
 * The board's glides, on one clock: a moved box glides in board coordinates — straight across,
 * even into a container or out of one — from where it was drawn to where the board put it, timed
 * from when the change was made; the painters are told each frame which boxes are drawn where, and
 * once more when it is over; a change mid-glide starts from where the boxes are, and one that sends
 * nothing anywhere new lets it run on; and past what a glide may carry, the boxes nearest the
 * reader's eye glide while the rest jump.
 */
import { describe, expect, it } from 'vitest'
import { easeOut, Glide, glideSet, type GlideFrame, type Rect } from '../motion'

/** A glide whose clock the test steps. */
function stepped() {
  let now = 0
  let next: ((time: number) => void) | null = null
  const glide = new Glide({ now: () => now, frame: (cb) => { next = cb; return 1 }, cancel: () => { next = null } })
  const step = (ms: number) => {
    now += ms
    const cb = next
    next = null
    cb?.(now)
  }
  return { glide, step, waiting: () => next !== null }
}

const box = (x: number, y: number, w = 200, h = 80): Rect => ({ x, y, w, h })
const centre = { x: 0, y: 0 }

describe('a glide', () => {
  // Islands → Tree: a frame shrinks to a card; a card it held glides out of it; one stays still.
  const before = new Map([['f', box(0, 0, 600, 400)], ['c', box(100, 50)], ['still', box(900, 0)]])
  const after = new Map([['f', box(200, 0, 260, 76)], ['c', box(50, 300)], ['still', box(900, 0)]])

  it('moves a box straight across in board coordinates, out of its container too', () => {
    const { glide, step } = stepped()
    glide.to(before, { centre, ms: 200 })
    glide.to(after, { centre, ms: 200 })
    expect(glide.drawn('c')).toEqual(box(100, 50))
    step(100)
    const e = easeOut(0.5)
    expect(glide.drawn('c')).toEqual({ x: 100 - 50 * e, y: 50 + 250 * e, w: 200, h: 80 })
    expect(glide.drawn('f')).toEqual({ x: 200 * e, y: 0, w: 600 - 340 * e, h: 400 - 324 * e })
    expect(glide.drawn('still')).toEqual(box(900, 0))
  })

  it('tells its painters what is drawn where each frame — only what moves — and once more when it is over', () => {
    const { glide, step, waiting } = stepped()
    const frames: { ids: string[]; c?: Rect; done: boolean }[] = []
    glide.paint((f: GlideFrame) => { frames.push({ ids: [...f.ids].sort(), c: f.at('c'), done: f.done }) })
    glide.to(before, { centre, ms: 200 })
    expect(frames).toHaveLength(0)
    glide.to(after, { centre, ms: 200 })
    step(100)
    step(100)
    expect(waiting()).toBe(false)
    expect(frames.map((f) => f.done)).toEqual([false, false, true])
    expect(frames[0].ids).toEqual(['c', 'f'])
    expect(frames[0].c).toEqual(box(100, 50))
    // Over: everything where the board put it.
    expect(frames[2].c).toBeUndefined()
    expect(glide.drawn('c')).toEqual(box(50, 300))
    expect(glide.active).toBe(false)
  })

  it('starts a change made mid-glide from where the boxes are', () => {
    const { glide, step } = stepped()
    glide.to(before, { centre, ms: 200 })
    glide.to(after, { centre, ms: 200 })
    step(100)
    const mid = glide.drawn('c')!
    glide.to(before, { centre, ms: 200 })
    expect(glide.drawn('c')).toEqual(mid)
    step(200)
    expect(glide.drawn('c')).toEqual(box(100, 50))
  })

  it('jumps when told to — motion off, or a card in the reader’s hand — ending one under way', () => {
    const { glide, step, waiting } = stepped()
    let watched = 0
    glide.subscribe(() => { watched += 1 })
    glide.to(before, { centre, ms: 200 })
    glide.to(after, { centre, ms: 200 })
    expect(glide.active).toBe(true)
    step(50)
    glide.to(before, { centre, ms: 200, jump: true })
    expect(glide.active).toBe(false)
    expect(waiting()).toBe(false)
    expect(glide.drawn('c')).toEqual(box(100, 50))
    // Started, then ended.
    expect(watched).toBe(2)
  })

  it('lets a glide run on through a change that sends no box anywhere new', () => {
    const { glide, step, waiting } = stepped()
    glide.to(before, { centre, ms: 200 })
    glide.to(after, { centre, ms: 200 })
    step(100)
    const mid = glide.drawn('c')
    // What a card says changed, and a card arrived: nothing is going anywhere new.
    glide.to(new Map([...after, ['new', box(0, 500)]]), { centre, ms: 200 })
    expect(glide.active).toBe(true)
    expect(glide.drawn('c')).toEqual(mid)
    expect(glide.drawn('new')).toEqual(box(0, 500))
    // Over when it would have been.
    step(100)
    expect(waiting()).toBe(false)
    expect(glide.drawn('c')).toEqual(box(50, 300))
  })

  it('times a glide from when its change was made, however late it is drawn', () => {
    const { glide } = stepped()
    glide.to(before, { centre, ms: 200 })
    glide.to(after, { centre, ms: 200, since: glide.now() - 100 })
    const e = easeOut(0.5)
    expect(glide.drawn('c')).toEqual({ x: 100 - 50 * e, y: 50 + 250 * e, w: 200, h: 80 })
  })

  it('draws a box the board did not draw before where it goes, at once', () => {
    const { glide } = stepped()
    glide.to(before, { centre, ms: 200 })
    glide.to(new Map([...before, ['new', box(0, 500)]]), { centre, ms: 200 })
    expect(glide.active).toBe(false)
    expect(glide.drawn('new')).toEqual(box(0, 500))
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

  it('jumps the rest, past what a glide may carry', () => {
    const { glide } = stepped()
    glide.to(ring, { centre: { x: 1500, y: 0 }, ms: 200 })
    glide.to(new Map([...ring].map(([id, b]) => [id, { ...b, y: 100 }])), { centre: { x: 1500, y: 0 }, ms: 200 })
    // TWEEN_MAX (150) glide from where they were; the rest are where they go.
    expect(glide.drawn('n150')?.y).toBe(0)
    expect(glide.drawn('n0')?.y).toBe(100)
  })
})
