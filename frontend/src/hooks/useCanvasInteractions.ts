/**
 * useCanvasInteractions - Unified canvas interaction management
 * 
 * Combines context menu, keyboard shortcuts, inline editing, and quick create
 * into a single cohesive hook for consistent UX across all canvas views.
 */

import { useState, useCallback } from 'react'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { topmostOf } from './planDuplicate'
import { useGraphProvider } from '@/providers/GraphProviderContext'
import { useStagedChangesStore, type StagedChange } from '@/store/stagedChangesStore'
import { stageNodeEdit } from '@/features/versioning/model/stageNodeEdit'
import { writeBusinessLabel } from '@/lib/nodeFields'
import { useBranchStore } from '@/store/branchStore'
import { useAppNotifications } from '@/components/ui/notifications'
import { getDeleteImpact, type DeleteImpact } from '@/services/versioningApiService'
import { mapWithConcurrency } from '@/lib/concurrency'
import { connectedEdgeTypes, validateDrawnEdge } from '@/services/ontologyPreflightService'
import { judgePairs, type LinkPair, type PairVerdict } from '@/lib/bulkLinks'
import type { EntityTypeSchema, RelationshipTypeSchema } from '@/types/schema'
import { stagedIndexOf } from '@/store/stagedIndex'
import { pickRelationship } from './useRelationshipRecord'

/** What a relationship holds that its canvas line doesn't carry — kept by its reversal. */
export interface HeldByEdge {
    properties?: Record<string, unknown>
    confidence?: number
}

/** The ontology a batch of links is judged by. */
export interface LinkOntology {
    relationshipTypes: RelationshipTypeSchema[]
    containmentEdgeTypes: string[]
    entityTypes: EntityTypeSchema[]
}
import { generateId } from '@/lib/utils'
import { endLabelOf } from '@/lib/endLabel'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import type { ContextMenuTarget } from '@/components/canvas/CanvasContextMenu'

// ============================================
// Types
// ============================================

export interface CanvasInteractionState {
    // Context Menu
    contextMenu: {
        isOpen: boolean
        position: { x: number; y: number }
        target: ContextMenuTarget | null
    }
    // Inline Editing
    inlineEdit: {
        nodeId: string | null
        value: string
        position: { x: number; y: number }
        /** The name being edited — the one the row shows. */
        field: 'label' | 'businessLabel'
    }
    // Command Palette
    commandPalette: {
        isOpen: boolean
    }
    // Clipboard
    clipboard: {
        nodeIds: string[]
        hasContent: boolean
    }
}

export interface UseCanvasInteractionsOptions {
    /** Callback when a node is created */
    onNodeCreated?: (nodeId: string, urn: string) => void
    /** Callback when a node is deleted */
    onNodeDeleted?: (nodeId: string) => void
    /** Callback when a node is duplicated */
    onNodeDuplicated?: (originalId: string, newId: string) => void
    /** Recreate a node's entire subtree as freshly-staged copies (see useDuplicateSubtree).
     *  Injected by the canvas, which owns stageEntity/loadChildren/childMap access. */
    duplicateSubtree?: (nodeId: string) => Promise<string | null>
    /** Callback when an edge is deleted */
    onEdgeDeleted?: (edgeId: string) => void
    /** Callback when inline edit is saved */
    onInlineEditSave?: (nodeId: string, newLabel: string) => void
    /** Available layers for move-to-layer action */
    layers?: Array<{ id: string; name: string; color: string }>
    /** Callback when node is moved to layer */
    onMoveToLayer?: (nodeId: string, layerId: string) => void
    /** Callback to trace a node */
    onTraceNode?: (nodeId: string) => void
    /** Callback to close the edge detail panel (ESC cascade). Should return true if it handled the close. */
    onCloseEdgePanel?: () => boolean
    /** Callback to close the entity drawer (ESC cascade). Should return true if it handled the close. */
    onCloseEntityDrawer?: () => boolean
    /** Callback to exit an active trace (ESC cascade). Should return true if it handled the exit. */
    onExitTrace?: () => boolean
    /** ESC with nothing open and nothing selected: put away a search still shaping the canvas.
     *  Should return true if there was one to clear. */
    onClearSearch?: () => boolean
    /** Arm edge connect-mode from the currently selected node (e.g. 'C' key). */
    onConnectMode?: (sourceNodeId: string) => void
    /** 'C' with no single node selected: turn the Connect tool on or off. */
    onConnectTool?: () => void
    /** ⇧⌘D on one selected entity: open Duplicate… for it. */
    onDuplicateWithOptions?: (nodeId: string) => void
    /** What ⌘A selects: the entities the canvas shows. Absent, every entity it holds. */
    selectableIds?: () => readonly string[]
    /** N: where to add. Absent, the builder opens at the top level. */
    onCreate?: () => void
}

