/**
 * What the reader has done with the board: which containers are open, how much of each is shown,
 * where they drilled in, how the board is arranged and the cards they moved by hand. One store
 * per mounted board (per view — the router does not remount between two Graph views, so the board
 * keys its provider by view). It is what a saved arrangement saves (`arrangement.ts`).
 *
 * It never writes the canvas store, which stays the shared cache of what is loaded. Actions read
 * the state they change synchronously (`get()`), so a click is answered on the state it saw.
 */
import { createContext, useContext } from 'react'
import { createStore, useStore, type StoreApi } from 'zustand'
import type { GraphArrangement } from '@/types/schema'
import { TOP, type Arrangement, type Containment, type FlowDirection } from '../model/types'

/** A card moved by hand: where it sits, relative to what holds it. */
export interface Point { x: number; y: number }
/** Cards moved by hand, keyed `pinKey(container, card)`. */
export type Pins = Readonly<Record<string, Point>>
/** The key a card moved by hand is kept under: per container, so a card moved inside one
 *  container keeps its place there (`__top__`: the top of the board). */
export const pinKey = (containerId: string | null, id: string) => `${containerId ?? TOP}>${id}`

/** Children shown in a frame, and as rows, before a "+N more"; what each "Show more" adds; caps. */
export const WINDOW = { frame: 12, rows: 12, frameStep: 24, rowsStep: 25, frameMax: 200, rowsMax: 100 } as const

/** A container's window after Show more, from its window (absent: the default) and how many of its
 *  children are loaded: never past the cap — and, once everything is loaded, never past what there
 *  is. */
export function nextWindow(base: number | undefined, display: 'frame' | 'rows', loaded: number): number {
  const from = base ?? (display === 'rows' ? WINDOW.rows : WINDOW.frame)
  const step = display === 'rows' ? WINDOW.rowsStep : WINDOW.frameStep
  const max = display === 'rows' ? WINDOW.rowsMax : WINDOW.frameMax
  return Math.min(max, from + step, Math.max(from, loaded) + step)
}

/** A child drawn beside its container's window: `[container, child]` (`TOP`: the top of the board). */
export type Kept = readonly [string, string]
/** The most children kept beside one container's window, and in all (the oldest go first). */
export const KEPT_PER_CONTAINER = 24
export const KEPT_MAX = 500

/** Per container (`TOP`: the top of the board), the children kept beside its window. */
export function keptIndex(kept: readonly Kept[]): ReadonlyMap<string, ReadonlySet<string>> {
  const index = new Map<string, Set<string>>()
  for (const [container, id] of kept) {
    const set = index.get(container)
    if (set) set.add(id)
    else index.set(container, new Set([id]))
  }
  return index
}

export interface ExplorerState {
  arrangement: Arrangement
  /** Reading direction per arrangement: Islands reads left to right, Tree top to bottom (Flow
   *  always left to right). */
  directions: Record<Containment, FlowDirection>
  expanded: ReadonlySet<string>
  /** Per container, how many of its children are shown (absent = the default window). */
  windows: Readonly<Record<string, number>>
  /** Drilled-in path, outermost first (empty = the whole board). */
  scope: readonly string[]
  /** Cards moved by hand, per arrangement (Flow lays itself out: none). */
  pins: Readonly<Record<Containment, Pins>>
  /** Children a reveal drew beside their container's window, oldest first — so going to one deep in
   *  a container of thousands draws it, not the thousands before it. For this session only: a saved
   *  arrangement does not carry them. */
  kept: readonly Kept[]

  setArrangement: (a: Arrangement) => void
  setDirection: (d: FlowDirection) => void
  /** Open or close one container; returns whether it is open now. */
  toggle: (id: string) => boolean
  open: (ids: readonly string[]) => void
  close: (ids: readonly string[]) => void
  closeAll: () => void
  /** Replace the open set (a reveal opening a whole path). */
  setExpanded: (next: ReadonlySet<string>) => void
  /** Show more of a container's children; returns the new window. */
  showMore: (id: string, display: 'frame' | 'rows', loaded: number) => number
  /** Show at least this many of each container's children (going to one past its window). */
  widen: (windows: Readonly<Record<string, number>>) => void
  /** Draw these children beside their container's window (null: the top of the board). */
  keep: (pairs: ReadonlyArray<readonly [string | null, string]>) => void
  setScope: (path: readonly string[]) => void
  /** Move a card by hand in the current arrangement. */
  pin: (key: string, at: Point) => void
  /** Let cards moved by hand go back to their place (Tidy up). */
  unpin: (keys: readonly string[]) => void
  /** Become a saved arrangement, all at once. */
  restore: (a: GraphArrangement) => void
  /** A draft's save gave its new entities their real ids (old → new): everything keyed by one —
   *  open, windows, the scope, cards moved by hand, kept children — follows it. */
  remap: (ids: ReadonlyMap<string, string>) => void
}

