import { useBranchStore } from '@/store/branchStore'
import { useVersioningPanelStore } from '@/store/versioningPanelStore'

/** Opens the draft an import wrote into, then its Changes. An import started on Published writes
 *  into a new draft of its own, which the canvas isn't on yet: the Changes panel lists the open
 *  branch's changes, so without the switch it listed Published's, which the import never touched. */
export function reviewImportedChanges(draftId: string, viewId?: string | null) {
  const branches = useBranchStore.getState()
  if (branches.currentBranchId !== draftId) branches.switchToDraft(draftId, viewId ?? null)
  useVersioningPanelStore.getState().openPanel('changes')
}
