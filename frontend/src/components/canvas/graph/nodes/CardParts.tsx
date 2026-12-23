/**
 * The parts of a card that say more than its name: the pill that opens it (how many it holds),
 * its facts line (tags, owner), "changed inside", and — in a table's card — a column's row with its
 * data type.
 */
import { useMemo, useRef, type CSSProperties } from 'react'
import { Binary, Braces, CalendarClock, ChevronRight, CircleDot, Focus, Hash, Loader2, ShieldAlert, ToggleLeft, Type, type LucideIcon } from 'lucide-react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { PersonChip } from '@/components/ui/PersonChip'
import { UserAvatar } from '@/components/ui/UserAvatar'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName, technicalIdentity, type TechnicalIdentity } from '@/lib/entityDisplayName'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { cn } from '@/lib/utils'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { useIsMatch } from '@/store/searchStore'
import { NodeConnectionHandle } from '../../context-view/NodeConnectionHandle'
import { ChangesInsideBadge } from '../../context-view/ChangesInsideBadge'
import { useChangesInsideStore, type InsideCounts } from '@/features/versioning/hooks/useChangesInside'
import { useBoardActions, useBoardTokens, useBoardWritable } from '../boardContext'
import { formatCount } from '../lines/geometry'
import { rowSlot } from '../model/lines'
import type { VisibleEntity } from '../model/types'
import { lightClass, useEntityLight, useIsPointedAt } from '../state/boardFocus'
import { useBoardEntity, useTraceMark } from '../state/boardTrace'
import { columnType, dataTypeFamily, isPersonalData, type CardFacts, type DataTypeFamily } from './cardFacts'
import { PortRails } from './PortRails'
import { useChangeMark } from './useChangeMark'
import { describeRow } from './describeCard'
import { rowElementId } from '../a11y/ids'
import { ruleAttributes, type RuleLook } from './useRuleLook'
import { RuleChipRow } from '../../property-manager/DisplayRuleTagChips'
import type { DisplayRuleTag } from '@/store/displayRuleMatchStore'
import { useCardKeyed, useCardTab } from '../state/boardCursor'

/** The open/close pill: how many it holds, and a chevron. `nodrag`: React Flow would otherwise
 *  take a press that wanders a pixel for a node drag, and the click would never arrive. */
export function ExpandPill({ id, name, entity, noun }: { id: string; name: string; entity: VisibleEntity; noun: string }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  if (!entity.isContainer) return null
  const count = entity.childCount ?? (entity.loadedChildren > 0 ? entity.loadedChildren : null)
  // Loading what an OPEN card holds shows; a prefetch behind a closed one does not — and the icon
  // takes no pointer, so a swap mid-press can never steal the click from the button.
  const busy = entity.expanded && entity.loading && entity.loadedChildren === 0
  // Its name holds the count it shows, as shown ("1.2k"), so saying what it shows reaches it.
  const shown = count != null && count > 0 ? formatCount(count) : null
  const does = entity.tooDeep ? `Focus inside ${name} to open it` : entity.expanded ? `Close ${name}` : `Open ${name}`
  return (
    <button
      type="button" tabIndex={tab}
      className={cn(
        'gx-chevron nodrag nopan flex-shrink-0 h-6 rounded-full inline-flex items-center justify-center gap-0.5 text-[11px] font-semibold tabular-nums ring-1 ring-inset transition-colors',
        count != null && count > 0 ? 'pl-2 pr-1 min-w-[38px]' : 'w-6',
        entity.expanded
          ? 'bg-accent-lineage/12 text-accent-lineage ring-accent-lineage/25'
          : 'bg-black/[0.035] dark:bg-white/[0.06] text-ink-secondary ring-black/[0.06] dark:ring-white/[0.08] hover:bg-accent-lineage/10 hover:text-accent-lineage hover:ring-accent-lineage/25',
      )}
      // Too deep to open here: it opens where the board is focused inside it.
      aria-label={shown ? `${does}, ${shown} ${noun}` : does}
      aria-expanded={entity.expanded}
      // The same part wherever the card draws it: a card that becomes a frame (or a frame a card)
      // gives the focus its old pill had to its new one (BoardTabStop).
      data-gx-part="pill"
      title={entity.tooDeep
        ? `${count != null && count > 0 ? `${count.toLocaleString()} ${noun} · ` : ''}Focus inside to open`
        : count != null && count > 0 ? `${count.toLocaleString()} ${noun}` : undefined}
      onClick={(e) => { e.stopPropagation(); actions.toggle(id) }}
      onDoubleClick={(e) => e.stopPropagation()}
      onPointerEnter={() => {
        if (entity.expanded || entity.loadedChildren > 0) return
        timer.current = setTimeout(() => actions.prefetch(id), 200)
      }}
      onPointerLeave={() => { if (timer.current) clearTimeout(timer.current) }}
    >
      {shown && <span className="gx-pill-count pointer-events-none">{shown}</span>}
      {busy
        ? <Loader2 className="w-3.5 h-3.5 animate-spin pointer-events-none" />
        : entity.tooDeep ? <Focus className="w-3.5 h-3.5 pointer-events-none" />
        : <ChevronRight className={cn('w-3.5 h-3.5 pointer-events-none transition-transform duration-200', entity.expanded && 'rotate-90')} />}
    </button>
  )
}

