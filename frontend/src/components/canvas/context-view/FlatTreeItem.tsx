import React, { useState, useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { motion, AnimatePresence } from 'framer-motion'
import * as LucideIcons from 'lucide-react'
import type { PlacedOut, PlacementInfo } from './placement'
import { PlacedTag } from '@/components/ui/PlacedTag'
import { cn } from '@/lib/utils'
import { isApplePlatform } from '@/lib/platform'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import type { HierarchyNode } from './types'
import type { ViewLayerConfig } from '@/types/schema'
import { useSchemaStore } from '@/store/schema'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { useCanvasStore } from '@/store/canvas'
import { generateIconFallback } from '@/lib/type-visuals'
import { useStagedChangesStore, type StagedChange } from '@/store/stagedChangesStore'
import { lastStagedFor, stagedIndexOf } from '@/store/stagedIndex'
import { useEntityDecoration } from '@/features/versioning/canvas/useDiffDecoration'
import { ChangePeek } from '../ChangePeek'
import { useBranchStore } from '@/store/branchStore'
import type { ChangeSet } from '@/features/versioning/model/changeModel'
import { useChangesInsideStore } from '@/features/versioning/hooks/useChangesInside'
import { ChangesInsideBadge } from './ChangesInsideBadge'
import { usePreferencesStore } from '@/store/preferences'
import { usePersonaMode } from '@/store/persona'
import { resolveEntityName, technicalIdentity } from '@/lib/entityDisplayName'
import { useCanvasIdentityProperty } from '@/components/dataSource/NodeIdentity'
import { densityRowTokens } from './density'
import { formatUnitCount, unitMeaning } from './connections/connectionUnits'
import { portView, type NodePorts } from './lineagePorts'
import { LineagePortGlyph } from './LineagePortGlyph'
import { SearchMatchBadge } from '../search/SearchMatchBadge'
import { NarrowRowMark } from '@/features/narrow/NarrowRowMark'
import { QuestionRowMark } from '@/features/discussions/QuestionRowMark'
import { useSearchHighlight } from '../search/useSearchHighlight'
import { DisplayRuleTagChips } from '../property-manager/DisplayRuleTagChips'
import { useDisplayRuleLook } from '@/store/displayRuleMatchStore'
import { NodeConnectionHandle } from './NodeConnectionHandle'
import { useReparentNode } from './useReparentNode'
import { setDraggedEntity, draggedEntity } from './entityDrag'
import { ChangeKindTag, DropHint } from './DropHint'
import { dropSurfaceClass, moveHint, sameHint, type DropHintSpec } from './dropKind'
import { LineEndTag } from './LineEndTag'
import type { LineEnd } from './lineEnd'

/** Why a row is placed apart from its parent (One Placement Contract, flag-on): by hand (an
 *  explicit entry or a drag), by a stamp (the entity's own layerAssignment), by a layer rule
 *  matching it, inherited from another parent, or caught by the view's fallback layer. */
export type PlacedReason = 'hand' | 'rule' | 'stamp' | 'inherited' | 'fallback'

/** Where a drop hint's label sits on screen: a row's top edge, at its right end. */
interface ChipAt { top: number; left: number; width: number }

/** Which modifier keys were held when a row was clicked. */
export interface RowSelectModifiers {
  /** Cmd/Ctrl — add or remove this row without disturbing the rest. */
  multi: boolean
  /** Shift — select every row from the last-clicked one to this one. */
  range: boolean
}

interface FlatTreeItemProps {
  /** Set when this row is PLACED in this column apart from its parent: its path in the data, and
   *  (flag-on) why. */
  placement?: PlacementInfo & { reason?: PlacedReason }
  /** Set on a parent whose children are placed in other columns (the other end of a placement). */
  placedOut?: PlacedOut
  onRevealPlacement?: (placement: PlacementInfo) => void
  /** Undo this row's view placement: show it under its parent again. */
  onReturnPlacement?: (entityId: string, parentName?: string) => void
  /** Group rows (view-only containers): manage the group, and place what is dropped on it. */
  groupActions?: GroupActions
  node: HierarchyNode
  depth: number
  isLast: boolean
  parentIsLast: boolean[]
  layer: ViewLayerConfig
  schema: ReturnType<typeof useSchemaStore.getState>['schema']
  isSelected: boolean
  /** This row is one of SEVERAL selected. A single selection is already
   *  obvious (the drawer opens on it); a bulk one has to be countable at a
   *  glance, so these rows carry an explicit mark rather than a tint. */
  isBulkSelected?: boolean
  isExpanded: boolean
  isLoading?: boolean
  isSearchResult: boolean
  isHighlighted: boolean
  isFocusNode: boolean
  isClickHighlighted?: boolean
  isDimmedByHighlight?: boolean
  /** A multi-selection is active and this row is not in it. Dimmed more
   *  gently than the search spotlight: the reader is still PICKING, so the
   *  rows they have not chosen yet have to stay comfortably readable. */
  isDimmedBySelection?: boolean
  isFocused?: boolean
  /** An end of the line the relationship drawer is open on: marked as the
   *  drawer names it, and lit like a selection's neighbour. */
  lineEnd?: LineEnd
  isTracing?: boolean
  /** A row click, with the modifiers that were held. `multi` toggles the
   *  row in the selection; `range` selects from the last-clicked row to
   *  this one. The column resolves `range` — it owns the visible order. */
  onSelect: (id: string, modifiers: RowSelectModifiers) => void
  onToggle: (id: string) => void
  onContextMenu: (e: React.MouseEvent, id: string) => void
  onDoubleClick: (id: string, event?: React.MouseEvent) => void
  onAddChild?: (parentId: string) => void
  onFocus: (node: HierarchyNode) => void
  onToggleSearch?: (id: string) => void
  isSearchVisible?: boolean
  /** When set (draft/authoring mode), show the hover connection handle. */
  onBeginConnect?: (sourceId: string, start: { x: number; y: number }) => void
  /** Custom-order mode (draft + layer.nodeSortMode === 'custom'): root rows expose
   *  before/after drop bands (top/bottom 30%) with an indicator line; the middle
   *  band keeps the existing reparent drop. */
  reorderEnabled?: boolean
  onReorderDrop?: (draggedId: string, targetId: string, position: 'before' | 'after') => void
  /** Whether a dragged entity is one of this row's siblings — the set custom order arranges. A row
   *  from another set gets no before/after band: there is nothing to arrange it among. */
  reorderAccepts?: (draggedId: string, targetId: string) => boolean
  /** The entity this row's column is mapped to: a drop this row can't hold goes inside it. */
  forwardTo?: { id: string; name: string }
  /** The canvas takes moves (a draft open and writable, editing on): every row can be picked up
   *  and dropped inside another — a data change. */
  moveEnabled?: boolean
  /** Where this card's lines on the canvas plug in, by side and direction —
   *  its lineage PORTS (lineagePorts.ts). Rendered as children of the row
   *  box, so they track the card's width and position and unmount with it. */
  ports?: NodePorts
  /** Relative volume (0..1) per side vs the column's busiest card — a port's
   *  glow, so hubs stand out; every port is the same height. */
  portStrengthLeft?: number
  portStrengthRight?: number
  /** Lineage in/out over the WHOLE graph (`/nodes/degree`); undefined = not
   *  known. Shows a solid port for lineage no line on this canvas shows. */
  lineageTotals?: { in: number; out: number }
  /** Counting `lineageTotals` failed and is being retried: with nothing
   *  else to say it has lineage, the card's ports say it is unknown. */
  lineageUnknown?: boolean
  /** Flows the canvas placed OUTSIDE this view, by direction: a hollow port
   *  while none of that direction is in it. */
  lineageOutside?: { in: number; out: number }
  /** Out-of-view lineage cue (curated views) — dashed marks in the
   *  lineage direction colours. */
  externalIn?: number
  externalOut?: number
}

// Row tint by change state × type. STAGED keeps the loved saturated wash (green/orange/rose) and
// adds a dashed halo = "unsaved"; COMMITTED uses the same colours in a lighter, solid-ring form =
// "saved to the branch, not merged". Same colour language as the graph canvas.
/** Per change set, the entities that got a new child link saved on the draft — an import's new
 *  rows under a table not opened yet still say so on the table. Built once per change set. */
const NEW_CHILD_LINKS = new WeakMap<ChangeSet, Set<string>>()
function parentsWithNewLinks(cs: ChangeSet): Set<string> {
  let out = NEW_CHILD_LINKS.get(cs)
  if (!out) {
    out = new Set()
    const containment = new Set((useSchemaStore.getState().schema?.containmentEdgeTypes ?? []).map(t => t.toUpperCase()))
    for (const c of cs.changes) {
      if (c.kind !== 'edge' || c.status !== 'added' || !c.sourceUrn) continue
      const type = String(c.after?.edgeType ?? c.after?.type ?? '').toUpperCase()
      if (containment.has(type)) out.add(c.sourceUrn)
    }
    NEW_CHILD_LINKS.set(cs, out)
  }
  return out
}

const FLAT_ROW_STYLE: Record<string, string> = {
  'staged-added': 'bg-gradient-to-r from-green-500/25 via-green-500/15 to-green-500/5 ring-2 ring-green-400/70 shadow-lg shadow-green-500/20 outline-dashed outline-1 -outline-offset-[3px] outline-green-300/70',
  'staged-modified': 'bg-gradient-to-r from-orange-500/25 via-orange-500/15 to-orange-500/5 ring-2 ring-orange-400/70 shadow-lg shadow-orange-500/20 outline-dashed outline-1 -outline-offset-[3px] outline-orange-300/70',
  'staged-removed': 'bg-gradient-to-r from-rose-500/30 via-rose-500/20 to-rose-500/8 ring-2 ring-rose-400/80 shadow-lg shadow-rose-500/25 opacity-90 outline-dashed outline-1 -outline-offset-[3px] outline-rose-300/70',
  'committed-added': 'bg-green-500/[0.10] ring-1 ring-inset ring-green-500/60',
  'committed-modified': 'bg-orange-500/[0.10] ring-1 ring-inset ring-orange-500/60',
  'committed-removed': 'bg-rose-500/[0.12] ring-1 ring-inset ring-rose-500/60 opacity-90',
}

/** Whether anything under `node` is staged — walked once per version of the staged list (and
 *  never when nothing is staged), however often the row asks. */
const descendantAnswers = new WeakMap<HierarchyNode, { changes: readonly StagedChange[]; has: boolean }>()
function hasStagedDescendant(node: HierarchyNode, changes: readonly StagedChange[]): boolean {
  if (changes.length === 0 || !node.children || node.children.length === 0) return false
  const was = descendantAnswers.get(node)
  if (was && was.changes === changes) return was.has
  const { last } = stagedIndexOf(changes)
  let has = false
  const stack = [...node.children]
  while (stack.length && !has) {
    const n = stack.pop()!
    has = last.has(n.id) || (!!n.urn && last.has(n.urn))
    if (n.children) stack.push(...n.children)
  }
  descendantAnswers.set(node, { changes, has })
  return has
}

export const FlatTreeItem = React.memo(function FlatTreeItem({
  node,
  placement,
  placedOut,
  onRevealPlacement,
  onReturnPlacement,
  groupActions,
  depth,
  isLast,
  parentIsLast,
  layer,
  schema,
  isSelected,
  isBulkSelected = false,
  isExpanded,
  isLoading = false,
  isSearchResult,
  isHighlighted,
  isFocusNode,
  isClickHighlighted = false,
  isDimmedByHighlight = false,
  isDimmedBySelection = false,
  isFocused = false,
  lineEnd,
  isTracing = false,
  onSelect,
  onToggle,
  onContextMenu,
  onDoubleClick,
  onAddChild,
  onFocus,
  onToggleSearch,
  isSearchVisible = false,
  onBeginConnect,
  reorderEnabled = false,
  onReorderDrop,
  reorderAccepts,
  forwardTo,
  moveEnabled = false,
  ports,
  portStrengthLeft = 0,
  portStrengthRight = 0,
  lineageTotals,
  lineageUnknown = false,
  lineageOutside,
  externalIn = 0,
  externalOut = 0,
}: FlatTreeItemProps) {
  const itemRef = useRef<HTMLDivElement>(null)
  const [isHovered, setIsHovered] = useState(false)
  const isLogical = node.isLogical === true
  // A subset view's container, drawn for where its matches sit: never loaded, so a
  // `logical:` row, quiet, holding `context.matches` of them.
  const contextOf = node.data.context as { matches?: number } | undefined
  const isContext = !!contextOf

  // Staged-change indicator: a *direct* match wins, but if any descendant is
  // staged the row also tints (lighter) so the user can spot pending work
  // anywhere in the tree without expanding every container.
  // Both read the shared staged index (map lookups, not a scan of every change), and give the
  // same answer until this row's changes — so an edit re-renders the rows it touches.
  const directChange = useStagedChangesStore(s => lastStagedFor(s.changes, node.id, node.urn))
  // Cascade detection — check if any descendant URN is staged.
  const hasDescendantChange = useStagedChangesStore(s => !directChange && hasStagedDescendant(node, s.changes))
  // The same for changes SAVED on the draft (by hand, or by an import): a closed container says it
  // holds some — including children it gained that are not loaded yet.
  const hasDescendantCommitted = useBranchStore(s => {
    const cs = s.activeChangeSet
    if (directChange || hasDescendantChange || s.committedDiffHidden || !cs || cs.changes.length === 0) return false
    const urn = node.urn ?? node.id
    if (parentsWithNewLinks(cs).has(urn) && !cs.byEntityId.has(urn)) return true
    if (!node.children || node.children.length === 0) return false
    const stack = [...node.children]
    while (stack.length) {
      const n = stack.pop()!
      if (cs.byEntityId.has(n.urn ?? n.id) || parentsWithNewLinks(cs).has(n.urn ?? n.id)) return true
      if (n.children) stack.push(...n.children)
    }
    return false
  })

  // Saved changes the server counts beneath this row, at any depth — loaded or not, so a row the
  // reader has not opened says what it holds (useChangesInside; none while switched off or hidden).
  const inside = useChangesInsideStore(s => s.byName.get(node.urn ?? node.id))
  const insideSteppable = useChangesInsideStore(s => s.steppable)
  const holdsSaved = hasDescendantCommitted || !!inside

  // Pulse-on-arrival from a jump-to-node reveal. Backed by a Set so
  // multi-locate flows can pulse many nodes concurrently. Auto-clears
  // per-id via the store's setTimeout (~900ms).
  const isPulsing = useCanvasStore((s) => s.pulseNodeIds.has(node.id))

  // Direct change decoration — STAGED (your unsaved edit) takes precedence over COMMITTED (saved to
  // the branch, not merged). Dashed = staged, solid = committed; color = type — the SAME vocabulary
  // as the graph canvas, so "saved vs not" reads identically everywhere. Cascade (a descendant has a
  // staged change) keeps its muted left stripe.
  const directDeco = useEntityDecoration(node.urn ?? node.id)
  // How the view's display rules paint this card: a tint and a frame, each
  // from the first rule in the list that matches. A change decoration
  // (staged or committed) paints the same channels, and wins.
  const ruleLook = useDisplayRuleLook(directDeco ? undefined : (node.urn ?? node.id))
  const isPendingDelete = directDeco?.status === 'removed'
  const stagedSummary = directChange?.summary
    ?? (directDeco?.state === 'committed' ? `${directDeco.status} vs main` : undefined)
    ?? (directDeco?.state === 'staged' ? `${directDeco.status} · unsaved` : undefined)
    ?? (hasDescendantChange ? 'Contains staged changes' : undefined)
    ?? (holdsSaved ? 'Contains changes saved on this draft' : undefined)
  const stagedRowClass = directDeco
    ? FLAT_ROW_STYLE[`${directDeco.state}-${directDeco.status}`]
    : hasDescendantChange ? 'border-l-[3px] border-l-amber-400/50'
    : holdsSaved ? 'border-l-[3px] border-l-emerald-500/45' : ''
  const entityType = useViewEntityType(node.typeId)
  const visual = entityType?.visual
  const nodeColor = visual?.color ?? layer.color
  // Logical nodes use a folder/group icon instead of entity type icon
  const logicalIcon = isLogical
    ? (entityType?.visual?.icon ?? generateIconFallback(node.typeId))
    : undefined

  const childCount = (node.data.childCount as number) || (node.data._collapsedChildCount as number) || 0
  // In TRACE mode the chevron is the GRAPH's answer to "is there anything
  // inside this?", never `children.length` — the trace holds only the
  // children that carry lineage, so a table with 300 columns would offer a
  // chevron that opens onto one row, or none at all.
  // In a trace the chevron means "there is lineage INSIDE": it opens only
  // onto children that contribute (the view model's onLineage), so a card
  // whose children carry no lineage offers no drill — the graph-wide
  // childCount would promise rows the trace will never show.
  const traceOnLineage = (node.data.onLineage as number) || 0
  const hasChildren = isTracing ? traceOnLineage > 0 : (node.children.length > 0 || childCount > 0)

  // Advanced-search roll-up: number of matches sitting anywhere in this
  // node's subtree (N levels deep, deduped per hit). Drives the
  // "[N matches inside]" badge on collapsed ancestor rows so a user
  // can see, before expanding, that a domain contains 47 PII fields.
  //
  // W2.1: the row-decoration bundle is now produced by
  // ``useSearchHighlight`` so GraphCanvas + HierarchyCanvas can light
  // up identically with a single hook call.
  const urnOrId = node.urn ?? node.id
  // The changes-inside badge: on a container the reader has not opened.
  const showsInside = !!inside && !isExpanded && hasChildren && !isTracing && !isContext
  // Note: FlatTreeItem receives ``isSearchResult`` from its parent
  // (ContextViewCanvas merges quick-search + advanced-search hits),
  // which already drives the pulse class — so we don't destructure
  // ``isDirectMatch`` here. Other canvases (GraphCanvas /
  // HierarchyCanvas) consume ``isDirectMatch`` directly because they
  // bind to the store, not the prop.
  const {
    ancestorMatchCount,
    ancestorBreakdown: ancestorMatchBreakdown,
    isSpotlightDim,
  } = useSearchHighlight(urnOrId, { isSelected })
  // The collapsed-row count. Browse counts what expanding will show. TRACE
  // states what is inside the card ON THIS LINEAGE — the view model's own
  // `onLineage` (participants in the subtree, self excluded), which is the
  // same statement the Lens makes and the honest invitation beside the
  // chevron: the graph-wide childCount would promise rows the trace hides,
  // and `children.length` is only whatever happens to be open.
  const onLineageCount = traceOnLineage
  // TRACE TINT: a row the lineage actually runs through wears the lineage
  // accent — the same one click-highlight uses. HOSTS deliberately do not:
  // they are the containers the flow passes through, never things on it, and
  // tinting them would make a lane of chrome look like the answer.
  const traceRole = node.data.traceRole as string | undefined
  const isOnLineage = isTracing && !!traceRole && traceRole !== 'host'
  // The trace pill is a dock setting (on by default) for readers who want a
  // quieter board; the browse "+N" is not a setting.
  const showLineageCounts = usePreferencesStore(s => s.showLineageCounts) ?? true
  // A subset view's container says how many matches it holds instead ("N inside").
  const descendantCount = hasChildren && !isExpanded && !isContext
    ? (isTracing ? (showLineageCounts ? onLineageCount : 0) : (childCount || node.children.length))
    : 0
  // THE COARSE FIRST PAINT (Part G): a partner known only from a rollup
  // cell has no rows on this lineage yet — its pill says what the cell
  // says, "≈N flows", until the raw pages replace it.
  const traceApprox = isTracing && showLineageCounts && !isExpanded && descendantCount === 0
    ? ((node.data.traceApprox as number | undefined) ?? 0)
    : 0

  // Density-aware sizing — driven by usePreferencesStore.canvasDensity. The
  // virtualizer in LayerColumn reads the same density via densityRowHeights()
  // so its size estimates stay in lockstep with the rendered row heights.
  // `?? default` covers users whose persisted state predates these fields.
  const density = usePreferencesStore(s => s.canvasDensity) ?? 'spacious'
  const showTypeBadge = usePreferencesStore(s => s.showCanvasTypeBadge) ?? true
  const showEntityIcon = usePreferencesStore(s => s.showCanvasEntityIcons) ?? true
  const subtleTreeLines = usePreferencesStore(s => s.subtleCanvasTreeLines) ?? false

  // Business/Technical. `node.name` is the business-facing name the hierarchy
  // was built with; the persona mode is applied here, at render, so switching
  // it never rebuilds the tree. Technical mode reveals the entity's identifier on
  // a second line: its data source's identifier property, else its URN — the
  // row's own for a trace card whose data hasn't loaded; a group has none. It is
  // left out when it is the name on the row, so no row prints the same string
  // twice. The row grows by one line when it does; LayerColumn measures every
  // row via `virtualizer.measureElement`, so the taller rows reflow without
  // scroll-jump. Minimal sets it beside the name, and the row keeps its height.
  // Display settings' "Show entity IDs" hides it.
  const personaMode = usePersonaMode()
  const displayName = resolveEntityName(node.data, personaMode, node.name)
  const identityProperty = useCanvasIdentityProperty()
  const showEntityIds = usePreferencesStore(s => s.showCanvasEntityIds) ?? true
  const leftPort = portView('left', ports, lineageTotals, lineageUnknown, lineageOutside)
  const rightPort = portView('right', ports, lineageTotals, lineageUnknown, lineageOutside)
  const technical = showEntityIds ? technicalIdentity(node.data, personaMode, {
    identityProperty, urn: node.isLogical ? undefined : node.urn, name: displayName,
  }) : undefined
  const isRoot = depth === 0 && !isContext
  const sizing = densityRowTokens(density, isRoot)
  const minRowHeightPx = isRoot ? sizing.rootHeight : sizing.childHeight
  const paddingClass = sizing.paddingClass
  const textClass = sizing.textClass
  const iconSize = sizing.iconSize
  const iconContainerSize = sizing.iconContainerSize
  // Minimal is one line per entity: the glyph without its tile, the
  // identifier beside the name, rule chips as dots, and nothing below.
  const minimal = density === 'minimal'

  // Dimming applies to (a) the click-highlight feature, and (b) the
  // advanced-search "spotlight" mode (sourced from useSearchHighlight
  // above): when any search has matches, every node that's NOT a
  // direct match AND NOT an ancestor of one fades to 40% so the
  // matched chain is visually unmissable. Selected rows stay bright
  // regardless so the user never loses their focus during search.
  // Trace mode used to dim non-traced nodes here, but
  // ContextViewCanvas's ``useTraceFilteredHierarchy`` removes them
  // from the render tree entirely — so anything that reaches
  // FlatTreeItem during trace IS in the trace context and should
  // render at full opacity.
  const isDimmed = isDimmedByHighlight || isSpotlightDim

  // Tree line indent - reduced to save horizontal space
  const indentWidth = depth * 16

  // 4.3 Drag-and-drop — a row is draggable when it's a top-level node (which
  // can be re-assigned between layers) OR when reorder bands are live (draft
  // custom-order, any depth), so children can be picked up to reorder, OR when
  // the canvas takes moves (any row can be dropped inside another). The
  // DROP side validates each gesture: cross-layer assign is blocked for
  // children by the containment rule, reparent by ontology, and reorder stays
  // within a sibling set. A row being deleted (committed ghost or staged
  // delete) is read-only — restore it before moving.
  // Custom order is hierarchical — roots AND children are reorderable within
  // their own sibling set. The handler resolves the correct set (parent's
  // children vs. layer roots) and no-ops on a cross-set drop, so bands are
  // safe at every depth; logical wrappers stay out (they aren't orderable).
  const reorderBandsActive = reorderEnabled && !isLogical && !!onReorderDrop
  const isRootDraggable = depth === 0 && !node.parentId && !isLogical
  // A group row drags as a GROUP (drop it on another group to nest it) — never as an entity.
  const isGroupDraggable = isLogical && !!groupActions
  const isDraggable = !isPendingDelete && (isRootDraggable || reorderBandsActive || isGroupDraggable || (moveEnabled && !isLogical))
  useEffect(() => {
    const el = itemRef.current
    if (!el) return

    if (!isDraggable) {
      el.removeAttribute('draggable')
      return
    }

    el.setAttribute('draggable', 'true')

    const onDragStart = (e: DragEvent) => {
      if (!e.dataTransfer) return
      e.dataTransfer.effectAllowed = 'move'
      if (isGroupDraggable) {
        e.dataTransfer.setData('text/x-group-id', node.id.replace(/^logical:/, ''))
        e.dataTransfer.setData('text/x-group-layer', groupActions!.layerId)
      } else {
        e.dataTransfer.setData('text/x-entity-id', node.id)
        e.dataTransfer.setData('text/x-entity-name', node.name)
        // Readable while the drag hovers, so each target can say what a drop would do.
        setDraggedEntity(node.id)
      }
      e.dataTransfer.setDragImage(el, 20, 20)
    }
    const onDragEnd = () => {
      delete document.documentElement.dataset.hoveredNode
      setDraggedEntity(null)
    }

    el.addEventListener('dragstart', onDragStart)
    el.addEventListener('dragend', onDragEnd)
    return () => {
      el.removeEventListener('dragstart', onDragStart)
      el.removeEventListener('dragend', onDragEnd)
    }
  }, [node.id, node.name, isDraggable, isGroupDraggable])

  const { reparent, verdict } = useReparentNode()
  // What a drop on the row's middle would do, said while the drag hovers: move the dragged entity
  // inside this one (data), put it back under it or into this group (view), or why it can't.
  const [dropHint, setDropHint] = useState<(DropHintSpec & { at: ChipAt }) | null>(null)
  // Custom-order drop bands: 'before'/'after' when a drag hovers the row's
  // top/bottom 30% (root rows in a custom-sorted draft layer only). The middle
  // band keeps the reparent drop, so one gesture serves both without a mode.
  const [dropIndicator, setDropIndicator] = useState<'before' | 'after' | null>(null)
  // The hint is a label on the row's top edge, at its right end — over the row above rather than
  // over this row's own name. Drawn above the canvas (the next row would paint over a label inside
  // this one), and kept on the row as the column scrolls under a held drag.
  const hintChipRef = useRef<HTMLDivElement>(null)
  const chipAt = (row: DOMRect): ChipAt => ({ top: row.top - 11, left: row.right - 10, width: row.width - 20 })
  /** Where `dragged` goes if dropped on this row: inside it — or, when it can't hold it, inside the
   *  entity this row's column is mapped to (the column IS that entity). */
  const moveTargetFor = (dragged: string): string => {
    if (!forwardTo || verdict(dragged, node.id).kind !== 'blocked') return node.id
    return verdict(dragged, forwardTo.id).kind === 'data' ? forwardTo.id : node.id
  }
  const hintFor = (): DropHintSpec | null => {
    if (isLogical && groupActions) return { kind: 'view', title: `Into ${node.name}`, detail: 'only this view' }
    const dragged = draggedEntity()
    // A drag this canvas did not start (nothing recorded): its drop is a move.
    if (!dragged) return moveHint({ kind: 'data', edgeType: null }, displayName)
    const target = moveTargetFor(dragged)
    return moveHint(verdict(dragged, target), target === node.id ? displayName : forwardTo!.name)
  }
  /** Before/after bands, for the rows custom order arranges among: this row's own siblings. */
  const bandsFor = (dragged: string | null) =>
    reorderBandsActive && (!dragged || !reorderAccepts || reorderAccepts(dragged, node.id))

  // Drag-cancel cleanup: dragleave only fires on the TARGET row, so an
  // Escape-cancelled drag (dragend fires on the source) could strand the
  // indicator line. While any drop state is live, a window-level one-shot
  // listener guarantees it clears on every way a drag can end.
  useEffect(() => {
    if (!dropIndicator && !dropHint) return
    const clear = () => {
      setDropIndicator(null)
      setDropHint(null)
    }
    window.addEventListener('dragend', clear)
    window.addEventListener('drop', clear)
    return () => {
      window.removeEventListener('dragend', clear)
      window.removeEventListener('drop', clear)
    }
  }, [dropIndicator, dropHint])

  return (
    <div
      ref={itemRef}
      id={`layer-node-${node.id}`}
      // The hover spotlight's glow never replaces a selected row's own.
      data-selected={isSelected || undefined}
      data-canvas-interactive
      data-trace-focus={isFocusNode ? 'true' : 'false'}
      data-rule-fill={ruleLook.fillColor ? '' : undefined}
      onDragOver={(e) => {
        // Accept a node drag (reparent / reorder). The id can't be read during
        // dragover, so we can't exclude self here — drop handlers guard that.
        const groupOnGroup = isLogical && !!groupActions && e.dataTransfer.types.includes('text/x-group-id')
        if (!e.dataTransfer.types.includes('text/x-entity-id') && !groupOnGroup) return
        e.preventDefault()
        e.stopPropagation()
        e.dataTransfer.dropEffect = 'move'
        if (bandsFor(draggedEntity())) {
          const rect = e.currentTarget.getBoundingClientRect()
          const y = e.clientY - rect.top
          const band = y < rect.height * 0.3 ? 'before' : y > rect.height * 0.7 ? 'after' : null
          if (band !== dropIndicator) setDropIndicator(band)
          if (band) {
            if (dropHint) setDropHint(null)
            return
          }
        } else if (dropIndicator) setDropIndicator(null)
        const hint = hintFor()
        const at = hint ? chipAt(e.currentTarget.getBoundingClientRect()) : null
        if (!sameHint(hint, dropHint)) setDropHint(hint && at ? { ...hint, at } : null)
        else if (at && hintChipRef.current) {
          // Same hint: follow the row in place (a held drag scrolls the column) — no re-render.
          hintChipRef.current.style.top = `${at.top}px`
          hintChipRef.current.style.left = `${at.left}px`
        }
      }}
      onDragLeave={() => {
        if (dropHint) setDropHint(null)
        if (dropIndicator) setDropIndicator(null)
      }}
      onDrop={(e) => {
        // A GROUP dropped on a group nests inside it (view arrangement).
        const draggedGroup = e.dataTransfer.getData('text/x-group-id')
        if (draggedGroup && isLogical && groupActions) {
          e.preventDefault()
          e.stopPropagation()
          setDropHint(null)
          const target = node.id.replace(/^logical:/, '')
          const from = e.dataTransfer.getData('text/x-group-layer') || groupActions.layerId
          if (draggedGroup !== target) groupActions.receive(draggedGroup, from, target)
          return
        }
        const draggedId = e.dataTransfer.getData('text/x-entity-id')
        if (!draggedId) return
        e.preventDefault()
        e.stopPropagation()   // take precedence over the layer-column drop (move-to-layer)
        const indicator = dropIndicator
        setDropHint(null)
        setDropIndicator(null)
        // A drop on a GROUP places the entity in it — view arrangement, never a data move.
        if (isLogical && groupActions) {
          groupActions.place(draggedId, node.id.replace(/^logical:/, ''), node.name)
          return
        }
        if (indicator && bandsFor(draggedId)) {
          if (draggedId !== node.id) onReorderDrop!(draggedId, node.id, indicator)
          return
        }
        if (draggedId !== node.id) reparent(draggedId, moveTargetFor(draggedId))
      }}
      className={cn(
        "flex items-center gap-2 mx-1 rounded-xl transition-[background-color,background-image,box-shadow] duration-150 group/item relative z-[2]",
        // Reorderable rows advertise the drag with a grab cursor (+ the
        // hover-revealed grip below); everything else keeps the pointer.
        reorderBandsActive ? "cursor-grab active:cursor-grabbing" : "cursor-pointer",
        paddingClass,
        // The card's surface: solid (lines pass cleanly under it) or, by the
        // reader's choice, frosted — see `.nx-row-card` in globals.css. The
        // hover / selected gradients below paint over either.
        "nx-row-card",
        // Base hover state with gradient.
        //
        // This was `from-white/[0.06]` alone — 6% white, which over a near-white
        // row in LIGHT mode is invisible. Hover only ever worked in dark mode.
        // Every other state on this row is either theme-aware or uses a hue that
        // reads on both grounds; this one was not. A dark tint in light mode and
        // a slightly stronger light tint in dark gives the same weight on both.
        "hover:bg-gradient-to-r hover:to-transparent",
        "hover:from-accent-lineage/[0.07] dark:hover:from-accent-lineage/[0.13]",
        // Selected state with accent glow
        isSelected && !isBulkSelected && "bg-gradient-to-r from-accent-lineage/15 via-accent-lineage/10 to-transparent shadow-[inset_0_0_0_1px_rgb(var(--nx-accent-lineage-rgb)_/_0.3)]",
        // One of several: the row has to be findable while scanning a column,
        // so the ring is a full 2px in the accent rather than a 30% hairline.
        isBulkSelected && "bg-gradient-to-r from-accent-lineage/25 via-accent-lineage/[0.12] to-transparent shadow-[inset_0_0_0_2px_rgb(var(--nx-accent-lineage-rgb)_/_0.7)]",
        // Search result highlight — direct match (advanced search or quick search)
        isSearchResult && !isSelected && cn(
            "bg-gradient-to-r from-amber-500/15 to-transparent",
            "shadow-[inset_0_0_0_1px_rgba(245,158,11,0.4),0_0_18px_-2px_rgba(245,158,11,0.45)]",
            "search-match-pulse",
        ),
        // Ancestor of a search match — softer amber treatment so the
        // user can scan the canvas top-down and see at a glance which
        // branches contain hits, without the row competing with direct
        // matches for attention. Applies whether the row is collapsed
        // (with a ✦N badge) or expanded (descendants then carry their
        // own stronger highlight). Suppressed when the row is itself a
        // direct match, selected, or part of a trace focus path.
        ancestorMatchCount > 0 && !isSearchResult && !isSelected && !isFocusNode && cn(
            "bg-gradient-to-r from-amber-500/[0.06] to-transparent",
            "shadow-[inset_0_0_0_1px_rgba(245,158,11,0.18)]",
        ),
        // Focus node (trace target)
        isFocusNode && "ring-2 ring-accent-lineage/60 ring-offset-1 ring-offset-canvas shadow-lg shadow-accent-lineage/20",
        // Highlighted in trace
        (isHighlighted || isOnLineage) && !isFocusNode && "bg-gradient-to-r from-accent-lineage/10 to-transparent",
        // Click-highlight: subtle glow on connected nodes — and on the ends of
        // the line the drawer is open on
        (isClickHighlighted || !!lineEnd) && !isSelected && "ring-1 ring-blue-400/40 bg-gradient-to-r from-blue-500/10 to-transparent",
        // Hover-highlight (the lighter glow on a hovered entity's connections,
        // and the dim on everything else) is the edge overlay's, applied as
        // CSS — `.nx-row-card` under `[data-row-spotlight]`, globals.css.
        // Keyboard focus ring (4.5)
        isFocused && !isSelected && "ring-2 ring-accent-lineage/40 bg-gradient-to-r from-accent-lineage/[0.06] to-transparent",
        // Staged-change row treatment — full-row color tint per change type
        stagedRowClass,
        // Dimmed when not in trace path or not connected to highlighted node
        isDimmed && "opacity-40",
        // The selection spotlight: lighter than the search one, and never
        // applied on top of it (a row cannot be dimmed twice).
        !isDimmed && isDimmedBySelection && "opacity-60",
        // Jump-to-node arrival pulse — one-shot ring animation
        isPulsing && "lineage-pulse",
        // Middle-band drop target — a solid accent ring when the drop moves the dragged entity
        // INSIDE this row (the data), a dashed outline when it only rearranges this view.
        dropHint && dropSurfaceClass(dropHint.kind),
        // Reorder anchor (before/after band) — a lighter inset ring marks THIS
        // row as the reference point, kept visually distinct from the reparent
        // fill so the two gestures never look the same.
        dropIndicator && "ring-1 ring-inset ring-accent-lineage/40"
      )}
      style={{
        paddingLeft: 12 + indentWidth,
        minHeight: minRowHeightPx,
        // Subtle left border accent for root items
        ...(depth === 0 && {
          borderLeft: `3px solid ${nodeColor}40`,
        }),
        // A rule's tint (globals.css `.nx-row-card[data-rule-fill]`) and frame —
        // drawn inside the card, so it never reaches a neighbouring row and
        // changes no row's height.
        ...(ruleLook.fillColor && { '--nx-rule-fill': ruleLook.fillColor } as React.CSSProperties),
        ...(ruleLook.frameKind && {
          outline: `2px ${ruleLook.frameKind} ${ruleLook.frameColor}`,
          outlineOffset: -2,
        }),
      }}
      // Shift-click takes a range; without this the browser also paints a
      // text selection across every row between the two clicks. A field in
      // the row (a group's rename) keeps its own Shift-click, and the column
      // still takes the keyboard, as a plain press would give it.
      onMouseDown={(e) => {
        if (!e.shiftKey || (e.target as HTMLElement).closest('input, textarea, select, [contenteditable="true"]')) return
        e.preventDefault()
        e.currentTarget.closest<HTMLElement>('[tabindex]')?.focus({ preventScroll: true })
      }}
      onClick={(e) => {
        e.stopPropagation()
        // A Mac Ctrl-click is answered by `onContextMenu` below; answering the
        // click as well would toggle the row straight back out.
        if (isApplePlatform() && e.ctrlKey && !e.metaKey) return
        onSelect(node.id, { multi: e.metaKey || e.ctrlKey, range: e.shiftKey })
      }}
      onDoubleClick={(e) => {
        e.stopPropagation()
        onDoubleClick(node.id, e)
      }}
      onContextMenu={(e) => {
        // On a Mac, Ctrl-click is the system's secondary click and arrives
        // here, not as a click — yet it is also the Ctrl-click the selection
        // hint teaches. A primary-button Ctrl-click toggles the row; a real
        // right-click (button 2) still opens the menu.
        if (isApplePlatform() && e.ctrlKey && e.button === 0) {
          e.preventDefault()
          e.stopPropagation()
          onSelect(node.id, { multi: true, range: false })
          return
        }
        onContextMenu(e, node.id)
      }}
      onMouseEnter={() => {
        setIsHovered(true)
        document.documentElement.dataset.hoveredNode = node.id
      }}
      onMouseLeave={() => {
        setIsHovered(false)
        delete document.documentElement.dataset.hoveredNode
      }}
    >
      {/* Reorder affordance — hover-revealed grip on the left edge tells the
          user this row is draggable in custom-order mode (same hover-reveal
          language as the connection handle on the right edge). */}
      {reorderBandsActive && (
        <div className="pointer-events-none absolute left-0.5 top-1/2 -translate-y-1/2 opacity-0 group-hover/item:opacity-60 transition-opacity duration-150">
          <LucideIcons.GripVertical className="w-3 h-3 text-ink-muted" />
        </div>
      )}

      {/* Custom-order drop indicator — a glowing accent line at the row edge
          the drop will land on, capped by a dot, PLUS a directional chip that
          spells out the placement in words ("Before ⟨name⟩" / "After ⟨name⟩").
          The line shows WHERE, the chip removes any doubt about which side of
          which node the dragged row will land on. */}
      {dropIndicator && (
        <div
          className={cn(
            'pointer-events-none absolute inset-x-0 z-30 flex items-center gap-1.5',
            dropIndicator === 'before' ? '-top-[3px]' : '-bottom-[3px]',
          )}
        >
          <div className="w-2 h-2 rounded-full bg-accent-lineage shadow-[0_0_8px_rgb(var(--nx-accent-lineage-rgb)_/_0.9)] flex-shrink-0" />
          <div className="h-[2px] flex-1 rounded-full bg-accent-lineage shadow-[0_0_6px_rgb(var(--nx-accent-lineage-rgb)_/_0.7)]" />
          {/* Arranging is a view change: said as one. */}
          <DropHint kind="view" title={`${dropIndicator === 'before' ? 'Before' : 'After'} ${displayName}`}
            detail="only this view" className="max-w-[78%] flex-shrink-0" />
        </div>
      )}

      {/* What a drop on the middle of the row does, in words — and which kind of change it is. */}
      {dropHint && !dropIndicator && createPortal(
        <div
          ref={hintChipRef}
          className="pointer-events-none fixed z-[60] flex justify-end -translate-x-full"
          style={{ top: dropHint.at.top, left: dropHint.at.left, maxWidth: dropHint.at.width }}
        >
          <DropHint kind={dropHint.kind} title={dropHint.title} detail={dropHint.detail} />
        </div>,
        document.body,
      )}

      {/* Edge authoring: hover-reveal handle on the card's right edge. Never
          while tracing — dragging one stages a create_edge, and the canvas is
          read-only for the whole trace. The canvas withholds the prop too;
          this keeps the row honest on its own. */}
      {onBeginConnect && !isTracing && (
        <NodeConnectionHandle
          visible={isHovered}
          onBeginConnect={(start) => onBeginConnect(node.id, start)}
        />
      )}

      {/* Modern Tree Lines with gradient effect.
          Subtle mode dims connectors + dot for a calmer look without
          removing them — orientation cues survive at lower contrast. */}
      <div className="flex items-center absolute left-3" style={{ width: indentWidth }}>
        {parentIsLast.map((pIsLast, idx) => (
          <div key={idx} className="w-5 h-full flex justify-center">
            {!pIsLast && (
              <div className={cn(
                "w-px h-full bg-gradient-to-b from-white/[0.08] via-white/[0.12] to-white/[0.08]",
                subtleTreeLines && "opacity-40"
              )} />
            )}
          </div>
        ))}
        {depth > 0 && (
          <div className={cn("w-5 h-full relative", subtleTreeLines && "opacity-50")}>
            {/* Vertical line with gradient */}
            <div className={cn(
              "absolute left-1/2 -translate-x-1/2 w-px",
              isLast ? "top-0 h-1/2" : "top-0 bottom-0"
            )} style={{ background: 'linear-gradient(to bottom, transparent, rgba(255,255,255,0.12), transparent)' }} />
            {/* Horizontal connector with dot */}
            <div className="absolute left-1/2 top-1/2 -translate-y-1/2 flex items-center">
              <div className="w-3 h-px bg-gradient-to-r from-white/[0.12] to-white/[0.06]" />
              <div
                className="w-1.5 h-1.5 rounded-full -ml-0.5"
                style={{ backgroundColor: `${nodeColor}40` }}
              />
            </div>
          </div>
        )}
      </div>

      {/* Expand/Collapse Toggle - Modern circular button with loading state */}
      <button
        onClick={(e) => {
          e.stopPropagation()
          onToggle(node.id)
        }}
        className={cn(
          "flex-shrink-0 rounded-lg transition-all duration-200",
          hasChildren
            ? "hover:bg-white/[0.1] hover:scale-110 active:scale-95"
            : "opacity-0 pointer-events-none",
          // Minimal's line is 22px: a taller toggle would set the row's height.
          minimal ? "w-5 h-5" : isRoot ? "w-7 h-7" : "w-6 h-6"
        )}
      >
        {hasChildren && (
          <AnimatePresence mode="wait">
            {isLoading ? (
              <motion.div
                key="spinner"
                initial={{ opacity: 0, scale: 0.5 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.5 }}
                transition={{ duration: 0.15 }}
                className="w-full h-full flex items-center justify-center"
              >
                <LucideIcons.Loader2
                  className={cn(
                    "animate-spin",
                    isRoot ? "w-4 h-4" : "w-3.5 h-3.5"
                  )}
                  style={{ color: nodeColor }}
                />
              </motion.div>
            ) : (
              <motion.div
                key="chevron"
                initial={{ opacity: 0, scale: 0.5 }}
                animate={{ opacity: 1, scale: 1, rotate: isExpanded ? 90 : 0 }}
                exit={{ opacity: 0, scale: 0.5 }}
                transition={{ duration: 0.2, ease: [0.4, 0, 0.2, 1] }}
                className="w-full h-full flex items-center justify-center"
              >
                <LucideIcons.ChevronRight
                  className={cn(
                    "transition-colors",
                    isHovered ? "text-ink" : "text-ink-muted/60",
                    isRoot ? "w-4 h-4" : "w-4 h-4"
                  )}
                />
              </motion.div>
            )}
          </AnimatePresence>
        )}
      </button>

      {/* Entity Icon - Glass morphism container. The reader can turn the
          ontology's icons off (Display > Display options): the row is then
          its name alone — but a bulk-selected row keeps its check, the one
          positive "you picked this" mark, in the icon's place. */}
      {!showEntityIcon && isBulkSelected && (
        <span
          className="w-4 h-4 flex-shrink-0 rounded-full bg-accent-lineage flex items-center justify-center shadow-sm"
          aria-hidden
        >
          <LucideIcons.Check className="w-2.5 h-2.5 text-white" strokeWidth={3.5} />
        </span>
      )}
      {showEntityIcon && (
      <div
        data-entity-icon
        className={cn(
          "rounded-xl flex items-center justify-center flex-shrink-0 transition-all duration-200 shadow-sm relative",
          iconContainerSize,
          isSelected && "scale-110 shadow-md",
          isHovered && "scale-105",
          // Minimal: the glyph alone — no tile behind it.
          minimal && "shadow-none"
        )}
        style={minimal ? undefined : {
          background: `linear-gradient(135deg, ${nodeColor}25 0%, ${nodeColor}10 100%)`,
          boxShadow: isSelected ? `0 4px 12px ${nodeColor}30` : `0 2px 4px ${nodeColor}15`,
          ...(isLogical && !isContext && { border: `1px dashed ${nodeColor}50` }),
        }}
      >
        {/* One of several selected. A positive mark, not a tint: the row has
            to answer "did I pick this one?" without the reader comparing
            shades across a scrolling column. */}
        {isBulkSelected && (
          <span
            className="absolute -top-1 -right-1 w-3.5 h-3.5 rounded-full bg-accent-lineage flex items-center justify-center ring-2 ring-canvas shadow-sm"
            aria-hidden
          >
            <LucideIcons.Check className="w-2.5 h-2.5 text-white" strokeWidth={3.5} />
          </span>
        )}
        <DynamicIcon
          name={logicalIcon ?? visual?.icon ?? 'Box'}
          className={cn(iconSize, "transition-transform duration-200")}
          style={{ color: nodeColor }}
        />
      </div>
      )}

      {/* Name + type — the text region IS the row's primary payload.
          ``min-w-0`` keeps the flex child from forcing the row to
          expand to fit a long word; ``break-words`` lets only
          genuinely-unbreakable identifiers wrap mid-character (the
          earlier ``break-all`` was too eager — it broke normal
          names like ``INTERMEDIATE_T1`` into ``IN``/``T..``).
          ``line-clamp-2`` caps height so the virtualizer's row
          estimate stays accurate. The action overlay uses a
          backdrop-blur gradient so text behind it stays legible
          without us having to re-flow the layout on hover (the
          previous ``pr-[120px]`` reflow shrank the text to
          unreadable widths). */}
      <div
        className={cn(
          "flex-1 min-w-0 flex",
          // Minimal sets everything below beside the name, on its one line;
          // `*:mt-0` drops the gaps the stacked layout puts between them.
          minimal ? "items-center gap-1.5 *:mt-0" : "flex-col justify-center",
        )}
        // A changed row's name opens what changed (ChangePeek); the rest say their name, or what is inside.
        title={directDeco ? undefined : (stagedSummary ?? displayName)}
      >
        <span className={cn(
          "font-medium tracking-tight transition-colors duration-200",
          textClass,
          (isHighlighted || isOnLineage) ? "text-accent-lineage" : isSelected ? "text-ink" : isContext ? "text-ink-secondary" : "text-ink/90",
          isHovered && !isSelected && "text-ink",
          // Strikethrough for a delete (staged or committed) makes the destruction intent unmissable
          isPendingDelete && "line-through decoration-rose-300/80 decoration-2",
          // 3-line cap + word-wrap. ``break-words`` triggers only
          // when a word genuinely cannot fit, so normal labels
          // stay on a single line. The 3-line ceiling handles
          // extra-long snake_case identifiers (e.g. the user's
          // ``INTERMEDIATE_T1a sfdasdfasdfasdfafaf`` test case)
          // without losing the tail to ellipsis. The virtualizer
          // re-measures rows dynamically so taller rows reflow
          // their successors without scroll-jump. Minimal keeps
          // its one line and truncates instead.
          minimal ? "truncate" : "line-clamp-3 break-words"
        )}>
          {directDeco
            ? <ChangePeek entityId={node.urn ?? node.id} deco={directDeco} staged={directChange}>{displayName}</ChangePeek>
            : displayName}
          {lineEnd && !minimal && <LineEndTag end={lineEnd} className="ml-1.5 align-[1px]" />}
        </span>
        {/* A truncated name's ellipsis would take a tag set inside it, so
            Minimal stands the tag beside the name. */}
        {lineEnd && minimal && <LineEndTag end={lineEnd} className="flex-shrink-0" />}
        {/* Technical identity (Business/Technical toggle) — one truncated line,
            the property and its full value on hover.

            TRUNCATED FROM THE HEAD, not the tail. Every URN from one source
            shares a long prefix (`urn:synodic:solidatus:node:OBJ-…`) and the
            column gives this line ~143px against a ~234px string, so an end
            ellipsis cuts off precisely the part that tells two rows apart —
            a screenful of siblings then reads the identical
            `urn:synodic:solidatus:n…`. An RTL inline direction puts the
            ellipsis at the start and keeps the discriminating tail; the runs
            inside are still read left-to-right.

            Minimal sets it after the name, in the space the name leaves: a
            zero basis gives the name its width first, and `max-w-max` keeps
            what follows right behind the identifier. */}
        {technical && (
          <span
            className={cn("text-[10px] font-mono text-ink-muted/70 truncate mt-0.5", minimal && "flex-1 max-w-max")}
            style={{ direction: 'rtl', textAlign: 'left' }}
            title={`${technical.property}: ${technical.value}`}
          >
            {technical.value}
          </span>
        )}
        {/* Type badge — gated by usePreferencesStore.showCanvasTypeBadge so
            users can reclaim vertical space in dense canvases. Minimal has
            no line under the name for it; the glyph says the type. */}
        {showTypeBadge && !minimal && (
          <span className={cn(
            "text-[10px] text-ink-muted/60 truncate mt-0.5 flex items-center gap-1",
            isRoot && "text-[11px]"
          )}>
            <span
              className="w-1.5 h-1.5 rounded-full flex-shrink-0"
              style={{ backgroundColor: nodeColor }}
            />
            {isLogical && !isContext ? `${node.typeId.charAt(0).toUpperCase()}${node.typeId.slice(1)} (group)` : (entityType?.name ?? node.typeId)}
          </span>
        )}
        {/* Where a subset view's match sits, its containers named rather than loaded: on the
            top row of what is drawn, naming what is above it. */}
        {!placement && depth === 0 && Array.isArray(node.data?.ancestorPath) && (node.data.ancestorPath as unknown[]).length > 0 && (() => {
          const where = (node.data.ancestorPath as Array<{ displayName: string }>).map((step) => step.displayName).join(' › ')
          return <span className="text-[10px] text-ink-muted/55 truncate mt-0.5" title={where}>in {where}</span>
        })()}
        {placement && (
          <PlacementPath
            placement={placement}
            entityName={node.name}
            onReveal={onRevealPlacement}
            // Only a hand placement is an entry a return could remove (no reason: the flag is off, as before).
            onReturn={onReturnPlacement && (placement.reason === undefined || placement.reason === 'hand') ? () => onReturnPlacement(node.id, placement.path.at(-1)?.displayName) : undefined}
          />
        )}
        {placedOut && <PlacedOutNote placedOut={placedOut} parentName={node.name} />}
        {isLogical && groupActions && (
          <GroupRowControls groupId={node.id.replace(/^logical:/, '')} name={node.name} actions={groupActions} hint={!minimal} />
        )}
        {/* Display-rule tags — shared chip cluster (premium chips +
            overflow popover) so all canvases render identically. Minimal
            shows each as a colour dot on the name's line. */}
        <DisplayRuleTagChips urn={node.urn ?? node.id} size={minimal ? 'dot' : 'xs'} className="mt-1" />
      </div>

      {/* Right-side metadata cluster — descendant count + search
          badge. NO reserved slot: both items only occupy space when
          they have something to show, so a short name like ``Sales``
          on a dataset with no matches gets the entire row width.

          The cluster STAYS VISIBLE on hover so the user can scan
          + hover the SearchMatchBadge to open its premium
          breakdown tooltip — that hover affordance is the whole
          reason the badge exists. Only the ``+N`` descendant pill
          fades, because it overlaps the action overlay's slot.
          The action overlay positions itself with
          ``right-[3.125rem]`` when a badge is present so it lands
          to the LEFT of the badge, never on top of it.

          Minimal holds the cluster to its line: the narrowing's 24px pill
          then reaches into the row's padding instead of making the row
          taller than the virtualizer's estimate. */}
      <div className={cn("flex items-center gap-1.5 flex-shrink-0 relative z-[5]", minimal && "h-5")}>
        {/* On a narrowed canvas: why this row is there (nothing otherwise). */}
        {!isTracing && <NarrowRowMark urn={urnOrId} collapsed={!isExpanded && hasChildren} />}
        {/* Questions asked about this row (nothing otherwise). */}
        <QuestionRowMark urn={urnOrId} label={displayName} />
        {(descendantCount > 0 || traceApprox > 0) && (
          <span className={cn(
            "text-[11px] px-2 py-1 rounded-lg flex-shrink-0",
            "bg-white/[0.06] border border-white/[0.08]",
            "text-ink-muted font-semibold tabular-nums",
            "transition-opacity duration-150",
            isHovered && "opacity-0 pointer-events-none",
            minimal && "py-0",
          )}>
            {descendantCount > 0
              ? (isTracing ? `${descendantCount} on this lineage` : `+${descendantCount}`)
              : `≈${traceApprox.toLocaleString()} flow${traceApprox === 1 ? '' : 's'}`}
          </span>
        )}

        {/* Search-match badge — shows even when the row itself is a
            direct match. A search for "account" against a dataset
            called ``account_details`` whose columns are
            ``account_number`` etc. needs to tell the user that
            expanding surfaces more matches; suppressing the badge on
            direct-match rows hid that signal. (GraphCanvas +
            HierarchyCanvas already render it unconditionally — this
            keeps ContextView aligned.) */}
        {ancestorMatchCount > 0 && !isExpanded && hasChildren && (
          <SearchMatchBadge
            count={ancestorMatchCount}
            breakdown={ancestorMatchBreakdown}
            schema={schema}
          />
        )}
        {showsInside && inside && (
          <ChangesInsideBadge
            name={urnOrId}
            label={displayName}
            counts={inside}
            steppable={insideSteppable}
            onOpen={() => onToggle(node.id)}
          />
        )}
        {isContext && !isExpanded && (contextOf?.matches ?? 0) > 0 && (
          <span className="flex-none ml-1.5 inline-flex items-center h-5 px-1.5 rounded-full text-[10.5px] font-medium tabular-nums text-ink-secondary bg-black/[0.05] dark:bg-white/[0.08]"
            title={`${(contextOf?.matches ?? 0).toLocaleString()} ${contextOf?.matches === 1 ? 'match' : 'matches'} inside`}>
            {(contextOf?.matches ?? 0).toLocaleString()} inside
          </span>
        )}
      </div>

      {/* Action buttons — absolute overlay anchored to the row's
          right edge. Right offset is DYNAMIC so the overlay never
          covers the SearchMatchBadge:
            - When a badge is present, sit at ``right-[3.125rem]``
              (50px) so the badge column stays interactive (the
              user can still hover the badge for the breakdown
              tooltip).
            - When no badge, sit at ``right-2`` (8px) so the
              overlay uses the row's full trailing edge.

          Backdrop strategy — when text wraps to 2 lines the row
          height grows, so the overlay now sits on top of the
          SECOND line of text too. The previous
          ``from-X via-X/92 to-transparent`` gradient kept the
          leftmost ~50% of the overlay transparent, which exposed
          the wrapped text behind the buttons (buttons read as
          "invisible" because their semi-transparent bgs mixed with
          the text below). The fix:
            1. Push the solid-to-transparent fade into the
               leftmost ~25% only (``via-75%``) so the entire button
               column sits on a fully opaque canvas-elevated bg.
            2. Bump blur from ``backdrop-blur-md`` to
               ``backdrop-blur-xl`` so even the fade zone obscures
               any text it overlaps. */}
      {/* Visibility is owned by CSS (`group-hover/item`), not by React
          state: a state-driven overlay stays painted on a row the pointer
          left without a mouseleave (a row covered by a drawer, scrolled
          away, or recycled), which read as a "white strip" on the node.
          The browser never leaves :hover stuck. No blurred backdrop: the
          gradient is already opaque under the buttons, and a blur surface
          toggling inside a scroller is the shape that ghosts. */}
      <div
        data-row-actions
        className={cn(
          "absolute inset-y-0 flex items-center gap-1 pl-8 pr-1 rounded-l-xl z-[4]",
          "opacity-0 translate-x-2 pointer-events-none",
          "transition-[opacity,transform] duration-[180ms] ease-out",
          "group-hover/item:opacity-100 group-hover/item:translate-x-0 group-hover/item:pointer-events-auto",
          "bg-gradient-to-l from-canvas-elevated via-canvas-elevated via-75% to-transparent",
          "dark:from-canvas-elevated dark:via-canvas-elevated dark:to-transparent",
          // Clear of the badges a folded row keeps while pointed at: a search match count
          // (3.125rem) and the changes inside it (its 3.75rem and margin).
          (ancestorMatchCount > 0 && !isExpanded && hasChildren) && showsInside
            ? "right-[7.75rem]"
            : showsInside
              ? "right-[4.625rem]"
              : (ancestorMatchCount > 0 && !isExpanded && hasChildren)
                ? "right-[3.125rem]"
                : "right-2",
        )}
      >
        {/* Focus/Drill button */}
        {hasChildren && (
          <button
            onClick={(e) => {
              e.stopPropagation()
              onFocus(node)
            }}
            className="flex items-center justify-center p-1.5 rounded-lg bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 hover:text-blue-300 transition-all duration-200 hover:scale-110 active:scale-95 leading-none"
            title="Focus on this subtree"
          >
            <LucideIcons.Maximize2 className="w-3 h-3 block" />
          </button>
        )}

        {/* Search children button. Hidden while tracing: the box scopes the
            VIEW's search to this container, and a trace's tree is a filtered
            overlay the store never sees — so its hits would be rows the trace
            had deliberately left out, arriving from underneath it. An
            affordance that answers the wrong question is worse than none.
            A harness test pins the withdrawal. */}
        {hasChildren && onToggleSearch && !isTracing && (
          <button
            onClick={(e) => {
              e.stopPropagation()
              onToggleSearch(node.id)
            }}
            className={cn(
              "flex items-center justify-center p-1.5 rounded-lg transition-all duration-200 hover:scale-110 active:scale-95 leading-none",
              isSearchVisible
                ? "bg-amber-500/20 text-amber-400"
                : "bg-white/[0.06] hover:bg-white/[0.12] text-ink-muted/80 hover:text-ink-muted"
            )}
            title="Search children"
          >
            <LucideIcons.Search className="w-3 h-3 block" />
          </button>
        )}

        {/* Add child button */}
        {entityType?.hierarchy?.canContain && entityType.hierarchy.canContain.length > 0 && onAddChild && (
          <button
            onClick={(e) => {
              e.stopPropagation()
              onAddChild(node.id)
            }}
            className="flex items-center justify-center p-1.5 rounded-lg bg-green-500/10 hover:bg-green-500/20 text-green-400 hover:text-green-300 transition-all duration-200 hover:scale-110 active:scale-95 leading-none"
            title="Add child entity"
          >
            <LucideIcons.Plus className="w-3 h-3 block" />
          </button>
        )}
      </div>

      {/* Hover indicator line. A left lineage port owns that edge — its rail
          runs the card's height — so the indicator steps aside there rather
          than stack a second bar on the same 4px; the card's tint and ring
          still say hovered / selected. */}
      {!leftPort && (
        <motion.div
          className="absolute left-0 top-1/2 -translate-y-1/2 rounded-r-full"
          // Selection speaks in the accent, not in the entity's type colour:
          // a rail tinted per type reads as decoration, and a column of them
          // cannot be scanned for "what did I pick?".
          style={{ backgroundColor: isSelected ? 'rgb(var(--nx-accent-lineage-rgb))' : nodeColor }}
          initial={false}
          animate={{
            width: isBulkSelected ? 4 : 3,
            height: isSelected ? '85%' : isHovered ? '50%' : '0%',
            opacity: isSelected ? 1 : isHovered ? 0.6 : 0,
          }}
          transition={{ duration: 0.2 }}
        />
      )}

      {/* ── Lineage ports — ANCHORED TO THIS ROW BOX ──────────────────────
          Where this card's lines plug in: a rail down each edge that carries
          lines, the card's height, in the lineage direction colours —
          incoming, outgoing, or split when a side carries both
          (lineagePorts.ts). Solid: lines to entities on this canvas, glowing
          brighter the more they carry — or, on the conventional side,
          lineage no line shows yet. Hollow: lineage the canvas placed
          outside this view. Grey: its lineage could not be counted. No
          rail: no lineage that way. ── */}
      {leftPort && (
        <LineagePortGlyph
          side="left" view={leftPort} strength={portStrengthLeft}
          counts={leftPort.kind === 'here' ? ports?.left : lineageOutside}
        />
      )}
      {rightPort && (
        <LineagePortGlyph
          side="right" view={rightPort} strength={portStrengthRight}
          counts={rightPort.kind === 'here' ? ports?.right : lineageOutside}
        />
      )}
      {externalIn > 0 && (
        <div
          className="pointer-events-none absolute left-[4px] top-1/2 -translate-y-1/2 w-0 h-[34%] border-l-[1.5px] border-dashed"
          style={{ borderColor: 'rgb(var(--nx-lineage-in-rgb))', opacity: 0.55 }}
          title={`${formatUnitCount(externalIn, 'flows')} ${externalIn === 1 ? 'arrives' : 'arrive'} from entities outside this view — ${unitMeaning('flows')}`}
        />
      )}
      {externalOut > 0 && (
        <div
          className="pointer-events-none absolute right-[4px] top-1/2 -translate-y-1/2 w-0 h-[34%] border-l-[1.5px] border-dashed"
          style={{ borderColor: 'rgb(var(--nx-lineage-out-rgb))', opacity: 0.55 }}
          title={`${formatUnitCount(externalOut, 'flows')} ${externalOut === 1 ? 'leads' : 'lead'} to entities outside this view — ${unitMeaning('flows')}`}
        />
      )}
    </div>
  )
})


// `formatBreakdown` + `pluralize` moved into ./SearchMatchBadge.tsx
// alongside the tooltip rendering that consumes them.

/**
 * The placed end: "Placed · Part of <path> · in <parent's layer>". The tag says this column is a view
 * arrangement; "Part of" says where the entity really sits in the data (root → parent); a click goes
 * there. A long path keeps its start and its last two steps; the tooltip carries all of it.
 */
function PlacementPath({ placement, entityName, onReveal, onReturn }: {
  placement: PlacementInfo & { reason?: PlacedReason }
  entityName: string
  onReveal?: (placement: PlacementInfo) => void
  onReturn?: () => void
}) {
  const names = placement.path.map((a) => a.displayName)
  const shown = names.length > 3 ? [names[0], '…', ...names.slice(-2)] : names
  const lead = placement.complete ? '' : '… › '
  const full = `${lead}${names.join(' › ')}`
  const parentName = names[names.length - 1] ?? 'its parent'
  const by = placement.reason === 'rule' ? ' by a layer rule' : placement.reason === 'hand' ? ' by hand' : ''
  // A stamp lives on the entity, not only in this view.
  const how = placement.reason === 'stamp'
    ? `Placed in ${placement.placedLayerName} by the entity's own layer setting. `
    : `Placed in ${placement.placedLayerName}${by} for this view only — the data source is unchanged. `
  const explain = how
    + `In the data, ${entityName} is part of ${full} (shown in ${placement.parentLayerName}). `
    + 'Click to go to its parent.'
  return (
    <span className="mt-1 flex items-center gap-1 min-w-0 max-w-full">
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); onReveal?.(placement) }}
        title={explain}
        aria-label={explain}
        className="flex items-center gap-1.5 min-w-0 text-left rounded-md -mx-0.5 px-0.5 hover:bg-violet-500/[0.06] focus-visible:outline focus-visible:outline-1 focus-visible:outline-violet-400 transition-colors"
      >
        <PlacedTag />
        <span className="text-[10.5px] text-ink-muted truncate">
          Part of <span className="text-ink font-medium">{lead}{shown.join(' › ')}</span>
          <span className="text-ink-muted/70"> · in {placement.parentLayerName}</span>
        </span>
      </button>
      {onReturn && (
        <button
          type="button"
          onClick={(e) => { e.stopPropagation(); onReturn() }}
          title={`Return to ${parentName} — show it under its parent again (this view only)`}
          aria-label={`Return ${entityName} to ${parentName}`}
          className="flex-shrink-0 p-0.5 rounded-md text-violet-500/70 hover:text-violet-600 hover:bg-violet-500/10 focus-visible:outline focus-visible:outline-1 focus-visible:outline-violet-400 transition-colors"
        >
          <LucideIcons.Undo2 className="w-3 h-3" aria-hidden />
        </button>
      )}
    </span>
  )
}

