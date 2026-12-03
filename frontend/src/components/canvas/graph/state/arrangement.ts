/**
 * Saving the board. A board's arrangement — how it is drawn, what is open, where the reader is
 * drilled into, how many of each container's children show, the cards moved by hand and the
 * camera — is a `GraphArrangement`: each reader's own is kept in their browser (the last 40 views
 * they arranged), and a view can carry a default for whoever has not arranged it yet (PUT
 * /views/{id}/arrangement). Opening a view takes the reader's own, else the view's default, else
 * the top level.
 *
 * Whatever is read back — from storage, or from a server — is sanitised to the shape and the
 * limits the server holds a default to, so a stale or tampered copy can never break a board.
 */
import type { GraphArrangement } from '@/types/schema'
import { WINDOW, type ExplorerState } from './explorerStore'
import { isTempUrn, TEMP_URN_PREFIX } from '../../context-view/assignmentMutations'

/** The server's limits (backend `GraphArrangement`). */
const MAX_IDS = 5000
const MAX_SCOPE = 64
const MAX_ID_LENGTH = 2048
/** The most children any window shows (a saved window past it would draw thousands of cards). */
const WINDOW_MOST = Math.max(WINDOW.frameMax, WINDOW.rowsMax)

export interface Camera { x: number; y: number; zoom: number }

const isId = (v: unknown): v is string => typeof v === 'string' && v.length > 0 && v.length <= MAX_ID_LENGTH
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const ARRANGEMENTS = ['nested', 'tree'] as const

/** The most recent `max` distinct ids. */
function ids(v: unknown, max: number): string[] {
  if (!Array.isArray(v)) return []
  return [...new Set(v.filter(isId))].slice(-max)
}

/** A saved arrangement as this board can use it, or null when it is none. */
export function sanitizeArrangement(raw: unknown): GraphArrangement | null {
  if (!record(raw) || raw.v !== 1) return null
  const directions: NonNullable<GraphArrangement['directions']> = {}
  if (record(raw.directions)) {
    for (const a of ARRANGEMENTS) {
      const d = raw.directions[a]
      if (d === 'LR' || d === 'TB') directions[a] = d
    }
  }
  const windows: Record<string, number> = {}
  if (record(raw.windows)) {
    for (const [id, n] of Object.entries(raw.windows).slice(-MAX_IDS)) {
      if (isId(id) && finite(n) && n >= 1 && n <= 10_000) windows[id] = Math.min(WINDOW_MOST, Math.round(n))
    }
  }
  const pins: NonNullable<GraphArrangement['pins']> = {}
  if (record(raw.pins)) {
    for (const a of ARRANGEMENTS) {
      const src = raw.pins[a]
      if (!record(src)) continue
      const kept: Record<string, { x: number; y: number }> = {}
      for (const [key, p] of Object.entries(src).slice(-MAX_IDS)) {
        if (isId(key) && record(p) && finite(p.x) && finite(p.y)) kept[key] = { x: p.x, y: p.y }
      }
      if (Object.keys(kept).length > 0) pins[a] = kept
    }
  }
  const vp = raw.viewport
  const viewport = record(vp) && finite(vp.x) && finite(vp.y) && finite(vp.zoom) && vp.zoom >= 0.01 && vp.zoom <= 4
    ? { x: vp.x, y: vp.y, zoom: vp.zoom }
    : undefined
  return {
    v: 1,
    arrangement: raw.arrangement === 'tree' || raw.arrangement === 'flow' ? raw.arrangement : 'nested',
    directions,
    expanded: ids(raw.expanded, MAX_IDS),
    scope: ids(raw.scope, MAX_SCOPE),
    windows,
    pins,
    ...(viewport ? { viewport } : {}),
    ...(typeof raw.savedAt === 'string' ? { savedAt: raw.savedAt.slice(0, 64) } : {}),
  }
}

