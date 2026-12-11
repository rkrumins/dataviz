/**
 * The board's keeper of keyboard focus (BoardTabStop) against React Flow's own culling. A card that
 * a pan takes off screen waits to be drawn again, and the camera stays where the reader put it. A
 * card culled because the board narrowed beside it (the details drawer opening as a key selects) is
 * brought back into view, and focus comes back with it; so is a card asked for whose camera move
 * the narrowing undid.
 *
 * React Flow draws a node it hasn't measured wherever the camera is, and jsdom measures nothing, so
 * these cards carry their (empty) handles to be culled as in a browser; and jsdom lays nothing out,
 * so the board's size is given here and changed by hand.
 */
import { useEffect } from 'react'
import { act, render, waitFor } from '@testing-library/react'
import { ReactFlowProvider, useReactFlow, type ReactFlowInstance } from '@xyflow/react'
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { GraphBoard } from '../GraphBoard'
import { BoardTabStop } from '../a11y/BoardTabStop'
import { BoardCursor, BoardCursorContext } from '../state/boardCursor'
import type { Box } from '../layout/board'
import type { VisibleTree } from '../model/types'
import type { BoardNode } from '../toFlow'

/** The board's width now: every element reports it (only the board's are read). */
let width = 800
const HEIGHT = 600
const SIZES = ['offsetWidth', 'clientWidth', 'offsetHeight', 'clientHeight'] as const
const saved = new Map<string, PropertyDescriptor | undefined>()

/** ResizeObservers, fired when the test says the board changed size: those watching the board
 *  (React Flow's, and the keeper's) — not React Flow's on each card, which a card's own size wakes. */
const observers = new Set<TestResizeObserver>()
class TestResizeObserver {
  readonly targets = new Set<Element>()
  constructor(private readonly callback: ResizeObserverCallback) {}
  observe(target: Element) { this.targets.add(target); observers.add(this) }
  unobserve(target: Element) { this.targets.delete(target) }
  disconnect() { this.targets.clear(); observers.delete(this) }
  watchesTheBoard() { return [...this.targets].some((el) => el.matches('.react-flow, .react-flow__renderer')) }
  fire() {
    const box = [{ inlineSize: width, blockSize: HEIGHT }]
    const entries = [...this.targets].map((target) => ({
      target, contentRect: { x: 0, y: 0, top: 0, left: 0, width, height: HEIGHT, right: width, bottom: HEIGHT },
      borderBoxSize: box, contentBoxSize: box, devicePixelContentBoxSize: box,
    }) as unknown as ResizeObserverEntry)
    this.callback(entries, this as unknown as ResizeObserver)
  }
}
const realResizeObserver = globalThis.ResizeObserver

beforeAll(() => {
  for (const size of SIZES) {
    saved.set(size, Object.getOwnPropertyDescriptor(HTMLElement.prototype, size))
    Object.defineProperty(HTMLElement.prototype, size, {
      configurable: true, get: () => (size.endsWith('Width') ? width : HEIGHT),
    })
  }
  globalThis.ResizeObserver = TestResizeObserver as unknown as typeof ResizeObserver
})
afterAll(() => {
  for (const size of SIZES) {
    const was = saved.get(size)
    if (was) Object.defineProperty(HTMLElement.prototype, size, was)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[size]
  }
  globalThis.ResizeObserver = realResizeObserver
})
beforeEach(() => { width = 800 })

/** Two cards side by side, focusable as the board's are. */
const BOXES: Record<string, Box> = { a: { x: 0, y: 0, w: 200, h: 60 }, b: { x: 300, y: 0, w: 200, h: 60 } }
const card = (id: string): BoardNode => {
  const { x, y, w, h } = BOXES[id]
  return {
    id, type: 'default', position: { x, y }, width: w, height: h, measured: { width: w, height: h },
    handles: [], domAttributes: { tabIndex: -1 }, data: { label: id },
  } as unknown as BoardNode
}
const NODES = [card('a'), card('b')]
const TREE = { items: new Map(NODES.map((n) => [n.id, { parentId: null }])) } as unknown as VisibleTree

const flow: { rf?: ReactFlowInstance } = {}
function Grab() {
  const rf = useReactFlow()
  useEffect(() => { flow.rf = rf }, [rf])
  return null
}

function mount(reach: (id: string) => void, moving?: () => number) {
  const cursor = new BoardCursor()
  render(
    <ReactFlowProvider>
      <BoardCursorContext.Provider value={cursor}>
        <GraphBoard nodes={NODES}>
          <Grab />
          <BoardTabStop board={() => ({ tree: TREE, boxOf: (id) => BOXES[id] })} reach={reach} moving={moving} />
        </GraphBoard>
      </BoardCursorContext.Provider>
    </ReactFlowProvider>,
  )
  return cursor
}

const drawn = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)
const pane = () => document.querySelector<HTMLElement>('.react-flow')!
/** The camera, put where `x` says, as the reader's pan would. */
const pan = (x: number) => act(async () => { await flow.rf!.setViewport({ x, y: 0, zoom: 1 }) })
/** The board is now `to` wide: React Flow, and everyone watching its size, told so. */
const narrow = (to: number) => act(async () => {
  width = to
  for (const observer of [...observers]) if (observer.watchesTheBoard()) observer.fire()
})

