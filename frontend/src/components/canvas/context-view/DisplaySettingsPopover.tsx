/**
 * DisplaySettingsPopover — canvas display preferences for the Context View
 * toolbar. Houses four grouped controls:
 *
 *   1. Zoom — CSS scale on the layers area (75–150%)
 *   2. Density — minimal / compact / comfortable / spacious row sizing
 *   3. Entity type badge — show/hide the type pill under each row
 *   4. Subtle tree lines — dim the indent connectors
 *
 * Visually mirrors LineageDisplayPopover so the two header chips read as a
 * matched pair (same portal pattern, framer-motion entrance, trigger shape).
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { motion } from 'framer-motion'
import {
  ChevronDown,
  ChevronsUpDown,
  BellOff,
  Diff,
  Eye,
  EyeOff,
  FolderOpen,
  FolderTree,
  Maximize,
  Minimize,
  Minus,
  PanelTop,
  Plus,
  RotateCcw,
  Rows3,
  Rows4,
  Settings2,
  Sparkles,
  ZoomIn,
  MemoryStick,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import { useSchemaStore } from '@/store/schema'
import {
  usePreferencesStore,
  CANVAS_ZOOM_MAX,
  CANVAS_ZOOM_MIN,
  CANVAS_ZOOM_STEP,
  type CanvasDensity,
  type CanvasHeaderSize,
  type EmptyLayerMessage,
} from '@/store/preferences'

interface DisplaySettingsPopoverProps {
  canvasZoom: number | undefined
  onSetCanvasZoom: (n: number) => void
  canvasDensity: CanvasDensity | undefined
  onSetCanvasDensity: (density: CanvasDensity) => void
  showTypeBadge: boolean | undefined
  onToggleTypeBadge: () => void
  subtleTreeLines: boolean | undefined
  onToggleSubtleTreeLines: () => void
  onReset: () => void
}

interface DensityOption {
  mode: CanvasDensity
  label: string
  description: string
  icon: typeof Minimize
}

const DENSITY_OPTIONS: DensityOption[] = [
  { mode: 'minimal', label: 'Minimal', description: 'One line per entity — the most on screen', icon: Rows4 },
  { mode: 'compact', label: 'Compact', description: 'Tighter rows', icon: Minimize },
  { mode: 'comfortable', label: 'Comfortable', description: 'Balanced spacing', icon: Rows3 },
  { mode: 'spacious', label: 'Spacious', description: 'Larger rows and icons for readability (default)', icon: Maximize },
]

const HEADER_SIZE_OPTIONS: { size: CanvasHeaderSize; label: string; tip: string; band: number }[] = [
  { size: 'compact', label: 'Compact', tip: 'A slim header, with the name on one line', band: 5 },
  { size: 'comfortable', label: 'Comfortable', tip: 'The name on up to two lines (default)', band: 8 },
  { size: 'spacious', label: 'Spacious', tip: 'A larger name and icon, on up to two lines', band: 11 },
]

const EMPTY_LAYER_OPTIONS: { mode: EmptyLayerMessage; label: string; description: string }[] = [
  { mode: 'always', label: 'Always', description: 'An empty layer says it has nothing in it (default)' },
  { mode: 'tracing-hidden', label: 'Not while tracing', description: 'Left blank during a trace, when most layers hold none of its lineage' },
  { mode: 'never', label: 'Never', description: 'An empty layer is left blank' },
]

const POPOVER_WIDTH = 320

function formatZoom(z: number): string {
  return `${Math.round(z * 100)}%`
}

export function isDefaultState(props: {
  canvasZoom: number
  canvasDensity: CanvasDensity
  showTypeBadge: boolean
  subtleTreeLines: boolean
  /** Absent reads as the default (shown). */
  showEntityIcons?: boolean
  /** Absent reads as the default (shown). */
  showEntityIds?: boolean
  /** Absent reads as the default (off). */
  showMemoryUsage?: boolean
  /** Absent reads as the default (comfortable). */
  headerSize?: CanvasHeaderSize
  /** Absent reads as the default (shown). */
  showOffscreenLineMarkers?: boolean
  /** Absent reads as the default (shown). */
  showGraphDigest?: boolean
  /** Absent reads as the default (always). */
  emptyLayerMessage?: EmptyLayerMessage
}): boolean {
  return (
    Math.abs(props.canvasZoom - 1) < 0.001 &&
    props.canvasDensity === 'spacious' &&
    props.showTypeBadge === true &&
    props.subtleTreeLines === false &&
    props.showEntityIcons !== false &&
    props.showEntityIds !== false &&
    props.showMemoryUsage !== true &&
    (props.headerSize ?? 'comfortable') === 'comfortable' &&
    props.showOffscreenLineMarkers !== false &&
    props.showGraphDigest !== false &&
    (props.emptyLayerMessage ?? 'always') === 'always'
  )
}

