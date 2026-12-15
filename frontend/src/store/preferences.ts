import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { LayerNodeSortAlgo } from '@/types/schema'
import { DEFAULT_LINEAGE_DIRECTION_COLORS, type LineageDirectionColors } from '@/lib/lineageDirectionColors'
import type { PersonaMode } from './persona'

export type ThemeMode = 'light' | 'dark' | 'system'

/** The entity drawer's sections, as its Customize panel names them. */
export type DrawerSectionId =
  | 'overview' | 'identifier' | 'details' | 'relationship' | 'properties' | 'classifications' | 'lineage' | 'history'

/** A view's own order and choice of the entity drawer's sections. */
export interface DrawerLayout {
  order: DrawerSectionId[]
  hidden: DrawerSectionId[]
}

/** A change list top-down under its containers (`tree`), or one list by kind and type. */
export type ChangeListLayout = 'tree' | 'list'

/** Visual density of list/grid items in the Explorer page. */
export type ExplorerDensity = 'compact' | 'comfortable' | 'spacious'

/** Visual density of layer column tree items in the Context View canvas.
 *  `minimal` is one line per entity. */
export type CanvasDensity = 'minimal' | 'compact' | 'comfortable' | 'spacious'

/** How large a Context View layer's header is drawn — its row, padding, icon
 *  and name (`layerHeaderTokens`). `comfortable` is the header as it was. */
export type CanvasHeaderSize = 'compact' | 'comfortable' | 'spacious'

/** When an empty layer column says it is empty: always, not while a trace is
 *  on (most layers hold nothing of its lineage then), or never. */
export type EmptyLayerMessage = 'always' | 'tracing-hidden' | 'never'

// Canvas zoom range — wide enough to support both tiny-overview ("zoom out
// to see the whole hierarchy") and large-text accessibility ("zoom in for
// readability") without forcing users into browser zoom (which scales the
// chrome too). Step is 0.05 (5%) so the slider feels precise without
// flooding the value space.
export const CANVAS_ZOOM_MIN = 0.5
export const CANVAS_ZOOM_MAX = 2.5
export const CANVAS_ZOOM_STEP = 0.05

/**
 * How lineage edges render on the canvas.
 *  - 'stubs'  : every node with lineage shows a small stub; real edges materialize on hover/click.
 *  - 'click'  : as 'stubs', but only a SELECTED entity's lines draw — a hover draws nothing and
 *               dims nothing, for a busy board read by pointing around it.
 *  - 'auto'   : all real edges below `autoStubThreshold`; above it the STRONGEST flows (by
 *               bundled edge count) render up to the threshold as a budget, per-node
 *               indicators summarize the rest, and hover/selection materializes a node's
 *               (also budget-capped) fan. A status chip reports shown/total with
 *               escalation to 'raw'.
 *  - 'raw'    : every fetched edge renders as a real edge (legacy behavior). Prompts at >5,000.
 */
export type LineageRenderMode = 'stubs' | 'click' | 'auto' | 'raw'

/** Every edge density this build draws — a stored one outside it is not trusted. */
const LINEAGE_RENDER_MODES: readonly LineageRenderMode[] = ['stubs', 'click', 'auto', 'raw']

/**
 * Which lineage lines move (the chevrons marching along a line) — see
 * `lineMotion.ts`. 'focus': the lines being looked at; 'calm': as focus, but a
 * crowd of them (a trace's big fan) is held still at full colour; 'all': every
 * line while the board is sparse; 'off': none.
 */
export type LineageMotion = 'focus' | 'calm' | 'all' | 'off'
/** How heavy lineage lines are drawn on the canvas, in a trace as elsewhere. */
export type LineWeight = 'thin' | 'regular' | 'thick'

/**
 * Which side of an entity card marks its lineage — see `lineagePorts.ts`.
 * 'direction': incoming on the left, outgoing on the right, wherever the
 * lines run; 'lines': where the lines plug in, so a line to the left or
 * within a column is marked on the left.
 */
export type LineagePortSides = 'direction' | 'lines'

export interface NodeStyleConfig {
  color: string
  icon?: string
  shape: 'rectangle' | 'rounded' | 'diamond' | 'hexagon'
  sizeMultiplier: number
}

export interface ShortcutConfig {
  id: string
  label: string
  keys: string
  action: string
}

interface PreferencesState {
  // Theme
  theme: ThemeMode
  accentColor: string
  setTheme: (theme: ThemeMode) => void
  setAccentColor: (color: string) => void

  // Accessibility — optional "calm mode". Default OFF; the default
  // experience keeps full premium motion. When on, framer honours it via
  // <MotionConfig reducedMotion="always"> and CSS via the .reduce-motion
  // class on <html>.
  reducedMotion: boolean
  setReducedMotion: (v: boolean) => void

  // Node Styling
  nodeStyles: Record<string, NodeStyleConfig>
  setNodeStyle: (nodeType: string, config: Partial<NodeStyleConfig>) => void

  // Keyboard Shortcuts
  shortcuts: ShortcutConfig[]
  updateShortcut: (id: string, keys: string) => void
  resetShortcuts: () => void

  // Sidebar
  sidebarCollapsed: boolean
  toggleSidebar: () => void

  // Canvas bottom-right dock (Data loads + Flows). Collapsed individually
  // each is still a header; minimizing folds the pair into one slim strip
  // so the columns get their width and height back. Null until the reader
  // chooses: then it follows the view — minimized in the Business view,
  // open in the Technical one.
  canvasDockMinimized: boolean | null
  setCanvasDockMinimized: (minimized: boolean) => void

