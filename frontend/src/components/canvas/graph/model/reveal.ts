/**
 * Going to an entity on the board ("go there": the drawer's Locate, a search hit, a step of the
 * selection trail): what the board must do to draw it, and where the camera then goes. Pure.
 *
 * The board draws an entity when it lies inside the scope, every container between the scope and
 * it is open, and each of them draws the next step: within its window, or kept beside it. So: back
 * out of the scope as far as it and the entity's path agree; open what is closed on the way down;
 * widen a window that a Show more would reach the next step with — and keep a step no window
 * reaches (past the window's cap or the room the board has left, or brought by the reveal alone,
 * not by a page) beside its container's window, drawn after it, so going to the 50,000th child of a
 * container draws one card, not fifty thousand. Where the board could never draw the way down — it
 * starts inside a containment loop, or ends 64 levels or more below the focus — focus inside, at
 * once, as far as it takes.
 */
import type { Box } from '../layout/board'
import { DEPTH_MAX } from './types'

export interface RevealInput {
  /** The containers above the entity, outermost first (as loaded). */
  path: readonly string[]
  /** Where the board is focused, outermost first. */
  scope: readonly string[]
  expanded: ReadonlySet<string>
  /** A container's children its pages brought, in the order its windows take them (not those a
   *  reveal alone brought: no window counts them). */
  kidsOf: (id: string) => readonly string[]
  /** An open container's window: how many it shows, what Show more adds, the most it may show —
   *  and whether showing more takes none of the board's room (a table's rows). Null while that is
   *  not known (not open yet): the plan opens it, and a next plan widens it. */
  windowOf: (id: string) => { window: number; step: number; max: number; free?: boolean } | null
  /** Whether no page brought this entity — a reveal did, to draw the way to something. */
  revealOnly: (id: string) => boolean
  /** Whether a container (null: the top of the board) already keeps this child beside its window. */
  kept: (container: string | null, id: string) => boolean
  /** The room the board has left (`DrawBudget.room`): windows widen no further than it between
   *  them, and a step past that is kept beside its window. Absent: no limit. */
  room?: number
  /** Whether the board draws this entity at its top when focused nowhere: not one held by an entity
   *  that is loaded too (a containment loop). Absent: any. */
  atTop?: (id: string) => boolean
  /** How many levels below the focus the board opens (`DEPTH_MAX`). */
  depthMax?: number
}

export interface RevealPlan {
  scope: readonly string[]
  /** Containers to open. */
  open: string[]
  /** Containers to widen: how many children each shows. */
  widen: Record<string, number>
  /** Children to draw beside their container's window: `[container, child]` (null: the top). */
  keep: Array<readonly [string | null, string]>
}

export function revealPlan(id: string, { path, scope, expanded, kidsOf, windowOf, revealOnly, kept, room, atTop, depthMax = DEPTH_MAX }: RevealInput): RevealPlan {
  let left = room ?? Infinity
  let depth = 0
  while (depth < scope.length && depth < path.length && scope[depth] === path[depth]) depth++
  // Focused inside at once, deeper than the scope they share, where the board could never draw the
  // way: its first step held by an entity loaded too (a loop), not at the top; or the entity 64
  // levels or more below the focus, past what the board opens.
  if (depth === 0 && path.length > 0 && atTop && !atTop(path[0])) depth = 1
  depth = Math.max(depth, path.length - depthMax)
  const open: string[] = []
  const widen: Record<string, number> = {}
  const keep: Array<readonly [string | null, string]> = []
  // The first step below the scope is drawn at the top of the board — unless only a reveal brought
  // it (a root past the top level's first page, a container's child no page has brought yet).
  const first = depth < path.length ? path[depth] : id
  const top = depth > 0 ? path[depth - 1] : null
  if (revealOnly(first) && !kept(top, first)) keep.push([top, first])
  for (let i = depth; i < path.length; i++) {
    const container = path[i]
    const next = i + 1 < path.length ? path[i + 1] : id
    if (!expanded.has(container)) open.push(container)
    if (kept(container, next)) continue
    const index = kidsOf(container).indexOf(next)
    // No page brought it: no window holds it, whatever its size.
    if (index < 0) { keep.push([container, next]); continue }
    const w = windowOf(container)
    if (!w || index < w.window) continue
    // As Show more would: a step at a time, to the first window that holds it — in room the board
    // has left.
    const to = Math.min(w.max, w.window + Math.ceil((index + 1 - w.window) / w.step) * w.step)
    if (index < w.max && (w.free || to - w.window <= left)) {
      widen[container] = to
      if (!w.free) left -= to - w.window
    } else keep.push([container, next])
  }
  return { scope: path.slice(0, depth), open, widen, keep }
}

/** Whether a plan changes nothing on a board. */
export const planIsDone = (plan: RevealPlan, scope: readonly string[]) =>
  plan.open.length === 0 && Object.keys(plan.widen).length === 0 && plan.keep.length === 0
  && plan.scope.length === scope.length && plan.scope.every((s, i) => s === scope[i])

/** The zoom a reveal never goes below, and the most it zooms in to. */
const ZOOM_FLOOR = 0.4
const ZOOM_NEAR = 0.85

/** Where the camera goes to show a box in a view `w`×`h` now at `zoom`: at least near enough to
 *  read (as close as the reader already was), out as far as it takes to show it whole — never past
 *  the floor — and, when it is still bigger than the view, its top left part, where its name is. */
export function revealCamera(box: Box, view: { w: number; h: number; zoom: number }): { x: number; y: number; zoom: number } {
  const fit = Math.min((view.w * 0.8) / Math.max(1, box.w), (view.h * 0.8) / Math.max(1, box.h))
  const zoom = Math.max(ZOOM_FLOOR, Math.min(Math.max(view.zoom, ZOOM_NEAR), fit))
  const x = box.w * zoom > view.w * 0.9 ? box.x + (view.w * 0.45) / zoom : box.x + box.w / 2
  const y = box.h * zoom > view.h * 0.9 ? box.y + (view.h * 0.45) / zoom : box.y + box.h / 2
  return { x, y, zoom }
}

/** The camera's least move that brings a box into a `w`×`h` view at the zoom it has — a key moving
 *  to a card off screen: the board pans as little as it can, by `margin` past the box's edge, and a
 *  box bigger than the view shows its top left, where its name is. Null: it is in view already. */
export function nudgeCamera(box: Box, view: { x: number; y: number; zoom: number; w: number; h: number }, margin = 24): { x: number; y: number } | null {
  const z = view.zoom
  const shift = (start: number, size: number, room: number) => {
    const a = start * z
    const b = a + size * z
    if (size * z + 2 * margin > room) return margin - a
    if (a < margin) return margin - a
    if (b > room - margin) return room - margin - b
    return 0
  }
  const dx = shift(box.x + view.x / z, box.w, view.w)
  const dy = shift(box.y + view.y / z, box.h, view.h)
  return dx === 0 && dy === 0 ? null : { x: view.x + dx, y: view.y + dy }
}
