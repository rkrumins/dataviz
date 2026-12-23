/**
 * The board itself: React Flow, drawing the laid-out nodes, and the board's lineage lines over
 * them (lines/LineLayer.tsx).
 *
 * - Boxes that moved glide to their new place — in board coordinates, so a card glides straight
 *   into a container or out of one, and a switch between Islands, Flow and Tree morphs the board
 *   rather than redrawing it (a little slower: everything moves). Lines follow the gliding boxes;
 *   arriving cards fade in; past what a glide may carry, the boxes nearest the middle of the view
 *   glide and the rest jump. Nothing moves on its own otherwise. React Flow is given each change's
 *   final places once; the glide draws the cards on their way there on its own clock (motion.ts
 *   `Glide`, `GlideLayer` below) — nothing renders per frame.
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
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ComponentType, type CSSProperties, type ReactNode } from 'react'
import {
  Background, BackgroundVariant, ReactFlow, useStore, useStoreApi,
  type Edge, type NodeChange, type NodeMouseHandler, type NodeTypes, type ReactFlowInstance, type ReactFlowState, type XYPosition,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import './board.css'
import { EntityNode } from './nodes/EntityNode'
import { AliasCard, MoreTile, SkeletonCard, StubTile } from './nodes/BoardTiles'
import { DeckTile } from './nodes/DeckTile'
import { useInputModality } from './a11y/modality'
import type { BoardKeys } from './a11y/useBoardKeys'
import { absoluteBoxes } from './lines/geometry'
import { LineLayer, type LineLayerProps } from './lines/LineLayer'
import { beneathLine, YIELDS_TO } from './lines/beneathLine'
import { StructureLayer, type StructureLayerProps } from './lines/StructureLayer'
import { Glide, invZoomStep, LOD_MAP, lodBand, MORPH_MS, reducedMotion, TWEEN_MS, type LodBand, type Rect } from './motion'
import { probe } from '@/lib/probes'
import { useSearchStore } from '@/store/searchStore'
import { useBoardTokens } from './boardContext'
import { useBoardFocus } from './state/boardFocus'
import { CardKeyedContext, CardTabContext, KEY_FOCUS, TAB_STOP, useCursorOn } from './state/boardCursor'
import { NODE_TYPE, Z, type BoardNode } from './toFlow'

/**
 * A card's own controls — its pill, its tools, a tile's buttons — are in the tab order while the
 * card is the board's tab stop, and out of it otherwise: Tab goes from the card to its controls
 * and on out of the board, never through every card's. The controls read `useCardTab()`. Its tools
 * show while it holds keyboard focus (`useCardKeyed()`), as for the pointer. A key that moves the
 * stop or focus re-renders the two cards' controls, and nothing else.
 */
function CardTab({ id, children }: { id: string; children: ReactNode }) {
  const at = useCursorOn(id)
  return (
    <CardTabContext.Provider value={at & TAB_STOP ? 0 : -1}>
      <CardKeyedContext.Provider value={(at & KEY_FOCUS) !== 0}>{children}</CardKeyedContext.Provider>
    </CardTabContext.Provider>
  )
}

function withCardTab<P extends { id: string }>(Node: ComponentType<P>): ComponentType<P> {
  function WithCardTab(props: P) {
    return <CardTab id={props.id}><Node {...props} /></CardTab>
  }
  WithCardTab.displayName = `WithCardTab(${Node.displayName ?? Node.name})`
  return WithCardTab
}

// Each card and tile has its controls in the tab order only while it is the board's tab stop; a
// skeleton has none.
const nodeTypes: NodeTypes = {
  [NODE_TYPE.entity]: withCardTab(EntityNode),
  [NODE_TYPE.more]: withCardTab(MoreTile),
  [NODE_TYPE.skeleton]: SkeletonCard,
  [NODE_TYPE.alias]: withCardTab(AliasCard),
  [NODE_TYPE.stub]: withCardTab(StubTile),
  [NODE_TYPE.deck]: withCardTab(DeckTile),
} as NodeTypes
/** The board draws its own lines (lineage, and the tree's structure): React Flow draws none. */
const NO_EDGES: Edge[] = []

const committed = (s: ReactFlowState) => s.nodes as BoardNode[]

/** What a card had of its own size (its inline width and height) before a glide sized it. */
const ownSize = new WeakMap<HTMLElement, [string, string]>()

/** A gliding card drawn where its box is now: its wrapper moved there by a CSS `translate` (React
 *  Flow writes only its `transform`, so a render never undoes it), and the card sized to the box —
 *  the wrapper keeps the size React Flow gave it, so nothing is measured again. No box: where the
 *  board put it. */
