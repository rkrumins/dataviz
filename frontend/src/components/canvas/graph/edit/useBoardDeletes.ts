/**
 * Delete from data, on the board — the menu's "Delete from data" and the Delete key — as the Context
 * View says it: the entities (and everything inside them) staged as ONE action, a new one's create
 * discarded instead, and a notice saying who the change reaches, with Undo and Review & Save.
 */
import { useCallback } from 'react'

import type { EntityExit } from '@/components/canvas/CanvasContextMenu'
import { dataNoticeTail, reachNote, type DataReach } from '@/components/canvas/context-view/changeKind'
import { MOVE_NOTICE_MS, discardAction } from '@/components/canvas/context-view/useReparentNode'
import { menuSelection } from '@/components/canvas/selectionMenu'
import { useNotificationStore } from '@/components/ui/notifications'
import { useCanvasStore } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'
import { useStagedChangesStore } from '@/store/stagedChangesStore'

export interface BoardDeletesDeps {
  /** The shared staging of entity deletes (`useCanvasInteractions`' `stageDeletes`). */
  stageDeletes: (ids: readonly string[]) => string[]
  /** The board may change the graph now. */
  canWrite: () => boolean
  /** The gate, as of this render: why the menu's item is disabled, when it is. */
  tracing: boolean
  isDraft: boolean
  editModeEnabled: boolean
  canEditGraph: boolean
  /** A draft could be opened here (Published, not at a past revision). */
  canEnterEdit: boolean
  /** The entity is one the board can delete (in the store, not a "+N more" or a stub). */
  isEntity: (id: string) => boolean
  nameOf: (id: string) => string
  reach: DataReach
}

/** Why the menu's "Delete from data" is disabled — null where it isn't offered at all. */
export function deleteRefusal(s: { isDraft: boolean; editModeEnabled: boolean; canEditGraph: boolean; canEnterEdit: boolean }): string | null | undefined {
  if (!s.isDraft) return s.canEnterEdit ? 'Start editing to change the data' : null
  if (!s.editModeEnabled) return 'Editing is turned off'
  if (!s.canEditGraph) return 'This draft is read-only for you'
  return undefined
}

export function useBoardDeletes(deps: BoardDeletesDeps) {
  const persona = usePersonaMode()
  const { stageDeletes, canWrite, isEntity, nameOf, reach } = deps

  /** Stage deleting these from the data (the entities among them), and say so. */
  const deleteFromData = useCallback((given: readonly string[]) => {
    const ids = given.filter(isEntity)
    if (ids.length === 0 || !canWrite()) return
    // Named before: a new one's discarded create takes it off the board.
    const one = ids.length === 1 ? nameOf(ids[0]) : undefined
    const store = useStagedChangesStore.getState()
    const createOf = new Map<string, string>()
    for (const c of store.changes) if (c.type === 'create_entity') createOf.set(c.targetId, c.id)
    const creates = ids.flatMap((id) => (createOf.has(id) ? [createOf.get(id)!] : []))
    const staged: string[] = []
    const step = store.asOneStep(() => {
      if (creates.length > 0) store.discardMany(creates, { undoable: true })
      staged.push(...stageDeletes(ids.filter((id) => !createOf.has(id))))
    })
    const discarded = staged.length === 0
    useNotificationStore.getState().add({
      type: 'success',
      message: discarded
        ? one ? `${one} was new in this draft — it’s discarded.` : `${ids.length.toLocaleString()} entities new in this draft are discarded.`
        : `${one ?? `${ids.length.toLocaleString()} entities`} will be deleted from the data, with everything inside ${one ? 'it' : 'them'}. ${dataNoticeTail(reach)}`,
      detail: discarded ? undefined : reachNote(reach, persona),
      action: discardAction(staged, step),
      ...(discarded ? {} : { secondaryAction: { label: 'Review & Save', onClick: () => useStagedChangesStore.getState().openReviewPanel() } }),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [stageDeletes, canWrite, isEntity, nameOf, reach, persona])

  /** The menu's "Delete from data", for the entity right-clicked or the selection it is part of. */
  const menuItem = (nodeId: string): EntityExit | null => {
    if (deps.tracing || !deps.isEntity(nodeId)) return null
    const ids = menuSelection(nodeId, useCanvasStore.getState().selectedNodeIds).filter(deps.isEntity)
    const blocked = deleteRefusal(deps)
    if (blocked === null) return null
    return {
      label: ids.length > 1 ? `Delete ${ids.length.toLocaleString()} from data` : 'Delete from data',
      blocked,
      reach,
      onSelect: () => deleteFromData(ids),
    }
  }

  return { deleteFromData, menuItem }
}
