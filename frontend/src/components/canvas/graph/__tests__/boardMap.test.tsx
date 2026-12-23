/**
 * The board's map (chrome/BoardMap.tsx), R5.5: drawn from the board's own nodes — one path per
 * colour, the open containers' faint under the cards — and its camera frame written from one
 * subscription to the camera, so moving the camera renders nothing. A drag pans the board, the wheel
 * zooms it, a click goes there (to a card, the card), and the map folds to its header.
 */
import 'fake-indexeddb/auto'
import { Profiler, useEffect } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ReactFlow, ReactFlowProvider, useStoreApi } from '@xyflow/react'
import { afterEach, describe, expect, it } from 'vitest'

import { BoardMap } from '../chrome/BoardMap'
import type { BoardNode } from '../toFlow'
import { mount, nodeEl, openDomain, resetBoard } from './boardEditKit'

/** A board node as toFlow makes one, as far as the map reads it. */
const node = (id: string, x: number, y: number, w: number, h: number, more: { parentId?: string; frame?: boolean; tile?: boolean } = {}): BoardNode => ({
  id,
  position: { x, y },
  width: w,
  height: h,
  // Its layout size, as toFlow gives it (React Flow measures nothing here).
  measured: { width: w, height: h },
  ...(more.parentId ? { parentId: more.parentId } : {}),
  data: (more.tile
    ? { kind: 'more' }
    : { kind: 'entity', entity: { display: more.frame ? 'frame' : 'card' }, arrangement: 'nested' }) as never,
})

// A frame holding a card and its tile, and a card of another type beside it.
const NODES: BoardNode[] = [
  node('f', 0, 0, 600, 400, { frame: true }),
  node('a', 20, 50, 200, 60, { parentId: 'f' }),
  node('more:f', 20, 130, 200, 40, { parentId: 'f', tile: true }),
  node('b', 700, 0, 200, 60),
]
const colorOf = (n: BoardNode) => (n.data.kind !== 'entity' ? 'rgb(148 163 184 / 0.5)' : n.id === 'b' ? '#00aa00' : '#aa0000')

const flow: { store?: ReturnType<typeof useStoreApi> } = {}
function Grab() {
  const store = useStoreApi()
  useEffect(() => { flow.store = store }, [store])
  return null
}

function renderMap(onRender?: () => void) {
  const view = render(
    <ReactFlowProvider>
      <div style={{ width: 800, height: 600 }}><ReactFlow nodes={NODES} edges={[]} /></div>
      <Profiler id="map" onRender={() => onRender?.()}>
        <BoardMap nodes={NODES} colorOf={colorOf} />
      </Profiler>
      <Grab />
    </ReactFlowProvider>,
  )
  // The board's size on screen (no layout here): what the camera's frame is drawn from.
  act(() => { flow.store!.setState({ width: 800, height: 600 }) })
  return view
}

const svg = () => document.querySelector<SVGSVGElement>('svg.gx-map')!
const mask = () => svg().querySelector('.gx-map__mask')!
const camera = () => flow.store!.getState().transform
/** The map's view of the board (its viewBox), and the board's units per map pixel. */
const shown = () => {
  const [x, y, w, h] = svg().getAttribute('viewBox')!.split(' ').map(Number)
  return { x, y, w, h, k: w / Number(svg().getAttribute('width')) }
}

afterEach(() => {
  document.documentElement.classList.remove('reduce-motion')
})

