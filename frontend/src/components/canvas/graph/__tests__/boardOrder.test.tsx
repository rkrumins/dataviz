/**
 * The board keeps the server's order (`model/serverOrder.ts`), so a container's window is a prefix
 * of the pages it asked for, and a page landing later never moves what is drawn. The harness's
 * server pages as the real one does; its systems past the sixteenth carry numbers, and its names
 * mix capitals ("CRM" before "Campaigns"), where the natural order the board kept before split
 * from the server's.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { childrenOf } from '@/harness/graphFixtures'
import { calls, chevronOf, mount, nodeEl, resetBoard, settled, shape } from './boardEditKit'

/** Two domains of 130 systems each: one page of 100, then one of 30. */
const MANY = { domains: 2, systems: 130, applications: 1, containers: 1, nested: 1, tables: 1, columns: 1, hugeEvery: 1_000_000 }

/** The systems drawn in a domain. */
const drawnIn = (id: string) => [...document.querySelectorAll<HTMLElement>('.react-flow__node')]
  .map((n) => n.dataset.id!)
  .filter((k) => k.startsWith(`${id}/`) && k.split('/').length === 2)
const pagesOf = (id: string) => calls.filter((c) => c.method === 'getChildrenWithEdges' && JSON.parse(c.args)[0] === id)

afterEach(() => resetBoard())

describe('the board’s order', () => {
  it('is the server’s: a window is a prefix of its pages, and the next page moves nothing drawn', async () => {
    await mount({ draft: false, more: MANY })
    const server = childrenOf('d:0', { ...shape, ...MANY })
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await settled()
    await waitFor(() => expect(drawnIn('d:0')).toHaveLength(12))
    expect(new Set(drawnIn('d:0'))).toEqual(new Set(server.slice(0, 12)))
    expect(pagesOf('d:0')).toHaveLength(1)

    // Show more, a window at a time, past the first page: the second lands, behind what is drawn.
    for (const window of [36, 60, 84, 108]) {
      await act(async () => { fireEvent.click(nodeEl('more:d:0')!.querySelector('.gx-more')!) })
      await settled()
      await waitFor(() => expect(drawnIn('d:0')).toHaveLength(window))
      expect(new Set(drawnIn('d:0'))).toEqual(new Set(server.slice(0, window)))
    }
    expect(pagesOf('d:0')).toHaveLength(2)
  }, 40000)
})
