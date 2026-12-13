/**
 * ExplorerViewCard — Aligned, consistent card layout.
 *
 * Every card renders the same vertical sections at the same heights:
 *   Header → Badges → Description → Preview → Tags → Synced → Footer
 * Empty sections still occupy their space for grid alignment.
 *
 * Actions (open, favourite, share) float top-right on hover.
 */
import { Link } from 'react-router-dom'
import {
  Heart,
  ExternalLink,
  Pencil,
  AlertTriangle,
  Check,
  RotateCcw,
  Trash2,
} from 'lucide-react'
import type { View } from '@/services/viewApiService'
import type { DataSourceProviderInfo } from '@/components/admin/workspace/useWorkspaceDetailData'
import { cn } from '@/lib/utils'
import { HoverTip } from '@/components/ui/HoverTip'
import type { ViewUsage } from '@/services/contentInsightsService'
import { FavouriteTip, favouriteSentence, ViewUsageCounters, ViewUsageNote } from './ViewUsage'
import { VISIBILITY_ICON, visibilityDescription, visibilityLabel } from '@/lib/viewVisibility'
import { timeAgo } from '@/lib/timeAgo'
import { TimeStamp } from '@/components/ui/TimeStamp'
import { DynamicIcon, resolveViewIcon, viewTypeMeta } from '@/lib/viewUtils'
import { ViewCardOverflowMenu } from '@/components/explorer/ViewCardOverflowMenu'
import { ViewScopeBadge } from '@/components/explorer/ViewScopeBadge'
import { ContributorTrail } from '@/features/view-filters/components/ContributorTrail'
import { HeartBurstButton } from '@/components/explorer/HeartBurstButton'
import { SourceKindBadge } from '@/features/view-filters/components/SourceKindBadge'
import { layersOfViewConfig } from '@/components/templates/fromView'
import type { SubjectCount } from '@/services/discussionsService'
import { QuestionCountChip } from '@/features/discussions/QuestionCountChip'
import { useDiscussionsDrawer } from '@/features/discussions/drawerStore'

// View type theme (label + colours) comes from the SHARED resolver in
// lib/viewUtils — see viewTypeMeta(). Do not reintroduce a local map: a
// per-component copy is exactly how the recents strip drifted into rendering a
// different icon and colour for the same view the grid showed.

// Deterministic tag colors from a curated palette
const TAG_COLORS = [
  { bg: 'bg-blue-500/10', text: 'text-blue-600 dark:text-blue-400', border: 'border-blue-500/20' },
  { bg: 'bg-violet-500/10', text: 'text-violet-600 dark:text-violet-400', border: 'border-violet-500/20' },
  { bg: 'bg-emerald-500/10', text: 'text-emerald-600 dark:text-emerald-400', border: 'border-emerald-500/20' },
  { bg: 'bg-amber-500/10', text: 'text-amber-600 dark:text-amber-400', border: 'border-amber-500/20' },
  { bg: 'bg-rose-500/10', text: 'text-rose-600 dark:text-rose-400', border: 'border-rose-500/20' },
  { bg: 'bg-cyan-500/10', text: 'text-cyan-600 dark:text-cyan-400', border: 'border-cyan-500/20' },
  { bg: 'bg-indigo-500/10', text: 'text-indigo-600 dark:text-indigo-400', border: 'border-indigo-500/20' },
  { bg: 'bg-teal-500/10', text: 'text-teal-600 dark:text-teal-400', border: 'border-teal-500/20' },
]

function tagColor(tag: string) {
  let hash = 0
  for (let i = 0; i < tag.length; i++) hash = ((hash << 5) - hash + tag.charCodeAt(i)) | 0
  return TAG_COLORS[Math.abs(hash) % TAG_COLORS.length]
}

// Data from the shared module — see lib/viewVisibility (eight surfaces
// used to carry drifting copies of this map).
// The tier NAME tells nobody who can actually open the view — "Enterprise"
// is a label, not an answer. The shared description is the answer, and it
// costs a title attribute.
const VISIBILITY_META: Record<string, { icon: React.ElementType; label: string; hint: string }> = {
  enterprise: { icon: VISIBILITY_ICON.enterprise, label: visibilityLabel('enterprise'), hint: visibilityDescription('enterprise') },
  workspace: { icon: VISIBILITY_ICON.workspace, label: visibilityLabel('workspace'), hint: visibilityDescription('workspace') },
  private: { icon: VISIBILITY_ICON.private, label: visibilityLabel('private'), hint: visibilityDescription('private') },
}

