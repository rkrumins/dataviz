/**
 * The trace dock over the native walk (`nativeDockTrace`): what the walk overrides on the
 * dormant legacy hook, and that the dock's controls only ever narrow what is drawn or carry the
 * walk on — never ask the legacy hook for a fetch.
 */
import { describe, expect, it, vi } from 'vitest'
import type { LensWalkModel } from '@/components/canvas/context-view/lens/closure-adapter'
import { nativeDockTrace, type NativeDockTraceInput } from '../lib/nativeDockTrace'
import { FULL_WALK_INITIAL_DEPTH } from '../useLensWalk'
import type { UseUnifiedTraceResult } from '../useUnifiedTrace'

const legacySetConfig = vi.fn()
const legacyRetrace = vi.fn()
const base = {
  isTracing: false,
  focusId: null,
  config: { upstreamDepth: 3, downstreamDepth: 3, includeColumnLineage: true },
  setConfig: legacySetConfig,
  retrace: legacyRetrace,
  statistics: { totalNodes: 0, upstreamCount: 0, downstreamCount: 0, totalEdges: 0, edgeTypes: ['TRANSFORMS'], isInherited: false },
} as unknown as UseUnifiedTraceResult

const model = {
  nodes: [{ urn: 'urn:a' }, { urn: 'urn:b' }, { urn: 'urn:c' }],
  upstreamUrns: new Set(['urn:b']),
  downstreamUrns: new Set(['urn:c']),
  lineageEdges: [{ id: 'e1', sourceUrn: 'urn:b', targetUrn: 'urn:a' }, { sourceUrn: 'urn:a', targetUrn: 'urn:c' }],
  truncationReason: null,
} as unknown as LensWalkModel

function input(over: Partial<NativeDockTraceInput> = {}): NativeDockTraceInput {
  return {
    base,
    focusId: 'a',
    model,
    walk: { walkEntry: { status: 'success' } as never, progress: { phase: 'done' } as never, retryWalk: vi.fn(), continuePastCheckpoint: vi.fn() },
    upstreamCount: 1,
    downstreamCount: 1,
    showUpstream: true,
    showDownstream: false,
    setShowUpstream: vi.fn(),
    setShowDownstream: vi.fn(),
    depthUp: 2,
    depthDown: 4,
    setDepths: vi.fn(),
    history: [],
    jumpToHistoryEntry: vi.fn(),
    clearHistory: vi.fn(),
    ...over,
  }
}

describe('nativeDockTrace', () => {
  it('reads the trace from the walk: its focus, its reach and the sides and depths on screen', () => {
    const dock = nativeDockTrace(input())
    expect(dock.isTracing).toBe(true)
    expect(dock.focusId).toBe('a')
    expect([...dock.result!.traceNodes]).toEqual(['urn:a', 'urn:b', 'urn:c'])
    expect([...dock.result!.upstreamNodes]).toEqual(['urn:b'])
    expect([...dock.result!.traceEdges]).toEqual(['e1', 'urn:a>urn:c'])
    expect(dock.statistics).toMatchObject({ totalNodes: 3, totalEdges: 2, upstreamCount: 1, downstreamCount: 1, edgeTypes: ['TRANSFORMS'] })
    expect(dock.config).toMatchObject({ upstreamDepth: 2, downstreamDepth: 4, includeColumnLineage: true })
    expect([dock.showUpstream, dock.showDownstream]).toEqual([true, false])
    expect(dock.isLoading).toBe(false)
    expect(dock.result!.truncated).toBe(false)
  })

  it('says the trace is short only when the walk stopped at its checkpoint or a step failed', () => {
    const walking = nativeDockTrace(input({ walk: { ...input().walk, progress: { phase: 'walking' } as never } }))
    expect(walking.isLoading).toBe(true)
    expect(walking.result!.truncated).toBe(false)
    const parked = nativeDockTrace(input({ walk: { ...input().walk, progress: { phase: 'checkpoint' } as never } }))
    expect(parked.result).toMatchObject({ truncated: true, truncationReason: 'checkpoint' })
    const failed = nativeDockTrace(input({ walk: { ...input().walk, progress: { phase: 'error', error: 'boom' } as never } }))
    expect(failed.result).toMatchObject({ truncated: true, truncationReason: 'boom' })
  })

  it('takes a depth within the walk, and never hands the legacy hook a fetch', () => {
    const setDepths = vi.fn()
    const dock = nativeDockTrace(input({ setDepths }))
    dock.setConfig({ upstreamDepth: FULL_WALK_INITIAL_DEPTH + 40 })
    expect(setDepths).toHaveBeenLastCalledWith(FULL_WALK_INITIAL_DEPTH, undefined)
    dock.setConfig({ downstreamDepth: 1 })
    expect(setDepths).toHaveBeenLastCalledWith(undefined, 1)
    // A field that would parameterise a fetch dies here.
    dock.setConfig({ includeColumnLineage: false })
    expect(setDepths).toHaveBeenCalledTimes(2)
    expect(legacySetConfig).not.toHaveBeenCalled()
  })

  it('retraces only a walk that did not finish: a failed fetch again, a parked walk carried on', async () => {
    const walk = { ...input().walk, retryWalk: vi.fn(), continuePastCheckpoint: vi.fn() }
    await nativeDockTrace(input({ walk })).retrace()
    expect(walk.retryWalk).not.toHaveBeenCalled()
    expect(walk.continuePastCheckpoint).not.toHaveBeenCalled()
    await nativeDockTrace(input({ walk: { ...walk, progress: { phase: 'checkpoint' } as never } })).retrace()
    expect(walk.continuePastCheckpoint).toHaveBeenCalledTimes(1)
    await nativeDockTrace(input({ walk: { ...walk, walkEntry: { status: 'error', error: 'x' } as never } })).retrace()
    expect(walk.retryWalk).toHaveBeenCalledTimes(1)
    expect(legacyRetrace).not.toHaveBeenCalled()
  })

  it('hands the history its own entries, and jumps and clears through the host', async () => {
    const entry = { focusId: 'a', focusUrn: 'urn:a', timestamp: 1, config: base.config }
    const jumpToHistoryEntry = vi.fn()
    const clearHistory = vi.fn()
    const dock = nativeDockTrace(input({ history: [entry], jumpToHistoryEntry, clearHistory }))
    expect(dock.traceHistory).toEqual([entry])
    await dock.jumpToHistoryEntry(entry)
    expect(jumpToHistoryEntry).toHaveBeenCalledWith(entry)
    dock.clearTraceHistory()
    expect(clearHistory).toHaveBeenCalledTimes(1)
  })
})