export interface UseCanvasInteractionsResult {
    // State
    state: CanvasInteractionState
    
    // Context Menu Actions
    openContextMenu: (e: React.MouseEvent, target: ContextMenuTarget) => void
    closeContextMenu: () => void
    
    // Inline Edit Actions
    startInlineEdit: (nodeId: string, value: string, position: { x: number; y: number }, field?: 'label' | 'businessLabel') => void
    saveInlineEdit: (nodeId: string, newValue: string) => void
    cancelInlineEdit: () => void
    
    // Command Palette Actions
    openCommandPalette: () => void
    closeCommandPalette: () => void
    
    // Node CRUD Actions
    editNode: (nodeId: string) => void
    duplicateNode: (nodeId: string) => void
    deleteNode: (nodeId: string) => void
    /** Stage the deletes of these entities at once, one alone too — each with its impact when given
     *  (already read), else read after. Returns the staged changes' ids. */
    stageDeletes: (nodeIds: readonly string[], impacts?: ReadonlyMap<string, DeleteImpact>) => string[]
    createChild: (parentId: string) => void
    copyUrn: (nodeId: string) => void

    // Edge CRUD Actions
    editEdge: (edgeId: string) => void
    deleteEdge: (edgeId: string) => void
    /** Stage the edge pointing the other way — saved as a new relationship, with what this one
     *  holds (`held`, as the drawer read it; read here when not given). */
    reverseEdge: (edgeId: string, held?: HeldByEdge) => Promise<void>
    /** Stage a new RAW edge between two nodes (optimistic + create_edge change). Returns the temp
     *  edge id, or `null` when the ontology gate rejects it (invalid type/endpoints or duplicate). */
    stageEdgeCreate: (sourceUrn: string, targetUrn: string, edgeType: string) => string | null
    /** Stage many RAW edges of one type at once — each pair through the same gate as
     *  `stageEdgeCreate`, then one canvas update and one staged batch. Pairs the gate
     *  rejects come back with their reasons; nothing is notified. */
    stageEdgeCreateMany: (pairs: readonly LinkPair[], edgeType: string, ontology?: LinkOntology) => { staged: number; rejected: PairVerdict[] }
    
    // Canvas Actions
    selectAll: () => void
    deleteSelected: () => void
    duplicateSelected: () => void
    copySelectedUrns: () => void
    
    // Keyboard handler props
    keyboardHandlers: {
        onDelete: () => void
        onDuplicate: () => void
        onDuplicateWithOptions: () => void
        onSelectAll: () => void
        onCopy: () => void
        onEdit: () => void
        onCancel: () => void
        onTrace: () => void
        onCreate: () => void
        onConnectMode: () => void
        onCommandPalette: () => void
    }
}

// ============================================
// Hook Implementation
// ============================================

/** A RAW lineage edge as staged: the optimistic canvas edge, and its
 *  `create_edge` change (without the id and timestamp the store assigns).
 *  Shared by the single and the bulk staging paths so both stage exactly the
 *  same thing. */
function edgeCreateChange(sourceUrn: string, targetUrn: string, edgeType: string) {
    const tempId = generateId('staged-edge')
    const optimistic = {
        id: tempId,
        source: sourceUrn,
        target: targetUrn,
        type: 'lineage' as const,
        // Unsaved, like a containment create: a collapse has no way to read it back, so it keeps
        // it, and the save's reconcile redraws it under its real id (clearing the flag).
        data: { edgeType, relationship: edgeType.toLowerCase(), isPending: 'create' as const },
    }
    const change: Omit<StagedChange, 'id' | 'timestamp'> = {
        type: 'create_edge',
        targetId: tempId,
        // `source`/`target` are canvas node ids (== urns == backend entity_ids).
        after: { edgeType, source: sourceUrn, target: targetUrn },
        summary: `Create ${edgeType} edge ${endLabelOf(sourceUrn)} → ${endLabelOf(targetUrn)}`,
        // Main-mode parity: applyAll runs this to persist the edge via the
        // provider. In DRAFT mode this hook is never called — saveStagedChangesToDraft
        // routes create_edge through /graph/changes (stagedChangesToOps). Either way
        // a temp endpoint (edge between two new nodes) resolves to its real id.
        apply: async ({ provider, resolveTempId }) => {
            if (!provider) return // local-only (no backend) — accept optimistically
            const src = resolveTempId(sourceUrn) ?? sourceUrn
            const tgt = resolveTempId(targetUrn) ?? targetUrn
            const res = await provider.createEdge({ sourceUrn: src, targetUrn: tgt, edgeType })
            if (!res.success) throw new Error(res.error || 'Failed to create edge')
        },
        discard: () => useCanvasStore.getState().removeEdge(tempId),
        // Redo stages the change again; this draws its line again.
        reapply: () => useCanvasStore.getState().addEdges([optimistic]),
    }
    return { optimistic, change }
}


