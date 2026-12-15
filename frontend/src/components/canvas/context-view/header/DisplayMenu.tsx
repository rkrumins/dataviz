/**
 * DisplayMenu — the Context View header's single "Display" popover.
 *
 * Consolidates what used to be two separate header chips —
 * DisplaySettingsPopover (canvas zoom/density/badges) and
 * LineageDisplayPopover (edge density/direction) — behind one trigger, so
 * the toolbar doesn't ask users to hunt across two lookalike buttons for
 * display controls. Composed from the sections each original popover
 * already exports (`DisplaySettingsSections`, `LineageDisplaySections`);
 * this file owns only the trigger, shell, and section headers.
 *
 * Unlike the old LineageDisplayPopover (hidden entirely when Lineage was
 * off), the Lineage appearance section here always renders — muted and
 * inert via `lineageEnabled={false}` — so users can discover it exists.
 *
 * `CanvasDisplayMenu` is the same trigger and popover on the Graph and
 * Hierarchy canvases, with what they can change about how they draw.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { motion } from 'framer-motion'
import {
  ChevronDown, Diff, Eye, EyeOff, FolderTree, Grid3X3, Map as MapIcon, MemoryStick, Minus, MousePointer2, MoveRight, Plus,
  RotateCcw, Settings2, Sliders, SlidersHorizontal, Spline, Unlink, Wrench, ZoomIn,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { usePreferencesStore, type CanvasDensity, type LineageRenderMode } from '@/store/preferences'
import { usePersonaMode } from '@/store/persona'
import { resolveLineageDirectionColors, DEFAULT_LINEAGE_DIRECTION_COLORS } from '@/lib/lineageDirectionColors'
import { CollapsibleSection, DensitySection, DisplaySettingsSections, ToggleRow, isDefaultState } from '../DisplaySettingsPopover'
import {
  AppearanceSection, DirectionColors, EdgeDensitySection, LineageDisplaySections, LineWeightSection,
} from '../LineageDisplayPopover'
import { useFolded } from './toolbarFold'

export interface DisplayMenuProps {
  // Canvas — zoom / density / badges / tree lines
  canvasZoom: number | undefined
  onSetCanvasZoom: (n: number) => void
  canvasDensity: CanvasDensity | undefined
  onSetCanvasDensity: (density: CanvasDensity) => void
  showTypeBadge: boolean | undefined
  onToggleTypeBadge: () => void
  subtleTreeLines: boolean | undefined
  onToggleSubtleTreeLines: () => void
  onReset: () => void
  /** Fit all layer columns into the viewport width (Cmd/Ctrl+0). */
  onFitToWidth?: () => void

  // Lineage appearance — edge density / direction arrows
  lineageRenderMode: LineageRenderMode
  onSetLineageRenderMode: (mode: LineageRenderMode) => void
  showEdgeDirection: boolean
  onToggleEdgeDirection: () => void

  /** When false, the Lineage appearance section renders muted + inert with
   *  a one-line hint, instead of being hidden outright. */
  lineageEnabled: boolean

  /** Opens the orphaned-entities panel. Absent = no Advanced section. */
  onOpenOrphans?: () => void
}

const POPOVER_WIDTH = 320

