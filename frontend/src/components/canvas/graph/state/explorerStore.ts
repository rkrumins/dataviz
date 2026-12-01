/**
 * What the reader has done with the board: which containers are open, how much of each is shown,
 * where they drilled in, and how the board is arranged. One store per mounted board (per view —
 * the router does not remount between two Graph views, so the board keys its provider by view).
 *
 * It never writes the canvas store, which stays the shared cache of what is loaded. Actions read
 * the state they change synchronously (`get()`), so a click is answered on the state it saw.
 */
import { createContext, useContext } from 'react'
import { createStore, useStore, type StoreApi } from 'zustand'
import type { Arrangement, FlowDirection } from '../model/types'

/** Children shown in a frame, and as rows, before a "+N more"; what each "Show more" adds; caps. */
export const WINDOW = { frame: 12, rows: 12, frameStep: 24, rowsStep: 25, frameMax: 200, rowsMax: 100 } as const

export interface ExplorerState {
  arrangement: Arrangement
  /** Reading direction per arrangement: Nested reads left to right, Tree top to bottom. */
  directions: Record<Arrangement, FlowDirection>
  expanded: ReadonlySet<string>
  /** Per container, how many of its children are shown (absent = the default window). */
  windows: Readonly<Record<string, number>>
  /** Drilled-in path, outermost first (empty = the whole board). */
  scope: readonly string[]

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
  setScope: (path: readonly string[]) => void
}

export type ExplorerStore = StoreApi<ExplorerState>

export function createExplorerStore(init: Partial<Pick<ExplorerState, 'arrangement' | 'directions' | 'expanded' | 'windows' | 'scope'>> = {}): ExplorerStore {
  return createStore<ExplorerState>()((set, get) => ({
    arrangement: init.arrangement ?? 'nested',
    directions: init.directions ?? { nested: 'LR', tree: 'TB' },
    expanded: init.expanded ?? new Set(),
    windows: init.windows ?? {},
    scope: init.scope ?? [],

    setArrangement: (arrangement) => set({ arrangement }),
    setDirection: (d) => set((s) => ({ directions: { ...s.directions, [s.arrangement]: d } })),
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
      const base = s.windows[id] ?? (display === 'rows' ? WINDOW.rows : WINDOW.frame)
      const step = display === 'rows' ? WINDOW.rowsStep : WINDOW.frameStep
      const max = display === 'rows' ? WINDOW.rowsMax : WINDOW.frameMax
      // Never past the cap — and, once everything is loaded, never past what there is.
      const next = Math.min(max, base + step, Math.max(base, loaded) + step)
      set({ windows: { ...s.windows, [id]: next } })
      return next
    },
    setScope: (scope) => set({ scope: [...scope] }),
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
