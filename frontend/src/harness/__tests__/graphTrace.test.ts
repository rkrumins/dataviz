/**
 * Tracing the synthetic estate answers as the server does: the closure of what an entity's lineage
 * runs through, every entity with its containers to the top, a page cut at `maxNodes` with a
 * frontier the walk carries on from — and, carried on from, the same closure as one page.
 */
import { describe, expect, it } from 'vitest'
import type { TraceClosureFrontierNode, TraceClosureRequest } from '@/providers/GraphDataProvider'
import { DEFAULT_SHAPE, defaultEstate, FLOW_TYPE, modelProvider, type HarnessReport } from '../graphFixtures'
import { estateClosure } from '../graphTrace'

const model = defaultEstate(DEFAULT_SHAPE)
const close = (req: TraceClosureRequest) => estateClosure(model, req, [FLOW_TYPE])
const DEEP = { upstreamDepth: 25, downstreamDepth: 25 }
const APP = 'd:0/s:0/a:0'
const COLUMN = `${APP}/c:0/n:0/t:0/col:0`

describe("tracing the harness's estate", () => {
  it('walks a column’s flows both ways to the end, each entity shipped with its containers', () => {
    const page = close({ urn: COLUMN, ...DEEP })
    const shipped = new Set(page.nodes.map((n) => n.urn))
    expect(page.downstreamUrns.size).toBeGreaterThan(0)
    expect(page.upstreamUrns.has(COLUMN) || page.downstreamUrns.has(COLUMN)).toBe(false)
    for (const e of page.edges) {
      const { sourceUrn, targetUrn, edgeType } = e as unknown as { sourceUrn: string; targetUrn: string; edgeType: string }
      expect(edgeType).toBe(FLOW_TYPE)
      expect(shipped.has(sourceUrn) && shipped.has(targetUrn)).toBe(true)
    }
    // Every container up to the top, each with its containment edge.
    const parents = new Map(page.containmentEdges.map((e) => {
      const { sourceUrn, targetUrn } = e as unknown as { sourceUrn: string; targetUrn: string }
      return [targetUrn, sourceUrn]
    }))
    for (const urn of shipped) {
      const parent = model.parentOf(urn)
      if (parent !== null) {
        expect(shipped.has(parent)).toBe(true)
        expect(parents.get(urn)).toBe(parent)
      }
    }
    // The whole closure: nothing downstream flows on to anything left out.
    for (const urn of page.downstreamUrns) {
      for (const e of model.pageEdges([urn], [FLOW_TYPE])) {
        const { sourceUrn, targetUrn } = e as unknown as { sourceUrn: string; targetUrn: string }
        if (sourceUrn === urn) expect(page.downstreamUrns.has(targetUrn)).toBe(true)
      }
    }
    expect(page.frontierUp).toEqual([])
    expect(page.frontierDown).toEqual([])
    expect(page.truncated).toBe(false)
  })

  it('walks a container from the columns under it its lineage runs through: what it holds is the focus, not a partner', () => {
    const page = close({ urn: APP, ...DEEP })
    const leaves = model.flowLeaves!(APP)
    expect(leaves).toHaveLength(25)
    const shipped = new Set(page.nodes.map((n) => n.urn))
    for (const leaf of leaves) {
      expect(shipped.has(leaf)).toBe(true)
      expect(page.upstreamUrns.has(leaf) || page.downstreamUrns.has(leaf)).toBe(false)
    }
  })

  it('cuts a page at maxNodes and, carried on from its frontier, reaches the same closure', () => {
    const whole = close({ urn: APP, ...DEEP })
    const first = close({ urn: APP, ...DEEP, maxNodes: 5 })
    expect(first.truncated).toBe(true)
    expect([...first.frontierUp, ...first.frontierDown].every((f) => f.reason === 'cut')).toBe(true)

    const up = new Set(first.upstreamUrns)
    const down = new Set(first.downstreamUrns)
    const owed: Array<['upstream' | 'downstream', TraceClosureFrontierNode[]]> = [['upstream', first.frontierUp], ['downstream', first.frontierDown]]
    const walked = { upstream: new Set<string>(), downstream: new Set<string>() }
    for (let guard = 0; owed.length > 0 && guard < 1_000; guard++) {
      const [direction, entries] = owed.pop()!
      const seeds = entries.map((f) => f.urn).filter((u) => !walked[direction].has(u))
      if (seeds.length === 0) continue
      seeds.forEach((u) => walked[direction].add(u))
      const page = close({
        urn: APP, direction, seedUrns: seeds, maxNodes: 5,
        upstreamDepth: direction === 'upstream' ? 25 : 0, downstreamDepth: direction === 'downstream' ? 25 : 0,
      })
      page.upstreamUrns.forEach((u) => up.add(u))
      page.downstreamUrns.forEach((u) => down.add(u))
      owed.push([direction, direction === 'upstream' ? page.frontierUp : page.frontierDown])
    }
    expect(up).toEqual(whole.upstreamUrns)
    expect(down).toEqual(whole.downstreamUrns)
  })

  it('stops at the depth asked, the next hop its frontier', () => {
    const page = close({ urn: COLUMN, upstreamDepth: 1, downstreamDepth: 1 })
    expect(page.truncated).toBe(false)
    expect(page.frontierDown.map((f) => f.urn).sort()).toEqual([...page.downstreamUrns].sort())
    expect(page.frontierDown.every((f) => f.reason === 'depth')).toBe(true)
  })

  it('answers a coarse ask as a server without roll-ups does: labelled fine, nothing walked', () => {
    const page = close({ urn: COLUMN, ...DEEP, grain: 'coarse' })
    expect(page.grain).toBe('fine')
    expect(page.edges).toEqual([])
    expect(page.upstreamUrns.size + page.downstreamUrns.size).toBe(0)
  })

  it('ships an entity its lineage does not run through alone, with its containers', () => {
    const table = `${APP}/c:1/n:0/t:0`
    const page = close({ urn: table, ...DEEP })
    expect(page.edges).toEqual([])
    expect(page.nodes.map((n) => n.urn).sort()).toEqual(['d:0', 'd:0/s:0', APP, `${APP}/c:1`, `${APP}/c:1/n:0`, table].sort())
  })

  it('is what the in-memory provider answers — when its estate can be traced', () => {
    const report: HarnessReport = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0 }
    expect(typeof modelProvider(model, 0, report).traceClosure).toBe('function')
    expect(modelProvider({ ...model, flowLeaves: undefined }, 0, report).traceClosure).toBeUndefined()
  })
})
