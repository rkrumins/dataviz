/**
 * reviewImportedChanges pins:
 *   - an import from Published wrote into a new draft: Review changes opens that draft, for the
 *     view the import was started from, then its Changes;
 *   - an import into the draft the canvas is on stays on it, its originating view kept.
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { useBranchStore } from '@/store/branchStore'
import { useVersioningPanelStore } from '@/store/versioningPanelStore'
import { reviewImportedChanges } from '../reviewImportedChanges'

describe('reviewImportedChanges', () => {
  beforeEach(() => {
    useBranchStore.getState().reset()
    useVersioningPanelStore.getState().clearRequest()
  })

  it("opens the import's new draft from Published, then its changes", () => {
    reviewImportedChanges('br_import', 'view_1')

    expect(useBranchStore.getState().currentBranchId).toBe('br_import')
    expect(useBranchStore.getState().originatingViewId).toBe('view_1')
    expect(useVersioningPanelStore.getState().requestedTab).toBe('changes')
  })

  it('stays on the draft the import wrote into', () => {
    useBranchStore.getState().switchToDraft('br_mine', 'view_origin')

    reviewImportedChanges('br_mine', 'view_other')

    expect(useBranchStore.getState().currentBranchId).toBe('br_mine')
    expect(useBranchStore.getState().originatingViewId).toBe('view_origin')
    expect(useVersioningPanelStore.getState().requestedTab).toBe('changes')
  })
})