  // Context View: when the layers do not all fit, the ones outside the open
  // window fold into spines, so every layer — and every flow into it — stays
  // on screen. Opt-in (and only offered while `canvasLayerFoldEnabled` is on):
  // off, every layer keeps its full width and the canvas scrolls sideways.
  canvasFoldLayers: boolean
  setCanvasFoldLayers: (fold: boolean) => void

  // Entity drawer — which sections the user has folded away, by section
  // key. A key absent from the map is OPEN: the default is open, so a new
  // section never arrives hidden and an older stored map never hides one.
  drawerSectionsCollapsed: Record<string, boolean>
  toggleDrawerSection: (key: string) => void
  /** Set one, when what it starts as is not simply open (a property list's later sections). */
  setDrawerSectionCollapsed: (key: string, collapsed: boolean) => void
  // Entity drawer — whether the identifier and name properties are shown in
  // full under the URN. Unlike a section, CLOSED by default: the URN alone is
  // the identifier most readers need, and one line says the rest.
  drawerIdentityDetailsOpen: boolean
  toggleDrawerIdentityDetails: () => void
  // Whether selecting an entity opens its details, per view
  // (store/detailsOnSelect.ts): the Technical view's follow every click, the
  // Business view's open when asked for. Either can be changed.
  openDetailsOnSelect: Record<PersonaMode, boolean>
  setOpenDetailsOnSelect: (mode: PersonaMode, open: boolean) => void
  // The right-hand details panel's width in px, shared by every drawer that
  // sits there. Null until the reader drags it: the panel's own default.
  drawerWidth: number | null
  setDrawerWidth: (width: number | null) => void
  // The Property Manager's width in px, kept apart from the details panel's:
  // the two can be open side by side. Null until the reader drags it.
  propertyManagerWidth: number | null
  setPropertyManagerWidth: (width: number | null) => void
  // The entity drawer's sections — which show, in what order — per view.
  // Null is that view's default (panels/entity/drawerLayout.ts).
  drawerLayout: Record<PersonaMode, DrawerLayout | null>
  setDrawerLayout: (mode: PersonaMode, layout: DrawerLayout | null) => void
  // The properties featured at the top of an entity's details, per entity
  // type, in order. A type absent from the map features its defaults.
  drawerPinnedProperties: Record<string, string[]>
  setDrawerPinnedProperties: (typeId: string, keys: string[] | null) => void
  // Context View: a line that points back — its source in a layer to the
  // right of its target — drawn in an alert colour. Off until turned on.
  highlightBackPointers: boolean
  setHighlightBackPointers: (on: boolean) => void
  backPointerColor: string
  setBackPointerColor: (color: string) => void

  // Canvas preferences
  showMinimap: boolean
  showGrid: boolean
  snapToGrid: boolean
  toggleMinimap: () => void
  toggleGrid: () => void
  toggleSnapToGrid: () => void

  // LOD preferences
  autoLOD: boolean
  setAutoLOD: (enabled: boolean) => void
  toggleAutoLOD: () => void

