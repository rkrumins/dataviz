/**
 * useCanvasKeyboard - Keyboard shortcuts for canvas operations
 *
 * Provides a consistent keyboard experience across all canvas views:
 * - Delete/Backspace: Delete selected nodes/edges
 * - Cmd/Ctrl+D: Duplicate selected nodes
 * - Cmd/Ctrl+A: Select all
 * - Cmd/Ctrl+C: Copy URN to clipboard
 * - Cmd/Ctrl+Z: Undo (future)
 * - Cmd/Ctrl+Shift+Z: Redo (future)
 * - Enter: Edit selected node
 * - Escape: Clear selection / Cancel operation
 * - T: Trace lineage from selected node
 * - N: Create new node
 * - /: Focus the view search box
 * - Cmd/Ctrl+Shift+F: Toggle the search results panel
 * - Cmd/Ctrl+Shift+P: Open the canvas action palette (Cmd/Ctrl+K is the
 *   app-wide palette only — see layout/CommandPalette.tsx)
 */

import { useEffect, useCallback, useRef } from 'react'
import { useCanvasStore } from '@/store/canvas'
import { isInKeyboardScope } from '@/lib/keyboardScope'

// ============================================
// Types
// ============================================

export interface CanvasKeyboardHandlers {
    /** Delete selected nodes/edges */
    onDelete?: () => void
    /** Duplicate selected nodes */
    onDuplicate?: () => void
    /** Shift + Cmd/Ctrl + D: Duplicate… with its choices. */
    onDuplicateWithOptions?: () => void
    /** Select all nodes */
    onSelectAll?: () => void
    /** Copy URN to clipboard */
    onCopy?: () => void
    /** Edit selected node */
    onEdit?: () => void
    /** Clear selection / Cancel */
    onCancel?: () => void
    /** Trace from selected node */
    onTrace?: () => void
    /** Create new node */
    onCreate?: () => void
    /** Arm edge connect-mode from the selected node */
    onConnectMode?: () => void
    /** Undo last action */
    onUndo?: () => void
    /** Redo last undone action */
    onRedo?: () => void
    /** Open command palette */
    onCommandPalette?: () => void
    /** Fit the canvas to the viewport width (Cmd/Ctrl+0) */
    onFitView?: () => void
    /** Jump to a zoom preset (Cmd/Ctrl+1/2/3) */
    onZoomPreset?: (level: 1 | 2 | 3) => void
    /** Open the Lineage Lens on the selected node (F) */
    onFocusLens?: () => void
    /** Rename the selected entity in place (F2) — only canvases that pass it take the key */
    onRename?: () => void
    /** Focus the view search box (/). */
    onFocusSearch?: () => void
    /** Toggle the search results panel (Cmd/Ctrl+Shift+F). */
    onToggleSearchPanel?: () => void
    /** List the canvas's keys (?) — only canvases that pass it take the key from the app's Help */
    onShowShortcuts?: () => void
}

export interface UseCanvasKeyboardOptions {
    /** Whether keyboard shortcuts are enabled */
    enabled?: boolean
    /** Handlers for keyboard actions */
    handlers: CanvasKeyboardHandlers
    /** Container element (for scoping, defaults to document) */
    containerRef?: React.RefObject<HTMLElement>
}

// ============================================
// Interactive-target guard
// ============================================

/**
 * Roles whose focused element is activated by Enter. Cancelling Enter on one
 * of these breaks the control — the canvas has no claim on the key there.
 */
const ACTIVATION_ROLES = new Set([
    'button', 'link', 'menuitem', 'menuitemcheckbox', 'menuitemradio',
    'option', 'tab', 'checkbox', 'radio', 'switch',
])

/** Does Enter already do something on this element without our help? */
function activatesOnEnter(el: HTMLElement): boolean {
    if (el.tagName === 'BUTTON') return true
    if (el.tagName === 'A' && el.hasAttribute('href')) return true
    const role = el.getAttribute('role')
    return role !== null && ACTIVATION_ROLES.has(role)
}

// ============================================
// Hook Implementation
// ============================================

