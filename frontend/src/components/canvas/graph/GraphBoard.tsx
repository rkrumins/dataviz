/**
 * The board itself: React Flow, drawing the laid-out nodes, and the board's lineage lines over
 * them (lines/LineLayer.tsx).
 *
 * - Boxes that moved glide to their new place — in board coordinates, so a card glides straight
 *   into a container or out of one, and a switch between Islands, Flow and Tree morphs the board
 *   rather than redrawing it (a little slower: everything moves). Lines follow the gliding boxes;
 *   arriving cards fade in; past what a glide may carry, the boxes nearest the middle of the view
 *   glide and the rest jump. Nothing moves on its own otherwise.
 * - What the pointer is over (a card, a row, a tile, a line — or the island it is in) goes to the
 *   board's focus store, which lights what it reaches (lines/LineLayer.tsx dims the other lines)
 *   and where the reader is.
 * - Zoom never changes structure: one tiny component flips `data-lod` on the board as the zoom
 *   crosses a band, and writes `--gx-inv-zoom` straight to the DOM so titles keep a size that
 *   reads at mid and far zoom — no card re-renders.
 * - Controls inside a card are clicks, not drags (`nodrag` on them; a few pixels of wander allowed).
 * - A card dragged by hand follows the pointer (the board is controlled: the drag is drawn here),
 *   and is handed back on release (`onNodeDrop`) to be kept where it was put; the boxes it moved
 *   glide from where they were — it, from where it was dropped.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type ReactNode } from 'react'
import {
  Background, BackgroundVariant, ReactFlow, useStoreApi,
  type Edge, type NodeChange, type NodeMouseHandler, type NodeTypes, type ReactFlowInstance, type XYPosition,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import './board.css'
import { EntityNode } from './nodes/EntityNode'
import { AliasCard, MoreTile, SkeletonCard, StubTile } from './nodes/BoardTiles'
import { DeckTile } from './nodes/DeckTile'
import { absoluteBoxes } from './lines/geometry'
import { LineLayer, type LineLayerProps } from './lines/LineLayer'
import { beneathLine, YIELDS_TO } from './lines/beneathLine'
import { StructureLayer, type StructureLayerProps } from './lines/StructureLayer'
import { easeOut, glideSet, invZoomStep, LOD_MAP, lodBand, MORPH_MS, reducedMotion, tweenFrame, TWEEN_MS, type LodBand, type Rect } from './motion'
import { probe } from '@/lib/probes'
import { useSearchStore } from '@/store/searchStore'
import { useBoardTokens } from './boardContext'
import { useBoardFocus } from './state/boardFocus'
import { NODE_TYPE, type BoardNode } from './toFlow'

const nodeTypes: NodeTypes = {
  [NODE_TYPE.entity]: EntityNode,
  [NODE_TYPE.more]: MoreTile,
  [NODE_TYPE.skeleton]: SkeletonCard,
  [NODE_TYPE.alias]: AliasCard,
  [NODE_TYPE.stub]: StubTile,
  [NODE_TYPE.deck]: DeckTile,
} as NodeTypes
/** The board draws its own lines (lineage, and the tree's structure): React Flow draws none. */
const NO_EDGES: Edge[] = []

/** A glide in progress: the frame to draw instead of the targets (null when none is). */
class TweenFrames {
  private frame: BoardNode[] | null = null
  private readonly listeners = new Set<() => void>()
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  get = () => this.frame
  set(next: BoardNode[] | null) {
    if (next === this.frame) return
    this.frame = next
    for (const l of this.listeners) l()
  }
}

/** The nodes to draw: the targets, with boxes that moved gliding there from where they were drawn
 *  (in board coordinates) — longer when `morphKey` changed (the board switched arrangement) — and a
 *  way to say a box is somewhere else now (dropped by hand), so its glide starts there. */
