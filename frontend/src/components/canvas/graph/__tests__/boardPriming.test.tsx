/**
 * The lineage the board reads, R5.8: a landed row's flows to the rest of the canvas are read once
 * the board draws it — of a page whose window draws 12, the 12, and the rest as Show more draws
 * them; of a page a hover warms, none — and each row's once. A hover warms a closed card's first
 * page only while the board has room to draw it.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { VisibleModelInput } from '../model/visibleModel'
import { calls, chevronOf, mount, nodeEl, resetBoard, settled } from './boardEditKit'

// The board's own budget made small enough to fill here (it draws 4,000); none: the board's.
const budget = vi.hoisted(() => ({ drawMax: 0 }))
vi.mock('../model/visibleModel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../model/visibleModel')>()
  return {
    ...actual,
    buildVisibleTree: (input: VisibleModelInput) =>
      actual.buildVisibleTree(input.drawMax != null && budget.drawMax > 0 ? { ...input, drawMax: budget.drawMax } : input),
  }
})

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  budget.drawMax = 0
})
afterEach(resetBoard)

/** Domains of 40 systems: a domain's first page brings all 40, and its window draws 12. */
const WIDE = { domains: 2, systems: 40, applications: 2, containers: 1, nested: 1, tables: 1, columns: 1, hugeEvery: 1_000_000 }

/** The rows whose lineage the board read: each read asks from them, then to them. */
const primed = () => calls.filter((c) => c.method === 'getEdges')
  .flatMap((c) => (JSON.parse(c.args)[0] as { sourceUrns?: string[] }).sourceUrns ?? [])
const ids = () => [...document.querySelectorAll<HTMLElement>('.react-flow__node')].map((n) => n.dataset.id!)
/** The children a container draws: its entities (no tile, no skeletons). */
const kidsOf = (id: string) => ids().filter((k) => k.startsWith(`${id}/`) && k.split('/').length === id.split('/').length + 1)
/** Every container whose children the board asked for. */
const paged = () => calls.filter((c) => c.method === 'getChildrenWithEdges').map((c) => JSON.parse(c.args)[0] as string)
/** Time for a read the board would start now to have been asked. */
const quiet = () => act(async () => { await new Promise((r) => setTimeout(r, 300)) })

describe('the lineage the board reads', () => {
  it('is of the rows it draws: a page’s rows past the window are read once Show more draws them, none twice', async () => {
    await mount({ draft: false, more: WIDE })
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await settled()
    await waitFor(() => expect(kidsOf('d:0')).toHaveLength(12))
    await waitFor(() => expect(primed()).toHaveLength(12))
    expect(new Set(primed())).toEqual(new Set(kidsOf('d:0')))

    await act(async () => { fireEvent.click(nodeEl('more:d:0')!.querySelector('.gx-more')!) })
    await waitFor(() => expect(kidsOf('d:0')).toHaveLength(36))
    await waitFor(() => expect(primed()).toHaveLength(36))
    expect(new Set(primed())).toEqual(new Set(kidsOf('d:0')))
    await quiet()
    expect(primed()).toHaveLength(36)
  }, 30000)

  it('is of none of a page a hover warms', async () => {
    await mount({ draft: false, more: WIDE })
    await act(async () => { fireEvent.pointerEnter(chevronOf('d:1')) })
    await waitFor(() => expect(paged()).toContain('d:1'))
    await settled()
    await quiet()
    expect(primed()).toEqual([])
    // Opened, it draws its window: those are read.
    await act(async () => { fireEvent.click(chevronOf('d:1')) })
    await waitFor(() => expect(kidsOf('d:1')).toHaveLength(12))
    await waitFor(() => expect(new Set(primed())).toEqual(new Set(kidsOf('d:1'))))
    expect(paged().filter((u) => u === 'd:1')).toHaveLength(1)
  }, 30000)

  it('warms nothing when the board has no room left', async () => {
    // A domain and the top's tile, which holds the other, take all of it.
    budget.drawMax = 2
    await mount({ draft: false, more: WIDE })
    expect(ids()).toEqual(['d:0', 'more:__top__'])
    await act(async () => { fireEvent.pointerEnter(chevronOf('d:0')) })
    await quiet()
    expect(paged()).toEqual([])
  }, 30000)
})