export function DisplaySettingsPopover({
  canvasZoom: canvasZoomRaw,
  onSetCanvasZoom,
  canvasDensity: canvasDensityRaw,
  onSetCanvasDensity,
  showTypeBadge: showTypeBadgeRaw,
  onToggleTypeBadge,
  subtleTreeLines: subtleTreeLinesRaw,
  onToggleSubtleTreeLines,
  onReset,
}: DisplaySettingsPopoverProps) {
  // Defense-in-depth defaults: persisted state from earlier app versions
  // may surface these fields as `undefined` during hydration. The parent
  // already nullish-coalesces, but a missing default here would crash the
  // trigger render (e.g. `canvasDensity[0]`) before the parent can heal.
  const canvasZoom = canvasZoomRaw ?? 1
  const canvasDensity: CanvasDensity = canvasDensityRaw ?? 'spacious'
  const showTypeBadge = showTypeBadgeRaw ?? true
  const subtleTreeLines = subtleTreeLinesRaw ?? false

  const [open, setOpen] = useState(false)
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

  const showEntityIcons = usePreferencesStore((s) => s.showCanvasEntityIcons) ?? true
  const isCustom = !isDefaultState({ canvasZoom, canvasDensity, showTypeBadge, subtleTreeLines, showEntityIcons })
  const zoomPct = formatZoom(canvasZoom)

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-haspopup="dialog"
        aria-expanded={open}
        title="Display settings — zoom, density, badges, tree lines"
        className={cn(
          'flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium transition-all duration-300',
          open || isCustom
            ? 'bg-accent-lineage/15 border border-accent-lineage/35 text-ink shadow-sm shadow-accent-lineage/10 dark:bg-accent-lineage/20 dark:border-accent-lineage/30'
            : 'bg-black/[0.04] border border-black/[0.10] text-ink-muted hover:bg-black/[0.08] hover:text-ink dark:bg-white/[0.04] dark:border-white/[0.08] dark:hover:bg-white/[0.08]',
        )}
      >
        <Settings2 className="w-3.5 h-3.5" />
        <span className="flex items-center gap-1 tabular-nums">
          <ZoomIn className="w-3 h-3 text-accent-lineage/80 dark:text-accent-lineage" strokeWidth={2.4} />
          <span className="text-accent-lineage font-semibold">{zoomPct}</span>
          <span className="opacity-30 mx-0.5">·</span>
          <Rows3 className="w-3 h-3 text-accent-lineage/80 dark:text-accent-lineage" strokeWidth={2.4} />
          <span className="text-accent-lineage font-semibold capitalize">{canvasDensity[0]}</span>
        </span>
        <ChevronDown
          className={cn('w-3 h-3 transition-transform duration-200', open && 'rotate-180')}
        />
      </button>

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
              transition={{ duration: 0.15, ease: 'easeOut' }}
              role="dialog"
              aria-label="Display settings"
              style={{
                position: 'fixed',
                top: anchor.top,
                right: anchor.right,
                width: POPOVER_WIDTH,
                zIndex: 1000,
              }}
              className="rounded-xl bg-canvas-elevated/95 backdrop-blur-xl border border-black/[0.10] dark:border-white/[0.08] shadow-2xl shadow-black/20 dark:shadow-black/40 overflow-hidden"
            >
              {/* Title bar */}
              <div className="px-3 pt-3 pb-1 flex items-center gap-2 border-b border-black/[0.06] dark:border-white/[0.04]">
                <div className="w-6 h-6 rounded-lg bg-gradient-to-br from-accent-lineage/25 to-purple-500/15 flex items-center justify-center">
                  <Sparkles className="w-3.5 h-3.5 text-accent-lineage" strokeWidth={2.2} />
                </div>
                <div className="text-[12px] font-semibold text-ink tracking-tight">Display Settings</div>
                {isCustom && (
                  <button
                    type="button"
                    onClick={onReset}
                    className="ml-auto flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-medium text-ink-muted hover:text-ink hover:bg-black/[0.05] dark:hover:bg-white/[0.06] transition-colors"
                    title="Reset all display settings"
                  >
                    <RotateCcw className="w-3 h-3" />
                    Reset
                  </button>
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
              />
            </motion.div>
          )}
        </>,
        document.body,
      )}
    </>
  )
}