export function useCanvasKeyboard({
    enabled = true,
    handlers,
    containerRef,
}: UseCanvasKeyboardOptions) {
    // Store handlers in ref to avoid dependency issues
    const handlersRef = useRef(handlers)
    handlersRef.current = handlers

    // The defaults read the store when a key is pressed — never by subscription: this hook sits
    // in every canvas, and a whole-store subscription re-rendered the canvas on every write.
    const defaultDelete = useCallback(() => {
        const s = useCanvasStore.getState()
        s.selectedNodeIds.forEach(id => s.removeNode(id))
        s.selectedEdgeIds.forEach(id => s.removeEdge(id))
        s.clearSelection()
    }, [])

    const defaultCancel = useCallback(() => {
        useCanvasStore.getState().clearSelection()
    }, [])
    
    // Keyboard event handler
    const handleKeyDown = useCallback((e: KeyboardEvent) => {
        if (!enabled) return
        
        // Don't handle if typing in an input/textarea
        const target = e.target as HTMLElement
        if (
            target.tagName === 'INPUT' || 
            target.tagName === 'TEXTAREA' || 
            target.isContentEditable
        ) {
            return
        }
        // A drawer or dialog owns the keys typed inside it (Backspace there is not "delete the
        // selected node").
        if (isInKeyboardScope(target)) return
        
        const isMod = e.metaKey || e.ctrlKey
        const isShift = e.shiftKey

        // Focus search: / (no modifier)
        if (e.key === '/' && !isMod) {
            e.preventDefault()
            handlersRef.current.onFocusSearch?.()
            return
        }

        // The canvas's keys: ? — where a canvas lists them. The app's Help listens for it on the
        // window, after this listener: the canvas answers it, and Help never sees it. A modal
        // open over the canvas keeps it (and Help answers there, as everywhere else).
        if (e.key === '?' && !isMod && handlersRef.current.onShowShortcuts) {
            if (document.querySelector('[aria-modal="true"]:not([aria-hidden="true"])')) return
            e.preventDefault()
            e.stopPropagation()
            handlersRef.current.onShowShortcuts()
            return
        }

        // Toggle search results panel: Cmd/Ctrl + Shift + F
        if (isMod && isShift && e.key.toLowerCase() === 'f') {
            e.preventDefault()
            handlersRef.current.onToggleSearchPanel?.()
            return
        }

        // Canvas action palette: Cmd/Ctrl + Shift + P (Cmd/Ctrl+K is the
        // app-wide palette only — see layout/CommandPalette.tsx)
        if (isMod && isShift && e.key.toLowerCase() === 'p') {
            e.preventDefault()
            handlersRef.current.onCommandPalette?.()
            return
        }

        // Fit to width: Cmd/Ctrl + 0
        if (isMod && e.key === '0') {
            e.preventDefault()
            handlersRef.current.onFitView?.()
            return
        }

        // Zoom presets: Cmd/Ctrl + 1 / 2 / 3
        if (isMod && (e.key === '1' || e.key === '2' || e.key === '3')) {
            e.preventDefault()
            handlersRef.current.onZoomPreset?.(Number(e.key) as 1 | 2 | 3)
            return
        }

        // Select All: Cmd/Ctrl + A
        if (isMod && e.key === 'a') {
            e.preventDefault()
            handlersRef.current.onSelectAll?.()
            return
        }
        
        // Copy: Cmd/Ctrl + C
        if (isMod && e.key === 'c') {
            e.preventDefault()
            handlersRef.current.onCopy?.()
            return
        }
        
        // Duplicate with options: Shift + Cmd/Ctrl + D
        if (isMod && isShift && e.key.toLowerCase() === 'd') {
            e.preventDefault()
            handlersRef.current.onDuplicateWithOptions?.()
            return
        }

        // Duplicate: Cmd/Ctrl + D
        if (isMod && e.key === 'd') {
            e.preventDefault()
            handlersRef.current.onDuplicate?.()
            return
        }
        
        // Undo: Cmd/Ctrl + Z
        if (isMod && !isShift && e.key === 'z') {
            e.preventDefault()
            handlersRef.current.onUndo?.()
            return
        }
        
        // Redo: Cmd/Ctrl + Shift + Z
        if (isMod && isShift && e.key === 'z') {
            e.preventDefault()
            handlersRef.current.onRedo?.()
            return
        }
        
        // Delete: Backspace or Delete
        if (e.key === 'Backspace' || e.key === 'Delete') {
            e.preventDefault()
            if (handlersRef.current.onDelete) {
                handlersRef.current.onDelete()
            } else {
                defaultDelete()
            }
            return
        }
        
        // Edit: Enter (when node selected)
        //
        // Enter is also how the browser activates a focused button or link, and
        // this listener sits on `document` — so cancelling it unconditionally
        // (which the old code did, BEFORE the optional-chained call, so it fired
        // with no handler wired too) killed every button and link in the app for
        // as long as any canvas was mounted. Act only when there is something to
        // do, and never when the key already belongs to the focused control.
        if (e.key === 'Enter' && !isMod) {
            if (handlersRef.current.onEdit && !activatesOnEnter(target)) {
                e.preventDefault()
                handlersRef.current.onEdit()
            }
            return
        }
        
        // Cancel / Clear: Escape
        if (e.key === 'Escape') {
            e.preventDefault()
            if (handlersRef.current.onCancel) {
                handlersRef.current.onCancel()
            } else {
                defaultCancel()
            }
            return
        }
        
        // Trace: T
        if (e.key === 't' && !isMod) {
            e.preventDefault()
            handlersRef.current.onTrace?.()
            return
        }
        
        // Create: N
        if (e.key === 'n' && !isMod) {
            e.preventDefault()
            handlersRef.current.onCreate?.()
            return
        }

        // Connect mode: C (no modifier — Cmd/Ctrl+C is copy, handled above)
        if (e.key === 'c' && !isMod) {
            e.preventDefault()
            handlersRef.current.onConnectMode?.()
            return
        }

        // Rename: F2 — taken only where a canvas renames, so elsewhere the key stays the page's
        if (e.key === 'F2' && !isMod) {
            if (handlersRef.current.onRename) {
                e.preventDefault()
                handlersRef.current.onRename()
            }
            return
        }

        // Lineage Lens: F (no modifier — mirrors T for trace)
        if (e.key === 'f' && !isMod) {
            e.preventDefault()
            handlersRef.current.onFocusLens?.()
            return
        }
    }, [enabled, defaultDelete, defaultCancel])
    
    // Attach event listener
    useEffect(() => {
        const target = containerRef?.current ?? document
        target.addEventListener('keydown', handleKeyDown as EventListener)
        
        return () => {
            target.removeEventListener('keydown', handleKeyDown as EventListener)
        }
    }, [handleKeyDown, containerRef])
}

// ============================================
// Shortcut Display Helper
// ============================================

export const KEYBOARD_SHORTCUTS = [
    { key: '⌘/Ctrl + ⇧ + P', action: 'Command Palette' },
    { key: '/', action: 'Search this view' },
    { key: '⌘/Ctrl + ⇧ + F', action: 'Search results panel' },
    { key: '⌘/Ctrl + A', action: 'Select All' },
    { key: '⌘/Ctrl + C', action: 'Copy URN' },
    { key: '⌘/Ctrl + D', action: 'Duplicate' },
    { key: '⌘/Ctrl + Z', action: 'Undo' },
    { key: '⌘/Ctrl + ⇧ + Z', action: 'Redo' },
    { key: 'Delete / ⌫', action: 'Delete Selected' },
    { key: 'Enter', action: 'Edit Selected' },
    { key: 'Escape', action: 'Cancel / Deselect' },
    { key: 'T', action: 'Trace Lineage' },
    { key: 'F', action: 'Focus Connections' },
    { key: 'N', action: 'New Entity' },
    { key: '⌘/Ctrl + 0', action: 'Fit to Width' },
    { key: '⌘/Ctrl + 1/2/3', action: 'Zoom 50% / 75% / 100%' },
]

export default useCanvasKeyboard