const HEALTH_INDICATOR: Record<string, { color: string; tooltip: string }> = {
  warning: { color: 'text-amber-500', tooltip: 'Data source may have changed' },
  broken: { color: 'text-red-500', tooltip: 'Data source has been deleted' },
  stale: { color: 'text-amber-400/70', tooltip: 'View has not been updated recently' },
}

// ─── Mini preview illustrations ─────────────────────────────────
/**
 * DRAWN ON THE SHAPE OF ITS FRAME. These were all 120x48 — 5:2 — inside a card
 * slot that is roughly 5.4:1, and `preserveAspectRatio` defaults to `meet`, so
 * each one scaled to the shorter side and landed about 130px wide in a 280px
 * box. Two thirds of the frame was empty, which is what made the picture read
 * as a small cluster stranded in a large box.
 *
 * The canvas is now 260x48, so the drawing fills the width it is given. Nothing
 * grew: the frame keeps its modest fixed height, and the art spends the space
 * that was already there and going unused.
 */
function MiniPreview({ viewType }: { viewType: string }) {
  if (viewType === 'hierarchy') {
    return (
      <svg viewBox="0 0 260 56" className="w-full h-full text-violet-500/20" aria-hidden>
        <circle cx="130" cy="7" r="4.5" fill="currentColor" />
        <line x1="130" y1="11" x2="46" y2="25" stroke="currentColor" strokeWidth="1.5" />
        <line x1="130" y1="11" x2="130" y2="25" stroke="currentColor" strokeWidth="1.5" />
        <line x1="130" y1="11" x2="214" y2="25" stroke="currentColor" strokeWidth="1.5" />
        <circle cx="46" cy="28" r="4" fill="currentColor" />
        <circle cx="130" cy="28" r="4" fill="currentColor" />
        <circle cx="214" cy="28" r="4" fill="currentColor" />
        <line x1="46" y1="32" x2="20" y2="43" stroke="currentColor" strokeWidth="1" opacity="0.6" />
        <line x1="46" y1="32" x2="72" y2="43" stroke="currentColor" strokeWidth="1" opacity="0.6" />
        <line x1="214" y1="32" x2="188" y2="43" stroke="currentColor" strokeWidth="1" opacity="0.6" />
        <line x1="214" y1="32" x2="240" y2="43" stroke="currentColor" strokeWidth="1" opacity="0.6" />
        <circle cx="20" cy="44" r="3" fill="currentColor" opacity="0.6" />
        <circle cx="72" cy="44" r="3" fill="currentColor" opacity="0.6" />
        <circle cx="188" cy="44" r="3" fill="currentColor" opacity="0.6" />
        <circle cx="240" cy="44" r="3" fill="currentColor" opacity="0.6" />
      </svg>
    )
  }
  if (viewType === 'graph' || viewType === 'layered-lineage') {
    return (
      <svg viewBox="0 0 260 56" className="w-full h-full text-indigo-500/20" aria-hidden>
        {/* Four tiers, left to right — lineage reads as flow. */}
        <rect x="6" y="4" width="34" height="12" rx="2.5" fill="currentColor" />
        <rect x="6" y="20" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.8" />
        <rect x="6" y="36" width="34" height="10" rx="2.5" fill="currentColor" opacity="0.6" />
        <rect x="76" y="8" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.75" />
        <rect x="76" y="28" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.55" />
        <rect x="146" y="4" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.65" />
        <rect x="146" y="24" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.45" />
        <rect x="216" y="14" width="34" height="12" rx="2.5" fill="currentColor" opacity="0.55" />
        <rect x="216" y="32" width="34" height="10" rx="2.5" fill="currentColor" opacity="0.35" />
        <path d="M40 10 Q58 10 76 14" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.6" />
        <path d="M40 26 Q58 26 76 34" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.5" />
        <path d="M110 14 Q128 14 146 10" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.5" />
        <path d="M110 34 Q128 34 146 30" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.4" />
        <path d="M180 10 Q198 10 216 20" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.4" />
        <path d="M180 30 Q198 30 216 37" stroke="currentColor" strokeWidth="1.2" fill="none" opacity="0.35" />
        {/* Containment, dashed — the second kind of edge a lineage board draws. */}
        <path d="M23 16 L23 20" stroke="currentColor" strokeWidth="0.9" strokeDasharray="2,2" opacity="0.4" />
        <path d="M23 32 L23 36" stroke="currentColor" strokeWidth="0.9" strokeDasharray="2,2" opacity="0.3" />
      </svg>
    )
  }
  if (viewType === 'reference') {
    return (
      <svg viewBox="0 0 260 56" className="w-full h-full text-rose-500/20" aria-hidden>
        {/* Columns, because a Context View IS columns — one per layer, fading
            left to right the way the board's own depth does. Five of them, not
            six: at this size another column stops reading as a card and starts
            reading as texture. */}
        <rect x="4" y="4" width="46" height="22" rx="3" fill="currentColor" />
        <rect x="56" y="4" width="46" height="22" rx="3" fill="currentColor" opacity="0.78" />
        <rect x="108" y="4" width="46" height="22" rx="3" fill="currentColor" opacity="0.58" />
        <rect x="160" y="4" width="46" height="22" rx="3" fill="currentColor" opacity="0.4" />
        <rect x="212" y="4" width="44" height="22" rx="3" fill="currentColor" opacity="0.24" />
        <rect x="4" y="31" width="46" height="21" rx="3" fill="currentColor" opacity="0.72" />
        <rect x="56" y="31" width="46" height="21" rx="3" fill="currentColor" opacity="0.54" />
        <rect x="108" y="31" width="46" height="21" rx="3" fill="currentColor" opacity="0.38" />
        <rect x="160" y="31" width="46" height="21" rx="3" fill="currentColor" opacity="0.24" />
        {/* Ruled lines on the nearest cards — enough to read as content. */}
        <line x1="10" y1="11" x2="42" y2="11" stroke="white" strokeWidth="1.4" opacity="0.5" />
        <line x1="10" y1="18" x2="33" y2="18" stroke="white" strokeWidth="1.4" opacity="0.3" />
        <line x1="62" y1="11" x2="94" y2="11" stroke="white" strokeWidth="1.4" opacity="0.4" />
        <line x1="62" y1="18" x2="85" y2="18" stroke="white" strokeWidth="1.4" opacity="0.25" />
        <line x1="10" y1="38" x2="42" y2="38" stroke="white" strokeWidth="1.4" opacity="0.35" />
        <line x1="10" y1="45" x2="33" y2="45" stroke="white" strokeWidth="1.4" opacity="0.2" />
      </svg>
    )
  }
  return null
}

