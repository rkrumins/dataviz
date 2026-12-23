/**
 * The scale estate holds together — every count is what is listed, every parent lists its child,
 * the chains reach thirty levels, the wide containers, the shared folders and the cycle are there —
 * and it says the same as the golden sample the backend's Python port (`scripts/scale_estate.py`)
 * is held to. Run with UPDATE_GOLDEN=1 to write the sample again after changing the rules.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { depthOf, SCALE_SPEC, scaleEstate } from '../graphScaleFixtures'

const GOLDEN = resolve(__dirname, '../__golden__/scaleEstate.sample.json')
const estate = scaleEstate()

/** A deterministic sample across the estate: roots and orphans, each depth, the wide containers,
 *  a chain to the bottom, shared folders, the cycle, tables with columns, columns. */
function sample(): string[] {
  const out = new Set<string>()
  const add = (urn: string) => out.add(urn)
  const top = estate.topLevel()
  top.slice(0, 20).forEach(add)
  top.slice(-10).forEach(add)
  for (let r = 0; r < 30; r++) {
    const root = `r:${r}`
    add(root)
    const kids = estate.childrenOf(root)
    kids.slice(0, 6).forEach(add)
    // Down the first folder of each level.
    let at = kids.find((k) => estate.kindOf(k) === 'folder')
    for (let d = 0; at && d < 4; d++) {
      add(at)
      const next = estate.childrenOf(at)
      next.slice(0, 4).forEach(add)
      at = next.find((k) => estate.kindOf(k) === 'folder')
    }
  }
  for (const wide of Object.keys(SCALE_SPEC.wide)) {
    add(wide)
    const kids = estate.childrenOf(wide)
    for (const i of [0, 1, 2, 999, kids.length - 1]) add(kids[i])
  }
  add(SCALE_SPEC.cycle)
  add(`${SCALE_SPEC.cycle}/f:0`)
  // A chain to the bottom: the first depth-3 chain start under the first domains.
  const chain = findChain()
  if (chain) for (let u = chain, d = depthOf(chain); d <= SCALE_SPEC.chains.depth; d++, u = `${u}/f:0`) add(u)
  // Shared folders and the folders that share them.
  for (const s of findShared(5)) { add(s); estate.parentsOf(s).forEach(add) }
  // Tables with columns, and their columns.
  let tables = 0
  for (const urn of [...out]) {
    if (tables >= 10) break
    if (estate.kindOf(urn) === 'table' && estate.childrenOf(urn).length > 0) {
      tables += 1
      estate.childrenOf(urn).slice(0, 3).forEach(add)
    }
  }
  return [...out]
}

function findChain(): string | null {
  for (let r = 0; r < SCALE_SPEC.roots; r++) {
    for (const f1 of estate.childrenOf(`r:${r}`)) {
      if (estate.kindOf(f1) !== 'folder') continue
      for (const f2 of estate.childrenOf(f1)) {
        if (estate.kindOf(f2) !== 'folder') continue
        for (const f3 of estate.childrenOf(f2)) if (estate.kindOf(f3) === 'folder') return f3
      }
    }
  }
  return null
}

function findShared(n: number): string[] {
  const out: string[] = []
  for (let r = 3; r < SCALE_SPEC.roots && out.length < n; r++) {
    for (const f1 of estate.childrenOf(`r:${r}`)) {
      if (estate.kindOf(f1) !== 'folder') continue
      for (const f2 of estate.childrenOf(f1)) if (estate.parentsOf(f2).length > 1 && !out.includes(f2)) out.push(f2)
      if (out.length >= n) break
    }
  }
  return out
}

const factsOf = (urn: string) => ({
  urn,
  name: estate.nameOf(urn),
  kind: estate.kindOf(urn),
  childCount: estate.childrenOf(urn).length,
  parents: estate.parentsOf(urn),
  flows: estate.flowsFrom(urn),
})

describe('the scale estate', () => {
  const urns = sample()

  it('lists every child its count says, and every parent lists its child', () => {
    for (const urn of urns) {
      const node = estate.nodeOf(urn) as unknown as { childCount: number }
      expect(node.childCount).toBe(estate.childrenOf(urn).length)
      for (const p of estate.parentsOf(urn)) expect(estate.childrenOf(p)).toContain(urn)
    }
  })

  it('has containers of 100,000 and 10,000, a chain thirty levels deep, shared folders and a cycle', () => {
    expect(estate.childrenOf('r:0/f:0')).toHaveLength(100_000)
    expect(estate.childrenOf('r:1/f:0')).toHaveLength(10_000)
    const chain = findChain()!
    let deepest = chain
    while (estate.kindOf(deepest) === 'folder') deepest = `${deepest}/f:0`
    expect(depthOf(deepest)).toBe(SCALE_SPEC.chains.depth)
    expect(findShared(3)).toHaveLength(3)
    const cycle = SCALE_SPEC.cycle
    expect(estate.childrenOf(`${cycle}/f:0`)).toContain(cycle)
    expect(estate.parentsOf(cycle)).toEqual(['r:2', `${cycle}/f:0`])
  })

  it('flows lineage into hub tables and along sibling tables', () => {
    expect(estate.hubs()).toHaveLength(SCALE_SPEC.lineage.hubs)
    for (const h of estate.hubs()) expect(estate.kindOf(h)).toBe('table')
    const flowing = urns.filter((u) => estate.flowsFrom(u).length > 0)
    expect(flowing.length).toBeGreaterThan(0)
  })

  it('says what the golden sample says (the backend port is held to it)', () => {
    const facts = urns.map(factsOf)
    if (process.env.UPDATE_GOLDEN || !existsSync(GOLDEN)) {
      mkdirSync(dirname(GOLDEN), { recursive: true })
      writeFileSync(GOLDEN, `${JSON.stringify({ spec: SCALE_SPEC.version, hubs: estate.hubs(), facts }, null, 1)}\n`)
    }
    const golden = JSON.parse(readFileSync(GOLDEN, 'utf8'))
    expect(golden.hubs).toEqual(estate.hubs())
    expect(golden.facts).toEqual(facts)
    expect(facts.length).toBeGreaterThan(500)
  })
})
