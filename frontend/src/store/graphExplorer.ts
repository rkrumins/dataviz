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
