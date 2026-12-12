/**
 * Which copies a duplicate places in a column. A copy nested under its parent in the same column
 * takes NO placement — it follows its (copied) parent there, as a created child does. Placed, it is
 * one of the view's placements, which a curated view's next read (the reload after Save) loads flat
 * as a top-level entity of the column: the copy jumped to the top of the column until a refresh.
 */
import { describe, it, expect } from 'vitest'
import { copyPlacements } from '../useDuplicateSubtree'

const copy = (originalId: string) => ({ originalId, originalUrn: originalId, copyUrn: `urn:staged:x:${originalId}` })
const asObject = (m: Map<string, string[]>) => Object.fromEntries(m)

describe('copyPlacements', () => {
  // Domains column: Sales › CRM › Pipeline. Apps column: Billing (split out of Finance).
  const layerOf = new Map([['Sales', 'domains'], ['CRM', 'domains'], ['Pipeline', 'domains'], ['Billing', 'apps'], ['Finance', 'domains']])
  const parentOf = new Map([['CRM', 'Sales'], ['Pipeline', 'CRM'], ['Billing', 'Finance']])

  it('places no copy that sits under its parent in the same column', () => {
    expect(asObject(copyPlacements([copy('CRM'), copy('Pipeline')], layerOf, parentOf, new Map(), 'first'))).toEqual({})
  })

  it('places a copy whose original is split out of its parent into another column', () => {
    expect(asObject(copyPlacements([copy('Billing')], layerOf, parentOf, new Map(), 'first')))
      .toEqual({ apps: ['urn:staged:x:Billing'] })
  })

  it('places a top-level copy in its original column (the first column when the original is not drawn)', () => {
    expect(asObject(copyPlacements([copy('Sales'), copy('Ghost')], layerOf, parentOf, new Map(), 'first')))
      .toEqual({ domains: ['urn:staged:x:Sales'], first: ['urn:staged:x:Ghost'] })
  })

  it('never places a nested copy whose original is not drawn — not in the first column either', () => {
    const parents = new Map([['Hidden', 'Sales']])
    expect(asObject(copyPlacements([copy('Hidden')], layerOf, parents, new Map(), 'first'))).toEqual({})
  })

  it('places no copy of a row of an anchored column (the anchor is the column, not a drawn row)', () => {
    const layers = new Map([['Ledger', 'finance']])
    const parents = new Map([['Ledger', 'dom:Finance']])
    const anchors = new Map([['dom:Finance', 'finance']])
    expect(asObject(copyPlacements([copy('Ledger')], layers, parents, anchors, 'first'))).toEqual({})
  })
})
