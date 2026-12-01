/**
 * An entity on the board — one node type, so opening one never remounts it:
 *  - CARD: closed. Its type's icon tile, its name (business or technical), its identifier in the
 *    Technical view, its type and how many it holds, and a chevron that opens it in place.
 *  - FRAME: open, holding its children (drawn as nodes inside it). Its header is the card's.
 *  - ROWS: open, its children all leaves — listed as rows inside the card (a table's columns).
 *
 * Sizes come from the board's tokens, never from the content: text truncates, the card never
 * grows. Everything a card shows of the reader's state (selected, pulsing) is read per card from
 * the stores with a primitive selector, so a click re-renders the card it touched and no other.
 */
import { memo, useRef, type CSSProperties, type ReactNode } from 'react'
import { Handle, Position, type NodeProps } from '@xyflow/react'
import { ChevronRight, Focus, Info, Loader2, Plus, RotateCw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useCanvasIdentityProperty } from '@/components/dataSource/NodeIdentity'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { resolveEntityName, technicalIdentity } from '@/lib/entityDisplayName'
import { nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useBoardActions, useBoardTokens } from '../boardContext'
import { rowSlot } from '../model/lines'
import type { VisibleEntity } from '../model/types'
import { lightClass, useEntityLight, useIsPointedAt } from '../state/boardFocus'
import { sameBoardNode, type BoardNode, type EntityNodeData } from '../toFlow'
import { PortRails } from './PortRails'

/** The loaded entity behind an id — the same object until that entity changes. */
function useEntityNode(id: string): LineageNode | undefined {
  return useCanvasStore((s) => nodeIndexOf(s.nodes).get(id))
}

/** How an entity reads: its name for this persona, its identifier, its type's look. */
function useEntityLook(id: string, node: LineageNode | undefined) {
  const persona = usePersonaMode()
  const identityProperty = useCanvasIdentityProperty()
  const showIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const name = resolveEntityName(node?.data, persona, id)
  const technical = showIds ? technicalIdentity(node?.data, persona, { identityProperty, urn: id, name }) : undefined
  const holds = type?.hierarchy?.canContain ?? []
  return {
    name,
    technical,
    typeId,
    typeName: type?.name ?? typeId,
    color: type?.visual?.color ?? generateColorFromType(typeId),
    icon: type?.visual?.icon ?? generateIconFallback(typeId),
    /** What it holds, as a noun: one type's plural, or "items". */
    childNoun: holds.length === 1 ? holds[0] : undefined,
  }
}

function useChildNoun(childType: string | undefined, count: number): string {
  const type = useViewEntityType(childType ?? '')
  if (!childType) return count === 1 ? 'item' : 'items'
  const singular = (type?.name ?? childType).toLowerCase()
  const plural = (type?.pluralName ?? `${type?.name ?? childType}s`).toLowerCase()
  return count === 1 ? singular : plural
}

const useSelected = (id: string) => useCanvasStore((s) => s.selectedNodeIds.includes(id))
const usePulsing = (id: string) => useCanvasStore((s) => s.pulseNodeIds.has(id))

/** The open/close button. `nodrag`: React Flow would otherwise take a press that wanders a pixel
 *  for a node drag, and the click would never arrive. */
function Chevron({ id, name, entity }: { id: string; name: string; entity: VisibleEntity }) {
  const actions = useBoardActions()
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  if (!entity.isContainer) return <span className="w-6 flex-shrink-0" aria-hidden />
  // Loading what an OPEN card holds shows; a prefetch behind a closed one does not — and the icon
  // takes no pointer, so a swap mid-press can never steal the click from the button.
  const busy = entity.expanded && entity.loading && entity.loadedChildren === 0
  return (
    <button
      type="button"
      className="gx-chevron nodrag nopan flex-shrink-0 w-6 h-6 rounded-md flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/10 transition-colors"
      aria-label={entity.expanded ? `Close ${name}` : `Open ${name}`}
      aria-expanded={entity.expanded}
      onClick={(e) => { e.stopPropagation(); actions.toggle(id) }}
      onDoubleClick={(e) => e.stopPropagation()}
      onPointerEnter={() => {
        if (entity.expanded || entity.loadedChildren > 0) return
        timer.current = setTimeout(() => actions.prefetch(id), 200)
      }}
      onPointerLeave={() => { if (timer.current) clearTimeout(timer.current) }}
    >
      {busy
        ? <Loader2 className="w-3.5 h-3.5 animate-spin pointer-events-none" />
        : <ChevronRight className={cn('w-4 h-4 pointer-events-none transition-transform duration-200', entity.expanded && 'rotate-90')} />}
    </button>
  )
}

