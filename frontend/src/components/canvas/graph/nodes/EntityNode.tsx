/**
 * An entity on the board — one node type, so opening one never remounts it:
 *  - CARD: closed. Its type's glyph, its name (business or technical), its identifier in the
 *    Technical view, its type and the system it lives in, its facts (tags, owner — only what it
 *    carries), and a pill saying how many it holds that opens it in place.
 *  - FRAME: open, holding its children (drawn as nodes inside it): an island at the first two
 *    levels (a tinted region, then a raised panel, each headed like a summary card), a section
 *    below them (a rail down its side and a header row), and nothing at all when it holds only one
 *    open container (its island's header names it).
 *  - ROWS: open, its children all leaves — listed as rows inside the card (a table's columns, each
 *    with its data type).
 *  - SUMMARY (Tree): open, what it holds hanging below it — a larger card: its words on a wash of
 *    its type's colour, and a row of figures: how many it holds, its lineage in and out, its
 *    owner and tags.
 *
 * In a trace, a card wears its part in the lineage (`data-trace-role`: the focus, upstream,
 * downstream, both, or a container the flow passes through) and says how much inside it is on the
 * lineage; an entity the trace reached and the board never loaded reads from the trace.
 *
 * Sizes come from the board's tokens, never from the content: text truncates, the card never
 * grows. Everything a card shows of the reader's state (selected, pulsing, where the reader is) is
 * read per card from the stores with a primitive selector, so a click re-renders the card it
 * touched and no other.
 */
import { Fragment, memo, useMemo, useState, type CSSProperties, type ReactNode } from 'react'
import type { NodeProps } from '@xyflow/react'
import { ArrowDownLeft, ArrowUpRight, ChevronRight, Ellipsis, EyeOff, Focus, GitBranch, GripVertical, Info, Layers, ListFilter, Plus, RotateCw, Search } from 'lucide-react'
import { cn } from '@/lib/utils'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useCanvasIdentityProperty } from '@/components/dataSource/NodeIdentity'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName, technicalIdentity } from '@/lib/entityDisplayName'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { useChangesInsideStore } from '@/features/versioning/hooks/useChangesInside'
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useBoardActions, useBoardTokens, useBoardWritable } from '../boardContext'
import { formatCount } from '../lines/geometry'
import { frameChrome, KPI_ROW_H } from '../layout/tokens'
import type { VisibleEntity } from '../model/types'
import { lightClass, pathClass, useEntityLight, useInsideHere, useIsPointedAt, usePathLight } from '../state/boardFocus'
import { usePorts } from '../state/boardPorts'
import { useChangeBehind, useChangedInside, useStagedInside } from '../state/boardChanges'
import { useBoardEntity, useBoardEntityReader, useTraceMark, useTracing } from '../state/boardTrace'
import { useColumnFilter, useEditingColumns } from '../state/columnFilters'
import { sameBoardNode, type BoardNode, type EntityNodeData } from '../toFlow'
import { ChangedInside, ColumnRow, ConnectHandle, ExpandPill, FactsLine, LinkHandle, SavedInside } from './CardParts'
import { ColumnFilterBox, ColumnFilterChip } from './ColumnFilter'
import { cardFacts, type CardFacts } from './cardFacts'
import { PortRails } from './PortRails'
import { MatchBadge } from './SearchMarks'
import { searchClass, useSearchMark } from './searchMark'
import { useChangeMark } from './useChangeMark'
import { ruleAttributes, useRowRuleLooks, useRuleLook } from './useRuleLook'
import { RuleChipRow } from '../../property-manager/DisplayRuleTagChips'
import type { DisplayRuleTag } from '@/store/displayRuleMatchStore'
import { CardA11y } from './CardA11y'
import { RowsList } from './RowsList'
import { useCardKeyed, useCardTab } from '../state/boardCursor'

/** How an entity reads: its name for this persona, its identifier, its type's look, and the
 *  system it lives in — and whether the reader shows its type's icon and names its type (the
 *  Display menu's switches, shared with the other canvases). */
function useEntityLook(id: string, node: LineageNode | undefined) {
  const persona = usePersonaMode()
  const identityProperty = useCanvasIdentityProperty()
  const showIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const showsIcon = usePreferencesStore((s) => s.showCanvasEntityIcons) ?? true
  const showsType = usePreferencesStore((s) => s.showCanvasTypeBadge) ?? true
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const name = resolveEntityName(node?.data, persona, id)
  const technical = showIds ? technicalIdentity(node?.data, persona, { identityProperty, urn: id, name }) : undefined
  const holds = type?.hierarchy?.canContain ?? []
  const source = (node?.data as { sourceSystem?: unknown } | undefined)?.sourceSystem
  return {
    name,
    technical,
    /** The data source's identifier property, for its rows to name theirs by. */
    identityProperty,
    typeId,
    typeName: type?.name ?? typeId,
    color: type?.visual?.color ?? generateColorFromType(typeId),
    icon: type?.visual?.icon ?? generateIconFallback(typeId),
    /** What it holds, as a noun: one type's plural, or "items". */
    childNoun: holds.length === 1 ? holds[0] : undefined,
    /** The system it lives in, when it says. */
    source: typeof source === 'string' && source.trim() ? source.trim() : undefined,
    /** Its type's glyph is drawn; else its text takes the room. */
    showsIcon,
    /** Its type is named on its type line and in what an open container holds; its dot stays. */
    showsType,
  }
}
type Look = ReturnType<typeof useEntityLook>

/** What a card's hidden description says of an entity, from what each view reads already
 *  (`CardA11y`). */
const a11yState = (entity: VisibleEntity, look: Look, noun: string) => ({
  type: look.typeName,
  container: entity.isContainer,
  open: entity.expanded,
  count: entity.childCount ?? (entity.loadedChildren > 0 ? entity.loadedChildren : null),
  noun,
  failed: entity.failed && entity.loadedChildren === 0,
  empty: entity.empty,
})

const upperFirst = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

function useChildNoun(childType: string | undefined, count: number): string {
  const type = useViewEntityType(childType ?? '')
  if (!childType) return count === 1 ? 'item' : 'items'
  const singular = (type?.name ?? childType).toLowerCase()
  const plural = (type?.pluralName ?? `${type?.name ?? childType}s`).toLowerCase()
  return count === 1 ? singular : plural
}