function TagChip({ tag }: { tag: string }) {
  return (
    <span className="inline-flex items-center gap-1 min-w-0 max-w-[96px] h-[18px] px-1.5 rounded-md bg-black/[0.035] dark:bg-white/[0.06] text-[10.5px] font-medium text-ink-secondary" title={tag}>
      <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: generateColorFromType(tag) }} aria-hidden />
      <span className="truncate">{tag}</span>
    </span>
  )
}

function OwnerChip({ owner }: { owner: NonNullable<CardFacts['owner']> }) {
  if (owner.person) return <PersonChip id={owner.id} size="xs" link={false} className="max-w-[112px]" />
  return (
    <span className="inline-flex items-center gap-1 min-w-0 max-w-[112px]" title={`Owner: ${owner.id}`}>
      <UserAvatar name={owner.id} className="w-4 h-4 text-[7px] flex-shrink-0" />
      <span className="truncate text-[11px] text-ink-secondary">{owner.id}</span>
    </span>
  )
}

/** The display rules that tag it, then who owns it and its tags — only what the entity carries. */
export function FactsLine({ facts, rules }: { facts: CardFacts | null; rules?: ReadonlyArray<DisplayRuleTag> }) {
  return (
    <span className="gx-facts flex items-center gap-1.5 min-w-0 h-[18px] overflow-hidden">
      {rules && rules.length > 0 && <RuleChipRow tags={rules} size="xs" max={2} className="flex-nowrap flex-shrink-0" />}
      {facts?.owner && <span className="min-w-0 flex flex-shrink"><OwnerChip owner={facts.owner} /></span>}
      {facts?.tags.map((tag) => <TagChip key={tag} tag={tag} />)}
      {facts && facts.more > 0 && <span className="flex-shrink-0 text-[10.5px] font-medium text-ink-muted tabular-nums">+{facts.more}</span>}
    </span>
  )
}

/** An identifier truncates from its head, as on a card: identifiers from one source share a long
 *  prefix, and the end is what tells two apart. */
const ID_STYLE: CSSProperties = { direction: 'rtl', textAlign: 'left' }

const FAMILY: Record<DataTypeFamily, { icon: LucideIcon; tone: string; says: string }> = {
  text: { icon: Type, tone: 'text-sky-500', says: 'Text' },
  number: { icon: Hash, tone: 'text-emerald-500', says: 'Number' },
  boolean: { icon: ToggleLeft, tone: 'text-amber-500', says: 'True or false' },
  datetime: { icon: CalendarClock, tone: 'text-violet-500', says: 'Date or time' },
  binary: { icon: Binary, tone: 'text-slate-500', says: 'Binary' },
  nested: { icon: Braces, tone: 'text-fuchsia-500', says: 'Nested' },
  other: { icon: CircleDot, tone: 'text-ink-muted', says: 'Other' },
}

