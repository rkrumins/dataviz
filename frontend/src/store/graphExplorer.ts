/**
 * The new Graph canvas (preview, `graphExplorerEnabled`): which views open on it, and where its
 * top-level feed stands.
 *
 * The first page of top-level entities is loaded by the shared hydration (CanvasRouter's), so the
 * canvas keeps its provider overlays and retries; the canvas pages on from the cursor kept here.
 */
import { create } from 'zustand'

/** The preview switch. */
export const GRAPH_EXPLORER_FEATURE = 'graphExplorerEnabled'

/** Top-level entities per page. */
export const EXPLORER_TOP_LEVEL_PAGE = 200

/** Whether a view of this layout type opens on the Graph canvas (any type the Hierarchy or the
 *  Context View doesn't take — the router's own fallback). */
export function opensGraphCanvas(layoutType: string | undefined): boolean {
  return layoutType !== 'hierarchy' && layoutType !== 'tree' && layoutType !== 'reference'
}

export interface TopLevelFeed {
  /** The view the feed belongs to: another view's cursor is never continued. */
  viewId: string | null
  /** Keyset cursor for the next page, or null when the server has no more. */
  cursor: string | null
  hasMore: boolean
  /** The server's best-effort total, null when it was not counted. */
  total: number | null
  /** A next page is being fetched. */
  loading: boolean
}

interface TopLevelFeedState extends TopLevelFeed {
  set: (feed: Partial<TopLevelFeed>) => void
  reset: (viewId: string | null) => void
}

const EMPTY: TopLevelFeed = { viewId: null, cursor: null, hasMore: false, total: null, loading: false }

export const useExplorerTopLevelFeed = create<TopLevelFeedState>()((set) => ({
  ...EMPTY,
  set: (feed) => set(feed),
  reset: (viewId) => set({ ...EMPTY, viewId }),
}))

interface BoardOptOutState {
  /** Views opened on the current Graph canvas instead of the new one. */
  views: ReadonlySet<string>
  optOut: (viewId: string) => void
  optIn: (viewId: string) => void
}

/**
 * Views a reader sent back to the current Graph canvas after the new one ran into a problem
 * ("Open on the current Graph canvas"), until they ask for the new one again. Kept in memory
 * for this visit only: a reload tries the new canvas again.
 */
export const useBoardOptOut = create<BoardOptOutState>()((set) => ({
  views: new Set<string>(),
  optOut: (viewId) => set((s) => (s.views.has(viewId) ? s : { views: new Set(s.views).add(viewId) })),
  optIn: (viewId) => set((s) => {
    if (!s.views.has(viewId)) return s
    const views = new Set(s.views)
    views.delete(viewId)
    return { views }
  }),
}))

/** Whether the reader sent this view back to the current Graph canvas. */
export function useBoardOptedOut(viewId: string | null | undefined): boolean {
  return useBoardOptOut((s) => viewId != null && s.views.has(viewId))
}
