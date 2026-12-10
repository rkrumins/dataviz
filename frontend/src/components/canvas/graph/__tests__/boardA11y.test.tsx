/**
 * The board from a keyboard and a screen reader. First, what an automated check (axe) finds on
 * each of its surfaces: nothing, but for the findings listed as still to fix, each with the change
 * that takes it away. jsdom can't judge colour contrast; the browser fixtures run that rule.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

import { chevronOf, mount, nodeEl, press, resetBoard, settled } from './boardEditKit'
import { expectNoAxe, type KnownFinding } from '@/test/axe'
import { useCanvasStore } from '@/store/canvas'

/** Still to fix. */
const KNOWN: KnownFinding[] = [
  { rule: 'aria-valid-attr-value', where: '[role="tab"]', why: 'the navigator’s tabs name panels it never draws (R8.2, the navigator)' },
]

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(() => resetBoard())

/** Open each, in turn, once its first child is drawn. */
async function open(...ids: string[]) {
  for (const id of ids) {
    await waitFor(() => expect(nodeEl(id)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(id)) })
    await waitFor(() => expect(document.querySelector(`.react-flow__node[data-id^="${CSS.escape(`${id}/`)}"]`)).not.toBeNull())
    await settled()
  }
}

describe('what axe finds on the board', () => {
  it('in Islands with three levels open, and in a card’s menu', async () => {
    await mount({ draft: true })
    await expectNoAxe(document.body, KNOWN)
    await open('d:0', 'd:0/s:0', 'd:0/s:0/a:0')
    await expectNoAxe(document.body, KNOWN)
    await act(async () => { fireEvent.contextMenu(nodeEl('d:0/s:0/a:0')!) })
    await waitFor(() => expect(document.querySelector('[data-canvas-context-menu]')).not.toBeNull())
    await expectNoAxe(document.body, KNOWN)
  })

  it('in Flow and in Tree', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0')
    for (const arrangement of ['Flow', 'Tree']) {
      await act(async () => { fireEvent.click(screen.getByRole('radio', { name: arrangement })) })
      await settled()
      await expectNoAxe(document.body, KNOWN)
    }
  })

  it('in a trace, with its dock', async () => {
    await mount({ draft: false })
    await open('d:0')
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    await settled()
    // The navigator gives way to the trace, and with it the one finding still known.
    await expectNoAxe(document.body, [])
  })
})
