/**
 * What pointing lights on the board: the pointed-at entity's lines in the direction colours, the
 * entities at their far ends, the card a pointed-at row sits in — one notification per change —
 * and what a selection, On click and Line motion change about it.
 */
import { describe, expect, it } from 'vitest'

import type { BoardLine, LineEnd } from '../model/lines'
import { BoardFocus } from '../state/boardFocus'

const end = (node: string, slot = ''): LineEnd => ({ node, slot })
function line(source: LineEnd, target: LineEnd, sourceEntity = source.node, targetEntity = target.node): BoardLine {
  const key = (e: LineEnd) => (e.slot ? `${e.node}#${e.slot}` : e.node)
  return {
    id: `${key(source)}>${key(target)}`, source, target, sourceEntity, targetEntity,
    weight: 1, types: [], members: [], rollup: false, partial: false, kind: 'lineage',
  }
}

// a → b → c, and a row r of table t feeding c.
const ab = line(end('a'), end('b'))
const bc = line(end('b'), end('c'))
const rc = line(end('t', 'row:r'), end('c'), 'r', 'c')

function focus() {
  const f = new BoardFocus()
  f.setLines([ab, bc, rc])
  let notified = 0
  f.subscribe(() => { notified++ })
  return { f, notified: () => notified }
}

describe('pointing at the board', () => {
  it('lights what flows out and in, and the entities at the far ends — in one notification', () => {
    const { f, notified } = focus()
    f.point('b')
    expect(notified()).toBe(1)
    expect(f.lineLight(ab.id)).toBe('in+')
    expect(f.lineLight(bc.id)).toBe('out+')
    expect(f.lineLight(rc.id)).toBe('')
    expect([f.entityLight('b'), f.entityLight('a'), f.entityLight('c'), f.entityLight('t')]).toEqual(['self', 'in', 'out', ''])
    expect(f.dimming()).toBe(true)
  })

  it('does nothing for a pointer that stays on the same thing', () => {
    const { f, notified } = focus()
    f.point('b')
    f.point('b')
    expect(notified()).toBe(1)
  })

  it('keeps the card a pointed-at row is drawn in lit', () => {
    const { f } = focus()
    f.point('r')
    expect(f.lineLight(rc.id)).toBe('out+')
    expect([f.entityLight('r'), f.entityLight('t'), f.entityLight('c')]).toEqual(['self', 'host', 'out'])
  })

  it('lights a pointed-at line and both its ends', () => {
    const { f } = focus()
    f.point(null, rc.id)
    expect(f.lineLight(rc.id)).toBe('on+')
    expect([f.entityLight('r'), f.entityLight('t'), f.entityLight('c')]).toEqual(['self', 'host', 'self'])
  })

  it('dims nothing for an entity with no lines', () => {
    const { f } = focus()
    f.point('z')
    expect(f.dimming()).toBe(false)
    expect(f.entityLight('z')).toBe('')
  })

  it('lights a selection’s lines without dimming the board, and gives way to a hover', () => {
    const { f } = focus()
    f.select(['a'])
    expect(f.lineLight(ab.id)).toBe('out+')
    expect(f.dimming()).toBe(false)
    f.point('c')
    expect(f.lineLight(ab.id)).toBe('')
    expect(f.lineLight(bc.id)).toBe('in+')
    f.point(null)
    expect(f.lineLight(ab.id)).toBe('out+')
  })

  it('lights nothing on a hover in On click', () => {
    const { f } = focus()
    f.configure('focus', false)
    f.point('b')
    expect(f.lineLight(bc.id)).toBe('')
    expect(f.dimming()).toBe(false)
  })

  it('moves no line with motion off, and none of a crowd in the calm motion but the one pointed at', () => {
    const { f } = focus()
    f.configure('off', true)
    f.point('b')
    expect(f.lineLight(bc.id)).toBe('out')
    const crowd = Array.from({ length: 13 }, (_, i) => line(end('hub'), end(`n${i}`)))
    f.setLines(crowd)
    f.configure('calm', true)
    f.point('hub')
    expect(crowd.every((l) => f.lineLight(l.id) === 'out')).toBe(true)
    f.point(null, crowd[0].id)
    expect(f.lineLight(crowd[0].id)).toBe('on+')
  })
})

describe('links on the board', () => {
  it('lights what a link joins plainly, and never moves a link', () => {
    const focus = new BoardFocus()
    focus.configure('focus', true)
    const flowLine = line(end('a'), end('b'))
    const linkLine: BoardLine = { ...line(end('a'), end('c')), id: 'a>c>USES', types: ['USES'], kind: 'link' }
    focus.setLines([flowLine, linkLine])
    focus.point('a')
    expect(focus.entityLight('b')).toBe('out')
    expect(focus.entityLight('c')).toBe('host')
    expect(focus.lineLight('a>c>USES')).toBe('out')
  })
})