interface DisplaySettingsSectionsProps {
  canvasZoom: number
  onSetCanvasZoom: (n: number) => void
  canvasDensity: CanvasDensity
  onSetCanvasDensity: (density: CanvasDensity) => void
  showTypeBadge: boolean
  onToggleTypeBadge: () => void
  subtleTreeLines: boolean
  onToggleSubtleTreeLines: () => void
  /** Fit all layer columns into the viewport width (Cmd/Ctrl+0). */
  onFitToWidth?: () => void
  /** The Business view's short form: the memory switch only while it is on,
   *  so it can still be turned off. */
  simple?: boolean
}

/**
 * DisplaySettingsSections — the Zoom / Density / Toggles body shared by the
 * standalone DisplaySettingsPopover and the header's consolidated
 * DisplayMenu. Pure content, no trigger/shell/title-bar of its own.
 */
export function DisplaySettingsSections({
  canvasZoom,
  onSetCanvasZoom,
  canvasDensity,
  onSetCanvasDensity,
  showTypeBadge,
  onToggleTypeBadge,
  subtleTreeLines,
  onToggleSubtleTreeLines,
  onFitToWidth,
  simple = false,
}: DisplaySettingsSectionsProps) {
  const zoomPct = formatZoom(canvasZoom)
  const canZoomOut = canvasZoom > CANVAS_ZOOM_MIN + 0.001
  const canZoomIn = canvasZoom < CANVAS_ZOOM_MAX - 0.001
  // The icon toggle lives in the preferences store and is read here rather
  // than threaded through the header's four layers of props.
  const showEntityIcons = usePreferencesStore((s) => s.showCanvasEntityIcons) ?? true
  const toggleEntityIcons = usePreferencesStore((s) => s.toggleCanvasEntityIcons)
  // The Technical view's ID line; the Business view shows no IDs, so it has no switch.
  const showEntityIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const toggleEntityIds = usePreferencesStore((s) => s.toggleCanvasEntityIds)
  const showMemoryUsage = usePreferencesStore((s) => s.showMemoryUsage) ?? false
  const toggleMemoryUsage = usePreferencesStore((s) => s.toggleMemoryUsage)
  // Only a view whose members the server places — a subset, or one made from a query —
  // draws them inside their containers.
  const subsetView = useSchemaStore((s) => { const v = s.getActiveView(); return !!v?.search || !!v?.membership })
  const showWhereTheySit = usePreferencesStore((s) => s.showWhereTheySit) ?? true
  const toggleWhereTheySit = usePreferencesStore((s) => s.toggleWhereTheySit)
  const headerSize = usePreferencesStore((s) => s.canvasHeaderSize) ?? 'comfortable'
  const setHeaderSize = usePreferencesStore((s) => s.setCanvasHeaderSize)
  const showOffscreenMarkers = usePreferencesStore((s) => s.showOffscreenLineMarkers) ?? true
  const toggleOffscreenMarkers = usePreferencesStore((s) => s.toggleOffscreenLineMarkers)
  const showGraphDigest = usePreferencesStore((s) => s.showGraphDigest) ?? true
  const toggleGraphDigest = usePreferencesStore((s) => s.toggleGraphDigest)
  // Per person, like the relationship-ends switches: Reset leaves it alone.
  const showChangesInside = usePreferencesStore((s) => s.showChangesInside) ?? true
  const toggleChangesInside = usePreferencesStore((s) => s.toggleChangesInside)
  const emptyLayerMessage = usePreferencesStore((s) => s.emptyLayerMessage) ?? 'always'
  const setEmptyLayerMessage = usePreferencesStore((s) => s.setEmptyLayerMessage)
  const togglesOn = [showEntityIcons, !simple && showEntityIds, showTypeBadge, showOffscreenMarkers, showGraphDigest,
    showChangesInside, subtleTreeLines, showMemoryUsage, subsetView && showWhereTheySit].filter(Boolean).length

  return (
    <>
      {/* Zoom */}
      <CollapsibleSection id="zoom" icon={ZoomIn} title="Zoom" summary={zoomPct}>
        <div className="flex items-center gap-2 px-1 pt-2 pb-1">
          <button
            type="button"
            onClick={() => onSetCanvasZoom(canvasZoom - CANVAS_ZOOM_STEP)}
            disabled={!canZoomOut}
            className={cn(
              'flex-shrink-0 w-7 h-7 rounded-lg flex items-center justify-center border transition-colors',
              canZoomOut
                ? 'bg-black/[0.04] border-black/[0.10] text-ink-muted hover:bg-black/[0.08] hover:text-ink dark:bg-white/[0.04] dark:border-white/[0.08]'
                : 'bg-black/[0.02] border-black/[0.06] text-ink-muted/30 cursor-not-allowed dark:bg-white/[0.02] dark:border-white/[0.04]',
            )}
            aria-label="Zoom out"
          >
            <Minus className="w-3.5 h-3.5" />
          </button>
          <input
            type="range"
            min={CANVAS_ZOOM_MIN}
            max={CANVAS_ZOOM_MAX}
            step={CANVAS_ZOOM_STEP}
            value={canvasZoom}
            onChange={(e) => onSetCanvasZoom(parseFloat(e.target.value))}
            className="flex-1 accent-accent-lineage"
            aria-label="Canvas zoom"
          />
          <button
            type="button"
            onClick={() => onSetCanvasZoom(canvasZoom + CANVAS_ZOOM_STEP)}
            disabled={!canZoomIn}
            className={cn(
              'flex-shrink-0 w-7 h-7 rounded-lg flex items-center justify-center border transition-colors',
              canZoomIn
                ? 'bg-black/[0.04] border-black/[0.10] text-ink-muted hover:bg-black/[0.08] hover:text-ink dark:bg-white/[0.04] dark:border-white/[0.08]'
                : 'bg-black/[0.02] border-black/[0.06] text-ink-muted/30 cursor-not-allowed dark:bg-white/[0.02] dark:border-white/[0.04]',
            )}
            aria-label="Zoom in"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => onSetCanvasZoom(1)}
            className="flex-shrink-0 px-2 h-7 rounded-lg text-[10.5px] font-semibold text-ink-muted hover:text-accent-lineage hover:bg-accent-lineage/10 transition-colors"
          >
            100%
          </button>
          {onFitToWidth && (
            <button
              type="button"
              onClick={onFitToWidth}
              title="Fit all layers into the viewport width (⌘/Ctrl+0)"
              className="flex-shrink-0 px-2 h-7 rounded-lg text-[10.5px] font-semibold text-ink-muted hover:text-accent-lineage hover:bg-accent-lineage/10 transition-colors"
            >
              Fit
            </button>
          )}
        </div>
      </CollapsibleSection>

      <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

      {/* Density */}
      <DensitySection
        density={canvasDensity}
        onDensity={onSetCanvasDensity}
        description="Row height, padding, and icon size in every layer column."
      />

      <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

      {/* Header size — each layer's header: its height, name and icon. */}
      <CollapsibleSection
        id="header-size"
        icon={PanelTop}
        title="Header size"
        summary={HEADER_SIZE_OPTIONS.find(o => o.size === headerSize)?.label ?? 'Comfortable'}
      >
        <p className="px-1 pt-1 pb-2 text-[11px] text-ink-muted/80 leading-snug">
          How tall each layer&rsquo;s header is, with its name and icon.
        </p>
        <div role="radiogroup" aria-label="Header size" className="grid grid-cols-3 gap-1.5">
          {HEADER_SIZE_OPTIONS.map(opt => {
            const active = headerSize === opt.size
            return (
              <HoverTip key={opt.size} className="flex" label={opt.tip}>
                <button
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setHeaderSize(opt.size)}
                  className={cn(
                    'flex-1 flex flex-col items-center gap-1.5 px-2 py-2 rounded-lg border text-[11px] font-medium transition-colors',
                    active
                      ? 'bg-accent-lineage/15 border-accent-lineage/40 text-accent-lineage shadow-sm shadow-accent-lineage/10 dark:bg-accent-lineage/20 dark:border-accent-lineage/35'
                      : 'bg-black/[0.02] border-transparent text-ink-muted hover:bg-black/[0.05] hover:border-black/[0.08] hover:text-ink dark:bg-white/[0.02] dark:hover:bg-white/[0.05] dark:hover:border-white/[0.06]',
                  )}
                >
                  <HeaderSizeGlyph band={opt.band} />
                  <span>{opt.label}</span>
                </button>
              </HoverTip>
            )
          })}
        </div>
      </CollapsibleSection>

      <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

      {/* Toggles */}
      <CollapsibleSection
        id="chrome"
        icon={Eye}
        title="Display options"
        summary={`${togglesOn} on`}
      >
        <div className="pt-1.5 space-y-1.5">
        {subsetView && (
          <ToggleRow
            label="Show where they sit"
            description={showWhereTheySit
              ? 'Each member inside the containers drawn in its layer'
              : 'Each member a row of its own, naming where it sits'}
            icon={FolderTree}
            active={showWhereTheySit}
            onClick={toggleWhereTheySit}
            accent="cyan"
          />
        )}
        <ToggleRow
          label="Show entity icons"
          description={showEntityIcons ? 'Each row shows its type\'s icon' : 'Names only — no icons'}
          icon={showEntityIcons ? Eye : EyeOff}
          active={showEntityIcons}
          onClick={toggleEntityIcons}
          accent="cyan"
        />
        {!simple && (
          <ToggleRow
            label="Show entity IDs"
            description="Each entity’s ID under its name — beside it at the minimal density."
            icon={showEntityIds ? Eye : EyeOff}
            active={showEntityIds}
            onClick={toggleEntityIds}
            accent="cyan"
          />
        )}
        <ToggleRow
          label="Show entity type badge"
          description={canvasDensity === 'minimal' ? 'Not shown on Minimal rows' : showTypeBadge ? 'Type label shown under each row' : 'Type label hidden'}
          icon={showTypeBadge ? Eye : EyeOff}
          active={showTypeBadge}
          onClick={onToggleTypeBadge}
          accent="cyan"
        />
        <ToggleRow
          label="Show off-screen markers"
          description={showOffscreenMarkers
            ? 'How much more is past each column’s top and bottom, and the lines that lead there'
            : 'No count at a column’s top or bottom'}
          icon={ChevronsUpDown}
          active={showOffscreenMarkers}
          onClick={toggleOffscreenMarkers}
          accent="cyan"
        />
        <ToggleRow
          label="Show what’s new on this graph"
          description={showGraphDigest
            ? 'A note of what was published since your last visit'
            : 'No note of new versions on any graph — a review waiting on you still shows'}
          icon={showGraphDigest ? Sparkles : BellOff}
          active={showGraphDigest}
          onClick={toggleGraphDigest}
          accent="cyan"
        />
        <ToggleRow
          label="Count changes inside rows"
          description={showChangesInside
            ? 'On a draft, how many saved changes a folded row holds — click the count to step through them'
            : 'No count on folded rows — a changed row still shows its own change'}
          icon={Diff}
          active={showChangesInside}
          onClick={toggleChangesInside}
          accent="cyan"
        />
        {(!simple || showMemoryUsage) && (
          <ToggleRow
            label="Show memory usage"
            description={showMemoryUsage ? 'Always shown, bottom right' : 'Shown only when the tab is heavy'}
            icon={MemoryStick}
            active={showMemoryUsage}
            onClick={toggleMemoryUsage}
            accent="purple"
          />
        )}
        <ToggleRow
          label="Subtle tree lines"
          description={subtleTreeLines ? 'Connectors dimmed' : 'Connectors at full intensity'}
          icon={Rows3}
          active={subtleTreeLines}
          onClick={onToggleSubtleTreeLines}
          accent="purple"
        />
        </div>
      </CollapsibleSection>

      <div className="h-px bg-black/[0.08] dark:bg-white/[0.06] mx-3" />

      {/* Empty layers — what a column with nothing in it says. */}
      <CollapsibleSection
        id="empty-layers"
        icon={FolderOpen}
        title="Empty layers"
        summary={EMPTY_LAYER_OPTIONS.find(o => o.mode === emptyLayerMessage)?.label ?? 'Always'}
      >
        <p className="px-1 pt-1 pb-2 text-[11px] text-ink-muted/80 leading-snug">
          When a layer with nothing in it says so.
          <span className="block mt-0.5">A column built around an entity that is gone always says why.</span>
        </p>
        <div role="radiogroup" aria-label="Empty layers" className="flex flex-col gap-1">
          {EMPTY_LAYER_OPTIONS.map(opt => {
            const active = emptyLayerMessage === opt.mode
            return (
              <button
                key={opt.mode}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => setEmptyLayerMessage(opt.mode)}
                className={cn(
                  'flex items-start gap-2.5 px-2.5 py-2 rounded-lg border text-left transition-colors',
                  active
                    ? 'bg-accent-lineage/15 border-accent-lineage/40 shadow-sm shadow-accent-lineage/10 dark:bg-accent-lineage/20 dark:border-accent-lineage/35'
                    : 'bg-black/[0.02] border-transparent hover:bg-black/[0.05] hover:border-black/[0.08] dark:bg-white/[0.02] dark:hover:bg-white/[0.05] dark:hover:border-white/[0.06]',
                )}
              >
                <div
                  className={cn(
                    'mt-0.5 w-3.5 h-3.5 rounded-full border-2 flex-shrink-0 flex items-center justify-center transition-colors',
                    active && 'border-accent-lineage',
                  )}
                >
                  {active && <div className="w-1.5 h-1.5 rounded-full bg-accent-lineage" />}
                </div>
                <div className="min-w-0 flex-1">
                  <div className={cn('text-[12px] font-medium leading-tight', active ? 'text-accent-lineage' : 'text-ink')}>
                    {opt.label}
                  </div>
                  <div className="text-[11px] text-ink-muted/80 leading-snug mt-0.5">{opt.description}</div>
                </div>
              </button>
            )
          })}
        </div>
      </CollapsibleSection>
    </>
  )
}