const useSelected = (id: string) => useCanvasStore((s) => s.selectedNodeIds.includes(id))
const usePulsing = (id: string) => useCanvasStore((s) => s.pulseNodeIds.has(id))

/** Its facts line, when the density has room for one and it carries any. */
function useFacts(node: LineageNode | undefined, room: boolean): CardFacts | null {
  const data = node?.data as Record<string, unknown> | undefined
  return useMemo(() => (room ? cardFacts(data) : null), [room, data])
}

const TILE = {
  xs: { box: 'w-5 h-5 rounded-md', glyph: 'w-3 h-3' },
  sm: { box: 'w-6 h-6 rounded-lg', glyph: 'w-3.5 h-3.5' },
  md: { box: 'w-8 h-8 rounded-[10px]', glyph: 'w-4 h-4' },
  lg: { box: 'w-9 h-9 rounded-[11px]', glyph: 'w-[18px] h-[18px]' },
} as const

/** The type's glyph: a squircle washed in its colour. */
function IconTile({ icon, color, size = 'lg' }: { icon: string; color: string; size?: keyof typeof TILE }) {
  return (
    <span
      className={cn('gx-icon flex-shrink-0 flex items-center justify-center', TILE[size].box)}
      style={{ background: `linear-gradient(140deg, ${color}38 0%, ${color}12 100%)`, boxShadow: `inset 0 0 0 1px ${color}2b` }}
    >
      <DynamicIcon name={icon} className={TILE[size].glyph} style={{ color }} />
    </span>
  )
}

/** "Table · Snowflake" — its type and the system it lives in; with a count, how many it holds
 *  ("System · 6 applications"); in a trace, how much inside it is on the lineage; where a card has
 *  no room for its facts line, the display rules that tag it as dots; a table's column filter, as
 *  a chip. */
function Meta({ look, count, noun, lineage, dots, chip }: { look: Look; count?: number | null; noun?: string; lineage?: string; dots?: ReadonlyArray<DisplayRuleTag>; chip?: ReactNode }) {
  const parts: ReactNode[] = []
  if (look.showsType) parts.push(look.typeName)
  if (count != null && count > 0) parts.push(`${count.toLocaleString()} ${noun}`)
  if (lineage) parts.push(<span className="gx-lineage-count font-medium text-accent-lineage">{lineage}</span>)
  if (look.source) parts.push(look.source)
  return (
    <span className="gx-meta flex items-center gap-1.5 min-w-0 text-[11px] leading-[14px] text-ink-muted">
      <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: look.color }} aria-hidden />
      <span className="truncate">
        {parts.map((part, i) => <Fragment key={i}>{i > 0 && ' · '}{part}</Fragment>)}
      </span>
      {dots && dots.length > 0 && <RuleChipRow tags={dots} size="dot" max={3} className="flex-shrink-0" />}
      {chip}
    </span>
  )
}

const ID_STYLE: CSSProperties = { direction: 'rtl', textAlign: 'left' }

/** In a trace, what a closed card holds on the lineage — "4 on this lineage", or "≈12 flows" while
 *  only a roll-up has said — unless the reader turned the counts off (as on the Context View). */
function useLineageNote(id: string, open: boolean): string | undefined {
  const traced = useTraceMark(id)
  const show = usePreferencesStore((s) => s.showLineageCounts) ?? true
  if (!traced || !show || open) return undefined
  if (traced.onLineage > 0) return `${traced.onLineage.toLocaleString()} on this lineage`
  if (traced.approx) return `≈${traced.approx.toLocaleString()} ${traced.approx === 1 ? 'flow' : 'flows'}`
  return undefined
}