// ─── Props ───────────────────────────────────────────────────────
export interface ExplorerViewCardProps {
  view: View
  onToggleFavourite: () => void
  /** The hover button: copies the shareable link, no dialog. */
  onShare: () => void
  /** Opens the Share dialog, where the audience panel and the request
   *  flow live. The overflow menu routes here — a menu is the wrong
   *  place to publish something to everyone. */
  onManageSharing?: () => void
  /** The tier settled on the server. Without this the card keeps showing
   *  the old one until a full reload — the change appeared to do nothing. */
  onVisibilityChange?: (visibility: 'private' | 'workspace' | 'enterprise') => void
  onPreview?: () => void
  onEdit?: () => void
  /** Opens the full builder (ViewWizard) — entity scope, layers, layout. */
  onEditLayout?: () => void
  /** When true, the edit button renders disabled with a tooltip. */
  editDisabled?: boolean
  onDelete?: () => void
  onRestore?: () => void
  onPermanentDelete?: () => void
  /** When provided, tag chips become clickable → toggle the tag filter. */
  onTagClick?: (tag: string) => void
  healthStatus?: 'healthy' | 'warning' | 'broken' | 'stale'
  /** Opens, distinct people and the reader's own history. Undefined while it
   *  loads or when the call failed — decoration must never gate a catalogue. */
  usage?: ViewUsage
  isSelected?: boolean
  onToggleSelect?: () => void
  /** Visual density — collapses padding, preview, and ancillary sections. */
  density?: 'compact' | 'comfortable' | 'spacious'
  /** Provider the view's data source is built from (shown as a scope pill). */
  providerInfo?: DataSourceProviderInfo
  /** Hide the (redundant) workspace pill when the grid is one workspace. */
  hideWorkspaceInScope?: boolean
  /** A person in the contributor trail was clicked: filter to them. */
  onPickPerson?: (userId: string) => void
  /** New or changed since the reader's last visit (see SinceLastVisitBanner). */
  visitMark?: 'new' | 'updated' | null
  /** Its questions, counted by the list (`useSubjectCounts`); none while the switch is off. */
  questions?: SubjectCount
}

