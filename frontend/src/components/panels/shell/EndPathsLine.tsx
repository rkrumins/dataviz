/**
 * Where both ends of a relationship sit, on one line: `Platform › Sales DB → Finance`. A top-level
 * end says so; nothing at all when neither end sits anywhere worth saying.
 */
import { cn } from '@/lib/utils'
import type { AncestorRef } from '@/types/search'
import { EntityPath } from './EntityPath'

type Path = readonly AncestorRef[] | readonly string[] | null | undefined
const nowhere = (p: Path) => p === null || p?.length === 0

/** An end the graph doesn't hold now has no place to name: a dash keeps the line's shape. */
const End = ({ path }: { path: Path }) => (path === null
  ? <span className="text-[11px] text-ink-muted flex-shrink-0">—</span>
  : <EntityPath path={path} topLevel="Top level" />)

export function EndPathsLine({ from, to, className, testId = 'end-paths' }: {
  from: Path
  to: Path
  className?: string
  testId?: string
}) {
  if (nowhere(from) && nowhere(to)) return null
  return (
    <span className={cn('flex items-center gap-1 min-w-0', className)} data-testid={testId}>
      <End path={from} />
      <span className="text-[11px] text-ink-muted/50 flex-shrink-0" aria-hidden>→</span>
      <End path={to} />
    </span>
  )
}
