/**
 * CascadeImpactList — the full, itemised breakdown of what a delete will remove: every
 * contained entity + every incident relationship (the backend's delete-impact preview).
 * Shown in the staged-changes review so a business user sees the exact blast radius of
 * deleting, say, a Domain — before committing. Lists are capped for sanity ("+N more").
 */
import { ArrowRight } from 'lucide-react'
import { endLabelOf } from '@/lib/endLabel'
import { useEdgeVisual } from '@/hooks/useEntityVisual'
import { useRelationshipName } from '@/components/panels/relationship/useRelationshipName'
import { NodeDiffBadge } from './NodeDiffBadge'

interface ImpactEntity {
  entityId?: string
  urn?: string
  displayName?: string
  entityType?: string
  edgeType?: string
  sourceEntityId?: string
  targetEntityId?: string
  [k: string]: unknown
}

export interface CascadeImpact {
  nodes: ImpactEntity[]
  edges: ImpactEntity[]
  nodeTotal: number
  edgeTotal: number
}


/** Rows listed of each before "+ N more": a cascade of 10,000 is counted, not drawn. */
const LISTED = 100

export function CascadeImpactList({ impact, rootUrn }: { impact: CascadeImpact; rootUrn?: string }) {
  if (impact.nodeTotal <= 1 && impact.edgeTotal === 0) return null
  const childNodes = impact.nodes.filter((n) => (n.urn ?? n.entityId) !== rootUrn).slice(0, LISTED)
  const edges = impact.edges.slice(0, LISTED)
  const moreNodes = Math.max(0, impact.nodeTotal - 1 - childNodes.length)
  const moreEdges = impact.edgeTotal - edges.length
  // An end inside what is deleted is named by the preview; one outside it, as the canvas has it.
  const names = new Map<string, string>()
  for (const n of impact.nodes) {
    if (!n.displayName) continue
    if (n.entityId) names.set(n.entityId, n.displayName)
    if (n.urn) names.set(n.urn, n.displayName)
  }
  const nameOf = (id?: string) => (id ? names.get(id) ?? endLabelOf(id) : '—')

  return (
    <div className="mt-2 rounded-lg border border-rose-500/20 bg-rose-500/[0.04] p-2.5 space-y-2.5">
      <p className="text-[11px] text-ink-muted">
        Also removes{' '}
        <span className="font-semibold text-rose-500 tabular-nums">{Math.max(0, impact.nodeTotal - 1)}</span>{' '}
        contained {impact.nodeTotal === 2 ? 'entity' : 'entities'} and{' '}
        <span className="font-semibold text-rose-500 tabular-nums">{impact.edgeTotal}</span>{' '}
        relationship{impact.edgeTotal === 1 ? '' : 's'}.
      </p>

      {childNodes.length > 0 && (
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted/70 mb-1">Entities</p>
          <ul className="space-y-0.5 max-h-44 overflow-y-auto">
            {childNodes.map((n) => (
              <li key={String(n.entityId ?? n.urn)} className="flex items-center gap-2 text-[12px]">
                <NodeDiffBadge status="removed" />
                <span className="text-ink truncate" title={String(n.urn ?? n.entityId)}>
                  {String(n.displayName ?? n.urn ?? n.entityId)}
                </span>
                {n.entityType && <span className="text-[10px] text-ink-muted shrink-0">· {String(n.entityType)}</span>}
              </li>
            ))}
            {moreNodes > 0 && <li className="text-[11px] text-ink-muted/80 pl-1">+ {moreNodes.toLocaleString()} more…</li>}
          </ul>
        </div>
      )}

      {edges.length > 0 && (
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted/70 mb-1">Relationships</p>
          <ul className="space-y-0.5 max-h-44 overflow-y-auto">
            {edges.map((e) => (
              <EdgeRow key={String(e.entityId)} type={String(e.edgeType ?? '')}
                source={{ id: e.sourceEntityId, name: nameOf(e.sourceEntityId) }}
                target={{ id: e.targetEntityId, name: nameOf(e.targetEntityId) }} />
            ))}
            {moreEdges > 0 && <li className="text-[11px] text-ink-muted/80 pl-1">+ {moreEdges.toLocaleString()} more…</li>}
          </ul>
        </div>
      )}
    </div>
  )
}

/** A relationship the delete takes with it: "Orders → Revenue", and what it is. */
function EdgeRow({ type, source, target }: {
  type: string
  source: { id?: string; name: string }
  target: { id?: string; name: string }
}) {
  const label = useRelationshipName(type)
  const color = useEdgeVisual(type).strokeColor
  return (
    <li className="flex items-center gap-1.5 text-[12px] min-w-0">
      <NodeDiffBadge status="removed" />
      <span className="text-ink truncate" title={source.id}>{source.name}</span>
      <ArrowRight className="w-3 h-3 shrink-0 text-ink-muted" aria-label="to" />
      <span className="text-ink truncate" title={target.id}>{target.name}</span>
      <span className="text-[10px] font-semibold shrink-0" style={{ color }}>· {label}</span>
    </li>
  )
}
