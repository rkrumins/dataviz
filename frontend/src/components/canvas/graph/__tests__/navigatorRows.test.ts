/**
 * The structure navigator's rows: the whole loaded graph by name, each open container's loaded
 * children whatever its window, a row for what it has not loaded, where each is on the board — and
 * a search keeping its matches and the containers above them.
 */
import fc from 'fast-check'
import { describe, expect, it, vi } from 'vitest'
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import { NAME_ORDER } from '../model/serverOrder'
import { stableOrder } from '../model/visibleModel'
import { DEPTH_MAX } from '../model/types'
import { navigatorRows, type EntityRow, type NavigatorInput, type NavRow } from '../navigator/navigatorRows'
import { CAN_CONTAIN, chain, contains, containsAgain, estate, landed, node, released, tree, type Estate } from './fixtures'
import { navigatorRowsBefore } from './navigatorRowsBefore'

function input(est: Estate, over: Partial<NavigatorInput> & { windows?: Record<string, number>; scopeRootId?: string } = {}): NavigatorInput {
  const expanded = over.expanded ?? new Set<string>()
  const { windows, scopeRootId, ...rest } = over
  return {
    nodes: est.nodes,
    nodeIndex: nodeIndexOf(est.nodes),
    containment: containmentIndexOf(est.edges, ['CONTAINS']),
    expanded,
    scope: [],
    visible: tree(est, { expanded, windows: windows ?? {}, scopeRootId: scopeRootId ?? null }),
    canContain: (t) => CAN_CONTAIN[t] ?? [],
    pagerHasMore: () => false,
    nameOf: (id) => id,
    ...rest,
  }
}

/** The rows the navigator listed before R5.11, as it lists them since: an entity two containers hold
 *  once, with what it holds — where the board draws it (the scope's steps on its path); in a search,
 *  or where the board draws it nowhere, where the list first comes to it — and in each other place a
 *  row saying where it is, with nothing below. */
function oncePerEntity(rows: readonly NavRow[], inp: NavigatorInput): NavRow[] {
  const searching = (inp.query ?? '').trim() !== ''
  const scopeRoot = inp.scope.at(-1) ?? null
  const preferred = (id: string): string | null | undefined => {
    if (searching) return undefined
    const step = inp.scope.indexOf(id)
    if (step >= 0) return step > 0 ? inp.scope[step - 1] : undefined
    const item = inp.visible.items.get(id)
    return item && item.kind !== 'alias' ? item.parentId ?? scopeRoot : undefined
  }
  const rowIn = new Map<string, string | null>()
  const out: NavRow[] = []
  let below = Infinity
  for (const r of rows) {
    if (r.depth > below) continue
    below = Infinity
    if (r.kind !== 'entity') { out.push(r); continue }
    const at = r.ancestors.at(-1) ?? null
    const owner = rowIn.has(r.id) ? rowIn.get(r.id) : preferred(r.id)
    if (owner !== undefined && owner !== at) {
      out.push({ kind: 'alias', id: `alias:${at ?? '__top__'}:${r.id}`, of: r.id, owner, depth: r.depth, posInSet: r.posInSet, setSize: r.setSize, ancestors: r.ancestors })
      below = r.depth
      continue
    }
    rowIn.set(r.id, at)
    out.push(r)
  }
  return out
}

const ids = (rows: ReturnType<typeof navigatorRows>['rows']) => rows.map((r) => r.id)
const entity = (rows: ReturnType<typeof navigatorRows>['rows'], id: string) => rows.find((r) => r.id === id) as EntityRow

