/**
 * The board's motion and zoom bands: how long a moved box glides (and how a glide is drawn — in
 * board coordinates, so a box glides straight into a container or out of one, on one clock outside
 * React), when motion is off, and which level of detail a zoom shows.
 */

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

/** What a painter is told on each frame of a glide: which boxes it draws anew, and where. */
export interface GlideFrame {
  /** The boxes drawn anew: those gliding — or, `done`, those that were. */
  readonly ids: ReadonlySet<string>
  /** Where a gliding box is drawn now; undefined: where the board put it. */
  at(id: string): Rect | undefined
  /** Where the board put a gliding box: where it is going. */
  to(id: string): Rect | undefined
  /** The glide is over (or another took its place): every box is where the board put it. */
  readonly done: boolean
}

export type GlidePainter = (frame: GlideFrame) => void

/** A glide's clock and frames: the browser's, or a test's. */
export interface GlideTimer {
  now(): number
  frame(callback: (time: number) => void): number
  cancel(handle: number): void
}

const browserTimer: GlideTimer = {
  now: () => performance.now(),
  frame: (callback) => requestAnimationFrame(callback),
  cancel: (handle) => cancelAnimationFrame(handle),
}

const sameBox = (a: Rect, b: Rect) => a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h

interface GlideRun {
  from: Map<string, Rect>
  to: Map<string, Rect>
  start: number
  ms: number
  frame: GlideFrame
}

/**
 * The board's glides, on one clock — outside React. Told where the board puts every box after a
 * change (`to`), it glides the boxes that moved from where they were drawn to there (all of them,
 * or the TWEEN_MAX nearest the middle of the view; the rest jump), eased, and tells its painters —
 * the cards, the lines, the branches — where they are drawn on each frame, and once more when it is
 * over. A change while a glide runs starts from where the boxes are then; one that sends no box
 * anywhere new (what a card says changed, not where it goes) lets it run on.
 */
export class Glide {
  /** Every box as last drawn. */
  private drawnNow = new Map<string, Rect>()
  private run: GlideRun | null = null
  private handle: number | null = null
  private readonly painters = new Set<GlidePainter>()
  private readonly watchers = new Set<() => void>()
  constructor(private readonly timer: GlideTimer = browserTimer) {}

  /** A glide is under way. */
  get active(): boolean { return this.run !== null }

  /** The clock's time. */
  now(): number { return this.timer.now() }

  /** The glide under way, as last painted; null when none is. */
  current(): GlideFrame | null { return this.run?.frame ?? null }

  /** Where a box is drawn now, gliding or not; undefined for one the board does not draw. */
  drawn(id: string): Rect | undefined { return this.drawnNow.get(id) }

  /** Every box, after a change. Those that moved glide there over `ms`, timed from `since` (when
   *  the change was made — the camera's glide began then), however late they are drawn; with
   *  `jump` (no motion, or a card in the reader's hand) every box is there at once. */
  to(boxes: ReadonlyMap<string, Rect>, { centre, ms, jump, since }: { centre: { x: number; y: number }; ms: number; jump?: boolean; since?: number }): void {
    const running = this.run
    if (running && !jump && !this.sendsAnywhereNew(boxes, running)) {
      // Nothing goes anywhere new: the glide runs on, and what arrived is drawn where it goes.
      const drawn = new Map(boxes)
      for (const id of running.to.keys()) {
        const at = this.drawnNow.get(id)
        if (at && drawn.has(id)) drawn.set(id, at)
      }
      this.drawnNow = drawn
      return
    }
    const moved = new Map<string, Rect>()
    if (!jump) {
      for (const [id, b] of boxes) {
        const was = this.drawnNow.get(id)
        if (was && !sameBox(was, b)) moved.set(id, was)
      }
    }
    const ended = this.finish()
    this.drawnNow = new Map(boxes)
    if (moved.size === 0) {
      if (ended) this.notify()
      return
    }
    const gliding = glideSet(moved, centre)
    const from = new Map<string, Rect>()
    const to = new Map<string, Rect>()
    for (const id of gliding) {
      from.set(id, moved.get(id)!)
      to.set(id, boxes.get(id)!)
      this.drawnNow.set(id, moved.get(id)!)
    }
    const ids: ReadonlySet<string> = gliding
    const frame: GlideFrame = { ids, at: (id) => (ids.has(id) ? this.drawnNow.get(id) : undefined), to: (id) => to.get(id), done: false }
    const now = this.timer.now()
    this.run = { from, to, start: Math.min(since ?? now, now), ms, frame }
    if (!ended) this.notify()
    this.tick(now)
  }

  /** Draws each frame (and the end) of every glide; returns how to stop. */
  paint(painter: GlidePainter): () => void {
    this.painters.add(painter)
    return () => { this.painters.delete(painter) }
  }

  /** Told when a glide starts or ends. */
  subscribe(watcher: () => void): () => void {
    this.watchers.add(watcher)
    return () => { this.watchers.delete(watcher) }
  }

  /** Some box goes somewhere other than where the glide under way (or the board) has it going. */
  private sendsAnywhereNew(boxes: ReadonlyMap<string, Rect>, run: GlideRun): boolean {
    for (const [id, b] of boxes) {
      const goal = run.to.get(id) ?? this.drawnNow.get(id)
      if (goal && !sameBox(goal, b)) return true
    }
    return false
  }

  private readonly tick = (time: number) => {
    const run = this.run
    if (!run) return
    if (this.handle !== null) this.timer.cancel(this.handle)
    this.handle = null
    // A frame's time can fall a moment before the glide began: never ease outside 0…1.
    const p = Math.min(1, Math.max(0, (time - run.start) / run.ms))
    if (p < 1) {
      this.paintAt(easeOut(p))
      this.handle = this.timer.frame(this.tick)
    } else if (this.finish()) this.notify()
  }

  private paintAt(e: number) {
    const run = this.run!
    for (const [id, a] of run.from) {
      // Gone from the board mid-glide: nothing to draw.
      if (!this.drawnNow.has(id)) continue
      const b = run.to.get(id)!
      this.drawnNow.set(id, { x: lerp(a.x, b.x, e), y: lerp(a.y, b.y, e), w: lerp(a.w, b.w, e), h: lerp(a.h, b.h, e) })
    }
    for (const p of this.painters) p(run.frame)
  }

  /** Ends the glide under way, painting its boxes where they go; false when none was. */
  private finish(): boolean {
    const run = this.run
    if (!run) return false
    if (this.handle !== null) this.timer.cancel(this.handle)
    this.handle = null
    this.run = null
    for (const [id, b] of run.to) if (this.drawnNow.has(id)) this.drawnNow.set(id, b)
    const frame: GlideFrame = { ids: run.frame.ids, at: () => undefined, to: (id) => run.to.get(id), done: true }
    for (const p of this.painters) p(frame)
    return true
  }

  private notify() {
    for (const w of this.watchers) w()
  }
}
