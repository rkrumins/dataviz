/**
 * CanvasStatusChips — bottom-left cluster of glass pills surfacing data
 * that is LOADED but not visible on the canvas. The canvas must never
 * hide lineage silently; each chip names a category of hidden data,
 * explains why in its tooltip, and offers an action where one exists.
 *
 * Chips (each hidden when its count is zero):
 *  - "N flows outside this view" — flows from a drawn row whose other end
 *    is outside the view. Only a curated view has an outside: a view open
 *    to its whole data source counts none (useEdgeProjection).
 *  - "N entities not in any layer" — loaded nodes that matched no layer;
 *    popover lists them with click-through to the entity drawer.
 *  - "Showing X of Y underlying flows" — expanded aggregated edges whose
 *    underlying detail is truncated; button pages more in.
 *  - "N Domains aren't in this view" — top-level entities of the types the
 *    view is about that it doesn't place (UnplacedRootsChip): a column each,
 *    all into one column, or not now. Only for a view meant to show everything.
 *  - "Keep this view complete?" — in the same place, the one question a view
 *    that never said is asked when it holds every one of them (KeepCompleteChip).
 *  - "The X column's entity is gone" — a column whose entity this source
 *    doesn't hold, while it is folded or scrolled out of sight; Show.
 *  - "N placements point at entities no longer in this source" — entities
 *    placed in the view that this source doesn't hold now (deleted, given a
 *    new URN, or placed in another environment: from here it is only known
 *    that they aren't here); popover lists them and offers to clean them up,
 *    in a draft — or the way into one.
 *
 * Adaptive's "strongest N of M lines" is not here: it is the lineage guide at
 * the end of the layer strip (LineageGuide).
 *
 * Every relationship counted here is a FLOW (the placements chip counts
 * placements, not relationships): every one of these numbers
 * comes from `useEdgeProjection`, which drops containment edges in all
 * three of its sections, or from `useExternalDegrees`, which asks the
 * server for lineage types only. Nothing structural can reach a chip.
 *
 * Every count here names its unit too; the words come from
 * `connections/connectionUnits.ts` so no two chips can drift apart. The one
 * exception is the unresolved chip, which counts underlying flows (a
 * roll-up weighs every flow it stands for) and says so in its own words.
 *
 * Visual language matches the column overflow chips: rounded-full glass,
 * backdrop blur, soft border, quiet colors.
 */
import { useState } from 'react'
import * as PopoverPrimitive from '@radix-ui/react-popover'
import { Unlink, Layers, ListPlus, Focus, SearchX, Waypoints } from 'lucide-react'
import { cn } from '@/lib/utils'
import { InfoTooltip } from '../search/panel/builder-atoms/InfoTooltip'
import { unitMeaning, unitNoun } from './connections/connectionUnits'
import { UnplacedRootsChip, type UnplacedRootsChipProps } from './UnplacedRootsChip'
import { KeepCompleteChip, type KeepCompleteChipProps } from './KeepCompleteChip'

const CHIP_CLASS =
  'pointer-events-auto flex items-center gap-1.5 px-2.5 py-1 rounded-full backdrop-blur-md ' +
  'border border-black/10 dark:border-white/10 shadow-md text-[11px] font-medium text-ink-muted bg-canvas-elevated/80'

const UNASSIGNED_LIST_CAP = 50

/** A view-health offer's button: what repairs the view, said once, never done for the reader. */
export const HEALTH_ACTION_CLASS =
  'w-full px-2.5 py-1.5 rounded-md text-[11.5px] font-medium text-accent-lineage bg-accent-lineage/10 ' +
  'hover:bg-accent-lineage/15 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40'

/** A placement in the view whose entity this graph doesn't hold. */
export interface NotFoundPlacement {
  urn: string
  label: string
  layerName?: string
}

export interface UnassignedEntity {
  id: string
  label: string
  type?: string
}