/** One container on a Flow card's path chip: a click opens its menu (close it, focus inside it…). */
function PathStep({ id }: { id: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const node = useBoardEntity(id)
  const persona = usePersonaMode()
  const name = resolveEntityName(node?.data, persona, id)
  const where = usePathLight(id)
  return (
    <button
      type="button" tabIndex={tab}
      className={cn('gx-step nodrag nopan truncate min-w-0 max-w-[110px] hover:text-ink transition-colors', pathClass(where))}
      data-menu-id={id}
      title={name}
      aria-haspopup="menu" data-canvas-menu-trigger
      onClick={(e) => { e.stopPropagation(); actions.openMenu(id, e) }}
    >
      {name}
    </button>
  )
}

/** Flow: the open containers a card is drawn out of — the innermost two, the rest folded. */
function PathChip({ path }: { path: readonly string[] }) {
  const shown = path.slice(-2)
  const sep = <ChevronRight className="w-2.5 h-2.5 flex-shrink-0 opacity-60" aria-hidden />
  return (
    <span className="gx-path flex items-center gap-0.5 min-w-0 h-4 text-[10.5px] leading-4 text-ink-muted">
      {path.length > shown.length && <><span className="flex-shrink-0" title={`${path.length - shown.length} more above`}>…</span>{sep}</>}
      {shown.map((id, i) => (
        <span key={id} className="contents">
          {i > 0 && sep}
          <PathStep id={id} />
        </span>
      ))}
    </span>
  )
}

const NO_RULES: ReadonlyArray<DisplayRuleTag> = []

/** A card's words, each line a fixed height (`CARD_LINE`: Flow's path 16, name 18 a line,
 *  identifier 12, type line 14, facts 18, 2 apart), centred in the card: where it sits (Flow), its
 *  name, its identifier (Technical view), its type line, and its facts — the display rules that tag
 *  it first. Where the density leaves no room for a facts line (`room`), the rules are dots on the
 *  type line. */
function CardText({ look, facts, rules = NO_RULES, room = false, lines, path, note, lineage, chip }: { look: Look; facts: CardFacts | null; rules?: ReadonlyArray<DisplayRuleTag>; room?: boolean; lines: 1 | 2; path?: readonly string[]; note?: ReactNode; lineage?: string; chip?: ReactNode }) {
  return (
    <span className="gx-text flex flex-col justify-center gap-0.5 min-w-0 flex-1">
      {path && path.length > 0 && <PathChip path={path} />}
      <span
        className={cn('gx-name text-ink text-[13.5px] leading-[18px] font-semibold tracking-tight break-words', lines === 1 ? 'line-clamp-1' : 'line-clamp-2')}
        title={look.name}
      >
        {look.name}
      </span>
      {look.technical && (
        <span className="gx-detail text-[10px] leading-[12px] font-mono text-ink-muted/75 truncate" style={ID_STYLE} title={`${look.technical.property}: ${look.technical.value}`}>
          {look.technical.value}
        </span>
      )}
      {note ?? <Meta look={look} lineage={lineage} dots={room ? undefined : rules} chip={chip} />}
      {(facts || (room && rules.length > 0)) && <FactsLine facts={facts} rules={rules} />}
    </span>
  )
}

/** What an open container drawn as a card (Tree, Flow) says in place of its type when it has
 *  nothing to draw: nothing inside, or a load that failed — to retry. */
function CardNote({ id, entity }: { id: string; entity: VisibleEntity }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  if (entity.empty) return <span className="gx-meta text-[11px] leading-[14px] text-ink-muted">Nothing inside</span>
  return (
    <span className="gx-meta flex items-center gap-1 text-[11px] leading-[14px] text-ink-muted">
      Couldn’t load ·
      <button
        type="button" tabIndex={tab}
        className="nodrag nopan inline-flex items-center gap-0.5 font-medium text-accent-lineage hover:underline"
        onClick={(e) => { e.stopPropagation(); actions.retry(id) }}
      >
        <RotateCw className="w-3 h-3" /> Retry
      </button>
    </span>
  )
}

/** The hover tools: focus inside it, search inside it, filter an open table's columns, trace its
 *  lineage, its details, and in the Technical view the rest of its menu — in a trace, trace from it,
 *  its details and its menu (focusing or searching would leave the trace); in a draft the reader
 *  may write, its grip, and the link handle on its right edge. On a card they sit on its top edge
 *  (the card rises above its neighbours while pointed at: `.gx-n-card:hover`); in a frame's header,
 *  at its right end. Drawn while the pointer is on it (the board's focus store, which every move off
 *  a card clears). */
const TOOL = 'nodrag nopan w-[22px] h-[22px] rounded-md flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/10'
const INLINE_TOOL = 'bg-canvas-elevated/90 shadow-sm'

/** Drag an entity by it to move it inside another — a change to the data (edit/useGripMove.ts) —
 *  or press it from the keyboard, which asks where to (Move to another parent). Offered while the
 *  board takes edits; React Flow never drags a card by it (`nodrag`), so a plain drag of the card
 *  still only arranges the view. */
function Grip({ id, name, className }: { id: string; name: string; className: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  return (
    <button
      type="button" tabIndex={tab}
      className={cn(className, 'cursor-grab touch-none')}
      aria-label={`Move ${name} to another parent`}
      title="Drag to move it inside another entity, or to the top level"
      onPointerDown={(e) => { e.stopPropagation(); actions.grip(id, e) }}
      onClick={(e) => {
        e.stopPropagation()
        // Enter or Space on it — a click no pointer made: where to move it is asked instead.
        if (e.detail === 0) actions.moveTo?.(id)
      }}
    >
      <GripVertical className="w-3.5 h-3.5" />
    </button>
  )
}

function HoverTools({ id, name, deep, holds = deep, edge = true, editable = false, filterable = false }: { id: string; name: string; deep: boolean; holds?: boolean; edge?: boolean; editable?: boolean; filterable?: boolean }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  // Drawn for the card under the pointer, or holding keyboard focus, only: a board of hundreds of
  // cards carries none of them.
  const pointed = useIsPointedAt(id)
  const keyed = useCardKeyed()
  const tracing = useTracing()
  const writable = useBoardWritable()
  if (!pointed && !keyed) return null
  return (
    <>
      <span
        className={cn(
          'gx-actions absolute flex items-center gap-0.5 animate-in fade-in duration-150',
          edge
            ? '-top-[13px] right-3 p-0.5 rounded-lg bg-canvas-elevated border border-black/[0.08] dark:border-white/[0.1] shadow-[0_6px_16px_-6px_rgb(0_0_0/0.3)]'
            : 'right-1.5 top-1/2 -translate-y-1/2',
        )}
      >
        {editable && writable && <Grip id={id} name={name} className={cn(TOOL, !edge && INLINE_TOOL)} />}
        {deep && !tracing && (
          <button
            type="button" tabIndex={tab}
            className={cn(TOOL, !edge && INLINE_TOOL)}
            aria-label={`Focus inside ${name}`}
            title="Focus inside"
            onClick={(e) => { e.stopPropagation(); actions.focusInside(id) }}
          >
            <Focus className="w-3.5 h-3.5" />
          </button>
        )}
        {holds && !tracing && (
          <button
            type="button" tabIndex={tab}
            className={cn(TOOL, !edge && INLINE_TOOL)}
            aria-label={`Search inside ${name}`}
            title="Search inside"
            onClick={(e) => { e.stopPropagation(); actions.searchInside(id) }}
          >
            <Search className="w-3.5 h-3.5" />
          </button>
        )}
        {filterable && !tracing && (
          <button
            type="button" tabIndex={tab}
            className={cn(TOOL, !edge && INLINE_TOOL)}
            aria-label={`Filter columns of ${name}`}
            title="Filter columns"
            onClick={(e) => { e.stopPropagation(); actions.filterColumns(id) }}
          >
            <ListFilter className="w-3.5 h-3.5" />
          </button>
        )}
        <button
          type="button" tabIndex={tab}
          className={cn(TOOL, !edge && INLINE_TOOL)}
          aria-label={`Trace ${name}`}
          title={tracing ? 'Trace from here (T)' : 'Trace lineage (T)'}
          onClick={(e) => { e.stopPropagation(); actions.trace(id) }}
        >
          <GitBranch className="w-3.5 h-3.5" />
        </button>
        <button
          type="button" tabIndex={tab}
          className={cn(TOOL, !edge && INLINE_TOOL)}
          aria-label={`Details of ${name}`}
          title="Details"
          onClick={(e) => { e.stopPropagation(); actions.openDetails(id) }}
        >
          <Info className="w-3.5 h-3.5" />
        </button>
        <MoreTool id={id} name={name} className={cn(TOOL, !edge && INLINE_TOOL)} />
      </span>
      {editable && writable && <ConnectHandle id={id} />}
    </>
  )
}

/** The rest of its menu, as a right-click opens it — in the Technical view, as on the Graph canvas.
 *  (An island's or a section's header always offers it: `MenuButton`.) */
function MoreTool({ id, name, className }: { id: string; name: string; className: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  if (usePersonaMode() !== 'technical') return null
  return (
    <button
      type="button" tabIndex={tab}
      className={className}
      aria-label={`More for ${name}`}
      title="More"
      aria-haspopup="menu" data-canvas-menu-trigger
      onClick={(e) => { e.stopPropagation(); actions.openMenu(id, e) }}
    >
      <Ellipsis className="w-3.5 h-3.5" />
    </button>
  )
}

/** A level an island's tab names before its own — a container merged into it, holding only it.
 *  A click opens that level's menu (close it, focus inside it, its details). */
function ChainStep({ id }: { id: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const node = useBoardEntity(id)
  const persona = usePersonaMode()
  const name = resolveEntityName(node?.data, persona, id)
  const where = usePathLight(id)
  return (
    <>
      <button
        type="button" tabIndex={tab}
        className={cn('gx-step nodrag nopan truncate min-w-0 max-w-[200px] text-ink-secondary hover:text-ink transition-colors', pathClass(where))}
        data-menu-id={id}
        title={name}
        aria-haspopup="menu" data-canvas-menu-trigger
      onClick={(e) => { e.stopPropagation(); actions.openMenu(id, e) }}
      >
        {name}
      </button>
      <ChevronRight className="gx-step-sep w-3 h-3 flex-shrink-0 text-ink-muted/60" aria-hidden />
    </>
  )
}

/** The rest of an open container's menu (focus inside, open levels, details…). */
function MenuButton({ id, name }: { id: string; name: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  return (
    <button
      type="button" tabIndex={tab}
      className="gx-tab-tool nodrag nopan flex-shrink-0 w-6 h-6 rounded-full flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/10 transition-colors"
      aria-label={`More for ${name}`}
      title="More"
      aria-haspopup="menu" data-canvas-menu-trigger
      onClick={(e) => { e.stopPropagation(); actions.openMenu(id, e) }}
    >
      <Ellipsis className="w-4 h-4" />
    </button>
  )
}

/** "System · 12 of 40" — its type, and how much of what it holds shows; with types not named,
 *  "12 of 40 applications". */
function useHolding(entity: VisibleEntity, look: Look): string {
  const total = entity.childCount ?? entity.loadedChildren
  const shown = entity.hiddenChildren != null ? total - entity.hiddenChildren : entity.loadedChildren
  const noun = useChildNoun(look.childNoun, total)
  const type = look.showsType ? `${look.typeName} · ` : ''
  if (entity.childCount != null && entity.childCount > 0 && shown < total) {
    const of = `${Math.max(0, Math.min(shown, total)).toLocaleString()} of ${total.toLocaleString()}`
    return look.showsType ? `${type}${of}` : `${of} ${noun}`
  }
  if (total > 0) return `${type}${total.toLocaleString()} ${noun}`
  return look.showsType ? look.typeName : ''
}

/** The most levels a merged header names one by one: past it, its first and its last, with "…"
 *  between them, so its own name keeps its room however deep the chain. */
const CHAIN_NAMED = 3

/** An open container's names: the levels merged into it, then its own. */
function Names({ entity, look }: { entity: VisibleEntity; look: Look }) {
  const chain = entity.chain
  return (
    <span className="gx-names flex items-center gap-1 min-w-0 font-semibold tracking-tight">
      {chain.length > CHAIN_NAMED
        ? <><ChainStep id={chain[0]} /><FoldedSteps ids={chain.slice(1, -1)} /><ChainStep id={chain[chain.length - 1]} /></>
        : chain.map((step) => <ChainStep key={step} id={step} />)}
      <span className="gx-name truncate text-ink" title={look.name}>{look.name}</span>
    </span>
  )
}

/** The levels a long chain folds, as "…": pointed at, it names them (read then, not kept). */
function FoldedSteps({ ids }: { ids: readonly string[] }) {
  const entityOf = useBoardEntityReader()
  const persona = usePersonaMode()
  const [names, setNames] = useState<string>()
  const count = `${ids.length.toLocaleString()} more levels`
  return (
    <>
      <span
        className="gx-step gx-step--folded flex-shrink-0 text-ink-muted"
        title={names ?? count}
        onPointerEnter={() => setNames(ids.map((id) => resolveEntityName(entityOf(id)?.data, persona, id)).join(' › '))}
      >
        <span aria-hidden>…</span>
        <span className="sr-only">{count}</span>
      </span>
      <ChevronRight className="gx-step-sep w-3 h-3 flex-shrink-0 text-ink-muted/60" aria-hidden />
    </>
  )
}

/** What an open container shows when it holds nothing to draw: nothing inside, or a failed load. */
function FrameNote({ id, entity, top }: { id: string; entity: VisibleEntity; top: number }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  if (entity.empty) {
    return (
      <div className="absolute inset-x-0 bottom-0 flex items-center justify-center text-[12px] text-ink-muted" style={{ top }}>
        Nothing inside
      </div>
    )
  }
  if (!entity.failed || entity.loadedChildren > 0) return null
  return (
    <div className="absolute inset-x-0 bottom-0 flex items-center justify-center gap-2 text-[12px] text-ink-muted" style={{ top }}>
      Couldn’t load what’s inside.
      <button type="button" tabIndex={tab} className="nodrag nopan inline-flex items-center gap-1 text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.retry(id) }}>
        <RotateCw className="w-3 h-3" /> Retry
      </button>
    </div>
  )
}

function CardView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useBoardEntity(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const pulsing = usePulsing(id)
  const light = useEntityLight(id)
  const where = usePathLight(id)
  const inside = useInsideHere(data.path)
  const entity = data.entity
  const facts = useFacts(node, t.facts)
  const noun = useChildNoun(look.childNoun, entity.childCount ?? entity.loadedChildren)
  const mark = useSearchMark(id)
  const traced = useTraceMark(id)
  const lineage = useLineageNote(id, entity.expanded)
  const change = useChangeMark(id, node?.data?.isPending)
  const changedInside = useChangedInside(id)
  // The server's count of what a closed card holds, saved on the draft; staged edits beneath it,
  // which that count doesn't hold, still say "changed inside" beside it.
  const urn = node?.data?.urn ?? id
  // The server's count of the saved changes it holds, at any depth (undefined while none is in).
  const counted = useChangesInsideStore((s) => s.byName.get(urn))
  const stagedInside = useStagedInside(id)
  const saved = entity.isContainer && !entity.expanded ? counted : undefined
  const savedTotal = saved ? saved[0] + saved[1] + saved[2] : 0
  const marksInside = changedInside && (savedTotal === 0 || stagedInside)
  const rule = useRuleLook(id, change !== undefined)
  const painted = ruleAttributes(rule.look)
  return (
    <div
      className={cn(
        'gx-card nx-row-card group/gx relative h-full w-full rounded-[14px] border px-2.5 flex items-center gap-2.5',
        entity.expanded && 'gx-open',
        selected && 'gx-selected',
        pulsing && 'lineage-pulse',
        lightClass(light),
        pathClass(where),
        inside && 'gx-inside',
        searchClass(mark),
      )}
      style={{ '--gx-type': look.color, ...painted.style } as CSSProperties}
      id={`layer-node-${id}`}
      data-entity-id={id}
      data-trace-role={traced?.role}
      data-gx-change={change}
      {...painted.attrs}
    >
      {rule.look.frameKind && <span className="gx-rule-frame" aria-hidden />}
      <CardA11y id={id} name={look.name} {...a11yState(entity, look, noun)} selected={selected} match={mark.match} matchesInside={mark.below} trace={traced?.role} change={change} changedInside={marksInside} savedInside={savedTotal} />
      {mark.below > 0 && <MatchBadge id={id} count={mark.below} className="gx-match-corner" />}
      {/* Zoomed out, where the count beside the pill steps back, a card holding saved changes says so
          on its edge, as one holding staged ones always does. */}
      {(marksInside || savedTotal > 0) && <ChangedInside className={marksInside ? undefined : 'gx-changed-inside--zoomed-out'} />}
      {look.showsIcon && <IconTile icon={look.icon} color={look.color} />}
      <CardText
        look={look}
        facts={facts}
        rules={rule.tags}
        room={t.facts}
        lines={facts || (t.facts && rule.tags.length > 0) ? 1 : t.titleLines}
        path={data.path}
        note={entity.expanded && (entity.empty || (entity.failed && entity.loadedChildren === 0)) ? <CardNote id={id} entity={entity} /> : undefined}
        lineage={lineage}
      />
      {saved && savedTotal > 0 && <SavedInside id={id} urn={urn} name={look.name} counts={saved} />}
      <ExpandPill id={id} name={look.name} entity={entity} noun={noun} />
      <HoverTools id={id} name={look.name} deep={entity.deep} holds={entity.isContainer} editable={!change?.startsWith('removed')} />
      <PortRails end={id} />
    </div>
  )
}

/** An open container's tools in its header: its grip (in a draft), focus inside it, its details. */
function HeadTools({ id, name, deep, editable = false }: { id: string; name: string; deep: boolean; editable?: boolean }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const writable = useBoardWritable()
  return (
    <span className="gx-head-tools gx-tab-tool flex items-center gap-0.5 flex-shrink-0">
      {editable && writable && <Grip id={id} name={name} className={TOOL} />}
      {deep && (
        <button
          type="button" tabIndex={tab}
          className={TOOL}
          aria-label={`Focus inside ${name}`}
          title="Focus inside"
          onClick={(e) => { e.stopPropagation(); actions.focusInside(id) }}
        >
          <Focus className="w-3.5 h-3.5" />
        </button>
      )}
      <button
        type="button" tabIndex={tab}
        className={TOOL}
        aria-label={`Search inside ${name}`}
        title="Search inside"
        onClick={(e) => { e.stopPropagation(); actions.searchInside(id) }}
      >
        <Search className="w-3.5 h-3.5" />
      </button>
      <button
        type="button" tabIndex={tab}
        className={TOOL}
        aria-label={`Details of ${name}`}
        title="Details"
        onClick={(e) => { e.stopPropagation(); actions.openDetails(id) }}
      >
        <Info className="w-3.5 h-3.5" />
      </button>
    </span>
  )
}

/** One of an open container's flows, as a pill in its direction's colour (sized in `em`, so it
 *  grows with its words at mid zoom). */
function Stat({ icon: Icon, value, label, tone }: { icon: typeof Layers; value: string; label: string; tone: 'in' | 'out' }) {
  return (
    <span
      className="gx-figure gx-stat inline-flex items-center gap-[0.3em] h-[2em] px-[0.7em] rounded-full whitespace-nowrap text-[11.5px] text-ink-secondary"
      style={{ background: `rgb(var(--nx-lineage-${tone}-rgb) / 0.1)`, boxShadow: `inset 0 0 0 1px rgb(var(--nx-lineage-${tone}-rgb) / 0.18)` }}
      title={`${value} ${tone === 'in' ? 'flows in to what it holds' : 'flows out of it'}`}
    >
      <Icon className="w-[1.15em] h-[1.15em] flex-shrink-0" style={{ color: `rgb(var(--nx-lineage-${tone}-rgb))` }} aria-hidden />
      <span className="font-semibold tabular-nums text-ink">{value}</span>
      <span>{label}</span>
    </span>
  )
}

/** The flows crossing an open container's edge: into what it holds, and out of it. */
function HeadFigures({ id }: { id: string }) {
  const crossing = usePorts(`crossing:${id}`)
  const into = crossing?.in ?? 0
  const out = crossing?.out ?? 0
  if (into === 0 && out === 0) return null
  return (
    <span className="gx-head-figures flex items-center gap-1.5 flex-shrink-0">
      {into > 0 && <Stat icon={ArrowDownLeft} value={formatCount(into)} label="in" tone="in" />}
      {out > 0 && <Stat icon={ArrowUpRight} value={formatCount(out)} label="out" tone="out" />}
    </span>
  )
}

/** The display rules that tag an open container, as chips in its header. */
function HeadRules({ tags }: { tags: ReadonlyArray<DisplayRuleTag> }) {
  if (tags.length === 0) return null
  return <RuleChipRow tags={tags} size="xs" max={2} className="gx-rule-chips flex-nowrap flex-shrink-0" />
}

/** An open container at the first or second level: an island — a region tinted in its type's
 *  colour at the first level, a raised panel at the second — headed like a summary card: its glyph,
 *  the levels merged into it and its name, its type and how much of what it holds shows, the flows
 *  crossing its edge, its owner and tags, its tools, and the pill that closes it. What it holds
 *  reads below: its closed children, then what is open in it. */
function IslandView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useBoardEntity(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const pulsing = usePulsing(id)
  const entity = data.entity
  const chrome = frameChrome(entity, t)
  const holding = useHolding(entity, look)
  const where = usePathLight(id)
  const facts = useFacts(node, t.facts)
  const noun = useChildNoun(look.childNoun, entity.childCount ?? entity.loadedChildren)
  // Room for two lines (its name over what it is) at the roomier densities; else one.
  const twoLines = chrome.header >= 52
  const mark = useSearchMark(id)
  const change = useChangeMark(id, node?.data?.isPending)
  const rule = useRuleLook(id, change !== undefined)
  const painted = ruleAttributes(rule.look)
  return (
    <div
      className={cn('gx-frame gx-island relative h-full w-full', selected && 'gx-selected', pulsing && 'lineage-pulse', pathClass(where), searchClass(mark))}
      style={{ '--gx-type': look.color, ...painted.style } as CSSProperties}
      data-entity-id={id}
      data-island-level={entity.level}
      data-gx-change={change}
      {...painted.attrs}
    >
      {rule.look.frameKind && <span className="gx-rule-frame" aria-hidden />}
      <CardA11y id={id} name={look.name} {...a11yState(entity, look, noun)} selected={selected} match={mark.match} matchesInside={mark.below} change={change} />
      {/* Its header is the island, to a link drawn onto it (a drop in its body lands on nothing). */}
      <div id={`layer-node-${id}`} className="gx-frame__header gx-island__head relative flex items-center gap-3" style={{ height: chrome.header, paddingInline: chrome.pad }}>
        {look.showsIcon && <IconTile icon={look.icon} color={look.color} size={twoLines ? (entity.level === 1 ? 'lg' : 'md') : 'sm'} />}
        <div className={cn('gx-tab min-w-0 flex-1 flex', twoLines ? 'flex-col justify-center gap-0.5' : 'items-center gap-2')}>
          <span className="gx-island__title min-w-0 flex"><Names entity={entity} look={look} /></span>
          <span className="gx-meta truncate text-[11.5px] leading-[15px] text-ink-muted">{holding}</span>
        </div>
        {mark.below > 0 && <MatchBadge id={id} count={mark.below} />}
        <HeadRules tags={rule.tags} />
        <HeadFigures id={id} />
        {facts && entity.level === 1 && <span className="gx-head-facts flex-shrink min-w-0 max-w-[260px] flex"><FactsLine facts={facts} /></span>}
        <HeadTools id={id} name={look.name} deep={entity.deep} editable={!change?.startsWith('removed')} />
        <MenuButton id={id} name={look.name} />
        <ExpandPill id={id} name={look.name} entity={entity} noun={noun} />
        <PortRails end={id} />
        {!change?.startsWith('removed') && <LinkHandle id={id} keyboard />}
      </div>
      <span className="gx-far-title" aria-hidden>{look.name}</span>
      <FrameNote id={id} entity={entity} top={chrome.header} />
    </div>
  )
}

/** An open container from the third level down: a section — a rail in its type's colour down its
 *  left side and the faintest wash of it, headed by one row (its glyph, its name, its type and how
 *  much shows, its flows, the pill that closes it): what it holds sits beside the rail, so the
 *  containers around a card read like an outline's indents, never as boxes in boxes. */
function SectionView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useBoardEntity(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const pulsing = usePulsing(id)
  const entity = data.entity
  const chrome = frameChrome(entity, t)
  const holding = useHolding(entity, look)
  const where = usePathLight(id)
  const noun = useChildNoun(look.childNoun, entity.childCount ?? entity.loadedChildren)
  const mark = useSearchMark(id)
  const change = useChangeMark(id, node?.data?.isPending)
  const rule = useRuleLook(id, change !== undefined)
  const painted = ruleAttributes(rule.look)
  return (
    <div
      className={cn('gx-frame gx-section relative h-full w-full', selected && 'gx-selected', pulsing && 'lineage-pulse', pathClass(where), searchClass(mark))}
      style={{ '--gx-type': look.color, ...painted.style } as CSSProperties}
      data-entity-id={id}
      data-section-level={entity.level}
      data-gx-change={change}
      {...painted.attrs}
    >
      {rule.look.frameKind && <span className="gx-rule-frame" aria-hidden />}
      <CardA11y id={id} name={look.name} {...a11yState(entity, look, noun)} selected={selected} match={mark.match} matchesInside={mark.below} change={change} />
      <div id={`layer-node-${id}`} className="gx-frame__header gx-section__head relative flex items-center gap-2" style={{ height: chrome.header, paddingInline: chrome.pad }}>
        {look.showsIcon && <IconTile icon={look.icon} color={look.color} size="sm" />}
        <div className="gx-tab min-w-0 flex-1 flex items-center gap-2">
          <span className="gx-section__title min-w-0 flex text-[13.5px] leading-[18px]"><Names entity={entity} look={look} /></span>
          <span className="gx-meta flex-shrink-0 text-[11px] text-ink-muted whitespace-nowrap">{holding}</span>
        </div>
        {mark.below > 0 && <MatchBadge id={id} count={mark.below} />}
        <HeadRules tags={rule.tags} />
        <HeadFigures id={id} />
        <HeadTools id={id} name={look.name} deep={entity.deep} editable={!change?.startsWith('removed')} />
        <MenuButton id={id} name={look.name} />
        <ExpandPill id={id} name={look.name} entity={entity} noun={noun} />
        <PortRails end={id} />
        {!change?.startsWith('removed') && <LinkHandle id={id} keyboard />}
      </div>
      <span className="gx-far-title" aria-hidden>{look.name}</span>
      <FrameNote id={id} entity={entity} top={chrome.header} />
    </div>
  )
}

/** A table's card: its header as any card's, then its columns as rows, then how many more. */
function RowsView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const tab = useCardTab()
  const node = useBoardEntity(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const actions = useBoardActions()
  const pulsing = usePulsing(id)
  const light = useEntityLight(id)
  const where = usePathLight(id)
  const inside = useInsideHere(data.path)
  const entity = data.entity
  const facts = useFacts(node, t.facts)
  const noun = useChildNoun(look.childNoun, entity.childCount ?? entity.loadedChildren)
  // Its rows' list is named for what they are, however many ("Columns of orders").
  const listNoun = useChildNoun(look.childNoun, 2)
  // Rows the search's Show only or Hide left out, and the rows Show more can still bring.
  const left = entity.filteredOut ?? 0
  const beyond = entity.hiddenChildren == null ? null : entity.hiddenChildren - left
  const onlyLeft = left > 0 && beyond === 0
  const moreNoun = useChildNoun(look.childNoun, onlyLeft ? left : beyond ?? 2)
  const mark = useSearchMark(id)
  const traced = useTraceMark(id)
  const change = useChangeMark(id, node?.data?.isPending)
  const changedBehind = useChangeBehind(id)
  const rule = useRuleLook(id, change !== undefined)
  const painted = ruleAttributes(rule.look)
  const rowRules = useRowRuleLooks(entity.rows)
  // Filter columns: its box in place of the name while the reader types; closed, a chip on the
  // type line. A trace draws the table whole, so neither shows in one.
  const tracing = useTracing()
  const columnFilter = useColumnFilter(id)
  const editing = useEditingColumns(id) && !tracing
  const narrowed = entity.narrowed
  // How many of its columns match: every one, when they are all loaded or the server sent all it
  // found; else at least these.
  const matched = entity.loadedChildren - left
  const exact = narrowed === 'complete' || (columnFilter?.found != null && !columnFilter.found.more)
  return (
    <div
      className={cn(
        'gx-card gx-rows nx-row-card group/gx relative h-full w-full rounded-[14px] border',
        selected && 'gx-selected',
        pulsing && 'lineage-pulse',
        lightClass(light),
        pathClass(where),
        inside && 'gx-inside',
        searchClass(mark),
      )}
      style={{ '--gx-type': look.color, ...painted.style } as CSSProperties}
      id={`layer-node-${id}`}
      data-entity-id={id}
      data-trace-role={traced?.role}
      data-gx-change={change}
      {...painted.attrs}
    >
      {rule.look.frameKind && <span className="gx-rule-frame" aria-hidden />}
      <CardA11y id={id} name={look.name} {...a11yState(entity, look, noun)} selected={selected} match={mark.match} matchesInside={mark.below} trace={traced?.role} change={change} changedInside={changedBehind} />
      {mark.below > 0 && <MatchBadge id={id} count={mark.below} className="gx-match-corner" />}
      {changedBehind && <ChangedInside />}
      <div className="gx-rows-head relative flex items-center gap-2.5 px-2.5" style={{ height: t.cardH }}>
        {look.showsIcon && <IconTile icon={look.icon} color={look.color} />}
        {editing ? <ColumnFilterBox id={id} name={look.name} /> : (
          <CardText
            look={look} facts={facts} rules={rule.tags} room={t.facts} lines={facts || (t.facts && rule.tags.length > 0) ? 1 : t.titleLines} path={data.path}
            chip={columnFilter && !tracing ? <ColumnFilterChip id={id} query={columnFilter.query} /> : undefined}
          />
        )}
        <ExpandPill id={id} name={look.name} entity={entity} noun={noun} />
        <HoverTools id={id} name={look.name} deep={entity.deep} holds={entity.isContainer} editable={!change?.startsWith('removed')} filterable />
        <PortRails end={id} />
      </div>
      <RowsList
        rows={entity.rows} label={`${upperFirst(listNoun)} of ${look.name}`} tab={tab}
        row={(rowId, i, active) => <ColumnRow key={rowId} id={rowId} index={i} color={look.color} card={id} rule={rowRules[i]} icon={look.showsIcon} identity={look.identityProperty} active={active} />}
      >
        {entity.rows.length === 0 && entity.loading && [0, 1, 2].map((i) => (
          <div key={i} className="flex items-center gap-2 px-3 border-t border-black/[0.045] dark:border-white/[0.05]" style={{ height: t.rowH }}>
            <span className="h-2 rounded-full bg-black/[0.07] dark:bg-white/[0.08] animate-pulse" style={{ width: `${55 - i * 12}%` }} />
          </div>
        ))}
        {entity.rows.length === 0 && entity.empty && (
          <div className="flex items-center px-3 text-[11.5px] text-ink-muted border-t border-black/[0.045] dark:border-white/[0.05]" style={{ height: t.rowH }}>
            Nothing inside
          </div>
        )}
        {entity.rows.length === 0 && narrowed && !entity.loading && !entity.empty && (
          <div className="gx-no-match flex items-center px-3 text-[11.5px] text-ink-muted border-t border-black/[0.045] dark:border-white/[0.05]" style={{ height: t.rowH }}>
            {exact ? 'No columns match' : columnFilter?.found ? 'No loaded column matches' : 'Looking for matching columns…'}
          </div>
        )}
      </RowsList>
      {(entity.hiddenChildren == null || entity.hiddenChildren > 0 || entity.failed) && (
        <div className="gx-detail absolute inset-x-0 bottom-0 flex items-center px-3 rounded-b-[13px] border-t border-black/[0.05] dark:border-white/[0.06] bg-black/[0.015] dark:bg-white/[0.02]" style={{ height: t.rowsFooter }}>
          {entity.failed ? (
            <button type="button" tabIndex={tab} className="nodrag nopan inline-flex items-center gap-1 text-[11.5px] text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.retry(id) }}>
              <RotateCw className="w-3 h-3" /> Couldn’t load — retry
            </button>
          ) : narrowed ? (
            <span className="gx-match-count flex items-center gap-1 min-w-0 text-[11.5px] text-ink-muted whitespace-nowrap">
              <ListFilter className="w-3 h-3 flex-shrink-0" aria-hidden />
              <span className="tabular-nums">
                {matched.toLocaleString()}{exact ? '' : '+'}{entity.childCount != null ? ` of ${entity.childCount.toLocaleString()}` : ''} match
              </span>
              {matched > entity.rows.length && (
                <>
                  {' · '}
                  <button type="button" tabIndex={tab} className="nodrag nopan font-medium text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.showMore(id) }}>
                    Show more
                  </button>
                </>
              )}
            </span>
          ) : onlyLeft ? (
            <span className="inline-flex items-center gap-1 text-[11.5px] text-ink-muted">
              <EyeOff className="w-3 h-3" /> {left.toLocaleString()} {moreNoun} left out by the search
            </span>
          ) : (
            <button type="button" tabIndex={tab} className="nodrag nopan inline-flex items-center gap-1 text-[11.5px] font-medium text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.showMore(id) }}>
              <Plus className="w-3 h-3" />
              {beyond == null ? 'Show more' : `${beyond.toLocaleString()} more ${moreNoun} · Show more`}
            </button>
          )}
          {left > 0 && !onlyLeft && !entity.failed && !narrowed && (
            <span className="ml-auto pl-2 text-[11px] text-ink-muted whitespace-nowrap">{left.toLocaleString()} left out</span>
          )}
          <PortRails end={`${id}#more`} />
        </div>
      )}
    </div>
  )
}

/** One figure on a summary card: a glyph, a number, what it counts. */
function Figure({ icon: Icon, value, label, tone }: { icon: typeof Layers; value: string; label: string; tone?: 'in' | 'out' }) {
  return (
    <span className="gx-figure flex items-center gap-1 min-w-0 whitespace-nowrap text-[11.5px] text-ink-secondary" title={`${value} ${label}`}>
      <Icon
        className="w-3.5 h-3.5 flex-shrink-0"
        style={tone ? { color: `rgb(var(--nx-lineage-${tone}-rgb))` } : undefined}
        aria-hidden
      />
      <span className="font-semibold tabular-nums text-ink">{value}</span>
      <span className="truncate">{label}</span>
    </span>
  )
}

/** Tree: an open entity, what it holds hanging below it — the card the branches grow from. */
function SummaryView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useBoardEntity(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const pulsing = usePulsing(id)
  const light = useEntityLight(id)
  const where = usePathLight(id)
  const entity = data.entity
  const facts = useFacts(node, true)
  const total = entity.childCount ?? entity.loadedChildren
  const noun = useChildNoun(look.childNoun, total)
  // The flows crossing its edge: into what it holds, and out of it.
  const crossing = usePorts(`crossing:${id}`)
  const into = crossing?.in ?? 0
  const out = crossing?.out ?? 0
  const mark = useSearchMark(id)
  const change = useChangeMark(id, node?.data?.isPending)
  const rule = useRuleLook(id, change !== undefined)
  const painted = ruleAttributes(rule.look)
  return (
    <div
      className={cn(
        'gx-card gx-summary nx-row-card group/gx relative h-full w-full rounded-[16px] border flex flex-col',
        selected && 'gx-selected',
        pulsing && 'lineage-pulse',
        lightClass(light),
        pathClass(where),
        searchClass(mark),
      )}
      style={{ '--gx-type': look.color, ...painted.style } as CSSProperties}
      id={`layer-node-${id}`}
      data-entity-id={id}
      data-gx-change={change}
      {...painted.attrs}
    >
      {rule.look.frameKind && <span className="gx-rule-frame" aria-hidden />}
      <CardA11y id={id} name={look.name} {...a11yState(entity, look, noun)} selected={selected} match={mark.match} matchesInside={mark.below} change={change} />
      {mark.below > 0 && <MatchBadge id={id} count={mark.below} className="gx-match-corner" />}
      <div className="gx-summary__head relative flex items-center gap-3 px-3 rounded-t-[15px]" style={{ height: t.heroH - KPI_ROW_H }}>
        {look.showsIcon && <IconTile icon={look.icon} color={look.color} />}
        <CardText look={look} facts={null} lines={t.titleLines} />
        <ExpandPill id={id} name={look.name} entity={entity} noun={noun} />
      </div>
      <div className="gx-summary__figures flex items-center gap-3 px-3.5 min-w-0" style={{ height: KPI_ROW_H }}>
        {total > 0 && <Figure icon={Layers} value={formatCount(total)} label={noun} />}
        {into > 0 && <Figure icon={ArrowDownLeft} value={formatCount(into)} label="in" tone="in" />}
        {out > 0 && <Figure icon={ArrowUpRight} value={formatCount(out)} label="out" tone="out" />}
        <span className="flex-1" />
        {(facts || rule.tags.length > 0) && <FactsLine facts={facts} rules={rule.tags} />}
      </div>
      <HoverTools id={id} name={look.name} deep={entity.deep} holds={entity.isContainer} editable={!change?.startsWith('removed')} />
      <PortRails end={id} />
    </div>
  )
}

export const EntityNode = memo(function EntityNode({ id, data }: NodeProps<BoardNode>) {
  const selected = useSelected(id)
  if (data.kind !== 'entity') return null
  const view = data.entity.display === 'frame' && data.arrangement === 'nested'
    ? 'frame'
    : data.entity.display === 'rows' ? 'rows' : 'card'
  if (view === 'frame') {
    // A pass-through draws nothing: its island (the one container it holds) names it in its tab.
    if (data.entity.passThrough) return null
    return data.entity.level >= 3
      ? <SectionView id={id} data={data} selected={selected} />
      : <IslandView id={id} data={data} selected={selected} />
  }
  if (view === 'rows') return <RowsView id={id} data={data} selected={selected} />
  if (data.arrangement === 'tree' && data.entity.expanded && data.entity.display === 'frame') {
    return <SummaryView id={id} data={data} selected={selected} />
  }
  return <CardView id={id} data={data} selected={selected} />
}, sameBoardNode)
