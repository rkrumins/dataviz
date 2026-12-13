/**
 * AnchoredPanel: a dropdown no card, table, drawer or dialog body can cut off.
 *
 * jsdom has no Popover API and no layout, so the top-layer path runs against a stubbed
 * `showPopover` and a stubbed anchor rectangle. What it pins: the panel is lifted into the
 * top layer, placed against its anchor, held to the window and placed again on scroll —
 * and it stays where it is in the DOM, so the callers' click-outside checks still see it.
 */
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { placePanel } from '../placePanel'

describe('placing a panel', () => {
    const view = { width: 1440, height: 800 }
    const anchor = { top: 100, bottom: 130, left: 400, right: 600 }

    it('opens below, start edges aligned', () => {
        expect(placePanel(anchor, { width: 208, height: 300 }, view))
            .toEqual({ top: 134, left: 400, maxHeight: 658, side: 'bottom' })
    })

    it('lines up end edges, or centres', () => {
        expect(placePanel(anchor, { width: 208, height: 300 }, view, { align: 'end' }).left).toBe(392)
        expect(placePanel(anchor, { width: 100, height: 300 }, view, { align: 'center' }).left).toBe(450)
    })

    it('opens above when below has less room than it needs and above has more', () => {
        expect(placePanel({ top: 600, bottom: 630, left: 400, right: 600 }, { width: 208, height: 300 }, view, { align: 'end' }))
            .toEqual({ top: 296, left: 392, maxHeight: 588, side: 'top' })
    })

    it('keeps to a preferred top while it fits, and leaves it when below has more room', () => {
        expect(placePanel({ top: 600, bottom: 630, left: 0, right: 100 }, { width: 100, height: 200 }, view, { side: 'top' }).side).toBe('top')
        expect(placePanel(anchor, { width: 100, height: 200 }, view, { side: 'top' }).side).toBe('bottom')
    })

    it('is held to the room the window leaves, and scrolls inside it', () => {
        expect(placePanel({ top: 300, bottom: 330, left: 400, right: 600 }, { width: 208, height: 900 }, view))
            .toEqual({ top: 334, left: 400, maxHeight: 458, side: 'bottom' })
    })

    it("keeps clear of the window's edges", () => {
        expect(placePanel({ top: 100, bottom: 130, left: 20, right: 120 }, { width: 288, height: 100 }, view, { align: 'end' }).left).toBe(8)
        expect(placePanel({ top: 100, bottom: 130, left: 1300, right: 1440 }, { width: 288, height: 100 }, view).left).toBe(1144)
    })

    it('takes the gap it is given', () => {
        expect(placePanel(anchor, { width: 208, height: 100 }, view, { offset: 8 }).top).toBe(138)
    })
})

describe('in the top layer', () => {
    const show = vi.fn()
    const hide = vi.fn()
    let rect = { top: 100, bottom: 130, left: 400, right: 600, width: 200, height: 30 }

    beforeEach(() => {
        vi.resetModules()
        Object.assign(HTMLElement.prototype, { showPopover: show, hidePopover: hide })
        rect = { top: 100, bottom: 130, left: 400, right: 600, width: 200, height: 30 }
        const real = Element.prototype.getBoundingClientRect
        vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
            return this.getAttribute('data-testid') === 'anchor'
                ? ({ ...rect, x: rect.left, y: rect.top, toJSON: () => rect } as DOMRect)
                : real.call(this)
        })
    })
    afterEach(() => {
        cleanup()
        vi.restoreAllMocks()
        delete (HTMLElement.prototype as Partial<HTMLElement>).showPopover
        delete (HTMLElement.prototype as Partial<HTMLElement>).hidePopover
        show.mockClear(); hide.mockClear()
    })

    async function mount(props: Record<string, unknown> = {}) {
        const { AnchoredPanel } = await import('../AnchoredPanel')
        function Harness() {
            return (
                <div data-testid="wrapper">
                    <div data-testid="anchor">
                        <AnchoredPanel data-testid="panel" {...props}>options</AnchoredPanel>
                    </div>
                </div>
            )
        }
        return render(<Harness />)
    }

    it('is lifted into the top layer, and placed under the element it opens from', async () => {
        await mount()
        const panel = screen.getByTestId('panel')
        expect(show).toHaveBeenCalled()
        expect(panel.getAttribute('popover')).toBe('manual')
        expect(panel.style.top).toBe('134px')
        expect(panel.style.left).toBe('400px')
        expect(panel.style.maxHeight).toBe(`${window.innerHeight - 8 - 130 - 4}px`)
    })

    it('stays where it is in the DOM, so a click-outside check still finds it inside', async () => {
        await mount()
        expect(screen.getByTestId('anchor').contains(screen.getByTestId('panel'))).toBe(true)
    })

    it('follows its anchor when anything scrolls', async () => {
        await mount()
        rect = { ...rect, top: 40, bottom: 70 }
        screen.getByTestId('wrapper').dispatchEvent(new Event('scroll'))
        expect(screen.getByTestId('panel').style.top).toBe('74px')
    })

    it('matches its anchor’s width when asked', async () => {
        await mount({ matchWidth: 'exact' })
        expect(screen.getByTestId('panel').style.width).toBe('200px')
    })

    it('keeps a cap of its own when that is lower than the room', async () => {
        await mount({ style: { maxHeight: 120 } })
        expect(screen.getByTestId('panel').style.maxHeight).toBe('120px')
    })

    it('leaves the top layer when it closes', async () => {
        const { unmount } = await mount()
        unmount()
        expect(hide).toHaveBeenCalled()
    })
})

describe('without the Popover API', () => {
    it('stays in flow, where it was', async () => {
        vi.resetModules()
        const { AnchoredPanel } = await import('../AnchoredPanel')
        render(<div data-testid="anchor"><AnchoredPanel data-testid="panel">options</AnchoredPanel></div>)
        const panel = screen.getByTestId('panel')
        expect(panel.hasAttribute('popover')).toBe(false)
        expect(panel.className).toMatch(/\babsolute\b/)
        expect(screen.getByTestId('anchor').contains(panel)).toBe(true)
    })
})
