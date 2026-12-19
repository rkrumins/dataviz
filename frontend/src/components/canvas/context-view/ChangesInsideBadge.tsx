/**
 * ChangesInsideBadge — on a draft, how many of its saved changes a row the reader has not opened
 * holds, at any depth: "310K" over a thin bar split new / edited / removed, in the colours the rings
 * use. It is what tells a reader of a large draft which rows to open, where the columns would
 * otherwise look as they did.
 *
 * Its tip gives the split in full. A click steps through those changes on the canvas, one at a
 * time, each revealed in its column (the change navigator, narrowed to what is beneath the row) —
 * or, for a draft too large to list, opens the row, where each child's badge leads further down.
 *
 * Counts come from the server (`useChangesInside`), for containers only; nothing shows while they
 * are being made, or for a row with none.
 */
import { Diff } from 'lucide-react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { useBranchStore } from '@/store/branchStore'
import { changeListSource, useChangeNavigatorStore } from '@/store/changeNavigatorStore'
import type { InsideCounts } from '@/features/versioning/hooks/useChangesInside'

const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 })

/** Step through the saved changes beneath `name` (the canvas's name for it) on the canvas. */
function stepThrough(name: string): void {
  const { workspaceId, graphId, currentBranchId } = useBranchStore.getState()
  if (!workspaceId || !graphId || !currentBranchId) return
  useChangeNavigatorStore.getState().start(
    changeListSource(workspaceId, graphId, { branchId: currentBranchId }, { under: name }),
    { scope: 'saved', narrowed: true },
  )
}

const SPLIT = [
  { word: 'new', dot: 'bg-emerald-500', bar: 'bg-emerald-500' },
  { word: 'edited', dot: 'bg-orange-500', bar: 'bg-orange-500' },
  { word: 'removed', dot: 'bg-rose-500', bar: 'bg-rose-500' },
] as const

export function ChangesInsideBadge({ name, label, counts, steppable, onOpen, className, tabIndex }: {
  /** The canvas's name for the row: what the step-through asks for. */
  name: string
  /** What the row is called, for the tip and the accessible name. */
  label: string
  counts: InsideCounts
  /** Whether its changes can be stepped through (a draft whose changes are listed). */
  steppable: boolean
  /** Opens the row: the click, where the changes can't be stepped through. */
  onOpen: () => void
  className?: string
  /** Its place in the tab order (a canvas with one tab stop a card gives the card's own). */
  tabIndex?: number
}) {
  const total = counts[0] + counts[1] + counts[2]
  if (total <= 0) return null
  const noun = total === 1 ? 'change' : 'changes'
  const action = steppable ? 'Click to step through them on the canvas' : 'Open it to follow where they are'
  return (
    <HoverTip
      className={cn('inline-flex flex-shrink-0', className)}
      label={`${total.toLocaleString()} ${noun} saved in ${label}`}
      detail={
        <span className="flex flex-col gap-1">
          <span className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 tabular-nums">
            {SPLIT.map((s, i) => counts[i] > 0 && (
              <span key={s.word} className="inline-flex items-center gap-1">
                <span className={cn('w-1.5 h-1.5 rounded-full', s.dot)} aria-hidden />
                {counts[i].toLocaleString()} {s.word}
              </span>
            ))}
          </span>
          <span>{action}, at any depth — saved on this draft.</span>
        </span>
      }
    >
      <button
        type="button"
        tabIndex={tabIndex}
        data-changes-inside
        onClick={(e) => {
          e.stopPropagation()
          if (steppable) stepThrough(name)
          else onOpen()
        }}
        aria-label={`${total.toLocaleString()} ${noun} saved in ${label}. ${action}.`}
        className={cn(
          // One width, so the counts line up down a column; clear of the row's right edge, where
          // a draft's connect handle sits while the row is pointed at.
          'relative inline-flex items-center justify-center gap-1 w-[3.75rem] h-5 mr-2.5 pb-[1px] rounded-md overflow-hidden',
          'text-[10px] font-semibold tabular-nums leading-none',
          'text-ink-secondary bg-black/[0.045] dark:bg-white/[0.07]',
          'border border-black/[0.06] dark:border-white/[0.08]',
          'hover:text-ink hover:bg-black/[0.07] dark:hover:bg-white/[0.11]',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/50',
          'transition-colors',
        )}
      >
        <Diff className="w-2.5 h-2.5" strokeWidth={2.5} aria-hidden />
        <span>{compact.format(total)}</span>
        <span className="absolute inset-x-0 bottom-0 h-[2px] flex" aria-hidden>
          {SPLIT.map((s, i) => counts[i] > 0 && (
            <span key={s.word} className={cn('h-full', s.bar)} style={{ flexGrow: counts[i] }} />
          ))}
        </span>
      </button>
    </HoverTip>
  )
}
