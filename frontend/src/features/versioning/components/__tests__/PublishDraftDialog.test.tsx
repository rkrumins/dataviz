/**
 * PublishDraftDialog opens at once on a draft's total — one count, known at once at any size —
 * rather than over a screen saying it is preparing until the counts by kind are made, which a large
 * draft takes a while over (or that never come, when they fail).
 */
import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

let summaryQ: { data?: unknown; isLoading: boolean }
let total: number | undefined
const dialog = vi.fn()

vi.mock('../../hooks/useVersioning', () => ({
  useChangeSummary: () => summaryQ,
  useDraftChangedTotal: () => ({ total, isFetching: false }),
}))
vi.mock('../CommitDialog', () => ({
  CommitDialog: (props: Record<string, unknown>) => { dialog(props); return <div>publish dialog</div> },
}))

import { PublishDraftDialog } from '../PublishDraftDialog'

const open = () => render(<PublishDraftDialog wsId="ws1" graphId="g1" branchId="br_1" onClose={() => {}} />)

beforeEach(() => { dialog.mockClear() })

describe('PublishDraftDialog', () => {
  it('opens on the total while the counts are still being made', () => {
    summaryQ = { data: undefined, isLoading: true }
    total = 515_800
    open()
    expect(screen.getByText('publish dialog')).toBeInTheDocument()
    expect(screen.queryByText(/Preparing publish/)).not.toBeInTheDocument()
    expect(dialog).toHaveBeenLastCalledWith(expect.objectContaining({ changedTotal: 515_800, changesLoading: false }))
  })

  it('says nothing is known yet only while neither has answered', () => {
    summaryQ = { data: undefined, isLoading: true }
    total = undefined
    open()
    expect(dialog).toHaveBeenLastCalledWith(expect.objectContaining({ changesLoading: true }))
  })

  it('hands over the counts once they are made', () => {
    summaryQ = { data: { counts: { added: 2, modified: 1, removed: 0 } }, isLoading: false }
    total = 3
    open()
    expect(dialog.mock.lastCall?.[0].changeSet.counts).toEqual({ added: 2, modified: 1, removed: 0 })
  })
})
