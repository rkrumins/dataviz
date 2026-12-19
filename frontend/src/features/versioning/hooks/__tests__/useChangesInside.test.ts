/**
 * useChangesInside — on a draft, the canvas asks how many saved changes sit beneath each container it
 * has loaded: containers only, at most 2,000 to a request, each once per version of the draft. It asks
 * again while the counts are still being made, stops when they could not be, keeps old counts until
 * new answers replace them, and clears what it holds when no longer wanted.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ getChangesInside: vi.fn() }))
vi.mock('@/services/versioningApiService', async (orig) => ({
  ...(await orig<typeof import('@/services/versioningApiService')>()),
  ...api,
}))

import { useCanvasStore } from '@/store/canvas'
import { useChangesInside, useChangesInsideStore } from '../useChangesInside'

const node = (urn: string, childCount?: number) =>
  ({ id: urn, position: { x: 0, y: 0 }, data: { label: urn, urn, type: 'Schema', childCount } })
const load = (...nodes: ReturnType<typeof node>[]) => act(() => { useCanvasStore.setState({ nodes: nodes as never }) })
const asked = () => api.getChangesInside.mock.calls.map((c) => c[3])
const held = () => Object.fromEntries(useChangesInsideStore.getState().byName)
const answer = (inside: Record<string, [number, number, number]>, steppable = true) => ({ inside, steppable })

function render(enabled = true, version = 1) {
  return renderHook((p: { enabled: boolean; version: number }) =>
    useChangesInside('ws1', 'g1', 'br_1', p), { initialProps: { enabled, version } })
}

beforeEach(() => {
  api.getChangesInside.mockReset()
  api.getChangesInside.mockResolvedValue(answer({}))
  useCanvasStore.setState({ nodes: [] as never })
  useChangesInsideStore.setState({ scope: null, byName: new Map(), steppable: false })
})

afterEach(() => { vi.useRealTimers() })

describe('useChangesInside', () => {
  it('asks nothing until it is wanted', () => {
    load(node('db'))
    render(false)
    expect(api.getChangesInside).not.toHaveBeenCalled()
  })

  it('asks about containers only: a row with no children holds no change', async () => {
    load(node('db'), node('t1', 0), node('s', 3))
    render()
    await waitFor(() => expect(asked()).toEqual([['db', 's']]))
    expect(api.getChangesInside.mock.calls[0].slice(0, 3)).toEqual(['ws1', 'g1', 'br_1'])
  })

  it('asks about at most 2,000 containers to a request', async () => {
    load(...Array.from({ length: 4500 }, (_, i) => node(`n${i}`)))
    render()
    await waitFor(() => expect(asked().map((names) => names.length)).toEqual([2000, 2000, 500]))
  })

  it('holds each container’s counts, asking only about containers loaded since', async () => {
    api.getChangesInside.mockResolvedValueOnce(answer({ db: [2, 1, 0] }, false))
    load(node('db'), node('s'))
    render()
    await waitFor(() => expect(held()).toEqual({ db: [2, 1, 0] }))
    expect(useChangesInsideStore.getState().steppable).toBe(false)
    load(node('db'), node('s'), node('x'))
    await waitFor(() => expect(asked()).toEqual([['db', 's'], ['x']]))
  })

  it('asks again when the draft moves on, its counts kept until the answers replace them', async () => {
    api.getChangesInside.mockResolvedValueOnce(answer({ db: [2, 1, 0] }))
    load(node('db'), node('s'))
    const { rerender } = render()
    await waitFor(() => expect(held()).toEqual({ db: [2, 1, 0] }))
    let reply: (v: unknown) => void = () => {}
    api.getChangesInside.mockReturnValueOnce(new Promise((resolve) => { reply = resolve }))
    rerender({ enabled: true, version: 2 })
    await waitFor(() => expect(asked()).toEqual([['db', 's'], ['db', 's']]))
    expect(held()).toEqual({ db: [2, 1, 0] })                      // still counted while it asks
    await act(async () => { reply(answer({ s: [0, 0, 4] })) })
    expect(held()).toEqual({ s: [0, 0, 4] })                       // db's changes were published
  })

  it('asks again while the counts are still being made', async () => {
    vi.useFakeTimers()
    api.getChangesInside.mockRejectedValueOnce(Object.assign(new Error('busy'), { status: 503 }))
    api.getChangesInside.mockResolvedValueOnce(answer({ db: [5, 0, 0] }))
    load(node('db'))
    render()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(api.getChangesInside).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(api.getChangesInside).toHaveBeenCalledTimes(2)
    expect(held()).toEqual({ db: [5, 0, 0] })
  })

  it('stops when the counts could not be made, and asks again when nodes next load', async () => {
    api.getChangesInside.mockRejectedValueOnce(
      Object.assign(new Error('failed'), { status: 503, type: 'change_list_failed' }))
    load(node('db'))
    render()
    await waitFor(() => expect(api.getChangesInside).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(held()).toEqual({})
    load(node('db'), node('s'))
    await waitFor(() => expect(asked()).toEqual([['db'], ['db', 's']]))
  })

  it('given the containers to ask about, asks about those alone — a landing in the store asks nothing', async () => {
    load(node('db'), node('s'), node('t'))
    const { rerender } = renderHook((p: { containers: readonly string[] }) =>
      useChangesInside('ws1', 'g1', 'br_1', { enabled: true, version: 1, containers: p.containers }),
    { initialProps: { containers: ['s'] } })
    await waitFor(() => expect(asked()).toEqual([['s']]))
    load(node('db'), node('s'), node('t'), node('x'))
    await act(async () => {})
    expect(asked()).toEqual([['s']])
    // A canvas drawing more names more: only the new one is asked about.
    rerender({ containers: ['s', 't'] })
    await waitFor(() => expect(asked()).toEqual([['s'], ['t']]))
  })

  it('asks no more once its canvas closes: a retry still due is never sent', async () => {
    vi.useFakeTimers()
    api.getChangesInside.mockRejectedValueOnce(Object.assign(new Error('busy'), { status: 503 }))
    load(node('db'))
    const { unmount } = render()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(api.getChangesInside).toHaveBeenCalledTimes(1)
    unmount()
    // The next canvas, on another draft, holds the counts now.
    useChangesInsideStore.setState({ scope: 'ws1|g2|br_2', byName: new Map([['x', [1, 0, 0]]]), steppable: true })
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(api.getChangesInside).toHaveBeenCalledTimes(1)
    expect(useChangesInsideStore.getState().scope).toBe('ws1|g2|br_2')
  })

  it('writes nothing once its canvas closes: an answer still on its way leaves the next canvas’s counts alone', async () => {
    let reply: (v: unknown) => void = () => {}
    api.getChangesInside.mockReturnValueOnce(new Promise((resolve) => { reply = resolve }))
    load(node('db'))
    const { unmount } = render()
    await waitFor(() => expect(api.getChangesInside).toHaveBeenCalledTimes(1))
    unmount()
    useChangesInsideStore.setState({ scope: 'ws1|g2|br_2', byName: new Map([['x', [1, 0, 0]]]), steppable: true })
    await act(async () => { reply(answer({ db: [9, 9, 9] })) })
    expect(useChangesInsideStore.getState().scope).toBe('ws1|g2|br_2')
    expect(held()).toEqual({ x: [1, 0, 0] })
  })

  it('clears what it holds when no longer wanted', async () => {
    api.getChangesInside.mockResolvedValueOnce(answer({ db: [1, 0, 0] }))
    load(node('db'))
    const { rerender } = render()
    await waitFor(() => expect(held()).toEqual({ db: [1, 0, 0] }))
    rerender({ enabled: false, version: 1 })
    expect(held()).toEqual({})
    expect(useChangesInsideStore.getState().scope).toBeNull()
  })
})
