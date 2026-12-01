/**
 * The board itself: React Flow, drawing the laid-out nodes, and the board's lineage lines over
 * them (lines/LineLayer.tsx).
 *
 * - Boxes that moved glide to their new place (a short tween of only those boxes, so lines stay
 *   attached); arriving cards fade in; nothing moves on its own otherwise.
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
import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type ReactNode } from 'react'
import {
  Background, BackgroundVariant, ReactFlow, useStoreApi,
  type Edge, type NodeChange, type NodeMouseHandler, type NodeTypes, type ReactFlowInstance, type XYPosition,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import './board.css'
import { EntityNode } from './nodes/EntityNode'
import { MoreTile, SkeletonCard, StubTile } from './nodes/BoardTiles'
import { DeckTile } from './nodes/DeckTile'
import { LineLayer, type LineLayerProps } from './lines/LineLayer'
import { StructureLayer, type StructureLayerProps } from './lines/StructureLayer'
import { invZoomStep, lodBand, reducedMotion, TWEEN_MAX, TWEEN_MS, type LodBand } from './motion'
import { useBoardTokens } from './boardContext'
import { useBoardFocus } from './state/boardFocus'
import { NODE_TYPE, type BoardNode } from './toFlow'

const nodeTypes: NodeTypes = {
  [NODE_TYPE.entity]: EntityNode,
  [NODE_TYPE.more]: MoreTile,
  [NODE_TYPE.skeleton]: SkeletonCard,
  [NODE_TYPE.stub]: StubTile,
  [NODE_TYPE.deck]: DeckTile,
} as NodeTypes
/** The board draws its own lines (lineage, and the tree's structure): React Flow draws none. */
const NO_EDGES: Edge[] = []

interface Geometry { x: number; y: number; w: number; h: number; parent: string | undefined }
const geometryOf = (nodes: readonly BoardNode[]) =>
  new Map(nodes.map((n) => [n.id, { x: n.position.x, y: n.position.y, w: n.width ?? 0, h: n.height ?? 0, parent: n.parentId }]))
const lerp = (a: number, b: number, t: number) => a + (b - a) * t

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

/** The nodes to draw: the targets, with boxes that moved gliding there from where they were — and
 *  a way to say a box is somewhere else now (dropped by hand), so its glide starts there. */
function useTweenedNodes(targets: BoardNode[]): [BoardNode[], (id: string, at: XYPosition) => void] {
  const [frames] = useState(() => new TweenFrames())
  const frame = useSyncExternalStore(frames.subscribe, frames.get, frames.get)
  const last = useRef(new Map<string, Geometry>())
  useLayoutEffect(() => {
    const from = last.current
    const moving = new Set<string>()
    for (const n of targets) {
      const f = from.get(n.id)
      if (!f || f.parent !== n.parentId) continue
      if (f.x !== n.position.x || f.y !== n.position.y || f.w !== n.width || f.h !== n.height) moving.add(n.id)
    }
    if (moving.size === 0 || moving.size > TWEEN_MAX || reducedMotion()) {
      last.current = geometryOf(targets)
      frames.set(null)
      return
    }
    const at = (p: number) => {
      const e = 1 - Math.pow(1 - p, 3)
      return targets.map((n) => {
        if (!moving.has(n.id)) return n
        const f = from.get(n.id)!
        return {
          ...n,
          position: { x: lerp(f.x, n.position.x, e), y: lerp(f.y, n.position.y, e) },
          width: lerp(f.w, n.width ?? f.w, e),
          height: lerp(f.h, n.height ?? f.h, e),
        }
      })
    }
    // The first frame (where the boxes were) is in place before the browser paints.
    const first = at(0)
    last.current = geometryOf(first)
    frames.set(first)
    const start = performance.now()
    let raf = 0
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / TWEEN_MS)
      const next = p < 1 ? at(p) : null
      last.current = geometryOf(next ?? targets)
      frames.set(next)
      if (p < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [targets, frames])
  const movedTo = useCallback((id: string, at: XYPosition) => {
    const g = last.current.get(id)
    if (g) last.current.set(id, { ...g, x: at.x, y: at.y })
  }, [])
  return [frame ?? targets, movedTo]
}

/** Writes the zoom band and the inverse zoom onto the board element — outside React. The inverse
 *  zoom restyles the whole board when it changes, so it is written only in a step, and only where
 *  something reads it (mid and far zoom). */
function LevelOfDetail({ target }: { target: React.RefObject<HTMLDivElement | null> }) {
  const store = useStoreApi()
  useLayoutEffect(() => {
    let band: LodBand | null = null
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
  /** The camera starts moving; `event` is null when the board moved it, not the reader. */
  onMoveStart?: (event: MouseEvent | TouchEvent | null) => void
  /** The camera came to rest, there. */
  onMoveEnd?: (event: MouseEvent | TouchEvent | null, viewport: { x: number; y: number; zoom: number }) => void
  /** A card was dragged by hand and let go here (relative to what holds it). */
  onNodeDrop?: (id: string, at: XYPosition) => void
  showGrid?: boolean
  /** Lay out only what is on screen (off in tests and while exporting a picture). */
  cull?: boolean
  children?: ReactNode
}

export function GraphBoard({
  nodes, lines, structure, onInit, onNodeClick, onNodeDoubleClick, onNodeContextMenu, onPaneClick, onMoveStart, onMoveEnd, onNodeDrop,
  showGrid = true, cull = true, children,
}: GraphBoardProps) {
  const boardRef = useRef<HTMLDivElement>(null)
  const [tweened, movedTo] = useTweenedNodes(nodes)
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
  const t = useBoardTokens()
  return (
    <div
      ref={boardRef}
      className="gx-board relative w-full h-full"
      style={{ '--gx-title-lines': t.titleLines } as CSSProperties}
      data-testid="graph-board"
      onPointerOver={(e) => { const p = pointedAt(e.target as Element); focus.point(p.entity, p.line, p.within) }}
      onPointerLeave={() => focus.point(null)}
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
        {structure && <StructureLayer nodes={shown} {...structure} />}
        {lines && <LineLayer nodes={shown} {...lines} />}
        {showGrid && <Background variant={BackgroundVariant.Dots} gap={22} size={1} className="opacity-40" />}
        <div className="gx-vignette" aria-hidden />
        {children}
      </ReactFlow>
    </div>
  )
}
