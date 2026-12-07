/**
 * The board's order is the server's (`model/serverOrder.ts`), held to the vectors the provider's
 * sort and FalkorDB are held to (`backend/tests/fixtures/server_order_vectors.json`): so a
 * container's window is always a prefix of the pages the server sends, and a page landing later
 * never moves what is drawn.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { nodeIndexOf } from '@/lib/storeIndex'
import { compareCodePoints, serverOrder } from '../model/serverOrder'
import { stableOrder } from '../model/visibleModel'
import { contains, landed, node, tree, type Estate } from './fixtures'

interface Entity { urn: string; name: string | null }

const ORDER = (JSON.parse(readFileSync(
  resolve(__dirname, '../../../../../../backend/tests/fixtures/server_order_vectors.json'), 'utf8')) as { order: Entity[] }).order

const byServer = (a: Entity, b: Entity) => serverOrder(a.name ?? undefined, a.urn, b.name ?? undefined, b.urn)

/** Code points compared another way: UTF-8 bytes sort as the code points they encode. */
const utf8 = (a: string, b: string) => Buffer.compare(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'))

describe('the server’s order', () => {
  it('sorts the shared vectors as they stand, from any order', () => {
    expect(ORDER.length).toBeGreaterThan(40)
    fc.assert(fc.property(fc.shuffledSubarray(ORDER, { minLength: ORDER.length }), (shuffled) => {
      expect([...shuffled].sort(byServer).map((e) => e.urn)).toEqual(ORDER.map((e) => e.urn))
    }), { numRuns: 50 })
  })

  it('compares code points, where UTF-16 units put a character past U+FFFF first', () => {
    expect('x\u{1F600}' < 'x').toBe(true)                   // JavaScript's own comparison
    expect(compareCodePoints('x\u{1F600}', 'x')).toBeGreaterThan(0)
    expect(compareCodePoints('\u{10000}', '￿')).toBeGreaterThan(0)
    expect(compareCodePoints('\u{1F600}', '\u{1F601}')).toBeLessThan(0)
    expect(compareCodePoints('ab', 'abc')).toBeLessThan(0)
    expect(compareCodePoints('abc', 'abc')).toBe(0)
  })

  it('agrees with UTF-8 bytes on any two strings', () => {
    fc.assert(fc.property(fc.fullUnicodeString({ maxLength: 6 }), fc.fullUnicodeString({ maxLength: 6 }), (a, b) => {
      expect(Math.sign(compareCodePoints(a, b))).toBe(Math.sign(utf8(a, b)))
    }), { numRuns: 3000 })
  })

  it('puts an empty name with the missing ones, after every name, by urn', () => {
    const at = [
      { urn: 'u:3', name: '' }, { urn: 'u:1', name: null }, { urn: 'u:9', name: 'z' }, { urn: 'u:2', name: '' },
    ].sort(byServer).map((e) => e.urn)
    expect(at).toEqual(['u:9', 'u:1', 'u:2', 'u:3'])
  })

  it('is the order the board keeps a container’s children in', () => {
    const kids = [node('k1', 'system', 't2'), node('k2', 'system', 'T10'), node('k3', 'system', 'a10'),
      node('k4', 'system', 'a2'), node('k5', 'system', ''), node('k6', 'system', 'Ä')]
    expect(stableOrder(kids.map((k) => k.id), nodeIndexOf(kids))).toEqual(['k2', 'k3', 'k4', 'k1', 'k6', 'k5'])
  })
})

describe('a window the server’s pages land in', () => {
  it('is always a prefix of the server’s order, whatever its names and however its pages fall', () => {
    fc.assert(fc.property(
      fc.array(fc.fullUnicodeString({ maxLength: 5 }), { minLength: 1, maxLength: 60 }),
      fc.integer({ min: 1, max: 25 }),
      fc.integer({ min: 1, max: 40 }),
      (names, pageSize, window) => {
        // The server's pages, worked out apart from the board: UTF-8 bytes, then urn; no name last.
        const kids = names.map((name, i) => ({ id: `d0.k${i}`, name }))
        const server = [...kids].sort((a, b) =>
          Number(!a.name) - Number(!b.name) || utf8(a.name, b.name) || utf8(a.id, b.id))
        let est: Estate = { nodes: [node('d0', 'domain', 'd0', kids.length)], edges: [] }
        for (let at = 0; at < server.length; at += pageSize) {
          const page = server.slice(at, at + pageSize)
          est = landed(est, page.map((k) => node(k.id, 'system', k.name, 3)), page.map((k) => contains('d0', k.id)))
          const drawn = tree(est, { expanded: new Set(['d0']), windows: { d0: window } }).children.get('d0')!
            .filter((id) => id.startsWith('d0.k'))
          const loaded = Math.min(at + pageSize, server.length)
          expect(drawn).toEqual(server.slice(0, Math.min(window, loaded)).map((k) => k.id))
        }
      }), { numRuns: 300 })
  })
})