export function CanvasStatusChips({
  unresolvedEdgeCount,
  unassignedEntities,
  onOpenEntity,
  aggDetailShown,
  aggDetailTotal,
  onLoadMoreDetail,
  viewScope = 'all',

  focusShown,
  focusTotal,
  onOpenFocusLens,
  searchShown,
  searchTotal,
  rootsLoaded,
  rootsHaveMore,
  onLoadMoreRoots,
  selectedExternal,
  onPreviewExternal,
  notFoundPlacements = [],
  onCleanUpNotFound,
  onOpenDraft,
  goneColumns = [],
  onShowColumn,
  unplacedRoots,
  keepComplete,
  canEdit = false,
}: {
  /** Flows from a drawn row whose other end is outside the view: none in a
   *  view open to its whole data source (useEdgeProjection). */
  unresolvedEdgeCount: number
  /** Loaded nodes that render in no layer. */
  unassignedEntities: UnassignedEntity[]
  onOpenEntity?: (id: string) => void
  /** Underlying-edge counts across truncated aggregated expansions (0 = none truncated). */
  aggDetailShown: number
  aggDetailTotal: number
  onLoadMoreDetail?: () => void
  /**
   * Scope of the active view. Views are subsets of a Data Source: in a
   * CURATED view, links to out-of-view entities are EXPECTED (the user
   * chose the subset), so the chips use neutral informational wording
   * instead of implying something is missing or broken.
   */
  viewScope?: 'all' | 'curated'

  /** Focus fan cap: strongest incident edges shown / node's full fan. */
  focusShown?: number
  focusTotal?: number
  onOpenFocusLens?: () => void
  /** A Connections search's lit lines: drawn (its own budget) / lit in all. */
  searchShown?: number
  searchTotal?: number
  /** Root pagination: top-level entities loaded so far; `rootsHaveMore`
   *  = the last page was full, so more likely exist beyond it. */
  rootsLoaded?: number
  rootsHaveMore?: boolean
  onLoadMoreRoots?: () => void
  /** Selected node's lineage OUTSIDE the curated view's scope (total
   *  degree − loaded degree). null = none or unknown — no chip. */
  selectedExternal?: { in: number; out: number } | null
  /** Feature-flagged: fetch + show the out-of-view partners in the Lens. */
  onPreviewExternal?: () => void
  /** Placements the load asked the graph for and didn't get: kept in the view, marked not found. */
  notFoundPlacements?: NotFoundPlacement[]
  /** In a draft: remove those placements, as one change. */
  onCleanUpNotFound?: () => void
  /** Outside a draft, for a reader who can open one: the way into it. */
  onOpenDraft?: () => void
  /** Columns whose entity is gone, out of sight (folded or scrolled away), in reading order. */
  goneColumns?: Array<{ id: string; name: string }>
  /** Bring a column into view. */
  onShowColumn?: (layerId: string) => void
  /** Top-level entities of the types the view is about that it doesn't place, and what to do. */
  unplacedRoots?: UnplacedRootsChipProps | null
  /** A view that never said whether it is meant to show everything, holding every one of them:
   *  keep it complete, or only what's here. Asked in the unplaced roots' place. */
  keepComplete?: KeepCompleteChipProps | null
  /** The viewer can edit the view. Without it the chips state the facts, and
   *  leave out what editing the view would do about them. */
  canEdit?: boolean
}) {
  const [unassignedOpen, setUnassignedOpen] = useState(false)
  const [notFoundOpen, setNotFoundOpen] = useState(false)

  const showUnresolved = unresolvedEdgeCount > 0
  const showUnassigned = unassignedEntities.length > 0
  const showAggDetail = aggDetailTotal > aggDetailShown && aggDetailShown > 0
  const showFocus = (focusTotal ?? 0) > (focusShown ?? 0) && (focusShown ?? 0) > 0
  const showSearch = (searchTotal ?? 0) > (searchShown ?? 0) && (searchShown ?? 0) > 0
  const showRoots = !!rootsHaveMore && (rootsLoaded ?? 0) > 0
  const showExternal = !!selectedExternal && (selectedExternal.in + selectedExternal.out) > 0
  const showNotFound = notFoundPlacements.length > 0
  const showGone = goneColumns.length > 0

  if (!showUnresolved && !showUnassigned && !showAggDetail && !showFocus && !showSearch && !showRoots && !showExternal && !showNotFound && !showGone && !unplacedRoots && !keepComplete) return null

  return (
    // Bottom-RIGHT, above the reserved dock band (--edge-legend-height) but
    // to the LEFT of the dock's own column — the bottom-left corner belongs
    // to the first layer column's cards, and a status surface must never
    // occlude data.
    //
    // Clear of the dock horizontally, not merely under it: the dock is w-80
    // at right:1rem (16px–336px from the edge) and paints an opaque body at
    // z-40, so a cluster right-aligned at right-3 was covered chip-for-chip
    // — 'Load more' and the unassigned-entities popover both dead — whenever
    // a panel was open. z-50 would not fix it; the chips would then paint
    // over the panel's own rows. 1rem dock offset + 20rem width + 0.5rem gap.
    <div
      className="absolute z-30 flex flex-col items-end gap-1.5 pointer-events-none"
      style={{
        bottom: 'calc(0.5rem + var(--edge-legend-height, 0px) + var(--trace-dock-height, 0px) + var(--selection-bar-height, 0px))',
        right: 'calc(1rem + 20rem + 0.5rem)',
      }}
      data-canvas-interactive
    >
      {showExternal && (
        <InfoTooltip
          side="right"
          content={
            <div>
              <p className="font-semibold mb-1">This entity has lineage beyond this view</p>
              <p className="text-ink-muted">
                {selectedExternal!.in.toLocaleString()} upstream and{' '}
                {selectedExternal!.out.toLocaleString()} downstream{' '}
                {unitNoun(selectedExternal!.in + selectedExternal!.out, 'flows')} exist in the
                data source but lead to entities outside this view&apos;s scope.
                That&apos;s expected for a curated view — it is NOT missing data.{' '}
                {canEdit ? 'Add those entities to the view, or run a Trace, to see them.' : 'Run a Trace to see them.'}
              </p>
            </div>
          }
        >
          <div className={CHIP_CLASS}>
            <Unlink className="w-3 h-3 text-sky-400/80" />
            <span>
              Selected: <span className="tabular-nums">{selectedExternal!.in.toLocaleString()}</span>↑{' '}
              <span className="tabular-nums">{selectedExternal!.out.toLocaleString()}</span>↓ outside this view
            </span>
            {onPreviewExternal && (
              <button
                type="button"
                className="ml-1 px-1.5 py-0.5 rounded-md text-accent-lineage hover:bg-accent-lineage/10 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
                onClick={onPreviewExternal}
              >
                Preview
              </button>
            )}
          </div>
        </InfoTooltip>
      )}

      {showRoots && (
        <InfoTooltip
          side="right"
          content={
            <div>
              <p className="font-semibold mb-1">More top-level entities exist</p>
              <p className="text-ink-muted">
                {rootsLoaded!.toLocaleString()} top-level entities are loaded so far
                and the last page came back full — the source likely has more.
                Loading is additive: nothing on the canvas is replaced.
              </p>
            </div>
          }
        >
          <div className={CHIP_CLASS}>
            <ListPlus className="w-3 h-3 text-sky-500/80" />
            <span>
              <span className="tabular-nums">{rootsLoaded!.toLocaleString()}</span> top-level loaded
            </span>
            {onLoadMoreRoots && (
              <button
                type="button"
                className="ml-1 px-1.5 py-0.5 rounded-md text-accent-lineage hover:bg-accent-lineage/10 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
                onClick={onLoadMoreRoots}
              >
                Load more
              </button>
            )}
          </div>
        </InfoTooltip>
      )}

      {showFocus && (
        <InfoTooltip
          side="right"
          content={
            <div>
              <p className="font-semibold mb-1">Large flow fan</p>
              <p className="text-ink-muted">
                The selection touches {focusTotal!.toLocaleString()}{' '}
                {unitNoun(focusTotal!, 'lines')} — showing the{' '}
                {focusShown!.toLocaleString()} strongest on canvas. The Lens lists every
                one, grouped and searchable.
              </p>
              <p className="text-ink-muted/70 mt-1">{unitMeaning('lines')}</p>
            </div>
          }
        >
          <div className={CHIP_CLASS}>
            <Focus className="w-3 h-3 text-accent-lineage/80" />
            <span>
              Strongest <span className="tabular-nums">{focusShown!.toLocaleString()}</span> of{' '}
              <span className="tabular-nums">{focusTotal!.toLocaleString()}</span>{' '}
              {unitNoun(focusTotal!, 'lines')}
            </span>
            {onOpenFocusLens && (
              <button
                type="button"
                className="ml-1 px-1.5 py-0.5 rounded-md text-accent-lineage hover:bg-accent-lineage/10 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
                onClick={onOpenFocusLens}
              >
                Open lens
              </button>
            )}
          </div>
        </InfoTooltip>
      )}

      {showSearch && (
        <InfoTooltip
          side="right"
          content={
            <div>
              <p className="font-semibold mb-1">More matched lines than the canvas draws</p>
              <p className="text-ink-muted">
                The search lights {searchTotal!.toLocaleString()} {unitNoun(searchTotal!, 'lines')} — drawing the{' '}
                {searchShown!.toLocaleString()} with the most matches. All Edges draws every one; the
                results list every connection.
              </p>
            </div>
          }
        >
          <div className={CHIP_CLASS}>
            <Waypoints className="w-3 h-3 text-accent-lineage/80" />
            <span>
              <span className="tabular-nums">{(searchTotal! - searchShown!).toLocaleString()}</span> more matched{' '}
              {unitNoun(searchTotal! - searchShown!, 'lines')} not drawn
            </span>
          </div>
        </InfoTooltip>
      )}

      {showUnresolved && (
        <InfoTooltip
          side="right"
          content={
            <div>
              <p className="font-semibold mb-1">
                {unresolvedEdgeCount.toLocaleString()} flow{unresolvedEdgeCount === 1 ? '' : 's'}{' '}
                lead outside this view
              </p>
              <p className="text-ink-muted">
                {canEdit ? <>
                  This view is a curated subset of the data source — these links
                  reference entities that aren&apos;t part of the view&apos;s
                  assignments. That&apos;s expected; add those entities to the
                  view to see the flows.
                </> : <>
                  This view is a curated subset of the data source — these flows
                  lead to entities it leaves out. That&apos;s expected.
                </>}
              </p>
            </div>
          }
        >
          <div className={CHIP_CLASS}>
            <Unlink className="w-3 h-3 text-sky-400/80" />
            <span className="tabular-nums">{unresolvedEdgeCount.toLocaleString()}</span>
            <span className="text-ink-muted/70">flows outside this view</span>
          </div>
        </InfoTooltip>
      )}

      {showUnassigned && (
        <PopoverPrimitive.Root open={unassignedOpen} onOpenChange={setUnassignedOpen}>
          <PopoverPrimitive.Trigger asChild>
            <button type="button" className={`${CHIP_CLASS} cursor-pointer hover:scale-105 active:scale-95 transition-transform`}>
              <Layers className={cn('w-3 h-3', viewScope === 'curated' ? 'text-sky-400/80' : 'text-amber-500/80')} />
              <span className="tabular-nums">{unassignedEntities.length.toLocaleString()}</span>
              <span className="text-ink-muted/70">
                {viewScope === 'curated' ? 'loaded entities not in this view' : 'entities not in any layer'}
              </span>
            </button>
          </PopoverPrimitive.Trigger>
          <PopoverPrimitive.Portal>
            <PopoverPrimitive.Content
              side="top"
              align="start"
              sideOffset={6}
              collisionPadding={8}
              className="z-[9999] w-72 flex flex-col max-h-[var(--radix-popover-content-available-height)] overflow-y-auto rounded-lg border border-glass-border/80 bg-canvas-elevated/95 backdrop-blur-md shadow-xl shadow-black/40 p-2"
            >
              <p className="px-1.5 pb-1.5 text-[10px] font-semibold uppercase tracking-wider text-ink-muted/60">
                {viewScope === 'curated'
                  ? (canEdit ? 'Loaded but not part of this view — assign to include' : 'Loaded but not part of this view')
                  : (canEdit ? 'Loaded but not rendered — assign to a layer to show' : 'Loaded but not in any layer')}
              </p>
              <div className="max-h-64 min-h-0 flex-1 overflow-y-auto custom-scrollbar">
                {unassignedEntities.slice(0, UNASSIGNED_LIST_CAP).map(e => (
                  <button
                    key={e.id}
                    type="button"
                    className="w-full text-left px-1.5 py-1 rounded-md hover:bg-white/[0.06] transition-colors flex items-center gap-2 min-w-0"
                    onClick={() => onOpenEntity?.(e.id)}
                  >
                    <span className="truncate text-[11.5px] text-ink">{e.label}</span>
                    {e.type && <span className="ml-auto flex-shrink-0 text-[9.5px] uppercase tracking-wider text-ink-muted/50">{e.type}</span>}
                  </button>
                ))}
              </div>
              {unassignedEntities.length > UNASSIGNED_LIST_CAP && (
                <p className="px-1.5 pt-1.5 text-[10px] text-ink-muted/60">
                  +{unassignedEntities.length - UNASSIGNED_LIST_CAP} more
                </p>
              )}
            </PopoverPrimitive.Content>
          </PopoverPrimitive.Portal>
        </PopoverPrimitive.Root>
      )}

      {unplacedRoots ? <UnplacedRootsChip {...unplacedRoots} /> : keepComplete && <KeepCompleteChip {...keepComplete} />}

      {showGone && (
        <div className={CHIP_CLASS}>
          <Unlink className="w-3 h-3 text-amber-500" />
          <span>
            {goneColumns.length === 1
              ? `The ${goneColumns[0].name} column\u2019s entity is gone`
              : `${goneColumns.length.toLocaleString()} columns\u2019 entities are gone`}
          </span>
          {onShowColumn && (
            <button
              type="button"
              aria-label={`Show the ${goneColumns[0].name} column`}
              className="ml-1 px-1.5 py-0.5 rounded-md text-accent-lineage hover:bg-accent-lineage/10 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
              onClick={() => onShowColumn(goneColumns[0].id)}
            >
              Show
            </button>
          )}
        </div>
      )}

      {showNotFound && (
        <PopoverPrimitive.Root open={notFoundOpen} onOpenChange={setNotFoundOpen}>
          <PopoverPrimitive.Trigger asChild>
            <button type="button" className={`${CHIP_CLASS} cursor-pointer hover:scale-105 active:scale-95 transition-transform`}>
              <SearchX className="w-3 h-3 text-amber-500" />
              {/* The space is for screen readers: the flex gap separates them on screen. */}
              <span className="tabular-nums">{notFoundPlacements.length.toLocaleString()}</span>{' '}
              <span>
                {notFoundPlacements.length === 1
                  ? 'placement points at an entity no longer in this source'
                  : 'placements point at entities no longer in this source'}
              </span>
            </button>
          </PopoverPrimitive.Trigger>
          <PopoverPrimitive.Portal>
            <PopoverPrimitive.Content
              side="top"
              align="start"
              sideOffset={6}
              collisionPadding={8}
              className="z-[9999] w-80 flex flex-col max-h-[var(--radix-popover-content-available-height)] overflow-y-auto rounded-lg border border-glass-border bg-canvas-elevated shadow-xl shadow-black/40 p-2"
            >
              <p className="px-1.5 text-[11.5px] font-semibold text-ink">Placed here, but not in this source</p>
              <p className="px-1.5 pt-0.5 pb-2 text-[11px] text-ink-muted leading-relaxed">
                This source doesn’t hold these entities now — they may have been deleted, given a new URN, or
                placed in another environment. Until they’re cleaned up they stay placed, and show again if they
                come back.
              </p>
              <div className="max-h-64 min-h-0 flex-1 overflow-y-auto custom-scrollbar">
                {notFoundPlacements.slice(0, UNASSIGNED_LIST_CAP).map(p => (
                  <div key={p.urn} className="px-1.5 py-1 flex items-center gap-2 min-w-0" title={p.urn}>
                    <span className="truncate text-[11.5px] text-ink">{p.label}</span>
                    {p.layerName && <span className="ml-auto flex-shrink-0 text-[10px] text-ink-muted">{p.layerName}</span>}
                  </div>
                ))}
              </div>
              {notFoundPlacements.length > UNASSIGNED_LIST_CAP && (
                <p className="px-1.5 pt-1.5 text-[10px] text-ink-muted">
                  +{(notFoundPlacements.length - UNASSIGNED_LIST_CAP).toLocaleString()} more
                </p>
              )}
              {(onCleanUpNotFound || onOpenDraft) && (
                <div className="mt-2 pt-2 px-1.5 border-t border-glass-border/60">
                  {onCleanUpNotFound && (
                    <p className="pb-2 text-[11px] text-ink-muted leading-relaxed">
                      {`Removes ${notFoundPlacements.length === 1 ? 'this placement' : `these ${notFoundPlacements.length.toLocaleString()} placements`} from this view, as one change you can undo. The data is unchanged.`}
                    </p>
                  )}
                  <button
                    type="button"
                    className={HEALTH_ACTION_CLASS}
                    onClick={() => {
                      setNotFoundOpen(false)
                      ;(onCleanUpNotFound ?? onOpenDraft)?.()
                    }}
                  >
                    {onCleanUpNotFound ? 'Clean them up' : 'Open a draft to clean them up'}
                  </button>
                </div>
              )}
            </PopoverPrimitive.Content>
          </PopoverPrimitive.Portal>
        </PopoverPrimitive.Root>
      )}

      {showAggDetail && (
        <div className={CHIP_CLASS}>
          <ListPlus className="w-3 h-3 text-sky-500/80" />
          <span>
            Showing <span className="tabular-nums">{aggDetailShown.toLocaleString()}</span> of{' '}
            <span className="tabular-nums">{aggDetailTotal.toLocaleString()}</span>{' '}
            {unitNoun(aggDetailTotal, 'flows')}
          </span>
          {onLoadMoreDetail && (
            <button
              type="button"
              className="ml-1 px-1.5 py-0.5 rounded-md text-accent-lineage hover:bg-accent-lineage/10 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
              onClick={onLoadMoreDetail}
            >
              Load more
            </button>
          )}
        </div>
      )}
    </div>
  )
}