/** The board as a saved arrangement. */
export function arrangementOf(s: Pick<ExplorerState, 'arrangement' | 'directions' | 'expanded' | 'windows' | 'scope' | 'pins'>, camera?: Camera): GraphArrangement {
  return {
    v: 1,
    arrangement: s.arrangement,
    directions: { ...s.directions },
    expanded: [...s.expanded].slice(-MAX_IDS),
    scope: [...s.scope].slice(-MAX_SCOPE),
    windows: Object.fromEntries(Object.entries(s.windows).slice(-MAX_IDS)),
    pins: {
      nested: Object.fromEntries(Object.entries(s.pins.nested).slice(-MAX_IDS)),
      tree: Object.fromEntries(Object.entries(s.pins.tree).slice(-MAX_IDS)),
    },
    ...(camera ? { viewport: { x: camera.x, y: camera.y, zoom: camera.zoom } } : {}),
    savedAt: new Date().toISOString(),
  }
}

/** An arrangement without the entities staged in a draft — for a view's default, which every
 *  reader opens, where a staged entity is one draft's alone. A scope through one ends above it. */
export function withoutStaged(a: GraphArrangement): GraphArrangement {
  const real = (id: string) => !isTempUrn(id)
  const cut = a.scope.findIndex((id) => !real(id))
  const pins = (p: Record<string, { x: number; y: number }> | undefined) =>
    p && Object.fromEntries(Object.entries(p).filter(([key]) => !key.includes(TEMP_URN_PREFIX)))
  return {
    ...a,
    expanded: a.expanded.filter(real),
    scope: cut < 0 ? a.scope : a.scope.slice(0, cut),
    windows: Object.fromEntries(Object.entries(a.windows).filter(([id]) => real(id))),
    ...(a.pins ? { pins: { nested: pins(a.pins.nested), tree: pins(a.pins.tree) } } : {}),
  }
}

/** Two arrangements show the same board (the camera and when it was saved aside). */
export function sameBoard(a: GraphArrangement | null | undefined, b: GraphArrangement | null | undefined): boolean {
  const key = (x: GraphArrangement | null | undefined) => {
    if (!x) return ''
    const sorted = (o: Record<string, unknown> = {}) => Object.keys(o).sort().map((k) => [k, o[k]])
    return JSON.stringify([
      x.arrangement, sorted(x.directions), [...x.expanded].sort(), x.scope, sorted(x.windows),
      sorted(x.pins?.nested), sorted(x.pins?.tree),
    ])
  }
  return key(a) === key(b)
}

// ── Each reader's own, in their browser ───────────────────────────

const PREFIX = 'nx:graph-arrangement:v1:'
const INDEX = `${PREFIX}index`
/** Views a reader's arrangements are kept for, most recently arranged first. */
const KEEP = 40

const slot = (userId: string | null | undefined, viewId: string) => `${PREFIX}${userId || 'anon'}:${viewId}`

/** The reader's own arrangement of a view, if they have one. */
export function readMine(userId: string | null | undefined, viewId: string): GraphArrangement | null {
  try {
    const raw = localStorage.getItem(slot(userId, viewId))
    return raw ? sanitizeArrangement(JSON.parse(raw)) : null
  } catch {
    return null
  }
}

/** Keep the reader's own arrangement of a view — and forget the oldest past the last 40. */
export function writeMine(userId: string | null | undefined, viewId: string, a: GraphArrangement): void {
  try {
    const key = slot(userId, viewId)
    localStorage.setItem(key, JSON.stringify(a))
    const index = JSON.parse(localStorage.getItem(INDEX) ?? '[]') as unknown
    const keys = [key, ...(Array.isArray(index) ? index.filter((k): k is string => typeof k === 'string' && k !== key) : [])]
    for (const old of keys.slice(KEEP)) localStorage.removeItem(old)
    localStorage.setItem(INDEX, JSON.stringify(keys.slice(0, KEEP)))
  } catch {
    // Storage full, or blocked: the board works on, unsaved.
  }
}

/** Forget the reader's own arrangement of a view (back to the view's default). */
export function forgetMine(userId: string | null | undefined, viewId: string): void {
  try {
    localStorage.removeItem(slot(userId, viewId))
  } catch {
    // Blocked: nothing was kept.
  }
}