function useTweenedNodes(targets: BoardNode[], morphKey: string | undefined): [BoardNode[], (id: string, at: XYPosition) => void, TweenFrames] {
  const store = useStoreApi()
  const [frames] = useState(() => new TweenFrames())
  const frame = useSyncExternalStore(frames.subscribe, frames.get, frames.get)
  /** Every box as last drawn, in board coordinates; and what holds each. */
  const last = useRef(new Map<string, Rect>())
  const holders = useRef(new Map<string, string | undefined>())
  const lastKey = useRef(morphKey)
  useLayoutEffect(() => {
    const to = absoluteBoxes(targets)
    const was = last.current
    holders.current = new Map(targets.map((n) => [n.id, n.parentId]))
    const morph = lastKey.current !== morphKey
    lastKey.current = morphKey
    const moved = new Map<string, Rect>()
    for (const [id, b] of to) {
      const f = was.get(id)
      if (f && (f.x !== b.x || f.y !== b.y || f.w !== b.w || f.h !== b.h)) moved.set(id, f)
    }
    if (moved.size === 0 || reducedMotion()) {
      last.current = to
      frames.set(null)
      probe.set('glide.active', false)
      return
    }
    const { transform: [tx, ty, zoom], width, height } = store.getState()
    const gliding = glideSet(moved, { x: (width / 2 - tx) / zoom, y: (height / 2 - ty) / zoom })
    const ms = morph ? MORPH_MS : TWEEN_MS
    const at = (e: number) => tweenFrame(targets, to, moved, gliding, e)
    // The first frame (where the boxes were) is in place before the browser paints.
    const first = at(0)
    last.current = absoluteBoxes(first)
    frames.set(first)
    const start = performance.now()
    let raf = 0
    probe.set('glide.active', true)
    const tick = (now: number) => {
      // A frame's time can fall a moment before the glide began: never ease outside 0…1.
      const p = Math.min(1, Math.max(0, (now - start) / ms))
      const next = p < 1 ? at(easeOut(p)) : null
      last.current = next ? absoluteBoxes(next) : to
      frames.set(next)
      probe.count('glide.frames')
      if (p < 1) raf = requestAnimationFrame(tick)
      else probe.set('glide.active', false)
    }
    raf = requestAnimationFrame(tick)
    return () => { cancelAnimationFrame(raf); probe.set('glide.active', false) }
  }, [targets, frames, morphKey, store])
  const movedTo = useCallback((id: string, at: XYPosition) => {
    // Let go at `at`, in what holds it: it is there now — and so is everything it holds.
    const box = last.current.get(id)
    if (!box) return
    const holder = holders.current.get(id)
    const origin = holder ? last.current.get(holder) : undefined
    const dx = at.x + (origin?.x ?? 0) - box.x
    const dy = at.y + (origin?.y ?? 0) - box.y
    if (dx === 0 && dy === 0) return
    const held = new Map<string, string[]>()
    for (const [kid, h] of holders.current) if (h) held.set(h, [...(held.get(h) ?? []), kid])
    const shift = (n: string) => {
      const b = last.current.get(n)
      if (b) last.current.set(n, { ...b, x: b.x + dx, y: b.y + dy })
      for (const kid of held.get(n) ?? []) shift(kid)
    }
    shift(id)
  }, [])
  return [frame ?? targets, movedTo, frames]
}

/** Writes the zoom band and the inverse zoom onto the board element — outside React. The inverse
 *  zoom restyles the whole board when it changes, so it is written only in a step, and only where
 *  something reads it (mid and far zoom). */
function LevelOfDetail({ target }: { target: React.RefObject<HTMLDivElement | null> }) {
  const store = useStoreApi()
  useLayoutEffect(() => {
    let band: LodBand | null = null
    let map: boolean | null = null
    let lastZoom = -1
    let lastStep = -1
    const apply = () => {
      const zoom = store.getState().transform[2]
      if (zoom === lastZoom) return
      lastZoom = zoom
      const el = target.current
      if (!el) return
      const next = lodBand(zoom, band)
      const step = invZoomStep(zoom)
      if (next !== 'near' && step !== lastStep) {
        lastStep = step
        el.style.setProperty('--gx-inv-zoom', String(step))
      }
      if (next !== band) {
        band = next
        el.setAttribute('data-lod', next)
      }
      // Further out still, the board is read by its overview's blocks: the board's own words step back.
      const nextMap = zoom <= LOD_MAP
      if (nextMap !== map) {
        map = nextMap
        el.toggleAttribute('data-map', nextMap)
      }
    }
    apply()
    return store.subscribe(apply)
  }, [store, target])
  return null
}

/** The spotlight: while a hover lights an entity's lineage, `data-gx-spot` on the board steps every
 *  card it does not reach back (board.css) — written outside React, so no card re-renders for it. */
function Spotlight({ target }: { target: React.RefObject<HTMLDivElement | null> }) {
  const focus = useBoardFocus()
  useLayoutEffect(() => {
    let on = false
    const apply = () => {
      const next = focus.dimming()
      if (next === on) return
      on = next
      target.current?.toggleAttribute('data-gx-spot', next)
    }
    apply()
    return focus.subscribe(apply)
  }, [focus, target])
  return null
}