  // Lineage rendering — controls stub vs raw edge rendering on the canvas.
  // Default 'stubs' so the canvas stays GPU-stable regardless of fetched volume.
  // Switching to 'raw' is the user's explicit opt-in to render everything.
  lineageRenderMode: LineageRenderMode
  setLineageRenderMode: (mode: LineageRenderMode) => void
  /** The new Graph board's own edge density (Display › Lines): the same choices, kept apart from
   *  the Context View's. Default Adaptive — its lines show at rest. */
  boardLineMode: LineageRenderMode
  setBoardLineMode: (mode: LineageRenderMode) => void
  /** The Graph board's structure navigator (everything loaded, as a tree at its left): shown, and
   *  how wide. */
  showGraphNavigator: boolean
  setShowGraphNavigator: (show: boolean) => void
  graphNavigatorWidth: number
  setGraphNavigatorWidth: (width: number) => void
  /** "Expand" on a container (its menu, the selection bar, ⇧→): the next level
   *  inside at a time, or every level (with checkpoints) — see useExpandBelow. */
  expandDepthMode: 'level' | 'all'
  setExpandDepthMode: (mode: 'level' | 'all') => void
  /** Threshold for 'auto' mode — a node with edgeCount ≤ this in a direction renders real edges instead of a stub. */
  lineageAutoThreshold: number
  setLineageAutoThreshold: (n: number) => void
  /**
   * Global edge-count threshold for `auto` mode. When the projected edge
   * count exceeds this, the canvas falls back to stub rendering even if
   * per-node fan-in is low. Distinct from `lineageAutoThreshold` (per-node).
   * In On Hover and Adaptive it is also the most lines a hovered or selected
   * entity draws at once, strongest first ("Lines per entity" in On Hover).
   */
  autoStubThreshold: number
  setAutoStubThreshold: (n: number) => void
  /**
   * Show the "N connections not on canvas" indicators. Views are subsets
   * of a Data Source — a curated view legitimately excludes upstream /
   * downstream partners, so the missing-link alerts are informative for
   * some users and noise for others. Toggleable from Display → Lineage.
   */
  showMissingConnectionIndicators: boolean
  toggleMissingConnectionIndicators: () => void
  /** Feature flag: clicking the "outside this view" chip fetches a
   *  bounded on-demand preview of the selected node's out-of-scope
   *  partners into the Lineage Lens. Off by default. */
  externalLineagePreview: boolean
  toggleExternalLineagePreview: () => void
  /**
   * Flow ribbons: in Adaptive mode above the edge budget, draw one
   * Sankey-style band per (source layer → target layer) pair whose
   * thickness encodes TOTAL edge volume — the macro flow stays legible
   * while individual curves are budgeted. Opt-in (off by default).
   */
  showFlowRibbons: boolean
  toggleFlowRibbons: () => void
  /** Which lineage lines move. Calm mode and the system's reduce-motion
   *  setting override it to 'off'. */
  lineageMotion: LineageMotion
  setLineageMotion: (motion: LineageMotion) => void
  /** How heavy lineage lines are drawn — the same in a trace as elsewhere. Regular by default. */
  lineWeight: LineWeight
  setLineWeight: (weight: LineWeight) => void
  /** The hops a new trace opens on, upstream and downstream (0 hides a side; the walk's ceiling,
   *  25, is every hop). One each by default: what an entity feeds and what feeds it. A shared
   *  link, a saved trace or the trace history opens on its own. */
  defaultTraceDepth: { up: number; down: number }
  setDefaultTraceDepth: (depth: { up: number; down: number }) => void
  /**
   * Entity cards on the canvas: solid by default, so a line passes cleanly
   * under a card — or frosted glass, where lines show softly through. Frosted
   * re-samples what lies under every card on each scroll frame, which is why
   * it is the choice rather than the default.
   */
  frostedCards: boolean
  toggleFrostedCards: () => void
  /** The Anchor Rail's "Off-screen above / below" trays — the focused
   *  entity's partners scrolled out of each column, listed at its edge. Off:
   *  a small hint in their place, which opens the tray on a click. */
  showConnectedTrays: boolean
  toggleConnectedTrays: () => void
  /** Arrowheads on lineage lines (Display › Direction). */
  showEdgeDirection: boolean
  toggleEdgeDirection: () => void
  /** Where each end of a relationship sits — its containers, top first — wherever relationships
   *  are listed or opened: drawers, the Edge Explorer, linking, Review & Save, change lists
   *  (Display › Relationships). A person's own, like every reading aid. */
  showEndPaths: boolean
  toggleEndPaths: () => void
  /** …and in the tip on a hovered line, too (only while `showEndPaths` is on). */
  showEndPathsOnHover: boolean
  toggleEndPathsOnHover: () => void
  /** On a draft, how many of its saved changes a row the reader has not opened holds — a badge on
   *  the Context View's collapsed rows (Display › Canvas). A person's own, like every reading aid. */
  showChangesInside: boolean
  toggleChangesInside: () => void
  /** Incoming (upstream) and outgoing (downstream) lineage colours — one pair
   *  for every surface (lib/lineageDirectionColors.ts). */
  lineageDirectionColors: LineageDirectionColors
  setLineageDirectionColors: (colors: LineageDirectionColors) => void
  /** Which side of a card marks its incoming and outgoing lineage (Display ›
   *  Marker sides). Incoming left, outgoing right by default — the user's
   *  choice (2026-09-28); where the lines attach stays one click away. */
  lineagePortSides: LineagePortSides
  setLineagePortSides: (sides: LineagePortSides) => void
  /**
   * "N on this lineage" pills on the cards of a trace — how much of what is
   * inside a closed card the lineage runs through. On by default; lives
   * under the trace dock's Settings for readers who want a quieter board.
   */
  showLineageCounts: boolean
  toggleLineageCounts: () => void
  /**
   * A subset view draws each match inside the containers its base draws it in.
   * Off, each match is a row of its own, naming where it sits. On by default;
   * a reader's own choice, never part of the view.
   */
  showWhereTheySit: boolean
  toggleWhereTheySit: () => void


  // User avatar
  avatarId: string | null
  setAvatarId: (id: string | null) => void

  // Onboarding
  onboardingCompletedSteps: string[]
  onboardingDismissedAt: string | null
  completeOnboardingStep: (step: string) => void
  dismissOnboarding: () => void
  resetOnboarding: () => void
  /** Whether the user has hidden the Getting Started launcher from the sidebar. */
  gettingStartedHidden: boolean
  setGettingStartedHidden: (hidden: boolean) => void

  /** The Dashboard's "Needs attention" strip — open profiling findings. Off
   *  by default, the user's ruling (2026-10-18): the Dashboard is where
   *  business users land, and findings are for the people who look after data
   *  sources, who turn it on under Preferences. */
  showNeedsAttention: boolean
  setShowNeedsAttention: (show: boolean) => void

  /**
   * Per-VIEW, per-layer node-sort overrides for read-only viewers, keyed
   * `viewId -> layerId -> mode`. Device-local by design: a viewer's Z→A must
   * not write to the shared view, but it also shouldn't vanish on reload.
   * Algorithmic modes only ('custom' needs persisted orderKeys). Pruned to
   * the most recent ~20 views so the record can't grow unbounded.
   */
  viewSortOverrides: Record<string, Record<string, LayerNodeSortAlgo>>
  setViewSortOverride: (viewId: string, layerId: string, mode: LayerNodeSortAlgo | null) => void
  clearViewSortOverrides: (viewId: string) => void

  /**
   * Per VIEW, how many top-level entities it didn't place when the reader said
   * "Not now" to them: the canvas says nothing more until that number changes.
   * Device-local, and pruned to the most recent ~50 views.
   */
  unplacedRootsDismissed: Record<string, number>
  dismissUnplacedRoots: (viewId: string, count: number) => void