function IconTile({ icon, color, size = 'md' }: { icon: string; color: string; size?: 'sm' | 'md' }) {
  return (
    <span
      className={cn('gx-icon flex-shrink-0 rounded-lg flex items-center justify-center', size === 'md' ? 'w-8 h-8' : 'w-6 h-6')}
      style={{ background: `linear-gradient(135deg, ${color}2e 0%, ${color}12 100%)`, boxShadow: `0 1px 2px ${color}22` }}
    >
      <DynamicIcon name={icon} className={size === 'md' ? 'w-4 h-4' : 'w-3.5 h-3.5'} style={{ color }} />
    </span>
  )
}

/** "Table · 40 columns" — the type, and how many it holds when known. */
function Meta({ typeName, color, entity, noun }: { typeName: string; color: string; entity: VisibleEntity; noun: string }) {
  const count = entity.childCount ?? (entity.loadedChildren > 0 ? entity.loadedChildren : null)
  return (
    <span className="gx-meta flex items-center gap-1.5 min-w-0 text-[10.5px] leading-[14px] text-ink-muted">
      <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: color }} aria-hidden />
      <span className="truncate">
        {typeName}
        {entity.isContainer && count != null && count > 0 && <> · {count.toLocaleString()} {noun}</>}
      </span>
    </span>
  )
}

/** Where the tree arrangement's structure connectors plug in. Invisible. (Lineage lines are the
 *  board's own layer: they need no handles.) */
function Handles({ data }: { data: EntityNodeData }) {
  if (data.arrangement !== 'tree') return null
  const lr = data.direction === 'LR'
  return (
    <>
      <Handle type="target" id="struct-in" position={lr ? Position.Left : Position.Top} className="gx-handle" isConnectable={false} />
      <Handle type="source" id="struct-out" position={lr ? Position.Right : Position.Bottom} className="gx-handle" isConnectable={false} />
    </>
  )
}


/** The hover tools at a card's (or header's) right end: focus inside it, its details. Drawn while
 *  the pointer is on it (the board's focus store, which every move off a card clears). */
const TOOL = 'nodrag nopan w-6 h-6 rounded-md flex items-center justify-center bg-canvas-elevated/90 text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/10 shadow-sm'