describe('the navigator’s rows', () => {
  const EST = estate(2, 3)

  it('lists the top level, and below each open container all it has loaded, by name', () => {
    const { rows } = navigatorRows(input(EST, { expanded: new Set(['d0', 'd0.s1']) }))
    expect(ids(rows)).toEqual(['d0', 'd0.s0', 'd0.s1', 'd0.s1.a0', 'd0.s1.a1', 'd0.s1.a2', 'd0.s2', 'd1'])
    expect(entity(rows, 'd0.s1')).toMatchObject({ depth: 1, open: true, isContainer: true, posInSet: 2, setSize: 3, ancestors: ['d0'] })
    expect(entity(rows, 'd0.s1.a2').ancestors).toEqual(['d0', 'd0.s1'])
  })

  it('lists what a window leaves out, as behind it — and the rest of the board as drawn', () => {
    const { rows } = navigatorRows(input(EST, { expanded: new Set(['d0']), windows: { d0: 2 } }))
    expect(entity(rows, 'd0.s0').place).toBe('board')
    expect(entity(rows, 'd0.s2').place).toBe('hidden')
  })

  it('says what is outside where the board is focused, and the steps of the focus are open', () => {
    const { rows } = navigatorRows(input(EST, { scope: ['d0', 'd0.s1'], scopeRootId: 'd0.s1' }))
    expect(entity(rows, 'd0')).toMatchObject({ place: 'scope', open: true })
    expect(entity(rows, 'd0.s1')).toMatchObject({ place: 'scope', open: true })
    expect(entity(rows, 'd0.s1.a0').place).toBe('board')
    expect(entity(rows, 'd0.s0').place).toBe('outside')
    expect(entity(rows, 'd1').place).toBe('outside')
  })

  it('ends an open container with what it has not loaded', () => {
    const partial = { nodes: EST.nodes.filter((n) => n.id !== 'd0.s2'), edges: EST.edges.filter((e) => e.target !== 'd0.s2') }
    const { rows } = navigatorRows(input(partial, { expanded: new Set(['d0']) }))
    expect(rows[3]).toMatchObject({ kind: 'more', parentId: 'd0', remaining: 1, depth: 1 })
    const unknown = navigatorRows(input({ ...partial, nodes: partial.nodes.map((n) => (n.id === 'd0' ? { ...n, data: { ...n.data, childCount: undefined } } : n)) }, {
      expanded: new Set(['d0']), pagerHasMore: (id) => id === 'd0',
    }))
    expect(unknown.rows[3]).toMatchObject({ kind: 'more', remaining: null })
  })

  it('keeps a search’s matches and the containers above them, opened — and nothing else', () => {
    const nav = navigatorRows(input(EST, { query: ' S1.A2.T1.C0 ' }))
    expect(nav.matches).toBe(2)
    expect(ids(nav.rows)).toEqual([
      'd0', 'd0.s1', 'd0.s1.a2', 'd0.s1.a2.t1', 'd0.s1.a2.t1.c0',
      'd1', 'd1.s1', 'd1.s1.a2', 'd1.s1.a2.t1', 'd1.s1.a2.t1.c0',
    ])
    expect(entity(nav.rows, 'd0.s1.a2.t1.c0').match).toBe(true)
    expect(entity(nav.rows, 'd0.s1')).toMatchObject({ open: true, match: false, posInSet: 1, setSize: 1 })
  })

  it('matches names by their words while the board’s box does, and by what they hold otherwise', () => {
    const names: Record<string, string> = { 'd0.s1.a2.t1.c0': 'general_ledger_entries', 'd1.s1.a2.t1.c0': 'pledged_amount' }
    const nameOf = (id: string) => names[id] ?? id
    const byWords = navigatorRows(input(EST, { query: 'ledg', words: 'start', nameOf }))
    expect(byWords.matches).toBe(1)
    expect(entity(byWords.rows, 'd0.s1.a2.t1.c0').match).toBe(true)
    expect(ids(byWords.rows)).not.toContain('d1.s1.a2.t1.c0')
    // "pledged" holds "ledg", but no word of it starts so.
    expect(navigatorRows(input(EST, { query: 'ledg', nameOf })).matches).toBe(2)
    // Several words in any order, read as typed: a capital starts a word, as the server reads it.
    expect(navigatorRows(input(EST, { query: 'entGeneral', words: 'start', nameOf })).matches).toBe(1)
    expect(navigatorRows(input(EST, { query: 'entgeneral', words: 'start', nameOf })).matches).toBe(0)
    // Where the server matched each word anywhere in a name (its names not kept as words yet), so does the list.
    expect(navigatorRows(input(EST, { query: 'edged led', words: 'anywhere', nameOf })).matches).toBe(1)
  })

  it('lists 5,000 rows in time — and faster again once it knows what is loaded', () => {
    // The best of three, each first look over an estate of its own: a busy machine (the whole
    // suite at once) slows one look, not all three.
    const timed = (run: () => void) => {
      const started = performance.now()
      run()
      return performance.now() - started
    }
    let cold = Infinity
    let warm = Infinity
    for (let i = 0; i < 3; i++) {
      const big = estate(5, 10)
      const expanded = new Set(big.nodes.filter((n) => !/\.t\d+$/.test(n.id) && !/\.c\d+$/.test(n.id)).map((n) => n.id))
      const at = input(big, { expanded })
      cold = Math.min(cold, timed(() => expect(navigatorRows(at).rows.length).toBeGreaterThanOrEqual(5000)))
      // Closing one application: what is loaded did not change.
      const closed = new Set(expanded)
      closed.delete('d0.s0.a0')
      warm = Math.min(warm, timed(() => navigatorRows({ ...at, expanded: closed })))
    }
    expect(cold).toBeLessThan(80) // 55,555 loaded: the first look, cold
    expect(warm).toBeLessThan(15)
  })
})