export type ExplorerStore = StoreApi<ExplorerState>

const DIRECTIONS: Record<Containment, FlowDirection> = { nested: 'LR', tree: 'TB' }
const NO_PINS: Readonly<Record<Containment, Pins>> = { nested: {}, tree: {} }

/** The reading direction an arrangement lays out in. */
export const directionOf = (s: Pick<ExplorerState, 'arrangement' | 'directions'>): FlowDirection =>
  s.arrangement === 'flow' ? 'LR' : s.directions[s.arrangement]

/** The explorer state a saved arrangement stands for. */
export function stateOf(a: GraphArrangement): Pick<ExplorerState, 'arrangement' | 'directions' | 'expanded' | 'windows' | 'scope' | 'pins'> {
  return {
    arrangement: a.arrangement,
    directions: { ...DIRECTIONS, ...a.directions },
    expanded: new Set(a.expanded),
    windows: { ...a.windows },
    scope: [...a.scope],
    pins: { nested: { ...a.pins?.nested }, tree: { ...a.pins?.tree } },
  }
}

/** The explorer state keyed by entity ids. */
type Keyed = Pick<ExplorerState, 'expanded' | 'windows' | 'scope' | 'pins' | 'kept'>

/** A pin key with its ids renamed: either half may be one (the key is `holder>card`). */
function remapPinKey(key: string, ids: ReadonlyMap<string, string>): string {
  for (let i = key.indexOf('>'); i >= 0; i = key.indexOf('>', i + 1)) {
    const holder = key.slice(0, i)
    const card = key.slice(i + 1)
    if (ids.has(holder) || ids.has(card)) return `${ids.get(holder) ?? holder}>${ids.get(card) ?? card}`
  }
  return key
}

/** Cards moved by hand, renamed — in their order (the newest wins a clash), or the same object when
 *  none is renamed. */
function remapPins(pins: Pins, ids: ReadonlyMap<string, string>): Pins {
  const keys = Object.keys(pins)
  const renamed = keys.map((k) => remapPinKey(k, ids))
  if (renamed.every((k, i) => k === keys[i])) return pins
  return Object.fromEntries(renamed.map((k, i) => [k, pins[keys[i]]]))
}

/** What renaming entities (old → new id) changes in the explorer state: only the parts that hold
 *  one of them, each renamed; the rest keep their identity. */
export function remapExplorer(s: Keyed, ids: ReadonlyMap<string, string>): Partial<Keyed> {
  const out: Partial<Keyed> = {}
  if (ids.size === 0) return out
  const to = (id: string) => ids.get(id) ?? id
  const olds = [...ids.keys()]
  if (olds.some((id) => s.expanded.has(id))) out.expanded = new Set([...s.expanded].map(to))
  if (olds.some((id) => id in s.windows)) out.windows = Object.fromEntries(Object.entries(s.windows).map(([id, n]) => [to(id), n]))
  if (s.scope.some((id) => ids.has(id))) out.scope = s.scope.map(to)
  const nested = remapPins(s.pins.nested, ids)
  const tree = remapPins(s.pins.tree, ids)
  if (nested !== s.pins.nested || tree !== s.pins.tree) out.pins = { nested, tree }
  if (s.kept.some(([c, id]) => ids.has(c) || ids.has(id))) out.kept = s.kept.map(([c, id]): Kept => [to(c), to(id)])
  return out
}