function HoverTools({ id, name, deep }: { id: string; name: string; deep: boolean }) {
  const actions = useBoardActions()
  // Drawn for the card under the pointer only: a board of hundreds of cards carries none of them.
  const pointed = useIsPointedAt(id)
  if (!pointed) return null
  return (
    <span className="gx-actions absolute right-1.5 top-1/2 -translate-y-1/2 flex items-center gap-0.5 animate-in fade-in duration-150">
      {deep && (
        <button
          type="button"
          className={TOOL}
          aria-label={`Focus inside ${name}`}
          title="Focus inside"
          onClick={(e) => { e.stopPropagation(); actions.focusInside(id) }}
        >
          <Focus className="w-3.5 h-3.5" />
        </button>
      )}
      <button
        type="button"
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

function Header({ id, entity, look, compactTitle, children }: {
  id: string
  entity: VisibleEntity
  look: ReturnType<typeof useEntityLook>
  compactTitle?: boolean
  children?: ReactNode
}) {
  const noun = useChildNoun(look.childNoun, entity.childCount ?? entity.loadedChildren)
  return (
    <div className="flex items-center gap-2 min-w-0 w-full">
      <Chevron id={id} name={look.name} entity={entity} />
      <IconTile icon={look.icon} color={look.color} size={compactTitle ? 'sm' : 'md'} />
      <span className="flex flex-col justify-center min-w-0 flex-1 gap-0.5">
        <span
          className={cn('gx-name text-ink font-medium tracking-tight', compactTitle ? 'text-[13px] truncate' : 'text-[13px] leading-[16px] line-clamp-2 break-words')}
          title={look.name}
        >
          {look.name}
        </span>
        {look.technical && (
          <span
            className="gx-detail text-[10px] leading-[12px] font-mono text-ink-muted/75 truncate"
            style={{ direction: 'rtl', textAlign: 'left' }}
            title={`${look.technical.property}: ${look.technical.value}`}
          >
            {look.technical.value}
          </span>
        )}
        <Meta typeName={look.typeName} color={look.color} entity={entity} noun={noun} />
      </span>
      {children}
    </div>
  )
}

function CardView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useEntityNode(id)
  const look = useEntityLook(id, node)
  const pulsing = usePulsing(id)
  const light = useEntityLight(id)
  const entity = data.entity
  return (
    <div
      className={cn(
        'gx-card nx-row-card group/gx relative h-full w-full rounded-xl border pl-1.5 pr-2 flex items-center',
        'border-black/[0.08] dark:border-white/[0.09] shadow-[0_1px_2px_rgb(0_0_0/0.06)]',
        'transition-[box-shadow,border-color] duration-150 hover:shadow-[0_4px_14px_-4px_rgb(0_0_0/0.18)] hover:border-black/[0.14] dark:hover:border-white/[0.16]',
        entity.expanded && 'gx-open',
        selected && 'gx-selected',
        pulsing && 'lineage-pulse',
        lightClass(light),
      )}
      style={{ '--gx-type': look.color } as CSSProperties}
      data-entity-id={id}
    >
      <span className="gx-accent absolute left-0 top-2 bottom-2 w-[3px] rounded-r-full" style={{ backgroundColor: look.color }} aria-hidden />
      <Header id={id} entity={entity} look={look} />
      <HoverTools id={id} name={look.name} deep={entity.deep} />
      <PortRails end={id} />
      <Handles data={data} />
    </div>
  )
}

function FrameView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useEntityNode(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const actions = useBoardActions()
  const pulsing = usePulsing(id)
  const entity = data.entity
  const total = entity.childCount ?? entity.loadedChildren
  const shown = entity.hiddenChildren != null ? total - entity.hiddenChildren : entity.loadedChildren
  const odd = entity.depth % 2 === 1
  return (
    <div
      className={cn('gx-frame group/gx relative h-full w-full rounded-2xl border-[1.5px]', selected && 'gx-selected', pulsing && 'lineage-pulse')}
      style={{
        '--gx-type': look.color,
        background: `color-mix(in srgb, ${look.color} ${odd ? 9 : 5}%, var(--nx-bg-canvas))`,
        borderColor: `color-mix(in srgb, ${look.color} ${selected ? 70 : 32}%, transparent)`,
      } as CSSProperties}
      data-entity-id={id}
    >
      <div
        className="gx-frame__header relative flex items-center pl-1.5 pr-2 rounded-t-[14px] border-b"
        style={{ height: t.frameHeader, borderColor: `color-mix(in srgb, ${look.color} 22%, transparent)` }}
      >
        <Header id={id} entity={entity} look={look} compactTitle>
          {entity.childCount != null && entity.childCount > 0 && shown < total && (
            <span className="gx-detail flex-shrink-0 text-[10.5px] tabular-nums text-ink-muted px-1.5 py-0.5 rounded-md bg-black/[0.04] dark:bg-white/[0.06]">
              {Math.max(0, Math.min(shown, total)).toLocaleString()} of {total.toLocaleString()}
            </span>
          )}
        </Header>
        <HoverTools id={id} name={look.name} deep={entity.deep} />
        <PortRails end={id} />
      </div>
      <span className="gx-far-title" aria-hidden>{look.name}</span>
      {entity.empty && (
        <div className="absolute inset-x-0 bottom-0 flex items-center justify-center text-[12px] text-ink-muted" style={{ top: t.frameHeader }}>
          Nothing inside
        </div>
      )}
      {entity.failed && entity.loadedChildren === 0 && (
        <div className="absolute inset-x-0 bottom-0 flex items-center justify-center gap-2 text-[12px] text-ink-muted" style={{ top: t.frameHeader }}>
          Couldn’t load what’s inside.
          <button type="button" className="nodrag nopan inline-flex items-center gap-1 text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.retry(id) }}>
            <RotateCw className="w-3 h-3" /> Retry
          </button>
        </div>
      )}
      <Handles data={data} />
    </div>
  )
}

function Row({ id, index, color, card }: { id: string; index: number; color: string; card: string }) {
  const node = useEntityNode(id)
  const persona = usePersonaMode()
  const name = resolveEntityName(node?.data, persona, id)
  const selected = useSelected(id)
  const light = useEntityLight(id)
  const typeId = String(node?.data?.type ?? '')
  const type = useViewEntityType(typeId)
  const t = useBoardTokens()
  return (
    <div
      className={cn(
        'gx-row relative flex items-center gap-2 px-3 text-[12px] text-ink/90 border-t border-black/[0.04] dark:border-white/[0.05]',
        selected && 'bg-accent-lineage/10 text-ink',
        lightClass(light),
      )}
      style={{ height: t.rowH }}
      data-row-id={id}
      data-row-index={index}
    >
      <DynamicIcon name={type?.visual?.icon ?? generateIconFallback(typeId)} className="w-3 h-3 flex-shrink-0 opacity-70" style={{ color: type?.visual?.color ?? color }} />
      <span className="truncate" title={name}>{name}</span>
      <PortRails end={`${card}#${rowSlot(id)}`} />
    </div>
  )
}

function RowsView({ id, data, selected }: { id: string; data: EntityNodeData; selected: boolean }) {
  const node = useEntityNode(id)
  const look = useEntityLook(id, node)
  const t = useBoardTokens()
  const actions = useBoardActions()
  const pulsing = usePulsing(id)
  const light = useEntityLight(id)
  const entity = data.entity
  const noun = useChildNoun(look.childNoun, entity.hiddenChildren ?? 2)
  return (
    <div
      className={cn(
        'gx-card gx-rows nx-row-card group/gx relative h-full w-full rounded-xl border overflow-hidden',
        'border-black/[0.08] dark:border-white/[0.09] shadow-[0_1px_2px_rgb(0_0_0/0.06)]',
        selected && 'gx-selected',
        pulsing && 'lineage-pulse',
        lightClass(light),
      )}
      style={{ '--gx-type': look.color } as CSSProperties}
      data-entity-id={id}
    >
      <span className="gx-accent absolute left-0 top-2 w-[3px] rounded-r-full" style={{ backgroundColor: look.color, height: t.cardH - 16 }} aria-hidden />
      <div className="relative flex items-center pl-1.5 pr-2" style={{ height: t.cardH }}>
        <Header id={id} entity={entity} look={look} />
        <HoverTools id={id} name={look.name} deep={entity.deep} />
        <PortRails end={id} />
      </div>
      <div className="gx-rows-list">
        {entity.rows.map((rowId, i) => <Row key={rowId} id={rowId} index={i} color={look.color} card={id} />)}
        {entity.rows.length === 0 && entity.loading && [0, 1, 2].map((i) => (
          <div key={i} className="flex items-center gap-2 px-3 border-t border-black/[0.04] dark:border-white/[0.05]" style={{ height: t.rowH }}>
            <span className="h-2 rounded-full bg-black/[0.07] dark:bg-white/[0.08] animate-pulse" style={{ width: `${55 - i * 12}%` }} />
          </div>
        ))}
        {entity.rows.length === 0 && entity.empty && (
          <div className="flex items-center px-3 text-[11.5px] text-ink-muted border-t border-black/[0.04] dark:border-white/[0.05]" style={{ height: t.rowH }}>
            Nothing inside
          </div>
        )}
      </div>
      {(entity.hiddenChildren == null || entity.hiddenChildren > 0 || entity.failed) && (
        <div className="gx-detail absolute inset-x-0 bottom-0 flex items-center px-3 border-t border-black/[0.05] dark:border-white/[0.06]" style={{ height: t.rowsFooter }}>
          {entity.failed ? (
            <button type="button" className="nodrag nopan inline-flex items-center gap-1 text-[11.5px] text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.retry(id) }}>
              <RotateCw className="w-3 h-3" /> Couldn’t load — retry
            </button>
          ) : (
            <button type="button" className="nodrag nopan inline-flex items-center gap-1 text-[11.5px] font-medium text-accent-lineage hover:underline" onClick={(e) => { e.stopPropagation(); actions.showMore(id) }}>
              <Plus className="w-3 h-3" />
              {entity.hiddenChildren == null ? 'Show more' : `${entity.hiddenChildren.toLocaleString()} more ${noun} · Show more`}
            </button>
          )}
          <PortRails end={`${id}#more`} />
        </div>
      )}
      <Handles data={data} />
    </div>
  )
}

export const EntityNode = memo(function EntityNode({ id, data }: NodeProps<BoardNode>) {
  const selected = useSelected(id)
  if (data.kind !== 'entity') return null
  const view = data.entity.display === 'frame' && data.arrangement === 'nested'
    ? 'frame'
    : data.entity.display === 'rows' ? 'rows' : 'card'
  if (view === 'frame') return <FrameView id={id} data={data} selected={selected} />
  if (view === 'rows') return <RowsView id={id} data={data} selected={selected} />
  return <CardView id={id} data={data} selected={selected} />
}, sameBoardNode)