export function DisplayMenu({
  canvasZoom: canvasZoomRaw,
  onSetCanvasZoom,
  canvasDensity: canvasDensityRaw,
  onSetCanvasDensity,
  showTypeBadge: showTypeBadgeRaw,
  onToggleTypeBadge,
  subtleTreeLines: subtleTreeLinesRaw,
  onToggleSubtleTreeLines,
  onReset,
  onFitToWidth,
  lineageRenderMode,
  onSetLineageRenderMode,
  showEdgeDirection,
  onToggleEdgeDirection,
  lineageEnabled,
  onOpenOrphans,
}: DisplayMenuProps) {
  // Defense-in-depth defaults — see DisplaySettingsPopover for rationale.
  const canvasZoom = canvasZoomRaw ?? 1
  const canvasDensity: CanvasDensity = canvasDensityRaw ?? 'spacious'
  const showTypeBadge = showTypeBadgeRaw ?? true
  const subtleTreeLines = subtleTreeLinesRaw ?? false

  const showEntityIcons = usePreferencesStore((s) => s.showCanvasEntityIcons) ?? true
  const showEntityIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const showMemoryUsage = usePreferencesStore((s) => s.showMemoryUsage) ?? false
  const headerSize = usePreferencesStore((s) => s.canvasHeaderSize) ?? 'comfortable'
  const showOffscreenLineMarkers = usePreferencesStore((s) => s.showOffscreenLineMarkers) ?? true
  const showGraphDigest = usePreferencesStore((s) => s.showGraphDigest) ?? true
  const emptyLayerMessage = usePreferencesStore((s) => s.emptyLayerMessage) ?? 'always'
  const lineagePortSides = usePreferencesStore((s) => s.lineagePortSides) ?? 'direction'
  // The Business view's Display is the canvas and how many lines it draws; how
  // they move, their arrows and their markers, and the Advanced tools, are the
  // Technical view's.
  const technical = usePersonaMode() === 'technical'
  const setLineagePortSides = usePreferencesStore((s) => s.setLineagePortSides)
  // The entity IDs switch is the Technical view's: IDs hidden there are no reason for Business to offer Reset.
  const isCustom = !isDefaultState({
    canvasZoom, canvasDensity, showTypeBadge, subtleTreeLines, showEntityIcons, showMemoryUsage,
    showEntityIds: !technical || showEntityIds,
    headerSize, showOffscreenLineMarkers, showGraphDigest, emptyLayerMessage,
  })

  return (
    <DisplayPopover label="Change how the canvas is drawn — zoom, density, badges and lineage">
      {(close) => (
        <>
          {/* Section: Canvas */}
          <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
            <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
              <Settings2 className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
            </div>
            <div className="text-[12px] font-semibold text-ink tracking-tight">Canvas</div>
            {isCustom && (
              <HoverTip
                className="ml-auto inline-flex"
                label="Put the canvas settings back to their defaults"
                detail="Zoom, density, header size, icons, IDs, badges, off-screen markers, what’s new, tree lines, the memory gauge and empty layers"
              >
                <button
                  type="button"
                  onClick={onReset}
                  className="flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-medium text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.06] transition-colors"
                >
                  <RotateCcw className="w-3 h-3" />
                  Reset
                </button>
              </HoverTip>
            )}
          </div>

          <DisplaySettingsSections
            canvasZoom={canvasZoom}
            onSetCanvasZoom={onSetCanvasZoom}
            canvasDensity={canvasDensity}
            onSetCanvasDensity={onSetCanvasDensity}
            showTypeBadge={showTypeBadge}
            onToggleTypeBadge={onToggleTypeBadge}
            subtleTreeLines={subtleTreeLines}
            onToggleSubtleTreeLines={onToggleSubtleTreeLines}
            onFitToWidth={onFitToWidth}
            simple={!technical}
          />

          <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

          {/* Section: Relationships — how a relationship's ends are named,
              wherever one is shown; apart from Lineage, which may be off. */}
          <SectionHeader icon={Spline} title="Relationships" />
          <EndPathsSection hover />

          <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

          {/* Section: Lineage appearance */}
          <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
            <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
              <Sliders className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
            </div>
            <div className="text-[12px] font-semibold text-ink tracking-tight">Lineage appearance</div>
          </div>

          {!lineageEnabled && (
            <p className="px-3 pt-2 pb-1 text-[11px] text-ink-muted/70 leading-snug">
              {technical ? 'Turn on Lineage to adjust edge appearance' : 'Turn on Lineage to change how lines are drawn'}
            </p>
          )}

          <LineageDisplaySections
            lineageRenderMode={lineageRenderMode}
            onSetLineageRenderMode={onSetLineageRenderMode}
            showEdgeDirection={showEdgeDirection}
            onToggleEdgeDirection={onToggleEdgeDirection}
            lineagePortSides={lineagePortSides}
            onSetLineagePortSides={setLineagePortSides}
            disabled={!lineageEnabled}
            simple={!technical}
          />

          {technical && onOpenOrphans && (
            <>
              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

              {/* Section: Advanced — power-user tools, kept last so the
                  everyday settings stay first. */}
              <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
                <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
                  <Wrench className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
                </div>
                <div className="text-[12px] font-semibold text-ink tracking-tight">Advanced</div>
              </div>

              <div className="p-2">
                <HoverTip
                  className="flex"
                  label="List entities with no parent in the data whose type normally sits inside another"
                  detail="Opens a side panel — the canvas stays as it is"
                >
                  <button
                    type="button"
                    onClick={() => { close(); onOpenOrphans() }}
                    className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-[12px] font-medium text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.06] transition-colors"
                  >
                    <Unlink className="w-3.5 h-3.5" />
                    Orphaned entities…
                  </button>
                </HoverTip>
              </div>
            </>
          )}
        </>
      )}
    </DisplayPopover>
  )
}

