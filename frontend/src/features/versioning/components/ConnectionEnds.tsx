/**
 * A connection the enable review holds, read by its ends — "orders → Flows to → refunds": each end
 * by name with a dot in its type's colour, the relationship in its own. An end the copy holds no
 * item for shows its id instead; the id is always on hover.
 */
import { ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { useEntityColorSet } from '@/hooks/useEntityVisual'
import { RelationshipTypeChip } from '@/components/panels/shell/RelationshipEnds'

export interface ConnectionEndsOf {
  edgeType?: string | null
  source?: string | null
  target?: string | null
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
}

function End({ id, name, type, className }: {
  id?: string | null; name?: string | null; type?: string | null; className?: string
}) {
  const color = useEntityColorSet(type ?? '').hex
  if (!name) {
    return <span className={cn('min-w-0 truncate font-mono text-ink-secondary', className)} title={id ?? ''}>{id}</span>
  }
  return (
    <HoverTip label={<span className="font-mono break-all">{id}</span>}
      className={cn('min-w-0 inline-flex items-center gap-1.5', className)}>
      <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: color }} aria-hidden />
      <span className="truncate font-medium text-ink">{name}</span>
    </HoverTip>
  )
}

/** Source, relationship, target — inline, for a row that lays them out (`grow`: the target takes
 *  the room left). */
export function ConnectionEnds({ c, grow }: { c: ConnectionEndsOf; grow?: boolean }) {
  return (
    <>
      <End id={c.source} name={c.sourceName} type={c.sourceType} />
      <ArrowRight className="w-3 h-3 text-ink-muted shrink-0" aria-hidden />
      {c.edgeType && <>
        <RelationshipTypeChip type={c.edgeType} />
        <ArrowRight className="w-3 h-3 text-ink-muted shrink-0" aria-hidden />
      </>}
      <span className="sr-only"> to </span>
      <End id={c.target} name={c.targetName} type={c.targetType} className={grow ? 'flex-1' : undefined} />
    </>
  )
}