  /**
   * The VIEWS whose editor this browser has asked whether to keep the view complete (a view
   * that never said, holding every top-level entity of its types): marked when the question is
   * shown, so it is asked once — answered or not — and never again here. The answer itself is
   * the view's (`config.coverage`). Device-local, and pruned to the most recent ~200 views.
   */
  viewCoverageAsked: Record<string, true>
  markViewCoverageAsked: (viewId: string) => void

  // Explorer density (affects grid gaps + list row padding)
  explorerDensity: ExplorerDensity
  setExplorerDensity: (density: ExplorerDensity) => void

  /** How change lists lay out: top-down under their containers, or one list. Null until the
   *  reader chooses: the persona's default (Business top-down, Technical the list). */
  changeListLayout: ChangeListLayout | null
  setChangeListLayout: (layout: ChangeListLayout) => void


  /** Whether a data, search or view export says where each entity sits: its parent and path, the
   *  five informational columns (`lib/ancestryColumns`). Off, so a file reads as it always has to
   *  whatever consumes it, until the person turns it on; then remembered for their next export.
   *  One choice for every export of data and of views. */
  exportWithPath: boolean
  setExportWithPath: (on: boolean) => void
  /** The same for a lineage download ("Everything it reaches"), whose file has always said where
   *  each entity sits: on until the person turns it off, then remembered. */
  traceExportWithPath: boolean
  setTraceExportWithPath: (on: boolean) => void

  // Context View display settings — control canvas-side rendering density,
  // zoom, and visual chrome from the header's Display Settings popover.
  canvasZoom: number
  setCanvasZoom: (n: number) => void
  canvasDensity: CanvasDensity
  setCanvasDensity: (density: CanvasDensity) => void
  /** How large each layer's header is. Comfortable by default. */
  canvasHeaderSize: CanvasHeaderSize
  setCanvasHeaderSize: (size: CanvasHeaderSize) => void
  /** The "↑ N more · M lines" markers at a column's top and bottom: what is
   *  scrolled past its ends, and the lines that lead there. On by default. */
  showOffscreenLineMarkers: boolean
  toggleOffscreenLineMarkers: () => void
  /** The versioning bar's note of what was published since the reader last looked ("3 new
   *  versions since your last visit"). On by default; off hides it on every graph. A review
   *  waiting on the reader still shows. */
  showGraphDigest: boolean
  toggleGraphDigest: () => void
  /** When an empty layer says so. Always by default. A column whose anchor
   *  entity is gone, or held by another column, says why whatever this is. */
  emptyLayerMessage: EmptyLayerMessage
  setEmptyLayerMessage: (mode: EmptyLayerMessage) => void
  showCanvasTypeBadge: boolean
  toggleCanvasTypeBadge: () => void
  /** Each row's entity-type icon, from the ontology. Off, a row is its
   *  name alone — the reader's choice for a quieter, text-first canvas. */
  showCanvasEntityIcons: boolean
  toggleCanvasEntityIcons: () => void
  /** The Technical view's ID line under each entity's name (on Context View
   *  rows, Graph cards and Hierarchy rows). On by default; off, a row is its
   *  name alone, as in the Business view. */
  showCanvasEntityIds: boolean
  toggleCanvasEntityIds: () => void
  /** Keep the memory gauge on screen. It shows itself anyway once the tab's
   *  script heap passes 1 GB. */
  showMemoryUsage: boolean
  toggleMemoryUsage: () => void
  subtleCanvasTreeLines: boolean
  toggleSubtleCanvasTreeLines: () => void
  resetCanvasDisplaySettings: () => void
  /** Puts back what the new Graph board's Display menu offers: density, icons, IDs, type badges,
   *  how many lines it draws, their weight, motion, direction colours and arrows, frosted cards,
   *  the minimap, the dot grid and memory usage. Like each switch there, they are shared with the other
   *  canvases, as the Context View's Reset's are. */
  resetBoardDisplaySettings: () => void


  /** What a newly opened container frame shows: only the entities inside
   *  it that carry lineage to the focused entity (default — that is the
   *  question the lens exists to answer), or everything inside it with
   *  the connected ones marked. Each frame can still be flipped on its
   *  own; this is only the starting point. */
  lensFrameChildren: 'connected' | 'all'
  setLensFrameChildren: (mode: 'connected' | 'all') => void

  /** Whether long runs of single pass-through steps fold into one
   *  "— via N steps —▶" connector.
   *
   *  OFF by default, and the user's own ruling: "show full, end-to-end
   *  flow rather than saying skipping 2 steps and not showing it
   *  individually". A folded run also has no card to click, so the
   *  connector chip was the only way onward — and it lands mid-wire,
   *  which is how it ended up drawn over a frame and unclickable. The
   *  folding is kept for readers who want the long view of a very long
   *  chain, but nothing folds unless they ask for it. */
  lensCondenseSteps: boolean
  setLensCondenseSteps: (on: boolean) => void