/** How tightly a canvas draws its entities: Minimal, Compact, Comfortable or Spacious — the
 *  Context View's rows, and the new Graph board's cards. `description` says what it sizes there. */
export function DensitySection({ density, onDensity, description }: {
  density: CanvasDensity
  onDensity: (density: CanvasDensity) => void
  description: string
}) {
  const densityLabel = DENSITY_OPTIONS.find(o => o.mode === density)?.label ?? 'Spacious'
  return (
    <CollapsibleSection id="density" icon={Rows3} title="Density" summary={densityLabel}>
      <p className="px-1 pt-1 pb-2 text-[11px] text-ink-muted/80 leading-snug">
        {description}
      </p>
      <div role="radiogroup" aria-label="Canvas density" className="grid grid-cols-4 gap-1.5">
        {DENSITY_OPTIONS.map(opt => {
          const active = density === opt.mode
          const Icon = opt.icon
          return (
            <button
              key={opt.mode}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onDensity(opt.mode)}
              title={opt.description}
              className={cn(
                'flex flex-col items-center gap-1 px-2 py-2 rounded-lg border text-[11px] font-medium transition-colors',
                active
                  ? 'bg-accent-lineage/15 border-accent-lineage/40 text-accent-lineage shadow-sm shadow-accent-lineage/10 dark:bg-accent-lineage/20 dark:border-accent-lineage/35'
                  : 'bg-black/[0.02] border-transparent text-ink-muted hover:bg-black/[0.05] hover:border-black/[0.08] hover:text-ink dark:bg-white/[0.02] dark:hover:bg-white/[0.05] dark:hover:border-white/[0.06]',
              )}
            >
              <Icon className="w-3.5 h-3.5" strokeWidth={2.2} />
              <span>{opt.label}</span>
            </button>
          )
        })}
      </div>
    </CollapsibleSection>
  )
}

