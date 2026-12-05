/**
 * The board's Arrange menu: put cards moved by hand back in their place, and the view's default
 * arrangement — save the board as it (an editor, on the published view), go back to it, or clear
 * it. Each reader's own arrangement saves itself as they go; this menu is for the view's.
 *
 * Non-modal and portaled, as every dropdown in the toolbar is (see MoreMenu).
 */
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import { BookmarkCheck, BookmarkX, ChevronDown, LayoutTemplate, RotateCcw, Sparkles } from 'lucide-react'
import type { ReactNode } from 'react'
import { HoverTip } from '@/components/ui/HoverTip'
import { cn } from '@/lib/utils'

const itemClass =
  'flex items-start gap-2.5 px-2.5 py-2 text-xs text-ink rounded-lg cursor-pointer outline-none ' +
  'hover:bg-accent-lineage/10 focus:bg-accent-lineage/10 data-[disabled]:opacity-40 data-[disabled]:cursor-not-allowed'

function Item({ icon, title, detail, onSelect, disabled }: {
  icon: ReactNode
  title: string
  detail: string
  onSelect: () => void
  disabled?: boolean
}) {
  return (
    <DropdownMenu.Item className={itemClass} onSelect={onSelect} disabled={disabled}>
      <span className="w-4 h-4 mt-px shrink-0 text-accent-lineage [&>svg]:w-4 [&>svg]:h-4">{icon}</span>
      <span className="min-w-0">
        <span className="block font-medium">{title}</span>
        <span className="block text-[11px] text-ink-muted leading-snug">{detail}</span>
      </span>
    </DropdownMenu.Item>
  )
}

export interface ArrangeMenuProps {
  /** Put the cards moved by hand back, and re-sort by lineage. Absent: nothing to tidy. */
  onTidy?: () => void
  /** Save the board as the view's default; `whyNot` says why it can't be (and disables it). */
  onSaveDefault: () => void
  saveDefaultWhyNot: string | null
  /** The view has a default arrangement. */
  hasDefault: boolean
  /** The board is the view's default (nothing to go back to). */
  atDefault: boolean
  /** Forget the reader's own arrangement: back to the view's default, or the top level. */
  onReset: () => void
  /** Clear the view's default (editors). Absent: not offered. */
  onClearDefault?: () => void
  /** A save is under way. */
  saving: boolean
}

export function ArrangeMenu({ onTidy, onSaveDefault, saveDefaultWhyNot, hasDefault, atDefault, onReset, onClearDefault, saving }: ArrangeMenuProps) {
  return (
    <DropdownMenu.Root modal={false}>
      <HoverTip className="inline-flex" label="Arrange" detail="Tidy the board, and the view's default arrangement">
        <DropdownMenu.Trigger asChild>
          <button
            type="button"
            className={cn(
              'inline-flex items-center gap-2 h-9 pl-3 pr-2.5 rounded-xl text-sm font-medium whitespace-nowrap transition-colors',
              'text-ink-secondary hover:bg-black/[0.05] dark:hover:bg-white/[0.07]',
              'data-[state=open]:bg-black/[0.06] dark:data-[state=open]:bg-white/[0.08] data-[state=open]:text-ink',
            )}
          >
            <LayoutTemplate className="w-4 h-4" />
            Arrange
            <ChevronDown className="w-3.5 h-3.5 opacity-60" />
          </button>
        </DropdownMenu.Trigger>
      </HoverTip>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          sideOffset={8}
          align="start"
          className="w-[300px] max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.10] dark:border-white/[0.08] rounded-xl shadow-2xl shadow-black/20 dark:shadow-black/40 p-1.5 z-50 animate-in fade-in zoom-in-95"
        >
          {onTidy && (
            <>
              <Item
                icon={<Sparkles />}
                title="Tidy up"
                detail="Cards you moved go back in line, and everything reads in its lineage's direction again"
                onSelect={onTidy}
              />
              <DropdownMenu.Separator className="h-px bg-glass-border my-1.5 mx-1" />
            </>
          )}
          <DropdownMenu.Label className="px-2.5 pt-1 pb-1.5 text-[10.5px] font-semibold uppercase tracking-wide text-ink-muted">
            This view’s default
          </DropdownMenu.Label>
          <Item
            icon={<BookmarkCheck />}
            title={saving ? 'Saving…' : 'Save as the view’s default'}
            detail={saveDefaultWhyNot ?? 'Everyone who hasn’t arranged this view opens it like this'}
            onSelect={onSaveDefault}
            disabled={!!saveDefaultWhyNot || saving}
          />
          <Item
            icon={<RotateCcw />}
            title={hasDefault ? 'Back to the view’s default' : 'Back to the top level'}
            detail={hasDefault ? 'Forget your own arrangement of this view' : 'Close everything and forget your own arrangement'}
            onSelect={onReset}
            disabled={atDefault}
          />
          {onClearDefault && hasDefault && (
            <Item
              icon={<BookmarkX />}
              title="Clear the view’s default"
              detail="Readers who haven’t arranged it open it on the top level"
              onSelect={onClearDefault}
              disabled={saving}
            />
          )}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  )
}
