/**
 * useVisibleChangeStatuses — a draft too large to list rings the nodes the canvas has loaded: it asks
 * about each node once, at most 2,000 to a request, and then only about nodes newly loaded; it asks
 * again when the draft moves on, keeping the rings until the answers replace them; a node it failed
 * to ask about is asked about when nodes next load; and nothing is asked until it is wanted.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChangeIndexEntry } from '@/services/versioningApiService'

const api = vi.hoisted(() => ({ getChangeStatuses: vi.fn() }))
vi.mock('@/services/versioningApiService', async (orig) => ({
  ...(await orig<typeof import('@/services/versioningApiService')>()),
  ...api,
}))

import { useCanvasStore } from '@/store/canvas'
import { useVisibleChangeStatuses } from '../useVisibleChangeStatuses'

const node = (urn: string) => ({ id: urn, position: { x: 0, y: 0 }, data: { label: urn, urn, type: 'Table' } })
const load = (...urns: string[]) => act(() => { useCanvasStore.setState({ nodes: urns.map(node) as never }) })
const answer = (entries: ChangeIndexEntry[]) =>
  ({ origin: { branchId: 'br_1' }, entries, total: entries.length, truncated: true })
const asked = () => api.getChangeStatuses.mock.calls.map((c) => c[3])
const added = (id: string): ChangeIndexEntry => [id, 'n', 'a', 'Table']

function render(enabled = true, version = 1) {
  return renderHook((p: { enabled: boolean; version: number }) =>
    useVisibleChangeStatuses('ws1', 'g1', 'br_1', p), { initialProps: { enabled, version } })
}

beforeEach(() => {
  api.getChangeStatuses.mockReset()
  api.getChangeStatuses.mockResolvedValue(answer([]))
  useCanvasStore.setState({ nodes: [] as never })
})

describe('useVisibleChangeStatuses', () => {
  it('asks nothing until it is wanted', () => {
    load('a', 'b')
    const { result } = render(false)
    expect(result.current).toBeNull()
    expect(api.getChangeStatuses).not.toHaveBeenCalled()
  })

  it('asks about each loaded node once, then only about the nodes loaded since', async () => {
    api.getChangeStatuses.mockResolvedValueOnce(answer([added('a')]))
    load('a', 'b')
    const { result } = render()
    await waitFor(() => expect(result.current?.entries).toEqual([added('a')]))
    expect(result.current?.truncated).toBe(true)
    load('a', 'b', 'c')
    await waitFor(() => expect(asked()).toEqual([['a', 'b'], ['c']]))
    expect(api.getChangeStatuses.mock.calls[0].slice(0, 3)).toEqual(['ws1', 'g1', 'br_1'])
  })

  it('asks about at most 2,000 nodes to a request', async () => {
    load(...Array.from({ length: 4500 }, (_, i) => `n${i}`))
    render()
    await waitFor(() => expect(asked().map((names) => names.length)).toEqual([2000, 2000, 500]))
  })

  it('asks again when the draft moves on, its rings kept until the answers replace them', async () => {
    api.getChangeStatuses.mockResolvedValueOnce(answer([added('a')]))
    load('a', 'b')
    const { result, rerender } = render()
    await waitFor(() => expect(result.current?.entries).toEqual([added('a')]))
    let reply: (v: unknown) => void = () => {}
    api.getChangeStatuses.mockReturnValueOnce(new Promise((resolve) => { reply = resolve }))
    rerender({ enabled: true, version: 2 })
    await waitFor(() => expect(asked()).toEqual([['a', 'b'], ['a', 'b']]))
    expect(result.current?.entries).toEqual([added('a')])           // still ringed while it asks
    await act(async () => { reply(answer([['b', 'n', 'm', 'Table']])) })
    expect(result.current?.entries).toEqual([['b', 'n', 'm', 'Table']])
  })

  it('asks again about nodes it failed to ask about, when nodes next load', async () => {
    api.getChangeStatuses.mockRejectedValueOnce(Object.assign(new Error('busy'), { status: 503 }))
    load('a')
    render()
    await waitFor(() => expect(asked()).toEqual([['a']]))
    load('a', 'd')
    await waitFor(() => expect(asked()).toEqual([['a'], ['a', 'd']]))
  })
})
