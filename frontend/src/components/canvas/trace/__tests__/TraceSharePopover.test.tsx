/**
 * TraceSharePopover — "Copy link" says "Link copied" for a moment, then clears.
 * Closing the popover first must take that timer with it.
 */
import { render, fireEvent, act, cleanup } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { createRef } from 'react'
import { TraceSharePopover } from '../TraceSharePopover'

describe('TraceSharePopover', () => {
  it('closing the popover stops the copy confirmation\'s timer', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockResolvedValue(undefined) }, configurable: true,
    })
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    const triggerRef = createRef<HTMLElement>() as React.RefObject<HTMLElement | null>
    ;(triggerRef as { current: HTMLElement | null }).current = trigger
    const set = vi.spyOn(window, 'setTimeout')
    const clear = vi.spyOn(window, 'clearTimeout')
    try {
      render(
        <TraceSharePopover
          label="orders" direction="both" depthUp={1} depthDown={1} openCards={0}
          buildLink={() => ({ url: 'https://example.test/?trace=x', pictureDropped: false })}
          onClose={vi.fn()} triggerRef={triggerRef}
        />,
      )
      const button = document.querySelector<HTMLButtonElement>('[data-share-copy]')!
      await act(async () => { fireEvent.click(button) })
      const at = set.mock.calls.findIndex(([, ms]) => ms === 1800)
      expect(at).toBeGreaterThanOrEqual(0)
      const timer = set.mock.results[at]!.value
      cleanup()
      expect(clear).toHaveBeenCalledWith(timer)
    } finally {
      set.mockRestore()
      clear.mockRestore()
      trigger.remove()
    }
  })
})