describe('an entity two open containers hold', () => {
  // d0.s1.a0 is also held by d0.s0. Its own edge comes first, so d0.s1 is the parent its index
  // names, and the board draws it there, with an alias in d0.s0.
  const EST = estate(2, 3)
  const SHARED: Estate = { nodes: EST.nodes, edges: [...EST.edges, contains('d0.s0', 'd0.s1.a0')] }
  const OPEN = new Set(['d0', 'd0.s0', 'd0.s1'])

  it('is listed once, where the board draws it, and as a row saying so in the other', () => {
    expect(tree(SHARED, { expanded: OPEN }).items.get('d0.s1.a0')?.parentId).toBe('d0.s1')
    const { rows } = navigatorRows(input(SHARED, { expanded: OPEN }))
    expect(ids(rows)).toEqual([
      'd0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a1', 'd0.s0.a2', 'alias:d0.s0:d0.s1.a0',
      'd0.s1', 'd0.s1.a0', 'd0.s1.a1', 'd0.s1.a2', 'd0.s2', 'd1',
    ])
    expect(rows[5]).toEqual({
      kind: 'alias', id: 'alias:d0.s0:d0.s1.a0', of: 'd0.s1.a0', owner: 'd0.s1',
      depth: 2, posInSet: 4, setSize: 4, ancestors: ['d0', 'd0.s0'],
    })
    expect(entity(rows, 'd0.s1.a0').ancestors).toEqual(['d0', 'd0.s1'])
  })

  it('lists what it holds once, under its own row', () => {
    const { rows } = navigatorRows(input(SHARED, { expanded: new Set([...OPEN, 'd0.s1.a0']) }))
    const listed = ids(rows)
    expect(new Set(listed).size).toBe(listed.length)
    expect(listed.slice(5, 11)).toEqual(['alias:d0.s0:d0.s1.a0', 'd0.s1', 'd0.s1.a0', 'd0.s1.a0.t0', 'd0.s1.a0.t1', 'd0.s1.a0.t2'])
  })

  it('focused inside, is listed on the focus’s path', () => {
    // The board draws none of the path, so it cannot say; d0.s0 comes first, and holds it too.
    const { rows } = navigatorRows(input(SHARED, { expanded: OPEN, scope: ['d0', 'd0.s1', 'd0.s1.a0'], scopeRootId: 'd0.s1.a0' }))
    expect(entity(rows, 'd0.s1.a0')).toMatchObject({ ancestors: ['d0', 'd0.s1'], place: 'scope', open: true })
    expect(rows.find((r) => r.id === 'alias:d0.s0:d0.s1.a0')).toMatchObject({ kind: 'alias', owner: 'd0.s1' })
    expect(entity(rows, 'd0.s1.a0.t0')).toMatchObject({ ancestors: ['d0', 'd0.s1', 'd0.s1.a0'], place: 'board' })
  })

  it('is listed where the list first comes to it when the board draws it nowhere', () => {
    // d0.s1.a2 is last in both containers: windows of 2 leave it out of each.
    const est = { nodes: EST.nodes, edges: [...EST.edges, contains('d0.s0', 'd0.s1.a2')] }
    const windows = { 'd0.s0': 2, 'd0.s1': 2 }
    expect(tree(est, { expanded: OPEN, windows }).items.has('d0.s1.a2')).toBe(false)
    const { rows } = navigatorRows(input(est, { expanded: OPEN, windows }))
    expect(entity(rows, 'd0.s1.a2')).toMatchObject({ ancestors: ['d0', 'd0.s0'], place: 'hidden' })
    expect(rows.find((r) => r.id === 'alias:d0.s1:d0.s1.a2')).toMatchObject({ kind: 'alias', of: 'd0.s1.a2', owner: 'd0.s0' })
  })

  it('in a search, is listed where the list first comes to it — the board may draw none of what a search opens', () => {
    // Every system of d0 matches, so the search opens d0.s0 and d0.s1 alike, and d0.s0 comes first.
    const { rows } = navigatorRows(input(SHARED, { expanded: OPEN, query: 'd0.s' }))
    const listed = ids(rows)
    expect(new Set(listed).size).toBe(listed.length)
    expect(entity(rows, 'd0.s1.a0')).toMatchObject({ ancestors: ['d0', 'd0.s0'], match: true })
    expect(rows.find((r) => r.id === 'alias:d0.s1:d0.s1.a0')).toMatchObject({ kind: 'alias', owner: 'd0.s0' })
  })

  it('is listed at the top level where the board draws it there, and as a row saying so in a container', () => {
    // x's first parent is not loaded, so x is top level — and d1, open, holds it too.
    const est = { nodes: [...EST.nodes, node('x', 'system')], edges: [...EST.edges, contains('away', 'x'), contains('d1', 'x')] }
    const open = new Set(['d1'])
    expect(tree(est, { expanded: open }).items.get('x')?.parentId).toBeNull()
    const { rows } = navigatorRows(input(est, { expanded: open }))
    expect(entity(rows, 'x')).toMatchObject({ depth: 0, ancestors: [] })
    expect(rows.find((r) => r.id === 'alias:d1:x')).toMatchObject({ kind: 'alias', of: 'x', owner: null, depth: 1 })
  })

  it('lists a child its parent holds twice once', () => {
    const est = { nodes: EST.nodes, edges: [...EST.edges, containsAgain('d0', 'd0.s1'), containsAgain('d0.s1', 'd0.s1.a0')] }
    const { rows } = navigatorRows(input(est, { expanded: new Set(['d0', 'd0.s1']) }))
    const listed = ids(rows)
    expect(new Set(listed).size).toBe(listed.length)
    expect(rows.filter((r) => r.kind === 'entity' && r.id === 'd0.s1')).toHaveLength(1)
    expect(rows.some((r) => r.kind === 'alias')).toBe(false)
  })

  it('lists every entity once, its row where its other rows say, whatever holds what', () => {
    fc.assert(fc.property(
      fc.array(fc.tuple(fc.nat(60), fc.nat(60)), { maxLength: 12 }),
      fc.array(fc.nat(60), { maxLength: 20 }),
      fc.boolean(),
      fc.option(fc.constantFrom('a', 'd0.s', 't1'), { nil: undefined }),
      fc.dictionary(fc.nat(60).map(String), fc.integer({ min: 1, max: 3 }), { maxKeys: 6 }),
      (extra, open, mostlyOpen, query, cuts) => {
        const base = estate(2, 2)
        const all = base.nodes.map((n) => n.id)
        // More containment between them: a second parent, or the same parent again under another
        // spelling of the type.
        const pairs = new Set(base.edges.map((e) => `${e.source}>${e.target}`))
        const doubled = new Set<string>()
        const edges = [...base.edges]
        for (const [a, b] of extra) {
          const [s, t] = [all[a % all.length], all[b % all.length]]
          const pair = `${s}>${t}`
          if (s === t || doubled.has(pair)) continue
          if (pairs.has(pair)) {
            doubled.add(pair)
            edges.push(containsAgain(s, t))
          } else {
            pairs.add(pair)
            edges.push(contains(s, t))
          }
        }
        const picked = new Set(open.map((i) => all[i % all.length]))
        const expanded = mostlyOpen ? new Set(all.filter((id) => !picked.has(id))) : picked
        const windows = Object.fromEntries(Object.entries(cuts).map(([i, w]) => [all[Number(i) % all.length], w]))
        const { rows } = navigatorRows(input({ nodes: base.nodes, edges }, { expanded, windows, query }))
        const listed = ids(rows)
        expect(new Set(listed).size).toBe(listed.length)
        const rowOf = new Map(rows.flatMap((r) => (r.kind === 'entity' ? [[r.id, r] as const] : [])))
        for (const r of rows) {
          if (r.kind !== 'alias') continue
          const real = rowOf.get(r.of)
          expect(real, `${r.id} stands for a row that is listed`).toBeDefined()
          expect(r.owner).toBe(real!.ancestors.at(-1) ?? null)
        }
      }), { numRuns: 300 })
  })
})

