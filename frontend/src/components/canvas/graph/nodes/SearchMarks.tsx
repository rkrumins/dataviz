/** "✦ N": the matches below a container, by type on hover — the Context View's badge. */
import { SearchMatchBadge } from '@/components/canvas/search/SearchMatchBadge'
import { cn } from '@/lib/utils'
import { useSchemaStore } from '@/store/schema'
import { useAncestorMatchBreakdown } from '@/store/searchStore'

export function MatchBadge({ id, count, className }: { id: string; count: number; className?: string }) {
  const breakdown = useAncestorMatchBreakdown(id)
  const schema = useSchemaStore((s) => s.schema)
  return (
    <span className={cn('gx-match-badge nodrag nopan inline-flex flex-shrink-0', className)}>
      <SearchMatchBadge count={count} breakdown={breakdown} schema={schema} />
    </span>
  )
}