/** A column in miniature for Header size: its header band at the size it is
 *  drawn — icon tile and name — over two rows. */
function HeaderSizeGlyph({ band }: { band: number }) {
  const tile = band - 2
  return (
    <svg aria-hidden width="32" height="22" viewBox="0 0 32 22">
      <rect x="0" y="0" width="32" height={band} rx="2" fill="currentColor" fillOpacity={0.18} />
      <rect x="2" y={(band - tile) / 2} width={tile} height={tile} rx="1" fill="currentColor" />
      <rect x={tile + 5} y={band / 2 - 1} width="13" height="2" rx="1" fill="currentColor" fillOpacity={0.75} />
      <rect x="0" y={band + 2} width="32" height="3" rx="1.5" fill="currentColor" fillOpacity={0.12} />
      <rect x="0" y={band + 7} width="32" height="3" rx="1.5" fill="currentColor" fillOpacity={0.12} />
    </svg>
  )
}

/**
 * CollapsibleSection — accordion section whose COLLAPSED header still
 * communicates its state (active value shown inline), so collapsing
 * optimizes space without hiding what's configured. Open/closed state
 * persists across sessions.
 */
const SECTIONS_STORAGE_KEY = 'nx-display-sections'

function useSectionOpen(id: string): [boolean, () => void] {
  const [open, setOpen] = useState<boolean>(() => {
    try {
      return JSON.parse(localStorage.getItem(SECTIONS_STORAGE_KEY) ?? '{}')[id] !== false
    } catch {
      return true
    }
  })
  const toggle = useCallback(() => {
    setOpen(prev => {
      const next = !prev
      try {
        const all = JSON.parse(localStorage.getItem(SECTIONS_STORAGE_KEY) ?? '{}')
        all[id] = next
        localStorage.setItem(SECTIONS_STORAGE_KEY, JSON.stringify(all))
      } catch { /* storage unavailable — session-only state */ }
      return next
    })
  }, [id])
  return [open, toggle]
}

