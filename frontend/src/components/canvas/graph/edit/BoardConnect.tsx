/**
 * Drawing links on the board — the Context View's connect machine (edge-create/useEdgeConnect),
 * with its band, its reminder, its type picker and its bulk links, on the board's cards:
 *
 * - drag from a card's (or a column row's) link handle onto another card or row — or click the
 *   handle, then the target; C arms it from the one entity selected, else turns the Connect tool
 *   on (click a source, then its target, and again); a card's "Connect To…" arms it there;
 * - when exactly one relationship fits, the link is made at once, with a notice that offers Undo;
 *   otherwise the type picker asks which;
 * - a selection carried onto a card, one card dropped on a selected one, or several targets
 *   ⌘-clicked while armed open the bulk card, judged pair by pair (BoardBulkLinks).
 *
 * A child of its own: the machine sets state on every pointer move while dragging, which renders
 * this, never the board. While a connection is in hand the board wears `data-gx-gesture="connect"`
 * (lines take no pointer, hover pauses, no grip starts). Every link is staged in the draft through
 * the board's interactions, asked of `canWrite()` at every way in and again at the drop; the machine
 * stops the moment the board stops taking edits (a trace, the draft closing).
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type MutableRefObject } from 'react'
import { createPortal } from 'react-dom'

import { useNotificationStore } from '@/components/ui/notifications'
import type { LinkOntology } from '@/hooks/useCanvasInteractions'
import { useViewContainmentEdgeTypes, useViewEntityTypes, useViewRelationshipTypes } from '@/hooks/useViewSchema'
import { dropVerdict, type LinkPair, type PairVerdict } from '@/lib/bulkLinks'
import { relationshipLabel } from '@/lib/relationshipLabel'
import { nodeIndexOf } from '@/lib/storeIndex'
import { connectedEdgeTypes, deriveConnectableEdges } from '@/services/ontologyPreflightService'
import { isSelectableNode, useCanvasStore, type LineageEdge } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { BulkLinkCard } from '../../context-view/BulkLinkCard'
import { BulkLinkMarks } from '../../context-view/BulkLinkMarks'
import { BulkLinkPanel } from '../../context-view/BulkLinkPanel'
import { useBulkLinkStore } from '../../context-view/bulkLinkStore'
import { ConnectionDragLayer } from '../../edge-create/ConnectionDragLayer'
import { ConnectModePill } from '../../edge-create/ConnectModePill'
import { useCreateLinkStore } from '../../edge-create/createLinkStore'
import { EdgeTypePickerPopover } from '../../edge-create/EdgeTypePickerPopover'
import { useEdgeConnect } from '../../edge-create/useEdgeConnect'

/** The board's ways into a connection: its link handles, C, and a card's "Connect To…". */
export interface BoardConnectApi {
  /** A link handle pressed at a point on screen: dragged, it draws; a click arms it. */
  begin: (id: string, at: { x: number; y: number }) => void
  /** Armed from an entity: the next click on a card is the target. */
  arm: (id: string, at?: { x: number; y: number }) => void
  /** The Connect tool, on or off. */
  toggleTool: () => void
}

export interface BoardConnectProps {
  /** Filled with the ways in. */
  apiRef: MutableRefObject<BoardConnectApi | null>
  /** The board takes edits: a draft the reader may write, no trace. */
  writable: boolean
  /** Asked at each way in and at the drop: from the press of T, nothing is linked. */
  canWrite: () => boolean
  /** The board (`.gx-board`), marked while a connection is in hand. */
  board: () => HTMLElement | null
  /** A connection was taken up: the board puts its hover away. */
  onEngage: () => void
  stageEdgeCreate: (sourceId: string, targetId: string, edgeType: string) => string | null
  nameOf: (id: string) => string
  /** Where the connect pill goes: a slot in the board's status stack, below the trace's walk and
   *  above the selection trail. */
  pillSlot: HTMLElement | null
}

const NO_IDS: string[] = []
const NO_EDGES: LineageEdge[] = []

const entityOf = (id: string) => nodeIndexOf(useCanvasStore.getState().nodes).get(id)
const typeOf = (id: string) => (entityOf(id)?.data?.type as string | undefined) ?? null

/** The selection an entity is part of, when it holds more than one. */
function groupOf(id: string): string[] | null {
  const held = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
  return held.length > 1 && held.includes(id) ? held : null
}

