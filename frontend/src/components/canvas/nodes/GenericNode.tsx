import { memo, useMemo } from 'react'
import { Handle, Position, type NodeProps, NodeToolbar } from '@xyflow/react'
import * as LucideIcons from 'lucide-react'
import { motion, AnimatePresence } from 'framer-motion'
import { useSchemaStore } from '@/store/schema'
import { useViewEntityType, useViewEntityVisual } from '@/hooks/useViewSchema'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useOpensDetailsOnSelect } from '@/store/detailsOnSelect'
import { resolveEntityName, technicalIdentity } from '@/lib/entityDisplayName'
import { useCanvasIdentityProperty } from '@/components/dataSource/NodeIdentity'
import { cn } from '@/lib/utils'
import { generateColorFromType, generateIconFallback } from '@/lib/type-visuals'
import type { EntityInstance, EntityVisualConfig } from '@/types/schema'

import { SearchMatchBadge } from '../search/SearchMatchBadge'
import { useSearchHighlight } from '../search/useSearchHighlight'
import { useEntityDecoration, nodeDecorationClass } from '@/features/versioning/canvas/useDiffDecoration'
import { useRestoreGhost } from '@/features/versioning/canvas/useRestoreGhost'
import { DisplayRuleTagChips } from '../property-manager/DisplayRuleTagChips'
import { QuestionRowMark } from '@/features/discussions/QuestionRowMark'
import { useDisplayRuleLook } from '@/store/displayRuleMatchStore'
import { useHierarchyBuilderStore } from '../create/hierarchyBuilderStore'

// Dynamic icon component
function DynamicIcon({ name, className, style }: { name: string; className?: string; style?: React.CSSProperties }) {
  const IconComponent = (LucideIcons as unknown as Record<string, React.ComponentType<{ className?: string; style?: React.CSSProperties }>>)[name]
  if (!IconComponent) {
    return <LucideIcons.Box className={className} style={style} />
  }
  return <IconComponent className={className} style={style} />
}

interface GenericNodeData extends EntityInstance {
  isExpanded?: boolean
  isLoading?: boolean
  childCount?: number
  // Trace flags
  isTraced?: boolean
  isDimmed?: boolean
  isUpstream?: boolean
  isDownstream?: boolean
  isFocus?: boolean
  // Ghost state (unknown/placeholder node)
  isGhost?: boolean
  // Canvas-agnostic callbacks (injected by the canvas host)
  onLoadMore?: () => void
  onToggleExpanded?: (nodeId: string) => void
  onTraceUpstream?: (id: string) => void
  onTraceDownstream?: (id: string) => void
  onOpenMenu?: (e: React.MouseEvent, id: string) => void
  // The host lets this person add entities here (a draft, for an editor)
  canAddInside?: boolean
}

import type { Node } from '@xyflow/react'
type GenericNodeProps = NodeProps<Node<Record<string, unknown>>>

/**
 * GenericNode - Renders any entity type based on schema configuration
 * 
 * This is the single node component that replaces all hardcoded node types.
 * It reads the entity type schema and renders accordingly.
 */