/** What a group row can do — bound to its layer by the column. */
export interface GroupActions {
  layerId: string
  layerName: string
  /** Every group in the layer, with its path — the targets the pickers offer. */
  groups: Array<{ id: string; name: string; path: string }>
  /** Is `name` already used by a group directly inside `parentId` (null = the layer's top level),
   *  other than `exceptId`? Two groups side by side can't share a name. */
  nameTaken: (name: string, parentId: string | null, exceptId?: string) => boolean
  /** The group a group sits in (null = the layer's top level). */
  parentOf: (groupId: string) => string | null
  /** A group's own subtree (it can't move into any of these). */
  subtreeOf: (groupId: string) => string[]
  create: (name: string, parentGroupId?: string) => void
  rename: (groupId: string, name: string) => void
  remove: (groupId: string, name: string) => void
  place: (entityId: string, groupId: string, groupName: string) => void
  /** Move one of THIS layer's groups — within it, or to another layer (`toLayerId`). */
  move: (groupId: string, newParentId: string | null, toLayerId?: string) => void
  /** Take a group dropped here from any layer: to the top of this layer, or into one of its groups. */
  receive: (groupId: string, fromLayerId: string, newParentId: string | null) => void
  /** The other layers a group can move to, with their groups. */
  otherLayers: Array<{ layerId: string; layerName: string; groups: Array<{ id: string; name: string; path: string }> }>
  moveContents: (fromId: string, toId: string) => void
  ungroup: (groupId: string, name: string) => void
}