/** A search standing: `data-gx-search` on the board steps back every card that neither matches nor
 *  holds a match (board.css) — written outside React, so no card re-renders for it. Only to
 *  highlight: Show only and Hide leave out what they would step back. */
function SearchSpotlight({ target }: { target: React.RefObject<HTMLDivElement | null> }) {
  useLayoutEffect(() => {
    let on: boolean | null = null
    const apply = () => {
      const { matchUrnSet, canvasFilterMode } = useSearchStore.getState()
      const next = matchUrnSet.size > 0 && canvasFilterMode === 'highlight'
      if (next === on) return
      on = next
      if (next) target.current?.setAttribute('data-gx-search', 'on')
      else target.current?.removeAttribute('data-gx-search')
    }
    apply()
    return useSearchStore.subscribe(apply)
  }, [target])
  return null
}

/** What the pointer is over, for the board: a line crossing an open container's header or a
 *  control yields to it — `data-gx-yield` takes the lines out of the hit test (board.css) until the
 *  pointer leaves what lay beneath, so a press there finds the header's pill or tools, not the line. */
function yieldTo(board: HTMLElement, target: Element, x: number, y: number): Element {
  const beneath = target.classList.contains('gx-line__hit') ? beneathLine(x, y) : null
  if (beneath) board.setAttribute('data-gx-yield', '')
  else if (!target.closest(YIELDS_TO)) board.removeAttribute('data-gx-yield')
  return beneath ?? target
}

/** What the pointer is over: a line, a row, a tile, a card or a frame's header — or nothing; and,
 *  on no card, the open container whose body it is in. */
function pointedAt(el: Element): { entity: string | null; line: string | null; within: string | null } {
  const line = el.closest('[data-line-id]')
  if (line) return { entity: null, line: line.getAttribute('data-line-id'), within: null }
  const row = el.closest<HTMLElement>('[data-row-id]')
  if (row) return { entity: row.dataset.rowId ?? null, line: null, within: null }
  const tile = el.closest<HTMLElement>('[data-tile-id]')
  if (tile) return { entity: tile.dataset.tileId ?? null, line: null, within: null }
  // A level an island's tab names (the containers merged into it).
  const level = el.closest<HTMLElement>('[data-menu-id]')
  if (level) return { entity: level.dataset.menuId ?? null, line: null, within: null }
  const card = el.closest<HTMLElement>('[data-entity-id]')
  // A frame is pointed at by its header; its body is the board around what it holds — inside it.
  if (card && (!card.classList.contains('gx-frame') || el.closest('.gx-frame__header'))) {
    return { entity: card.dataset.entityId ?? null, line: null, within: null }
  }
  return { entity: null, line: null, within: card?.dataset.entityId ?? null }
}

export interface GraphBoardProps {
  nodes: BoardNode[]
  /** The lineage lines; absent: none. */
  lines?: LineLayerProps
  /** The tree arrangement's structure lines and lanes; absent: none. */
  structure?: StructureLayerProps
  onInit?: (rf: ReactFlowInstance<BoardNode, Edge>) => void
  onNodeClick?: NodeMouseHandler<BoardNode>
  onNodeDoubleClick?: NodeMouseHandler<BoardNode>
  onNodeContextMenu?: NodeMouseHandler<BoardNode>
  onPaneClick?: () => void
  /** A right-click on the board's empty space. */
  onPaneContextMenu?: (event: MouseEvent | React.MouseEvent<Element, MouseEvent>) => void
  /** The camera starts moving; `event` is null when the board moved it, not the reader. */
  onMoveStart?: (event: MouseEvent | TouchEvent | null) => void
  /** The camera came to rest, there. */
  onMoveEnd?: (event: MouseEvent | TouchEvent | null, viewport: { x: number; y: number; zoom: number }) => void
  /** A card was dragged by hand and let go here (relative to what holds it). */
  onNodeDrop?: (id: string, at: XYPosition) => void
  showGrid?: boolean
  /** Lay out only what is on screen (off in tests and while exporting a picture). */
  cull?: boolean
  /** Changes when the board switches arrangement: the next glide is a morph. */
  morphKey?: string
  children?: ReactNode
}

