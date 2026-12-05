/**
 * The board as the host of a move made below it — the drawer's "Choose a new parent…", the move
 * dialog, the grip: the board's gates (the Context View's reasons, said the same way), what it draws
 * (so a picker lists what the reader sees), where to go once moved, and who the change reaches.
 */
import { useEffect, useLayoutEffect, useRef } from 'react'

import type { DataReach } from '@/components/canvas/context-view/changeKind'
import { registerMoveHost, type MoveRefusal } from '@/store/canvasLayoutBridge'

export interface BoardMoveHostDeps {
  tracingRef: { readonly current: boolean }
  isDraft: boolean
  editModeEnabled: boolean
  canEditGraph: boolean
  /** The board draws this entity now. */
  isDrawn: (id: string) => boolean
  /** A move was staged: show the entity in its new place. */
  moved: (childId: string, parentId: string | null) => void
  reach: DataReach
}

/** Why the board refuses a move now, or null. */
export function moveRefusal(s: { tracing: boolean; isDraft: boolean; editModeEnabled: boolean; canEditGraph: boolean }): MoveRefusal | null {
  if (s.tracing) return { hint: 'A trace is read-only', message: 'A trace is read-only — leave it to move an entity to a different parent.' }
  if (!s.isDraft) return { hint: 'Open a draft to move it', message: 'Switch to a draft to move an entity to a different parent.' }
  if (!s.editModeEnabled) {
    return { hint: 'Editing is turned off', message: 'Editing is turned off for this workspace, so entities can’t be moved. An administrator can turn it back on.' }
  }
  if (!s.canEditGraph) {
    return { hint: 'This draft is read-only for you', message: 'This draft is read-only for you — open a draft of your own to move entities.' }
  }
  return null
}

export function useBoardMoveHost(deps: BoardMoveHostDeps): void {
  // Registered once; it answers for the latest render.
  const latest = useRef(deps)
  useLayoutEffect(() => { latest.current = deps })
  useEffect(() => registerMoveHost({
    blocked: () => moveRefusal({ ...latest.current, tracing: latest.current.tracingRef.current }),
    // The board draws no columns.
    columnOf: () => undefined,
    isDrawn: (id) => latest.current.isDrawn(id),
    moved: (childId, parentId) => latest.current.moved(childId, parentId),
    reach: () => latest.current.reach,
  }), [])
}
