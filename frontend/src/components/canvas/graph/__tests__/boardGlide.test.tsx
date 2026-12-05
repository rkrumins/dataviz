/**
 * Glides without React, R5.6: a change's moved cards glide on one clock, outside React — each
 * gliding card's wrapper drawn where its box is now by a CSS translate (React Flow has the final
 * place at once), its card sized to the box, the lines and branches that meet it rewritten — and the
 * board renders nothing per frame. The glide's clock is stepped by the test.
 */
import { Profiler, useEffect, type ReactNode } from 'react'
import { act, render } from '@testing-library/react'
import { ReactFlowProvider, useStoreApi } from '@xyflow/react'
import { afterEach, describe, expect, it } from 'vitest'

import { GraphBoard } from '../GraphBoard'
import { branchPath } from '../lines/connectors'
import { lineGeometry } from '../lines/geometry'
import type { LineLayerProps } from '../lines/LineLayer'
import type { BoardLine } from '../model/lines'
import { easeOut, Glide, TWEEN_MS } from '../motion'
import type { BoardNode } from '../toFlow'

function stepped() {
  let now = 0
  let next: ((time: number) => void) | null = null
  const glide = new Glide({ now: () => now, frame: (cb) => { next = cb; return 1 }, cancel: () => { next = null } })
  /** Lets `ms` pass, and draws the frame then. */
  const step = (ms: number) => act(() => {
    now += ms
    const cb = next
    next = null
    cb?.(now)
  })
  return { glide, step, waiting: () => next !== null }
}

const card = (id: string, x: number, y: number, w = 200, h = 60): BoardNode =>
  ({ id, type: 'default', position: { x, y }, width: w, height: h, measured: { width: w, height: h }, data: { label: id } }) as unknown as BoardNode

const line: BoardLine = {
  id: 'a>b', source: { node: 'a', slot: '' }, target: { node: 'b', slot: '' }, sourceEntity: 'a', targetEntity: 'b',
  weight: 1, types: ['FLOWS_TO'], members: [], rollup: false, partial: false, kind: 'lineage',
}
const lines: LineLayerProps = {
  shown: [line], fan: null, look: () => ({ color: '#888', dash: 'none' }), weight: 'regular', showDirection: true, moveAtRest: false,
}

const wrapper = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)!

/** React Flow's store, for what only a pointer would do in a browser. */
const flow: { store?: ReturnType<typeof useStoreApi> } = {}
function Grab() {
  const store = useStoreApi()
  useEffect(() => { flow.store = store }, [store])
  return null
}
const lineD = () => document.querySelector('[data-line-id="a>b"] path')!.getAttribute('d')

afterEach(() => { document.documentElement.classList.remove('reduce-motion') })