export function BoardConnect({ apiRef, writable, canWrite, board, onEngage, stageEdgeCreate, nameOf, pillSlot }: BoardConnectProps) {
  const relationshipTypes = useViewRelationshipTypes()
  const containmentEdgeTypes = useViewContainmentEdgeTypes()
  const entityTypes = useViewEntityTypes()
  const live = useRef({ canWrite, board, onEngage })
  useLayoutEffect(() => { live.current = { canWrite, board, onEngage } })

  const connect = useEdgeConnect({
    onConnect: (sourceId, targetId, edgeType, how) => {
      if (!live.current.canWrite()) return
      const stagedId = stageEdgeCreate(sourceId, targetId, edgeType)
      // Made without asking (the only relationship that fits): say which, with a way back.
      if (!stagedId || !how?.auto) return
      useNotificationStore.getState().add({
        type: 'success',
        message: `Linked ${nameOf(sourceId)} → ${nameOf(targetId)} · ${relationshipLabel(edgeType)}`,
        action: {
          label: 'Undo',
          onClick: () => {
            const staged = useStagedChangesStore.getState()
            const change = staged.getChangesForTarget(stagedId)[0]
            if (change) staged.discard(change.id)
          },
        },
        durationMs: 8000,
      })
    },
    groupOf,
    onBulkDrop: ({ direction, picked, at }) => useBulkLinkStore.getState().openCard({ direction, picked, anchor: at }),
    // Exactly one relationship fits → link at once. The picker's own reading (its schema, minus the
    // relationships these two already share), so a link made without asking is only ever what the
    // picker would have offered alone.
    singleTypeFor: (sourceId, targetId) => {
      const schema = useSchemaStore.getState().schema
      const already = connectedEdgeTypes(useCanvasStore.getState().edges, sourceId, targetId)
      const fits = deriveConnectableEdges(
        typeOf(sourceId), typeOf(targetId),
        schema?.relationshipTypes ?? [], schema?.containmentEdgeTypes ?? [], schema?.entityTypes ?? [],
      ).filter((o) => o.allowed && !already.has(o.edgeType.toUpperCase()))
      return fits.length === 1 ? fits[0].edgeType : null
    },
    // Several targets ⌘-clicked: they become the selection, and the bulk card links the source
    // into each — judged pair by pair.
    onMultiTarget: ({ sourceId, targets, at }) => {
      useCanvasStore.getState().setSelection(targets)
      useBulkLinkStore.getState().openCard({ direction: 'feeds-selection', picked: [sourceId], anchor: at })
    },
  })
  const { state, beginDrag, armConnect, toggleTool, setTool, cancel, confirm, clearTargets, commitTargets } = connect

  // The ways in, each asking the board first — and none while an entity is held by its grip.
  useLayoutEffect(() => {
    const free = () => live.current.board()?.getAttribute('data-gx-gesture') !== 'grip' && live.current.canWrite()
    apiRef.current = {
      begin: (id, at) => { if (free()) beginDrag(id, at) },
      arm: (id, at) => { if (free()) armConnect(id, at) },
      toggleTool: () => { if (free()) toggleTool() },
    }
    return () => { apiRef.current = null }
  }, [apiRef, beginDrag, armConnect, toggleTool])

  // Nothing is drawn once the board stops taking edits: a trace begun, the draft closed.
  const engaged = state.mode !== 'idle' || state.tool
  useEffect(() => { if (engaged && !writable) setTool(false) }, [engaged, writable, setTool])

  // While a connection is in hand: lines let the pointer through to the cards, hover pauses, and the
  // cursor says what a click does (board.css).
  useLayoutEffect(() => {
    if (!engaged) return
    const el = live.current.board()
    if (!el) return
    el.setAttribute('data-gx-gesture', 'connect')
    live.current.onEngage()
    return () => { if (el.getAttribute('data-gx-gesture') === 'connect') el.removeAttribute('data-gx-gesture') }
  }, [engaged])

  // What a drop on a card would do — asked once per card passed over, never per pointer move. The
  // links already touching what is carried are read once per connection.
  const sourceIds = state.sourceIds
  const touching = useMemo(() => {
    if (sourceIds.length === 0) return NO_EDGES
    const from = new Set(sourceIds)
    return useCanvasStore.getState().edges.filter((e) => from.has(e.source) || from.has(e.target))
  }, [sourceIds])
  const verdictFor = useCallback((hoverId: string) => {
    if (sourceIds.length === 0) return null
    const held = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
    // One entity onto a selected one links it into the whole selection.
    const targets = sourceIds.length === 1 && held.length > 1 && held.includes(hoverId) && !held.includes(sourceIds[0])
      ? held
      : [hoverId]
    return dropVerdict(sourceIds, targets, { typeOf, relationshipTypes, containmentEdgeTypes, entityTypes, existingEdges: touching })
  }, [sourceIds, touching, relationshipTypes, containmentEdgeTypes, entityTypes])
  const dragHoverId = state.mode === 'dragging' ? state.hoverId : null
  const dragHint = useMemo(() => (dragHoverId ? verdictFor(dragHoverId) : null), [dragHoverId, verdictFor])

  const mode = state.mode === 'armed' ? 'armed' : state.mode === 'idle' && state.tool ? 'tool' : null
  return (
    <>
      <ConnectionDragLayer
        sourceIds={state.mode === 'dragging' || state.mode === 'armed' ? sourceIds : NO_IDS}
        pointer={state.pointer}
        hint={dragHint}
        live={mode}
        hintFor={verdictFor}
        targetIds={state.targets}
      />
      {dragHoverId && dragHint && <BulkLinkMarks picked={NO_IDS} pickedRole="Target" hover={{ id: dragHoverId, level: dragHint.level }} />}
      {/* What a click-to-connect is waiting for, and the way out. */}
      {writable && mode && pillSlot && createPortal(
        <ConnectModePill
          phase={mode}
          sourceLabel={state.sourceId ? nameOf(state.sourceId) : null}
          sourceCount={sourceIds.length}
          targetCount={state.targets.length}
          nudge={state.nudge}
          tool={state.tool}
          onLinkTargets={() => commitTargets()}
          onClearTargets={clearTargets}
          onCancel={cancel}
          onExitTool={() => setTool(false)}
          onSearchTarget={() => {
            // The keyboard path: the same link, its target chosen from a searchable list.
            const id = state.sourceId
            if (!id) return
            cancel()
            useCreateLinkStore.getState().open({
              sourceUrn: String(entityOf(id)?.data?.urn ?? id),
              anchor: { x: Math.round(window.innerWidth / 2) - 150, y: 140 },
            })
          }}
        />,
        pillSlot,
      )}
      {state.mode === 'picking' && state.sourceId && state.targetId && state.pickerPos && (
        <EdgeTypePickerPopover
          sourceId={state.sourceId}
          targetId={state.targetId}
          position={state.pickerPos}
          onPick={confirm}
          onCancel={cancel}
        />
      )}
    </>
  )
}