describe('the navigator’s rows, kept from one landing to the next', () => {
  const OPEN = new Set(['d0'])
  /** The rows, and how many names were compared to list them — what the board draws worked out
   *  first, so only the navigator's own work is counted. */
  const compared = (at: NavigatorInput) => {
    const compares = vi.spyOn(NAME_ORDER, 'compare')
    try {
      return { rows: ids(navigatorRows(at).rows), compares: compares.mock.calls.length }
    } finally {
      compares.mockRestore()
    }
  }

  it('puts nothing in order again for a page landing in a closed container', () => {
    const est = estate(2, 6)
    const before = ids(navigatorRows(input(est, { expanded: OPEN })).rows)
    const after = compared(input(landed(est, [node('d1.sX', 'system')], [contains('d1', 'd1.sX')]), { expanded: OPEN }))
    expect(after.rows).toEqual(before)
    // Not the two domains, not d0's six systems, not d1's seven (it is closed).
    expect(after.compares).toBe(0)
  })

  it('puts an open container’s children in order again when a name is filled in', () => {
    const est = estate(1, 6)
    expect(ids(navigatorRows(input(est, { expanded: OPEN })).rows)).toEqual(['d0', 'd0.s0', 'd0.s1', 'd0.s2', 'd0.s3', 'd0.s4', 'd0.s5'])
    const at = est.nodes.findIndex((n) => n.id === 'd0.s0')
    const renamed = landed(est, [], [], new Map([[at, node('d0.s0', 'system', 'zz last', 6)]]))
    expect(ids(navigatorRows(input(renamed, { expanded: OPEN })).rows)).toEqual(['d0', 'd0.s1', 'd0.s2', 'd0.s3', 'd0.s4', 'd0.s5', 'd0.s0'])
  })

  it('places a landing’s own entities at the top in order, comparing a handful of names', () => {
    const est = estate(300, 1)
    const before = ids(navigatorRows(input(est)).rows)
    expect(before).toHaveLength(300)
    const next = landed(est, [node('d150x', 'domain'), node('d7.s9', 'system')], [contains('d7', 'd7.s9')])
    const after = compared(input(next))
    expect(after.compares).toBeLessThan(25)
    expect(after.rows).toEqual(stableOrder([...before, 'd150x'], nodeIndexOf(next.nodes)))
  })

  it('keep no version of the store alive once pages have landed since', async () => {
    // d0 is opened in the navigator alone (the board draws it closed), then closed: its children's
    // order is kept for when it opens again, but not the store they were sorted in.
    let v = estate(3, 3)
    navigatorRows({ ...input(v), expanded: OPEN })
    const first = new WeakRef(v.nodes)
    for (let i = 0; i < 5; i++) {
      v = landed(v, [node(`x${i}`, 'domain')], [])
      navigatorRows(input(v))
    }
    expect(await released(first)).toBe(true)
  })

  it('are what the navigator listed before it followed landings, however the board got there', () => {
    const LABELS = ['Alpha', 'alpha', 'beta', 'item 2', 'item 10', 'Émile', '']
    const TYPES = ['domain', 'system', 'application', 'table', 'column', 'ghost']
    // A landing: entities (named alike, apart only by case or number, or not at all; some ghosts),
    // containment between any of them, to parents not loaded yet and to some never loaded, and
    // entities filled in where they stand (a name, brought by a reveal alone or not, a ghost or not).
    // Between landings: a store rewritten (not a landing), an older version drawn again, and another
    // board looked at.
    const step = fc.oneof(
      fc.record({
        kind: fc.constant('land' as const),
        nodes: fc.array(fc.tuple(fc.nat(LABELS.length - 1), fc.nat(TYPES.length - 1)), { maxLength: 5 }),
        edges: fc.array(fc.tuple(fc.nat(80), fc.nat(80)), { maxLength: 5 }),
        fill: fc.array(fc.tuple(fc.nat(80), fc.nat(2), fc.nat(LABELS.length - 1)), { maxLength: 3 }),
      }),
      fc.record({ kind: fc.constant('rewrite' as const), at: fc.nat(80) }),
      fc.record({ kind: fc.constant('older' as const), back: fc.nat(3) }),
      fc.record({ kind: fc.constant('elsewhere' as const) }),
    )
    fc.assert(fc.property(
      fc.array(step, { minLength: 1, maxLength: 12 }),
      fc.array(fc.nat(80), { maxLength: 12 }),
      fc.boolean(),
      fc.option(fc.constantFrom('a', 'item', 'd0'), { nil: undefined }),
      (steps, open, mostlyOpen, query) => {
        // Each version is looked at as it lands, as the board looks at the store's — what is open
        // picked again each time: a few containers, or all but a few.
        const look = (x: Estate) => {
          const all = x.nodes.map((n) => n.id)
          const picked = new Set(all.length === 0 ? [] : open.map((i) => all[i % all.length]))
          const expanded = mostlyOpen ? new Set(all.filter((id) => !picked.has(id))) : picked
          // Before R7.4 a loop's closing step listed nothing: all else is listed as it was.
          expect(navigatorRows(input(x, { expanded, query })).rows.filter((r) => r.kind !== 'alias' || !r.loop))
            .toEqual(oncePerEntity(navigatorRowsBefore(input(x, { expanded, query })).rows, input(x, { expanded, query })))
        }
        let made = 0
        let linked = 0
        let v = estate(2, 2)
        const versions = [v]
        look(v)
        for (const s of steps) {
          let drawn: Estate
          if (s.kind === 'land') {
            const fill = new Map<number, LineageNode>()
            for (const [i, how, label] of s.fill) {
              const at = i % v.nodes.length
              const n = v.nodes[at]
              fill.set(at, {
                ...n,
                data: how === 0 ? { ...n.data, label: LABELS[label] }
                  : how === 1 ? { ...n.data, viaReveal: !n.data?.viaReveal }
                    : { ...n.data, type: n.data?.type === 'ghost' ? 'system' : 'ghost' },
              } as LineageNode)
            }
            const added = s.nodes.map(([label, type]) => node(`n${made++}`, TYPES[type], LABELS[label]))
            const ends = [...v.nodes.map((n) => n.id), ...added.map((n) => n.id), `n${made}`, `n${made + 1}`, 'x']
            const edges = s.edges.map(([a, b]) => ({ ...contains(ends[a % ends.length], ends[b % ends.length]), id: `e${linked++}` }))
            drawn = v = landed(v, added, edges, fill)
            versions.push(v)
          } else if (s.kind === 'rewrite') {
            drawn = v = { nodes: v.nodes.filter((_, i) => i !== s.at % v.nodes.length), edges: v.edges.filter((_, i) => i % 4 !== s.at % 4) }
            versions.push(v)
          } else if (s.kind === 'older') {
            drawn = versions[Math.max(0, versions.length - 1 - s.back)]
          } else {
            look(estate(1, 2))
            continue
          }
          look(drawn)
        }
      }), { numRuns: 200 })
  })
})

