/**
 * What a search says about an entity on the board: it matches, and how many matches lie below it.
 * Read per entity with primitive selectors, so a search landing re-renders the cards it marks and no
 * other; what does not match steps back through one board attribute (`data-gx-search`), never a
 * render per card.
 */
import { SearchMatchBadge } from '@/components/canvas/search/SearchMatchBadge'
import { cn } from '@/lib/utils'
import { useSchemaStore } from '@/store/schema'
import { useAncestorMatchBreakdown, useAncestorMatchCount, useIsMatch } from '@/store/searchStore'

export interface SearchMark {
  /** The search matches it. */
  match: boolean
  /** How many of the search's matches lie below it, at any depth. */
  below: number
}

export function useSearchMark(id: string): SearchMark {
  return { match: useIsMatch(id), below: useAncestorMatchCount(id) }
}

export const searchClass = (mark: SearchMark) => cn(mark.match && 'gx-match', mark.below > 0 && 'gx-has-match')

/** "✦ N": the matches below a container, by type on hover — the Context View's badge. */
export function MatchBadge({ id, count, className }: { id: string; count: number; className?: string }) {
  const breakdown = useAncestorMatchBreakdown(id)
  const schema = useSchemaStore((s) => s.schema)
  return (
    <span className={cn('gx-match-badge nodrag nopan inline-flex flex-shrink-0', className)}>
      <SearchMatchBadge count={count} breakdown={breakdown} schema={schema} />
    </span>
  )
}