export interface BoardBulkLinksProps {
  writable: boolean
  canWrite: () => boolean
  /** The selection: one side of every link. */
  selection: readonly string[]
  nameOf: (id: string) => string
  stageEdgeCreateMany: (pairs: readonly LinkPair[], edgeType: string, ontology?: LinkOntology) => { staged: number; rejected: PairVerdict[] }
}

/** Linking a selection in one go, as the Context View does: the selection bar's "Link N…" (the
 *  panel), the card a carried drop opens, and picking the other side by clicking cards on the board
 *  (the board's click hands those here through the store). Closes itself once the board stops
 *  taking edits or fewer than two are held. */
export function BoardBulkLinks({ writable, canWrite, selection, nameOf, stageEdgeCreateMany }: BoardBulkLinksProps) {
  const surface = useBulkLinkStore((s) => s.surface)
  const picked = useBulkLinkStore((s) => s.picked)
  const direction = useBulkLinkStore((s) => s.direction)
  const relationshipTypes = useViewRelationshipTypes()
  const containmentEdgeTypes = useViewContainmentEdgeTypes()
  const entityTypes = useViewEntityTypes()
  const held = useMemo(() => selection.filter(isSelectableNode), [selection])
  const count = held.length
  useEffect(() => {
    if (surface && (!writable || count < 2)) useBulkLinkStore.getState().close()
  }, [surface, writable, count])
  useEffect(() => () => useBulkLinkStore.getState().close(), [])
  const stage = useCallback((pairs: LinkPair[], edgeType: string) => {
    if (!canWrite()) return { staged: 0, rejected: [] }
    // Judged by the view's own ontology — the one the preview used.
    const outcome = stageEdgeCreateMany(pairs, edgeType, { relationshipTypes, containmentEdgeTypes, entityTypes })
    if (outcome.staged > 0) {
      useNotificationStore.getState().add({
        type: 'success',
        message: `Added ${outcome.staged.toLocaleString()} ${outcome.staged === 1 ? 'link' : 'links'} to your draft — save when you're done.`,
      })
    }
    return outcome
  }, [canWrite, stageEdgeCreateMany, relationshipTypes, containmentEdgeTypes, entityTypes])
  const close = () => useBulkLinkStore.getState().close()
  const shown = writable && count > 1
  return (
    <>
      {surface === 'panel' && shown && <BulkLinkPanel selection={held} labelFor={nameOf} onCreate={stage} onClose={close} />}
      {surface === 'card' && shown && <BulkLinkCard selection={held} labelFor={nameOf} onCreate={stage} onClose={close} />}
      <BulkLinkMarks picked={surface ? picked : NO_IDS} pickedRole={direction === 'selection-feeds' ? 'Target' : 'Source'} />
    </>
  )
}
