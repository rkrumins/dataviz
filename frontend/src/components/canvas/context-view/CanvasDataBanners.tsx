/**
 * CanvasDataBanners — what a canvas says when the data it draws came back
 * short, behind or stale: the full-width banners of its status stack
 * (CanvasStatusStack's children), most important first.
 *
 * The Context View's, moved out of it unchanged so the Graph board says the
 * same things in the same words. Each canvas keeps the hooks that act on these
 * conditions (useSourceChangedRefresh, useFailoverRetry, useProjectionCatchUp)
 * and passes what they read; the values only the banners read are derived
 * here.
 */
import { Link } from 'react-router-dom'
import { usePermission } from '@/store/auth'
import { graphStoreLimitsPath } from '@/components/admin/shared/aggregationKnobs'
import { StaleDataBanner } from '@/components/insights/StaleDataBanner'
import { SubsetIssueBanner, type SubsetIssue } from '@/features/search-views/SubsetIssueBanner'
import { catchUpMessage, type ProjectionCatchUp } from '@/hooks/useProjectionCatchUp'
import type { AggregatedDegradedDetail } from '@/providers/GraphDataProvider'

export function CanvasDataBanners({
  aggregationTruncated,
  aggregationStaleReason,
  aggregationDegradedDetail,
  aggregationError,
  retryAggregated,
  projectionCatchUp,
  edgeFetchFailures,
  edgesTruncated,
  retryEdges,
  scopeWsId,
  dataSourceId,
  noContainmentTypes,
  subsetIssue,
}: {
  /** The roll-ups' answer was capped at its size (useAggregatedLineage). */
  aggregationTruncated: boolean
  /** Why the roll-ups' answer is short or old, when it is. */
  aggregationStaleReason: string | null
  /** What a read cut short under the store's pressure said of itself. */
  aggregationDegradedDetail: AggregatedDegradedDetail | null
  /** The roll-ups for some rows could not be loaded after every retry. */
  aggregationError: string | null
  retryAggregated: () => Promise<void>
  /** The source's read cache trails its published history (useProjectionCatchUp). */
  projectionCatchUp: ProjectionCatchUp
  /** Raw edge reads that failed and were swallowed (the canvas store). */
  edgeFetchFailures: number
  /** A raw edge read came back at its cap (the canvas store). */
  edgesTruncated: boolean
  retryEdges: () => Promise<void>
  scopeWsId: string | null
  dataSourceId: string | null
  /** The ontology names no containment types, though the canvas holds relationships. */
  noContainmentTypes: boolean
  /** Why a subset view's matches can't be listed, when they can't. */
  subsetIssue: SubsetIssue | null
}) {
  // A loss under the graph store's per-query pressure has its own banner
  // (below) and is never an integrity reason: the projector is not behind.
  const readPressure = aggregationStaleReason === 'query_memory' || aggregationStaleReason === 'timeout'
    ? aggregationStaleReason : null
  const isSystemAdmin = usePermission('system:admin')

  // The graph store node holding this graph is being replaced (a pod
  // rotation, a promotion). Unlike every other stale reason this one clears
  // itself in seconds, so the board keeps the rollups it has, says what is
  // happening, and asks again on its own — no Retry button, and none of the
  // 30s "Circuit open" wall this used to be.
  const reconnecting = aggregationStaleReason === 'failing_over'

  // The summaries — the connections between collapsed items — the answer
  // lacks, when the source is not simply behind (the banner above says that
  // better): 'missing' when the source has none, or only ones an older
  // version built; 'partial' when a read could not finish them (a branch's
  // derived roll-ups hit their scope or hop bound, or part of the read
  // failed). Neither is a cap the reader can narrow their way out of.
  const summariesGap = projectionCatchUp.catchingUp ? null
    : aggregationStaleReason === 'unmaterialized' || aggregationStaleReason === 'legacy_cells' ? 'missing'
      : aggregationStaleReason === 'derive_scope_cap' || aggregationStaleReason === 'derive_hop_bound'
        || aggregationStaleReason === 'degraded' ? 'partial'
        : null

  return (
    <>
      {/* Connections-still-catching-up banner — THE EXPLANATION THAT WAS
          MISSING. When a source's read cache trails its published history,
          main reads fall back to the version log and the connections
          between items largely stop being drawn. Before this, that looked
          exactly like a correct, nearly-empty answer: cards on the board,
          no wires, nothing said. It sits ABOVE the truncation banner and
          suppresses that banner's "narrow the selection" advice, which is
          wrong here — narrowing the selection cannot recover connections
          the source is not serving yet. Plain language only: no
          "projection", "watermark", "commit seq" or "rollup" on the board.
          In normal flow inside [data-canvas-body], like every banner here,
          so the columns are pushed down rather than covered — it reserves
          no floating band and needs no --*-height. */}
      {projectionCatchUp.catchingUp && (
        <div
          data-canvas-interactive
          data-testid="lineage-catching-up"
          role="status"
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 dark:text-amber-400 text-xs flex items-start gap-2"
        >
          <span className="font-medium shrink-0">Connections are still catching up.</span>
          <span>{catchUpMessage(projectionCatchUp.commitsBehind)}</span>
        </div>
      )}
      {/* Summaries banner — ONE, and plain: the lines between collapsed
          items come from summaries the source builds, and without them a
          collapsed item shows no line and nothing says why. Opening an
          item is what the reader can do; building them is the source's
          job, so there is no button. */}
      {summariesGap && (
        <div
          data-canvas-interactive
          data-testid="canvas-summaries-banner"
          role="status"
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 dark:text-amber-400 text-xs flex items-center gap-2"
        >
          {summariesGap === 'missing'
            ? 'Connections between collapsed items haven’t been summarised for this source yet — open an item to see the connections inside it.'
            : 'Some connections between collapsed items could not be summarised — open an item to see them.'}
        </div>
      )}
      {/* Aggregation truncation banner — backend signal that the visible
          edge set was capped. The "computing" and "last computed Xh ago"
          banners were removed: the materialization-triggered flag was
          sticky after first paint and the staleness banner fired even
          for fresh aggregations. Trust the data already on canvas. Only
          for a cap on the answer's size: an answer short for a reason the
          banners above name is not helped by narrowing. */}
      {((aggregationTruncated && !projectionCatchUp.catchingUp && !readPressure && !summariesGap) || edgesTruncated) && (
        <div
          data-canvas-interactive
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
        >
          <span className="font-medium">Showing the largest relationships — narrow the selection to see more.</span>
        </div>
      )}
      {/* Read-pressure banner — the graph store refused part of this read
          at its per-query memory ceiling or time limit, after the read
          narrowed its pages and batches as far as it goes. What it could
          read is on the canvas; the fix is the selection, or the node's
          limits, which a system administrator can adjust in place. */}
      {readPressure && (
        <div
          data-canvas-interactive
          data-testid="canvas-read-pressure-banner"
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
        >
          <span className="font-medium">
            {readPressure === 'query_memory'
              ? 'The graph store refused part of this read at its per-query memory limit'
              : 'The graph store timed out on part of this read'}
            {' — showing what it could read after narrowing.'}
          </span>
          <span>
            {readPressure === 'query_memory'
              ? 'Narrow the selection, or raise the per-query limit on the store.'
              : 'Narrow the selection, or raise the query time cap on the store.'}
          </span>
          {isSystemAdmin && aggregationDegradedDetail?.endpoint && (
            <Link
              to={graphStoreLimitsPath(aggregationDegradedDetail.endpoint)}
              data-testid="canvas-read-pressure-link"
              className="ml-auto px-2 py-0.5 rounded-md border border-amber-500/40 font-semibold hover:bg-amber-500/10 transition-colors whitespace-nowrap"
            >
              Adjust graph store limits
            </Link>
          )}
        </div>
      )}
      {/* Reconnecting banner — the node holding this graph is restarting or
          failing over. Everything on screen is the last good answer and a
          fresh one is already on its way. */}
      {reconnecting && (
        <div
          data-canvas-interactive
          data-testid="canvas-provider-reconnecting-banner"
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-blue-500/10 border border-blue-500/40 text-blue-700 text-xs flex items-center gap-2"
        >
          <span className="font-medium">
            Reconnecting to the graph store — the node holding this graph is restarting.
          </span>
          <span>Showing the last answer; retrying automatically.</span>
        </div>
      )}
      {/* Served from the last-known-good copy. The header already arrives —
          ``X-Cache-Status: stale-fallback`` into useCacheStalenessStore —
          but nothing on the canvas subscribed to it, so a saved graph the
          backend keeps for a DAY was drawn with no indication at all. The
          pill says how long there has been no fresh answer; the copy is
          careful that this is the outage's age, not the drawing's. */}
      {!reconnecting && (
        <StaleDataBanner
          workspaceId={scopeWsId ?? undefined}
          dataSourceId={dataSourceId ?? undefined}
          subject="this canvas"
          className="mx-4 mt-2"
        />
      )}
      {/* Stale-source banner — a source-data change queued/ran a rebuild; the
          canvas keeps serving the previous rollup (stale-while-revalidate)
          and self-clears when the rebuild's epoch flip triggers a refetch. */}
      {aggregationStaleReason === 'source_changed' && (
        <div
          data-canvas-interactive
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-blue-500/10 border border-blue-500/40 text-blue-700 text-xs flex items-center gap-2"
        >
          <span className="font-medium">Source data changed — lineage is being recomputed. Showing the previous rollup.</span>
        </div>
      )}
      {/* Edge-fetch integrity banner — an edge query failed and was
          swallowed to keep nodes rendering; the canvas may be missing
          relationships. That fetch is the RAW one, structural edges
          included, so the banner uses the covering word rather than
          "flows". Retry refetches the edges among what is loaded, and
          the roll-ups still missing only when those are what failed —
          which is only once their own retries have run out. */}
      {(edgeFetchFailures > 0 || aggregationError) && (
        <div
          data-canvas-interactive
          className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
        >
          <span className="font-medium">Some relationships could not be loaded — the canvas may be incomplete.</span>
          <button
            className="ml-auto px-2 py-0.5 rounded-md border border-amber-500/40 font-semibold hover:bg-amber-500/10 transition-colors"
            onClick={() => {
              if (aggregationError) void retryAggregated()
              if (edgeFetchFailures > 0) void retryEdges()
            }}
          >
            Retry
          </button>
        </div>
      )}
      {/* Warning: missing ontology configuration */}
      {noContainmentTypes && (
        <div className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 text-amber-700 dark:text-amber-400 text-xs flex items-center gap-2">
          <span className="font-medium">No containment types configured.</span>
          <span className="text-amber-600 dark:text-amber-500">Hierarchy is disabled — all nodes appear flat. Configure your ontology to enable parent-child nesting.</span>
        </div>
      )}
      {/* A subset view whose matches can't be listed says why, above its columns. */}
      <SubsetIssueBanner issue={subsetIssue} />
    </>
  )
}