export const GenericNode = memo(function GenericNode({
  id,
  data,
  selected,
  dragging,
  isConnectable,
}: GenericNodeProps) {
  // Pulse-on-arrival ring. Driven by the canvas store's Set so multiple
  // simultaneous reveals (multi-locate) can all pulse at once. Auto-clears
  // per-id after the animation duration (~900ms).
  const isPulsing = useCanvasStore((s) => s.pulseNodeIds.has(id))
  // Where a click doesn't open an entity's details, the selected card's
  // toolbar offers them.
  const offerDetails = !useOpensDetailsOnSelect() && !!selected
  // The toolbar is one card's: several selected are acted on together from the selection bar, and
  // a toolbar over each of them would bury the canvas.
  const soleSelection = useCanvasStore((s) => !!selected && s.selectedNodeIds.length < 2)
  // Handle both nested (data.data) and flat (data) structures
  const rawData = (data as Record<string, unknown>)
  const entityData: GenericNodeData = rawData.data
    ? (rawData.data as GenericNodeData)
    : (rawData as unknown as GenericNodeData)

  const { isTraced, isDimmed, isUpstream, isDownstream, isFocus } = entityData

  // Canvas-agnostic callbacks — injected via data props by the host canvas
  const onLoadMore = entityData.onLoadMore
  const onToggleExpanded = entityData.onToggleExpanded
  const onTraceUpstream = entityData.onTraceUpstream
  const onTraceDownstream = entityData.onTraceDownstream
  const onOpenMenu = entityData.onOpenMenu

  const hiddenCount = (entityData as any)._hiddenCount || 0
  const paginationId = (entityData as any)._paginationId

  // Support both typeId and type fields
  const typeId = entityData.typeId || (entityData as unknown as Record<string, unknown>).type as string || 'unknown'

  // View-scoped lookup: inside a ViewExecutionContext these resolve against
  // the VIEW's data source ontology (same source as edge containment/lineage
  // classification), not whichever scope the global store last loaded —
  // otherwise a node could style with one ontology while its edges classify
  // with another. Outside a view context they fall back to the global store.
  const entityType = useViewEntityType(typeId)
  const schemaVisual = useViewEntityVisual(typeId)

  // Hash-palette fallback for types not in the schema (custom graphs)
  const visual: EntityVisualConfig = schemaVisual ?? {
    icon: generateIconFallback(typeId),
    color: generateColorFromType(typeId),
    shape: 'rounded',
    size: 'md',
    borderStyle: 'solid',
    showInMinimap: true,
  }

  // Get fields to display in the node
  const visibleFields = useMemo(() => {
    if (!entityType) return []
    return entityType.fields
      .filter((f) => f.showInNode)
      .sort((a, b) => a.displayOrder - b.displayOrder)
  }, [entityType])

  // Name + secondary line — handle both nested and flat structures.
  // The persona comes from the store: `data.persona` was a prop no canvas ever
  // set, so the technical branch below could never run.
  const entityFields = (entityData.data || entityData) as Record<string, unknown>
  const persona = usePersonaMode()
  const identityProperty = useCanvasIdentityProperty()
  const primaryLabel = resolveEntityName(entityFields, persona, entityData.id || 'Unknown')

  // Technical mode REVEALS the technical identity — it must not swallow the
  // description. Computing it "in place of" the description hid the
  // description on every card the moment the toggle went on (a populated URN
  // that differs from the name is near-universal: 200,000 of 200,000 nodes on
  // `perf-load-test-solidatus`), which is the opposite of what the toggle
  // promises. Cards from `md` up already have room for a second `text-2xs`
  // line, so they show both; `sm` has room for one, so there — and only
  // there — the technical identity substitutes. With the IDs hidden (Display
  // settings) a card shows neither.
  const description = typeof entityFields['description'] === 'string'
    ? entityFields['description']
    : undefined
  const showEntityIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  // Display's "Show entity type badge", as on Context View rows.
  const showTypeBadge = usePreferencesStore((s) => s.showCanvasTypeBadge) ?? true
  const technical = showEntityIds
    ? technicalIdentity(entityFields, persona, { identityProperty, name: primaryLabel })
    : undefined
  const technicalLine = technical?.value
  const showsBothLines = visual.size !== 'xs' && visual.size !== 'sm'
  const secondaryLabel: string | undefined = showsBothLines
    ? description
    : (technicalLine ?? description)

  // Size classes
  const sizeClasses = {
    xs: 'min-w-[100px] max-w-[140px] px-2 py-1.5',
    sm: 'min-w-[140px] max-w-[180px] px-2.5 py-2',
    md: 'min-w-[180px] max-w-[240px] px-3 py-2.5',
    lg: 'min-w-[220px] max-w-[300px] px-4 py-3',
    xl: 'min-w-[280px] max-w-[380px] px-5 py-4',
  }

  // Shape classes
  const shapeClasses = {
    rectangle: 'rounded-md',
    rounded: 'rounded-xl',
    pill: 'rounded-full',
    diamond: 'rounded-lg rotate-0', // Would need special handling
    hexagon: 'rounded-lg', // Would need clip-path
    circle: 'rounded-full aspect-square',
  }

  // Border style classes
  const borderClasses = {
    solid: 'border-2',
    dashed: 'border-2 border-dashed',
    dotted: 'border-2 border-dotted',
    none: 'border-0',
  }

  // isGhost: use data prop (set by graph loader for placeholder/unknown nodes) rather than hardcoded type check
  const isGhost = entityData.isGhost ?? false
  // Guard entityType like every other read: types not in the schema (custom
  // graphs — the visual fallback above exists for exactly that) must degrade,
  // not crash the canvas.
  // A count the server didn't give (null) is unknown, not zero — the loader asks the server for
  // it — so a type that can hold others still offers its chevron.
  const childCount = entityData.childCount
  const isExpandable = (entityType?.behavior?.expandable ?? false)
    && (childCount == null ? (entityType?.hierarchy?.canContain?.length ?? 0) > 0 : childCount > 0)
  // Expansion mode from ontology definition: 'inline' expands in-place, 'graph' expands the canvas
  const expansionMode: 'inline' | 'graph' = (entityType?.behavior as any)?.expansionMode ?? 'graph'
  // Add-child affordance is ontology-gated: shown only when this type can
  // contain others. Resolves normally for isPending:'create' ghost nodes.
  // A deletion ghost is READ-ONLY: no add-child / trace toolbar (a deleted entity must not be
  // mutated in place); its toolbar is just Restore.
  const canAddChild = !isGhost && (entityType?.hierarchy?.canContain?.length ?? 0) > 0
  const canTrace = !isGhost && (entityType?.behavior?.traceable ?? false)
  // Adding inside stages an entity, so it's offered only where the host lets
  // this person edit.
  const offerAddInside = canAddChild && !!entityData.canAddInside

  // W2.1 — advanced-search row decoration. ``entityFields['urn']`` is
  // the canonical identifier; fall back to the React Flow node id
  // when missing (rare). Pulses on direct match, shows a chevron
  // badge when collapsed and ancestor matches exist, dims when
  // spotlight is active and this node isn't in the match chain.
  const searchUrn = (entityFields['urn'] as string | undefined) ?? id
  const schemaForBadge = useSchemaStore((s) => s.schema)
  const search = useSearchHighlight(searchUrn, { isSelected: !!selected })
  // Change decoration — staged (dashed) + committed-vs-main (solid), default-on on a draft.
  const changeDeco = useEntityDecoration(searchUrn)
  // The view's display rules: a tint and a frame for this card. A trace, a
  // focus or a change decoration paints the same card, and wins.
  const ruleLook = useDisplayRuleLook(
    changeDeco || isTraced || isFocus || isUpstream || isDownstream ? undefined : searchUrn,
  )
  // GraphCanvas nodes are typically uncollapsed (they render their
  // children as separate React Flow nodes), so the ancestor badge
  // only makes sense on nodes that have collapsed children
  // (childCount > 0 AND not expanded). When in doubt, show the
  // badge — its hover tooltip names the specific entity-types so
  // it's never confusing.
  const showSearchBadge = search.ancestorMatchCount > 0
    && (entityData.childCount ?? 0) > 0
    && !(entityData.isExpanded ?? false)

  // Canvas filter Isolate / Hide modes skip rendering this node. React
  // Flow doesn't expose a clean "hide" prop, so the cheapest path is
  // to early-return null — the edges connected to a hidden node
  // remain in the graph but resolve to no DOM, which React Flow
  // tolerates (the edge segment shortens to a point and is
  // effectively invisible). Returning null AFTER the hook calls keeps
  // the Rules of Hooks happy.
  if (search.isHidden) return null

  return (
    <>
      {/* Node Toolbar (appears on selection). Rendered when the type is
          traceable, or when it offers Add inside or Open details. The
          trace/more cluster keeps its traceable gate, and More (the card's
          right-click menu) is the Technical view's; the Add-inside button is
          ontology-gated on canContain, offered only where the host allows
          editing, and opens the Hierarchy Builder scoped to this node. */}
      {(canTrace || offerAddInside || offerDetails) && (
        <NodeToolbar
          isVisible={soleSelection}
          position={Position.Top}
          className="flex items-center gap-1 glass-panel-subtle rounded-lg p-1"
        >
          {offerDetails && (
            <>
              <ToolbarButton
                icon="PanelRightOpen"
                label="Open details"
                onClick={(e) => {
                  e.stopPropagation()
                  useCanvasStore.getState().openNodeDrawer(id)
                }}
              />
              {(canTrace || offerAddInside) && <div className="w-px h-4 bg-glass-border mx-0.5" />}
            </>
          )}
          {canTrace && (
            <>
              <ToolbarButton
                icon="ArrowUpRight"
                label="Trace Upstream"
                onClick={(e) => {
                  e.stopPropagation()
                  onTraceUpstream?.(id)
                }}
              />
              <ToolbarButton
                icon="ArrowDownLeft"
                label="Trace Downstream"
                onClick={(e) => {
                  e.stopPropagation()
                  onTraceDownstream?.(id)
                }}
              />
              {persona === 'technical' && onOpenMenu && (
                <>
                  <div className="w-px h-4 bg-glass-border mx-0.5" />
                  <ToolbarButton
                    icon="MoreHorizontal"
                    label="More"
                    onClick={(e) => {
                      e.stopPropagation()
                      onOpenMenu(e, id)
                    }}
                  />
                </>
              )}
            </>
          )}
          {offerAddInside && (
            <ToolbarButton
              icon="Plus"
              label={`Add inside ${primaryLabel}`}
              onClick={(e) => {
                e.stopPropagation()
                useHierarchyBuilderStore.getState().open({ parentUrn: searchUrn })
              }}
            />
          )}
        </NodeToolbar>
      )}

      {/* Ghost (committed deletion) toolbar — read-only entity, so the only action is to bring it
          back, with what its deletion took with it (`useRestoreGhost`). */}
      {isGhost && !!selected && (
        <NodeToolbar
          isVisible
          position={Position.Top}
          className="flex items-center gap-1 glass-panel-subtle rounded-lg p-1"
        >
          <RestoreGhostButton urn={searchUrn} />
        </NodeToolbar>
      )}

      {/* Input Handle */}
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={isConnectable}
        className={cn(
          "!w-2.5 !h-2.5 !rounded-full !border-2",
          "!bg-canvas-elevated transition-colors",
          isGhost ? "!border-dashed" : ""
        )}
        style={{ borderColor: visual.color }}
      />

      {/* Node Content */}
      <div
        className={cn(
          "relative transition-all duration-200",
          sizeClasses[visual.size],
          shapeClasses[visual.shape],
          borderClasses[visual.borderStyle],
          "bg-canvas-elevated",
          // Every ring and glow below is a class: Tailwind draws a ring as a box-shadow and composes
          // it with the glow, where an inline box-shadow would paint over the ring. A ring's offset
          // is the canvas, not white.
          "ring-offset-canvas",
          !!selected && !isTraced && "ring-2 ring-offset-2 ring-[color:var(--ring-color)] shadow-[0_0_20px_var(--ring-glow)]",
          !selected && !isFocus && !isUpstream && !isDownstream && !isTraced && !changeDeco && !search.isDirectMatch
            && "shadow-[0_4px_12px_rgba(0,0,0,0.1)]",
          !!dragging && "opacity-80 cursor-grabbing",
          isGhost && "opacity-60",
          // W2.1 — advanced-search direct-match glow (reuses the
          // shared ``search-match-pulse`` keyframes used by
          // FlatTreeItem + HierarchyCanvas so all canvases pulse
          // identically). Skip on selected + traced so the existing
          // trace/select rings stay primary.
          search.isDirectMatch && !selected && !isTraced && !isFocus
            && "ring-2 ring-amber-500/60 shadow-[0_0_22px_-2px_rgba(245,158,11,0.55)] search-match-pulse",
          // Spotlight-dim: fade non-match, non-ancestor nodes when
          // any search has matches. Trace dim wins when both active.
          !isDimmed && search.isSpotlightDim && "opacity-40 saturate-[0.6]",
          // Trace Styling - Consistent across all views
          isDimmed && "opacity-30 grayscale-[0.6] blur-[0.5px] scale-[0.98]",
          // Focus node: Gold ring + pulse
          isFocus && "ring-4 ring-amber-400 ring-offset-2 shadow-[0_0_30px_rgba(251,191,36,0.6)] scale-[1.05] z-[100]",
          // Upstream nodes: Blue tint
          isUpstream && !isFocus && "ring-2 ring-blue-400 ring-offset-1 shadow-[0_0_15px_rgba(96,165,250,0.4)] bg-blue-50 dark:bg-blue-950/30 z-50",
          // Downstream nodes: Green tint
          isDownstream && !isFocus && !isUpstream && "ring-2 ring-green-400 ring-offset-1 shadow-[0_0_15px_rgba(74,222,128,0.4)] bg-green-50 dark:bg-green-950/30 z-50",
          // Generic traced node (neither up nor down but in path)
          isTraced && !isFocus && !isUpstream && !isDownstream && "ring-2 ring-purple-400 ring-offset-1 shadow-[0_0_15px_rgba(192,132,252,0.4)] z-50",
          // Jump-to-node arrival pulse — one-shot ring animation
          isPulsing && "lineage-pulse",
          // Change decoration — dashed=staged (unsaved), solid=committed (not merged); color by
          // type. Skipped while selected/focused/traced so those primary rings win.
          !selected && !isFocus && !isTraced && nodeDecorationClass(changeDeco)
        )}
        style={{
          borderColor: isFocus ? '#fbbf24' : isUpstream ? '#60a5fa' : isDownstream ? '#4ade80' : isTraced ? '#c084fc' : visual.color,
          borderLeftWidth: visual.borderStyle !== 'none' ? '4px' : undefined,
          ['--ring-color' as string]: isFocus ? '#fbbf24' : isUpstream ? '#60a5fa' : isDownstream ? '#4ade80' : isTraced ? '#c084fc' : visual.color,
          ['--ring-glow' as string]: `${visual.color}40`,
          ...(ruleLook.fillColor && {
            backgroundColor: `color-mix(in srgb, ${ruleLook.fillColor} 14%, var(--nx-bg-elevated))`,
          }),
          ...(ruleLook.frameKind && {
            outline: `2px ${ruleLook.frameKind} ${ruleLook.frameColor}`,
            outlineOffset: 3,
          }),
        }}
        // Add data attributes for testing/debugging
        data-traced={isTraced}
        data-dimmed={isDimmed}
        data-upstream={isUpstream}
        data-downstream={isDownstream}
        data-focus={isFocus}
      >
        {/* Header */}
        <div className="flex items-start gap-2">
          {/* Icon */}
          <div
            className={cn(
              "flex-shrink-0 rounded-lg flex items-center justify-center",
              visual.size === 'xs' ? 'w-5 h-5' :
                visual.size === 'sm' ? 'w-6 h-6' :
                  visual.size === 'md' ? 'w-8 h-8' :
                    visual.size === 'lg' ? 'w-10 h-10' : 'w-12 h-12'
            )}
            style={{ backgroundColor: `${visual.color}15` }}
          >
            <DynamicIcon
              name={visual.icon}
              className={cn(
                visual.size === 'xs' ? 'w-3 h-3' :
                  visual.size === 'sm' ? 'w-3.5 h-3.5' :
                    visual.size === 'md' ? 'w-4 h-4' :
                      visual.size === 'lg' ? 'w-5 h-5' : 'w-6 h-6'
              )}
              style={{ color: visual.color }}
            />
          </div>

          {/* Content */}
          <div className="flex-1 min-w-0">
            {/* Type Badge */}
            {showTypeBadge && (
              <span
                className="text-2xs font-medium uppercase tracking-wider"
                style={{ color: visual.color }}
              >
                {entityType.name}
              </span>
            )}

            {/* Primary Label + W2.1 search match badge */}
            <div className="flex items-center gap-1.5 min-w-0">
              <h3 className={cn(
                "font-medium text-ink leading-tight truncate flex-1 min-w-0",
                visual.size === 'xs' ? 'text-xs' :
                  visual.size === 'sm' ? 'text-sm' : 'text-sm'
              )}>
                {primaryLabel}
              </h3>
              {showSearchBadge && schemaForBadge && (
                <SearchMatchBadge
                  count={search.ancestorMatchCount}
                  breakdown={search.ancestorBreakdown}
                  schema={schemaForBadge}
                />
              )}
            </div>

            {/* Secondary Label — the description (or, on a one-line `sm` card,
                whichever of the two the persona asks for) */}
            {secondaryLabel && visual.size !== 'xs' && (
              <p className="text-2xs text-ink-muted truncate mt-0.5" title={secondaryLabel}>
                {secondaryLabel}
              </p>
            )}

            {/* Technical identity (Business/Technical toggle), revealed UNDER
                the description wherever the card has room for two lines.
                Head-truncated for the same reason the context-view row is:
                sibling URNs share a long prefix, so an end ellipsis would cut
                the only part that differs. */}
            {showsBothLines && technical && (
              <p
                className="text-2xs font-mono text-ink-muted/70 truncate mt-0.5"
                style={{ direction: 'rtl', textAlign: 'left' }}
                title={`${technical.property}: ${technical.value}`}
              >
                {technicalLine}
              </p>
            )}
          </div>

          {/* Expand Button */}
          {isExpandable && onToggleExpanded && (
            <button
              title={expansionMode === 'inline' ? 'Expand inline' : 'Expand on canvas'}
              onClick={(e) => {
                e.stopPropagation()
                onToggleExpanded(id)
              }}
              // nodrag: React Flow otherwise takes a press that moves a pixel for a node drag,
              // and the click never arrives.
              className={cn(
                "nodrag nopan w-5 h-5 rounded flex items-center justify-center",
                "hover:bg-black/5 dark:hover:bg-white/10 transition-colors"
              )}
            >
              <DynamicIcon
                name={entityData.isExpanded
                  ? "ChevronDown"
                  : expansionMode === 'inline' ? "ChevronsDown" : "ChevronRight"}
                className="w-3 h-3 text-ink-muted"
              />
            </button>
          )}
        </div>

        {/* Dynamic Fields */}
        {visibleFields.length > 1 && visual.size !== 'xs' && (
          <div className="mt-2 space-y-1">
            {visibleFields.slice(1).map((field) => (
              <FieldRenderer
                key={field.id}
                field={field}
                value={entityFields[field.id]}
                color={visual.color}
                size={visual.size}
              />
            ))}
          </div>
        )}

        {/* Roll-up Summary */}
        {entityType.hierarchy.rollUpFields.length > 0 && entityData._computed?.rollUps && (
          <div className="mt-2 pt-2 border-t border-glass-border">
            <div className="flex items-center gap-3 text-2xs text-ink-muted">
              {entityType.hierarchy.rollUpFields.map((rollUp) => (
                <span key={rollUp.targetField}>
                  {String(entityData._computed?.rollUps[rollUp.targetField])} {rollUp.label}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Display-rule tags — shared premium chip cluster, keyed on the
            same URN used for search highlight. Identical rendering to the
            other canvases. */}
        {visual.size !== 'xs' && (
          <DisplayRuleTagChips urn={searchUrn} size="sm" className="mt-2" />
        )}
        {/* Questions asked about this entity (nothing otherwise). */}
        <QuestionRowMark urn={searchUrn} label={primaryLabel} className="mt-2 w-fit" />

        {/* Child Count for collapsed nodes */}
        {!!entityData.childCount && !entityData.isExpanded && (
          <div className="mt-2 text-2xs text-ink-muted">
            {entityData.childCount} {entityData.childCount === 1 ? 'child' : 'children'}
          </div>
        )}

        {/* Loading State */}
        <AnimatePresence>
          {entityData.isLoading && (
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              className="absolute inset-0 flex items-center justify-center bg-canvas-elevated/80 rounded-xl"
            >
              <LucideIcons.Loader2 className="w-5 h-5 animate-spin" style={{ color: visual.color }} />
            </motion.div>
          )}
        </AnimatePresence>

        {/* Load More Button */}
        {hiddenCount > 0 && (
          <button
            title={`Load ${hiddenCount} more items`}
            className={cn(
              "nodrag nopan absolute -bottom-2 -right-2 w-6 h-6 rounded-full flex items-center justify-center",
              "bg-canvas-elevated shadow-md border-2",
              "hover:scale-110 transition-transform cursor-pointer"
            )}
            style={{ borderColor: visual.color }}
            onClick={(e) => {
              e.stopPropagation()
              if (paginationId) {
                // Trigger layout stabilization anchor via the canvas-injected callback
                onLoadMore?.()
              }
            }}
          >
            <LucideIcons.Plus className="w-3.5 h-3.5" style={{ color: visual.color }} />
          </button>
        )}
      </div>

      {/* Output Handle */}
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={isConnectable}
        className={cn(
          "!w-2.5 !h-2.5 !rounded-full !border-2",
          "!bg-canvas-elevated transition-colors",
          isGhost ? "!border-dashed" : ""
        )}
        style={{ borderColor: visual.color }}
      />
    </>
  )
}, (prev, next) => {
  // Custom comparator: only re-render when fields that affect visuals change
  if (prev.id !== next.id || prev.selected !== next.selected || prev.dragging !== next.dragging) {
    return false
  }

  const prevRaw = prev.data as Record<string, unknown>
  const nextRaw = next.data as Record<string, unknown>
  const prevD = (prevRaw.data ?? prevRaw) as Record<string, unknown>
  const nextD = (nextRaw.data ?? nextRaw) as Record<string, unknown>

  return (
    prevD.label === nextD.label &&
    prevD.name === nextD.name &&
    prevD.typeId === nextD.typeId &&
    (prevD.type as unknown) === (nextD.type as unknown) &&
    prevD.isExpanded === nextD.isExpanded &&
    prevD.isLoading === nextD.isLoading &&
    prevD.isTraced === nextD.isTraced &&
    prevD.isDimmed === nextD.isDimmed &&
    prevD.isUpstream === nextD.isUpstream &&
    prevD.isDownstream === nextD.isDownstream &&
    prevD.isFocus === nextD.isFocus &&
    prevD.isGhost === nextD.isGhost &&
    prevD.childCount === nextD.childCount &&
    prevD._hiddenCount === nextD._hiddenCount &&
    prevD.onLoadMore === nextD.onLoadMore &&
    prevD.onToggleExpanded === nextD.onToggleExpanded &&
    // The toolbar's props: only a selected card shows it, and the trace
    // callbacks change whenever the canvas's nodes, edges or expansion do, so
    // only a selected card re-renders for them (selecting one re-renders it).
    (!next.selected || (
      prevD.onTraceUpstream === nextD.onTraceUpstream &&
      prevD.onTraceDownstream === nextD.onTraceDownstream &&
      prevD.onOpenMenu === nextD.onOpenMenu &&
      prevD.canAddInside === nextD.canAddInside
    ))
  )
})

// Field Renderer Component
interface FieldRendererProps {
  field: { id: string; name: string; type: string; format?: unknown }
  value: unknown
  color: string
  size: string
}

function FieldRenderer({ field, value, color, size }: FieldRendererProps) {
  if (value === undefined || value === null) return null

  switch (field.type) {
    case 'tags':
      const tags = value as string[]
      return (
        <div className="flex flex-wrap gap-1">
          {tags.slice(0, 3).map((tag) => (
            <span
              key={tag}
              className="px-1.5 py-0.5 rounded text-2xs font-medium"
              style={{ backgroundColor: `${color}15`, color }}
            >
              {tag}
            </span>
          ))}
          {tags.length > 3 && (
            <span className="text-2xs text-ink-muted">+{tags.length - 3}</span>
          )}
        </div>
      )

    case 'badge':
      return (
        <span
          className="inline-block px-1.5 py-0.5 rounded text-2xs font-medium"
          style={{ backgroundColor: `${color}15`, color }}
        >
          {String(value)}
        </span>
      )

    case 'progress':
      const progress = Number(value)
      return (
        <div className="space-y-0.5">
          <div className="flex items-center justify-between text-2xs">
            <span className="text-ink-muted">{field.name}</span>
            <span className={cn(
              "font-medium",
              progress >= 80 ? "text-green-500" :
                progress >= 50 ? "text-amber-500" : "text-red-500"
            )}>
              {Math.round(progress)}%
            </span>
          </div>
          {size !== 'xs' && size !== 'sm' && (
            <div className="h-1 bg-black/5 dark:bg-white/5 rounded-full overflow-hidden">
              <div
                className={cn(
                  "h-full rounded-full transition-all",
                  progress >= 80 ? "bg-green-500" :
                    progress >= 50 ? "bg-amber-500" : "bg-red-500"
                )}
                style={{ width: `${progress}%` }}
              />
            </div>
          )}
        </div>
      )

    case 'status':
      const format = field.format as { statusColors?: Record<string, string> }
      const statusColor = format?.statusColors?.[String(value)] || color
      return (
        <div className="flex items-center gap-1.5">
          <div
            className="w-2 h-2 rounded-full"
            style={{ backgroundColor: statusColor }}
          />
          <span className="text-2xs font-medium capitalize">{String(value)}</span>
        </div>
      )

    case 'urn':
      return (
        <code className="block text-2xs font-mono text-ink-muted bg-black/5 dark:bg-white/5 px-1.5 py-0.5 rounded truncate">
          {String(value)}
        </code>
      )

    case 'number':
      const numFormat = (field.format as { numberFormat?: string })?.numberFormat
      let displayNum = String(value)
      if (numFormat === 'compact') {
        displayNum = Intl.NumberFormat('en', { notation: 'compact' }).format(Number(value))
      } else if (numFormat === 'percentage') {
        displayNum = `${value}%`
      }
      return (
        <span className="text-2xs text-ink-secondary">{displayNum}</span>
      )

    default:
      return (
        <span className="text-2xs text-ink-secondary truncate">
          {String(value)}
        </span>
      )
  }
}

/** A deletion ghost's Restore — mounted on the selected ghost only, so no other card pays for it. */
function RestoreGhostButton({ urn }: { urn: string }) {
  const restoreGhost = useRestoreGhost()
  return (
    <ToolbarButton
      icon="RotateCcw"
      label="Restore"
      onClick={(e) => {
        e.stopPropagation()
        void restoreGhost(urn)
      }}
    />
  )
}

// Toolbar Button Component
function ToolbarButton({ icon, label, onClick }: { icon: string; label: string; onClick?: (e: React.MouseEvent) => void }) {
  return (
    <button
      title={label}
      aria-label={label}
      onClick={onClick}
      className={cn(
        "w-7 h-7 rounded-md flex items-center justify-center",
        "text-ink-secondary hover:text-ink hover:bg-black/5 dark:hover:bg-white/10",
        "transition-colors"
      )}
    >
      <DynamicIcon name={icon} className="w-3.5 h-3.5" />
    </button>
  )
}

// Fallback Node for unknown types
function FallbackNode({ data, selected }: { data: GenericNodeData; selected: boolean }) {
  return (
    <>
      <Handle type="target" position={Position.Left} className="!w-2 !h-2 !bg-gray-400" />
      <div className={cn(
        "px-3 py-2 rounded-lg border-2 border-dashed border-gray-400",
        "bg-canvas-elevated",
        selected && "ring-2 ring-offset-2 ring-gray-400"
      )}>
        <div className="flex items-center gap-2">
          <LucideIcons.HelpCircle className="w-4 h-4 text-gray-400" />
          <span className="text-sm text-gray-500">Unknown: {data.typeId || (data as any).type}</span>
        </div>
      </div>
      <Handle type="source" position={Position.Right} className="!w-2 !h-2 !bg-gray-400" />
    </>
  )
}

