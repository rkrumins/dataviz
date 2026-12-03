/**
 * One bad node must not stop — or falsely fail — the rest of a walk.
 *
 * REPORTED LIVE: "Part of the lineage could not be loaded" for some entities
 * and not others. The driver re-seeds up to `WALK_BATCH_SIZE` cut/depth
 * anchors per direction under ONE status key; a single anchor the server could
 * not answer failed the whole batch, the key's error stopped that direction
 * for good, and Retry re-sent the identical batch to fail the same way. Which
 * entities showed it was simply which flows reached such a node.
 *
 * Pinned here: a failed bulk ISOLATES the bad anchor (halving down to it)
 * while everything else drains; an outage still stops, bounded; a page that
 * stalled is never followed by its cursor; a follow-up chain stops at the
 * failsafe as a FAILED step; the banner counts failed steps, not owed ones;
 * and the failure flag no longer depends on which leg landed last.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderHook, waitFor, act } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { useLensWalk, WALK_ISOLATION_ATTEMPTS, WALK_REQUEST_FAILSAFE } from '../useLensWalk'
import { mergeClosures, toLensClosure } from '@/components/canvas/context-view/lens/closure-adapter'
import type { GraphDataProvider, TraceV2Result, LensClosureExtras, GraphNode } from '@/providers/GraphDataProvider'

type Res = TraceV2Result & LensClosureExtras
type Req = Record<string, unknown>

const gn = (urn: string): GraphNode => ({ urn, displayName: urn, entityType: 'column', properties: {} })
const f = (urn: string) => ({ urn, level: 0, entityType: 'column' })
const cut = (urn: string) => ({ urn, totalCount: 1, nextCursor: null, reason: 'cut' as const })

function page(overrides: Partial<Res> & { focus: Res['focus'] }): Res {
  return {
    nodes: [], edges: [], containmentEdges: [],
    upstreamUrns: new Set(), downstreamUrns: new Set(),
    effectiveLevel: 0, isInherited: false, inheritedFromUrn: null,
    truncated: false, truncationReason: null,
    frontierUp: [], frontierDown: [], seedTruncated: false,
    ...overrides,
  }
}

function provider(impl: (req: Req) => Res | Promise<Res>) {
  const traceClosure = vi.fn(async (req: Req) => impl(req))
  return { provider: { traceClosure } as unknown as GraphDataProvider, traceClosure }
}

const fine = (tc: { mock: { calls: unknown[][] } }) =>
  tc.mock.calls.map(c => c[0] as Req).filter(r => r.grain !== 'coarse')
const bulks = (tc: { mock: { calls: unknown[][] } }) => fine(tc).filter(r => Array.isArray(r.seedUrns))

/** Focus `a` whose first page leaves `anchors` cut downstream. */
function firstPage(anchors: string[]): Res {
  return page({
    focus: f('a'), nodes: [gn('a'), ...anchors.map(gn)],
    truncated: true, truncationReason: 'max_nodes', frontierDown: anchors.map(cut),
  })
}

/** A bulk answered in full: each seed's one partner, nothing left owed. */
const answered = (req: Req) => page({
  focus: f(req.urn as string), nodes: (req.seedUrns as string[]).map(s => gn(`${s}_partner`)),
})

