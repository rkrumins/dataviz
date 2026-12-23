/**
 * The board's keys: `?` on the board (or the keyboard button beside the zoom) lists them, as the
 * Explorer, Activity and Templates pages list theirs. Only what the board answers to — its edit
 * keys only where it takes edits — written the way this platform writes them.
 *
 * `?` on the board opens this list rather than the app's Help, so the list leads there — and to
 * this canvas's own guide page, in a tab of its own so the board stays as it is.
 */
import { Keyboard } from 'lucide-react'
import { KeyboardShortcutsDialog, type ShortcutGroup } from '@/components/explorer/KeyboardShortcutsDialog'
import { DocsLink } from '@/components/help/DocsLink'
import { HoverTip } from '@/components/ui/HoverTip'
import { Kbd } from '@/components/ui/Kbd'
import { formatShortcut, isApplePlatform } from '@/lib/platform'
import { useHelpPanelStore } from '@/store/helpPanel'

/** `"mod+shift+f"` → `⌘ ⇧ F` on Apple, `Ctrl Shift F` elsewhere: one chip a key. */
const chips = (shortcut: string, apple: boolean) => shortcut.split('+').map((key) => formatShortcut(key, apple))

function boardGroups(writable: boolean, apple: boolean): ShortcutGroup[] {
  const k = (shortcut: string) => chips(shortcut, apple)
  const groups: ShortcutGroup[] = [
    {
      title: 'Move about',
      items: [
        { keys: k('/'), label: 'Search this view' },
        { keys: k('mod+shift+f'), label: 'All search results', hint: 'In a panel beside the board' },
        { keys: k('mod+0'), label: 'Fit the board' },
        { keys: [...k('mod'), '1', '2', '3'], label: 'Zoom to 50%, 75% or 100%' },
        { keys: ['↑', '↓', '←', '→'], label: 'Walk the structure panel', hint: '→ opens a level, ← closes it' },
        { keys: ['?'], label: 'Show these shortcuts' },
      ],
    },
    {
      title: 'On the board’s cards',
      items: [
        { keys: ['Tab'], label: 'To the board, then a card’s tools', hint: 'The card selected, else the first' },
        { keys: ['↑', '↓'], label: 'The card before or after', hint: `Selecting it; with ${formatShortcut('mod', apple)}, only moving` },
        { keys: ['Home', 'End'], label: 'The first or the last card' },
        { keys: ['→'], label: 'Open a card, or step inside it', hint: 'A table’s columns too' },
        { keys: ['←'], label: 'Close a card, or step out of it' },
        { keys: k('space'), label: 'Add it to the selection, or take it out' },
        { keys: k('shift+f10'), label: 'The card’s menu', hint: 'Or the menu key' },
        { keys: ['↑', '↓', ...k('enter')], label: 'Pick from a deck', hint: '→ picks it and opens it' },
      ],
    },
    {
      title: 'Select and view',
      items: [
        { keys: k('mod+a'), label: 'Select everything drawn' },
        { keys: k('enter'), label: 'Details of the one selected' },
        { keys: k('mod+c'), label: 'Copy what is selected', hint: 'As URNs' },
        { keys: k('mod+shift+p'), label: 'Find an entity or an action' },
        { keys: k('esc'), label: 'Close, clear, or let go', hint: 'A menu, the drawer, the search, then the selection' },
      ],
    },
    {
      title: 'Trace and Lens',
      items: [
        { keys: k('t'), label: 'Trace what is selected' },
        { keys: [formatShortcut('shift', apple), 'Double-click'], label: 'Trace from a card' },
        { keys: k('mod+i'), label: 'Open or fold the trace’s dock', hint: 'While tracing' },
        { keys: k('esc'), label: 'Leave the trace', hint: 'The board comes back as it was' },
        { keys: k('f'), label: 'The Lens on the one selected' },
      ],
    },
  ]
  if (writable) {
    groups.push({
      title: 'Edit',
      items: [
        { keys: k('n'), label: 'New entity' },
        { keys: k('f2'), label: 'Rename the one selected' },
        { keys: k('mod+d'), label: 'Duplicate', hint: `${formatShortcut('mod+shift+d', apple)} to choose what comes with it` },
        { keys: [apple ? '⌫' : 'Delete'], label: 'Delete from the data' },
        { keys: k('c'), label: 'Link from the one selected', hint: 'With nothing selected, the Connect tool' },
        { keys: k('enter'), label: 'Move it to another parent', hint: 'On a card’s grip' },
        { keys: k('enter'), label: 'Link it to…', hint: 'On a card’s link handle' },
        { keys: k('mod+z'), label: 'Undo', hint: `${formatShortcut('mod+shift+z', apple)} to redo` },
      ],
    })
  }
  return groups
}

export function BoardShortcuts({ open, onClose, writable }: {
  open: boolean
  onClose: () => void
  /** The board takes edits: its edit keys are listed too. */
  writable: boolean
}) {
  return (
    <KeyboardShortcutsDialog
      isOpen={open}
      onClose={onClose}
      sections={boardGroups(writable, isApplePlatform())}
      // Five groups, and Ctrl/Shift chips off Apple: wider than the Explorer's card, and taller
      // than a short window — it scrolls there.
      className="max-w-2xl max-h-[calc(100dvh-2rem)] overflow-y-auto"
      footer={(
        <div className="flex items-center justify-between gap-3 text-[11px] text-ink-muted">
          <span>On the board, <Kbd shortcut="?" /> opens this list rather than Help.</span>
          <span className="flex shrink-0 items-center gap-1">
            <DocsLink slug="graph-board" newTab label="Guide to this canvas" className="px-2.5 py-1 text-xs font-medium" />
            <button
              type="button"
              className="shrink-0 rounded-lg px-2.5 py-1 text-xs font-medium text-accent-lineage hover:bg-accent-lineage/10 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
              onClick={() => {
                onClose()
                useHelpPanelStore.getState().openHelp()
              }}
            >
              Open Help
            </button>
          </span>
        </div>
      )}
    />
  )
}

/** Beside the zoom: the board's keys, a click away. */
export function ShortcutsButton({ onOpen }: { onOpen: () => void }) {
  return (
    <HoverTip label="Keyboard shortcuts" shortcut="?">
      <button
        type="button"
        aria-label="Keyboard shortcuts"
        className="nodrag nopan glass-panel-subtle rounded-xl h-9 w-9 flex items-center justify-center shadow-lg text-ink-secondary hover:text-ink transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
        onClick={onOpen}
      >
        <Keyboard className="w-4 h-4" aria-hidden />
      </button>
    </HoverTip>
  )
}