/**
 * A group row's own controls: add a group inside it, rename it, delete it. Quiet until the row is
 * hovered or focused; naming happens in place; delete asks once and says what happens to the
 * entities (they stay in the column, ungrouped — nothing leaves the view, the data is untouched).
 */
function GroupRowControls({ groupId, name, actions, hint = true }: {
  groupId: string
  name: string
  actions: GroupActions
  /** The drop hint beside the controls. Minimal's one line leaves it out: hidden
   *  or not, its width would come out of the group's name. */
  hint?: boolean
}) {
  const [mode, setMode] = useState<'idle' | 'rename' | 'inside' | 'confirm' | 'move' | 'contents'>('idle')
  const [draft, setDraft] = useState('')
  const stop = (e: React.SyntheticEvent) => e.stopPropagation()
  // A name already used beside it is refused by the operation itself; say so while typing.
  const taken = draft.trim() !== '' && (mode === 'inside'
    ? actions.nameTaken(draft, groupId)
    : mode === 'rename' && actions.nameTaken(draft, actions.parentOf(groupId), groupId))
  const commit = (fromBlur = false) => {
    if (taken) { if (fromBlur) setMode('idle'); return }
    if (mode === 'rename') actions.rename(groupId, draft)
    if (mode === 'inside' && draft.trim()) actions.create(draft, groupId)
    setMode('idle')
  }
  const iconBtn = 'p-0.5 rounded-md text-violet-500/70 hover:text-violet-600 hover:bg-violet-500/10 focus-visible:outline focus-visible:outline-1 focus-visible:outline-violet-400 transition-colors'
  if (mode === 'rename' || mode === 'inside') {
    return (
      <span className="mt-1 flex flex-col gap-0.5" onClick={stop}>
        <input
          autoFocus
          value={draft}
          placeholder={mode === 'inside' ? `Group inside ${name}` : 'Group name'}
          aria-label={mode === 'inside' ? `Name a new group inside ${name}` : `Rename group ${name}`}
          aria-invalid={taken || undefined}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Enter') commit(); if (e.key === 'Escape') setMode('idle') }}
          onBlur={() => commit(true)}
          className={cn(
            'w-full px-2 py-0.5 rounded-md bg-canvas-overlay border text-[11.5px] text-ink outline-none placeholder:text-ink-muted',
            taken ? 'border-red-400' : 'border-violet-400/60',
          )}
        />
        {taken && (
          <span role="alert" className="text-[10.5px] text-red-500">
            There's already a group called “{draft.trim()}” {mode === 'inside' ? `in ${name}` : 'beside it'}.
          </span>
        )}
      </span>
    )
  }
  if (mode === 'move' || mode === 'contents') {
    const own = new Set(actions.subtreeOf(groupId))
    const targets = actions.groups.filter((g) => (mode === 'move' ? !own.has(g.id) : g.id !== groupId && !own.has(g.id)))
    // A choice is where the group goes: a layer, and a group in it (none = the layer's top level).
    const dest = (layerId: string, parent: string | null) => JSON.stringify([layerId, parent])
    return (
      <span className="mt-1 flex flex-col gap-1" onClick={stop}>
        <select
          autoFocus
          defaultValue=""
          aria-label={mode === 'move' ? `Move group ${name} into` : `Move everything in ${name} into`}
          onClick={stop}
          onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Escape') setMode('idle') }}
          onBlur={() => setMode('idle')}
          onChange={(e) => {
            const v = e.target.value
            if (mode === 'move' && v) {
              const [layerId, parent] = JSON.parse(v) as [string, string | null]
              actions.move(groupId, parent, layerId)
            } else if (v) actions.moveContents(groupId, v)
            setMode('idle')
          }}
          className="w-full px-2 py-0.5 rounded-md bg-canvas-overlay border border-violet-400/60 text-[11.5px] text-ink outline-none"
        >
          <option value="" disabled>{mode === 'move' ? `Move “${name}” into…` : `Move everything in “${name}” into…`}</option>
          {mode === 'move' ? (
            <>
              <optgroup label={`In ${actions.layerName}`}>
                <option value={dest(actions.layerId, null)}>Top level of {actions.layerName}</option>
                {targets.map((g) => <option key={g.id} value={dest(actions.layerId, g.id)}>{g.path}</option>)}
              </optgroup>
              {actions.otherLayers.map((l) => (
                <optgroup key={l.layerId} label={`To ${l.layerName}`}>
                  <option value={dest(l.layerId, null)}>Top level of {l.layerName}</option>
                  {l.groups.map((g) => <option key={g.id} value={dest(l.layerId, g.id)}>{l.layerName} › {g.path}</option>)}
                </optgroup>
              ))}
            </>
          ) : targets.map((g) => <option key={g.id} value={g.id}>{g.path}</option>)}
        </select>
        {/* A group is this view's own arranging: moving one (or what is in it) leaves the data be. */}
        <span className="flex items-center gap-1.5 min-w-0">
          <ChangeKindTag kind="view" />
          <span className="text-[10.5px] text-ink-muted truncate">Groups organise this view — the data doesn’t change.</span>
        </span>
      </span>
    )
  }
  if (mode === 'confirm') {
    return (
      <span className="mt-1 flex items-center gap-1.5 text-[10.5px] text-ink-muted" onClick={stop}>
        Delete “{name}”? Its entities stay in this column.
        <button type="button" onClick={(e) => { stop(e); actions.remove(groupId, name); setMode('idle') }}
          className="px-1.5 py-px rounded-md bg-rose-500/15 text-rose-500 hover:bg-rose-500/25 font-semibold">Delete</button>
        <button type="button" onClick={(e) => { stop(e); setMode('idle') }}
          className="px-1.5 py-px rounded-md hover:bg-white/10">Keep</button>
      </span>
    )
  }
  return (
    <span className="mt-1 flex items-center gap-0.5 opacity-0 group-hover/item:opacity-100 focus-within:opacity-100 transition-opacity">
      <button type="button" className={iconBtn} title={`New group inside ${name}`} aria-label={`New group inside ${name}`}
        onClick={(e) => { stop(e); setDraft(''); setMode('inside') }}>
        <LucideIcons.FolderPlus className="w-3 h-3" aria-hidden />
      </button>
      <button type="button" className={iconBtn} title={`Rename group ${name}`} aria-label={`Rename group ${name}`}
        onClick={(e) => { stop(e); setDraft(name); setMode('rename') }}>
        <LucideIcons.Pencil className="w-3 h-3" aria-hidden />
      </button>
      <button type="button" className={iconBtn} title={`Move group ${name} into another group or layer`} aria-label={`Move group ${name}`}
        onClick={(e) => { stop(e); setMode('move') }}>
        <LucideIcons.FolderInput className="w-3 h-3" aria-hidden />
      </button>
      <button type="button" className={iconBtn} title={`Move everything in ${name} into another group`} aria-label={`Move the contents of ${name}`}
        onClick={(e) => { stop(e); setMode('contents') }}>
        <LucideIcons.ArrowRightLeft className="w-3 h-3" aria-hidden />
      </button>
      <button type="button" className={iconBtn} title={`Ungroup ${name} — its contents move up a level`} aria-label={`Ungroup ${name}`}
        onClick={(e) => { stop(e); actions.ungroup(groupId, name) }}>
        <LucideIcons.Ungroup className="w-3 h-3" aria-hidden />
      </button>
      <button type="button" className={iconBtn} title={`Delete group ${name}`} aria-label={`Delete group ${name}`}
        onClick={(e) => { stop(e); setMode('confirm') }}>
        <LucideIcons.Trash2 className="w-3 h-3" aria-hidden />
      </button>
      {hint && <span className="text-[10px] text-ink-muted ml-1 truncate">Drop entities or groups here</span>}
    </span>
  )
}

/** The parent's end: which of its children this view shows in other columns. */
function PlacedOutNote({ placedOut, parentName }: { placedOut: PlacedOut; parentName: string }) {
  const n = placedOut.children.length
  const where = placedOut.layerNames.join(', ')
  const explain = `${placedOut.children.join(', ')} ${n === 1 ? 'is' : 'are'} placed in ${where} for this view only. `
    + `In the data, ${n === 1 ? 'it is' : 'they are'} still part of ${parentName}.`
  return (
    <span
      title={explain}
      aria-label={explain}
      className="mt-1 flex items-center gap-1 min-w-0 text-[10.5px] text-violet-600/80 dark:text-violet-300/80 truncate"
    >
      <LucideIcons.LayoutGrid className="w-2.5 h-2.5 flex-shrink-0" aria-hidden />
      {n} {n === 1 ? 'child' : 'children'} placed in {where}
    </span>
  )
}
