/**
 * useEndpointPaths — where each end of a relationship sits: a saved end is asked of the data
 * source; a staged end (which no server knows) climbs the canvas's containment links up to the
 * first saved container, and the data source says what is above that.
 */
import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'

const h = vi.hoisted(() => ({ provider: null as Record<string, unknown> | null }))
vi.mock('@/providers/GraphProviderContext', async (original) => ({
  ...(await original<typeof import('@/providers/GraphProviderContext')>()),
  useGraphProviderIfAvailable: () => h.provider,
}))
vi.mock('@/hooks/useViewSchema', () => ({ useViewContainmentEdgeTypes: () => ['CONTAINS'] }))

import { useEndpointPaths } from '../useEndpointPaths'

const node = (id: string, label: string): LineageNode =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { label, type: 'dataset', urn: id } }) as unknown as LineageNode
const contains = (source: string, target: string): LineageEdge =>
  ({ id: `${source}>${target}`, source, target, data: { edgeType: 'CONTAINS' } }) as LineageEdge

const NAMES: Record<string, string> = { platform: 'Platform', db: 'Sales DB', schema: 'Public' }
// Parent first, as the data source answers.
const CHAINS: Record<string, string[]> = { orders: ['schema', 'db', 'platform'], schema: ['db', 'platform'], platform: [] }

beforeEach(() => {
  h.provider = {
    getAncestorChains: vi.fn(async (urns: string[]) => Object.fromEntries(urns.filter((u) => u in CHAINS).map((u) => [u, CHAINS[u]]))),
    getNodes: vi.fn(async ({ urns }: { urns: string[] }) => urns.map((urn) => ({ urn, displayName: NAMES[urn] ?? urn, entityType: 't' }))),
  }
  useCanvasStore.setState({ nodes: [], edges: [] })
})

const names = (path: readonly { displayName: string }[] | null | undefined) => path?.map((a) => a.displayName)

describe('useEndpointPaths', () => {
  it('asks the data source where a saved end sits, top first; a root sits nowhere', async () => {
    const { result } = renderHook(() => useEndpointPaths(IDS_SAVED))
    await waitFor(() => expect(result.current.size).toBe(2))
    expect(names(result.current.get('orders'))).toEqual(['Platform', 'Sales DB', 'Public'])
    expect(result.current.get('platform')).toEqual([])
  })

  it('leaves an end it has not heard about unknown — never a wrong path', () => {
    const { result } = renderHook(() => useEndpointPaths(IDS_SAVED))
    expect(result.current.get('orders')).toBeUndefined()
  })

  it('climbs a staged end through the canvas to its first saved container, and asks only for that', async () => {
    useCanvasStore.setState({
      nodes: [node('schema', 'Public'), node('urn:staged:folder', 'New folder'), node('urn:staged:t', 'New table')],
      edges: [contains('schema', 'urn:staged:folder'), contains('urn:staged:folder', 'urn:staged:t')],
    })
    const { result } = renderHook(() => useEndpointPaths(IDS_STAGED))
    await waitFor(() => expect(result.current.get('urn:staged:t')).toBeDefined())
    expect(names(result.current.get('urn:staged:t'))).toEqual(['Platform', 'Sales DB', 'Public', 'New folder'])
    const asked = (h.provider!.getAncestorChains as ReturnType<typeof vi.fn>).mock.calls.flatMap(([urns]) => urns)
    expect(asked).toEqual(['schema'])
  })

  it('a staged end under nothing saved sits under its staged containers alone', () => {
    useCanvasStore.setState({
      nodes: [node('urn:staged:folder', 'New folder'), node('urn:staged:t', 'New table')],
      edges: [contains('urn:staged:folder', 'urn:staged:t')],
    })
    const { result } = renderHook(() => useEndpointPaths(IDS_STAGED))
    expect(names(result.current.get('urn:staged:t'))).toEqual(['New folder'])
  })
})

const IDS_SAVED = ['orders', 'platform']
const IDS_STAGED = ['urn:staged:t']

describe('useEndpointPaths — the reader turned paths off', () => {
  it('asks nothing, and says nothing of where either end sits', async () => {
    const { usePreferencesStore } = await import('@/store/preferences')
    usePreferencesStore.setState({ showEndPaths: false })
    try {
      const { result } = renderHook(() => useEndpointPaths(IDS_SAVED))
      expect(result.current.get('orders')).toBeNull()
      await new Promise((r) => setTimeout(r, 10))
      expect(h.provider!.getAncestorChains).not.toHaveBeenCalled()
    } finally {
      usePreferencesStore.setState({ showEndPaths: true })
    }
  })

  it('the hover tip has its own switch, under the first', async () => {
    const { usePreferencesStore } = await import('@/store/preferences')
    usePreferencesStore.setState({ showEndPathsOnHover: false })
    try {
      const hover = renderHook(() => useEndpointPaths(IDS_SAVED, 'hover'))
      expect(hover.result.current.get('orders')).toBeNull()
      const lists = renderHook(() => useEndpointPaths(IDS_SAVED))
      await waitFor(() => expect(lists.result.current.get('orders')).toBeTruthy())
    } finally {
      usePreferencesStore.setState({ showEndPathsOnHover: true })
    }
  })
})
