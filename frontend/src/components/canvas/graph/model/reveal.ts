/**
 * Going to an entity on the board ("go there": the drawer's Locate, a search hit, a step of the
 * selection trail): what the board must do to draw it, and where the camera then goes. Pure.
 *
 * The board draws an entity when it lies inside the scope, every container between the scope and
 * it is open, and each of them shows the next step within its window. So: back out of the scope
 * as far as it and the entity's path agree; open what is closed on the way down; widen a window
 * that leaves the next step out — and where no window may reach it (past its cap), focus inside
 * that container instead, which draws what it holds whole.
 */
import type { Box } from '../layout/board'

export interface RevealInput {
  /** The containers above the entity, outermost first (as loaded). */
  path: readonly string[]
  /** Where the board is focused, outermost first. */
  scope: readonly string[]
  expanded: ReadonlySet<string>
  /** A container's children the board may draw, in the order its windows take them. */
  kidsOf: (id: string) => readonly string[]
  /** An open container's window: how many it shows, what Show more adds, the most it may show.
   *  Null while that is not known (not open yet): the plan opens it, and a next plan widens it. */
  windowOf: (id: string) => { window: number; step: number; max: number } | null
}

export interface RevealPlan {
  scope: readonly string[]
  /** Containers to open. */
  open: string[]
  /** Containers to widen: how many children each shows. */
  widen: Record<string, number>
}

export function revealPlan(id: string, { path, scope, expanded, kidsOf, windowOf }: RevealInput): RevealPlan {
  let depth = 0
  while (depth < scope.length && depth < path.length && scope[depth] === path[depth]) depth++
  let open: string[] = []
  let widen: Record<string, number> = {}
  for (let i = depth; i < path.length; i++) {
    const container = path[i]
    const next = i + 1 < path.length ? path[i + 1] : id
    if (!expanded.has(container)) open.push(container)
    const w = windowOf(container)
    if (!w) continue
    const index = kidsOf(container).indexOf(next)
    if (index >= 0 && index < w.window) continue
    if (index >= 0 && index < w.max) {
      // As Show more would: a step at a time, to the first window that holds it.
      widen[container] = Math.min(w.max, w.window + Math.ceil((index + 1 - w.window) / w.step) * w.step)
      continue
    }
    // No window reaches it: focused inside this container, what it holds is the top of the board,
    // drawn whole — and nothing above it needs opening.
    depth = i + 1
    open = []
    widen = {}
  }
  return { scope: path.slice(0, depth), open, widen }
}

/** Whether a plan changes nothing on a board. */
export const planIsDone = (plan: RevealPlan, scope: readonly string[]) =>
  plan.open.length === 0 && Object.keys(plan.widen).length === 0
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
