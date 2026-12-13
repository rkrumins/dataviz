/**
 * Publish a specific draft, or send it for review: fetches its diff lazily and reuses the standard
 * CommitDialog. Opened from the drafts manager, and from an import that waits in a draft.
 *
 * Portaled: a host inside a transformed container (a wizard) would otherwise pin the dialog's
 * fixed overlay to that container rather than the window.
 */
import { useMemo } from 'react'
import { createPortal } from 'react-dom'
import { useChangeSummary, useDraftChangedTotal } from '../hooks/useVersioning'
import { fromChangeCounts } from '../model/changeAdapters'
import { EMPTY_CHANGE_SET } from '../model/changeModel'
import { CommitDialog, type CommitDialogProps } from './CommitDialog'

export function PublishDraftDialog({
  wsId, graphId, branchId, onClose, onLeave, onPublished, canPublishDraft, canPublish, dataSourceId,
}: {
  wsId: string
  graphId: string
  branchId: string
  dataSourceId?: CommitDialogProps['dataSourceId']
  onClose: () => void
  onLeave?: CommitDialogProps['onLeave']
  onPublished?: CommitDialogProps['onPublished']
  canPublishDraft?: CommitDialogProps['canPublishDraft']
  canPublish?: CommitDialogProps['canPublish']
}) {
  // The dialog says how much the draft changes, so it reads the draft's counts — never the diff,
  // which for a 100,000-change draft was tens of megabytes to show three numbers.
  const origin = useMemo(() => ({ branchId }), [branchId])
  const summaryQ = useChangeSummary(wsId, graphId, origin)
  const changeSet = useMemo(
    () => (summaryQ.data ? fromChangeCounts(summaryQ.data.counts) : EMPTY_CHANGE_SET),
    [summaryQ.data],
  )
  // How many it changes is one count, known at once at any size: the dialog opens on it rather than
  // waiting for the counts by kind, which a draft of 500,000 changes takes a while to make.
  const { total } = useDraftChangedTotal(wsId, graphId, branchId)
  return createPortal(
    <CommitDialog
      workspaceId={wsId}
      graphId={graphId}
      branchId={branchId}
      changeSet={changeSet}
      changedTotal={total}
      changesLoading={total == null && summaryQ.isLoading}
      onClose={onClose}
      onLeave={onLeave}
      onPublished={onPublished}
      canPublishDraft={canPublishDraft}
      canPublish={canPublish}
      dataSourceId={dataSourceId}
    />,
    document.body,
  )
}