describe('the board’s map', () => {
  it('draws the board’s boxes, one path per colour — the open containers faint, under the cards', () => {
    renderMap()
    const paths = [...svg().querySelectorAll('path:not(.gx-map__mask)')]
    expect(paths.map((p) => p.getAttribute('fill'))).toEqual(['#aa000026', '#aa0000', 'rgb(148 163 184 / 0.5)', '#00aa00'])
    // A card in a frame, where the board draws it.
    expect(paths[1].getAttribute('d')).toBe('M20 50h200v60h-200z')
    expect(paths[0].getAttribute('d')).toBe('M0 0h600v400h-600z')
  })

  it('moves its camera frame with the camera, and renders nothing for it', () => {
    let renders = 0
    renderMap(() => { renders += 1 })
    const before = renders
    act(() => { flow.store!.setState({ transform: [-100, -50, 0.5] }) })
    // The camera's view on the board: from (200, 100), 1,600 × 1,200.
    expect(mask().getAttribute('d')).toContain('M200 100h1600v1200h-1600z')
    act(() => { flow.store!.setState({ transform: [-300, -50, 0.5] }) })
    expect(mask().getAttribute('d')).toContain('M600 100h1600v1200h-1600z')
    expect(renders).toBe(before)
  })

  it('pans the board when dragged, the camera’s frame following the pointer', async () => {
    renderMap()
    const { k } = shown()
    fireEvent.pointerDown(svg(), { button: 0, pointerId: 1, clientX: 50, clientY: 50 })
    fireEvent.pointerMove(svg(), { pointerId: 1, clientX: 60, clientY: 55 })
    fireEvent.pointerUp(svg(), { pointerId: 1, clientX: 60, clientY: 55 })
    // 10 map pixels right and 5 down move the view that far on the board: the board itself, the other way.
    await waitFor(() => expect(camera()[0]).toBeCloseTo(-10 * k, 1))
    expect(camera()[1]).toBeCloseTo(-5 * k, 1)
  })

  it('goes to a card clicked on it, and to any other spot clicked', async () => {
    document.documentElement.classList.add('reduce-motion')
    renderMap()
    const at = (x: number, y: number) => {
      const s = shown()
      return { clientX: (x - s.x) / s.k, clientY: (y - s.y) / s.k }
    }
    // Card b's middle: the camera centres on it.
    fireEvent.pointerDown(svg(), { button: 0, pointerId: 1, ...at(800, 30) })
    fireEvent.pointerUp(svg(), { pointerId: 1, ...at(800, 30) })
    await waitFor(() => {
      const [x, y, zoom] = camera()
      expect((400 - x) / zoom).toBeCloseTo(800, 0)
      expect((300 - y) / zoom).toBeCloseTo(30, 0)
    })
    // Bare board, between the frame and b: the camera centres there, at the zoom it had.
    const zoom = camera()[2]
    fireEvent.pointerDown(svg(), { button: 0, pointerId: 1, ...at(650, 300) })
    fireEvent.pointerUp(svg(), { pointerId: 1, ...at(650, 300) })
    await waitFor(() => {
      const [x, y, z] = camera()
      expect(z).toBeCloseTo(zoom, 5)
      expect((400 - x) / z).toBeCloseTo(650, 0)
      expect((300 - y) / z).toBeCloseTo(300, 0)
    })
  })

  it('zooms the board with the wheel', async () => {
    renderMap()
    const before = camera()[2]
    fireEvent.wheel(svg(), { deltaY: -100, deltaMode: 0 })
    await waitFor(() => expect(camera()[2]).toBeGreaterThan(before))
  })

  it('folds away to its header, and opens again', () => {
    renderMap()
    fireEvent.click(screen.getByRole('button', { name: 'Hide the map' }))
    expect(document.querySelector('svg.gx-map')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Show the map' }))
    expect(document.querySelector('svg.gx-map')).not.toBeNull()
  })
})

describe('the map on the board', () => {
  afterEach(() => { resetBoard() })

  it('draws what the board draws, as the board changes', async () => {
    await mount({ draft: false })
    const map = within(document.querySelector<HTMLElement>('[data-board-dock]')!).getByRole('region', { name: 'Map of the board' })
    const boxes = () => [...map.querySelectorAll('svg.gx-map path:not(.gx-map__mask)')]
      .reduce((n, p) => n + (p.getAttribute('d')!.match(/M/g)?.length ?? 0), 0)
    const drawn = () => document.querySelectorAll('.react-flow__node').length
    await waitFor(() => expect(boxes()).toBe(drawn()))
    await openDomain('d:0')
    expect(nodeEl('d:0/s:0')).not.toBeNull()
    await waitFor(() => expect(boxes()).toBe(drawn()))
  }, 30000)
})
