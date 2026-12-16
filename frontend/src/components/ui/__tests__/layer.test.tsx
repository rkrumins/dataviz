/**
 * Layer: an overlay opened from inside another stacks above it. At page level the shared Drawer and
 * Dialog keep their own z-index (60); opened from a hand-rolled panel's layer (a data source's, at
 * 61) they sit one above it, and what opens inside them one above that, however their nodes are
 * ordered in the document.
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ConfirmDialog, Dialog } from '../Dialog'
import { Drawer } from '../Drawer'
import { Layer } from '../layer'

const z = (el: Element | null) => Number((el as HTMLElement | null)?.style.zIndex)
/** A drawer's dimming overlay: the panel's sibling, before it. */
const overlayOf = (panel: HTMLElement) => panel.previousElementSibling
/** A modal, even one under another: that one is hidden from assistive tech (Radix), name and all. */
const behind = (title: string) => screen.getByText(title).closest<HTMLElement>('[role="dialog"]')!

describe('Layer', () => {
    it('leaves a drawer and a dialog at page level at their own 60', () => {
        render(
            <>
                <Drawer open onOpenChange={() => {}} title="Graph settings">Body</Drawer>
                <Dialog open onOpenChange={() => {}} title="Review">Body</Dialog>
            </>,
        )
        const drawer = behind('Graph settings')
        expect(z(drawer)).toBe(60)
        expect(z(overlayOf(drawer))).toBe(60)
        // A dialog's overlay holds it (and centres it): the overlay carries the layer.
        expect(z(behind('Review').parentElement)).toBe(60)
    })

    it('stacks a drawer opened from a panel above it, and a confirm opened in that drawer above both', () => {
        render(
            <Layer value={61}>
                <Drawer open onOpenChange={() => {}} title="Graph settings">
                    <ConfirmDialog open onOpenChange={() => {}} title="Discard 2 changes?" confirmLabel="Discard" onConfirm={() => {}} />
                </Drawer>
            </Layer>,
        )
        const drawer = behind('Graph settings')
        expect(z(drawer)).toBe(62)
        expect(z(overlayOf(drawer))).toBe(62)
        const confirm = screen.getByRole('dialog', { name: 'Discard 2 changes?' })
        // Portaled out of the drawer, yet above it.
        expect(within(drawer).queryByRole('dialog', { hidden: true })).toBeNull()
        expect(z(confirm.parentElement)).toBe(63)
    })

    it('never puts an overlay below its own z-index, whatever opened it', () => {
        render(
            <Layer value={10}>
                <Drawer open onOpenChange={() => {}} title="Graph settings">Body</Drawer>
            </Layer>,
        )
        expect(z(screen.getByRole('dialog', { name: 'Graph settings' }))).toBe(60)
    })
})
