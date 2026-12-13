/**
 * SelectionBar — what the canvas is holding, and what will happen to it.
 *
 * A selection only exists here to be acted on, so the bar answers both
 * questions at once: WHICH entities are held (named, and removable one by
 * one — a count alone cannot be corrected), and WHAT each action will do
 * with them. Where the Focus Lens cannot take a multi-selection it says so
 * in words rather than presenting a dead button, because "why is this
 * greyed out" is the question a disabled control always leaves behind.
 *
 * It appears for a selection of SEVERAL — and for ONE where a click does not
 * open the entity's details (the Business view, by default: details on
 * demand). One entity whose drawer opens on the click is already fully
 * served: its row is highlighted, the drawer shows it, and the header's Trace
 * and Focus Lens act on it — a bar repeating that would be chrome with nothing
 * new to say. Where the drawer waits to be asked, the bar is how to ask:
 * Details, and nothing the header already offers.
 *
 * Docked bottom-centre over the columns, above the trace dock, and it
 * reserves its own band (`--selection-bar-height`) so a column's last row
 * can still scroll clear of it — see useBandReservation.
 *
 * During a trace it is the slim trace bar: what was picked on the trace can
 * be traced FROM (a new trace, the one on screen a Back away) or added to the
 * trace on screen, besides Details and Export, which only read.
 */