/** The Display trigger and its popover; `children` draws the popover's body,
 *  handed a way to close it. */
function DisplayPopover({ label, children }: { label: string; children: (close: () => void) => ReactNode }) {
  const [open, setOpen] = useState(false)
  const folded = useFolded('display')
  const [anchor, setAnchor] = useState<{ top: number; right: number } | null>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    if (!open) return
    const update = () => {
      const rect = triggerRef.current?.getBoundingClientRect()
      if (!rect) return
      setAnchor({
        top: rect.bottom + 8,
        right: window.innerWidth - rect.right,
      })
    }
    update()
    window.addEventListener('resize', update)
    window.addEventListener('scroll', update, true)
    return () => {
      window.removeEventListener('resize', update)
      window.removeEventListener('scroll', update, true)
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node
      const insideTrigger = triggerRef.current?.contains(target) ?? false
      const insidePopover = popoverRef.current?.contains(target) ?? false
      if (!insideTrigger && !insidePopover) setOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <>
      <HoverTip
        className="inline-flex"
        label={label}
        detail="Affects what you see, never the view itself"
      >
      <button
        ref={triggerRef}
        data-tour="canvas-display"
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-haspopup="dialog"
        aria-expanded={open}
        data-toolbar-item="display"
        className={cn(
          'flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium transition duration-300',
          open
            ? 'bg-accent-lineage/15 border border-accent-lineage/35 text-ink shadow-sm shadow-accent-lineage/10 dark:bg-accent-lineage/20 dark:border-accent-lineage/30'
            : 'bg-black/[0.04] border border-black/[0.10] text-ink-muted hover:bg-black/[0.08] hover:text-ink dark:bg-white/[0.04] dark:border-white/[0.08] dark:hover:bg-white/[0.08]',
          folded && 'px-2.5',
        )}
      >
        <SlidersHorizontal className="w-4 h-4" strokeWidth={2.2} />
        <span data-toolbar-label className={folded ? 'sr-only' : undefined}>Display</span>
        <ChevronDown className={cn('w-3.5 h-3.5 transition-transform duration-200', open && 'rotate-180')} />
      </button>
      </HoverTip>

      {/* Portal escapes the header's stacking context (it has backdrop-filter,
          which creates one) so the popover is layered above the canvas body
          and reliably receives clicks. */}
      {/* No AnimatePresence: the popover unmounts instantly on close so an
          interrupted exit can never strand an invisible click-blocker at
          z-1000 over the toolbar. It still animates in. */}
      {typeof document !== 'undefined' && createPortal(
        <>
          {open && anchor && (
            <motion.div
              ref={popoverRef}
              initial={{ opacity: 0, y: -6, scale: 0.97 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              transition={{ duration: 0.1, ease: 'easeOut' }}
              role="dialog"
              aria-label="Display"
              style={{
                position: 'fixed',
                top: anchor.top,
                right: anchor.right,
                width: POPOVER_WIDTH,
                zIndex: 1000,
                // The menu can outgrow the window (Canvas + Lineage
                // sections) — cap it to the space below the trigger and
                // let the BODY scroll. Without this it clipped with no
                // way to reach the lower settings.
                maxHeight: `calc(100vh - ${anchor.top}px - 16px)`,
              }}
              className="flex flex-col rounded-xl bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.10] dark:border-white/[0.08] shadow-2xl shadow-black/20 dark:shadow-black/40 overflow-hidden"
            >
              <div className="flex-1 min-h-0 overflow-y-auto custom-scrollbar">
                {children(() => setOpen(false))}
              </div>
            </motion.div>
          )}
        </>,
        document.body,
      )}
    </>
  )
}

export interface CanvasDisplayMenuProps {
  /** The Graph's zoom. Absent on a canvas without one (the Hierarchy). */
  zoom?: { onZoomIn: () => void; onZoomOut: () => void; onFit: () => void }
  /** The Graph's minimap and dot grid switches. */
  mapAndGrid?: boolean
  /** How many of its lines the canvas draws at once — the new Graph board's own setting. */
  lines?: { mode: LineageRenderMode; onMode: (mode: LineageRenderMode) => void }
  /** The new Graph board, which also draws to the reader's density, entity icons, line weight,
   *  line motion, lineage colours, arrows and frosted cards: offered here, with a Reset. */
  board?: boolean
}

const ZOOM_BUTTON = 'flex-shrink-0 h-7 rounded-lg flex items-center justify-center border transition-colors '
  + 'bg-black/[0.04] border-black/[0.10] text-ink-muted hover:bg-black/[0.08] hover:text-ink dark:bg-white/[0.04] dark:border-white/[0.08]'

/** Whether what the board's Display menu shows is as it comes — of what this view of the menu
 *  shows: the Technical view's switches are no reason for the Business view to offer Reset (as on
 *  the Context View). */
function boardAtDefaults(s: ReturnType<typeof usePreferencesStore.getState>, technical: boolean): boolean {
  const colors = resolveLineageDirectionColors(s.lineageDirectionColors)
  const sameColor = (a: string, b: string) => a.toLowerCase() === b.toLowerCase()
  return (s.canvasDensity ?? 'spacious') === 'spacious'
    && s.showCanvasEntityIcons !== false
    && (!technical || s.showCanvasEntityIds !== false)
    && s.showCanvasTypeBadge !== false
    && s.showMinimap !== false
    && s.showGrid !== false
    && s.showMemoryUsage !== true
    && (s.boardLineMode ?? 'auto') === 'auto'
    && (s.lineWeight ?? 'regular') === 'regular'
    && sameColor(colors.in, DEFAULT_LINEAGE_DIRECTION_COLORS.in)
    && sameColor(colors.out, DEFAULT_LINEAGE_DIRECTION_COLORS.out)
    && (!technical || ((s.lineageMotion ?? 'focus') === 'focus' && s.frostedCards !== true && s.showEdgeDirection !== false))
}

/**
 * Display on the Graph and Hierarchy canvases: the Graph's zoom, minimap and
 * dot grid (its Technical-only Canvas Controls once held them) and, on both,
 * each entity's ID — the Technical view's, as on the Context View — and its
 * type badge. On the new Graph board (`board`), also its density, entity
 * icons, memory usage and lines — how many, how heavy, how they move, their
 * colours and arrows — and frosted cards, with a Reset.
 */
export function CanvasDisplayMenu({ zoom, mapAndGrid = false, lines, board = false }: CanvasDisplayMenuProps) {
  const technical = usePersonaMode() === 'technical'
  const showEntityIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const toggleEntityIds = usePreferencesStore((s) => s.toggleCanvasEntityIds)
  const showTypeBadge = usePreferencesStore((s) => s.showCanvasTypeBadge) ?? true
  const toggleTypeBadge = usePreferencesStore((s) => s.toggleCanvasTypeBadge)
  const showMinimap = usePreferencesStore((s) => s.showMinimap)
  const toggleMinimap = usePreferencesStore((s) => s.toggleMinimap)
  const showGrid = usePreferencesStore((s) => s.showGrid)
  const toggleGrid = usePreferencesStore((s) => s.toggleGrid)
  // The board's own: the other canvases draw none of them.
  const density = usePreferencesStore((s) => s.canvasDensity) ?? 'spacious'
  const setDensity = usePreferencesStore((s) => s.setCanvasDensity)
  const showEntityIcons = usePreferencesStore((s) => s.showCanvasEntityIcons) ?? true
  const toggleEntityIcons = usePreferencesStore((s) => s.toggleCanvasEntityIcons)
  const showMemoryUsage = usePreferencesStore((s) => s.showMemoryUsage) ?? false
  const toggleMemoryUsage = usePreferencesStore((s) => s.toggleMemoryUsage)
  const showArrows = usePreferencesStore((s) => s.showEdgeDirection) ?? true
  const toggleArrows = usePreferencesStore((s) => s.toggleEdgeDirection)
  // A person's switch, the Context View's too: Reset leaves it alone.
  const showChangesInside = usePreferencesStore((s) => s.showChangesInside) ?? true
  const toggleChangesInside = usePreferencesStore((s) => s.toggleChangesInside)
  const resetBoard = usePreferencesStore((s) => s.resetBoardDisplaySettings)
  const custom = usePreferencesStore((s) => board && !boardAtDefaults(s, technical))
  const switchesOn = [technical && showEntityIds, showTypeBadge, board && showEntityIcons, mapAndGrid && showMinimap, mapAndGrid && showGrid,
    board && showMemoryUsage, board && showChangesInside].filter(Boolean).length

  return (
    <DisplayPopover label={board
      ? 'Change how the graph is drawn — zoom, density, cards and lines'
      : zoom
        ? 'Change how the graph is drawn — zoom, IDs, badges, minimap and grid'
        : 'Change how the rows are drawn — IDs and type badges'}
    >
      {() => (
        <>
          <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
            <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
              <Settings2 className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
            </div>
            <div className="text-[12px] font-semibold text-ink tracking-tight">Canvas</div>
            {custom && (
              <HoverTip
                className="ml-auto inline-flex"
                label="Put the graph’s display settings back to their defaults"
                detail="Density, icons, IDs, type badges, the minimap and grid, and how many lines are drawn, their weight, motion, colours and arrows, and frosted cards"
              >
                <button
                  type="button"
                  onClick={resetBoard}
                  className="flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-medium text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.06] transition-colors"
                >
                  <RotateCcw className="w-3 h-3" />
                  Reset
                </button>
              </HoverTip>
            )}
          </div>

          {zoom && (
            <>
              <CollapsibleSection id="graph-zoom" icon={ZoomIn} title="Zoom">
                <div className="flex items-center gap-2 px-1 pt-2 pb-1">
                  <button type="button" onClick={zoom.onZoomOut} aria-label="Zoom out" className={cn(ZOOM_BUTTON, 'w-7')}>
                    <Minus className="w-3.5 h-3.5" />
                  </button>
                  <button type="button" onClick={zoom.onZoomIn} aria-label="Zoom in" className={cn(ZOOM_BUTTON, 'w-7')}>
                    <Plus className="w-3.5 h-3.5" />
                  </button>
                  <button type="button" onClick={zoom.onFit} className={cn(ZOOM_BUTTON, 'px-2.5 text-[10.5px] font-semibold')}>
                    Fit the graph
                  </button>
                </div>
              </CollapsibleSection>
              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />
            </>
          )}

          {board && (
            <>
              <DensitySection density={density} onDensity={setDensity} description="How large each card is, and how much it says." />
              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />
            </>
          )}

          {lines && !board && (
            <>
              <EdgeDensitySection mode={lines.mode} onMode={lines.onMode} simple={!technical} extras={false} />
              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />
            </>
          )}

          <CollapsibleSection id="graph-chrome" icon={Eye} title="Display options" summary={`${switchesOn} on`}>
            <div className="pt-1.5 space-y-1.5">
              {technical && (
                <ToggleRow
                  label="Show entity IDs"
                  description="Each entity’s ID under its name"
                  icon={showEntityIds ? Eye : EyeOff}
                  active={showEntityIds}
                  onClick={toggleEntityIds}
                  accent="cyan"
                />
              )}
              <ToggleRow
                label="Show entity type badge"
                description={board
                  ? showTypeBadge ? 'Each card names its type under its name' : 'Only its type’s colour dot'
                  : showTypeBadge ? 'Type label shown above each name' : 'Type label hidden'}
                icon={showTypeBadge ? Eye : EyeOff}
                active={showTypeBadge}
                onClick={toggleTypeBadge}
                accent="cyan"
              />
              {board && (
                <ToggleRow
                  label="Show entity icons"
                  description={showEntityIcons ? 'Each card shows its type’s icon' : 'Names only — no icons'}
                  icon={showEntityIcons ? Eye : EyeOff}
                  active={showEntityIcons}
                  onClick={toggleEntityIcons}
                  accent="cyan"
                />
              )}
              {mapAndGrid && (
                <>
                  <ToggleRow
                    label="Show minimap"
                    description="An overview of the whole graph, bottom right"
                    icon={MapIcon}
                    active={showMinimap}
                    onClick={toggleMinimap}
                    accent="purple"
                  />
                  <ToggleRow
                    label="Show dot grid"
                    description="Dots behind the graph"
                    icon={Grid3X3}
                    active={showGrid}
                    onClick={toggleGrid}
                    accent="purple"
                  />
                </>
              )}
              {board && (
                <ToggleRow
                  label="Count changes inside cards"
                  description={showChangesInside
                    ? 'On a draft, how many saved changes a closed card holds — click the count to step through them'
                    : 'No count on closed cards — a changed card still shows its own change'}
                  icon={Diff}
                  active={showChangesInside}
                  onClick={toggleChangesInside}
                  accent="cyan"
                />
              )}
              {/* The tab's memory, bottom right: the Technical view's, or anyone's while it is on (as
                  on the Context View). */}
              {board && (technical || showMemoryUsage) && (
                <ToggleRow
                  label="Show memory usage"
                  description={showMemoryUsage ? 'Always shown, bottom right' : 'Shown only when the tab is heavy'}
                  icon={MemoryStick}
                  active={showMemoryUsage}
                  onClick={toggleMemoryUsage}
                  accent="purple"
                />
              )}
            </div>
          </CollapsibleSection>

          {board && (
            <>
              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

              {/* Lines: how many, how heavy, how they move, their colours and arrows. */}
              <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
                <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
                  <Sliders className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
                </div>
                <div className="text-[12px] font-semibold text-ink tracking-tight">Lines</div>
              </div>

              {lines && (
                <>
                  <EdgeDensitySection mode={lines.mode} onMode={lines.onMode} simple={!technical} extras={false} />
                  <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />
                </>
              )}

              <LineWeightSection disabled={false} />

              <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

              {technical ? (
                <>
                  <AppearanceSection disabled={false} partners={false} />

                  <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

                  <CollapsibleSection id="edge-direction" icon={MoveRight} title="Direction" summary={showArrows ? 'On' : 'Off'}>
                    <div className="pt-1.5">
                      <ToggleRow
                        label="Arrow markers"
                        description={showArrows ? 'An arrow where each line ends, the way it flows' : 'Off — lines end without an arrow'}
                        icon={MoveRight}
                        active={showArrows}
                        onClick={toggleArrows}
                        accent="cyan"
                      />
                    </div>
                  </CollapsibleSection>
                </>
              ) : (
                <div className="px-3 pb-3">
                  <DirectionColors disabled={false} />
                </div>
              )}
            </>
          )}

          <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />
          <EndPathsSection />
        </>
      )}
    </DisplayPopover>
  )
}

function SectionHeader({ icon: Icon, title }: { icon: typeof Spline; title: string }) {
  return (
    <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
      <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
        <Icon className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
      </div>
      <div className="text-[12px] font-semibold text-ink tracking-tight">{title}</div>
    </div>
  )
}

/** The person's switches for the containers each relationship end sits in.
 *  `hover` adds the one for the tip on a hovered line — only a canvas that
 *  draws one offers it. */
function EndPathsSection({ hover = false }: { hover?: boolean }) {
  const shown = usePreferencesStore((s) => s.showEndPaths) ?? true
  const toggle = usePreferencesStore((s) => s.toggleEndPaths)
  const onHover = usePreferencesStore((s) => s.showEndPathsOnHover) ?? true
  const toggleOnHover = usePreferencesStore((s) => s.toggleEndPathsOnHover)
  const on = [shown, hover && shown && onHover].filter(Boolean).length
  return (
    <CollapsibleSection id="relationship-ends" icon={FolderTree} title="Where ends sit" summary={`${on} on`}>
      <div className="pt-1.5 space-y-1.5">
        <ToggleRow
          label="Show where each end sits"
          description="Each end’s containers, top first — wherever a relationship is shown or reviewed"
          icon={FolderTree}
          active={shown}
          onClick={toggle}
          accent="cyan"
        />
        {hover && (
          <ToggleRow
            label="In the tip on a hovered line"
            description={shown ? 'Where both ends sit, while you point at a line' : 'Turn on the switch above first'}
            icon={MousePointer2}
            active={shown && onHover}
            onClick={toggleOnHover}
            accent="cyan"
            disabled={!shown}
          />
        )}
      </div>
    </CollapsibleSection>
  )
}
