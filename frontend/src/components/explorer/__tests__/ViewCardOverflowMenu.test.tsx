/**
 * The card menu's visibility switch.
 *
 * It used to fire the PUT, say nothing, and call an optional callback
 * that no parent supplied — so the request succeeded, the card kept
 * showing the old tier, and the only way to see the change was a full
 * page reload. It looked exactly like a no-op.
 *
 * These tests pin the three things that made it feel broken: the
 * confirmation names the new audience, the settled value is handed back
 * to whoever owns the list, and the one tier that cannot be set from a
 * menu routes to the dialog that explains it instead of firing a 403.
 *
 * Also: Versions, Export and Update from file are a preview behind one admin switch.
 *
 * And the menu is not the card's: it sat inside an `overflow-hidden` card, so a
 * menu taller than the card was cut off there, and its last options could not
 * be scrolled to.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const notify = vi.fn()
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify }) }))
vi.mock('@/services/viewApiService', () => ({ updateViewVisibility: vi.fn() }))
vi.mock('@/components/views/ViewActivityDrawer', () => ({ ViewActivityDrawer: () => null }))
vi.mock('@/store/branding', () => ({ useBrand: () => ({ appName: 'TestBrand' }) }))
vi.mock('@/features/view-versions/ViewVersionsDrawer', () => ({ ViewVersionsDrawer: () => null }))
vi.mock('@/features/view-transfer/ExportViewDialog', () => ({ ExportViewDialog: () => null }))

const gate = {
    canPublish: true,
    canRequestPublish: false,
    restrictedSource: false,
    blockedBy: null as string | null,
    enterpriseAvailable: true,
}
vi.mock('@/hooks/usePublishGate', () => ({ usePublishGate: () => gate }))

import { updateViewVisibility } from '@/services/viewApiService'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { ViewEditorContext } from '@/components/layout/viewEditorContext'
import { ViewCardOverflowMenu } from '../ViewCardOverflowMenu'
import { placeMenu } from '../placeMenu'
import { useDiscussionsDrawer } from '@/features/discussions/drawerStore'

const mockSetVisibility = vi.mocked(updateViewVisibility)

function renderMenu(over: Record<string, unknown> = {}) {
    const props = {
        viewId: 'view_1',
        viewName: 'Quarterly lineage',
        visibility: 'private' as const,
        workspaceId: 'ws_1',
        onDelete: vi.fn(),
        onShare: vi.fn(),
        onVisibilityChange: vi.fn(),
        ...over,
    }
    render(<ViewCardOverflowMenu {...props} />)
    fireEvent.click(screen.getByRole('button'))
    fireEvent.click(screen.getByText('Change Visibility'))
    return props
}

beforeEach(() => {
    vi.clearAllMocks()
    Object.assign(gate, {
        canPublish: true, canRequestPublish: false, restrictedSource: false,
        blockedBy: null, enterpriseAvailable: true,
    })
    mockSetVisibility.mockResolvedValue({} as never)
})

describe('after the change lands', () => {
    it('hands the settled tier back so the card can stop lying', async () => {
        const props = renderMenu()
        fireEvent.click(screen.getByText('Workspace'))
        await waitFor(() =>
            expect(props.onVisibilityChange).toHaveBeenCalledWith('workspace'))
    })

    it('confirms with the new audience, not the word "updated"', async () => {
        renderMenu()
        fireEvent.click(screen.getByText('Enterprise'))
        await waitFor(() => expect(notify).toHaveBeenCalled())
        const [level, message] = notify.mock.calls[0]
        expect(level).toBe('success')
        expect(message).toMatch(/Quarterly lineage/)
        expect(message).toMatch(/anyone signed in to TestBrand/i)
    })

    it('does not call the server for the tier already set', () => {
        renderMenu({ visibility: 'workspace' })
        fireEvent.click(screen.getByText('Workspace'))
        expect(mockSetVisibility).not.toHaveBeenCalled()
    })
})

describe('guidance in the menu', () => {
    it('explains each tier instead of listing three bare words', () => {
        renderMenu()
        expect(screen.getByText(/anyone signed in to TestBrand/i)).toBeTruthy()
        expect(screen.getByText(/only you/i)).toBeTruthy()
    })

    it('marks which one is currently in force', () => {
        renderMenu({ visibility: 'workspace' })
        expect(screen.getByText('Current')).toBeTruthy()
    })
})

describe('the tier that needs approval', () => {
    beforeEach(() => {
        Object.assign(gate, { canPublish: false, canRequestPublish: true, blockedBy: 'workspace' })
    })

    it('routes to the Share dialog rather than firing a doomed request', async () => {
        const props = renderMenu()
        fireEvent.click(screen.getByText('Enterprise'))
        await waitFor(() => expect(props.onShare).toHaveBeenCalled())
        // A menu is the wrong place to ask for publication: the request
        // carries a note, and the dialog is where the audience panel
        // explains what publishing exposes.
        expect(mockSetVisibility).not.toHaveBeenCalled()
    })

    it('says so on the tile, and says who decides', () => {
        renderMenu()
        // Both the badge and the reason under it — the badge alone would
        // leave "approval from whom?" unanswered.
        expect(screen.getByText('Needs approval')).toBeTruthy()
        expect(screen.getByText(/ask a workspace admin/i)).toBeTruthy()
    })
})

describe('when the deployment has withdrawn the tier', () => {
    it('does not offer it at all', () => {
        Object.assign(gate, {
            canPublish: false, canRequestPublish: false,
            blockedBy: 'platform', enterpriseAvailable: false,
        })
        renderMenu()
        expect(screen.queryByText('Enterprise')).toBeNull()
    })
})

describe('saving layers as a template follows the layout templates switch', () => {
    const set = (values: Record<string, unknown>) =>
        useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, ...values } })
    afterEach(() => set({}))
    const open = () => {
        render(
            <ViewCardOverflowMenu
                viewId="view_1" viewName="Quarterly lineage" visibility="private" workspaceId="ws_1"
                onDelete={vi.fn()} onShare={vi.fn()}
                templateLayers={[{ id: 'l1', name: 'Sources', entityTypes: [], order: 0 }]}
            />,
        )
        fireEvent.click(screen.getByRole('button'))
    }

    it('offers it while templates are on', () => {
        open()
        expect(screen.getByText('Save layers as template…')).toBeTruthy()
    })

    it('offers nothing while an admin has them off', () => {
        set({ layoutTemplatesEnabled: false })
        open()
        expect(screen.getByText('Activity')).toBeTruthy()
        expect(screen.queryByText('Save layers as template…')).toBeNull()
    })
})

describe('versions, export and import: a preview behind one admin switch', () => {
    function openMenu() {
        const openViewEditor = vi.fn()
        render(
            <ViewEditorContext.Provider value={{ openViewEditor, closeViewEditor: vi.fn() }}>
                <ViewCardOverflowMenu
                    viewId="view_1" viewName="Quarterly lineage" visibility="private" workspaceId="ws_1"
                    onDelete={vi.fn()} onShare={vi.fn()} onEditLayout={vi.fn()}
                />
            </ViewEditorContext.Provider>,
        )
        fireEvent.click(screen.getByRole('button'))
    }
    const set = (values: Record<string, unknown>) =>
        useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, ...values } })
    afterEach(() => set({}))

    it('offers none of them while the preview is off, whatever the direction switches say', () => {
        set({ viewPortabilityEnabled: false, viewExportEnabled: true, viewImportEnabled: true })
        openMenu()
        expect(screen.getByText('Activity')).toBeTruthy()
        expect(screen.queryByText('Versions')).toBeNull()
        expect(screen.queryByText('Export…')).toBeNull()
        expect(screen.queryByText('Update from file…')).toBeNull()
    })

    it('offers them with the preview on, each direction following its own switch', () => {
        set({ viewPortabilityEnabled: true, viewExportEnabled: false, viewImportEnabled: true })
        openMenu()
        expect(screen.getByText('Versions')).toBeTruthy()
        expect(screen.queryByText('Export…')).toBeNull()
        expect(screen.getByText('Update from file…')).toBeTruthy()
    })
})

describe('asking a question follows the conversations switch', () => {
    const openMenu = () => {
        render(<ViewCardOverflowMenu viewId="view_1" viewName="Quarterly lineage" visibility="workspace" onDelete={vi.fn()} onShare={vi.fn()} />)
        fireEvent.click(screen.getByRole('button'))
    }
    const set = (values: Record<string, unknown>) =>
        useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, ...values } })
    afterEach(() => { set({}); useDiscussionsDrawer.setState({ target: null }) })

    it('offers nothing while conversations are off', () => {
        openMenu()
        expect(screen.queryByText('Ask a question')).toBeNull()
    })

    it('opens the questions drawer on the view, with the ask box open', () => {
        set({ conversationsEnabled: true })
        openMenu()
        fireEvent.click(screen.getByText('Ask a question'))
        expect(useDiscussionsDrawer.getState().target).toMatchObject({
            subject: { type: 'view', id: 'view_1', name: 'Quarterly lineage' }, compose: true,
        })
    })
})

describe('a menu taller than its card', () => {
    const openInCard = () => {
        render(
            <div data-testid="card" style={{ overflow: 'hidden', height: 120 }}>
                <ViewCardOverflowMenu viewId="view_1" viewName="Quarterly lineage" visibility="private" onDelete={vi.fn()} onShare={vi.fn()} />
            </div>,
        )
        fireEvent.click(screen.getByRole('button'))
    }

    it('opens outside the card, so the card cannot cut it off', () => {
        openInCard()
        expect(screen.getByTestId('card').contains(screen.getByText('Delete'))).toBe(false)
    })

    it('stays open when pressed inside, and closes when pressed elsewhere', () => {
        openInCard()
        fireEvent.mouseDown(screen.getByText('Share'))
        expect(screen.getByText('Delete')).toBeTruthy()
        fireEvent.mouseDown(document.body)
        expect(screen.queryByText('Delete')).toBeNull()
    })
})

describe('placing the menu', () => {
    const view = { width: 1440, height: 800 }

    it('opens below the button, right edges aligned', () => {
        expect(placeMenu({ top: 100, bottom: 130, right: 600 }, { width: 208, height: 300 }, view))
            .toEqual({ top: 134, left: 392, maxHeight: 658 })
    })

    it('opens above when below has less room than it needs and above has more', () => {
        expect(placeMenu({ top: 600, bottom: 630, right: 600 }, { width: 208, height: 300 }, view))
            .toEqual({ top: 296, left: 392, maxHeight: 588 })
    })

    it('is held to the room the window leaves, and scrolls inside it', () => {
        expect(placeMenu({ top: 300, bottom: 330, right: 600 }, { width: 208, height: 900 }, view))
            .toEqual({ top: 334, left: 392, maxHeight: 458 })
    })

    it('keeps clear of the window\'s edges', () => {
        expect(placeMenu({ top: 100, bottom: 130, right: 120 }, { width: 288, height: 100 }, view).left).toBe(8)
        expect(placeMenu({ top: 100, bottom: 130, right: 1440 }, { width: 288, height: 100 }, view).left).toBe(1144)
    })
})