describe('a chain deeper than the board opens', () => {
  /** The whole chain open, listed as nothing is drawn: only the navigator walks it. */
  const deep = (est: Estate, over: Partial<NavigatorInput> = {}): NavigatorInput => ({
    nodes: est.nodes,
    nodeIndex: nodeIndexOf(est.nodes),
    containment: containmentIndexOf(est.edges, ['CONTAINS']),
    expanded: new Set(est.nodes.map((n) => n.id)),
    scope: [],
    visible: { roots: [], items: new Map(), children: new Map() },
    canContain: (t) => CAN_CONTAIN[t] ?? [],
    pagerHasMore: () => false,
    nameOf: (id) => id,
    ...over,
  })
  const entityRows = (rows: readonly NavRow[]) => rows.filter((r): r is EntityRow => r.kind === 'entity')

  it('lists a chain of 20,000 open containers to 64 levels below the focus, the last too deep to open there', () => {
    const est = chain(20_000)
    const rows = entityRows(navigatorRows(deep(est)).rows)
    expect(rows).toHaveLength(DEPTH_MAX + 1)
    expect(rows.at(-1)).toMatchObject({ id: `c${DEPTH_MAX}`, depth: DEPTH_MAX, open: false, tooDeep: true })
    expect(rows.slice(0, -1).every((r) => r.open && !r.tooDeep)).toBe(true)
    // Focused ten levels down: the levels count from the focus.
    const scoped = entityRows(navigatorRows(deep(est, { scope: est.nodes.slice(0, 10).map((n) => n.id) })).rows)
    expect(scoped.at(-1)).toMatchObject({ id: `c${10 + DEPTH_MAX}`, depth: 10 + DEPTH_MAX, open: false, tooDeep: true })
    // A search for its deepest member keeps the way to it, listed as far as the cap.
    const found = navigatorRows(deep(est, { query: 'c19999' }))
    expect(found.matches).toBe(1)
    expect(entityRows(found.rows)).toHaveLength(DEPTH_MAX + 1)
  })
})

