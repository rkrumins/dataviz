/**
 * The left of the board's toolbar: where the board is (the whole graph, or the containers focused
 * inside), how containment is drawn (Nested or Tree), the level controls — open the next level of
 * everything shown, or close it all — and the Arrange menu.
 */
import type { ReactNode } from 'react'
import { ChevronsDown, ChevronsUp, Network, SquareStack } from 'lucide-react'
import { HoverTip } from '@/components/ui/HoverTip'
import { Segmented } from '@/components/ui/Segmented'
import { cn } from '@/lib/utils'
import type { Arrangement } from '../model/types'

const ARRANGEMENTS = [
  { value: 'nested' as const, label: 'Nested', icon: SquareStack },
  { value: 'tree' as const, label: 'Tree', icon: Network },
]

export function BoardLead({ path, arrangement, onArrangement, onOpenLevel, onCloseAll, canOpen, canClose, busy, arrange }: {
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
}) {
  const tool = 'inline-flex items-center gap-1.5 h-7 px-2.5 rounded-lg text-xs font-medium whitespace-nowrap transition-colors disabled:opacity-40 disabled:cursor-not-allowed'
  return (
    <>
      {path}
      <HoverTip label="How containment is drawn" detail="Nested draws what an entity holds inside it; Tree hangs it below on lines. What is open stays open.">
        <Segmented label="How containment is drawn" options={ARRANGEMENTS} value={arrangement} onChange={onArrangement} />
      </HoverTip>
      <span className="w-px h-5 bg-black/10 dark:bg-white/10" aria-hidden />
      <HoverTip label="Open the next level" detail="Everything shown that holds others opens one level deeper.">
        <button type="button" className={cn(tool, 'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} onClick={onOpenLevel} disabled={!canOpen || busy}>
          <ChevronsDown className="w-3.5 h-3.5" /> Open level
        </button>
      </HoverTip>
      <HoverTip label="Close everything" detail="Back to the top level. What was loaded stays loaded.">
        <button type="button" className={cn(tool, 'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]')} onClick={onCloseAll} disabled={!canClose}>
          <ChevronsUp className="w-3.5 h-3.5" /> Close all
        </button>
      </HoverTip>
      {arrange}
    </>
  )
}
