/**
 * A relationship's two ends, read top to bottom: each end's name, type and where it sits, joined by
 * the relationship in its own colour. The drawer's Bridge, set compact and for reading — where a
 * change is reviewed, rather than where an entity is opened. Takes ends as the canvas knows them
 * (ancestors) or as a change list sends them (names alone).
 */
import { ArrowDown, ArrowUpDown, Spline } from 'lucide-react'
import { useEdgeVisual, useEntityColorSet } from '@/hooks/useEntityVisual'
import { useEndPathsShown } from '@/hooks/useEndPathsShown'
import { useShowEntityIds } from '@/hooks/useShowEntityIds'
import { cn } from '@/lib/utils'
import { useRelationshipName } from '@/components/panels/relationship/useRelationshipName'
import type { AncestorRef } from '@/types/search'
import { CopyableId, EntityTypeTag } from './EntityRef'
import { EntityPath } from './EntityPath'
import { EndPathsLine } from './EndPathsLine'

type Path = readonly AncestorRef[] | readonly string[] | null | undefined

export interface RelationshipEnd {
  name: string
  /** Its id: shown with a copy button to a reader who wants IDs (Technical view, Show entity IDs). */
  id?: string | null
  /** Its entity type, where known. */
  type?: string
  /** Where it sits (root first); null where the graph doesn't hold it now or the reader has turned
   *  paths off, absent while unknown. */
  path?: readonly AncestorRef[] | readonly string[] | null
}

/** A relationship's type as a reader knows it, small, in the relationship's own colour. */
export function RelationshipTypeChip({ type }: { type: string }) {
  const color = useEdgeVisual(type).strokeColor
  const label = useRelationshipName(type)
  return (
    <span className="px-1.5 py-px rounded-md text-[10px] font-semibold whitespace-nowrap flex-shrink-0 border"
      style={{ color, backgroundColor: `${color}12`, borderColor: `${color}33` }} title={type}>
      {label}
    </span>
  )
}

/** A relationship row's lead: a line, in the relationship's colour. */
export function RelationshipIcon({ type }: { type?: string | null }) {
  const color = useEdgeVisual(type ?? '').strokeColor
  return <Spline className="w-3.5 h-3.5 shrink-0" style={{ color }} aria-hidden />
}

/** Under a listed relationship's name: its type, and where its two ends sit — "Feeds · Sales › CRM
 *  → Finance". Paths absent (a list that didn't ask for them) or turned off: the type alone. */
export function RelationshipSub({ type, from, to }: { type?: string | null; from?: Path; to?: Path }) {
  const shown = useEndPathsShown()
  return (
    <span className="inline-flex items-center gap-1.5 min-w-0 max-w-full align-bottom" data-testid="edge-sub">
      {type && <RelationshipTypeChip type={type} />}
      {shown && from !== undefined && to !== undefined && <EndPathsLine from={from} to={to} className="min-w-0" />}
    </span>
  )
}

export function RelationshipEnds({ from, to, edgeType, bidirectional, note, className }: {
  from: RelationshipEnd
  to: RelationshipEnd
  edgeType: string
  bidirectional?: boolean
  /** A line under the ends, about how they came to be so ("Reversed — …"). */
  note?: string
  className?: string
}) {
  const color = useEdgeVisual(edgeType).strokeColor
  const label = useRelationshipName(edgeType)
  const Arrow = bidirectional ? ArrowUpDown : ArrowDown
  return (
    <div
      className={cn('rounded-xl border border-glass-border bg-black/[0.02] dark:bg-white/[0.03] px-2.5 py-2', className)}
      data-testid="relationship-ends"
    >
      <EndTile role={bidirectional ? 'Between' : 'From'} end={from} />
      <div className="flex items-center gap-2 py-1">
        <span className="w-10 flex-shrink-0" />
        <span className="w-px h-4 ml-[2px]" style={{ backgroundColor: `${color}80` }} aria-hidden />
        <span
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold border"
          style={{ color, backgroundColor: `${color}14`, borderColor: `${color}40` }}
        >
          <Arrow className="w-3 h-3" aria-hidden />
          {label}
        </span>
      </div>
      <EndTile role={bidirectional ? 'And' : 'To'} end={to} />
      {note && <p className="mt-1.5 pt-1.5 border-t border-glass-border text-[11px] text-ink-muted">{note}</p>}
    </div>
  )
}

function EndTile({ role, end }: { role: string; end: RelationshipEnd }) {
  const dot = useEntityColorSet(end.type ?? '').hex
  const showId = useShowEntityIds() && !!end.id
  return (
    <div className="flex items-start gap-2 min-w-0">
      <span className="w-10 pt-[3px] text-[10px] font-semibold uppercase tracking-wide text-ink-muted flex-shrink-0">{role}</span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5 min-w-0">
          {end.type && <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: dot }} aria-hidden />}
          <span className="truncate text-[12.5px] font-medium text-ink">{end.name}</span>
          {end.type && <EntityTypeTag typeId={end.type} className="flex-shrink-0" />}
        </span>
        {showId && <CopyableId id={end.id!} className="-my-0.5" />}
        <EntityPath path={end.path} topLevel="Top level" className="mt-0.5" />
      </span>
    </div>
  )
}