describe('a glide', () => {
  function board(glide: Glide, onCommit?: () => void) {
    const shell = (nodes: BoardNode[], extra?: ReactNode) => (
      <Profiler id="board" onRender={() => onCommit?.()}>
        <ReactFlowProvider>
          <div style={{ width: 800, height: 600 }}><GraphBoard nodes={nodes} lines={lines} glide={glide} cull={false}>{extra}</GraphBoard></div>
        </ReactFlowProvider>
      </Profiler>
    )
    return shell
  }

  it('draws a moved card where the glide has it, renders nothing per frame, and lands where the board put it', () => {
    const { glide, step, waiting } = stepped()
    let commits = 0
    const shell = board(glide, () => { commits += 1 })
    const { rerender } = render(shell([card('a', 0, 0), card('b', 400, 0)]))
    rerender(shell([card('a', 0, 0), card('b', 400, 200)]))
    // React Flow has it where the board put it; the glide draws it where it was.
    expect(wrapper('b').style.transform).toBe('translate(400px,200px)')
    expect(wrapper('b').style.translate).toBe('0px -200px')
    expect(lineD()).toBe(lineGeometry({ x: 200, y: 30 }, { x: 400, y: 30 }, false).d)
    const settled = commits
    step(TWEEN_MS / 2)
    const y = 200 * easeOut(0.5)
    expect(wrapper('b').style.translate).toBe(`0px ${y - 200}px`)
    // The line meets it where it is drawn.
    expect(lineD()).toBe(lineGeometry({ x: 200, y: 30 }, { x: 400, y: y + 30 }, false).d)
    step(TWEEN_MS / 2)
    expect(waiting()).toBe(false)
    expect(wrapper('b').style.translate).toBe('')
    expect(lineD()).toBe(lineGeometry({ x: 200, y: 30 }, { x: 400, y: 230 }, false).d)
    expect(glide.active).toBe(false)
    // Not one render for the glide's frames.
    expect(commits).toBe(settled)
  })

  it('sizes a growing card to its box as it glides, and gives the card its own size back', () => {
    const { glide, step } = stepped()
    const shell = board(glide)
    const { rerender } = render(shell([card('a', 0, 0)]))
    rerender(shell([card('a', 0, 0, 400, 200)]))
    const inner = wrapper('a').firstElementChild as HTMLElement
    expect(inner.style.width).toBe('200px')
    step(TWEEN_MS / 2)
    expect(inner.style.width).toBe(`${200 + 200 * easeOut(0.5)}px`)
    step(TWEEN_MS)
    expect(inner.style.width).toBe('')
    expect(inner.style.height).toBe('')
  })

  it('starts a change made mid-glide from where the cards are', () => {
    const { glide, step } = stepped()
    const shell = board(glide)
    const { rerender } = render(shell([card('a', 0, 0), card('b', 400, 0)]))
    rerender(shell([card('a', 0, 0), card('b', 400, 200)]))
    step(TWEEN_MS / 2)
    const y = 200 * easeOut(0.5)
    // Back where it came from: it glides back from where it is.
    rerender(shell([card('a', 0, 0), card('b', 400, 0)]))
    expect(wrapper('b').style.translate).toBe(`0px ${y}px`)
    step(TWEEN_MS)
    expect(wrapper('b').style.translate).toBe('')
  })

  it('ends a glide when a card is taken in hand, and glides it on from where it is let go', () => {
    const { glide, step } = stepped()
    const dropped: string[] = []
    const shell = (nodes: BoardNode[]) => (
      <ReactFlowProvider>
        <div style={{ width: 800, height: 600 }}>
          <GraphBoard nodes={nodes} glide={glide} cull={false} onNodeDrop={(id) => dropped.push(id)}><Grab /></GraphBoard>
        </div>
      </ReactFlowProvider>
    )
    const { rerender } = render(shell([card('a', 0, 0), card('b', 400, 0)]))
    rerender(shell([card('a', 0, 0), card('b', 400, 200)]))
    step(TWEEN_MS / 2)
    expect(glide.active).toBe(true)
    // In hand: where the hand has it, and no longer gliding.
    act(() => flow.store!.getState().triggerNodeChanges([{ id: 'b', type: 'position', position: { x: 600, y: 300 }, dragging: true }]))
    expect(glide.active).toBe(false)
    expect(wrapper('b').style.transform).toBe('translate(600px,300px)')
    expect(wrapper('b').style.translate).toBe('')
    // Let go; the board keeps it a little way off (as a pin settles), and it glides there from the hand.
    act(() => {
      flow.store!.getState().onNodeDragStop?.(new MouseEvent('mouseup'), card('b', 600, 300), [])
      rerender(shell([card('a', 0, 0), card('b', 640, 320)]))
    })
    expect(dropped).toEqual(['b'])
    expect(wrapper('b').style.translate).toBe('-40px -20px')
    step(TWEEN_MS)
    expect(wrapper('b').style.translate).toBe('')
  })

  it('jumps when motion is reduced', () => {
    document.documentElement.classList.add('reduce-motion')
    const { glide, waiting } = stepped()
    const shell = board(glide)
    const { rerender } = render(shell([card('a', 0, 0), card('b', 400, 0)]))
    rerender(shell([card('a', 0, 0), card('b', 400, 200)]))
    expect(wrapper('b').style.translate).toBe('')
    expect(waiting()).toBe(false)
  })
})

describe('a glide in the Tree', () => {
  it('bends the branches into a gliding card with it', () => {
    const { glide, step } = stepped()
    const rows = new Map([['a', [{ id: 'b', kind: 'card' as const }]]])
    const structure = { rows, lanes: [], levelGap: 44, colorOf: () => '#888' }
    const shell = (nodes: BoardNode[]) => (
      <ReactFlowProvider>
        <div style={{ width: 800, height: 600 }}><GraphBoard nodes={nodes} structure={structure} glide={glide} cull={false} /></div>
      </ReactFlowProvider>
    )
    const { rerender } = render(shell([card('a', 0, 0), card('b', 0, 200)]))
    rerender(shell([card('a', 0, 0), card('b', 300, 200)]))
    step(TWEEN_MS / 2)
    const x = 300 * easeOut(0.5)
    const d = document.querySelector('path[data-branch="a>b"]')!.getAttribute('d')
    expect(d).toBe(branchPath({ x: 100, y: 60 }, { x: x + 100, y: 200 }))
    step(TWEEN_MS)
    expect(document.querySelector('path[data-branch="a>b"]')!.getAttribute('d')).toBe(branchPath({ x: 100, y: 60 }, { x: 400, y: 200 }))
  })
})
