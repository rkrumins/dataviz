/**
 * The board itself: React Flow, drawing the laid-out nodes, and the board's lineage lines over
 * them (lines/LineLayer.tsx).
 *
 * - Boxes that moved glide to their new place (a short tween of only those boxes, so lines stay
 *   attached); arriving cards fade in; nothing moves on its own otherwise.
 * - What the pointer is over (a card, a row, a tile, a line) goes to the board's focus store, which
 *   lights what it reaches (lines/LineLayer.tsx dims the other lines).
 * - Zoom never changes structure: one tiny component flips `data-lod` on the board as the zoom
 *   crosses a band, and writes `--gx-inv-zoom` straight to the DOM for far-zoom titles — no card
 *   re-renders.
 * - Controls inside a card are clicks, not drags (`nodrag` on them; a few pixels of wander allowed).
 */
import { useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import {
  Background, BackgroundVariant, ReactFlow, useStoreApi,
  type Edge, type EdgeTypes, type NodeMouseHandler, type NodeTypes, type ReactFlowInstance,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import './board.css'
import { EntityNode } from './nodes/EntityNode'
import { MoreTile, SkeletonCard } from './nodes/BoardTiles'
import { StructureEdge } from './edges/StructureEdge'
import { LineLayer, type LineLayerProps } from './lines/LineLayer'
import { lodBand, reducedMotion, TWEEN_MAX, TWEEN_MS, type LodBand } from './motion'
import { useBoardFocus } from './state/boardFocus'
import { EDGE_TYPE, NODE_TYPE, type BoardNode } from './toFlow'

const nodeTypes: NodeTypes = {
  [NODE_TYPE.entity]: EntityNode,
  [NODE_TYPE.more]: MoreTile,
  [NODE_TYPE.skeleton]: SkeletonCard,
} as NodeTypes
const edgeTypes: EdgeTypes = { [EDGE_TYPE.structure]: StructureEdge } as EdgeTypes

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

/** The nodes to draw: the targets, with boxes that moved gliding there from where they were. */
function useTweenedNodes(targets: BoardNode[]): BoardNode[] {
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
  return frame ?? targets
}

/** Writes the zoom band and the inverse zoom onto the board element — outside React. */
function LevelOfDetail({ target }: { target: React.RefObject<HTMLDivElement | null> }) {
  const store = useStoreApi()
  useLayoutEffect(() => {
    let band: LodBand | null = null
    let lastZoom = -1
    const apply = () => {
      const zoom = store.getState().transform[2]
      if (zoom === lastZoom) return
      lastZoom = zoom
      const el = target.current
      if (!el) return
      const next = lodBand(zoom, band)
      if (next !== band) {
        band = next
        el.setAttribute('data-lod', next)
      }
      el.style.setProperty('--gx-inv-zoom', String(1 / zoom))
    }
    apply()
    return store.subscribe(apply)
  }, [store, target])
  return null
}

/** What the pointer is over: a line, a row, a tile, a card or a frame's header — or nothing. */
function pointedAt(el: Element): { entity: string | null; line: string | null } {
  const line = el.closest('[data-line-id]')
  if (line) return { entity: null, line: line.getAttribute('data-line-id') }
  const row = el.closest<HTMLElement>('[data-row-id]')
  if (row) return { entity: row.dataset.rowId ?? null, line: null }
  const tile = el.closest<HTMLElement>('[data-tile-id]')
  if (tile) return { entity: tile.dataset.tileId ?? null, line: null }
  const card = el.closest<HTMLElement>('[data-entity-id]')
  // A frame is pointed at by its header; its body is the board around what it holds.
  if (card && (!card.classList.contains('gx-frame') || el.closest('.gx-frame__header'))) {
    return { entity: card.dataset.entityId ?? null, line: null }
  }
  return { entity: null, line: null }
}

export interface GraphBoardProps {
  nodes: BoardNode[]
  edges: Edge[]
  /** The lineage lines; absent: none. */
  lines?: LineLayerProps
  onInit?: (rf: ReactFlowInstance<BoardNode, Edge>) => void
  onNodeClick?: NodeMouseHandler<BoardNode>
  onNodeDoubleClick?: NodeMouseHandler<BoardNode>
  onNodeContextMenu?: NodeMouseHandler<BoardNode>
  onPaneClick?: () => void
  /** The camera starts moving; `event` is null when the board moved it, not the reader. */
  onMoveStart?: (event: MouseEvent | TouchEvent | null) => void
  showGrid?: boolean
  /** Lay out only what is on screen (off in tests and while exporting a picture). */
  cull?: boolean
  children?: ReactNode
}

export function GraphBoard({
  nodes, edges, lines, onInit, onNodeClick, onNodeDoubleClick, onNodeContextMenu, onPaneClick, onMoveStart, showGrid = true, cull = true, children,
}: GraphBoardProps) {
  const boardRef = useRef<HTMLDivElement>(null)
  const shown = useTweenedNodes(nodes)
  const focus = useBoardFocus()
  return (
    <div
      ref={boardRef}
      className="gx-board relative w-full h-full"
      data-testid="graph-board"
      onPointerOver={(e) => { const p = pointedAt(e.target as Element); focus.point(p.entity, p.line) }}
      onPointerLeave={() => focus.point(null)}
    >
      <ReactFlow<BoardNode, Edge>
        nodes={shown}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onInit={onInit}
        onNodeClick={onNodeClick}
        onNodeDoubleClick={onNodeDoubleClick}
        onNodeContextMenu={onNodeContextMenu}
        onPaneClick={onPaneClick}
        onMoveStart={onMoveStart}
        zIndexMode="manual"
        onlyRenderVisibleElements={cull}
        nodesDraggable={false}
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
        {lines && <LineLayer nodes={shown} {...lines} />}
        {showGrid && <Background variant={BackgroundVariant.Dots} gap={22} size={1} className="opacity-40" />}
        {children}
      </ReactFlow>
    </div>
  )
}
