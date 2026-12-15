/**
 * What a draft too large to draw whole changes, at a glance, above the canvas: how many, then new /
 * edited / removed, entities and relationships, and the largest types — each opening the Changes
 * list narrowed to it. The canvas draws what is in view; the list holds every change.
 */
import { Layers, ListTree, Loader2, Navigation, RefreshCw, X } from 'lucide-react'
import { HoverTip } from '@/components/ui/HoverTip'
import type { ChangeListSummary } from '@/services/versioningApiService'
import { ImpactHeader } from './ChangeTreePanel'
import type { ChangeListInitialFilter } from './ChangeList'

export function DraftOverview({ total, summary, failed, onRetry, onOpen, onHide, onStep }: {
  /** How many it changes, known before the breakdown. */
  total?: number
  /** The breakdown, once counted. */
  summary?: ChangeListSummary | null
  failed: boolean
  onRetry: () => void
  /** Opens the Changes list, narrowed when given a filter. */
  onOpen: (filter?: ChangeListInitialFilter) => void
  onHide: () => void
  /** Steps through the changes on the canvas, one at a time — where the canvas can show each. */
  onStep?: () => void
}) {
  return (
    <section
      aria-label="What this draft changes"
      className="flex flex-wrap items-start gap-x-3 gap-y-2 px-3 py-2.5 border-b border-amber-500/20 bg-amber-500/[0.05] shrink-0"
    >
      <div className="w-8 h-8 rounded-xl bg-amber-500/15 border border-amber-500/25 flex items-center justify-center shrink-0 shadow-sm shadow-amber-500/10">
        <Layers className="w-4 h-4 text-amber-700 dark:text-amber-300" aria-hidden />
      </div>
      <div className="min-w-0 flex-1 basis-[22rem] space-y-2">
        <div>
          <p className="text-sm font-semibold text-ink tracking-tight">Too many changes to draw at once</p>
          <p className="text-[11.5px] text-ink-muted mt-0.5">
            The canvas draws what’s in view; every change is in the list.
          </p>
        </div>
        {summary ? (
          <ImpactHeader summary={summary} onOpen={onOpen} maxTypes={4} className="bg-canvas-elevated/70 py-2.5" />
        ) : failed ? (
          <p className="flex items-center gap-2 text-[12px] text-amber-700 dark:text-amber-300">
            Couldn’t break {total ? `these ${total.toLocaleString()} changes` : 'these changes'} down by type.
            <button type="button" onClick={onRetry}
              className="inline-flex items-center gap-1 px-1.5 h-6 rounded-md font-semibold hover:bg-amber-500/10">
              <RefreshCw className="w-3.5 h-3.5" aria-hidden /> Try again
            </button>
          </p>
        ) : (
          <p className="flex items-center gap-1.5 text-[12px] text-ink-muted" role="status">
            <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden />
            {total ? <span><span className="tabular-nums font-medium text-ink">{total.toLocaleString()}</span> changes · </span> : null}
            counting them by type… large drafts take a minute
          </p>
        )}
      </div>
      <div className="flex items-center gap-1 shrink-0 ml-auto">
        {onStep && (
          <HoverTip className="inline-flex" label="Step through them on the canvas"
            detail="One change at a time, each shown in its column — J and K to move">
            <button type="button" onClick={onStep}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-ink-secondary hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.07] transition-colors">
              <Navigation className="w-3.5 h-3.5" aria-hidden /> Step through
            </button>
          </HoverTip>
        )}
        <button type="button" onClick={() => onOpen()}
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-amber-800 dark:text-amber-200 bg-amber-500/10 hover:bg-amber-500/20 transition-colors">
          <ListTree className="w-3.5 h-3.5" aria-hidden /> Open the list
        </button>
        <HoverTip className="inline-flex" label="Hide this overview" detail="For this draft, until you show it again from the bar">
          <button type="button" onClick={onHide} aria-label="Hide this overview"
            className="p-1.5 rounded-lg text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.07]">
            <X className="w-3.5 h-3.5" />
          </button>
        </HoverTip>
      </div>
    </section>
  )
}
