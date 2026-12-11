/**
 * The board in a draft: whether it may change the graph now, Review & Save, and who a change made
 * here reaches.
 *
 * `canWrite()` answers when it is called — a draft the reader may write, edit mode on, and no trace
 * — reading the trace's lock as it was set when T was pressed, not as of the last render: every
 * write key, menu item and panel asks it, so no edit gets in between the press and the lock.
 */
import { useCallback, useLayoutEffect, useRef } from 'react'

import type { DataReach } from '@/components/canvas/context-view/changeKind'
import { useWorkspaceViewCounts } from '@/features/ontology/hooks/useWorkspaceViewCounts'
import { useCanvasEditGate, useDraftSave, useStagedUndoShortcuts, type CanvasEditGate } from '@/features/versioning/canvas/useDraftSave'
import { invalidateAggregatedEdgesForScope } from '@/hooks/useAggregatedLineage'
import { useFeature } from '@/store/features'
import { useWorkspacesStore } from '@/store/workspaces'

export interface BoardDraft extends CanvasEditGate {
  editModeEnabled: boolean
  /** The board may change the graph now (see above). */
  canWrite: () => boolean
  /** Review & Save's save. Once saved, the board asks its lineage again: the roll-ups it holds
   *  were counted before the save. */
  save: () => Promise<boolean>
  /** Who a data change made here reaches: the other views on this view's data source. */
  reach: DataReach
}

export interface BoardDraftDeps {
  /** Set the moment a trace starts, cleared as it ends. */
  tracingRef: { readonly current: boolean }
  /** A trace holds the board, as of this render. */
  tracing: boolean
  /** The provider's cache scope (its lineage roll-ups are asked again after a save). */
  scopeKey: string | undefined
  /** A save gave the entities it created their real ids (temp → real). */
  remapEntityIds: (ids: ReadonlyMap<string, string>) => void
}

export function useBoardDraft({ tracingRef, tracing, scopeKey, remapEntityIds }: BoardDraftDeps): BoardDraft {
  const gate = useCanvasEditGate()
  const editModeEnabled = useFeature('editModeEnabled')
  const gateRef = useRef(gate)
  useLayoutEffect(() => { gateRef.current = gate })
  const canWrite = useCallback(() => gateRef.current.canEditGraph && !tracingRef.current, [tracingRef])
  // A trace takes no edit — an undo included: it would write the board under the trace.
  useStagedUndoShortcuts(gate.isDraft && !tracing)
  const saveToDraft = useDraftSave({ wsId: gate.scopeWsId, viewId: gate.viewId, remapEntityIds })
  const save = useCallback(async () => {
    const saved = await saveToDraft()
    if (saved) invalidateAggregatedEdgesForScope(scopeKey)
    return saved
  }, [saveToDraft, scopeKey])

  // As the Context View says it: the views the reader can see on this data source, besides this one.
  const source = useWorkspacesStore((s) => s.workspaces
    .find((w) => w.id === gate.scopeWsId)?.dataSources?.find((d) => d.id === gate.dataSourceId)?.label)
  const sourceViews = useWorkspaceViewCounts().counts.byDataSource?.[gate.dataSourceId ?? ''] ?? 0
  const reach: DataReach = {
    otherViews: gate.dataSourceId ? Math.max(0, sourceViews - 1) : 0,
    source,
    sourceId: gate.dataSourceId ?? undefined,
    inDraft: gate.isDraft,
  }

  return { ...gate, editModeEnabled, canWrite, save, reach }
}
