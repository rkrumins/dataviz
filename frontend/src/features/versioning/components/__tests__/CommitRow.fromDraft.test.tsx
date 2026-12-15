/**
 * CommitRow says where a published revision came from: its draft's name, when the message doesn't
 * already say it, and the draft's note (a promotion's names the environment and package).
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../../hooks/useVersioning', () => ({
  useCommitDiffSummary: () => ({ data: undefined, isLoading: false }),
  useSquashedCommits: () => ({ data: undefined, isLoading: false }),
  useRevision: () => ({ data: undefined, isLoading: false }),
  useChangeSummary: () => ({ data: undefined, isLoading: false }),
}))
vi.mock('@/services/versioningApiService', () => ({ getCommitDiffChildren: vi.fn() }))
vi.mock('../ChangeTreePanel', () => ({ ChangeTreePanel: () => null }))

import { CommitRow } from '../CommitRow'

const COMMIT = {
  commit_id: 'cmt_1', kind: 'squash_publish', message: 'Publish', actor: 'alice',
  created_at: '2026-07-12T10:00:00Z', stats: {},
}
const base = { wsId: 'ws1', graphId: 'g1', expanded: false, onToggle: () => {} }
const NOTE = 'Promoted from dev: Finance lineage v7, finance.dvpkg, exported by dana.'

describe('CommitRow: where a published revision came from', () => {
  it('names a promotion’s draft and shows its note', () => {
    render(<ol><CommitRow {...base} commit={{
      ...COMMIT, source_draft_name: 'Promote: Finance lineage v7 from dev', source_draft_note: NOTE,
    }} /></ol>)
    expect(screen.getByText('From draft “Promote: Finance lineage v7 from dev”')).toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
  })

  it('doesn’t repeat a name the message already gives, but keeps the note', () => {
    render(<ol><CommitRow {...base} commit={{
      ...COMMIT, message: 'Promote: Finance lineage v7 from dev',
      source_draft_name: 'Promote: Finance lineage v7 from dev', source_draft_note: NOTE,
    }} /></ol>)
    expect(screen.queryByText(/From draft/)).not.toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
  })

  it('says nothing for a revision with no draft', () => {
    render(<ol><CommitRow {...base} commit={COMMIT} /></ol>)
    expect(screen.queryByText(/From draft/)).not.toBeInTheDocument()
  })
})