describe('a failed bulk re-seed isolates the anchor that fails it', () => {
  it('drains every other anchor, quarantines only the bad one, and Retry re-sends only it', async () => {
    const { provider: p, traceClosure } = provider(req => {
      if (!req.seedUrns) return firstPage(['b', 'c', 'd', 'e'])
      if ((req.seedUrns as string[]).includes('c')) throw new Error('500: GraphEdge targetUrn')
      return answered(req)
    })
    const { result } = renderHook(() => useLensWalk('a', p, 1, false))
    await waitFor(() => expect(result.current.walkProgressFor('a')?.phase).toBe('error'))
    await new Promise(r => setTimeout(r, 30))

    const entry = result.current.walkFor('a')!
    const urns = new Set(entry.model.nodes.map(n => n.urn))
    for (const ok of ['b', 'd', 'e']) expect(urns.has(`${ok}_partner`)).toBe(true)
    expect(entry.extendStatus.get('down:c')).toBe('error')
    expect([...entry.extendStatus.keys()].filter(k => k.startsWith('bulk:'))).toEqual([])
    expect(result.current.walkProgressFor('a')!.pending).toBe(1)
    // [b,c,d,e] ✗ → [b,c] ✗ → [b] ✓ → [c,d] ✗ → [c] ✗ → [d,e] ✓
    expect(bulks(traceClosure).map(r => r.seedUrns)).toEqual([
      ['b', 'c', 'd', 'e'], ['b', 'c'], ['b'], ['c', 'd'], ['c'], ['d', 'e'],
    ])

    act(() => result.current.retryWalk('a'))
    await waitFor(() => expect(bulks(traceClosure)).toHaveLength(7))
    expect(bulks(traceClosure)[6]!.seedUrns).toEqual(['c'])
    await waitFor(() => expect(result.current.walkProgressFor('a')?.phase).toBe('error'))
  })

  it('an outage (every bulk fails) stops after WALK_ISOLATION_ATTEMPTS, far short of the failsafe', async () => {
    const anchors = Array.from({ length: 20 }, (_, i) => `n${String(i).padStart(2, '0')}`)
    const { provider: p, traceClosure } = provider(req => {
      if (!req.seedUrns) return firstPage(anchors)
      throw new Error('503')
    })
    const { result } = renderHook(() => useLensWalk('a', p, 1, false))
    await waitFor(() => expect(result.current.walkProgressFor('a')?.phase).toBe('error'))
    await new Promise(r => setTimeout(r, 50))
    expect(bulks(traceClosure)).toHaveLength(WALK_ISOLATION_ATTEMPTS + 1)
    expect(result.current.walkProgressFor('a')!.requests).toBeLessThan(WALK_REQUEST_FAILSAFE)
  })

  it('a stalled page that carries a seed cursor is not followed — it is a failed step', async () => {
    const { provider: p, traceClosure } = provider(req => {
      if (!req.seedUrns) return firstPage(['b'])
      return page({
        focus: f('b'), nodes: [], truncated: true, truncationReason: 'timeout',
        seedTruncated: true, seedCursor: 's:b9', frontierDown: [cut('b')],
      })
    })
    const { result } = renderHook(() => useLensWalk('a', p, 1, false))
    await waitFor(() => expect(result.current.walkProgressFor('a')?.phase).toBe('error'))
    await new Promise(r => setTimeout(r, 50))
    expect(fine(traceClosure).some(r => r.seedCursor)).toBe(false)
    expect(result.current.walkFor('a')!.extendStatus.get('down:b')).toBe('error')
  })

  it('a no-growth ancestors_failed page stalls instead of being re-sent until the failsafe', async () => {
    const { provider: p, traceClosure } = provider(req => {
      if (!req.seedUrns) return firstPage(['b'])
      return page({ focus: f('b'), truncated: true, truncationReason: 'ancestors_failed', frontierDown: [cut('b')] })
    })
    const { result } = renderHook(() => useLensWalk('a', p, 1, false))
    await waitFor(() => expect(result.current.walkProgressFor('a')?.phase).toBe('error'))
    await new Promise(r => setTimeout(r, 50))
    expect(fine(traceClosure)).toHaveLength(2)
  })

  it('a seed-cursor follow-up chain stops at the request failsafe, as a failed step', async () => {
    let n = 0
    const { provider: p, traceClosure } = provider(req => {
      if (req.urn === 'a' && !req.seedUrns) return page({ focus: f('a'), nodes: [gn('a'), gn('b')] })
      n += 1     // every page brings something new and still owes more: never stalls
      return page({ focus: f('b'), nodes: [gn(`b${n}`)], seedTruncated: true, seedCursor: `s:b${n}` })
    })
    const { result } = renderHook(() => useLensWalk('a', p, 1, false))
    await waitFor(() => expect(result.current.walkFor('a')?.status).toBe('done'))
    act(() => result.current.extend('b', 'down', ['b']))
    await waitFor(
      () => expect(result.current.walkFor('a')!.extendStatus.get('down:b')).toBe('error'),
      { timeout: 25000 },
    )
    const sent = fine(traceClosure).length
    await new Promise(r => setTimeout(r, 50))
    expect(fine(traceClosure)).toHaveLength(sent)                       // it stopped
    expect(result.current.walkProgressFor('a')!.requests).toBeGreaterThanOrEqual(WALK_REQUEST_FAILSAFE)
    expect(result.current.walkProgressFor('a')!.requests).toBeLessThan(WALK_REQUEST_FAILSAFE + 5)
  }, 30000)
})

describe('the failure flag is the walk’s own, whichever leg lands last', () => {
  const coarse = (reason: string | null) => page({
    focus: f('a'), nodes: [gn('a'), gn('P')], truncated: reason !== null, truncationReason: reason, grain: 'coarse',
  } as never)
  const finePage = (reason: string | null) => page({
    focus: f('a'), nodes: [gn('a'), gn('b')], truncated: reason !== null, truncationReason: reason,
  })
  const ctx = { rootUrn: 'a', direction: 'both' as const }

  it('a coarse page that lost something does not fail a clean walk', () => {
    const walk = toLensClosure(finePage(null), 'a')
    const merged = mergeClosures(walk, coarse('nodes_failed'), { ...ctx, authoritative: false })
    expect(merged.truncated).toBe(false)
    expect(merged.truncationReason).toBeNull()
  })

  it('a clean coarse page landing last does not clear the fine page’s failure', () => {
    const walk = toLensClosure(finePage('nodes_failed'), 'a')
    const merged = mergeClosures(walk, coarse(null), { ...ctx, authoritative: false })
    expect(merged.truncated).toBe(true)
    expect(merged.truncationReason).toBe('nodes_failed')
  })

  it('the same two pages give the same flag in either order', () => {
    const fineFirst = mergeClosures(toLensClosure(finePage('timeout'), 'a'), coarse(null), { ...ctx, authoritative: false })
    const coarseFirst = mergeClosures(toLensClosure(coarse(null), 'a'), finePage('timeout'), ctx)
    expect([fineFirst.truncated, fineFirst.truncationReason]).toEqual([coarseFirst.truncated, coarseFirst.truncationReason])
  })
})

describe('the trace dock’s notice speaks only for a failed step or the checkpoint', () => {
  // Source-level, the idiom of `dataLoadsDockWiring.test.ts`: this feed
  // cannot be reached in jsdom without mounting the whole canvas. It is the
  // dock adapter's, which the Context View and the Graph board both call.
  const canvas = readFileSync(resolve(__dirname, '../lib/nativeDockTrace.ts'), 'utf8')

  it('is not raised by the model merely owing more (which is every normal walk)', () => {
    const at = canvas.indexOf('lineageResult: null,')
    expect(at).toBeGreaterThan(-1)
    const block = canvas.slice(at, canvas.indexOf('truncationReason:', at))
    expect(block).toMatch(/truncated: tracePhase === 'checkpoint' \|\| tracePhase === 'error',/)
    expect(block).not.toContain('traceModel.truncated')
  })
})