function drawCard(wrapper: HTMLElement, at: Rect | undefined, to: Rect | undefined) {
  wrapper.style.translate = at && to ? `${at.x - to.x}px ${at.y - to.y}px` : ''
  const card = wrapper.firstElementChild
  if (!(card instanceof HTMLElement)) return
  if (at && to && (at.w !== to.w || at.h !== to.h)) {
    if (!ownSize.has(card)) ownSize.set(card, [card.style.width, card.style.height])
    card.style.width = `${at.w}px`
    card.style.height = `${at.h}px`
    return
  }
  const own = ownSize.get(card)
  if (!own) return
  ownSize.delete(card)
  card.style.width = own[0]
  card.style.height = own[1]
}

/** The wrappers of the gliding cards React Flow has mounted, by id. */
function wrappersOf(layer: Element, ids: ReadonlySet<string>): Map<string, HTMLElement> {
  const found = new Map<string, HTMLElement>()
  for (const el of layer.children) {
    const id = el instanceof HTMLElement ? el.dataset.id : undefined
    if (id && ids.has(id)) found.set(id, el as HTMLElement)
  }
  return found
}

/**
 * The cards' side of a glide. React Flow is given each change's final places once; this reads them
 * as React Flow commits them — in the commit its node wrappers move in (React Flow copies its nodes
 * into its store in an effect, so a landing's wrappers can move a frame after the board renders) —
 * and hands them to the glide, which draws the moved cards back where they were before the browser
 * paints, then eases them there on its clock: nothing renders per frame. A card React Flow mounts
 * mid-glide (one the camera brings into view) is drawn where the glide has it before it is painted.
 */
function GlideLayer({ glide, targets, morphKey, held }: { glide: Glide; targets: readonly BoardNode[]; morphKey?: string; held: () => boolean }) {
  const nodes = useStore(committed)
  const store = useStoreApi()
  useLayoutEffect(() => {
    let run: { wrappers: Map<string, HTMLElement>; mounts: MutationObserver } | null = null
    const off = glide.paint((f) => {
      if (!run) {
        const layer = store.getState().domNode?.querySelector('.react-flow__nodes')
        if (!layer) return
        const wrappers = wrappersOf(layer, f.ids)
        const mounts = new MutationObserver((records) => {
          const now = glide.current()
          if (!now) return
          for (const r of records) {
            for (const el of r.addedNodes) {
              const id = el instanceof HTMLElement ? el.dataset.id : undefined
              if (!id || !now.ids.has(id)) continue
              wrappers.set(id, el as HTMLElement)
              drawCard(el as HTMLElement, now.at(id), now.to(id))
            }
          }
        })
        mounts.observe(layer, { childList: true })
        run = { wrappers, mounts }
      }
      for (const id of f.ids) {
        const el = run.wrappers.get(id)
        if (el) drawCard(el, f.at(id), f.to(id))
      }
      if (!f.done) {
        probe.count('glide.frames')
        return
      }
      run.mounts.disconnect()
      run = null
    })
    const watch = glide.subscribe(() => probe.set('glide.active', glide.active))
    return () => {
      off()
      watch()
      run?.mounts.disconnect()
    }
  }, [glide, store])
  // A switch of arrangement is a morph — the next change of React Flow's nodes. And when the board
  // was handed its places, the camera's glide began (GraphExplorerCanvas): the cards' glide is timed
  // from then too, however late React Flow commits them.
  const key = useRef(morphKey)
  const morphNext = useRef(false)
  const since = useRef<number | undefined>(undefined)
  useLayoutEffect(() => {
    since.current = glide.now()
    if (key.current === morphKey) return
    key.current = morphKey
    morphNext.current = true
  }, [targets, morphKey, glide])
  useLayoutEffect(() => {
    const morph = morphNext.current
    const at = since.current
    morphNext.current = false
    since.current = undefined
    const { transform: [tx, ty, zoom], width, height } = store.getState()
    glide.to(absoluteBoxes(nodes), {
      centre: { x: (width / 2 - tx) / zoom, y: (height / 2 - ty) / zoom },
      ms: morph ? MORPH_MS : TWEEN_MS,
      since: at,
      // A card in the reader's hand is where the hand has it — and taking one ends a glide.
      jump: held() || reducedMotion(),
    })
  }, [nodes, glide, store, held])
  return null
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
        // Near, no text is sized from it, but outlines are (keyboard focus, a change, a match): they
        // go back to their width at 100%, not the one the last step out left.
        if (next === 'near' && band != null) {
          lastStep = -1
          el.style.removeProperty('--gx-inv-zoom')
        }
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

/** What the board says, once, when it takes focus: how its keys move about it. */
const KEYS_HELP = 'Use the up and down arrow keys to move between cards, the right arrow to open a container or step into it, and the left arrow to close it or step out. Space adds a card to the selection, and Enter opens its details. Press question mark for every key.'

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
  /** The board's glide (its own when not given): where every box is drawn now. */
  glide?: Glide
  /** The keys a focused card answers, and focus followed (a11y/useBoardKeys.ts). */
  keys?: BoardKeys
  children?: ReactNode
}

