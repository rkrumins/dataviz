/**
 * The board in miniature, bottom right — a way across it, not a picture: drag to pan, scroll to
 * zoom, click to go there (a card: to the card). It folds away to its header. Open containers
 * paint as a faint wash so the cards they hold stand out. It sits at the foot of the board's dock
 * (BoardDock).
 *
 * The board draws it from its layout: one path per colour, made again only when the layout changes
 * (a frame after the board, as its lines are), and the camera's frame written to the page from one
 * subscription to the camera — so a pan or a glide renders nothing here. React Flow's MiniMap ran a
 * selector for every card on every frame, and drew every card again each time the board rendered.
 */
import { memo, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { useReactFlow, useStoreApi, type ReactFlowState } from '@xyflow/react'
import { ChevronDown, Map as MapIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { Box } from '../layout/board'
import { absoluteBoxes } from '../lines/geometry'
import { reducedMotion } from '../motion'
import type { BoardNode } from '../toFlow'

/** The map's size on screen, and the edge around what it shows, in its pixels. */
const W = 208
const H = 132
const EDGE = 2
/** A press that moves less than this is a click. */
const CLICK_PX = 3

const isFrame = (n: BoardNode) => n.data.kind === 'entity' && n.data.entity.display === 'frame' && n.data.arrangement === 'nested'

/** A colour at 15%: hex gets an alpha byte; anything else is mixed with transparent. */
const faint = (color: string) => (/^#[0-9a-f]{6}$/i.test(color) ? `${color}26` : `color-mix(in srgb, ${color} 15%, transparent)`)

const r1 = (v: number) => Math.round(v * 10) / 10

interface Drawing {
  /** One path per fill: the frames' first, under the cards. */
  paths: Array<{ fill: string; d: string }>
  /** What a click lands on: the cards, then the frames, innermost first. */
  hits: Array<{ id: string; box: Box }>
  /** Everything drawn. */
  bounds: Box | null
}

function drawingOf(nodes: readonly BoardNode[], colorOf: (node: BoardNode) => string): Drawing {
  const boxes = absoluteBoxes(nodes)
  const frames = new Map<string, string[]>()
  const cards = new Map<string, string[]>()
  const cardHits: Drawing['hits'] = []
  const frameHits: Drawing['hits'] = []
  let x0 = Infinity
  let y0 = Infinity
  let x1 = -Infinity
  let y1 = -Infinity
  for (const n of nodes) {
    const b = boxes.get(n.id)
    if (!b || n.hidden || b.w <= 0 || b.h <= 0) continue
    const frame = isFrame(n)
    const fill = frame ? faint(colorOf(n)) : colorOf(n)
    const group = frame ? frames : cards
    let d = group.get(fill)
    if (!d) group.set(fill, (d = []))
    d.push(`M${r1(b.x)} ${r1(b.y)}h${r1(b.w)}v${r1(b.h)}h${r1(-b.w)}z`)
    ;(frame ? frameHits : cardHits).push({ id: n.id, box: b })
    x0 = Math.min(x0, b.x)
    y0 = Math.min(y0, b.y)
    x1 = Math.max(x1, b.x + b.w)
    y1 = Math.max(y1, b.y + b.h)
  }
  return {
    paths: [...frames, ...cards].map(([fill, d]) => ({ fill, d: d.join('') })),
    // A frame comes after the frames it is in (parents first): reversed, the innermost is found first.
    hits: [...cardHits, ...frameHits.reverse()],
    bounds: x0 <= x1 ? { x: x0, y: y0, w: x1 - x0, h: y1 - y0 } : null,
  }
}

/** What the map shows: the board and the camera's view together, centred, with an edge. */
function shownBox(bounds: Box | null, view: Box): Box {
  const x = bounds ? Math.min(bounds.x, view.x) : view.x
  const y = bounds ? Math.min(bounds.y, view.y) : view.y
  const w = (bounds ? Math.max(bounds.x + bounds.w, view.x + view.w) : view.x + view.w) - x
  const h = (bounds ? Math.max(bounds.y + bounds.h, view.y + view.h) : view.y + view.h) - y
  const scale = Math.max(w / (W - EDGE * 2), h / (H - EDGE * 2))
  return { x: x + w / 2 - (W * scale) / 2, y: y + h / 2 - (H * scale) / 2, w: W * scale, h: H * scale }
}

const viewOf = (s: ReactFlowState): Box => {
  const [tx, ty, zoom] = s.transform
  return { x: -tx / zoom, y: -ty / zoom, w: s.width / zoom, h: s.height / zoom }
}

export const BoardMap = memo(function BoardMap({ nodes, colorOf }: { nodes: readonly BoardNode[]; colorOf: (node: BoardNode) => string }) {
  const [open, setOpen] = useState(true)
  const rf = useReactFlow<BoardNode>()
  const store = useStoreApi()
  const svgRef = useRef<SVGSVGElement>(null)
  const maskRef = useRef<SVGPathElement>(null)
  // What the map shows now, in the board's units: a pointer's place on the board reads it.
  const shown = useRef<Box>({ x: 0, y: 0, w: W, h: H })
  // Drawn a render after the board: a press paints the board first, then the map.
  const drawnNodes = useDeferredValue(nodes)
  const drawnColor = useDeferredValue(colorOf)
  const drawing = useMemo(() => drawingOf(drawnNodes, drawnColor), [drawnNodes, drawnColor])
  const hits = useRef(drawing.hits)
  useEffect(() => { hits.current = drawing.hits }, [drawing])

  // The camera's frame: written to the page on every camera change, never rendered.
  useEffect(() => {
    if (!open) return
    let last: [number, number, number] | null = null
    let size = ''
    const paint = (s: ReactFlowState) => {
      const svg = svgRef.current
      const mask = maskRef.current
      if (!svg || !mask) return
      if (s.transform === last && size === `${s.width}x${s.height}`) return
      last = s.transform
      size = `${s.width}x${s.height}`
      const view = viewOf(s)
      const box = shownBox(drawing.bounds, view)
      shown.current = box
      svg.setAttribute('viewBox', `${box.x} ${box.y} ${box.w} ${box.h}`)
      mask.setAttribute('d', `M${box.x - box.w} ${box.y - box.h}h${box.w * 3}v${box.h * 3}h${-box.w * 3}z`
        + `M${view.x} ${view.y}h${view.w}v${view.h}h${-view.w}z`)
    }
    paint(store.getState())
    return store.subscribe(paint)
  }, [open, store, drawing])

  // Scrolling over the map zooms the board about its centre, as React Flow's map did (a pinch on a
  // Mac's trackpad, which arrives as the wheel with Ctrl, ten times as fast).
  useEffect(() => {
    const svg = svgRef.current
    if (!open || !svg) return
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      const pinch = e.ctrlKey && navigator.userAgent.includes('Mac') ? 10 : 1
      const step = -e.deltaY * (e.deltaMode === 1 ? 0.05 : e.deltaMode ? 1 : 0.002) * pinch
      void rf.zoomTo(rf.getZoom() * 2 ** step)
    }
    svg.addEventListener('wheel', wheel, { passive: false })
    return () => svg.removeEventListener('wheel', wheel)
  }, [open, rf])

  /** The board's point under a pointer on the map. */
  const boardAt = (svg: SVGSVGElement, clientX: number, clientY: number) => {
    const r = svg.getBoundingClientRect()
    const box = shown.current
    const k = box.w / (r.width || W)
    return { x: box.x + (clientX - r.left) * k, y: box.y + (clientY - r.top) * k }
  }

  // Drag: the camera's frame follows the pointer. A click: there — to a card, the card.
  const onPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return
    const svg = e.currentTarget
    svg.setPointerCapture?.(e.pointerId)
    const start = { x: e.clientX, y: e.clientY }
    let last = start
    let dragging = false
    const move = (ev: PointerEvent) => {
      if (!dragging && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) < CLICK_PX) return
      dragging = true
      const k = shown.current.w / (svg.getBoundingClientRect().width || W)
      const { x, y, zoom } = rf.getViewport()
      void rf.setViewport({ x: x - (ev.clientX - last.x) * k * zoom, y: y - (ev.clientY - last.y) * k * zoom, zoom })
      last = { x: ev.clientX, y: ev.clientY }
    }
    const up = (ev: PointerEvent) => {
      svg.removeEventListener('pointermove', move)
      svg.removeEventListener('pointerup', up)
      svg.removeEventListener('pointercancel', up)
      if (dragging || ev.type === 'pointercancel') return
      const p = boardAt(svg, ev.clientX, ev.clientY)
      const hit = hits.current.find(({ box: b }) => p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h)
      const duration = reducedMotion() ? 0 : 320
      if (hit) void rf.fitView({ nodes: [{ id: hit.id }], padding: 0.6, maxZoom: 1.1, duration })
      else void rf.setCenter(p.x, p.y, { zoom: rf.getZoom(), duration })
    }
    svg.addEventListener('pointermove', move)
    svg.addEventListener('pointerup', up)
    svg.addEventListener('pointercancel', up)
  }

  return (
    <section aria-label="Map of the board" className="pointer-events-auto glass-panel-subtle rounded-xl overflow-hidden shadow-lg">
      <div className="flex items-center gap-2 px-2.5 h-7 border-b border-black/[0.06] dark:border-white/[0.08]">
        <MapIcon className="w-3 h-3 flex-shrink-0 text-accent-lineage" aria-hidden />
        <span className="text-[9.5px] font-semibold uppercase tracking-[0.1em] text-ink-muted/70">Map</span>
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-label={open ? 'Hide the map' : 'Show the map'}
          className="-mr-1 ml-auto w-5 h-5 flex items-center justify-center rounded text-ink-muted/70 hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
        >
          <ChevronDown className={cn('w-3 h-3 transition-transform', !open && 'rotate-180')} />
        </button>
      </div>
      {open && (
        <svg ref={svgRef} width={W} height={H} role="img" aria-label="Map of the board" className="gx-map nodrag nopan nowheel" onPointerDown={onPointerDown}>
          {drawing.paths.map((p) => <path key={p.fill} d={p.d} fill={p.fill} />)}
          <path ref={maskRef} className="gx-map__mask" fillRule="evenodd" vectorEffect="non-scaling-stroke" />
        </svg>
      )}
    </section>
  )
})
