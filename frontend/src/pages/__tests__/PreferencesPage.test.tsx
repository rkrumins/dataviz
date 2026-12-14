/**
 * Preferences: the Dashboard's Needs attention stays off until someone turns it
 * on here, and the switch says plainly when there would be nothing to show. The
 * depth a new trace opens on is set here, each way, within the hops a trace walks.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { access } = vi.hoisted(() => ({ access: { canRead: true } }))
vi.mock('@/hooks/useProfilingAccess', () => ({ useCanReadProfiling: () => access.canRead }))
vi.mock('@/services/authService', () => ({
    authService: { listMyIdentities: vi.fn().mockResolvedValue({ passwordSet: true, identities: [] }) },
}))
vi.mock('@/components/layout/AvatarPickerDialog', () => ({ AvatarPickerDialog: () => null }))

import { usePreferencesStore } from '@/store/preferences'
import { PreferencesPage } from '../PreferencesPage'

const renderPage = () => render(<MemoryRouter><PreferencesPage /></MemoryRouter>)
const toggle = () => screen.getByRole('switch', { name: 'Show Needs attention on the Dashboard' })

beforeEach(() => {
    access.canRead = true
    usePreferencesStore.setState({ showNeedsAttention: false })
})

describe('PreferencesPage', () => {
    it('turns Needs attention on and off', () => {
        renderPage()
        expect(toggle()).toHaveAttribute('aria-checked', 'false')

        fireEvent.click(toggle())
        expect(usePreferencesStore.getState().showNeedsAttention).toBe(true)
        expect(toggle()).toHaveAttribute('aria-checked', 'true')

        // The words beside the switch are a click target too.
        fireEvent.click(screen.getByText('Needs attention'))
        expect(usePreferencesStore.getState().showNeedsAttention).toBe(false)
    })

    it('explains, and offers nothing, to someone who cannot see profiling results', () => {
        access.canRead = false
        renderPage()
        expect(toggle()).toBeDisabled()
        expect(screen.getByText(/can’t see profiling results/)).toBeInTheDocument()
    })

    it('opens details on select per view: off for Business, on for Technical, each changeable', () => {
        usePreferencesStore.setState({ openDetailsOnSelect: { business: false, technical: true } })
        renderPage()
        const business = screen.getByRole('switch', { name: /in the business view/i })
        const technical = screen.getByRole('switch', { name: /in the technical view/i })
        expect(business).toHaveAttribute('aria-checked', 'false')
        expect(technical).toHaveAttribute('aria-checked', 'true')

        fireEvent.click(business)
        expect(usePreferencesStore.getState().openDetailsOnSelect).toEqual({ business: true, technical: true })
        fireEvent.click(technical)
        expect(usePreferencesStore.getState().openDetailsOnSelect).toEqual({ business: true, technical: false })
    })
})

describe('PreferencesPage — Lineage trace', () => {
    it('sets the depth a new trace opens on, each way, within the hops a trace walks', () => {
        usePreferencesStore.setState({ defaultTraceDepth: { up: 1, down: 1 } })
        renderPage()
        const up = screen.getByLabelText('Upstream')
        const down = screen.getByLabelText('Downstream')
        expect(up).toHaveValue(1)
        expect(down).toHaveValue(1)

        fireEvent.change(up, { target: { value: '3' } })
        expect(usePreferencesStore.getState().defaultTraceDepth).toEqual({ up: 3, down: 1 })
        fireEvent.change(down, { target: { value: '80' } })
        expect(usePreferencesStore.getState().defaultTraceDepth).toEqual({ up: 3, down: 25 })
        expect(screen.getByText('Every hop')).toBeInTheDocument()
        fireEvent.change(up, { target: { value: '0' } })
        expect(screen.getByText('Hidden')).toBeInTheDocument()
        usePreferencesStore.setState({ defaultTraceDepth: { up: 1, down: 1 } })
    })
})

describe('PreferencesPage — relationships', () => {
    beforeEach(() => usePreferencesStore.setState({ showEndPaths: true, showEndPathsOnHover: true }))

    it('turns where each end sits off and on, and the hover tip with it', () => {
        renderPage()
        const shown = screen.getByRole('switch', { name: 'Show where each end of a relationship sits' })
        const onHover = screen.getByRole('switch', { name: 'Show where each end sits in the tip on a hovered line' })
        expect(shown).toHaveAttribute('aria-checked', 'true')
        expect(onHover).toHaveAttribute('aria-checked', 'true')

        fireEvent.click(onHover)
        expect(usePreferencesStore.getState().showEndPathsOnHover).toBe(false)

        fireEvent.click(shown)
        expect(usePreferencesStore.getState().showEndPaths).toBe(false)
        expect(onHover).toBeDisabled()
        expect(screen.getByText('Turn on Show where each end sits first.')).toBeInTheDocument()
    })
})

describe('PreferencesPage — entity IDs', () => {
    beforeEach(() => usePreferencesStore.setState({ showCanvasEntityIds: true }))

    it('turns the Technical view’s entity IDs off and on — the canvas Display menu’s switch', () => {
        renderPage()
        const ids = screen.getByRole('switch', { name: 'Show entity IDs, for the Technical view' })
        expect(ids).toHaveAttribute('aria-checked', 'true')
        expect(screen.getByText(/The Business view never shows them/)).toBeInTheDocument()

        fireEvent.click(ids)
        expect(usePreferencesStore.getState().showCanvasEntityIds).toBe(false)
        fireEvent.click(ids)
        expect(usePreferencesStore.getState().showCanvasEntityIds).toBe(true)
    })
})

describe('PreferencesPage — drafts', () => {
    beforeEach(() => usePreferencesStore.setState({ showChangesInside: true }))

    it('counts the changes inside folded rows unless turned off — the canvas Display menu’s switch', () => {
        renderPage()
        const inside = screen.getByRole('switch', { name: 'Count the changes saved inside each folded row' })
        expect(inside).toHaveAttribute('aria-checked', 'true')

        fireEvent.click(inside)
        expect(usePreferencesStore.getState().showChangesInside).toBe(false)
        // The words beside the switch are a click target too.
        fireEvent.click(screen.getByText('Count changes inside rows'))
        expect(usePreferencesStore.getState().showChangesInside).toBe(true)
    })
})