// ─── Component ───────────────────────────────────────────────────
export function ExplorerViewCard({
  view,
  onToggleFavourite,
  onShare,
  onManageSharing,
  onVisibilityChange,
  onPreview,
  onEdit,
  onEditLayout,
  editDisabled,
  onDelete,
  onRestore,
  onPermanentDelete,
  onTagClick,
  healthStatus,
  usage,
  isSelected,
  onToggleSelect,
  density = 'comfortable',
  providerInfo,
  hideWorkspaceInScope,
  onPickPerson,
  visitMark,
  questions,
}: ExplorerViewCardProps) {
  // Density-derived classes. Compact noticeably reduces vertical rhythm
  // (padding, section margins, suppressed mini preview) so a dense grid
  // actually looks dense. Spacious does the inverse.
  const compact = density === 'compact'
  const spacious = density === 'spacious'
  const cardPadding = compact ? 'p-3.5' : spacious ? 'p-6' : 'p-5'
  const sectionGap = compact ? 'mb-2' : spacious ? 'mb-4' : 'mb-3'
  const typeBadgeSize = compact ? 'w-8 h-8' : 'w-10 h-10'
  const typeBadgeRound = compact ? 'rounded-lg' : 'rounded-xl'
  // In compact mode, suppress the decorative mini preview and description
  // line so each card collapses to header + badges + footer.
  const showPreview = !compact
  const showDescription = !compact
  const showTags = !compact
  const isDeleted = !!view.deletedAt
  const meta = viewTypeMeta(view.viewType)
  // Glyph = the user's chosen icon (config.icon) when set; tile color stays
  // type identity so mixed grids remain colour-coded by view type.
  const iconName = resolveViewIcon({ icon: view.config?.icon, viewType: view.viewType })
  const vis = VISIBILITY_META[view.visibility] ?? VISIBILITY_META.private
  const VisIcon = vis.icon
  const tags = view.tags ?? []
  // One source for the sentence, so the tip and the screen-reader text cannot
  // drift into saying different things about the same number.
  const favouriteLabel = favouriteSentence(view.favouriteCount)
  const visibleTags = tags.slice(0, 3)
  const overflowCount = tags.length - visibleTags.length
  const healthInfo = healthStatus ? HEALTH_INDICATOR[healthStatus] : null
  const hasPreview = view.viewType === 'hierarchy' || view.viewType === 'reference' || view.viewType === 'graph' || view.viewType === 'layered-lineage'

  return (
    <div
      className="block group h-full cursor-pointer"
      onClick={() => onPreview?.()}
      role="button"
      tabIndex={0}
      onKeyDown={e => { if (e.key === 'Enter') onPreview?.() }}
    >
      <div
        className={cn(
          'relative flex flex-col h-full rounded-2xl border bg-canvas-elevated overflow-hidden',
          cardPadding,
          'will-change-transform',
          // Deeper lift + stronger, colored shadow for a more tactile hover.
          'hover:-translate-y-1.5 hover:shadow-xl hover:shadow-black/5 dark:hover:shadow-black/30',
          // Its "..." menu is portaled out of the card, so the pointer leaving for the
          // menu ends the hover: hold the lift, or the button would drop away from it.
          'has-[[aria-expanded=true]]:-translate-y-1.5',
          'hover:bg-black/[0.02] dark:hover:bg-white/[0.02]',
          'transition-[transform,box-shadow,border-color,background-color] duration-200 ease-out',
          isSelected
            ? 'border-accent-lineage shadow-[0_0_0_1px_rgba(var(--accent-lineage-rgb,99,102,241),0.3)]'
            : isDeleted
              ? 'border-red-500/20'
              : view.isPinned
                ? 'border-accent-lineage/40 shadow-md shadow-accent-lineage/5'
                : 'border-glass-border',
          !isDeleted && meta.hoverBorder,
          isDeleted && 'opacity-60',
        )}
      >
        {/* Subtle view-type gradient wash — sits behind content so it
            doesn't interfere with text contrast or interactive children. */}
        {!isDeleted && (
          <div
            aria-hidden
            className={cn(
              'pointer-events-none absolute inset-0 rounded-2xl',
              meta.gradient,
            )}
          />
        )}

        {/* Since your last visit — a coloured top edge and a tab naming it,
            centred so it clears the checkbox (left). Worded apart from "New to
            you", which is about opening it. */}
        {visitMark && !isDeleted && (
          <div
            aria-hidden
            className={cn(
              'pointer-events-none absolute inset-x-0 top-0 z-10 h-0.5',
              visitMark === 'new' ? 'bg-emerald-500' : 'bg-sky-500',
            )}
          />
        )}

        {/* The tabs hanging from the top edge: since your last visit, centred, and
            Pinned in the top-right corner — or beside it when both show, since the
            centred tab ran under Pinned on a narrow card. */}
        {!isDeleted && (visitMark || view.isPinned) && (
          <div
            className={cn(
              'pointer-events-none absolute top-0 z-10 flex gap-1 whitespace-nowrap',
              visitMark ? 'left-1/2 -translate-x-1/2' : 'right-5',
            )}
          >
            {visitMark && (
              <div
                className={cn(
                  'rounded-b-md px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider text-white shadow-sm',
                  visitMark === 'new' ? 'bg-emerald-600' : 'bg-sky-600',
                )}
              >
                {visitMark === 'new' ? 'New since your visit' : 'Updated since your visit'}
              </div>
            )}
            {/* Pinned ribbon — compact accent badge. */}
            {view.isPinned && (
              <div
                aria-hidden
                className={cn(
                  'inline-flex items-center gap-1 rounded-b-md px-1.5 py-0.5',
                  'bg-accent-lineage text-white text-[9px] font-semibold uppercase tracking-wider',
                  'shadow-sm',
                )}
              >
                Pinned
              </div>
            )}
          </div>
        )}
        {/* ── Top-left checkbox ── */}
        {onToggleSelect && (
          <div
            className={cn(
              'absolute top-3 left-3 z-10',
              !isSelected && 'opacity-0 group-hover:opacity-100',
            )}
          >
            <button
              type="button"
              aria-label={`${isSelected ? 'Deselect' : 'Select'} ${view.name}`}
              aria-pressed={!!isSelected}
              onClick={e => { e.stopPropagation(); onToggleSelect() }}
              className={cn(
                'w-5 h-5 rounded-md border-2 flex items-center justify-center',
                'transition-colors duration-150',
                isSelected
                  ? 'bg-accent-lineage border-accent-lineage text-white'
                  : 'border-ink-muted/40 bg-canvas-elevated hover:border-accent-lineage',
              )}
            >
              {isSelected && <Check className="h-3 w-3" strokeWidth={3} />}
            </button>
          </div>
        )}

        {/* ── Top-right actions (hover reveal) ── */}
        <div className="absolute top-3 right-3 flex items-center gap-0.5 rounded-lg bg-canvas-elevated/90 border border-glass-border/50 p-0.5 shadow-sm invisible group-hover:visible has-[[aria-expanded=true]]:visible z-10">
          {isDeleted ? (
            <>
              {onRestore && (
                <button
                  type="button"
                  onClick={e => { e.stopPropagation(); onRestore() }}
                  className="rounded-lg px-2.5 py-1.5 text-xs font-semibold text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/10 transition-colors duration-150 flex items-center gap-1.5"
                  title="Restore view"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Restore
                </button>
              )}
              {onPermanentDelete && (
                <button
                  type="button"
                  onClick={e => { e.stopPropagation(); onPermanentDelete() }}
                  className="rounded-lg px-2.5 py-1.5 text-xs font-semibold text-red-500 hover:bg-red-500/10 transition-colors duration-150 flex items-center gap-1.5"
                  title="Permanently delete"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Delete
                </button>
              )}
            </>
          ) : (
            <>
          <Link
            to={`/views/${view.id}`}
            onClick={e => e.stopPropagation()}
            className="rounded-lg p-1.5 text-ink-muted hover:text-accent-lineage hover:bg-black/[0.06] dark:hover:bg-white/[0.08] transition-colors duration-150"
            title="Open view"
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </Link>
          {onEdit && (
            editDisabled ? (
              <span
                className="relative rounded-lg p-1.5 text-ink-muted/40 cursor-not-allowed group/edit"
                title="Switch to this view's workspace to edit"
              >
                <Pencil className="h-3.5 w-3.5" />
                <span className="pointer-events-none absolute bottom-full left-1/2 -translate-x-1/2 mb-2 w-max max-w-[200px] rounded-lg bg-slate-900 dark:bg-slate-700 px-3 py-2 text-[11px] text-white leading-snug opacity-0 group-hover/edit:opacity-100 transition-opacity duration-150 z-50 shadow-lg">
                  Switch to this view's workspace to edit
                </span>
              </span>
            ) : (
              <button
                type="button"
                onClick={e => { e.stopPropagation(); onEdit() }}
                className="rounded-lg p-1.5 text-ink-muted hover:text-accent-lineage hover:bg-black/[0.06] dark:hover:bg-white/[0.08] transition-colors duration-150"
                title="Edit details (name, description, tags, visibility)"
              >
                <Pencil className="h-3.5 w-3.5" />
              </button>
            )
          )}
          <HeartBurstButton
            favourited={view.isFavourited}
            onToggle={onToggleFavourite}
            size="sm"
          />
          <ViewCardOverflowMenu
            viewId={view.id}
            viewName={view.name}
            visibility={view.visibility}
            workspaceId={view.workspaceId}
            dataSourceId={view.dataSourceId}
            onVisibilityChange={onVisibilityChange}
            onEdit={onEdit}
            onEditLayout={onEditLayout}
            editDisabled={editDisabled}
            onDelete={() => onDelete?.()}
            onShare={onManageSharing ?? onShare}
            templateLayers={view.viewType === 'reference' ? layersOfViewConfig(view.config) : undefined}
          />
            </>
          )}
        </div>

        {/* ── 1. Header: icon + type + name ── */}
        <div className={cn('flex items-center gap-3 pr-6', sectionGap)}>
          <div className={cn('border flex items-center justify-center shrink-0', typeBadgeSize, typeBadgeRound, meta.iconBg)}>
            <DynamicIcon name={iconName} className={cn(compact ? 'h-4 w-4' : 'h-[18px] w-[18px]')} />
          </div>
          <div className="min-w-0 flex-1">
            {!compact && (
              <span className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                {meta.label}
              </span>
            )}
            {/* TWO LINES ALWAYS, clamped and reserved. A name that wraps and
                one that does not otherwise start the whole card at different
                heights, and every block below inherits the offset — which is
                why the previews in a row did not line up even though the
                footers did. */}
            <h3 className={cn(
              'line-clamp-2 text-sm font-bold text-ink group-hover:text-accent-lineage transition-colors duration-150 leading-tight',
              !compact && 'min-h-[2.1875rem]',
            )}>
              {view.name}
            </h3>
          </div>
        </div>

        {/* ── 2. Badges, on TWO ROWS BY LENGTH, not by kind ──
            At 250px, a workspace pill and a data source pill side by side both
            truncate — "Perf-Load-Test-S…" beside "Synodic Default O…" tells a
            reader less than nothing, and a name cut at fourteen characters is
            not a name. So the SHORT facts share the first row (workspace, the
            semantic layer as a glyph, visibility) and the DATA SOURCE gets the
            second to itself, where its whole name fits. The semantic layer has
            the longest name of the four and the least claim on the space, so it
            holds an icon here and gives its name to the tip; it is a real
            button, and opens the preview where the chain spells all four out. */}
        <div className={cn('flex flex-col gap-1 min-h-[2.75rem]', sectionGap)}>
          <div className="flex flex-wrap items-center gap-1.5">
            <ViewScopeBadge
              workspaceId={view.workspaceId}
              workspaceName={view.workspaceName}
              ontologyName={providerInfo?.ontologyName}
              ontologyVersion={providerInfo?.ontologyVersion}
              hideWorkspace={hideWorkspaceInScope}
              parts={['workspace', 'ontology']}
              onOntologyClick={onPreview}
            />
            <span
              title={vis.hint}
              className="inline-flex items-center gap-1 text-[10px] text-ink-muted font-medium"
            >
              <VisIcon className="h-2.5 w-2.5" />
              {vis.label}
            </span>
            {/* Versioned or external — the fact the filter pills select on, so a
                filtered list explains itself. A short word, so it shares this
                row; the glyph alone in compact density. */}
            <SourceKindBadge kind={view.sourceKind} compact={compact} />
            {healthInfo && (
              <span
                className={cn(
                  'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold leading-none border',
                  healthStatus === 'broken'
                    ? 'border-red-500/20 bg-red-500/[0.08] text-red-500'
                    : 'border-amber-500/20 bg-amber-500/[0.08] text-amber-600 dark:text-amber-400',
                )}
                title={healthInfo.tooltip}
              >
                <AlertTriangle className="h-2.5 w-2.5 shrink-0" />
                {healthStatus === 'broken' ? 'Source deleted' : healthStatus === 'warning' ? 'Warning' : 'Stale'}
              </span>
            )}
            {isDeleted && (
              <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold leading-none border border-red-500/20 bg-red-500/[0.08] text-red-500">
                <Trash2 className="h-2.5 w-2.5 shrink-0" />
                Deleted
              </span>
            )}
          </div>
          {/* Its own row, and a generous cap: this is the fact a person scans
              for, and the one the old layout cut in half. */}
          {view.dataSourceId && (
            <div className="flex min-w-0">
              <ViewScopeBadge
                workspaceId={view.workspaceId}
                dataSourceId={view.dataSourceId}
                dataSourceName={view.dataSourceName}
                providerName={providerInfo?.providerName}
                providerType={providerInfo?.providerType}
                parts={['source']}
                foldProviderIntoSource
                wide
              />
            </div>
          )}
        </div>

        {/* ── 4. Description — ONE line, always reserved, above the preview.
            Every block above the illustration decides what height it starts
            at, so this has to hold its space whether or not it has content —
            below the preview instead, the row's card bottoms go ragged, which
            reads worse than the reserve. Two reserved lines was forty pixels of
            nothing on the large majority of views, which carry no description;
            one line halves that and still tells a browsing reader what the
            view is for. The full text is in the preview drawer. */}
        {showDescription && (
          <div className={cn('min-h-[1.125rem]', sectionGap)}>
            {view.description && (
              <p className="line-clamp-1 text-xs leading-relaxed text-ink-muted">
                {view.description}
              </p>
            )}
          </div>
        )}

        {/* ── 5. Preview area — hidden in compact density ──
            A CATALOGUE IS FOR SCANNING, so this stays small. Every MiniPreview
            is drawn on a 120x48 viewBox and `preserveAspectRatio` defaults to
            `meet`, which scales to the shorter side — in a wide, short box the
            art lands centred with dead space either side, and it read as tiny
            and narrow. Handing the frame the artwork's own 5:2 fixed that and
            made it far worse: at full card width that is ~112px of decoration,
            which turned a browsable grid into two and a half rows of cards.
            
            The picture is the same on every Context View — it says the type,
            which the label above it already said — so it does not get to be the
            biggest thing on the card. It keeps a modest fixed height and gives
            up the width instead: decoration should lose that argument. */}
        {showPreview && (
          <div className={cn('h-[4rem]', sectionGap)}>
            {hasPreview ? (
              <div className="h-full w-full rounded-lg border border-glass-border/50 bg-black/[0.015] dark:bg-white/[0.015] p-1 overflow-hidden">
                <MiniPreview viewType={view.viewType} />
              </div>
            ) : (
              <div className="h-full" />
            )}
          </div>
        )}

        {/* ── 6. Tags — hidden in compact density. Same reasoning as the
            description: no reserved height, because the spacer below does the
            aligning. The block still renders when there are no tags, because
            ViewUsageNote lives here and often has something to say. */}
        {showTags && (
        <div className={sectionGap}>
          {/* Only when there is something to say. The counters live in the
              footer; this is the one usage fact worth a line of its own. */}
          <ViewUsageNote usage={usage} />

          {tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {visibleTags.map(tag => {
                const tc = tagColor(tag)
                const commonClasses = cn(
                  'rounded-full border px-2 py-0.5 text-[10px] font-medium',
                  tc.bg, tc.text, tc.border,
                )
                if (onTagClick) {
                  return (
                    <button
                      key={tag}
                      type="button"
                      onClick={e => { e.stopPropagation(); onTagClick(tag) }}
                      className={cn(
                        commonClasses,
                        'cursor-pointer hover:brightness-110 hover:-translate-y-[1px] active:translate-y-0 transition-transform duration-75',
                      )}
                      title={`Filter by tag: ${tag}`}
                    >
                      {tag}
                    </button>
                  )
                }
                return (
                  <span key={tag} className={commonClasses}>
                    {tag}
                  </span>
                )
              })}
              {overflowCount > 0 && (
                <span className="rounded-full bg-black/[0.06] dark:bg-white/[0.08] px-2 py-0.5 text-[10px] font-medium text-ink-muted">
                  +{overflowCount}
                </span>
              )}
            </div>
          )}
        </div>
        )}

        {/* Spacer */}
        <div className="flex-1" />

        {/* ── 8. Footer ── */}
        <div className="flex items-center gap-2 border-t border-glass-border/50 pt-3 mt-1">
          {/* Favourite — left */}
          <HoverTip label={<FavouriteTip count={view.favouriteCount} />}>
            <span className={cn(
              'inline-flex items-center gap-1 text-[11px] font-medium',
              view.isFavourited ? 'text-red-500' : 'text-ink-muted',
            )}>
              <Heart className="h-3 w-3" fill={view.isFavourited ? 'currentColor' : 'none'} />
              {view.favouriteCount}
              <span className="sr-only">{favouriteLabel}</span>
            </span>
          </HoverTip>

          {/* Beside the favourite count, in the same register: how many people
              opened it, and how many times. As a sentence on its own line this
              was the loudest text on a shelf of quiet views. */}
          <ViewUsageCounters usage={usage} />

          <QuestionCountChip count={questions}
            onOpen={() => useDiscussionsDrawer.getState().open({ subject: { type: 'view', id: view.id, name: view.name } })} />

          {/* Who shaped it — creator, last editor, last data publisher, each
              once. Hover says what they did and when; a click filters to them. */}
          <ContributorTrail view={view} onPick={onPickPerson} />

          {/* Sync indicator — right. Freshest of settings-edit vs data-publish, with both
              stories in the tooltip ("Data updated … by X" / "Settings edited … by Y").
              The chip itself now lives in components/ui/TimeStamp — it was the only
              age-coloured timestamp in the app, and every other surface printed flat
              grey. Same output, one definition. */}
          {(() => {
            const dataAt = view.dataUpdatedAt ?? null
            const freshest = dataAt && dataAt > view.updatedAt ? dataAt : view.updatedAt
            return (
              <TimeStamp
                at={freshest}
                className="ml-auto text-[10px]"
                iconClassName="h-2.5 w-2.5"
                tooltipLines={[
                  dataAt && `Data updated ${timeAgo(dataAt)}${view.dataUpdatedByName ? ` by ${view.dataUpdatedByName}` : ''}`,
                  `Settings edited ${timeAgo(view.updatedAt)}${view.updatedByName ? ` by ${view.updatedByName}` : ''}`,
                ]}
              />
            )
          })()}
        </div>
      </div>
    </div>
  )
}
