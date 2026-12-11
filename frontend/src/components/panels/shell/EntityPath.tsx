/**
 * Where an entity sits — its ancestors, root first — on one quiet line: the root and the last two,
 * the middle elided, the whole path on hover. "…" while it isn't known; for an entity at the top
 * level, `topLevel` (by default nothing).
 */
import { Fragment } from 'react'
import { cn } from '@/lib/utils'
import { formatPath } from '@/components/canvas/context-view/header/search/dropdownModel'
import type { AncestorRef } from '@/types/search'

export function EntityPath({ path, className, topLevel }: {
  path: readonly AncestorRef[] | undefined
  className?: string
  topLevel?: string
}) {
  const base = cn('block min-w-0 truncate text-[11px] text-ink-muted', className)
  if (path === undefined) return <span className={base} title="Finding where it sits">…</span>
  if (path.length === 0) return topLevel ? <span className={base}>{topLevel}</span> : null
  const { crumbs, full } = formatPath([...path])
  return (
    <span className={base} title={full} data-testid="entity-path">
      {crumbs.map((c, i) => (
        <Fragment key={i}>
          {i > 0 && ' › '}
          {'ellipsis' in c ? '…' : c.ancestor.displayName}
        </Fragment>
      ))}
    </span>
  )
}