/** Delete-impact previews read at once when several entities are deleted together. */
const DELETE_IMPACT_CONCURRENCY = 6

/** What a delete takes with it, as the delete-impact preview says. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Cascade = { nodes: any[]; edges: any[]; nodeTotal: number; edgeTotal: number; descUrns: string[] }

const labelOf = (node: LineageNode) => (node.data?.label as string) ?? node.id

/** A delete-impact read of `urn`, as its delete carries it. */
const cascadeOf = (urn: string, impact: DeleteImpact): Cascade => ({
    nodes: impact.nodes, edges: impact.edges, nodeTotal: impact.nodeTotal, edgeTotal: impact.edgeTotal,
    descUrns: impact.nodes.map(n => String(n.urn ?? n.entityId ?? '')).filter(id => id && id !== urn),
})

function deleteSummary(label: string, cascade?: Cascade): string {
    const more = cascade && (cascade.nodeTotal > 1 || cascade.edgeTotal > 0)
    return more
        ? `Delete '${label}' — also removes ${cascade!.nodeTotal - 1} contained `
          + `${cascade!.nodeTotal === 2 ? 'entity' : 'entities'}, `
          + `${cascade!.edgeTotal} relationship${cascade!.edgeTotal === 1 ? '' : 's'}`
        : `Delete '${label}'`
}

/** The staged delete of `node`. Its hooks read the cascade from `holder`, so one filled in after
 *  staging (several deleted at once) is what Undo and Redo restore and mark. */
function stagedDeleteOf(node: LineageNode, holder: { cascade?: Cascade }): Omit<StagedChange, 'id' | 'timestamp'> {
    const nodeId = node.id
    const cascade = holder.cascade
    return {
        type: 'delete_entity',
        targetId: nodeId,
        targetUrn: (node.data?.urn as string) ?? nodeId,
        // `cascade` carries the full impact preview so the staged-changes review can
        // itemise exactly what will be removed (CascadeImpactList).
        before: {
            node: { ...node },
            cascade: cascade
                ? { nodes: cascade.nodes, edges: cascade.edges, nodeTotal: cascade.nodeTotal, edgeTotal: cascade.edgeTotal }
                : undefined,
        },
        after: null,
        summary: deleteSummary(labelOf(node), cascade),
        apply: async () => {
            useCanvasStore.getState().removeNode(nodeId)
        },
        discard: () => {
            useCanvasStore.getState().updateNode(nodeId, { isPending: undefined })
            holder.cascade?.descUrns.forEach(id => useCanvasStore.getState().updateNode(id, { isPending: undefined }))
        },
        // Redo marks it (and what it takes with it) for deletion again.
        reapply: () => {
            useCanvasStore.getState().updateNode(nodeId, { isPending: 'delete' })
            holder.cascade?.descUrns.forEach(id => useCanvasStore.getState().updateNode(id, { isPending: 'delete' }))
        },
    }
}

