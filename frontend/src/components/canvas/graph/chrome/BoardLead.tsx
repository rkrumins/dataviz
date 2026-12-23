/**
 * The left of the board's toolbar: the structure navigator's switch, where the board is (the whole
 * graph, or the containers focused inside), how the board is laid out (Islands, Flow or Tree), the level controls — open the next level
 * of everything shown, or close it all — and the Arrange menu. On the toolbar's own type scale,
 * so it reads as one row with the tools on its right.
 *
 * While a trace holds the board, the board is the trace's, drawn in Flow: the switch says so, and
 * what would change the board's own (the levels, the navigator, the Arrange menu) waits for it.
 */
import type { ReactNode } from 'react'
import { ChevronsDown, ChevronsUp, Group, Network, PanelLeft, Workflow } from 'lucide-react'
import { HoverTip } from '@/components/ui/HoverTip'
import { Segmented } from '@/components/ui/Segmented'
import { cn } from '@/lib/utils'
import type { Arrangement } from '../model/types'

const ARRANGEMENTS = [
  { value: 'nested' as const, label: 'Islands', icon: Group },
  { value: 'flow' as const, label: 'Flow', icon: Workflow },
  { value: 'tree' as const, label: 'Tree', icon: Network },
]

/** In a trace: Flow, the only way a trace is drawn. */
const TRACE_ARRANGEMENTS = ARRANGEMENTS.map((a) => ({ ...a, disabled: a.value !== 'flow' }))
const noop = () => {}

export function BoardLead({ navigator, path, arrangement, onArrangement, onOpenLevel, onCloseAll, canOpen, canClose, busy, arrange, tracing }: {
  /** The structure navigator: shown, and its switch. */
  navigator?: { open: boolean; onToggle: () => void }
  /** Where the board is (BoardPath). */
  path: ReactNode
  arrangement: Arrangement
  onArrangement: (a: Arrangement) => void
  onOpenLevel: () => void
  onCloseAll: () => void
  canOpen: boolean
  canClose: boolean
  /** A level is being opened. */
  busy: boolean
  /** The Arrange menu. */
  arrange?: ReactNode
  /** A trace holds the board. */
  tracing?: boolean
}) {
  const tool = 'inline-flex items-center gap-2 h-9 px-3 rounded-xl text-sm font-medium whitespace-nowrap transition-colors disabled:opacity-40 disabled:cursor-not-allowed'
  if (tracing) {
    return (
      <HoverTip label="A trace is drawn in Flow" detail="Upstream on the left, what you traced in the middle, downstream on the right, a column per hop. Leave the trace (Esc) to lay the board out your way again.">
        <Segmented label="How the board is laid out" options={TRACE_ARRANGEMENTS} value="flow" onChange={noop} size="lg" />
      </HoverTip>
    )
  }
  return (
    <>
      {navigator && (
        <HoverTip label={navigator.open ? 'Hide the structure' : 'Show the structure'} detail="Everything loaded, as a tree beside the board: what is in view marked, a click goes there.">
          <button
            type="button"
            className={cn(tool, 'px-2.5', navigator.open ? 'text-accent-lineage bg-accent-lineage/10 hover:bg-accent-lineage/15' : 'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')}
            aria-label="Structure"
            aria-pressed={navigator.open}
            onClick={navigator.onToggle}
          >
            <PanelLeft className="w-4 h-4" />
          </button>
        </HoverTip>
      )}
      {path}
      <HoverTip label="How the board is laid out" detail="Islands draws what an entity holds inside it; Flow lays every card out by its lineage, sources first, each naming where it sits; Tree hangs what an entity holds below it, level by level. What is open stays open.">
        <Segmented label="How the board is laid out" options={ARRANGEMENTS} value={arrangement} onChange={onArrangement} size="lg" />
      </HoverTip>
      <span className="w-px h-6 bg-black/10 dark:bg-white/10" aria-hidden />
      <HoverTip label="Open the next level" detail="Everything shown that holds others opens one level deeper.">
        <button type="button" className={cn(tool, 'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} onClick={onOpenLevel} disabled={!canOpen || busy}>
          <ChevronsDown className="w-4 h-4" /> Open level
        </button>
      </HoverTip>
      <HoverTip label="Close everything" detail="Back to the top level. What was loaded stays loaded.">
        <button type="button" className={cn(tool, 'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} onClick={onCloseAll} disabled={!canClose}>
          <ChevronsUp className="w-4 h-4" /> Close all
        </button>
      </HoverTip>
      {arrange}
    </>
  )
}
