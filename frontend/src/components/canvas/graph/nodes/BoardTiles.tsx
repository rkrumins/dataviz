/**
 * The board's stand-ins: the "+N more" tile a container shows for the children it doesn't draw
 * (or the top of the board for what it has not loaded; in a trace, what the trace holds past what
 * it draws), the skeleton card a container shows while
 * its first page loads, the card a container shows for a child another container draws, and —
 * focused inside a container — the chips at the board's edges for lineage with what lies outside
 * it.
 */
import { memo, useEffect, useRef } from 'react'
import type { NodeProps } from '@xyflow/react'
import { ArrowRight, ChevronRight, EyeOff, Focus, Plus, Search } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { cn } from '@/lib/utils'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { formatCount } from '../lines/geometry'
import { useBoardActions } from '../boardContext'
import { useStep } from '../chrome/useStep'
import { lightClass, useBoardFocus, useEntityLight } from '../state/boardFocus'
import { useChangeBehind } from '../state/boardChanges'
import { useHiddenMatches } from '../state/boardMatches'
import { useBoardEntity, useTracing } from '../state/boardTrace'
import { sameBoardNode, type BoardNode, type StubNodeData } from '../toFlow'
import { ChangedInside } from './CardParts'
import { PortRails } from './PortRails'
import { nameIdOf } from '../a11y/ids'
import { useCardTab } from '../state/boardCursor'

/** What a container's "+N more" stands for, as a noun: the one type it holds, plural ("tables") —
 *  else "items". */
function useMoreNoun(ownerId: string | null, count: number): string {
  const owner = useBoardEntity(ownerId)
  const ownerType = useViewEntityType(String(owner?.data?.type ?? ''))
  const holds = ownerType?.hierarchy?.canContain ?? []
  const childType = holds.length === 1 ? holds[0] : ''
  const type = useViewEntityType(childType)
  if (!childType) return count === 1 ? 'item' : 'items'
  return (count === 1 ? type?.name ?? childType : type?.pluralName ?? `${type?.name ?? childType}s`).toLowerCase()
}

/** The children a container does not draw: a small stack of cards — how many, of what, and how to
 *  see them (show more; at a window's cap, focus inside; at the top of the board, load more). With
 *  the board full it says so: a container's tile offers focusing inside, the top's a search. In a
 *  trace it shows more of what the trace holds, and nothing that would leave the trace: no search,
 *  no focusing inside — a window at its cap says so. Those the search's Show only or Hide left out
 *  are counted apart: Show more brings none of them, and a tile standing for nothing else offers
 *  nothing to show. */