describe('a containment loop', () => {
  const pick = (rows: readonly NavRow[]) => rows.map((r) => r.kind === 'alias'
    ? ['alias', r.of, r.depth, r.owner, !!r.loop]
    : r.kind === 'entity' ? ['entity', r.id, r.depth, r.place] : [r.kind, r.id])

  it('lists where a loop closes as a row naming where the entity is listed, with nothing below it', () => {
    const est: Estate = {
      nodes: [node('r', 'container', 'r', 1), node('a', 'container', 'a', 1), node('b', 'container', 'b', 1)],
      edges: [contains('r', 'a'), contains('a', 'b'), contains('b', 'a')],
    }
    const rows = navigatorRows(input(est, { expanded: new Set(['r', 'a', 'b']) })).rows
    expect(pick(rows)).toEqual([
      ['entity', 'r', 0, 'board'], ['entity', 'a', 1, 'board'], ['entity', 'b', 2, 'board'], ['alias', 'a', 3, 'r', true],
    ])
  })

  it('focused inside a loop nothing else holds, lists the focus at the top, and the loop under it', () => {
    const est: Estate = {
      nodes: [node('a', 'container', 'a', 1), node('b', 'container', 'b', 1)],
      edges: [contains('a', 'b'), contains('b', 'a')],
    }
    const rows = navigatorRows(input(est, { expanded: new Set(['b']), scope: ['a'], scopeRootId: 'a' })).rows
    expect(pick(rows)).toEqual([['entity', 'a', 0, 'scope'], ['entity', 'b', 1, 'board'], ['alias', 'a', 2, null, true]])
  })
})
