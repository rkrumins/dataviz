/**
 * Review & Save names a relationship by its two ends, says its type as a reader knows it, and where
 * each end sits — closed, on one line; opened, on a From / To card. A reverse is shown as it will be
 * saved. Turned off (Display › Relationships), no path is asked for or shown; the names stay.
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: (opts: { count: number; getItemKey?: (i: number) => string | number }) => ({
    getVirtualItems: () => Array.from({ length: opts.count }, (_, index) => ({
      index, key: opts.getItemKey ? opts.getItemKey(index) : index, start: index * 52, size: 52,
    })),
    getTotalSize: () => opts.count * 52,
    scrollToIndex: () => undefined,
    measureElement: () => undefined,
  }),
}))
const h = vi.hoisted(() => ({ provider: null as Record<string, unknown> | null }))
vi.mock('@/providers/GraphProviderContext', async (original) => ({
  ...(await original<typeof import('@/providers/GraphProviderContext')>()),
  useGraphProviderIfAvailable: () => h.provider,
}))

import { StagedChangesPanel } from '../StagedChangesPanel'
import { useStagedChangesStore, type StagedChange } from '@/store/stagedChangesStore'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { usePreferencesStore } from '@/store/preferences'
import { forgetAncestry } from '@/hooks/usePlacementAncestry'

const NAMES: Record<string, string> = { 'urn:platform': 'Platform', 'urn:db': 'Sales DB', 'urn:finance': 'Finance' }
const CHAINS: Record<string, string[]> = { 'urn:orders': ['urn:db', 'urn:platform'], 'urn:revenue': ['urn:finance'] }
const node = (urn: string, label: string, type: string) =>
  ({ id: urn, type: 'generic', position: { x: 0, y: 0 }, data: { label, type, urn } }) as unknown as LineageNode

const edge = (type: StagedChange['type'], e = { source: 'urn:orders', target: 'urn:revenue', edgeType: 'FEEDS' }): StagedChange => ({
  id: `c-${type}`, type, targetId: 'edge-1', timestamp: 0, summary: `${type} edge`,
  ...(type === 'create_edge' ? { after: e } : { before: { edge: e } }),
}) as StagedChange

const list = () => screen.getByRole('list', { name: 'Staged changes' })
const row = () => within(list()).getAllByRole('button').find((b) => b.id.startsWith('review-row-'))!

beforeEach(() => {
  forgetAncestry()
  h.provider = {
    getAncestorChains: vi.fn(async (urns: string[]) => Object.fromEntries(urns.filter((u) => u in CHAINS).map((u) => [u, CHAINS[u]]))),
    getNodes: vi.fn(async ({ urns }: { urns: string[] }) => urns.map((urn) => ({ urn, displayName: NAMES[urn] ?? urn, entityType: 'folder' }))),
  }
  useCanvasStore.setState({ nodes: [node('urn:orders', 'Orders', 'table'), node('urn:revenue', 'Revenue', 'metric')], edges: [] })
  usePreferencesStore.setState({ showEndPaths: true })
  useStagedChangesStore.setState({
    changes: [edge('create_edge')], past: [], redoStack: [], isReviewPanelOpen: true, applyStatus: 'idle', lastApplyResult: null,
  } as never)
})

describe('Review & Save — a relationship', () => {
  it('is named by its ends, its type said as a reader knows it, and where each end sits', async () => {
    render(<StagedChangesPanel onConfirm={() => {}} />)
    expect(row()).toHaveTextContent(/Orders\s*to\s*Revenue/)
    // The sentence says the type as the chip does, not as the data spells it.
    expect(row()).toHaveTextContent('as feeds')
    expect(row()).not.toHaveTextContent('as FEEDS')
    const sub = within(list()).getByTestId('edge-sub')
    expect(sub).toHaveTextContent('Feeds')
    await waitFor(() => expect(within(sub).getAllByTestId('entity-path').map((p) => p.textContent)).toEqual(['Platform › Sales DB', 'Finance']))
  })

  it('opened, shows its two ends on a From / To card — named, typed and placed', async () => {
    render(<StagedChangesPanel onConfirm={() => {}} />)
    expect(row()).toHaveAttribute('aria-expanded', 'true')   // one change: opened already
    const card = await within(list()).findByTestId('relationship-ends')
    expect(card).toHaveTextContent(/From.*Orders.*Feeds.*To.*Revenue/)
    await waitFor(() => expect(within(card).getAllByTestId('entity-path').map((p) => p.textContent)).toEqual(['Platform › Sales DB', 'Finance']))
  })

  it('a reverse is shown as it will be saved, running the other way', async () => {
    useStagedChangesStore.setState({ changes: [edge('reverse_edge')] } as never)
    render(<StagedChangesPanel onConfirm={() => {}} />)
    expect(row()).toHaveAttribute('aria-expanded', 'true')   // one change: opened already
    const card = await within(list()).findByTestId('relationship-ends')
    expect(card).toHaveTextContent(/From.*Revenue.*To.*Orders/)
    expect(card).toHaveTextContent('Reversed — it ran from Orders to Revenue')
  })

  it('with paths turned off, asks nothing and shows no path — the names stay', async () => {
    usePreferencesStore.setState({ showEndPaths: false })
    render(<StagedChangesPanel onConfirm={() => {}} />)
    expect(row()).toHaveAttribute('aria-expanded', 'true')   // one change: opened already
    const card = await within(list()).findByTestId('relationship-ends')
    expect(card).toHaveTextContent(/Orders.*Revenue/)
    expect(within(list()).queryAllByTestId('entity-path')).toHaveLength(0)
    await new Promise((r) => setTimeout(r, 10))
    expect(h.provider!.getAncestorChains).not.toHaveBeenCalled()
  })
})