export const MoreTile = memo(function MoreTile({ id, data }: NodeProps<BoardNode>) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const light = useEntityLight(id)
  const more = data.kind === 'more' ? data : null
  // What a filter left out, and what Show more can still bring (null: not known).
  const left = more?.left ?? 0
  const beyond = more?.hidden == null ? null : more.hidden - left
  const onlyLeft = left > 0 && beyond === 0
  const noun = useMoreNoun(more?.ownerId ?? null, onlyLeft ? left : beyond ?? 2)
  // Matches of the search standing behind it.
  const matches = useHiddenMatches(id)
  // A change of the draft among what it stands for.
  const changed = useChangeBehind(more?.ownerId)
  const tracing = useTracing()
  if (!more) return null
  const top = more.ownerId == null
  const count = more.hidden == null ? null : more.hidden.toLocaleString()
  const brings = beyond == null ? null : beyond.toLocaleString()
  const leftNote = left > 0 ? ` · ${left.toLocaleString()} left out` : ''
  // A window at its cap, or short of room on the board: Show more would add none — focused inside,
  // the container shows them all.
  const capped = more.shown != null && more.ownerId != null
  // Short of room, it may show none of them: it says how many it stands for.
  const none = capped && more.shown === 0
  const of = capped && more.hidden != null
    ? none ? `${count} ${noun}` : `Showing ${more.shown!.toLocaleString()} of ${(more.shown! + more.hidden).toLocaleString()}`
    : null
  // A trace can't focus inside: at its cap, the tile only says how many it shows.
  const atCap = capped && tracing
  // The board has no room left at the top: a search finds what it stands for.
  const searchTop = top && !!more.full && !tracing
  const Icon = onlyLeft ? EyeOff : capped && !tracing ? Focus : searchTop ? Search : Plus
  return (
    <div className="relative h-full w-full">
      <button
        type="button" tabIndex={tab}
        id={nameIdOf(id)}
        className={cn('gx-more nodrag nopan relative h-full w-full rounded-[14px] border flex items-center gap-3 px-3 text-left disabled:cursor-default', !top && !tracing && 'pr-11', matches > 0 && 'gx-more--matches', lightClass(light))}
        data-tile-id={id}
        data-capped={capped || undefined}
        data-full={more.full || undefined}
        data-matches={matches || undefined}
        disabled={atCap || onlyLeft}
        onClick={(e) => { e.stopPropagation(); if (capped) actions.focusInside(more.ownerId!); else actions.showMore(more.ownerId) }}
        aria-label={onlyLeft ? `${left.toLocaleString()} ${top ? '' : `${noun} `}left out by the search`
          : atCap ? (of ?? 'Showing as many as a trace draws')
          : capped ? `${of ?? 'Showing as many as fit'} — ${more.full ? 'the board is full: ' : ''}focus inside to see them all`
          : searchTop ? `${brings ?? 'More'} top-level entities not shown — the board is full: search to find one${leftNote}`
          : top && !tracing ? `Load more top-level entities${leftNote}` : `Show more (${brings ?? 'more'} not shown${leftNote})`}
      >
        <span className="gx-more__icon w-8 h-8 rounded-[10px] flex items-center justify-center flex-shrink-0 bg-accent-lineage/10 text-accent-lineage">
          <Icon className="w-4 h-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="gx-tile-label block truncate text-[13px] font-semibold text-ink">
            {onlyLeft ? `${left.toLocaleString()} ${top ? '' : `${noun} `}left out`
              : capped ? (of ?? (none ? `More ${noun}` : 'As many as fit')) : brings == null ? `More ${top ? '' : noun}`.trim() : `+${brings} more ${top ? '' : noun}`.trim()}
          </span>
          <span className="gx-detail block truncate text-[11px] text-ink-muted">
            {onlyLeft ? 'Left out by the search'
              : `${atCap ? 'As many as a trace draws' : capped ? (more.full ? 'The board is full · Focus inside' : 'Focus inside to see them all')
                : searchTop ? 'The board is full · Search to find one' : top && !tracing ? 'Load more' : 'Show more'}${leftNote}`}
          </span>
        </span>
      </button>
      {/* The search's matches it stands for: shown beside the window on request. */}
      {matches > 0 && !top && (
        <button
          type="button" tabIndex={tab}
          className="gx-match-corner gx-more__matches nodrag nopan inline-flex items-center gap-1 h-5 px-2 rounded-full text-[10.5px] font-semibold whitespace-nowrap bg-amber-500 text-white shadow-[0_4px_10px_-4px_rgb(245_158_11/0.8)] hover:bg-amber-600"
          aria-label={`Show the ${matches.toLocaleString()} ${matches === 1 ? 'match' : 'matches'} in here`}
          title="Show them beside what is shown"
          onClick={(e) => { e.stopPropagation(); actions.showMatches(more.ownerId!) }}
        >
          ✦ {matches.toLocaleString()} {matches === 1 ? 'match' : 'matches'} · show
        </button>
      )}
      {changed && <ChangedInside />}
      {/* Search what it stands for: the search box, scoped to its container. */}
      {!top && !tracing && (
        <button
          type="button" tabIndex={tab}
          className="gx-more__find nodrag nopan absolute right-2.5 top-1/2 -translate-y-1/2 w-7 h-7 rounded-lg flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.08]"
          aria-label={`Find in these ${count ?? ''} ${noun}`.replace(/\s+/g, ' ')}
          title="Find in these"
          onClick={(e) => { e.stopPropagation(); actions.searchInside(more.ownerId!) }}
        >
          <Search className="w-3.5 h-3.5" />
        </button>
      )}
      <PortRails end={id} />
    </div>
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

/** A child another open container draws (it has two parents): drawn once, there, and here as a
 *  card saying so — its glyph, its name, where it is. Pointed at, it lights that card and the way
 *  to it; a click goes there. No ports: no line ends here. */
export const AliasCard = memo(function AliasCard({ id, data }: NodeProps<BoardNode>) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const focus = useBoardFocus()
  const alias = data.kind === 'alias' ? data : null
  const { name, icon, color } = useStep(alias?.of ?? '')
  const owner = useStep(alias?.owner ?? '')
  // Gone while pointed at (a click takes the camera away, and the board culls it): what it lit is
  // lit no longer.
  const pointing = useRef(false)
  useEffect(() => () => { if (pointing.current) focus.show(null) }, [focus])
  if (!alias) return null
  const where = alias.owner == null ? 'at the top level' : `in ${owner.name}`
  // A loop tile: what it names holds what the tile is in (a containment cycle).
  const loop = !!alias.loop
  return (
    <button
      type="button" tabIndex={tab}
      id={nameIdOf(id)}
      className="gx-alias nodrag nopan relative h-full w-full rounded-[14px] border border-dashed bg-canvas-elevated/80 flex items-center gap-2.5 px-2.5 text-left hover:bg-canvas-elevated transition-colors duration-150"
      style={{ borderColor: `${color}73` }}
      data-alias-of={alias.of}
      {...(loop ? { 'data-alias-loop': '' } : {})}
      onPointerEnter={() => { pointing.current = true; focus.show(alias.of) }}
      onPointerLeave={() => { pointing.current = false; focus.show(null) }}
      onClick={(e) => { e.stopPropagation(); pointing.current = false; focus.show(null); actions.reveal(alias.of) }}
      aria-label={loop ? `${name} holds this — go to it` : `${name}, shown ${where} — go there`}
      title={loop ? `${name} holds this, and this is inside it: a containment loop. Go to it.` : `${name} is in here too. It is shown ${where}: go there.`}
    >
      <span className="gx-icon w-8 h-8 rounded-[10px] flex items-center justify-center flex-shrink-0" style={{ background: `linear-gradient(140deg, ${color}38 0%, ${color}12 100%)` }}>
        <DynamicIcon name={icon} className="w-4 h-4" style={{ color }} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="gx-tile-label block truncate text-[13px] font-medium text-ink">{name}</span>
        <span className="gx-detail flex items-center gap-0.5 min-w-0 text-[11px] text-ink-muted">
          <span className="truncate">{loop ? '↻ Holds this' : `Shown ${where}`}</span>
          <ChevronRight className="w-3 h-3 flex-shrink-0" aria-hidden />
        </span>
      </span>
    </button>
  )
}, sameBoardNode)

/** A chip at the board's edge: lineage with an entity outside the scope — what flows in from it
 *  (left) or out to it (right). A click goes there. */
export const StubTile = memo(function StubTile({ id, data }: NodeProps<BoardNode>) {
  if (data.kind !== 'stub') return null
  return data.folded ? <FoldChip id={id} data={data} /> : <Stub id={id} data={data} />
}, sameBoardNode)

/** The chips past what a side of the board holds, as one: how many, and what flows through them. */
function FoldChip({ id, data }: { id: string; data: StubNodeData }) {
  const light = useEntityLight(id)
  const inbound = data.side === 'in'
  const flows = `${formatCount(data.weight)} ${data.weight === 1 ? 'flow' : 'flows'} ${inbound ? 'in' : 'out'}`
  return (
    <div
      className={cn(
        'gx-stub relative h-full w-full rounded-xl border border-dashed bg-canvas-elevated/80 flex flex-col justify-center px-3',
        inbound ? 'text-left' : 'text-right',
        lightClass(light),
      )}
      style={{ borderColor: `rgb(var(--nx-lineage-${inbound ? 'in' : 'out'}-rgb) / 0.4)` }}
      data-tile-id={id}
      title={`${data.folded} more entities beside the board · ${flows}`}
    >
      <span className="gx-tile-label block truncate text-[12.5px] font-medium text-ink">+{data.folded} more</span>
      <span className="gx-detail block text-[10.5px] text-ink-muted tabular-nums">{flows}</span>
    </div>
  )
}

function Stub({ id, data }: { id: string; data: StubNodeData }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const light = useEntityLight(id)
  const node = useCanvasStore((s) => nodeIndexOf(s.nodes).get(data.entity))
  const persona = usePersonaMode()
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const name = resolveEntityName(node?.data, persona, data.entity)
  const color = type?.visual?.color ?? generateColorFromType(typeId)
  const inbound = data.side === 'in'
  const dir = inbound ? 'in' : 'out'
  const count = formatCount(data.weight)
  const says = inbound ? `${count} ${data.weight === 1 ? 'flow' : 'flows'} in` : `${count} ${data.weight === 1 ? 'flow' : 'flows'} out`
  return (
    <button
      type="button" tabIndex={tab}
      id={nameIdOf(id)}
      className={cn(
        'gx-stub nodrag nopan relative h-full w-full rounded-xl border bg-canvas-elevated/95 flex items-center gap-2.5 px-2.5',
        'shadow-[0_1px_2px_rgb(0_0_0/0.06)] hover:shadow-[0_6px_16px_-6px_rgb(0_0_0/0.25)] transition-shadow duration-150',
        inbound ? 'flex-row text-left' : 'flex-row-reverse text-right',
        lightClass(light),
      )}
      style={{ borderColor: `rgb(var(--nx-lineage-${dir}-rgb) / 0.4)` }}
      data-tile-id={id}
      onClick={(e) => { e.stopPropagation(); actions.reach(data.entity) }}
      aria-label={`${says} ${inbound ? 'from' : 'to'} ${name} — go there`}
      title={`${says} ${inbound ? 'from' : 'to'} ${name}. Go there.`}
    >
      <span className="w-7 h-7 rounded-lg flex items-center justify-center flex-shrink-0" style={{ background: `${color}22` }}>
        <DynamicIcon name={type?.visual?.icon ?? generateIconFallback(typeId)} className="w-3.5 h-3.5" style={{ color }} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="gx-tile-label block truncate text-[12.5px] font-medium text-ink">{name}</span>
        <span className="gx-detail block text-[10.5px] text-ink-muted tabular-nums">{says}</span>
      </span>
      <ArrowRight className="w-3.5 h-3.5 flex-shrink-0" style={{ color: `rgb(var(--nx-lineage-${dir}-rgb))` }} aria-hidden />
    </button>
  )
}
