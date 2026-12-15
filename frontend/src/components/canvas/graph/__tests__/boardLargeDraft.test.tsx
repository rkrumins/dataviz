/**
 * The board on a large draft, R9. A draft past the change tree's cap is known by its total at once
 * (the slim diff's `tooLarge`) and by its breakdown by type only once the server has counted it —
 * up to a minute at 500,000 changes, or never if that count fails. Review & Save and the change
 * navigator go by the larger of the two, as the Context View's do: what the draft holds can be
 * looked at, and published, straight away.
 */
import 'fake-indexeddb/auto'
import { act, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { useBranchStore } from '@/store/branchStore'
import { useChangeNavigatorStore } from '@/store/changeNavigatorStore'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { mount, resetBoard, stageSystem, type VersioningAnswers } from './boardEditKit'

/** A draft past the tree's cap: its slim diff says how many it changes, its lists empty. */
const large: VersioningAnswers = (url) => (url.includes('/diff-vs-main')
  ? { added: [], removed: [], modified: [], tooLarge: { changed: 250_000, limit: 100_000 } }
  : undefined)

beforeEach(() => {
  localStorage.clear()
  // Its breakdown by type is still being counted: no change set yet.
  useBranchStore.setState({ activeChangeSet: null } as never)
})
afterEach(() => {
  useChangeNavigatorStore.getState().close()
  resetBoard()
})

describe('the board on a large draft', () => {
  it('Review & Save shows what the draft holds by its total, and offers to publish it, before its breakdown is counted', async () => {
    await mount({ draft: true, versions: large })
    act(() => useStagedChangesStore.getState().openReviewPanel())
    expect(await screen.findByText('Nothing new to save — here’s what this draft already holds.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Already saved on this draft/ })).toHaveTextContent('250,000 changes')
    expect(screen.getByRole('button', { name: /Publish this draft…/ })).toBeInTheDocument()
  }, 20000)

  it('with an edit staged, the change navigator offers Unsaved, Saved and All', async () => {
    await mount({ draft: true, versions: large })
    await stageSystem('d:0')
    act(() => useChangeNavigatorStore.getState().start(
      [{ id: 'd:0', name: 'Domain 0', status: 'modified', saved: false }], { scope: 'unsaved' },
    ))
    expect(await screen.findByRole('radiogroup', { name: 'Which changes' })).toBeInTheDocument()
  }, 20000)
})
