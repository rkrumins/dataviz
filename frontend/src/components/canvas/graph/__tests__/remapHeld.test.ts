/**
 * A draft's save gives its new entities their real ids: what the reader holds — the selection, the
 * drawer and the drawer's history — follows them, and nothing else changes.
 */
import { describe, expect, it } from 'vitest'

import { remapHeld } from '../edit/remapHeld'

const T = 'urn:staged:system:new_1'
const ids = new Map([[T, 'urn:system:1']])
const held = {
  selectedNodeIds: ['d:0', T],
  drawerNodeId: T,
  drawerNodeIds: null,
  drawerHistory: {
    entries: [{ kind: 'node' as const, id: 'd:0' }, { kind: 'nodes' as const, ids: ['d:1', T] }, { kind: 'node' as const, id: T }],
    cursor: 2,
  },
}

describe('what the reader holds, after a save', () => {
  it('follows each new entity to its real id', () => {
    const out = remapHeld(held, ids)
    expect(out.selectedNodeIds).toEqual(['d:0', 'urn:system:1'])
    expect(out.drawerNodeId).toBe('urn:system:1')
    expect(out.drawerHistory).toEqual({
      entries: [{ kind: 'node', id: 'd:0' }, { kind: 'nodes', ids: ['d:1', 'urn:system:1'] }, { kind: 'node', id: 'urn:system:1' }],
      cursor: 2,
    })
    // The history's untouched entries keep their objects.
    expect(out.drawerHistory!.entries[0]).toBe(held.drawerHistory.entries[0])
    expect('drawerNodeIds' in out).toBe(false)
  })

  it('changes nothing when it holds none of them', () => {
    expect(remapHeld({ ...held, selectedNodeIds: ['d:0'], drawerNodeId: 'd:0', drawerHistory: { entries: [], cursor: -1 } }, ids)).toEqual({})
  })
})