/** One of a rows card's rows — a table's column: what kind of value it holds, its name (and in the
 *  Technical view, its identifier: `RowName`), the display rules that tag it (dots), its type as
 *  its source names it, and whether it holds personal data. A row that is not a column (no data
 *  type) shows its entity type's icon instead; neither glyph while the reader hides entity icons
 *  (`icon`, its card's to read). The rules' look is its card's to read (`useRowRuleLooks`: one
 *  selector for all its rows); a change mark outranks it. Its card passes the data source's
 *  identifier property (`identity`), which a row would otherwise read from three stores. */
/** One of a table's columns: an option of its card's list (RowsList), selected as the board selects
 *  it, named by `describeRow`; `active`, the one the list stands on. */
export function ColumnRow({ id, index, color, card, rule, icon = true, identity, active = false }: { id: string; index: number; color: string; card: string; rule?: RuleLook; icon?: boolean; identity?: string; active?: boolean }) {
  const node = useBoardEntity(id)
  const selected = useCanvasStore((s) => s.selectedNodeIds.includes(id))
  const match = useIsMatch(id)
  const persona = usePersonaMode()
  const light = useEntityLight(id)
  const t = useBoardTokens()
  const traced = useTraceMark(id)
  const change = useChangeMark(id, node?.data?.isPending)
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const name = resolveEntityName(node?.data, persona, id)
  // Only where the tokens make room for it (the row's height is theirs).
  const technical = t.rowId ? technicalIdentity(node?.data, persona, { identityProperty: identity, urn: id, name }) : undefined
  const data = node?.data as Record<string, unknown> | undefined
  const { raw, pii } = useMemo(() => ({ raw: columnType(data), pii: isPersonalData(data) }), [data])
  const family = FAMILY[dataTypeFamily(raw)]
  const Icon = family.icon
  const painted = ruleAttributes(change ? undefined : rule?.look)
  return (
    <div
      role="option"
      aria-selected={selected}
      aria-label={describeRow({ name, id: technical?.value, dataType: raw, personal: pii, match, trace: traced?.role, change })}
      className={cn(
        'gx-row relative flex items-center gap-2 pl-3 pr-2.5 text-[12px] text-ink/90 border-t border-black/[0.045] dark:border-white/[0.05]',
        selected && 'bg-accent-lineage/10 text-ink',
        lightClass(light),
        match && 'gx-match',
      )}
      style={{ height: t.rowH, ...painted.style }}
      id={rowElementId(id)}
      data-row-id={id}
      data-gx-active={active || undefined}
      data-row-index={index}
      data-trace-role={traced?.role}
      data-gx-change={change}
      {...painted.attrs}
    >
      {icon && (raw
        ? <Icon className={cn('gx-row-glyph w-3.5 h-3.5 flex-shrink-0 opacity-85', family.tone)} aria-label={family.says} />
        : <DynamicIcon name={type?.visual?.icon ?? generateIconFallback(typeId)} className="gx-row-glyph w-3 h-3 flex-shrink-0 opacity-70" style={{ color: type?.visual?.color ?? color }} />)}
      <RowName name={name} technical={technical} at={t.rowId} />
      {rule && rule.tags.length > 0 && <RuleChipRow tags={rule.tags} size="dot" max={3} className="gx-row-detail flex-shrink-0" />}
      {pii && <ShieldAlert className="gx-row-detail w-3 h-3 flex-shrink-0 text-rose-500" aria-label="Personal data" />}
      {raw && ' '}
      {raw && (
        <span className="gx-row-detail flex-shrink-0 max-w-[45%] truncate font-mono text-[10px] leading-[18px] h-[18px] px-1.5 rounded bg-black/[0.035] dark:bg-white/[0.06] text-ink-muted" title={raw}>
          {raw}
        </span>
      )}
      <PortRails end={`${card}#${rowSlot(id)}`} />
      {!change?.startsWith('removed') && <LinkHandle id={id} />}
    </div>
  )
}

