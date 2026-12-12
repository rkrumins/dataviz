/**
 * The ancestry cache is shared for the session, per data source: what one caller asked is not asked
 * again by another, nor when a row remounts; what callers ask within one render goes in one batch;
 * an entity the data source doesn't answer for is null (no path), not "…" for ever; a save forgets.
 */
import { renderHook, waitFor } from '@testing-library/react'
import { act } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ provider: null as Record<string, unknown> | null }))
vi.mock('@/providers/GraphProviderContext', async (original) => ({
  ...(await original<typeof import('@/providers/GraphProviderContext')>()),
  useGraphProviderIfAvailable: () => h.provider,
}))

import { forgetAncestry, useAncestry, usePlacementAncestry } from '../usePlacementAncestry'

const CHAINS: Record<string, string[]> = { orders: ['schema', 'db'], revenue: ['finance'], db: [] }
const makeProvider = () => ({
  getAncestorChains: vi.fn(async (urns: string[]) => Object.fromEntries(urns.filter((u) => u in CHAINS).map((u) => [u, CHAINS[u]]))),
  getNodes: vi.fn(async ({ urns }: { urns: string[] }) => urns.map((urn) => ({ urn, displayName: urn.toUpperCase(), entityType: 't' }))),
})
const asked = () => (h.provider!.getAncestorChains as ReturnType<typeof vi.fn>).mock.calls.map(([urns]) => [...urns].sort())

beforeEach(() => {
  forgetAncestry()
  h.provider = makeProvider()
})

describe('the shared ancestry cache', () => {
  it('asks once for what two callers ask within one render', async () => {
    const { result } = renderHook(() => [usePlacementAncestry(['orders']), usePlacementAncestry(['revenue'])])
    await waitFor(() => expect(result.current[1].size).toBe(1))
    expect(asked()).toEqual([['orders', 'revenue']])
    expect(result.current[0].get('orders')?.map((a) => a.displayName)).toEqual(['DB', 'SCHEMA'])
  })

  it('does not ask again when a caller remounts, or another asks for the same entity', async () => {
    const first = renderHook(() => usePlacementAncestry(['orders']))
    await waitFor(() => expect(first.result.current.size).toBe(1))
    first.unmount()
    const again = renderHook(() => usePlacementAncestry(['orders']))
    expect(again.result.current.get('orders')).toBeDefined()
    expect(asked()).toHaveLength(1)
  })

  it('returns only what each caller asked for', async () => {
    const { result } = renderHook(() => [usePlacementAncestry(['orders']), usePlacementAncestry(['revenue'])])
    await waitFor(() => expect(result.current[0].size).toBe(1))
    expect([...result.current[0].keys()]).toEqual(['orders'])
  })

  it('an entity the data source does not answer for has no path — null, not unknown', async () => {
    const { result } = renderHook(() => ({ all: useAncestry(['gone', 'db']), placed: usePlacementAncestry(['gone', 'db']) }))
    await waitFor(() => expect(result.current.all.size).toBe(2))
    expect(result.current.all.get('gone')).toBeNull()
    expect(result.current.all.get('db')).toEqual([])
    expect(result.current.placed.has('gone')).toBe(false)
  })

  it('keeps one data source’s answers from another', async () => {
    const one = renderHook(() => usePlacementAncestry(['orders']))
    await waitFor(() => expect(one.result.current.size).toBe(1))
    h.provider = makeProvider()
    const other = renderHook(() => usePlacementAncestry(['orders']))
    expect(other.result.current.size).toBe(0)
    await waitFor(() => expect(other.result.current.size).toBe(1))
    expect(asked()).toEqual([['orders']])
  })

  it('asks again after a save forgets every answer', async () => {
    const { result } = renderHook(() => usePlacementAncestry(['orders']))
    await waitFor(() => expect(result.current.size).toBe(1))
    act(() => forgetAncestry())
    await waitFor(() => expect(asked()).toHaveLength(2))
    await waitFor(() => expect(result.current.size).toBe(1))
  })

  it('has no path for what it cannot ask about — no data source, or a logical id', () => {
    const logical = renderHook(() => useAncestry(['logical:group', 'orders']))
    expect(logical.result.current.get('logical:group')).toBeNull()
    expect(logical.result.current.has('orders')).toBe(false)
    h.provider = null
    const none = renderHook(() => useAncestry(['orders']))
    expect(none.result.current.get('orders')).toBeNull()
  })
})
