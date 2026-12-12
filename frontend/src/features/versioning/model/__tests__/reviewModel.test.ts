/**
 * Review & Save says what each change does in words a business reader uses — and lists only the
 * fields the save will send, never the whole node twice.
 */
import { describe, expect, it } from 'vitest'
import type { StagedChange } from '@/store/stagedChangesStore'
import { buildReviewGroups, describeScope, fieldChanges, sentenceFor, suggestTitle, type Sentence } from '../reviewModel'

const names: Record<string, string> = { 'urn:orders': 'Orders', 'urn:sales': 'Sales', 'urn:db': 'Warehouse' }
const lookup = { nameOf: (id: string) => names[id] ?? id, typeOf: () => 'dataset' }
const text = (s: Sentence) => s.map((p) => (typeof p === 'string' ? p : p.name)).join('')

let seq = 0
const change = (over: Partial<StagedChange>): StagedChange => ({
  id: `c${++seq}`, type: 'update_entity', targetId: 'urn:orders', targetUrn: 'urn:orders',
  after: {}, summary: 'a summary', timestamp: seq, ...over,
})

const node = (props: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
  ({ label: 'Orders', urn: 'urn:orders', type: 'dataset', description: 'old', properties: props, ...extra })

describe('fieldChanges', () => {
  it('lists only what the save sends, named as the drawer names it', () => {
    const c = change({
      before: node({ owner: 'ana', 'Technical/Path': '/a', legacy: true, childCount: 3 }),
      after: node({ owner: 'bea', 'Technical/Path': '/a', tier: 'gold', businessLabel: 'Customer orders', childCount: 3 }, { description: 'new' }),
    })
    expect(fieldChanges(c)).toEqual([
      { label: 'Description', before: 'old', after: 'new', kind: 'changed' },
      { label: 'owner', before: 'ana', after: 'bea', kind: 'changed' },
      { label: 'tier', before: undefined, after: 'gold', kind: 'added' },
      { label: 'Business label', before: undefined, after: 'Customer orders', kind: 'added' },
      { label: 'legacy', before: true, after: undefined, kind: 'removed' },
    ])
  })

  it('names a property in a folder by its own name, with the folder beside it', () => {
    const c = change({ before: node({ 'Technical/Path': '/a' }), after: node({ 'Technical/Path': '/b' }) })
    expect(fieldChanges(c)).toEqual([{ label: 'Path', folder: 'Technical', before: '/a', after: '/b', kind: 'changed' }])
  })
})

describe('sentenceFor', () => {
  it('names a relationship type as the view does, else spells it out', () => {
    const created = change({ type: 'create_edge', after: { source: 'urn:orders', target: 'urn:sales', edgeType: 'DATA_FLOWS_TO' } })
    expect(text(sentenceFor(created, lookup))).toBe('Connected Orders → Sales as data flows to')
    expect(text(sentenceFor(created, { ...lookup, relationshipName: () => 'Copies into' })))
      .toBe('Connected Orders → Sales as copies into')
  })

  it('says each kind of change in words', () => {
    expect(text(sentenceFor(change({ type: 'rename_entity', before: { label: 'orders' }, after: { label: 'Orders v2' } }), lookup)))
      .toBe('Renamed orders to Orders v2')
    expect(text(sentenceFor(change({ type: 'create_entity', after: { displayName: 'Refunds', parentUrn: 'urn:db' } }), lookup)))
      .toBe('Added Refunds inside Warehouse')
    expect(text(sentenceFor(change({ type: 'create_edge', after: { source: 'urn:orders', target: 'urn:sales', edgeType: 'FEEDS' } }), lookup)))
      .toBe('Connected Orders → Sales as feeds')
    expect(text(sentenceFor(change({ type: 'delete_edge', before: { edge: { source: 'urn:orders', target: 'urn:sales' } } }), lookup)))
      .toBe('Disconnected Orders → Sales')
    expect(text(sentenceFor(change({
      type: 'delete_entity', before: { node: { id: 'urn:orders', data: { label: 'Orders' } }, cascade: { nodeTotal: 4, edgeTotal: 2 } },
    }), lookup))).toBe('Deleted Orders — with 3 items inside it and 2 relationships')
    expect(text(sentenceFor(change({ type: 'move_entity', after: { childId: 'urn:orders', parentId: 'urn:db' } }), lookup)))
      .toBe('Moved Orders inside Warehouse')
    expect(text(sentenceFor(change({ type: 'reverse_edge', before: { edge: { source: 'urn:orders', target: 'urn:sales' } } }), lookup)))
      .toBe('Reversed Orders → Sales — it now runs from Sales to Orders')
  })

  it('names an end the canvas has not loaded by its id’s readable tail, never the raw urn', () => {
    const groups = buildReviewGroups([change({ type: 'delete_edge', before: { edge: { source: 'urn:li:dataset:orders_raw', target: 'urn:sales' } } })], lookup)
    expect(groups[0].name).toBe('orders_raw → Sales')
    expect(groups[0].ends?.sourceName).toBe('orders_raw')
    expect(text(groups[0].sentence)).toBe('Disconnected orders_raw → Sales')
  })

  it('falls back to the change’s own summary when it carries too little to say more', () => {
    expect(sentenceFor(change({ type: 'create_entity', after: {} }), lookup)).toEqual(['a summary'])
    expect(sentenceFor(change({ type: 'layer_config', after: { layers: [] } }), lookup)).toEqual(['a summary'])
  })
})

describe('buildReviewGroups', () => {
  it('groups changes by what they change; a create outranks an edit made to it too', () => {
    const groups = buildReviewGroups([
      change({ type: 'create_entity', targetId: 'tmp', targetUrn: 'urn:new', after: { displayName: 'New one', entityType: 'table' } }),
      change({ type: 'update_entity', targetId: 'urn:orders', before: node({ a: 1 }), after: node({ a: 2 }) }),
      change({ type: 'rename_entity', targetId: 'tmp', targetUrn: 'urn:new', before: { label: 'New one' }, after: { label: 'Newer' } }),
      change({ type: 'create_edge', targetId: 'e1', targetUrn: undefined, after: { source: 'urn:orders', target: 'urn:sales' } }),
      change({ type: 'layer_config', targetId: 'l', targetUrn: undefined, after: {} }),
    ], lookup)
    expect(groups.map((g) => [g.kind, g.name, g.status, g.changes.length])).toEqual([
      ['node', 'New one', 'added', 2],
      ['node', 'Orders', 'modified', 1],
      ['edge', 'Orders → Sales', 'added', 1],
      ['layout', 'a summary', 'modified', 1],
    ])
    expect(groups[0].typeId).toBe('table')
    // A relationship keeps its ends by id, so its row can say where each sits — named and typed.
    expect(groups[2].ends).toEqual({
      source: 'urn:orders', target: 'urn:sales', sourceName: 'Orders', targetName: 'Sales', sourceType: 'dataset', targetType: 'dataset',
    })
    expect(groups[1].ends).toBeUndefined()
    expect(describeScope(groups)).toBe('3 data changes (every view) and 1 view change (only this view)')
    expect(describeScope(groups.slice(0, 1), 'this view and 3 others on Retail')).toBe('1 data change (this view and 3 others on Retail)')
    expect(describeScope(groups.slice(3))).toBe('1 view change (only this view)')
  })

  it('suggests a publish title from the first change', () => {
    const one = buildReviewGroups([change({ before: node({ owner: 'ana' }), after: node({ owner: 'bea' }) })], lookup)
    expect(suggestTitle(one)).toBe('Update owner on Orders')
    const two = buildReviewGroups([
      change({ before: node({ owner: 'ana' }), after: node({ owner: 'bea', sla: '1h' }) }),
      change({ type: 'create_edge', targetId: 'e1', targetUrn: undefined, after: { source: 'urn:orders', target: 'urn:sales' } }),
    ], lookup)
    expect(suggestTitle(two)).toBe('Update Orders and 1 more')
  })
})

describe('buildReviewGroups — an entity the canvas has not loaded', () => {
  it('is named as its change names it, never by its urn', () => {
    const [g] = buildReviewGroups([{
      id: 'x', type: 'update_entity', targetId: 'urn:far', targetUrn: 'urn:far', timestamp: 0, summary: 's',
      before: { label: 'far_away', properties: { a: 1 } }, after: { label: 'far_away', properties: { a: 2 } },
    }], { nameOf: (id) => id })
    expect(g.name).toBe('far_away')
  })
})