describe('the keeper, when the card with focus is no longer drawn', () => {
  it('holds focus on the board for a card panned off screen, and leaves the camera where it is', async () => {
    const reach = vi.fn()
    mount(reach)
    await waitFor(() => expect(drawn('b')).not.toBeNull())
    await act(async () => { drawn('b')!.focus() })
    expect(document.activeElement).toBe(drawn('b'))
    await pan(-600)
    await waitFor(() => expect(drawn('b')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(pane()))
    expect(reach).not.toHaveBeenCalled()
    // Panned back: the card has focus again.
    await pan(0)
    await waitFor(() => expect(document.activeElement).toBe(drawn('b')))
  })

  it('leaves the camera where a pan put it, though the board had narrowed beside the card before', async () => {
    // A click selects the card and the details drawer opens beside the board, which narrows; the
    // card stays in view. A pan takes it off screen later: the reader's move, which the keeper holds.
    const reach = vi.fn((id: string) => { void flow.rf!.setViewport({ x: -BOXES[id].x, y: 0, zoom: 1 }) })
    mount(reach)
    await waitFor(() => expect(drawn('b')).not.toBeNull())
    await act(async () => { drawn('b')!.focus() })
    await narrow(700)
    expect(drawn('b')).not.toBeNull()
    await pan(-600)
    await waitFor(() => expect(drawn('b')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(pane()))
    expect(reach).not.toHaveBeenCalled()
    expect(flow.rf!.getViewport()).toEqual({ x: -600, y: 0, zoom: 1 })
  })

  it('leaves the camera where a pan put it, past the edge the board narrowed to before', async () => {
    // As above, the pan leaving the card just past the board's new edge, where its old size would
    // still show it.
    const reach = vi.fn((id: string) => { void flow.rf!.setViewport({ x: -BOXES[id].x, y: 0, zoom: 1 }) })
    mount(reach)
    await waitFor(() => expect(drawn('b')).not.toBeNull())
    await act(async () => { drawn('b')!.focus() })
    await narrow(450)
    expect(drawn('b')).not.toBeNull()
    await pan(200)
    await waitFor(() => expect(drawn('b')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(pane()))
    expect(reach).not.toHaveBeenCalled()
    expect(flow.rf!.getViewport()).toEqual({ x: 200, y: 0, zoom: 1 })
  })

  it('brings back into view a card the board narrowed beside, and focus with it', async () => {
    const reach = vi.fn((id: string) => { void flow.rf!.setViewport({ x: -BOXES[id].x, y: 0, zoom: 1 }) })
    mount(reach)
    await waitFor(() => expect(drawn('b')).not.toBeNull())
    await act(async () => { drawn('b')!.focus() })
    // The board now ends left of the card (the drawer took the rest).
    await narrow(250)
    await waitFor(() => expect(reach).toHaveBeenCalledWith('b'))
    await waitFor(() => expect(document.activeElement).toBe(drawn('b')))
  })

  it('reaches again a card asked for that the board narrowed out of view before it was drawn', async () => {
    const reach = vi.fn((id: string) => { void flow.rf!.setViewport({ x: -BOXES[id].x, y: 0, zoom: 1 }) })
    const cursor = mount(reach)
    await waitFor(() => expect(drawn('a')).not.toBeNull())
    await pan(-600)
    await waitFor(() => expect(drawn('b')).toBeNull())
    // The keys ask for the card; the narrowing comes before it is drawn.
    act(() => { cursor.focus('b') })
    await narrow(250)
    await waitFor(() => expect(reach).toHaveBeenCalledWith('b'))
    await waitFor(() => expect(document.activeElement).toBe(drawn('b')))
  })

  it('reaches no card against the board\'s own camera move: the move lands where it was going, and focus comes back', async () => {
    // A trace's way back: the board's camera returns from where the trace had it, over 300 ms, as
    // the board's size changes (the structure panel comes back) and the card with focus goes.
    const reach = vi.fn((id: string) => { void flow.rf!.setViewport({ x: -BOXES[id].x, y: 0, zoom: 1 }) })
    let landsAt = 0
    mount(reach, () => landsAt - performance.now())
    await waitFor(() => expect(drawn('b')).not.toBeNull())
    await act(async () => { drawn('b')!.focus() })
    await act(async () => {
      width = 700
      landsAt = performance.now() + 300
      await flow.rf!.setViewport({ x: -900, y: 0, zoom: 1 })
      void flow.rf!.setViewport({ x: 0, y: 0, zoom: 1 }, { duration: 300 })
    })
    await waitFor(() => expect(document.activeElement).toBe(drawn('b')), { timeout: 3000 })
    // A moment past the landing, for anything still waiting on it.
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })
    expect(reach).not.toHaveBeenCalled()
    expect(flow.rf!.getViewport()).toEqual({ x: 0, y: 0, zoom: 1 })
    expect(document.activeElement).toBe(drawn('b'))
  })
})
