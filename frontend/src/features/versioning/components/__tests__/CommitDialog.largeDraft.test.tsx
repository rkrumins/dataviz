/**
 * CommitDialog for a draft whose counts by kind are still being made — a large draft, whose counts
 * take a while — but whose total is known at once: it offers publishing now and sending for review
 * on the total, and never says there are no changes. Without a total either, it says it is looking.
 */
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'

const publishMutate = vi.fn()
const openMrMutate = vi.fn()

vi.mock('../../hooks/useVersioning', () => ({
  useDataSourceDraftsPolicy: () => ({ data: undefined }),
  usePublishBranch: () => ({ mutate: publishMutate, isPending: false }),
  useOpenMergeRequest: () => ({ mutate: openMrMutate, isPending: false }),
  useLivePrForBranch: () => ({ livePr: undefined, pending: false }),
  useBranchViewChanges: () => ({ data: { branchId: 'br_1', views: [], hidden: 0 }, isLoading: false }),
}))
vi.mock('@/store/auth', () => ({ usePermission: () => true }))
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify: vi.fn() }) }))
vi.mock('@/store/branchStore', () => ({
  useBranchStore: (sel: (s: unknown) => unknown) => sel({ switchToMain: vi.fn() }),
}))
vi.mock('@/store/publishReceiptStore', () => ({
  usePublishReceiptStore: (sel: (s: unknown) => unknown) => sel({ setReceipt: vi.fn() }),
}))

import { CommitDialog } from '../CommitDialog'
import { EMPTY_CHANGE_SET } from '../../model/changeModel'

const renderDialog = (props: { changedTotal?: number; changesLoading?: boolean }) =>
  render(
    <MemoryRouter>
      <CommitDialog workspaceId="ws1" graphId="g1" branchId="br_1" changeSet={EMPTY_CHANGE_SET}
        onClose={() => {}} {...props} />
    </MemoryRouter>,
  )

beforeEach(() => { publishMutate.mockClear(); openMrMutate.mockClear() })

describe('CommitDialog — a large draft before its counts are made', () => {
  it('offers both ways on the total, and says how many it changes', () => {
    renderDialog({ changedTotal: 515_800 })
    expect(screen.getByText('515,800 entities and relationships')).toBeInTheDocument()
    expect(screen.queryByText(/No changes detected/)).not.toBeInTheDocument()

    const publish = screen.getByRole('button', { name: /publish now/i })
    expect(publish).not.toBeDisabled()
    fireEvent.click(publish)
    expect(publishMutate).toHaveBeenCalledWith(expect.objectContaining({ branchId: 'br_1' }), expect.anything())
    fireEvent.click(screen.getByRole('button', { name: /submit for review/i }))
    expect(openMrMutate).toHaveBeenCalledWith(expect.objectContaining({ branchId: 'br_1' }), expect.anything())
  })

  it('says it is looking, not that there are none, until anything is known', () => {
    renderDialog({ changesLoading: true })
    expect(screen.getByText('Looking for changes in this draft…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /publish now/i })).toBeDisabled()
  })
})
