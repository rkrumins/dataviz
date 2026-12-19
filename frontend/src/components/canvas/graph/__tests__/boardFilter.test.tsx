/**
 * The search's Show only and Hide on the board, R4.5 — as the search token's segments set them:
 * Show only draws the matches and what holds them, Hide all but the matches. What either leaves out
 * is told on the tile (or a table's footer) standing for it, and Show more brings none of it. The
 * selection, and what the reader goes to, are drawn whatever the filter says. Hide offers no
 * "✦ N matches" on its tiles — the matches are what it leaves out — and only Highlight steps the
 * board back around the matches.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { useCanvasStore } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { useSearchStore, type CanvasFilterMode } from '@/store/searchStore'
import { mount, nodeEl, openDomain, resetBoard, settled } from './boardEditKit'

/** A search standing on `matches`, each counted in what holds it, shown as `mode`. */
async function search(matches: string[], mode: CanvasFilterMode) {
  await act(async () => {
    const below = new Map<string, number>()
    for (const urn of matches) {
      const steps = urn.split('/')
      for (let i = 1; i < steps.length; i++) {
        const above = steps.slice(0, i).join('/')
        below.set(above, (below.get(above) ?? 0) + 1)
      }
    }
    useSearchStore.getState().addMatches(matches)
    useSearchStore.setState({ ancestorMatchCounts: below })
    useSearchStore.getState().setCanvasFilterMode(mode, null)
  })
}
const tileText = (id: string) => nodeEl(id)?.querySelector('.gx-more')?.textContent ?? null
const spotlit = () => document.querySelector('.gx-board[data-gx-search]') !== null
const deckOf = (id: string) => nodeEl(id)?.querySelector<HTMLButtonElement>('button.gx-deck') ?? null

beforeEach(() => {
  localStorage.clear()
  document.documentElement.classList.add('reduce-motion')
})
afterEach(() => {
  document.documentElement.classList.remove('reduce-motion')
  useSearchStore.getState().clear()
  useSearchStore.setState({ canvasFilterMode: 'highlight' })
  resetBoard()
})

describe('Show only', () => {
  it('draws the matches and what holds them — the selection too — and tells what it left out', async () => {
    await mount({ draft: false })
    await settled()
    await openDomain('d:0')
    await act(async () => { useCanvasStore.getState().selectNode('d:1') })
    await search(['d:0/s:2'], 'isolate')
    await waitFor(() => expect(nodeEl('d:0/s:1')).toBeNull())
    expect(nodeEl('d:0')).not.toBeNull()
    expect(nodeEl('d:0/s:2')).not.toBeNull()
    expect(nodeEl('d:1')).not.toBeNull()          // selected
    expect(nodeEl('d:2')).toBeNull()
    // Nothing left to show: the tiles say what was left out, and offer nothing.
    expect(tileText('more:d:0')).toContain('7 systems left out')
    expect(nodeEl('more:d:0')!.querySelector('button.gx-more')).toBeDisabled()
    expect(tileText('more:__top__')).toContain('1 left out')
    // Nothing to step back: what it would step back is left out.
    expect(spotlit()).toBe(false)
  }, 20000)

  it('draws what the reader goes to, though it is no match — each, until the filter is put away', async () => {
    await mount({ draft: false })
    await settled()
    await openDomain('d:0')
    await search(['d:1'], 'isolate')
    await waitFor(() => expect(nodeEl('d:0')).toBeNull())
    // Inside the window d:0's page filled: nothing for the reveal to keep — drawn as gone to.
    await act(async () => { revealNodeOnCanvas('d:0/s:3') })
    await waitFor(() => expect(nodeEl('d:0/s:3')).not.toBeNull(), { timeout: 8000 })
    expect(nodeEl('d:0')).not.toBeNull()
    expect(nodeEl('d:0/s:1')).toBeNull()          // no match, not gone to: left out still
    // In a domain no page opened: kept beside its window — and the first stays.
    await act(async () => { revealNodeOnCanvas('d:2/s:5') })
    await waitFor(() => expect(nodeEl('d:2/s:5')).not.toBeNull(), { timeout: 8000 })
    expect(nodeEl('d:0/s:3')).not.toBeNull()
    // Back to Highlight and Show only again: what was gone to is the filter's to leave out.
    await act(async () => { useSearchStore.getState().setCanvasFilterMode('highlight', null) })
    await act(async () => { useSearchStore.getState().setCanvasFilterMode('isolate', null) })
    await waitFor(() => expect(nodeEl('d:0')).toBeNull())
  }, 30000)
})

describe('Hide', () => {
  it('leaves out the matches, offers none behind its tiles, and gives them back for Highlight', async () => {
    await mount({ draft: false })
    await settled()
    await openDomain('d:0')
    await search(['d:0/s:2', 'd:0/s:3'], 'hide')
    await waitFor(() => expect(nodeEl('d:0/s:2')).toBeNull())
    expect(nodeEl('d:0/s:3')).toBeNull()
    expect(nodeEl('d:0/s:1')).not.toBeNull()
    expect(nodeEl('d:0')).not.toBeNull()          // holds matches: kept for what else it holds
    expect(tileText('more:d:0')).toContain('2 systems left out')
    expect(document.querySelector('[data-matches]')).toBeNull()
    expect(spotlit()).toBe(false)
    await act(async () => { useSearchStore.getState().setCanvasFilterMode('highlight', null) })
    await waitFor(() => expect(nodeEl('d:0/s:2')).not.toBeNull())
    expect(nodeEl('more:d:0')).toBeNull()
    expect(spotlit()).toBe(true)
  }, 20000)
})

describe('in the Tree', () => {
  it('folds what was left out into the row’s deck, which says so and offers nothing', async () => {
    await mount({ draft: false })
    await settled()
    await openDomain('d:0')
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Tree' })) })
    await waitFor(() => expect(nodeEl('deck:d:0')).not.toBeNull())
    await search(['d:0/s:2'], 'isolate')
    await waitFor(() => expect(deckOf('deck:d:0')).toBeDisabled())
    expect(nodeEl('d:0/s:2')).not.toBeNull()
    expect(nodeEl('deck:d:0')!.textContent).toContain('7 left out')
    expect(nodeEl('deck:d:0')!.textContent).toContain('systems · left out by the search')
    // At the top no card names what was left out: said as Islands' top tile says it.
    expect(deckOf('deck:__top__')).toBeDisabled()
    expect(nodeEl('deck:__top__')!.textContent).toContain('2 left out')
    expect(nodeEl('deck:__top__')!.textContent).toContain('Left out by the search')
  }, 20000)
})
