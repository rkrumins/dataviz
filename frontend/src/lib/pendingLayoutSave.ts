/**
 * The Context View canvas saves its layout on a short debounce. Something that is about to READ the
 * view's layout from the server (the Edit view wizard) flushes that pending save first, or it reads
 * the layout as it was before the last gesture — and writes that back on its own save.
 *
 * One canvas is mounted at a time; it registers its flush while mounted.
 */
let flusher: (() => Promise<void>) | null = null

/** Register the mounted canvas's flush. Returns the unregister. */
export function registerLayoutSaveFlusher(flush: () => Promise<void>): () => void {
  flusher = flush
  return () => { if (flusher === flush) flusher = null }
}

/** Send any layout edit still waiting on the canvas's debounce; resolves once it has settled. */
export async function flushPendingLayoutSave(): Promise<void> {
  try {
    await flusher?.()
  } catch {
    // The canvas reports its own save failure; a reader carries on with what the server has.
  }
}