  /** How much of the Lens picture is FOLDED (Part H, 2026-08-21) — the
   *  reader's own starting grain, so it follows them from lens to lens:
   *  'overview' lands a band's bundle hosts (the databases a wall of
   *  tables sits in) as closed cards with counts; 'grouped' — the
   *  default, the user's ruling — as frames showing their strongest
   *  rows; 'all' draws every card and folds nothing. "Some users might
   *  wanna see it all but some might just wanna start at the high
   *  level." Separate from `lensCondenseSteps` on purpose: chain folding
   *  is off by default under an earlier ruling, grouping is on. */
  lensDensity: 'overview' | 'grouped' | 'all'
  setLensDensity: (density: 'overview' | 'grouped' | 'all') => void
  /** How the Lens draws the wires between two containers (2026-08-22):
   *  one bundle when there are many ('auto', the default), always
   *  ('bundled'), or every wire ('all'). The wires a bundle hides come
   *  back for a card the reader hovers or selects. A preference, like
   *  density: it follows the reader from lens to lens. */
  lensWires: 'auto' | 'bundled' | 'all'
  setLensWires: (wires: 'auto' | 'bundled' | 'all') => void

  /** How many hops each direction the Lens fetches when it opens on a
   *  NEW entity. One is the answer to "what feeds this", which is what
   *  people open the lens for — the only value a fresh focal is ever
   *  fetched at now (T28 R1 removed the header's 1/2/3 control, the
   *  only thing that ever set this to anything else). Fixed rather than
   *  deleted outright: an OLD share link can still carry a deeper
   *  `depth` for the one focal it names (see shareCodec.ts), and
   *  `useLensWalk`'s own depth parameter stays wired to read from here
   *  either way. */
  lensInitialDepth: number

  // Icon picker — recently used Lucide icon names (most recent first).
  recentIcons: string[]
  addRecentIcon: (name: string) => void

  // Ontology Schema page sidebar — survives refresh (search stays ephemeral).
  ontologySidebar: {
    collapsed: boolean
    width: number | null
    groupBy: string
    statusFilter: string
    usageFilter: string
  }
  setOntologySidebarPrefs: (prefs: Partial<PreferencesState['ontologySidebar']>) => void
}

const DEFAULT_SHORTCUTS: ShortcutConfig[] = [
  { id: 'command-palette', label: 'Command Palette', keys: 'mod+k', action: 'openCommandPalette' },
  { id: 'toggle-persona', label: 'Toggle Persona', keys: 'mod+/', action: 'togglePersona' },
  { id: 'save-view', label: 'Save Current View', keys: 'mod+s', action: 'saveView' },
  { id: 'focus-search', label: 'Focus Search', keys: 'mod+f', action: 'focusSearch' },
  { id: 'deselect', label: 'Deselect All', keys: 'escape', action: 'deselectAll' },
  { id: 'zoom-domains', label: 'Zoom to Domains', keys: 'mod+1', action: 'zoomToDomains' },
  { id: 'zoom-apps', label: 'Zoom to Apps', keys: 'mod+2', action: 'zoomToApps' },
  { id: 'zoom-assets', label: 'Zoom to Assets', keys: 'mod+3', action: 'zoomToAssets' },
  { id: 'fit-view', label: 'Fit to View', keys: 'mod+0', action: 'fitView' },
  { id: 'toggle-sidebar', label: 'Toggle Sidebar', keys: 'mod+b', action: 'toggleSidebar' },
]

