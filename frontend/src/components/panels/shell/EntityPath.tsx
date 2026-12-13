/**
 * Where an entity sits — its ancestors, root first — on one quiet line: the root and the last two,
 * the middle elided, the whole path in a tip, one level a line. "…" while it isn't known; nothing
 * where it isn't in the graph now (null); for an entity at the top level, `topLevel` (by default
 * nothing). Takes the ancestors themselves, or just their names (as a server change list sends).
 */
import { Fragment } from 'react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { formatPath } from '@/components/canvas/context-view/header/search/dropdownModel'
import type { AncestorRef } from '@/types/search'

export function EntityPath({ path, className, topLevel }: {
  path: readonly AncestorRef[] | readonly string[] | null | undefined
  className?: string
  topLevel?: string
}) {
  const base = cn('block min-w-0 truncate text-[11px] text-ink-muted', className)
  if (path === null) return null
  if (path === undefined) return <span className={base} title="Finding where it sits">…</span>
  if (path.length === 0) return topLevel ? <span className={base}>{topLevel}</span> : null
  const refs = path.map((a): AncestorRef => (typeof a === 'string' ? { urn: a, displayName: a, entityType: '' } : a))
  const { crumbs } = formatPath(refs)
  const line = crumbs.map((c, i) => (
    <Fragment key={i}>
      {i > 0 && <span aria-hidden className="text-ink-muted/50"> › </span>}
      {'ellipsis' in c
        ? <span className="rounded bg-black/[0.05] px-1 dark:bg-white/[0.08]">…</span>
        : <span className="text-ink-secondary">{c.ancestor.displayName}</span>}
    </Fragment>
  ))
  // One level says all there is; from two, the tip lays the whole path out, top down.
  if (refs.length < 2) return <span className={base} data-testid="entity-path">{line}</span>
  return (
    <span className={base} data-testid="entity-path">
      <HoverTip width="data" className="block min-w-0 truncate" label={<PathTip path={refs} />}>{line}</HoverTip>
    </span>
  )
}

function PathTip({ path }: { path: readonly AncestorRef[] }) {
  return (
    <span className="block">
      <span className="mb-1 block text-[10.5px] font-medium uppercase tracking-wide text-ink-muted">Sits in</span>
      {path.map((a, i) => (
        <span key={i} className="flex items-baseline gap-1 truncate" style={{ paddingLeft: i * 10 }}>
          {i > 0 && <span aria-hidden className="text-ink-muted/50">└</span>}
          <span className="truncate">{a.displayName}</span>
        </span>
      ))}
    </span>
  )
}