export function createExplorerStore(init?: GraphArrangement | null): ExplorerStore {
  const start = init ? stateOf(init) : null
  return createStore<ExplorerState>()((set, get) => ({
    arrangement: start?.arrangement ?? 'nested',
    directions: start?.directions ?? DIRECTIONS,
    expanded: start?.expanded ?? new Set(),
    windows: start?.windows ?? {},
    scope: start?.scope ?? [],
    pins: start?.pins ?? NO_PINS,
    kept: [],

    setArrangement: (arrangement) => set({ arrangement }),
    setDirection: (d) => set((s) => (s.arrangement === 'flow' ? s : { directions: { ...s.directions, [s.arrangement]: d } })),
    toggle: (id) => {
      const next = new Set(get().expanded)
      const open = !next.has(id)
      if (open) next.add(id)
      else next.delete(id)
      set({ expanded: next })
      return open
    },
    open: (ids) => {
      const cur = get().expanded
      if (ids.every((id) => cur.has(id))) return
      set({ expanded: new Set([...cur, ...ids]) })
    },
    close: (ids) => {
      const cur = get().expanded
      if (!ids.some((id) => cur.has(id))) return
      const next = new Set(cur)
      for (const id of ids) next.delete(id)
      set({ expanded: next })
    },
    closeAll: () => { if (get().expanded.size > 0) set({ expanded: new Set() }) },
    setExpanded: (next) => { if (next !== get().expanded) set({ expanded: new Set(next) }) },
    showMore: (id, display, loaded) => {
      const s = get()
      const next = nextWindow(s.windows[id], display, loaded)
      set({ windows: { ...s.windows, [id]: next } })
      return next
    },
    widen: (wider) => {
      const cur = get().windows
      const grow = Object.entries(wider).filter(([id, n]) => n > (cur[id] ?? 0))
      if (grow.length > 0) set({ windows: { ...cur, ...Object.fromEntries(grow) } })
    },
    keep: (pairs) => {
      if (pairs.length === 0) return
      const fresh = pairs.map(([c, id]): Kept => [c ?? TOP, id])
      const isFresh = new Set(fresh.map(([c, id]) => `${c}>${id}`))
      if (get().kept.filter(([c, id]) => isFresh.has(`${c}>${id}`)).length === isFresh.size) return
      // Kept again: moved to the newest.
      const all = [...get().kept.filter(([c, id]) => !isFresh.has(`${c}>${id}`)), ...fresh]
      const per = new Map<string, number>()
      const next: Kept[] = []
      for (let i = all.length - 1; i >= 0 && next.length < KEPT_MAX; i--) {
        const n = per.get(all[i][0]) ?? 0
        if (n >= KEPT_PER_CONTAINER) continue
        per.set(all[i][0], n + 1)
        next.push(all[i])
      }
      set({ kept: next.reverse() })
    },
    setScope: (scope) => set({ scope: [...scope] }),
    pin: (key, at) => set((s) => {
      if (s.arrangement === 'flow') return s
      // Kept last: the card moved most recently wins a clash with an older one.
      const rest = { ...s.pins[s.arrangement] }
      delete rest[key]
      return { pins: { ...s.pins, [s.arrangement]: { ...rest, [key]: at } } }
    }),
    unpin: (keys) => {
      const s = get()
      if (s.arrangement === 'flow') return
      const cur = s.pins[s.arrangement]
      if (!keys.some((k) => k in cur)) return
      const next = { ...cur }
      for (const k of keys) delete next[k]
      set({ pins: { ...s.pins, [s.arrangement]: next } })
    },
    restore: (a) => set(stateOf(a)),
    remap: (ids) => {
      const next = remapExplorer(get(), ids)
      if (Object.keys(next).length > 0) set(next)
    },
  }))
}

export const ExplorerStoreContext = createContext<ExplorerStore | null>(null)

function useExplorerStoreApi(): ExplorerStore {
  const store = useContext(ExplorerStoreContext)
  if (!store) throw new Error('useExplorer must be used inside the board’s ExplorerStoreContext')
  return store
}

/** Read the board's explorer state with a selector (re-renders only when its answer changes). */
export function useExplorer<T>(selector: (s: ExplorerState) => T): T {
  return useStore(useExplorerStoreApi(), selector)
}

/** The store itself, for actions and reads outside render. */
export function useExplorerApi(): ExplorerStore {
  return useExplorerStoreApi()
}
