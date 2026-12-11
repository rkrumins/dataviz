/**
 * Duplicate on the board — ⌘D, the menu's Duplicate, and Duplicate… (⇧⌘D) to choose what comes
 * with the copy — as the Context View does: the copy is staged beside the original (the original's
 * parent opened, the copy kept beside its window, so it is drawn whatever the window shows), and a
 * notice says what was made, with Undo.
 */
import { useCallback, useState } from 'react'

import { useNotificationStore } from '@/components/ui/notifications'
import { useDuplicateSubtree } from '@/hooks/useDuplicateSubtree'
import { useStagedChangesStore } from '@/store/stagedChangesStore'

export interface BoardDuplicateDeps {
  /** Draw the copy beside the original. */
  placeCopy: (originalId: string, copyId: string) => void
  nameOf: (id: string) => string
}

export function useBoardDuplicate({ placeCopy, nameOf }: BoardDuplicateDeps) {
  const { duplicateSubtree, prepareDuplicate, commitDuplicate } = useDuplicateSubtree()
  /** Duplicate…'s entity (null while the dialog is closed). */
  const [duplicateFor, setDuplicateFor] = useState<string | null>(null)

  /** A copy was staged: show it beside the original, and say what was made — Undo discards the
   *  copy's create, which takes everything staged under and onto it. */
  const revealCopy = useCallback((originalId: string, copyId: string, summary?: string) => {
    placeCopy(originalId, copyId)
    const name = nameOf(originalId)
    useNotificationStore.getState().add({
      type: 'success',
      message: summary ? `Duplicated “${name}” — ${summary}.` : `Duplicated “${name}” with everything inside it.`,
      action: {
        label: 'Undo',
        onClick: () => {
          const staged = useStagedChangesStore.getState()
          const change = staged.getChangesForTarget(copyId).find((c) => c.type === 'create_entity')
          if (change) staged.discard(change.id)
        },
      },
      durationMs: 8000,
    })
  }, [placeCopy, nameOf])

  return { duplicateSubtree, prepareDuplicate, commitDuplicate, duplicateFor, setDuplicateFor, revealCopy }
}