export function GraphBoard({
  nodes, lines, structure, onInit, onNodeClick, onNodeDoubleClick, onNodeContextMenu, onPaneClick, onPaneContextMenu, onMoveStart, onMoveEnd, onNodeDrop,
  showGrid = true, cull = true, morphKey, glide: given, keys, children,
}: GraphBoardProps) {
  useInputModality()
  const keysHelp = useId()
  const boardRef = useRef<HTMLDivElement>(null)
  const [own] = useState(() => new Glide())
  const glide = given ?? own
  // The card being dragged, where the pointer has it.
  const [drag, setDrag] = useState<{ id: string; at: XYPosition } | null>(null)
  const dragRef = useRef(drag)
  const held = useCallback(() => dragRef.current !== null, [])
  const shown = useMemo(
    () => (drag ? nodes.map((n) => (n.id === drag.id ? { ...n, position: drag.at, zIndex: 1000 } : n)) : nodes),
    [nodes, drag])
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
    // What it moves glides from where it was drawn; it, from where it was let go.
    if (d) onNodeDrop?.(d.id, d.at)
  }, [onNodeDrop])
  const focus = useBoardFocus()
  // Cards gliding under a still pointer light nothing as they pass: what it is over once they stop
  // is what it points at (each pass would light, and restyle, the board a frame at a time).
  const passing = useRef<ReturnType<typeof pointedAt> | null>(null)
  useEffect(() => glide.subscribe(() => {
    const p = passing.current
    if (glide.active || !p) return
    passing.current = null
    focus.point(p.entity, p.line, p.within)
  }), [glide, focus])
  const t = useBoardTokens()
  const track = (e: React.PointerEvent) => {
    const board = boardRef.current
    // An entity held by its grip lights nothing it passes over (edit/useGripMove.ts).
    if (!board || board.hasAttribute('data-gx-gesture')) return
    const p = pointedAt(yieldTo(board, e.target as Element, e.clientX, e.clientY))
    if (glide.active) passing.current = p
    else focus.point(p.entity, p.line, p.within)
  }
  return (
    <div
      ref={boardRef}
      className="gx-board relative w-full h-full"
      // A pointed card rises one above the cards (board.css).
      style={{ '--gx-title-lines': t.titleLines, '--gx-z-hover': Z.card + 1 } as CSSProperties}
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
      onKeyDown={keys?.onKeyDown}
      onKeyUp={keys?.onKeyUp}
      onFocus={keys?.onFocus}
      onBlur={keys?.onBlur}
      onContextMenuCapture={keys?.onContextMenuCapture}
    >
      <span id={keysHelp} hidden>{KEYS_HELP}</span>
      <ReactFlow<BoardNode, Edge>
        aria-label="Graph board"
        aria-describedby={keysHelp}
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
        // The board's own keys and one tab stop (a11y/): React Flow's would select on Enter, move a
        // card on the arrows and pan to every card that takes focus.
        nodesFocusable={false}
        autoPanOnNodeFocus={false}
        disableKeyboardA11y
        zoomOnDoubleClick={false}
        minZoom={0.04}
        maxZoom={2.5}
        proOptions={{ hideAttribution: true }}
        className="bg-canvas"
      >
        <LevelOfDetail target={boardRef} />
        <Spotlight target={boardRef} />
        <SearchSpotlight target={boardRef} />
        {structure && <StructureLayer glide={glide} {...structure} />}
        {lines && <LineLayer glide={glide} {...lines} />}
        {/* After the layers that follow a glide, so they have its new boxes before it starts. */}
        <GlideLayer glide={glide} targets={nodes} morphKey={morphKey} held={held} />
        {showGrid && <Background variant={BackgroundVariant.Dots} gap={22} size={1} className="opacity-40" />}
        <div className="gx-vignette" aria-hidden />
        {children}
      </ReactFlow>
    </div>
  )
}
