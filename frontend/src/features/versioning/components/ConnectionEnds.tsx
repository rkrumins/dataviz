/**
 * A connection the enable review holds, read by its ends — "orders → Flows to → refunds": each end
 * by name with a dot in its type's colour, the relationship in its own. An end the copy holds no
 * item for shows its id instead — to a business reader, the readable end of it — and the id is always
 * on hover. Where the row has room (`ids`), a reader who wants IDs (Technical view, Show entity IDs)
 * gets each end's under it, with a copy button.
 */
import { ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { useEntityColorSet } from '@/hooks/useEntityVisual'
import { RelationshipTypeChip } from '@/components/panels/shell/RelationshipEnds'
import { CopyableId } from '@/components/panels/shell/EntityRef'
import { useShowEntityIds } from '@/hooks/useShowEntityIds'
import { formatUrnLabel } from '@/lib/urnLabels'

export interface ConnectionEndsOf {
  edgeType?: string | null
  source?: string | null
  target?: string | null
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
}

function End({ id, name, type, className, showId, wantsIds }: {
  id?: string | null; name?: string | null; type?: string | null; className?: string
  /** This row has room for the id, and the reader wants it. */
  showId?: boolean
  /** The reader wants IDs (Technical view, Show entity IDs). */
  wantsIds?: boolean
}) {
  const color = useEntityColorSet(type ?? '').hex
  if (!name) {
    if (showId && id) return <CopyableId id={id} className={className} />
    if (wantsIds || !id) {
      return <span className={cn('min-w-0 truncate font-mono text-ink-secondary', className)} title={id ?? ''}>{id}</span>
    }
    // No name to show a business reader: the readable end of its id, the whole id on hover.
    return (
      <HoverTip label={<span className="font-mono break-all">{id}</span>} className={cn('min-w-0 inline-flex', className)}>
        <span className="truncate text-ink-secondary">{formatUrnLabel(id)}</span>
      </HoverTip>
    )
  }
  const named = (
    <HoverTip label={<span className="font-mono break-all">{id}</span>}
      className={cn('min-w-0 inline-flex items-center gap-1.5', !showId && className)}>
      <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: color }} aria-hidden />
      <span className="truncate font-medium text-ink">{name}</span>
    </HoverTip>
  )
  if (!showId || !id) return named
  return (
    <span className={cn('min-w-0 flex flex-col', className)}>
      {named}
      <CopyableId id={id} className="pl-3 -my-0.5" />
    </span>
  )
}

/** Source, relationship, target — inline, for a row that lays them out (`grow`: the target takes
 *  the room left; `ids`: the row has room for each end's id, for a reader who wants them). */
export function ConnectionEnds({ c, grow, ids }: { c: ConnectionEndsOf; grow?: boolean; ids?: boolean }) {
  const wantsIds = useShowEntityIds()
  const showId = wantsIds && !!ids
  return (
    <>
      <End id={c.source} name={c.sourceName} type={c.sourceType} showId={showId} wantsIds={wantsIds} />
      <ArrowRight className="w-3 h-3 text-ink-muted shrink-0" aria-hidden />
      {c.edgeType && <>
        <RelationshipTypeChip type={c.edgeType} />
        <ArrowRight className="w-3 h-3 text-ink-muted shrink-0" aria-hidden />
      </>}
      <span className="sr-only"> to </span>
      <End id={c.target} name={c.targetName} type={c.targetType} className={grow ? 'flex-1' : undefined}
        showId={showId} wantsIds={wantsIds} />
    </>
  )
}
