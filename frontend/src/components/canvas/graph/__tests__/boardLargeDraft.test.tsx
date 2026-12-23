/**
 * The board on a large draft, R9. A draft past the change tree's cap is known by its total at once
 * (the slim diff's `tooLarge`) and by its breakdown by type only once the server has counted it —
 * up to a minute at 500,000 changes, or never if that count fails. Review & Save and the change
 * navigator go by the larger of the two, as the Context View's do: what the draft holds can be
 * looked at, and published, straight away.
 *
 * And a closed card says how many changes saved on the draft it holds, at any depth — the server's
 * count, as the Context View's folded rows say it: asked about the closed containers drawn alone (so
 * the asks follow what is drawn, never what is loaded); a click steps through them, or opens the card
 * where they can't be listed; a staged edit beneath still says "changed inside"; the Display menu's
 * switch, a trace and Published say nothing.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { useBranchStore } from '@/store/branchStore'
import { useCanvasStore } from '@/store/canvas'
import { useChangeNavigatorStore } from '@/store/changeNavigatorStore'
import { usePreferencesStore } from '@/store/preferences'
import { useChangesInsideStore } from '@/features/versioning/hooks/useChangesInside'
import { buildChangeSet } from '@/features/versioning/model/changeModel'
import { chevronOf, mount, nodeEl, openDomain, press, resetBoard, settled, stageSystem, type VersioningAnswers } from './boardEditKit'

/** A draft past the tree's cap: its slim diff says how many it changes, its lists empty. */
const large: VersioningAnswers = (url) => (url.includes('/diff-vs-main')
  ? { added: [], removed: [], modified: [], tooLarge: { changed: 250_000, limit: 100_000 } }
  : undefined)

/** What the server says each container holds (`[added, modified, removed]`), and every container
 *  it was asked about. */
function holding(inside: Record<string, [number, number, number]>, steppable = false) {
  const asked: string[] = []
  const versions: VersioningAnswers = (url, body) => {
    if (!url.includes('/diff/inside')) return large(url, body)
    const urns = (body as { urns: string[] }).urns
    asked.push(...urns)
    return { inside: Object.fromEntries(urns.filter((u) => inside[u]).map((u) => [u, inside[u]])), steppable }
  }
  return { asked, versions }
}
/** The systems of a domain the board draws (its window: the first 12 in the server's order). */
const drawnSystems = (domain: string) => [...document.querySelectorAll<HTMLElement>('.react-flow__node[data-id]')]
  .map((el) => el.dataset.id!).filter((id) => id.startsWith(`${domain}/s:`) && !id.slice(domain.length + 1).includes('/'))
const badgeOf = (id: string) => nodeEl(id)?.querySelector<HTMLButtonElement>('[data-changes-inside]') ?? null
/** What a screen reader hears of a card beyond its name. */
const describedAs = (id: string) => document.getElementById(nodeEl(id)!.getAttribute('aria-describedby')!)?.textContent ?? ''

let showChangesInside: boolean | undefined
beforeEach(() => {
  localStorage.clear()
  // Its breakdown by type is still being counted: no change set yet.
  useBranchStore.setState({ activeChangeSet: null } as never)
  showChangesInside = usePreferencesStore.getState().showChangesInside
  usePreferencesStore.setState({ showChangesInside: true })
  useChangesInsideStore.setState({ scope: null, byName: new Map(), steppable: false })
})
afterEach(() => {
  useChangeNavigatorStore.getState().close()
  usePreferencesStore.setState({ showChangesInside })
  resetBoard()
})