export function GraphBoard({
  nodes, lines, structure, onInit, onNodeClick, onNodeDoubleClick, onNodeContextMenu, onPaneClick, onPaneContextMenu, onMoveStart, onMoveEnd, onNodeDrop,
  showGrid = true, cull = true, morphKey, children,
}: GraphBoardProps) {
  const boardRef = useRef<HTMLDivElement>(null)
  const [tweened, movedTo, glide] = useTweenedNodes(nodes, morphKey)
  // The card being dragged, where the pointer has it.
  const [drag, setDrag] = useState<{ id: string; at: XYPosition } | null>(null)
  const dragRef = useRef(drag)
  const shown = useMemo(
    () => (drag ? tweened.map((n) => (n.id === drag.id ? { ...n, position: drag.at, zIndex: 1000 } : n)) : tweened),
    [tweened, drag])
  const onNodesChange = useCallback((changes: NodeChange<BoardNode>[]) => {
    for (const c of changes) {
      if (c.type !== 'position' || !c.dragging || !c.position) continue
      dragRef.current = { id: c.id, at: c.position }
      setDrag(dragRef.current)
    }
  }, [])
  const onNodeDragStop = useCallback(() => {
    const d = dragRef.current
    dragRef.current = null
    setDrag(null)
    if (!d) return
    movedTo(d.id, d.at)
    onNodeDrop?.(d.id, d.at)
  }, [movedTo, onNodeDrop])
  const focus = useBoardFocus()
  // Cards gliding under a still pointer light nothing as they pass: what it is over once they stop
  // is what it points at (each pass would light, and restyle, the board a frame at a time).
  const passing = useRef<ReturnType<typeof pointedAt> | null>(null)
  useEffect(() => glide.subscribe(() => {
    const p = passing.current
    if (glide.get() !== null || !p) return
    passing.current = null
    focus.point(p.entity, p.line, p.within)
  }), [glide, focus])
  const t = useBoardTokens()
  const track = (e: React.PointerEvent) => {
    const board = boardRef.current
    // An entity held by its grip lights nothing it passes over (edit/useGripMove.ts).
    if (!board || board.hasAttribute('data-gx-gesture')) return
    const p = pointedAt(yieldTo(board, e.target as Element, e.clientX, e.clientY))
    if (glide.get() !== null) passing.current = p
    else focus.point(p.entity, p.line, p.within)
  }
  return (
    <div
      ref={boardRef}
      className="gx-board relative w-full h-full"
      style={{ '--gx-title-lines': t.titleLines } as CSSProperties}
      data-testid="graph-board"
      onPointerOver={track}
      // The camera dragged across the bare board: the pointer stays the board's until it lets go, so
      // the cards sliding under it are neither hit-tested nor pointed at, frame after frame.
      onPointerDown={(e) => {
        const pane = e.target as Element
        if (e.button === 0 && pane.classList.contains('react-flow__pane')) pane.setPointerCapture?.(e.pointerId)
      }}
      // Slid along a line onto a header or a control: there, too, the line yields.
      onPointerMove={(e) => { if ((e.target as Element).classList.contains('gx-line__hit')) track(e) }}
      onPointerLeave={() => { boardRef.current?.removeAttribute('data-gx-yield'); passing.current = null; focus.point(null) }}
    >
      <ReactFlow<BoardNode, Edge>
        nodes={shown}
        edges={NO_EDGES}
        onNodesChange={onNodesChange}
        onNodeDragStop={onNodeDragStop}
        nodeTypes={nodeTypes}
        onInit={onInit}
        onNodeClick={onNodeClick}
        onNodeDoubleClick={onNodeDoubleClick}
        onNodeContextMenu={onNodeContextMenu}
        onPaneClick={onPaneClick}
        onPaneContextMenu={onPaneContextMenu}
        onMoveStart={onMoveStart}
        onMoveEnd={onMoveEnd}
        zIndexMode="manual"
        onlyRenderVisibleElements={cull}
        nodesDraggable
        nodesConnectable={false}
        elementsSelectable
        selectNodesOnDrag={false}
        elevateNodesOnSelect={false}
        nodeDragThreshold={4}
        nodeClickDistance={4}
        deleteKeyCode={null}
        zoomOnDoubleClick={false}
        minZoom={0.04}
        maxZoom={2.5}
        proOptions={{ hideAttribution: true }}
        className="bg-canvas"
      >
        <LevelOfDetail target={boardRef} />
        <Spotlight target={boardRef} />
        <SearchSpotlight target={boardRef} />
        {structure && <StructureLayer nodes={shown} {...structure} />}
        {lines && <LineLayer nodes={shown} {...lines} />}
        {showGrid && <Background variant={BackgroundVariant.Dots} gap={22} size={1} className="opacity-40" />}
        <div className="gx-vignette" aria-hidden />
        {children}
      </ReactFlow>
    </div>
  )
}
