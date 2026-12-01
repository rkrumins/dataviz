/**
 * The new Graph canvas (preview, `graphExplorerEnabled`).
 *
 * The board starts from the top level and opens each entity in place: what it holds is drawn
 * inside it (Nested) or hung below it on lines (Tree), a window at a time, its first page fetched
 * when it opens (or ahead of the click, while the pointer rests on its chevron). Laying out is
 * synchronous and deterministic: opening one container moves only what comes after it, and zooming
 * changes only how much each card says.
 *
 * Data flow: the canvas store (what is loaded) + the explorer store (what the reader opened) →
 * the visible tree → the layout → React Flow nodes. The board never writes the canvas store's
 * nodes: it holds what is loaded, for every drawer and panel to read.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { MiniMap, type Edge, type NodeMouseHandler, type ReactFlowInstance } from '@xyflow/react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { isApplePlatform } from '@/lib/platform'
import { childrenOf, containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { generateColorFromType } from '@/lib/type-visuals'
import { useGraphHydration } from '@/hooks/useGraphHydration'
import { useRevealNode } from '@/hooks/useRevealNode'
import { useCanvasInteractions } from '@/hooks/useCanvasInteractions'
import { useCanvasKeyboard } from '@/hooks/useCanvasKeyboard'
import {
  useViewContainmentEdgeTypes, useViewEntityTypeHierarchyMap, useViewEntityTypes, useViewSchemaIsReady,
} from '@/hooks/useViewSchema'
import { useGraphProvider } from '@/providers/GraphProviderContext'
import { useCanvasStore } from '@/store/canvas'
import { useCanvasReveal } from '@/store/canvasReveal'
import { EXPLORER_TOP_LEVEL_PAGE, useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useActiveView } from '@/store/schema'
import { useCanvasEditGate } from '@/features/versioning/canvas/useDraftSave'
import { useAppNotifications } from '@/components/ui/notifications'
import { EntityDrawer } from '@/components/panels/entity/EntityDrawer'
import { CanvasToolRow } from '../CanvasToolRow'
import { CanvasContextMenu, type ContextMenuAction } from '../CanvasContextMenu'
import { CanvasDisplayMenu } from '../context-view/header/DisplayMenu'
import { useExpandBelow } from '../context-view/useExpandBelow'
import { BuilderEmptyState } from '../create/BuilderEmptyState'
import { BoardActionsContext, BoardTokensContext, type BoardActions } from './boardContext'
import { BoardLead } from './chrome/BoardLead'
import { GraphBoard } from './GraphBoard'
import { reducedMotion, TWEEN_MS } from './motion'
import { layoutBoard, newLayoutCache, type Box } from './layout/board'
import { boardTokens } from './layout/tokens'
import { buildVisibleTree } from './model/visibleModel'
import { createExplorerStore, ExplorerStoreContext, WINDOW, useExplorer, useExplorerApi } from './state/explorerStore'
import { NODE_TYPE, newFlowCache, toFlowNodes, toStructureEdges, type BoardNode } from './toFlow'

export function GraphExplorerCanvas({ className }: { className?: string }) {
  const viewId = useActiveView()?.id ?? 'none'
  // One board per view: the router does not remount between two Graph views.
  return <ExplorerHost key={viewId} className={className} />
}

function ExplorerHost({ className }: { className?: string }) {
  const [store] = useState(() => createExplorerStore())
  return (
    <ExplorerStoreContext.Provider value={store}>
      <ExplorerCanvas className={className} />
    </ExplorerStoreContext.Provider>
  )
}

const EMPTY_SET: ReadonlySet<string> = new Set()

function ExplorerCanvas({ className }: { className?: string }) {
  const isSchemaReady = useViewSchemaIsReady()
  const activeView = useActiveView()
  const provider = useGraphProvider()
  const { notify } = useAppNotifications()
  const explorer = useExplorerApi()
  const arrangement = useExplorer((s) => s.arrangement)
  const direction = useExplorer((s) => s.directions[s.arrangement])
  const expanded = useExplorer((s) => s.expanded)
  const windows = useExplorer((s) => s.windows)
  const scope = useExplorer((s) => s.scope)

  // ── What is loaded ──────────────────────────────────────────────
  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  const childPaging = useCanvasStore((s) => s.childPaging)
  const hydrationPhase = useCanvasStore((s) => s.hydrationPhase)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const clearSelection = useCanvasStore((s) => s.clearSelection)
  const containmentTypes = useViewContainmentEdgeTypes()
  const hierarchy = useViewEntityTypeHierarchyMap()
  const entityTypes = useViewEntityTypes()
  const hydration = useGraphHydration()
  const { loadChildren, loadChildrenBatch, cancelChildLoad, loadingNodes, failedNodes, exhaustedParents } = hydration
  const feed = useExplorerTopLevelFeed()

  const nodeIndex = useMemo(() => nodeIndexOf(nodes), [nodes])
  const containment = useMemo(() => containmentIndexOf(edges, containmentTypes), [edges, containmentTypes])
  const canContain = useCallback((t: string) => hierarchy[t]?.canContain ?? [], [hierarchy])
  const pagerHasMore = useCallback((id: string) => {
    if (exhaustedParents.has(id)) return false
    return childPaging[id]?.hasMore
  }, [exhaustedParents, childPaging])

  // ── What the board shows ───────────────────────────────────────
  const topLevelCount = useMemo(() => {
    let n = 0
    for (const node of nodes) if (!containment.parentEdgeOf.has(node.id)) n++
    return n
  }, [nodes, containment])
  const hasTopMore = feed.viewId === activeView?.id && feed.hasMore
  const topHidden = feed.total != null ? Math.max(0, feed.total - topLevelCount) || null : null
  const topMore = useMemo(() => (hasTopMore ? { hidden: topHidden } : undefined), [hasTopMore, topHidden])
  const scopeRootId = scope.length > 0 ? scope[scope.length - 1] : null
  const visible = useMemo(() => buildVisibleTree({
    nodes, nodeIndex, containment, expanded, windows,
    loading: loadingNodes ?? EMPTY_SET, failed: failedNodes ?? EMPTY_SET, pagerHasMore,
    scopeRootId, canContain, frameWindow: WINDOW.frame, rowsWindow: WINDOW.rows, topMore,
  }), [nodes, nodeIndex, containment, expanded, windows, loadingNodes, failedNodes, pagerHasMore, scopeRootId, canContain, topMore])

  const density = usePreferencesStore((s) => s.canvasDensity) ?? 'comfortable'
  const persona = usePersonaMode()
  const showIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const showMinimap = usePreferencesStore((s) => s.showMinimap)
  const showGrid = usePreferencesStore((s) => s.showGrid)
  const tokens = useMemo(() => boardTokens(density, { idLine: persona === 'technical' && showIds }), [density, persona, showIds])

  const [layoutCache] = useState(newLayoutCache)
  const layout = useMemo(
    () => layoutBoard(arrangement, { tree: visible, tokens, direction, cache: arrangement === 'nested' ? layoutCache : undefined }),
    [arrangement, visible, tokens, direction, layoutCache])
  // For the harness's budgets (scripts/graph-shot.mjs): how long the last layout took.
  useEffect(() => {
    if (import.meta.env.DEV) (window as unknown as { __gxLayoutMs?: number }).__gxLayoutMs = layout.elapsedMs
  }, [layout])

  const [flowCache] = useState(newFlowCache)
  const flowNodes = useMemo(() => toFlowNodes(visible, layout, arrangement, direction, flowCache), [visible, layout, arrangement, direction, flowCache])
  const flowEdges = useMemo<Edge[]>(() => toStructureEdges(visible, arrangement, flowCache), [visible, arrangement, flowCache])

  // What handlers read: always the latest, never a re-created callback.
  const latest = useRef({ visible, layout, containment, nodeIndex, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad })
  useLayoutEffect(() => {
    latest.current = { visible, layout, containment, nodeIndex, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad }
  })

  // ── The camera ─────────────────────────────────────────────────
  const [rf, setRf] = useState<ReactFlowInstance<BoardNode, Edge> | null>(null)
  // Opening or closing a card keeps it still on screen: the camera follows it by however far the
  // layout moved it, in the same glide.
  const anchor = useRef<{ id: string; before: Box } | null>(null)
  useLayoutEffect(() => {
    const a = anchor.current
    if (!a || !rf) return
    anchor.current = null
    const after = layout.absolute.get(a.id)
    if (!after) return
    const dx = after.x - a.before.x
    const dy = after.y - a.before.y
    if (dx === 0 && dy === 0) return
    const vp = rf.getViewport()
    void rf.setViewport({ x: vp.x - dx * vp.zoom, y: vp.y - dy * vp.zoom, zoom: vp.zoom }, { duration: reducedMotion() ? 0 : TWEEN_MS })
  }, [layout, rf])
  // The first board of a view is framed once; after that the camera moves only when asked.
  const framed = useRef(false)
  useEffect(() => {
    if (framed.current || !rf || flowNodes.length === 0) return
    framed.current = true
    requestAnimationFrame(() => { void rf.fitView({ padding: 0.12, maxZoom: 1.1 }) })
  }, [rf, flowNodes.length])

  // ── Actions ────────────────────────────────────────────────────
  const loadMoreTopLevel = useCallback(async () => {
    const f = useExplorerTopLevelFeed.getState()
    if (f.loading || !f.hasMore || !provider) return
    f.set({ loading: true })
    try {
      const page = await provider.getTopLevelNodes({ cursor: f.cursor, limit: EXPLORER_TOP_LEVEL_PAGE, includeChildCount: true })
      useCanvasStore.getState().addGraph(page.nodes.map((n) => toCanvasNode(n)), [])
      useExplorerTopLevelFeed.getState().set({ cursor: page.nextCursor ?? null, hasMore: page.hasMore && page.nextCursor != null, loading: false })
    } catch {
      useExplorerTopLevelFeed.getState().set({ loading: false })
      notify('error', 'Couldn’t load more top-level entities. Try again in a moment.')
    }
  }, [provider, notify])

  const actions = useMemo<BoardActions>(() => ({
    toggle: (id) => {
      const L = latest.current
      const before = L.layout.absolute.get(id)
      if (before) anchor.current = { id, before }
      const open = explorer.getState().toggle(id)
      if (open) {
        if (childrenOf(L.containment, id).length === 0) void L.loadChildren(id)
      } else {
        L.cancelChildLoad(id)
      }
    },
    showMore: (ownerId) => {
      if (ownerId == null) { void loadMoreTopLevel(); return }
      const L = latest.current
      const item = L.visible.items.get(ownerId)
      const display = item?.kind === 'entity' && item.display === 'rows' ? 'rows' : 'frame'
      const loaded = childrenOf(L.containment, ownerId).length
      const next = explorer.getState().showMore(ownerId, display, loaded)
      if (next > loaded && L.pagerHasMore(ownerId) !== false) void L.loadChildren(ownerId)
    },
    openDetails: (id) => {
      useCanvasStore.getState().selectNode(id)
      useCanvasStore.getState().openNodeDrawer(id)
    },
    retry: (id) => { void latest.current.loadChildren(id) },
    prefetch: (id) => {
      const L = latest.current
      if (L.loadingNodes.size > 0 || childrenOf(L.containment, id).length > 0) return
      void L.loadChildren(id)
    },
  }), [explorer, loadMoreTopLevel])

  // ── Reveal: open the path to an entity, then frame and pulse it ──
  const parentMap = useMemo(() => {
    const m = new Map<string, string>()
    for (const [child, edge] of containment.parentEdgeOf) m.set(child, edge.source)
    return m
  }, [containment])
  const setExpandedNodes = useCallback((next: Set<string> | ((prev: Set<string>) => Set<string>)) => {
    const cur = new Set(explorer.getState().expanded)
    explorer.getState().setExpanded(typeof next === 'function' ? next(cur) : next)
  }, [explorer])
  const reveal = useRevealNode({
    parentMap,
    setExpandedNodes,
    loadChildren,
    provider,
    focus: (id) => {
      if (!rf) return
      const L = latest.current
      const item = L.visible.items.get(id)
      const target = item?.kind === 'row' ? item.parentId : id
      const box = L.layout.absolute.get(target)
      if (!box) return
      void rf.setCenter(box.x + box.w / 2, box.y + Math.min(box.h, 120) / 2, { zoom: Math.max(rf.getZoom(), 0.85), duration: reducedMotion() ? 0 : 400 })
      useCanvasStore.getState().pulseNode(id)
    },
  })
  useCanvasReveal(reveal)

  // ── Open levels ────────────────────────────────────────────────
  const expandBelow = useExpandBelow({
    expanded,
    childrenOf: (id) => childrenOf(containment, id),
    isContainer: (id) => {
      const item = visible.items.get(id)
      return item?.kind === 'entity' ? item.isContainer : false
    },
    open: (ids) => explorer.getState().open(ids),
    parentOf: (id) => parentMap.get(id),
    loadFirstPages: (ids) => loadChildrenBatch(ids),
    cancelLoad: cancelChildLoad,
    loading: loadingNodes ?? EMPTY_SET,
    loadedCount: () => useCanvasStore.getState().nodes.length,
    labelOf: (id) => String(nodeIndex.get(id)?.data?.label ?? id),
  })
  const rootEntities = useMemo(() => visible.roots.filter((id) => visible.items.get(id)?.kind === 'entity'), [visible])

  // ── Selection, menus, keys ─────────────────────────────────────
  const [multiSelectArmed, setMultiSelectArmed] = useState(false)
  const { canEditGraph } = useCanvasEditGate()
  const interactions = useCanvasInteractions({
    selectableIds: () => (rf?.getNodes() ?? []).filter((n) => n.type === NODE_TYPE.entity).map((n) => n.id),
  })
  // Keys that change data do nothing where the canvas takes no edits (Published, no edit mode).
  const noop = useCallback(() => {}, [])
  useCanvasKeyboard({
    enabled: true,
    handlers: canEditGraph
      ? interactions.keyboardHandlers
      : { ...interactions.keyboardHandlers, onDelete: noop, onDuplicate: noop, onDuplicateWithOptions: noop },
  })

  const onNodeClick: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    // A Mac Ctrl-click is the secondary click: the context menu answers it.
    if (isApplePlatform() && event.ctrlKey && !event.metaKey) return
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    selectNode(id, multiSelectArmed || event.metaKey || event.ctrlKey || event.shiftKey)
  }, [selectNode, multiSelectArmed])

  const onNodeDoubleClick: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity || node.data.kind !== 'entity') return
    // A frame opens and closes from its header; a double-click in its body is a click on what is
    // inside, or on nothing.
    if (node.data.entity.display === 'frame' && node.data.arrangement === 'nested'
      && !(event.target as HTMLElement).closest('.gx-frame__header')) return
    if (node.data.entity.isContainer) actions.toggle(node.id)
  }, [actions])

  const onNodeContextMenu: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    event.preventDefault()
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    interactions.openContextMenu(event as unknown as React.MouseEvent, { type: 'node', id, data: nodeIndex.get(id)?.data })
  }, [interactions, nodeIndex])

  const menuTarget = interactions.state.contextMenu.target
  const menuActions = useMemo<ContextMenuAction[]>(() => {
    if (menuTarget?.type !== 'node') return []
    const item = visible.items.get(menuTarget.id)
    if (item?.kind !== 'entity' || !item.isContainer) return []
    const close = interactions.closeContextMenu
    return [
      item.expanded
        ? { id: 'gx-close', label: 'Close', icon: 'ChevronsUp', onClick: () => { close(); actions.toggle(item.id) } }
        : { id: 'gx-open', label: 'Open', icon: 'ChevronsDown', onClick: () => { close(); actions.toggle(item.id) } },
      { id: 'gx-open-level', label: 'Open the next level inside', icon: 'ListTree', onClick: () => { close(); expandBelow.expand([item.id], false) } },
      { id: 'gx-open-all', label: 'Open every level inside', icon: 'ArrowDownToLine', onClick: () => { close(); expandBelow.expand([item.id], true) }, dividerAfter: true },
    ]
  }, [menuTarget, visible, interactions.closeContextMenu, actions, expandBelow])

  // ── Minimap colours ────────────────────────────────────────────
  const colorOf = useMemo(() => {
    const byType = new Map(entityTypes.map((et) => [et.id, et.visual?.color]))
    return (n: BoardNode) => {
      if (n.data.kind !== 'entity') return 'rgb(148 163 184 / 0.5)'
      const type = String(nodeIndex.get(n.id)?.data?.type ?? '')
      return byType.get(type) ?? generateColorFromType(type)
    }
  }, [entityTypes, nodeIndex])

  if (!isSchemaReady) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-canvas">
        <span className="flex items-center gap-3 text-sm text-ink-muted">
          <Loader2 className="w-5 h-5 animate-spin text-accent-lineage" /> Loading the semantic layer…
        </span>
      </div>
    )
  }

  const isEmpty = nodes.length === 0 && hydrationPhase === 'complete'
  return (
    <div className={cn('w-full h-full relative flex flex-col', className)}>
      <CanvasToolRow
        lead={(
          <BoardLead
            arrangement={arrangement}
            onArrangement={(a) => explorer.getState().setArrangement(a)}
            onOpenLevel={() => expandBelow.expand(rootEntities, false)}
            onCloseAll={() => {
              expandBelow.cancel()
              for (const id of expanded) cancelChildLoad(id)
              explorer.getState().closeAll()
            }}
            canOpen={rootEntities.length > 0}
            canClose={expanded.size > 0}
            busy={expandBelow.running}
          />
        )}
        search={null}
        display={(
          <CanvasDisplayMenu
            zoom={rf ? {
              onZoomIn: () => void rf.zoomIn({ duration: 200 }),
              onZoomOut: () => void rf.zoomOut({ duration: 200 }),
              onFit: () => void rf.fitView({ padding: 0.12, duration: 300 }),
            } : undefined}
            mapAndGrid
          />
        )}
        traceActive={false}
        onStartTrace={() => notify('info', 'Trace isn’t on the new Graph canvas yet — open the Focus Lens on the entity instead.')}
        onExitTrace={() => {}}
        multiSelectArmed={multiSelectArmed}
        onToggleMultiSelect={() => setMultiSelectArmed((v) => !v)}
        propertyManagerOpen={false}
        onRevealOnCanvas={(id) => void reveal(id)}
      />
      <div className="flex-1 min-h-0 flex">
        <div className="relative flex-1 min-w-0">
          <BoardTokensContext.Provider value={tokens}>
            <BoardActionsContext.Provider value={actions}>
              <GraphBoard
                nodes={flowNodes}
                edges={flowEdges}
                onInit={setRf}
                onNodeClick={onNodeClick}
                onNodeDoubleClick={onNodeDoubleClick}
                onNodeContextMenu={onNodeContextMenu}
                onPaneClick={clearSelection}
                showGrid={showGrid}
              >
                {showMinimap && (
                  <MiniMap<BoardNode>
                    pannable
                    zoomable
                    nodeColor={colorOf}
                    nodeStrokeWidth={0}
                    className={cn('glass-panel-subtle !rounded-xl !overflow-hidden', '!bottom-4 !right-4', '[--xy-minimap-mask-background-color:rgb(0_0_0/0.1)]')}
                  />
                )}
              </GraphBoard>
            </BoardActionsContext.Provider>
          </BoardTokensContext.Provider>
          {isEmpty && <BuilderEmptyState />}
        </div>
        <EntityDrawer canEdit={canEditGraph} onFocusNode={(id) => reveal(id)} />
      </div>
      <CanvasContextMenu
        isOpen={interactions.state.contextMenu.isOpen}
        position={interactions.state.contextMenu.position}
        target={interactions.state.contextMenu.target}
        onClose={interactions.closeContextMenu}
        onEditNode={interactions.editNode}
        onCopyUrn={interactions.copyUrn}
        expandActions={menuActions}
        viewOnly={!canEditGraph}
      />
    </div>
  )
}

export default GraphExplorerCanvas