describe('the board on a large draft', () => {
  it('Review & Save shows what the draft holds by its total, and offers to publish it, before its breakdown is counted', async () => {
    await mount({ draft: true, versions: large })
    // Nothing is staged: the tool row's Review & Save still opens, as the draft holds changes.
    const review = screen.getByRole('button', { name: /^Review & Save/ })
    await waitFor(() => expect(review).toBeEnabled())
    await act(async () => { fireEvent.click(review) })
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

describe('what a closed card holds, saved on the draft', () => {
  it('a closed card says how many: only the closed containers drawn are asked about', async () => {
    const server = holding({ 'd:1': [3, 1200, 0] })
    await mount({ draft: true, versions: server.versions, more: { systems: 20 } })
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    expect(badgeOf('d:1')).toHaveTextContent('1.2K')
    expect(badgeOf('d:0')).toBeNull()
    expect(describedAs('d:1')).toContain('1,203 saved changes inside')
    expect([...server.asked].sort()).toEqual(['d:0', 'd:1', 'd:2'])
    // Opening a domain of 20 systems draws 12 of them: those are asked about, the 8 behind the
    // window are not, and neither is the domain now open.
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(drawnSystems('d:0')).toHaveLength(12))
    await settled()
    await waitFor(() => expect(server.asked).toHaveLength(15))
    const asked = new Set(server.asked)
    const drawn = drawnSystems('d:0')
    for (const id of drawn) expect(asked.has(id)).toBe(true)
    for (let i = 0; i < 20; i++) if (!drawn.includes(`d:0/s:${i}`)) expect(asked.has(`d:0/s:${i}`)).toBe(false)
    expect(asked.size).toBe(15)
  }, 20000)

  it('one tab stop with the card: the count takes Tab only on the card that has it', async () => {
    const server = holding({ 'd:1': [0, 4, 0] })
    await mount({ draft: true, versions: server.versions })
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    expect(badgeOf('d:1')!.getAttribute('tabindex')).toBe('-1')
    expect(badgeOf('d:1')!.closest('.nodrag')).not.toBeNull()
  }, 20000)

  it('where the changes can’t be listed, the count opens the card', async () => {
    const server = holding({ 'd:1': [0, 4, 0] }, false)
    await mount({ draft: true, versions: server.versions })
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    await act(async () => { fireEvent.click(badgeOf('d:1')!) })
    await waitFor(() => expect(chevronOf('d:1').getAttribute('aria-expanded')).toBe('true'))
    expect(useChangeNavigatorStore.getState().active).toBe(false)
  }, 20000)

  it('where they can be listed, the count steps through them on the board, under that card', async () => {
    const server = holding({ 'd:1': [0, 4, 0] }, true)
    await mount({ draft: true, versions: server.versions })
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    await act(async () => { fireEvent.click(badgeOf('d:1')!) })
    const nav = useChangeNavigatorStore.getState()
    expect(nav.active).toBe(true)
    expect(nav.narrowed).toBe(true)
    expect(nav.scope).toBe('saved')
    expect(chevronOf('d:1').getAttribute('aria-expanded')).toBe('false')
  }, 20000)

  it('a staged edit beneath still says “changed inside” beside the count; saved changes alone, the count says it', async () => {
    const server = holding({ 'd:1': [0, 4, 0], 'd:2': [0, 2, 0] })
    await mount({ draft: true, versions: server.versions })
    await waitFor(() => expect(badgeOf('d:2')).not.toBeNull())
    // d:2 holds saved changes the board has loaded: the count says it, the mark on its edge only
    // zoomed out.
    await openDomain('d:2')
    act(() => useBranchStore.getState().setActiveChangeSet(buildSaved(['d:2/s:0'])))
    await act(async () => { fireEvent.click(chevronOf('d:2')) })
    await waitFor(() => expect(badgeOf('d:2')).not.toBeNull())
    expect(nodeEl('d:2')!.querySelector('.gx-changed-inside')?.classList.contains('gx-changed-inside--zoomed-out')).toBe(true)
    // d:1 holds a staged edit too: its mark stays, at every zoom.
    await stageSystem('d:1')
    await waitFor(() => expect(nodeEl('d:1')!.querySelector('.gx-changed-inside')).not.toBeNull())
    expect(nodeEl('d:1')!.querySelector('.gx-changed-inside')!.classList.contains('gx-changed-inside--zoomed-out')).toBe(false)
    expect(badgeOf('d:1')).not.toBeNull()
  }, 20000)

  it('nothing with the Display switch off, in a trace, or on Published', async () => {
    const server = holding({ 'd:1': [0, 4, 0] })
    await mount({ draft: true, versions: server.versions })
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    act(() => usePreferencesStore.setState({ showChangesInside: false }))
    await waitFor(() => expect(badgeOf('d:1')).toBeNull())
    const before = server.asked.length
    await openDomain('d:0')
    expect(server.asked).toHaveLength(before)
    act(() => usePreferencesStore.setState({ showChangesInside: true }))
    await waitFor(() => expect(badgeOf('d:1')).not.toBeNull())
    await act(async () => { useCanvasStore.getState().selectNode('d:2') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).not.toBeNull(), { timeout: 8000 })
    expect(document.querySelector('[data-changes-inside]')).toBeNull()
  }, 30000)

  it('on Published, nothing is asked', async () => {
    const server = holding({ 'd:1': [0, 4, 0] })
    await mount({ draft: false, versions: server.versions })
    await settled()
    expect(server.asked).toEqual([])
    expect(badgeOf('d:1')).toBeNull()
  }, 20000)
})

/** Changes saved on the draft, as the version bar loads them: each an edit of the entity named. */
function buildSaved(ids: string[]) {
  return buildChangeSet(ids.map((id) => ({
    entityId: id, urn: id, kind: 'node' as const, status: 'modified' as const, label: id, origin: { source: 'branch' as const, branchId: 'b1' },
  })))
}