export const usePreferencesStore = create<PreferencesState>()(
  persist(
    (set) => ({
      // Theme
      theme: 'system',
      accentColor: '#6366f1',
      setTheme: (theme) => set({ theme }),
      setAccentColor: (accentColor) => set({ accentColor }),

      // Accessibility — off by default (full premium motion for everyone).
      reducedMotion: false,
      setReducedMotion: (reducedMotion) => set({ reducedMotion }),

      // Node Styling — now driven by ontology definitions; empty defaults here.
      nodeStyles: {},
      setNodeStyle: (nodeType, config) => set((state) => ({
        nodeStyles: {
          ...state.nodeStyles,
          [nodeType]: { ...state.nodeStyles[nodeType], ...config },
        },
      })),

      // Shortcuts
      shortcuts: DEFAULT_SHORTCUTS,
      updateShortcut: (id, keys) => set((state) => ({
        shortcuts: state.shortcuts.map((s) =>
          s.id === id ? { ...s, keys } : s
        ),
      })),
      resetShortcuts: () => set({ shortcuts: DEFAULT_SHORTCUTS }),

      // Sidebar
      sidebarCollapsed: false,
      toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),

      canvasDockMinimized: null,
      setCanvasDockMinimized: (canvasDockMinimized) => set({ canvasDockMinimized }),

      canvasFoldLayers: false,
      setCanvasFoldLayers: (canvasFoldLayers) => set({ canvasFoldLayers }),

      // Entity drawer sections
      drawerSectionsCollapsed: {},
      toggleDrawerSection: (key) => set((state) => ({
        drawerSectionsCollapsed: {
          ...state.drawerSectionsCollapsed,
          [key]: !state.drawerSectionsCollapsed[key],
        },
      })),
      setDrawerSectionCollapsed: (key, collapsed) => set((state) => ({
        drawerSectionsCollapsed: { ...state.drawerSectionsCollapsed, [key]: collapsed },
      })),
      drawerIdentityDetailsOpen: false,
      toggleDrawerIdentityDetails: () => set((state) => ({ drawerIdentityDetailsOpen: !state.drawerIdentityDetailsOpen })),
      openDetailsOnSelect: { business: false, technical: true },
      setOpenDetailsOnSelect: (mode, open) => set((state) => ({
        openDetailsOnSelect: { ...state.openDetailsOnSelect, [mode]: open },
      })),
      drawerWidth: null,
      setDrawerWidth: (drawerWidth) => set({ drawerWidth }),
      propertyManagerWidth: null,
      setPropertyManagerWidth: (propertyManagerWidth) => set({ propertyManagerWidth }),
      drawerLayout: { business: null, technical: null },
      setDrawerLayout: (mode, layout) => set((state) => ({
        drawerLayout: { ...state.drawerLayout, [mode]: layout },
      })),
      highlightBackPointers: false,
      setHighlightBackPointers: (highlightBackPointers) => set({ highlightBackPointers }),
      backPointerColor: '#ef4444',
      setBackPointerColor: (backPointerColor) => set({ backPointerColor }),
      drawerPinnedProperties: {},
      setDrawerPinnedProperties: (typeId, keys) => set((state) => {
        const next = { ...state.drawerPinnedProperties }
        if (keys === null) delete next[typeId]
        else next[typeId] = keys
        return { drawerPinnedProperties: next }
      }),

      // Canvas
      showMinimap: true,
      showGrid: true,
      snapToGrid: false,
      toggleMinimap: () => set((state) => ({ showMinimap: !state.showMinimap })),
      toggleGrid: () => set((state) => ({ showGrid: !state.showGrid })),
      toggleSnapToGrid: () => set((state) => ({ snapToGrid: !state.snapToGrid })),

      // LOD
      autoLOD: false, // Off by default - user can enable
      setAutoLOD: (autoLOD) => set({ autoLOD }),
      toggleAutoLOD: () => set((state) => ({ autoLOD: !state.autoLOD })),

      // Lineage rendering
      lineageRenderMode: 'stubs',
      setLineageRenderMode: (lineageRenderMode) => set({ lineageRenderMode }),
      boardLineMode: 'auto',
      setBoardLineMode: (boardLineMode) => set({ boardLineMode }),
      showGraphNavigator: true,
      setShowGraphNavigator: (showGraphNavigator) => set({ showGraphNavigator }),
      graphNavigatorWidth: 288,
      setGraphNavigatorWidth: (graphNavigatorWidth) => set({ graphNavigatorWidth }),
      expandDepthMode: 'level',
      setExpandDepthMode: (expandDepthMode) => set({ expandDepthMode }),
      lineageAutoThreshold: 5,
      setLineageAutoThreshold: (lineageAutoThreshold) => set({ lineageAutoThreshold }),
      autoStubThreshold: 500,
      setAutoStubThreshold: (autoStubThreshold) => set({ autoStubThreshold }),
      showMissingConnectionIndicators: true,
      toggleMissingConnectionIndicators: () =>
        set((state) => ({ showMissingConnectionIndicators: !state.showMissingConnectionIndicators })),
      externalLineagePreview: false,
      toggleExternalLineagePreview: () =>
        set((state) => ({ externalLineagePreview: !state.externalLineagePreview })),
      showFlowRibbons: false,
      toggleFlowRibbons: () =>
        set((state) => ({ showFlowRibbons: !state.showFlowRibbons })),
      lineageMotion: 'focus',
      setLineageMotion: (lineageMotion) => set({ lineageMotion }),
      lineWeight: 'regular',
      setLineWeight: (lineWeight) => set({ lineWeight }),
      defaultTraceDepth: { up: 1, down: 1 },
      setDefaultTraceDepth: (defaultTraceDepth) => set({ defaultTraceDepth }),
      frostedCards: false,
      toggleFrostedCards: () => set((state) => ({ frostedCards: !state.frostedCards })),
      showConnectedTrays: true,
      toggleConnectedTrays: () => set((state) => ({ showConnectedTrays: !state.showConnectedTrays })),
      showEdgeDirection: true,
      toggleEdgeDirection: () => set((state) => ({ showEdgeDirection: !(state.showEdgeDirection ?? true) })),
      showEndPaths: true,
      toggleEndPaths: () => set((state) => ({ showEndPaths: !(state.showEndPaths ?? true) })),
      showEndPathsOnHover: true,
      toggleEndPathsOnHover: () => set((state) => ({ showEndPathsOnHover: !(state.showEndPathsOnHover ?? true) })),
      showChangesInside: true,
      toggleChangesInside: () => set((state) => ({ showChangesInside: !(state.showChangesInside ?? true) })),
      lineageDirectionColors: DEFAULT_LINEAGE_DIRECTION_COLORS,
      setLineageDirectionColors: (lineageDirectionColors) => set({ lineageDirectionColors }),
      lineagePortSides: 'direction',
      setLineagePortSides: (lineagePortSides) => set({ lineagePortSides }),
      showLineageCounts: true,
      toggleLineageCounts: () =>
        set((state) => ({ showLineageCounts: !state.showLineageCounts })),
      showWhereTheySit: true,
      toggleWhereTheySit: () =>
        set((state) => ({ showWhereTheySit: !(state.showWhereTheySit ?? true) })),

      // User avatar
      avatarId: null,
      setAvatarId: (avatarId) => set({ avatarId }),

      // Per-view viewer sort overrides (device-local)
      viewSortOverrides: {},
      setViewSortOverride: (viewId, layerId, mode) => set((state) => {
        const current = state.viewSortOverrides[viewId] ?? {}
        let nextForView: Record<string, LayerNodeSortAlgo>
        if (mode === null) {
          if (!(layerId in current)) return state
          const { [layerId]: _drop, ...rest } = current
          nextForView = rest
        } else {
          if (current[layerId] === mode) return state
          nextForView = { ...current, [layerId]: mode }
        }
        // Re-insert last so object insertion order doubles as recency; prune
        // the oldest views beyond 20.
        const { [viewId]: _self, ...others } = state.viewSortOverrides
        const next: Record<string, Record<string, LayerNodeSortAlgo>> =
          Object.keys(nextForView).length > 0 ? { ...others, [viewId]: nextForView } : others
        const keys = Object.keys(next)
        for (const stale of keys.slice(0, Math.max(0, keys.length - 20))) {
          delete next[stale]
        }
        return { viewSortOverrides: next }
      }),
      clearViewSortOverrides: (viewId) => set((state) => {
        if (!(viewId in state.viewSortOverrides)) return state
        const { [viewId]: _drop, ...rest } = state.viewSortOverrides
        return { viewSortOverrides: rest }
      }),

      unplacedRootsDismissed: {},
      dismissUnplacedRoots: (viewId, count) => set((state) => {
        // Re-inserted last, so insertion order is recency; the oldest views beyond 50 go.
        const others = { ...state.unplacedRootsDismissed }
        delete others[viewId]
        const keys = Object.keys(others)
        for (const stale of keys.slice(0, Math.max(0, keys.length - 49))) delete others[stale]
        return { unplacedRootsDismissed: { ...others, [viewId]: count } }
      }),

      viewCoverageAsked: {},
      markViewCoverageAsked: (viewId) => set((state) => {
        // As above: insertion order is recency, and the oldest views beyond 200 go.
        const others = { ...state.viewCoverageAsked }
        delete others[viewId]
        const keys = Object.keys(others)
        for (const stale of keys.slice(0, Math.max(0, keys.length - 199))) delete others[stale]
        return { viewCoverageAsked: { ...others, [viewId]: true } }
      }),

      // Onboarding
      onboardingCompletedSteps: [],
      onboardingDismissedAt: null,
      completeOnboardingStep: (step) => set((state) => {
        if (state.onboardingCompletedSteps.includes(step)) return state
        return { onboardingCompletedSteps: [...state.onboardingCompletedSteps, step] }
      }),
      gettingStartedHidden: false,
      setGettingStartedHidden: (gettingStartedHidden) => set({ gettingStartedHidden }),
      showNeedsAttention: false,
      setShowNeedsAttention: (showNeedsAttention) => set({ showNeedsAttention }),
      dismissOnboarding: () => set({ onboardingDismissedAt: new Date().toISOString() }),
      resetOnboarding: () => set({ onboardingCompletedSteps: [], onboardingDismissedAt: null }),

      // Explorer density
      explorerDensity: 'comfortable',
      setExplorerDensity: (explorerDensity) => set({ explorerDensity }),

      changeListLayout: null,
      setChangeListLayout: (changeListLayout) => set({ changeListLayout }),


      exportWithPath: false,
      setExportWithPath: (exportWithPath) => set({ exportWithPath }),
      traceExportWithPath: true,
      setTraceExportWithPath: (traceExportWithPath) => set({ traceExportWithPath }),

      // Context View display settings
      canvasZoom: 1,
      setCanvasZoom: (n) => set({
        canvasZoom: Math.min(CANVAS_ZOOM_MAX, Math.max(CANVAS_ZOOM_MIN, Math.round(n / CANVAS_ZOOM_STEP) * CANVAS_ZOOM_STEP)),
      }),
      // Default to 'spacious' so the canvas presents at maximum readability
      // out of the box (larger rows + icons + text). Existing users keep
      // whatever density they've persisted; this default only applies to
      // first-load state or after Reset.
      canvasDensity: 'spacious',
      setCanvasDensity: (canvasDensity) => set({ canvasDensity }),
      canvasHeaderSize: 'comfortable',
      setCanvasHeaderSize: (canvasHeaderSize) => set({ canvasHeaderSize }),
      showOffscreenLineMarkers: true,
      toggleOffscreenLineMarkers: () => set((s) => ({ showOffscreenLineMarkers: !(s.showOffscreenLineMarkers ?? true) })),
      showGraphDigest: true,
      toggleGraphDigest: () => set((s) => ({ showGraphDigest: !(s.showGraphDigest ?? true) })),
      emptyLayerMessage: 'always',
      setEmptyLayerMessage: (emptyLayerMessage) => set({ emptyLayerMessage }),
      showCanvasTypeBadge: true,
      toggleCanvasTypeBadge: () => set((s) => ({ showCanvasTypeBadge: !s.showCanvasTypeBadge })),
      showCanvasEntityIcons: true,
      toggleCanvasEntityIcons: () => set((s) => ({ showCanvasEntityIcons: !(s.showCanvasEntityIcons ?? true) })),
      showCanvasEntityIds: true,
      toggleCanvasEntityIds: () => set((s) => ({ showCanvasEntityIds: !(s.showCanvasEntityIds ?? true) })),
      showMemoryUsage: false,
      toggleMemoryUsage: () => set((s) => ({ showMemoryUsage: !s.showMemoryUsage })),
      subtleCanvasTreeLines: false,
      toggleSubtleCanvasTreeLines: () => set((s) => ({ subtleCanvasTreeLines: !s.subtleCanvasTreeLines })),
      resetCanvasDisplaySettings: () => set({
        canvasZoom: 1,
        canvasDensity: 'spacious',
        canvasHeaderSize: 'comfortable',
        showOffscreenLineMarkers: true,
        showGraphDigest: true,
        emptyLayerMessage: 'always',
        showCanvasTypeBadge: true,
        showCanvasEntityIcons: true,
        showCanvasEntityIds: true,
        subtleCanvasTreeLines: false,
        showMemoryUsage: false,
      }),
      resetBoardDisplaySettings: () => set({
        canvasDensity: 'spacious',
        showCanvasEntityIcons: true,
        showCanvasEntityIds: true,
        showCanvasTypeBadge: true,
        boardLineMode: 'auto',
        lineWeight: 'regular',
        lineageMotion: 'focus',
        lineageDirectionColors: DEFAULT_LINEAGE_DIRECTION_COLORS,
        frostedCards: false,
        showEdgeDirection: true,
        showMinimap: true,
        showGrid: true,
        showMemoryUsage: false,
      }),

      // Lineage Lens body mode
      lensFrameChildren: 'connected',
      setLensFrameChildren: (lensFrameChildren) => set({ lensFrameChildren }),
      lensCondenseSteps: false,
      setLensCondenseSteps: (lensCondenseSteps) => set({ lensCondenseSteps }),
      lensDensity: 'grouped',
      setLensDensity: (lensDensity) => set({ lensDensity }),
      lensWires: 'auto',
      setLensWires: (lensWires) => set({ lensWires }),
      lensInitialDepth: 1,

      // Icon picker recents
      recentIcons: [],
      addRecentIcon: (name) => set((s) => ({
        recentIcons: [name, ...s.recentIcons.filter(n => n !== name)].slice(0, 12),
      })),

      // Ontology Schema sidebar
      ontologySidebar: {
        collapsed: false,
        width: null,
        groupBy: 'flat',
        statusFilter: 'all',
        usageFilter: 'all',
      },
      setOntologySidebarPrefs: (prefs) => set((s) => ({
        ontologySidebar: { ...s.ontologySidebar, ...prefs },
      })),
    }),
    {
      name: 'nexus-preferences',
      // v1 (2026-08-19 am): lensFrameChildren default flipped to 'all'.
      // v2 (2026-08-19 pm, USER RULING): back to 'connected' — Connected
      // is the default lens story ("only what is on this lineage"), now
      // COMPLETE because a fresh focus opens its whole lineage-carrying
      // subtree; All stays one click away. The whole state persists (no
      // partialize), so each default change needs a one-time migrate; an
      // explicit choice made AFTER v2 ships persists untouched.
      // v3 (2026-08-21): `lensDensity` arrives, default 'grouped' (USER
      // RULING: a band of 200 partner tables folds into its databases by
      // default; Every card stays one click away). Nothing else moves.
      // v4 (2026-08-22): `lensInitialDepth` back to 1. The header's 1/2/3
      // control was retired (T28 R1) but a 2 or 3 it had written stayed in
      // storage, so "One hop" quietly fetched two or three hops — a HOP 2
      // band under a control that says one. A share link still carries its
      // own depth for the focal it names; the preference is one hop.
      // v5 (2026-08-22): the Lens's List body is retired — a stored 'list'
      // becomes 'graph', so the Lens opens as the graph for everyone.
      // v6 (2026-08-22): `lensWires` — the wires between two containers
      // fold into one bundle when there are many; the default is 'auto'.
      // v7 (2026-08-23): the Lens's List body is GONE — the branch, its
      // columns and this preference are removed, so the key is dropped
      // rather than migrated. A state written before v5 no longer needs
      // its 'list' → 'graph' step either; nothing reads the field.
      // v8 (2026-09-21): `canvasFoldLayers` is opt-in. A pre-release build
      // shipped it ON by default, so a stored `true` is that default, not a
      // choice anyone made — reset it.
      // v9 (2026-09-21): flow ribbons are opt-in. They float at the middle of
      // the view across columns they do not connect; a stored `true` is the
      // old default, not a choice — reset it.
      // v10 (2026-09-21): the lineage direction pair's default is blue / green.
      // The sky / amber stored for the hour before was that default, not a
      // choice — reset it.
      // v11 (2026-11-04): the canvas dock follows the view until the reader
      // chooses (null) — minimized in the Business view. A stored `false` was
      // the old default, not a choice: reset it. A stored `true` was a choice.
      version: 11,
      // The default shallow merge, except that a stored edge density this build
      // does not know — written by a newer build, or one since retired — falls
      // back to the default instead of reaching a canvas that draws nothing for it.
      merge: (persisted, current) => {
        const state = { ...current, ...(persisted as Partial<PreferencesState>) }
        if (!LINEAGE_RENDER_MODES.includes(state.lineageRenderMode)) state.lineageRenderMode = current.lineageRenderMode
        if (!LINEAGE_RENDER_MODES.includes(state.boardLineMode)) state.boardLineMode = current.boardLineMode
        return state
      },
      migrate: (persisted, version) => {
        let state = persisted as Record<string, unknown>
        if (version < 2) state = { ...state, lensFrameChildren: 'connected' }
        if (version < 3) state = { ...state, lensDensity: 'grouped' }
        if (version < 4) state = { ...state, lensInitialDepth: 1 }
        if (version < 6) state = { ...state, lensWires: 'auto' }
        if (version < 7) {
          const next = { ...state }
          delete next.lensViewMode
          state = next
        }
        if (version < 8) state = { ...state, canvasFoldLayers: false }
        if (version < 9) state = { ...state, showFlowRibbons: false }
        if (version < 10) state = { ...state, lineageDirectionColors: DEFAULT_LINEAGE_DIRECTION_COLORS }
        if (version < 11 && state.canvasDockMinimized === false) state = { ...state, canvasDockMinimized: null }
        return state
      },
    }
  )
)

