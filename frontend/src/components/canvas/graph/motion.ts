/**
 * The board's motion and zoom bands: how long a moved box glides (and how a glide is drawn — in
 * board coordinates, so a box glides straight into a container or out of one), when motion is
 * off, and which level of detail a zoom shows.
 */
import type { BoardNode } from './toFlow'

/** How long a moved box takes to reach its new place. */
export const TWEEN_MS = 220
/** Past this many moved boxes, the ones nearest the middle of the view glide and the rest jump: a
 *  tween that size costs more than it says. */
export const TWEEN_MAX = 150

export const reducedMotion = () =>
  typeof window !== 'undefined' && (
    document.documentElement.classList.contains('reduce-motion')
    || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
  )

/** The whole board in view, never closer than 110%: the zoom pill's button, ⌘0 and the Display
 *  menu's Fit all come here. */
export const fitBoard = (rf: { fitView: (options: { padding: number; maxZoom: number; duration: number }) => unknown }) =>
  rf.fitView({ padding: 0.12, maxZoom: 1.1, duration: reducedMotion() ? 0 : 300 })

export type LodBand = 'near' | 'mid' | 'far'

/** At and above NEAR a card says everything; at and below FAR the board reads like a map; at and
 *  below MAP it is read by its overview's blocks (chrome/OverviewLayer.tsx). */
export const LOD_NEAR = 0.7
export const LOD_FAR = 0.35
export const LOD_MAP = 0.2
const HYSTERESIS = 0.03

/** The band a zoom shows, with a little hysteresis so a zoom resting on a boundary doesn't flicker. */
export function lodBand(zoom: number, current: LodBand | null): LodBand {
  const near = current === 'near' ? LOD_NEAR - HYSTERESIS : LOD_NEAR + HYSTERESIS
  const far = current === 'far' ? LOD_FAR + HYSTERESIS : LOD_FAR - HYSTERESIS
  if (zoom >= near) return 'near'
  if (zoom <= far) return 'far'
  return 'mid'
}

/** The inverse zoom in eighth-octave steps: what is sized from it (titles that keep a size that
 *  reads) changes a step at a time, not on every frame of a zoom. */
export const invZoomStep = (zoom: number) => Math.pow(2, Math.round(Math.log2(1 / zoom) * 8) / 8)

/** A switch between Islands, Flow and Tree: everything moves, so it takes a little longer. */
export const MORPH_MS = 360

/** The board's one easing — quick away, gentle arrival — so the camera follows the cards on it. */
export const easeOut = (t: number) => 1 - Math.pow(1 - t, 3)

/** A box in board coordinates. */
export interface Rect { x: number; y: number; w: number; h: number }

const lerp = (a: number, b: number, t: number) => a + (b - a) * t

/** Which moved boxes glide: all of them, when they are few; else the `max` nearest the middle of
 *  the view (where the reader is looking) — the rest jump. `from`: each moved box where it was. */
export function glideSet(from: ReadonlyMap<string, Rect>, centre: { x: number; y: number }, max = TWEEN_MAX): Set<string> {
  if (from.size <= max) return new Set(from.keys())
  const away = (b: Rect) => Math.hypot(b.x + b.w / 2 - centre.x, b.y + b.h / 2 - centre.y)
  return new Set([...from].sort((a, b) => away(a[1]) - away(b[1])).slice(0, max).map(([id]) => id))
}

/** One frame of a glide, `e` of the way (0: where they were, 1: where they go). Every gliding box
 *  moves in board coordinates — straight across, even into or out of a container — and every node
 *  is drawn where its box is relative to its container's box in this same frame. A node neither it
 *  nor its container glides is the node it was (React Flow re-renders nothing of it). */
export function tweenFrame(
  targets: readonly BoardNode[],
  to: ReadonlyMap<string, Rect>,
  from: ReadonlyMap<string, Rect>,
  gliding: ReadonlySet<string>,
  e: number,
): BoardNode[] {
  const drawn = new Map<string, Rect>()
  const boxAt = (id: string): Rect | undefined => {
    const known = drawn.get(id)
    if (known) return known
    const end = to.get(id)
    const start = gliding.has(id) ? from.get(id) : undefined
    if (!end) return undefined
    const box = start ? { x: lerp(start.x, end.x, e), y: lerp(start.y, end.y, e), w: lerp(start.w, end.w, e), h: lerp(start.h, end.h, e) } : end
    drawn.set(id, box)
    return box
  }
  return targets.map((n) => {
    if (!gliding.has(n.id) && !(n.parentId && gliding.has(n.parentId))) return n
    const box = boxAt(n.id)
    if (!box) return n
    const parent = n.parentId ? boxAt(n.parentId) : undefined
    return { ...n, position: { x: box.x - (parent?.x ?? 0), y: box.y - (parent?.y ?? 0) }, width: box.w, height: box.h, measured: { width: box.w, height: box.h } }
  })
}