/** A row's name — and while the Technical view shows IDs (`at`), its column's identifier: on a line
 *  below the name, or beside it at minimal density, where a row is one line and the name takes its
 *  width first (the identifier's zero basis, as in the Context View). A row whose identifier is its
 *  name shows the name alone. */
function RowName({ name, technical, at }: { name: string; technical?: TechnicalIdentity; at?: 'below' | 'beside' }) {
  if (!at) return <span className="gx-row-name truncate min-w-0 flex-1" title={name}>{name}</span>
  return (
    <span className={cn('flex min-w-0 flex-1', at === 'below' ? 'flex-col justify-center gap-0.5' : 'items-baseline gap-1.5')}>
      <span className="gx-row-name truncate min-w-0 leading-[16px]" title={name}>{name}</span>
      {/* Words apart where the row's text is read whole: a flex box draws no space of its own. */}
      {technical && ' '}
      {technical && (
        <span className={cn('gx-row-id gx-row-detail truncate min-w-0 font-mono text-[10px] leading-[12px] text-ink-muted/75', at === 'beside' && 'flex-1 max-w-max')} style={ID_STYLE} title={`${technical.property}: ${technical.value}`}>
          {technical.value}
        </span>
      )}
    </span>
  )
}

/** Draws a new link from an entity: drag from it onto another card or column — or click it, then
 *  click the target (edit/BoardConnect.tsx). On the right edge of what holds it; `nodrag nopan`, so
 *  React Flow neither drags the card nor pans the board by it. */
export function ConnectHandle({ id, pointerOnly = false }: { id: string; pointerOnly?: boolean }) {
  const actions = useBoardActions()
  return (
    <span className="nodrag nopan">
      <NodeConnectionHandle
        visible pointerOnly={pointerOnly}
        onBeginConnect={(at) => actions.connect(id, at)}
        onActivate={actions.linkTo && ((at) => actions.linkTo?.(id, at))}
      />
    </span>
  )
}

/** The link handle where nothing else asks whether the pointer is on it: an open container's
 *  header, a column row. Offered while the board takes edits — and only then does each one listen
 *  for the pointer (a read-only board may hold thousands of rows). `keyboard`: also while what it
 *  is drawn in holds keyboard focus — an open container's header (a row takes none of its own). */
export function LinkHandle({ id, keyboard = false }: { id: string; keyboard?: boolean }) {
  if (!useBoardWritable()) return null
  return keyboard ? <KeyedLinkHandle id={id} /> : <PointedLinkHandle id={id} />
}

function PointedLinkHandle({ id }: { id: string }) {
  // A column's: inside its option, which may hold no control — C, or its menu's Link to…, link
  // from the keyboard.
  return useIsPointedAt(id) ? <ConnectHandle id={id} pointerOnly /> : null
}

function KeyedLinkHandle({ id }: { id: string }) {
  const pointed = useIsPointedAt(id)
  const keyed = useCardKeyed()
  return pointed || keyed ? <ConnectHandle id={id} /> : null
}

/** The server's count of the saved changes a closed card holds: the Context View's badge, beside the
 *  card's pill. Its click steps through them on the board (the change navigator, under this card),
 *  or opens the card where they can't be listed. One tab stop with the card's other controls;
 *  `nodrag`, so a press that wanders a pixel never drags the card. */
export function SavedInside({ id, urn, name, counts }: { id: string; urn: string; name: string; counts: InsideCounts }) {
  const tab = useCardTab()
  const actions = useBoardActions()
  const steppable = useChangesInsideStore((s) => s.steppable)
  return (
    <ChangesInsideBadge name={urn} label={name} counts={counts} steppable={steppable}
      onOpen={() => actions.toggle(id)} tabIndex={tab} className="nodrag nopan gx-saved-inside" />
  )
}

/** A container holding a change of the draft that it doesn't show — closed, or past its window: on
 *  its bottom edge, clear of the match badge and the tools on its top one. */
export function ChangedInside({ className }: { className?: string }) {
  return (
    <span className={cn('gx-changed-inside', className)} title="Holds changes made in this draft — open it to see them">
      <span className="gx-changed-inside__dot" aria-hidden />
      Changed inside
    </span>
  )
}