export function CollapsibleSection({
  id,
  icon: Icon,
  title,
  summary,
  children,
}: {
  id: string
  icon: typeof Eye
  title: string
  /** Active value shown in the header — visible even when collapsed. */
  summary?: string
  children: React.ReactNode
}) {
  const [open, toggle] = useSectionOpen(id)
  return (
    <div className="px-3 pt-2.5 pb-2">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className="w-full flex items-center gap-1.5 px-1 text-[10px] font-semibold tracking-[0.1em] uppercase text-ink-muted/80 hover:text-ink transition-colors"
      >
        <Icon className="w-3 h-3" />
        <span>{title}</span>
        <span className="ml-auto flex items-center gap-1.5">
          {summary && <span className="tabular-nums text-accent-lineage/80">{summary}</span>}
          <ChevronDown className={cn('w-3 h-3 transition-transform duration-150', !open && '-rotate-90')} />
        </span>
      </button>
      {open && children}
    </div>
  )
}

interface ToggleRowProps {
  label: string
  description: string
  icon: typeof Eye
  active: boolean
  onClick: () => void
  accent: 'cyan' | 'purple'
  /** Shown but not switchable — another switch it depends on is off. */
  disabled?: boolean
}

export function ToggleRow({ label, description, icon: Icon, active, onClick, accent, disabled }: ToggleRowProps) {
  const activeBg = accent === 'cyan'
    ? 'bg-cyan-500/12 border-cyan-500/35 shadow-sm shadow-cyan-500/10 dark:bg-cyan-400/15 dark:border-cyan-400/30'
    : 'bg-purple-500/12 border-purple-500/35 shadow-sm shadow-purple-500/10 dark:bg-purple-400/15 dark:border-purple-400/30'
  const knobBg = accent === 'cyan' ? 'bg-cyan-500/85 dark:bg-cyan-400/80' : 'bg-purple-500/85 dark:bg-purple-400/80'
  const labelActiveColor = accent === 'cyan' ? 'text-cyan-700 dark:text-cyan-300' : 'text-purple-700 dark:text-purple-300'
  return (
    <button
      type="button"
      role="switch"
      aria-checked={active}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        'w-full flex items-center gap-3 px-2.5 py-2 rounded-lg border text-left transition-colors',
        disabled && 'opacity-50 cursor-not-allowed',
        active
          ? activeBg
          : 'bg-black/[0.02] border-transparent hover:bg-black/[0.05] hover:border-black/[0.08] dark:bg-white/[0.02] dark:hover:bg-white/[0.05] dark:hover:border-white/[0.06]',
      )}
    >
      <div
        className={cn(
          'flex-shrink-0 w-[32px] h-[18px] rounded-full relative transition-colors duration-200',
          active ? knobBg : 'bg-ink-muted/25 dark:bg-white/15',
        )}
      >
        <div
          className={cn(
            'absolute top-[2px] w-3.5 h-3.5 rounded-full bg-white shadow-sm transition-all duration-200',
            active ? 'left-[15px]' : 'left-[2px]',
          )}
        />
      </div>
      <div className="min-w-0 flex-1">
        <div className={cn(
          'text-[12px] font-medium leading-tight flex items-center gap-1.5',
          active ? labelActiveColor : 'text-ink',
        )}>
          <Icon className="w-3.5 h-3.5" strokeWidth={2.2} />
          <span>{label}</span>
        </div>
        <div className="text-[11px] text-ink-muted/80 leading-snug mt-0.5">{description}</div>
      </div>
    </button>
  )
}
