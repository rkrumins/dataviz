/**
 * A review the drawer can't read says so, as the review page does, never a "Loading…" that doesn't
 * end: one that isn't there (404) says it may have been removed; any other failure offers Try again,
 * which reads it again (a spinner while it does).
 */
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'

const refetch = vi.fn()
let prQ: Record<string, unknown> = {}
const failedWith = (status: number) =>
  ({ data: undefined, isLoading: false, isFetching: false, isError: true, error: Object.assign(new Error('x'), { status }) })

const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false }

const { invalidateQueries } = vi.hoisted(() => ({ invalidateQueries: vi.fn() }))
vi.mock('@tanstack/react-query', async (orig) => ({
  ...(await orig<typeof import('@tanstack/react-query')>()),
  useQueryClient: () => ({ invalidateQueries }),
}))
vi.mock('../decisions/useReviewDecisions', () => ({
  DECISION_KEYS: { all: (...a: unknown[]) => ['reviewDecisions', ...a] },
  useReviewDecisionSummary: () => ({ data: undefined }),
  useDecideChanges: () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('../comments/ReviewDiscussion', () => ({ ReviewDiscussion: () => null }))
vi.mock('../comments/useReviewComments', () => ({ useReviewCommentCounts: () => ({ data: undefined }) }))
vi.mock('../../versioning/components/ChangeList', () => ({ ChangeList: () => null }))
vi.mock('../../versioning/components/ChangeTreePanel', () => ({ ChangeTreePanel: () => null }))
vi.mock('../../versioning/hooks/useVersioning', () => ({
  useMergeRequest: () => ({ ...prQ, refetch }),
  useChangeSummary: () => ({ data: undefined, isFetching: false }),
  usePrDiffSummary: () => ({ data: undefined, isFetching: false }),
  VERSIONING_KEYS: {
    changeList: (...a: unknown[]) => ['changeList', ...a],
    prDiffSummary: (...a: unknown[]) => ['prDiffSummary', ...a],
  },
  usePullLatestDraft: () => idle,
  useCommitLog: () => ({ data: undefined }),
  useApproveMergeRequest: () => idle,
  useCloseMergeRequest: () => idle,
  useMergeMergeRequest: () => idle,
  useUpdateMergeRequest: () => idle,
  useSubmitReview: () => idle,
  useWithdrawChangesRequest: () => idle,
  useDiscardRejected: () => idle,
  useBranchViewChanges: () => ({ data: undefined }),
}))
vi.mock('@/store/auth', () => ({
  usePermission: () => true,
  useAuthStore: (sel: (s: unknown) => unknown) => sel({ user: { id: 'u_me' } }),
}))
vi.mock('@/store/features', () => ({ useFeature: () => true }))
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify: vi.fn() }) }))
vi.mock('@/store/branchStore', () => ({
  useBranchStore: (sel: (s: unknown) => unknown) => sel({ switchToMain: vi.fn() }),
}))
vi.mock('@/store/publishReceiptStore', () => ({
  usePublishReceiptStore: (sel: (s: unknown) => unknown) => sel({ setReceipt: vi.fn() }),
}))

import { PrDetailDrawer } from '../components/PrDetailDrawer'

function renderDrawer() {
  render(<MemoryRouter><PrDetailDrawer wsId="ws1" prId="pr_1" onClose={vi.fn()} /></MemoryRouter>)
}

beforeEach(() => {
  refetch.mockReset()
})

describe('PrDetailDrawer — a review it can’t read', () => {
  it('while it reads, says it is loading', () => {
    prQ = { data: undefined, isLoading: true, isFetching: true, isError: false, error: null }
    renderDrawer()
    expect(screen.getByRole('heading', { name: 'Loading…' })).toBeInTheDocument()
    expect(screen.getByText('Loading review…')).toBeInTheDocument()
  })

  it('one that isn’t there says so, with nothing to try again', () => {
    prQ = failedWith(404)
    renderDrawer()
    expect(screen.queryByText(/Loading/)).toBeNull()
    expect(screen.getByRole('heading', { name: 'Review' })).toBeInTheDocument()
    expect(screen.getByText('This review isn’t here')).toBeInTheDocument()
    expect(screen.getByText('It may have been removed.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Try again/ })).toBeNull()
  })

  it('any other failure offers Try again, which reads it again', () => {
    prQ = failedWith(500)
    renderDrawer()
    expect(screen.queryByText(/Loading/)).toBeNull()
    expect(screen.getByText('Couldn’t open this review')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Try again/ }))
    expect(refetch).toHaveBeenCalledTimes(1)
  })

  it('reading it again shows the spinner, not the failure', () => {
    prQ = { ...failedWith(500), isFetching: true }
    renderDrawer()
    expect(screen.getByText('Loading review…')).toBeInTheDocument()
    expect(screen.queryByText('Couldn’t open this review')).toBeNull()
  })
})