export function useCanvasInteractions(
    options: UseCanvasInteractionsOptions = {}
): UseCanvasInteractionsResult {
    const {
        onNodeCreated,
        onNodeDeleted,
        onNodeDuplicated,
        duplicateSubtree,
        onInlineEditSave,
        onEdgeDeleted,
        onTraceNode,
        onCloseEdgePanel,
        onCloseEntityDrawer,
        onExitTrace,
        onClearSearch,
        onConnectMode,
        onConnectTool,
        onDuplicateWithOptions,
        selectableIds,
        onCreate,
    } = options
    
    const provider = useGraphProvider()
    const { notify } = useAppNotifications()
    // Actions only — the nodes and the selection are read when a handler runs, so the canvas
    // hosting this hook is not re-rendered by every store write.
    const selectNode = useCanvasStore((s) => s.selectNode)
    const clearSelection = useCanvasStore((s) => s.clearSelection)
    
    // State
    const [contextMenu, setContextMenu] = useState<CanvasInteractionState['contextMenu']>({
        isOpen: false,
        position: { x: 0, y: 0 },
        target: null,
    })
    
    const [inlineEdit, setInlineEdit] = useState<CanvasInteractionState['inlineEdit']>({
        nodeId: null,
        value: '',
        position: { x: 0, y: 0 },
        field: 'label',
    })
    
    const [commandPalette, setCommandPalette] = useState<CanvasInteractionState['commandPalette']>({
        isOpen: false,
    })
    
    const [clipboard, setClipboard] = useState<CanvasInteractionState['clipboard']>({
        nodeIds: [],
        hasContent: false,
    })
    
    // ===================
    // Context Menu
    // ===================
    
    const openContextMenu = useCallback((e: React.MouseEvent, target: ContextMenuTarget) => {
        e.preventDefault()
        e.stopPropagation()
        setContextMenu({
            isOpen: true,
            position: { x: e.clientX, y: e.clientY },
            target,
        })
    }, [])
    
    const closeContextMenu = useCallback(() => {
        setContextMenu(prev => ({ ...prev, isOpen: false }))
    }, [])
    
    // ===================
    // Inline Edit
    // ===================
    
    const startInlineEdit = useCallback((nodeId: string, value: string, position: { x: number; y: number }, field: 'label' | 'businessLabel' = 'label') => {
        setInlineEdit({ nodeId, value, position, field })
    }, [])
    
    const saveInlineEdit = useCallback((nodeId: string, newValue: string) => {
        const node = useCanvasStore.getState().nodes.find(n => n.id === nodeId)
        const field = inlineEdit.field
        const previous = node?.data?.[field] ?? ''
        setInlineEdit({ nodeId: null, value: '', position: { x: 0, y: 0 }, field: 'label' })
        if (!node || previous === newValue) return
        // One staged edit per node: a rename after a drawer edit (or before one) joins it,
        // keeping the node as first read as the diff base and the discard target. A business
        // label is written as the drawer writes it, into the node's properties too.
        stageNodeEdit(nodeId, node.data, field === 'businessLabel'
            ? writeBusinessLabel(node.data, newValue) as LineageNode['data']
            : { ...node.data, label: newValue })
        onInlineEditSave?.(nodeId, newValue)
    }, [onInlineEditSave, inlineEdit.field])
    
    const cancelInlineEdit = useCallback(() => {
        setInlineEdit({ nodeId: null, value: '', position: { x: 0, y: 0 }, field: 'label' })
    }, [])
    
    // ===================
    // Command Palette
    // ===================
    
    const openCommandPalette = useCallback(() => {
        setCommandPalette({ isOpen: true })
    }, [])
    
    const closeCommandPalette = useCallback(() => {
        setCommandPalette({ isOpen: false })
    }, [])
    
    // ===================
    // Node CRUD
    // ===================
    
    const editNode = useCallback((nodeId: string) => {
        // View & Edit — and Enter on the selected entity — asks for the
        // entity's details: select it, unless it is the selection already (a
        // second select would toggle it off), and open them, whatever this
        // view does on a plain click. The drawer has its own edit toggle.
        const { selectedNodeIds, openNodeDrawer } = useCanvasStore.getState()
        if (!(selectedNodeIds.length === 1 && selectedNodeIds[0] === nodeId)) selectNode(nodeId)
        openNodeDrawer(nodeId)
        closeContextMenu()
    }, [selectNode, closeContextMenu])
    
    const duplicateNode = useCallback(async (nodeId: string) => {
        if (!duplicateSubtree) return
        const newUrn = await duplicateSubtree(nodeId)
        if (!newUrn) return
        selectNode(newUrn)
        onNodeDuplicated?.(nodeId, newUrn)
    }, [duplicateSubtree, selectNode, onNodeDuplicated])
    
    const deleteNode = useCallback((nodeId: string) => {
        const node = useCanvasStore.getState().nodes.find(n => n.id === nodeId)
        if (!node) return

        // If the node was itself staged-as-create, deleting it just discards the
        // creation rather than staging a separate delete (otherwise apply tries
        // to delete a never-created entity).
        const stagedChanges = useStagedChangesStore.getState()
        const createChange = stagedChanges.changes.find(
            c => c.type === 'create_entity' && c.targetId === nodeId,
        )
        if (createChange) {
            stagedChanges.discard(createChange.id)
            onNodeDeleted?.(nodeId)
            return
        }

        const urn = (node.data?.urn as string) ?? nodeId
        // Mark visually as pending-delete; actual removal happens on Save.
        useCanvasStore.getState().updateNode(nodeId, { isPending: 'delete' })

        // Stage the (single) root delete. The backend cascades the containment subtree +
        // all incident edges authoritatively; `cascade` (from the delete-impact preview)
        // lets the staged-changes panel showcase exactly what will be removed.
        const stageDelete = (cascade?: Cascade) => {
            stagedChanges.stage(stagedDeleteOf(node, { cascade }))
            onNodeDeleted?.(nodeId)
        }

        // In a draft, fetch the cascade impact on demand (the canvas is lazy-loaded, so only
        // the backend knows the full subtree). Mark the *loaded* descendants pending-delete so
        // the user sees the impact immediately; the staged change carries the full itemised
        // preview for the review panel.
        const bs = useBranchStore.getState()
        if (bs.currentBranchId && bs.graphId && bs.dataSourceId && bs.workspaceId) {
            getDeleteImpact(bs.workspaceId, bs.dataSourceId, bs.currentBranchId, urn)
                .then(impact => {
                    const descUrns = impact.nodes
                        .map(n => String(n.urn ?? n.entityId ?? ''))
                        .filter(id => id && id !== urn)
                    descUrns.forEach(id => useCanvasStore.getState().updateNode(id, { isPending: 'delete' }))
                    stageDelete({
                        nodes: impact.nodes, edges: impact.edges,
                        nodeTotal: impact.nodeTotal, edgeTotal: impact.edgeTotal, descUrns,
                    })
                })
                .catch(() => stageDelete())   // preview unavailable — still stage the root delete
        } else {
            stageDelete()
        }
    }, [onNodeDeleted])
    
    const createChild = useCallback((parentId: string) => {
        const parentNode = useCanvasStore.getState().nodes.find(n => n.id === parentId)
        if (parentNode) {
            useHierarchyBuilderStore.getState().open({ parentUrn: (parentNode.data.urn as string) ?? parentNode.id })
        }
    }, [])
    
    const copyUrn = useCallback(async (nodeId: string) => {
        const node = useCanvasStore.getState().nodes.find(n => n.id === nodeId)
        if (node?.data.urn) {
            await navigator.clipboard.writeText(node.data.urn)
            // Could show a notification here
        }
    }, [])
    
    // ===================
    // Edge CRUD
    // ===================
    
    const editEdge = useCallback((edgeId: string) => {
        // Open edge detail panel or inline editor
        // For now, just select it
        useCanvasStore.getState().selectEdge(edgeId)
    }, [])
    
    const deleteEdge = useCallback((edgeId: string) => {
        const edge = useCanvasStore.getState().edges.find(e => e.id === edgeId)
        if (!edge) return

        const stagedChanges = useStagedChangesStore.getState()
        // If the edge was staged-as-create, deleting just discards the create.
        const createChange = stagedChanges.changes.find(
            c => c.type === 'create_edge' && c.targetId === edgeId,
        )
        if (createChange) {
            stagedChanges.discard(createChange.id)
            onEdgeDeleted?.(edgeId)
            return
        }

        const snapshot = { ...edge }
        useCanvasStore.getState().removeEdge(edgeId)

        stagedChanges.stage({
            type: 'delete_edge',
            targetId: edgeId,
            before: { edge: snapshot },
            after: null,
            summary: `Delete edge ${endLabelOf(edge.source)} → ${endLabelOf(edge.target)}`,
            discard: () => {
                useCanvasStore.getState().addEdges([snapshot])
            },
            reapply: () => {
                useCanvasStore.getState().removeEdge(edgeId)
            },
        })
        onEdgeDeleted?.(edgeId)
    }, [onEdgeDeleted])

    const reverseEdge = useCallback(async (edgeId: string, held?: HeldByEdge) => {
        const edge = useCanvasStore.getState().edges.find(e => e.id === edgeId)
        if (!edge) return

        // Containment defines the hierarchy and is always stored parent→child — reversing it would
        // invert (or duplicate) a parent relationship. Changing an entity's parent goes through
        // "Move to" (ontology-validated, single-parent), never a raw direction flip.
        const containmentEdgeTypes = useSchemaStore.getState().schema?.containmentEdgeTypes ?? []
        const edgeTypeUpper = (edge.data?.edgeType ?? edge.data?.relationship ?? '').toUpperCase()
        if (containmentEdgeTypes.some(c => c.toUpperCase() === edgeTypeUpper)) {
            notify('info', 'Containment can’t be reversed — use “Move to” to change an entity’s parent.')
            return
        }
        // One relationship of a type between two entities each way, as drawing one keeps it: the
        // other way already holding this type, the save would refuse the reversed one.
        if (connectedEdgeTypes(useCanvasStore.getState().edges, edge.target, edge.source).has(edgeTypeUpper)) {
            notify('error', 'These entities are already connected by this relationship.')
            return
        }

        // The reversed one is saved as a new relationship, with what this one holds — which the
        // canvas line doesn't carry: the drawer hands over its own read; from anywhere else it is
        // read here, its staged edit applied. Unread, nothing is reversed rather than lose them.
        if (!held && provider) {
            try {
                const between = await provider.getEdges({ sourceUrns: [edge.source], targetUrns: [edge.target] })
                const record = pickRelationship(between, { id: edge.id, source: edge.source, target: edge.target, edgeType: edgeTypeUpper })
                const staged = record && stagedIndexOf(useStagedChangesStore.getState().changes).edgeEdit.get(record.id)
                held = record ? {
                    properties: (staged?.after as { properties?: Record<string, unknown> } | undefined)?.properties ?? record.properties,
                    confidence: record.confidence,
                } : {}
            } catch {
                notify('error', 'Couldn’t read this relationship, so it wasn’t reversed — its properties would have been lost. Try again.')
                return
            }
            if (!useCanvasStore.getState().edges.some(e => e.id === edgeId)) return
        }

        // A temp id: the save sends the reversed edge as a create, and the server mints its real one.
        const reversedId = generateId('staged-edge')
        const reversed = {
            ...edge,
            id: reversedId,
            source: edge.target,
            target: edge.source,
            // Unsaved, as a drawn link is: a collapse keeps it, the save redraws it under its real id.
            data: { ...edge.data, isPending: 'create' as const },
        }
        useCanvasStore.getState().removeEdge(edgeId)
        useCanvasStore.getState().addEdges([reversed])

        useStagedChangesStore.getState().stage({
            type: 'reverse_edge',
            targetId: reversedId,
            before: { edge: { ...edge } },
            after: {
                edge: reversed,
                ...(held?.properties && Object.keys(held.properties).length > 0 ? { properties: held.properties } : {}),
                ...(typeof held?.confidence === 'number' ? { confidence: held.confidence } : {}),
            },
            summary: `Reverse edge ${endLabelOf(edge.source)} → ${endLabelOf(edge.target)}`,
            discard: () => {
                useCanvasStore.getState().removeEdge(reversedId)
                useCanvasStore.getState().addEdges([{ ...edge }])
            },
            reapply: () => {
                useCanvasStore.getState().removeEdge(edgeId)
                useCanvasStore.getState().addEdges([reversed])
            },
        })
    }, [notify, provider])

    const stageEdgeCreate = useCallback((sourceUrn: string, targetUrn: string, edgeType: string) => {
        // Ontology gate before we stage anything: lineage-only (no hand-drawn containment), valid
        // source/target types, and not a duplicate of an edge already between these two entities.
        const canvas = useCanvasStore.getState()
        const schema = useSchemaStore.getState().schema
        const srcNode = canvas.nodes.find(n => n.id === sourceUrn || (n.data?.urn as string) === sourceUrn)
        const tgtNode = canvas.nodes.find(n => n.id === targetUrn || (n.data?.urn as string) === targetUrn)
        const verdict = validateDrawnEdge({
            sourceType: (srcNode?.data?.type as string) ?? null,
            targetType: (tgtNode?.data?.type as string) ?? null,
            edgeType,
            relationshipTypes: schema?.relationshipTypes ?? [],
            containmentEdgeTypes: schema?.containmentEdgeTypes ?? [],
            existingEdges: canvas.edges,
            sourceId: sourceUrn,
            targetId: targetUrn,
            entityTypes: schema?.entityTypes ?? [],
        })
        if (!verdict.allowed) {
            notify('error', verdict.reason ?? 'That relationship isn’t allowed between these entities.')
            return null
        }

        const { optimistic, change } = edgeCreateChange(sourceUrn, targetUrn, edgeType)
        useCanvasStore.getState().addEdges([optimistic])
        useStagedChangesStore.getState().stage(change)
        return optimistic.id
    }, [notify])

    const stageEdgeCreateMany = useCallback((pairs: readonly LinkPair[], edgeType: string, ontology?: LinkOntology) => {
        // The same gate as one drawn link, pair by pair (bulkLinks.judgePairs
        // runs validateDrawnEdge with the canvas's links indexed by pair) —
        // then ONE canvas update and ONE staged batch, however many links:
        // the canvas re-renders on every store update, and 500 of them would
        // freeze it.
        const canvas = useCanvasStore.getState()
        const schema = useSchemaStore.getState().schema
        const typeById = new Map<string, string>()
        for (const n of canvas.nodes) {
            const type = n.data?.type as string | undefined
            if (!type) continue
            typeById.set(n.id, type)
            const urn = n.data?.urn as string | undefined
            if (urn) typeById.set(urn, type)
        }
        // The ontology the caller previewed the batch with (a view's own data
        // source), so what the preview promised is exactly what is staged;
        // the workspace schema when none is given.
        const verdicts = judgePairs(pairs, edgeType, {
            typeOf: (urn) => typeById.get(urn) ?? null,
            relationshipTypes: ontology?.relationshipTypes ?? schema?.relationshipTypes ?? [],
            containmentEdgeTypes: ontology?.containmentEdgeTypes ?? schema?.containmentEdgeTypes ?? [],
            entityTypes: ontology?.entityTypes ?? schema?.entityTypes ?? [],
            existingEdges: canvas.edges,
        })
        const built = verdicts.filter(v => v.ok).map(v => edgeCreateChange(v.source, v.target, edgeType))
        if (built.length > 0) {
            useCanvasStore.getState().addEdges(built.map(b => b.optimistic))
            const now = Date.now()
            useStagedChangesStore.getState().stageMany(
                built.map(b => ({ ...b.change, id: generateId('staged'), timestamp: now })),
            )
        }
        return { staged: built.length, rejected: verdicts.filter(v => !v.ok) }
    }, [])

    // ===================
    // Canvas Actions
    // ===================
    
    // One write, whatever the count — a write per entity re-rendered the canvas that many times —
    // and only what is on screen when the canvas says what that is.
    const selectAll = useCallback(() => {
        const { nodes, setSelection } = useCanvasStore.getState()
        setSelection([...(selectableIds?.() ?? nodes.map(n => n.id))])
    }, [selectableIds])
    
    // Entities deleted together: staged at once (one write, one Undo step), whatever the count, then
    // what each takes with it is read a few at a time and filled in with one update — not a request
    // per entity all at once, and a write per answer. An impact already read (a dialog that showed
    // it) is carried by its delete from the start, and not read again.
    const stageDeletes = useCallback((nodeIds: readonly string[], impacts?: ReadonlyMap<string, DeleteImpact>): string[] => {
        const canvas = useCanvasStore.getState()
        const byId = new Map(canvas.nodes.map(n => [n.id, n]))
        const store = useStagedChangesStore.getState()
        const createOf = new Map<string, string>()
        for (const c of store.changes) if (c.type === 'create_entity') createOf.set(c.targetId, c.id)
        const discards: string[] = []
        const roots: LineageNode[] = []
        for (const id of nodeIds) {
            const node = byId.get(id)
            if (!node) continue
            const create = createOf.get(id)
            if (create) discards.push(create)
            else roots.push(node)
        }
        if (discards.length) store.discardMany(discards)
        const holders = roots.map((n) => {
            const impact = impacts?.get((n.data?.urn as string) ?? n.id)
            return impact ? { cascade: cascadeOf((n.data?.urn as string) ?? n.id, impact) } : {} as { cascade?: Cascade }
        })
        canvas.updateNodes(new Map(roots.flatMap((n, i) => [n.id, ...(holders[i].cascade?.descUrns ?? [])])
            .map(id => [id, { isPending: 'delete' as const }])))
        const staged: StagedChange[] = roots.map((node, i) => ({ ...stagedDeleteOf(node, holders[i]), id: generateId('staged'), timestamp: Date.now() }))
        useStagedChangesStore.getState().stageMany(staged)
        nodeIds.forEach(id => onNodeDeleted?.(id))

        const unread = staged.map((_, i) => i).filter(i => !holders[i].cascade)
        const bs = useBranchStore.getState()
        if (!(bs.currentBranchId && bs.graphId && bs.dataSourceId && bs.workspaceId) || unread.length === 0) return staged.map(c => c.id)
        const { workspaceId, dataSourceId, currentBranchId } = bs
        void mapWithConcurrency(unread, DELETE_IMPACT_CONCURRENCY, (i) => getDeleteImpact(workspaceId, dataSourceId, currentBranchId, staged[i].targetUrn!))
            .then(results => {
                const marks = new Map<string, { isPending: 'delete' }>()
                const summaries = new Map<string, string>()
                // A delete undone while its preview was read marks nothing.
                const live = new Set(useStagedChangesStore.getState().changes.map(c => c.id))
                results.forEach((r, k) => {
                    if (r.status !== 'fulfilled') return
                    const i = unread[k]
                    const cascade = cascadeOf(staged[i].targetUrn!, r.value)
                    holders[i].cascade = cascade
                    // In place, as `patchAfter` does: the Undo history holds this same change.
                    ;(staged[i].before as { cascade?: unknown }).cascade = { nodes: cascade.nodes, edges: cascade.edges, nodeTotal: cascade.nodeTotal, edgeTotal: cascade.edgeTotal }
                    summaries.set(staged[i].id, deleteSummary(labelOf(roots[i]), cascade))
                    if (live.has(staged[i].id)) for (const d of cascade.descUrns) marks.set(d, { isPending: 'delete' })
                })
                useCanvasStore.getState().updateNodes(marks)
                if (summaries.size) {
                    useStagedChangesStore.setState(s => ({
                        changes: s.changes.map(c => (summaries.has(c.id) ? { ...c, summary: summaries.get(c.id)! } : c)),
                    }))
                }
            })
        return staged.map(c => c.id)
    }, [onNodeDeleted])

    // Several deleted at once (the keyboard's Delete on a selection) — one alone, as `deleteNode`.
    const deleteMany = useCallback((nodeIds: readonly string[]) => {
        if (nodeIds.length <= 1) { nodeIds.forEach(id => deleteNode(id)); return }
        stageDeletes(nodeIds)
    }, [deleteNode, stageDeletes])

    const deleteSelected = useCallback(() => {
        // Route through the staged-delete helpers so keyboard Delete shows up
        // in the staged-changes panel just like context-menu Delete does.
        const { selectedNodeIds, selectedEdgeIds } = useCanvasStore.getState()
        deleteMany(selectedNodeIds)
        selectedEdgeIds.forEach(id => deleteEdge(id))
        clearSelection()
    }, [deleteMany, deleteEdge, clearSelection])
    
    // Each selected entity once — never one that sits inside another selected one, whose copy
    // already carries it (copying both made two copies of the same child).
    const topmostSelection = useCallback((): string[] => {
        const { selectedNodeIds, edges } = useCanvasStore.getState()
        const containment = new Set((useSchemaStore.getState().schema?.containmentEdgeTypes ?? []).map(t => t.toUpperCase()))
        const parent = new Map<string, string>()
        for (const e of edges) {
            const t = (e.data?.edgeType || e.data?.relationship || '').toUpperCase()
            if (containment.has(t)) parent.set(e.target, e.source)
        }
        return topmostOf(selectedNodeIds, (id) => parent.get(id))
    }, [])

    const duplicateSelected = useCallback(() => {
        topmostSelection().forEach(id => duplicateNode(id))
    }, [duplicateNode, topmostSelection])

    const duplicateSelectedWithOptions = useCallback(() => {
        const ids = topmostSelection()
        if (ids.length === 1) onDuplicateWithOptions?.(ids[0])
    }, [topmostSelection, onDuplicateWithOptions])
    
    const copySelectedUrns = useCallback(async () => {
        const { selectedNodeIds, nodes } = useCanvasStore.getState()
        const urns = selectedNodeIds
            .map(id => nodes.find(n => n.id === id)?.data.urn)
            .filter(Boolean)
            .join('\n')
        
        if (urns) {
            await navigator.clipboard.writeText(urns)
        }
    }, [])
    
    // ===================
    // Keyboard Handlers
    // ===================
    
    const keyboardHandlers = {
        onDelete: deleteSelected,
        onDuplicate: duplicateSelected,
        onDuplicateWithOptions: duplicateSelectedWithOptions,
        onSelectAll: selectAll,
        onCopy: copySelectedUrns,
        onEdit: () => {
            const { selectedNodeIds } = useCanvasStore.getState()
            if (selectedNodeIds.length === 1) {
                editNode(selectedNodeIds[0])
            }
        },
        onCancel: () => {
            if (inlineEdit.nodeId) {
                cancelInlineEdit()
            } else if (useHierarchyBuilderStore.getState().isOpen) {
                useHierarchyBuilderStore.getState().close()
            } else if (commandPalette.isOpen) {
                closeCommandPalette()
            } else if (contextMenu.isOpen) {
                closeContextMenu()
            } else if (onExitTrace?.()) {
                // Active trace was exited — takes priority over panel/drawer
                // closes so users always have a single-key escape from a busy
                // trace view, regardless of what else is open underneath.
            } else if (onCloseEdgePanel?.()) {
                // Edge panel was open and closed
            } else if (onCloseEntityDrawer?.()) {
                // Entity drawer was open and closed
            } else if (useCanvasStore.getState().selectedNodeIds.length === 0 && onClearSearch?.()) {
                // Nothing open and nothing held: the search was the last thing
                // shaping the canvas, and Esc puts it away.
            } else {
                clearSelection()
            }
        },
        onTrace: () => {
            const { selectedNodeIds } = useCanvasStore.getState()
            if (selectedNodeIds.length === 1 && onTraceNode) {
                onTraceNode(selectedNodeIds[0])
            }
        },
        onCreate: () => {
            if (onCreate) onCreate()
            else useHierarchyBuilderStore.getState().open()
        },
        onConnectMode: () => {
            const { selectedNodeIds } = useCanvasStore.getState()
            if (selectedNodeIds.length === 1) onConnectMode?.(selectedNodeIds[0])
            else onConnectTool?.()
        },
        onCommandPalette: openCommandPalette,
    }

    return {
        state: {
            contextMenu,
            inlineEdit,
            commandPalette,
            clipboard,
        },
        
        // Context Menu
        openContextMenu,
        closeContextMenu,
        
        // Inline Edit
        startInlineEdit,
        saveInlineEdit,
        cancelInlineEdit,
        
        // Command Palette
        openCommandPalette,
        closeCommandPalette,
        
        // Node CRUD
        editNode,
        duplicateNode,
        deleteNode,
        stageDeletes,
        createChild,
        copyUrn,
        
        // Edge CRUD
        editEdge,
        stageEdgeCreate,
        stageEdgeCreateMany,
        deleteEdge,
        reverseEdge,
        
        // Canvas Actions
        selectAll,
        deleteSelected,
        duplicateSelected,
        copySelectedUrns,
        
        // Keyboard
        keyboardHandlers,
    }
}

export default useCanvasInteractions