import { useRef, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import * as LucideIcons from 'lucide-react'

import { cn } from '@/lib/utils'
import { MOTION } from '@/lib/motion'
import { Kbd } from '@/components/ui/Kbd'
import { HoverTip } from '@/components/ui/HoverTip'
import { useBandReservation } from './useBandReservation'
import { RESUME_LABELS, type PausedRun } from './useExpandBelow'

/** How far the Context View's lane floats above the chrome under it (the
 *  trace dock, the layer strip). Part of the band the bar reserves: rows that
 *  stop at the bar's own height still end under it by this much. */
const LANE_LIFT_PX = 12
const reserveLane = (el: HTMLElement) => el.offsetHeight + LANE_LIFT_PX

/** Entities named in full before the rest are summarised. Four fits the bar
 *  at a narrow canvas width without wrapping; beyond that the count carries
 *  the meaning and the names stop earning their room. */
const NAMED_LIMIT = 4

const LINEAGE_PILL = 'inline-flex items-center gap-1 pl-1 pr-1.5 py-0.5 rounded-md text-[11px] font-medium tabular-nums whitespace-nowrap'

export interface SelectionBarProps {
  /** The held entities, in selection order. */
  nodeIds: readonly string[]
  /** Display name for an entity — falls back to the id when unresolved. */
  labelFor: (id: string) => string
  onRemove: (id: string) => void
  onClear: () => void
  /** Trace every held entity (the union of their lineage). Absent — trace
   *  switched off for this deployment — the action is not offered. */
  onTrace?: () => void
  /** Open the Focus Lens on the selection as a whole. Absent, not offered. */
  onOpenLens?: () => void
  /** Link the selection to other entities in one go. Only in a draft being
   *  edited — absent, the action is not offered. */
  onLink?: () => void
  /** Narrow the canvas to the selection and what it reaches. Absent — the
   *  preview is switched off — not offered. */
  onNarrow?: () => void
  /** The selection's combined lineage on the canvas: how many entities feed
   *  it and how many it feeds. Absent, or none either way, nothing is said. */
  lineage?: { upstream: number; downstream: number }
  /** Open the one held entity's details. Given only where a click does not
   *  open them; with it, a selection of one gets the bar. */
  onOpenDetails?: () => void
  /** Read — and, in a draft, edit — what several held entities share
   *  (the entity drawer, comparing them). Absent, not offered. */
  onOpenShared?: () => void
  /** The shared panel edits: the action reads "Compare & edit N", otherwise "Compare N". */
  sharedEditable?: boolean
  /** Open the AI assistant, which reads the held entities with the question. Absent — the
   *  assistant is switched off — not offered. */
  onAsk?: () => void
  /** Download the held entities with everything inside them, to edit offline and import back.
   *  Absent — no version control, or no right to export — not offered. */
  onExport?: () => void
  /** During a trace: trace again, from the held entities. Absent, not offered. */
  onTraceFrom?: () => void
  /** During a trace: add the held entities to the trace on screen. Absent when they are all in
   *  it already. */
  onAddToTrace?: () => void
  /** Why they cannot all be added (the trace's cap) — the action then says so, disabled. */
  addToTraceBlocked?: string | null
  /** Open what is inside the held entities, a level at a time or every level, and close it
   *  again (useExpandBelow). Absent when there is nothing either way. */
  expand?: ExpandControlProps
  /** Show the bar for ONE held entity too: where its actions are not otherwise to hand (a
   *  trace, whose cards are traced from here). */
  offerForOne?: boolean
  /** Where the bar's lane sits on a canvas other than the Context View, as position classes
   *  (`left-4 right-4 bottom-16`). Absent, the Context View's lane: above its trace dock and layer
   *  strip, short of its right-hand dock. */
  placementClassName?: string
  /** How the selection is changed on this canvas, in its own gestures. Absent, the Context View's
   *  rows: Cmd-click adds one, Shift-click adds a range. */
  hint?: ReactNode
}

export function SelectionBar({
  nodeIds,
  labelFor,
  onRemove,
  onClear,
  onTrace,
  onOpenLens,
  onLink,
  onNarrow,
  lineage,
  onOpenDetails,
  onOpenShared,
  sharedEditable = false,
  onAsk,
  onExport,
  onTraceFrom,
  onAddToTrace,
  addToTraceBlocked = null,
  expand,
  offerForOne = false,
  placementClassName,
  hint,
}: SelectionBarProps) {
  const ref = useRef<HTMLDivElement>(null)

  const count = nodeIds.length
  const single = count === 1
  const shown = count > 1 || (single && (!!onOpenDetails || offerForOne))
  // The bar mounts with the selection, after this component: `shown` keeps
  // the reservation with it, or a bar that appeared later reserved nothing.
  useBandReservation(ref, '--selection-bar-height', reserveLane, shown)
  const named = nodeIds.slice(0, NAMED_LIMIT)
  const rest = count - named.length
  const showLineage = !!lineage && lineage.upstream + lineage.downstream > 0

  return (
    <AnimatePresence>
      {shown && (
        <motion.div
          ref={ref}
          role="region"
          aria-label="Selected entities"
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 10 }}
          transition={MOTION.modalSpring}
          // Positioned as a LANE, not a centred pill. Three pieces of chrome
          // already own the bottom of the canvas and this has to clear all of
          // them: it stacks ABOVE the layer strip (which sits in the same band
          // as the trace dock), and stops short of the right-hand Data
          // loads / Flows column (w-80 at right-4) instead of sliding under it
          // — which is what put the Trace button out of reach.
          className={cn('absolute z-50 pointer-events-none flex justify-center', placementClassName ?? 'left-4')}
          style={placementClassName ? undefined : {
            right: 'calc(20rem + 1.75rem)',
            bottom: `calc(${LANE_LIFT_PX}px + var(--trace-dock-height, 0px) + var(--layer-strip-height, 0px))`,
          }}
        >
        <div
          className={cn(
            'pointer-events-auto max-w-full',
            'flex flex-wrap items-center gap-x-4 gap-y-2',
            'pl-4 pr-3 py-2.5 rounded-2xl',
            'bg-canvas-elevated backdrop-blur-xl',
            'border border-accent-lineage/35',
            'shadow-xl shadow-black/10 dark:shadow-black/40',
          )}
        >
          {/* What is held. The number is the one thing read at a glance, so it
              never gives way. */}
          <span className="flex items-baseline gap-1.5 shrink-0">
            <span className="text-lg font-semibold text-accent-lineage tabular-nums leading-none">
              {count}
            </span>
            <span className="text-xs text-ink-muted">{single ? 'entity' : 'entities'}</span>
          </span>

          {/* The rest of what is held takes only the room the actions leave
              (no basis of its own), up to all of its names before the hint
              gets any. So the names give way first, and the actions move to a
              line of their own only when even the count leaves them too little. */}
          <div className="flex items-center gap-2.5 min-w-0 basis-0 grow-[100] max-w-max -ml-1.5">

            {/* What they touch, together — in the colours the lines wear. */}
            {/* On a tight canvas (a panel open beside it) the pair gives way
                before the actions: it wraps onto a clipped second line and is
                gone whole, as the hint below does, rather than sliding under
                the buttons. */}
            {showLineage && (
              <span
                className="flex flex-wrap items-center h-[23px] min-w-0 overflow-hidden"
                title="Entities on the canvas that feed the selection, and that it feeds"
              >
                <span className="w-0 h-[23px]" aria-hidden />
                <span className="flex items-center gap-1 whitespace-nowrap">
                <span className={cn(LINEAGE_PILL, 'text-lineage-in bg-lineage-in/10 border border-lineage-in/25')}>
                  <LucideIcons.ArrowUpLeft className="w-3 h-3" strokeWidth={2.4} aria-hidden />
                  {lineage.upstream} in
                </span>
                <span className="text-ink-muted/60 text-[11px]" aria-hidden>·</span>
                <span className={cn(LINEAGE_PILL, 'text-lineage-out bg-lineage-out/10 border border-lineage-out/25')}>
                  <LucideIcons.ArrowDownRight className="w-3 h-3" strokeWidth={2.4} aria-hidden />
                  {lineage.downstream} out
                </span>
                </span>
              </span>
            )}

            <span className="h-4 w-px bg-glass-border shrink-0" aria-hidden />

            {/* Only whole names: one that no longer fits wraps onto the clipped
                second line rather than being squeezed to a sliver. */}
            <ul className="flex flex-wrap items-center gap-1.5 h-[29px] min-w-0 overflow-hidden">
              <li className="w-0 h-[29px]" aria-hidden />
              {named.map((id) => (
                <li key={id} className="min-w-0 max-w-[11rem]">
                  <span
                    className={cn(
                      'group inline-flex items-center gap-1 max-w-full',
                      'pl-2 pr-1 py-1 rounded-lg',
                      'bg-accent-lineage/10 border border-accent-lineage/25',
                    )}
                  >
                    <span className="truncate text-[11.5px] text-ink" title={labelFor(id)}>
                      {labelFor(id)}
                    </span>
                    <button
                      type="button"
                      onClick={() => onRemove(id)}
                      aria-label={`Remove ${labelFor(id)} from the selection`}
                      className={cn(
                        'shrink-0 p-0.5 rounded-md text-ink-muted',
                        'hover:bg-black/10 hover:text-ink dark:hover:bg-white/15',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                        'transition-colors duration-150',
                      )}
                    >
                      <LucideIcons.X className="w-3 h-3" strokeWidth={2.4} />
                    </button>
                  </span>
                </li>
              ))}
              {rest > 0 && (
                <li className="shrink-0 text-[11.5px] text-ink-muted whitespace-nowrap">
                  and {rest} more
                </li>
              )}
            </ul>
          </div>

          {/* How to change it, for the reader who found the bar before the
              gestures — in the room the names and actions leave, and only
              there: with too little, it wraps onto a clipped second line (the
              zero-width span holds the first) and is gone whole. */}
          <div className="flex flex-wrap items-center h-[18px] basis-0 grow min-w-0 overflow-hidden">
            <span className="w-0 h-[18px]" aria-hidden />
            <span className="flex items-center gap-1 text-[11px] text-ink-muted whitespace-nowrap">
              {hint ?? (
                <>
                  <Kbd shortcut="mod" /> click adds one
                  <span className="mx-0.5 text-ink-muted/60" aria-hidden>·</span>
                  <Kbd shortcut="shift" /> click adds a range
                </>
              )}
            </span>
          </div>

          {/* What will happen. Too wide to sit beside the count, they take a
              line of their own, and wrap within it on a canvas narrower still,
              rather than running past the bar's edge or over the count. */}
          <div className="flex flex-wrap items-center justify-end gap-2 ml-auto shrink-0 max-w-full">
            {single && onOpenDetails && (
              <button
                type="button"
                onClick={onOpenDetails}
                className={cn(
                  'flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-accent-lineage bg-accent-lineage/15 border border-accent-lineage/45',
                  'hover:bg-accent-lineage/25 hover:border-accent-lineage/65',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/50',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.PanelRightOpen className="w-3.5 h-3.5" strokeWidth={2.2} />
                Details
                <Kbd shortcut="enter" className="ml-0.5" />
              </button>
            )}
            {/* The way into the comparison, so it leads the group and wears the bar's primary
                look, as Details does for one. */}
            {!single && onOpenShared && (
              <HoverTip
                className="inline-flex"
                label={sharedEditable
                  ? 'See these side by side in the details panel, and change them together'
                  : 'See these side by side in the details panel'}
                detail={sharedEditable
                  ? 'What they share, and where they differ. Changes are staged for all of them'
                  : 'What they share, and where they differ'}
              >
                <button
                  type="button"
                  onClick={onOpenShared}
                  className={cn(
                    'flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-medium whitespace-nowrap',
                    'text-accent-lineage bg-accent-lineage/15 border border-accent-lineage/45',
                    'hover:bg-accent-lineage/25 hover:border-accent-lineage/65',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/50',
                    'transition-colors duration-150',
                  )}
                >
                  <LucideIcons.Columns3 className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
                  {sharedEditable ? `Compare & edit ${count}` : `Compare ${count}`}
                </button>
              </HoverTip>
            )}
            {!single && onLink && (
              <button
                type="button"
                onClick={onLink}
                title="Or drag the + on any selected card onto another card"
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-ink bg-black/[0.04] border border-glass-border dark:bg-white/[0.06]',
                  'hover:border-accent-lineage/45 hover:text-accent-lineage',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.Link2 className="w-3.5 h-3.5" strokeWidth={2.2} />
                Link…
              </button>
            )}
            {!single && onNarrow && (
              <button
                type="button"
                onClick={onNarrow}
                title="Show only these on the canvas, and what they reach"
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-ink bg-black/[0.04] border border-glass-border dark:bg-white/[0.06]',
                  'hover:border-accent-lineage/45 hover:text-accent-lineage',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.ScanSearch className="w-3.5 h-3.5" strokeWidth={2.2} />
                Narrow…
              </button>
            )}
            {onAsk && (
              <button
                type="button"
                onClick={onAsk}
                title={single ? 'Ask the AI assistant about this entity' : 'Ask the AI assistant about these'}
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-ink bg-black/[0.04] border border-glass-border dark:bg-white/[0.06]',
                  'hover:border-accent-lineage/45 hover:text-accent-lineage',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.Bot className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
                Ask AI
              </button>
            )}
            {/* The trace bar's own: trace again from these, or add them to this trace. */}
            {onAddToTrace && (
              <HoverTip
                className="inline-flex"
                label={addToTraceBlocked ?? (single ? 'Add it to the trace on screen' : 'Add them to the trace on screen')}
                detail={addToTraceBlocked ? 'Take a starting point out in the trace dock to make room' : 'The trace keeps what it shows, and walks these too'}
              >
                <button
                  type="button"
                  onClick={onAddToTrace}
                  disabled={!!addToTraceBlocked}
                  className={cn(
                    'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium whitespace-nowrap',
                    'text-ink bg-black/[0.04] border border-glass-border dark:bg-white/[0.06]',
                    'hover:border-accent-lineage/45 hover:text-accent-lineage',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                    'disabled:opacity-50 disabled:pointer-events-none',
                    'transition-colors duration-150',
                  )}
                >
                  <LucideIcons.ListPlus className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
                  Add to trace
                </button>
              </HoverTip>
            )}
            {onTraceFrom && (
              <HoverTip
                className="inline-flex"
                label={single ? 'Trace from this entity instead' : 'Trace from these instead'}
                detail="A new trace — Back in the trace dock returns to this one"
              >
                <button
                  type="button"
                  onClick={onTraceFrom}
                  className={cn(
                    'flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-medium whitespace-nowrap',
                    'text-accent-lineage bg-accent-lineage/15 border border-accent-lineage/45',
                    'hover:bg-accent-lineage/25 hover:border-accent-lineage/65',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/50',
                    'transition-colors duration-150',
                  )}
                >
                  <LucideIcons.GitBranch className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
                  {single ? 'Trace from here' : `Trace these ${count}`}
                </button>
              </HoverTip>
            )}
            {expand && <ExpandControl {...expand} />}
            {onExport && (
              <button
                type="button"
                onClick={onExport}
                title="Download these with everything inside them, to edit offline and import back"
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-ink bg-black/[0.04] border border-glass-border dark:bg-white/[0.06]',
                  'hover:border-accent-lineage/45 hover:text-accent-lineage',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.FileDown className="w-3.5 h-3.5" strokeWidth={2.2} />
                Export…
              </button>
            )}
            {!single && onOpenLens && (
              <button
                type="button"
                onClick={onOpenLens}
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-teal-700 dark:text-teal-300',
                  'bg-teal-500/10 border border-teal-500/35',
                  'hover:bg-teal-500/20 hover:border-teal-400/55',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-400/40',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.Focus className="w-3.5 h-3.5" strokeWidth={2.2} />
                Focus all {count}
              </button>
            )}
            {!single && onTrace && (
              <button
                type="button"
                onClick={onTrace}
                className={cn(
                  'flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-medium',
                  'text-accent-lineage bg-accent-lineage/15 border border-accent-lineage/45',
                  'hover:bg-accent-lineage/25 hover:border-accent-lineage/65',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/50',
                  'transition-colors duration-150',
                )}
              >
                <LucideIcons.Workflow className="w-3.5 h-3.5" strokeWidth={2.2} />
                Trace all {count}
              </button>
            )}
            <button
              type="button"
              onClick={onClear}
              className={cn(
                'px-2.5 py-1.5 rounded-xl text-[12.5px] text-ink-muted',
                'hover:bg-black/[0.05] hover:text-ink dark:hover:bg-white/[0.08]',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40',
                'transition-colors duration-150',
              )}
            >
              Clear
            </button>
          </div>
        </div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}

interface ExpandControlProps {
  /** Every level, or the next one only (a remembered preference). */
  allLevels: boolean
  onToggleAllLevels: () => void
  /** Absent when everything inside is open already. */
  onExpand?: () => void
  /** Absent when nothing inside is open. */
  onCollapse?: () => void
  /** "Collapse everything inside", or "Collapse" when only the rows themselves are open. */
  collapseLabel?: string
  /** A run is going: the control is the way to stop it. */
  running: boolean
  /** The run these started is paused at a checkpoint: the control is its choices — load more,
   *  load everything, or stop (`onCancel`). */
  paused?: Pick<PausedRun, 'message' | 'detail'> & { onResume: (how: 'more' | 'all') => void }
  onCancel: () => void
}

/** Expand — next level or all levels, the switch on the control itself — and
 *  Collapse everything inside; while a run goes, Stop; paused, its choices. */
function ExpandControl({ allLevels, onToggleAllLevels, onExpand, onCollapse, collapseLabel = 'Collapse everything inside', running, paused, onCancel }: ExpandControlProps) {
  const segment = cn(
    'flex items-center gap-1.5 py-1.5 text-[12.5px] font-medium whitespace-nowrap transition-colors duration-150',
    'text-ink hover:text-accent-lineage',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent-lineage/40',
  )
  if (paused) {
    return (
      <span role="group" aria-label={paused.message} className="flex items-center rounded-xl border border-glass-border bg-black/[0.04] dark:bg-white/[0.06] overflow-hidden">
        <HoverTip className="inline-flex" label={paused.message} detail={paused.detail}>
          <button type="button" onClick={() => paused.onResume('more')} className={cn(segment, 'pl-3 pr-2.5 rounded-l-xl')}>
            <LucideIcons.ChevronsDown className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
            {RESUME_LABELS.more}
          </button>
        </HoverTip>
        <HoverTip className="inline-flex" label="Open everything still closed" detail="Without pausing again">
          <button type="button" onClick={() => paused.onResume('all')} className={cn(segment, 'px-2.5 border-l border-glass-border')}>
            <LucideIcons.ArrowDownToLine className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
            {RESUME_LABELS.all}
          </button>
        </HoverTip>
        <HoverTip className="inline-flex" label={RESUME_LABELS.stop} detail="What has loaded stays open">
          <button type="button" onClick={onCancel} className={cn(segment, 'pl-2.5 pr-3 rounded-r-xl border-l border-glass-border')}>
            <LucideIcons.CircleStop className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
            {RESUME_LABELS.stop}
          </button>
        </HoverTip>
      </span>
    )
  }
  if (running) {
    return (
      <button
        type="button"
        onClick={onCancel}
        className={cn(segment, 'px-3 rounded-xl border border-glass-border bg-black/[0.04] dark:bg-white/[0.06]')}
      >
        <LucideIcons.CircleStop className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
        Stop opening
      </button>
    )
  }
  return (
    <span role="group" aria-label="Open what is inside" className="flex items-center rounded-xl border border-glass-border bg-black/[0.04] dark:bg-white/[0.06] overflow-hidden">
      {onExpand && (
        <>
          <HoverTip
            className="inline-flex"
            label={allLevels ? 'Open every level inside these' : 'Open the next level inside these'}
            detail={allLevels
              ? 'A level at a time, pausing every 2,000 entities loaded'
              : 'Each press opens the level below the last'}
            shortcut="⇧→"
          >
            <button type="button" onClick={onExpand} className={cn(segment, 'pl-3 pr-2 rounded-l-xl')}>
              {allLevels
                ? <LucideIcons.ChevronsDown className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
                : <LucideIcons.ChevronDown className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />}
              {allLevels ? 'Expand all levels' : 'Expand next level'}
            </button>
          </HoverTip>
          <button
            type="button"
            role="switch"
            aria-checked={allLevels}
            aria-label="All levels"
            onClick={onToggleAllLevels}
            className={cn(segment, 'gap-1.5 px-2 text-[11px] text-ink-muted border-l border-glass-border')}
          >
            All levels
            <span className={cn('relative inline-flex h-3.5 w-6 rounded-full transition-colors', allLevels ? 'bg-accent-lineage' : 'bg-black/15 dark:bg-white/20')}>
              <span className={cn('absolute top-0.5 h-2.5 w-2.5 rounded-full bg-white shadow transition-transform', allLevels ? 'translate-x-3' : 'translate-x-0.5')} />
            </span>
          </button>
        </>
      )}
      {onCollapse && (
        <HoverTip className="inline-flex" label={collapseLabel} detail="What it had loaded is let go" shortcut="⇧←">
          <button
            type="button"
            onClick={onCollapse}
            aria-label={collapseLabel}
            className={cn(segment, 'px-2.5', onExpand && 'border-l border-glass-border')}
          >
            <LucideIcons.ChevronsUp className="w-3.5 h-3.5" strokeWidth={2.2} aria-hidden />
            {!onExpand && 'Collapse inside'}
          </button>
        </HoverTip>
      )}
    </span>
  )
}
