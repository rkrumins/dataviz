/**
 * The new Graph canvas's own error boundary (preview).
 *
 * A board that falls over shows this in its place, under the versioning bar and the
 * restored-draft banner, which stay up: what happened, and two ways on — reload the canvas, or
 * open this view on the current Graph canvas for the rest of the visit. Each error is reported
 * to telemetry (`client.error`, surface `graph-board`), a few a page load at most.
 *
 * A chunk that failed to download offers a page reload instead: React keeps a failed import, so
 * remounting would fail the same way.
 *
 * It must not import the board: it stands in for the board's chunk when that fails to load.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, Copy, LayoutGrid, RefreshCw } from 'lucide-react'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { isChunkLoadError } from '@/lib/chunkLoadError'
import { reportClientError } from '@/lib/reportClientError'
import { useBoardOptOut } from '@/store/graphExplorer'

/** Where its reports say they came from. */
export const BOARD_ERROR_SURFACE = 'graph-board'

interface BoardErrorBoundaryProps {
  /** The view the board shows: reported with the error, and the one sent back on request. */
  viewId: string | null
  /** The board's own key: a new one (another revision, a rewritten draft) starts it over. */
  boardKey?: string
  children: ReactNode
}

export function BoardErrorBoundary({ viewId, boardKey, children }: BoardErrorBoundaryProps) {
  return (
    <ErrorBoundary
      resetKeys={[viewId, boardKey]}
      onError={(error, info) => {
        reportClientError(BOARD_ERROR_SURFACE, error, info, { viewId })
      }}
      fallback={(error, reset) => <BoardError error={error} viewId={viewId} onReload={reset} />}
    >
      {children}
    </ErrorBoundary>
  )
}

function BoardError({ error, viewId, onReload }: { error: Error; viewId: string | null; onReload: () => void }) {
  const chunk = isChunkLoadError(error)
  const [copied, setCopied] = useState(false)
  const details = `${error.name || 'Error'}: ${error.message}`
  const root = useRef<HTMLDivElement>(null)

  // Focus went with the board: give it to this panel, unless it is somewhere else already.
  useEffect(() => {
    const active = document.activeElement
    if (!active || active === document.body) root.current?.focus()
  }, [])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(details)
      setCopied(true)
    } catch {
      /* No clipboard here: the details are on screen to copy by hand. */
    }
  }

  return (
    <div
      ref={root}
      tabIndex={-1}
      role="alert"
      data-testid="board-error"
      className="w-full h-full flex overflow-y-auto bg-canvas p-6 outline-none"
    >
      <div className="m-auto flex flex-col items-center gap-4 max-w-lg text-center">
        <div className="w-12 h-12 rounded-full bg-amber-100 dark:bg-amber-950/40 flex items-center justify-center">
          <AlertTriangle className="w-6 h-6 text-amber-500" aria-hidden />
        </div>
        <h3 className="text-lg font-semibold text-ink">
          {chunk ? 'The new Graph canvas couldn’t be loaded' : 'The new Graph canvas ran into a problem'}
        </h3>
        <p className="text-sm text-ink-muted">
          {chunk
            ? 'Part of the app failed to download. This usually means the connection dropped, or a '
              + 'new version was released while this tab was open.'
            : 'Anything you’ve staged in a draft is kept. Reload the canvas to try again, or open '
              + 'this view on the current Graph canvas.'}
        </p>
        <div className="flex flex-wrap justify-center gap-2">
          <button
            type="button"
            className="btn-primary btn-md"
            onClick={chunk ? () => window.location.reload() : onReload}
          >
            <RefreshCw className="w-4 h-4" aria-hidden />
            {chunk ? 'Reload the page' : 'Reload the canvas'}
          </button>
          {viewId && (
            <button
              type="button"
              className="btn-secondary btn-md text-ink"
              onClick={() => useBoardOptOut.getState().optOut(viewId)}
            >
              <LayoutGrid className="w-4 h-4" aria-hidden />
              Open on the current Graph canvas
            </button>
          )}
        </div>
        <details className="w-full text-left text-xs text-ink-muted">
          <summary className="cursor-pointer select-none text-center focus-ring rounded">Details</summary>
          <div className="mt-2 rounded-lg border border-glass-border bg-canvas-elevated p-3 space-y-2">
            <p className="font-mono break-words text-ink">{details}</p>
            <button type="button" className="btn-ghost btn-sm" onClick={copy}>
              <Copy className="w-3.5 h-3.5" aria-hidden />
              {copied ? 'Copied' : 'Copy details'}
            </button>
          </div>
        </details>
      </div>
    </div>
  )
}

/**
 * Over the current Graph canvas, once a reader sent this view there: why, and the way back.
 */
export function BoardOptOutNotice({ viewId, className }: { viewId: string; className?: string }) {
  return (
    <div
      role="status"
      className={
        'flex items-center gap-3 rounded-xl border border-accent-lineage/25 bg-accent-lineage/[0.07] px-4 py-2.5 '
        + (className ?? '')
      }
    >
      <LayoutGrid className="w-4 h-4 shrink-0 text-accent-lineage" aria-hidden />
      <p className="flex-1 text-sm text-ink">
        This view is open on the current Graph canvas, after the new one ran into a problem.
      </p>
      <button
        type="button"
        className="btn-ghost btn-sm text-accent-lineage"
        onClick={() => useBoardOptOut.getState().optIn(viewId)}
      >
        Back to the new Graph canvas
      </button>
    </div>
  )
}
