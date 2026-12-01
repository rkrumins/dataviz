/**
 * The board's two stand-ins: the "+N more" tile a container shows for the children it doesn't
 * draw (or the top of the board for top-level entities not loaded yet), and the skeleton card a
 * container shows while its first page loads.
 */
import { memo } from 'react'
import type { NodeProps } from '@xyflow/react'
import { Plus } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useBoardActions } from '../boardContext'
import { lightClass, useEntityLight } from '../state/boardFocus'
import { sameBoardNode, type BoardNode } from '../toFlow'
import { PortRails } from './PortRails'

export const MoreTile = memo(function MoreTile({ id, data }: NodeProps<BoardNode>) {
  const actions = useBoardActions()
  const light = useEntityLight(id)
  if (data.kind !== 'more') return null
  const top = data.ownerId == null
  const count = data.hidden == null ? null : data.hidden.toLocaleString()
  return (
    <button
      type="button"
      className={cn(
        'gx-more nodrag nopan relative h-full w-full rounded-xl border border-dashed border-black/[0.16] dark:border-white/[0.18] bg-canvas-elevated/60 hover:bg-accent-lineage/[0.06] hover:border-accent-lineage/40 flex items-center justify-center gap-2 text-[12px] text-ink-secondary transition-colors',
        lightClass(light),
      )}
      data-tile-id={id}
      onClick={(e) => { e.stopPropagation(); actions.showMore(data.ownerId) }}
      aria-label={top ? 'Load more top-level entities' : `Show more (${count ?? 'more'} not shown)`}
    >
      <Plus className="w-3.5 h-3.5 text-accent-lineage" />
      <span className="font-medium text-ink">{count == null ? 'More' : `+${count} more`}</span>
      <span className="gx-detail text-ink-muted">· {top ? 'Load more' : 'Show more'}</span>
      <PortRails end={id} />
    </button>
  )
}, sameBoardNode)

export const SkeletonCard = memo(function SkeletonCard({ data }: NodeProps<BoardNode>) {
  const index = data.kind === 'skeleton' ? data.index : 0
  return (
    <div className="gx-skeleton h-full w-full rounded-xl border border-black/[0.06] dark:border-white/[0.07] bg-canvas-elevated/70 flex items-center gap-2 px-3" aria-hidden>
      <span className="w-8 h-8 rounded-lg bg-black/[0.06] dark:bg-white/[0.07] animate-pulse" />
      <span className="flex-1 flex flex-col gap-1.5">
        <span className="h-2.5 rounded-full bg-black/[0.07] dark:bg-white/[0.08] animate-pulse" style={{ width: `${70 - (index % 3) * 12}%` }} />
        <span className="h-2 w-1/3 rounded-full bg-black/[0.05] dark:bg-white/[0.06] animate-pulse" />
      </span>
    </div>
  )
}, sameBoardNode)
