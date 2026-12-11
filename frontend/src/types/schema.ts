/**
 * NexusLineage Schema System
 * 
 * User-defined entity types, hierarchies, and view configurations.
 * Everything is configurable - no hardcoded entity types.
 */

// ============================================
// ENTITY SCHEMA DEFINITIONS
// ============================================

/**
 * Defines a user-configurable entity type
 * Examples: "Domain", "Database", "Schema", "Table", "Column", "Pipeline", "Dashboard"
 */
export interface EntityTypeSchema {
  id: string;                          // Unique identifier (e.g., "domain", "table")
  name: string;                        // Display name (e.g., "Domain", "Table")
  pluralName: string;                  // Plural form (e.g., "Domains", "Tables")
  description?: string;

  // Visual Configuration
  visual: EntityVisualConfig;

  // Field Definitions - what properties this entity has
  fields: EntityFieldDefinition[];

  // Hierarchy Configuration
  hierarchy: EntityHierarchyConfig;

  // Behavior Configuration
  behavior: EntityBehaviorConfig;
}

export interface EntityVisualConfig {
  icon: string;                        // Lucide icon name or custom SVG
  color: string;                       // Primary color (hex or CSS variable)
  colorSecondary?: string;             // Secondary/accent color
  shape: 'rectangle' | 'rounded' | 'pill' | 'diamond' | 'hexagon' | 'circle';
  size: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  borderStyle: 'solid' | 'dashed' | 'dotted' | 'none';
  showInMinimap: boolean;
}

export interface EntityFieldDefinition {
  id: string;                          // Field identifier
  name: string;                        // Display name
  type: FieldType;
  required: boolean;
  showInNode: boolean;                 // Display in node card
  showInPanel: boolean;                // Display in detail panel
  showInTooltip: boolean;              // Display in hover tooltip
  displayOrder: number;                // Order of display
  format?: FieldFormat;                // How to format the value
  reconciliationKey?: boolean;         // An import matches entities of this type by this field's value
  unique?: boolean;                    // No two entities of this type share a value (publish refuses one that does)
  allowedValues?: string[];            // The values it may hold (none: any) — publish refuses another one
  allowOther?: boolean;                // allowedValues are suggestions: any other value is accepted too
}

export type FieldType =
  | 'string'
  | 'number'
  | 'boolean'
  | 'date'
  | 'datetime'
  | 'url'
  | 'email'
  | 'urn'                              // Technical identifier
  | 'tags'                             // Array of strings
  | 'badge'                            // Single highlighted value
  | 'progress'                         // 0-100 percentage
  | 'status'                           // Enum with colors
  | 'user'                             // User reference
  | 'entity_ref'                       // Reference to another entity
  | 'json'                             // Arbitrary JSON
  | 'markdown';                        // Rich text

export interface FieldFormat {
  prefix?: string;
  suffix?: string;
  dateFormat?: string;
  numberFormat?: 'decimal' | 'percentage' | 'compact' | 'currency';
  truncateAt?: number;
  statusColors?: Record<string, string>;  // For status fields
}

export interface EntityHierarchyConfig {
  level: number;                       // 0 = root, higher = deeper
  canContain: string[];                // Entity type IDs this can contain
  canBeContainedBy: string[];          // Entity type IDs that can contain this
  defaultExpanded: boolean;            // Show children by default
  rollUpFields: RollUpConfig[];        // Fields to aggregate from children
}

export interface RollUpConfig {
  sourceField: string;                 // Field in children to aggregate
  targetField: string;                 // Field to store in parent
  aggregation: 'count' | 'sum' | 'avg' | 'min' | 'max' | 'list' | 'distinct';
  label?: string;                      // Display label (e.g., "3 Tables")
}

export interface EntityBehaviorConfig {
  selectable: boolean;
  draggable: boolean;
  expandable: boolean;                 // Can show/hide children
  traceable: boolean;                  // Can start lineage trace from this
  clickAction: 'select' | 'expand' | 'navigate' | 'panel';
  doubleClickAction: 'expand' | 'navigate' | 'trace' | 'edit' | 'panel';
}

// ============================================
// RELATIONSHIP SCHEMA
// ============================================

export interface RelationshipTypeSchema {
  id: string;
  name: string;
  description?: string;

  // Source and Target constraints
  sourceTypes: string[];               // Entity types that can be source
  targetTypes: string[];               // Entity types that can be target

  // Visual Configuration
  visual: RelationshipVisualConfig;

  // Behavior
  bidirectional: boolean;
  showLabel: boolean;
  labelField?: string;                 // Field to use as edge label

  // Ontology classification — populated from resolved backend ontology.
  // Optional so existing hand-authored schemas don't break; defaults to false/'association'.
  isContainment?: boolean;
  isLineage?: boolean;
  category?: 'structural' | 'flow' | 'metadata' | 'association';

  // The properties its relationships carry that a publish judges, as an entity type's fields are.
  // Optional, as above: a schema without them judges none.
  fields?: EntityFieldDefinition[];
}

export interface RelationshipVisualConfig {
  strokeColor: string;
  strokeWidth: number;
  strokeStyle: 'solid' | 'dashed' | 'dotted';
  animated: boolean;
  animationSpeed: 'slow' | 'normal' | 'fast';
  arrowType: 'arrow' | 'arrowclosed' | 'diamond' | 'circle' | 'none';
  curveType: 'bezier' | 'step' | 'straight' | 'smoothstep';
}

// ============================================
// VIEW CONFIGURATION
// ============================================

/**
 * A View is a complete configuration of how to display entities
 * Users can create multiple views for different use cases
 */
export interface ViewConfiguration {
  id: string;
  name: string;
  description?: string;
  icon?: string;
  /** Optional because store-cached configs may predate the field. */
  tags?: string[];

  /**
   * Scope key for per-datasource isolation.
   * Format: "${workspaceId}/${dataSourceId}"
   * If undefined/null, the view is global and visible across all scopes (legacy behaviour).
   */
  scopeKey?: string | null;

  /** Workspace this view belongs to (populated from API, absent for locally-created views). */
  workspaceId?: string;
  /** Datasource this view is scoped to. NULL/undefined = workspace-level (visible for all datasources). */
  dataSourceId?: string | null;
  /** Display name of the workspace (enriched from API). */
  workspaceName?: string;
  /** Client-only, never sent: the draft whose layout `layout.referenceLayout` holds, written with
   *  it when the canvas reads a draft's copy of the view. Absent or null: Published's. A config
   *  from the server never carries it, so a fresh one reads as Published's until the canvas has
   *  read the draft's. */
  layoutBranchId?: string | null;
  /** Whether the current user has bookmarked/favourited this view. */
  isFavourited?: boolean;

  // What to show
  content: ViewContentConfig;

  // How to show it
  layout: ViewLayoutConfig;

  // Filtering
  filters: ViewFilterConfig;

  // Visual overrides per entity type
  entityOverrides: Record<string, Partial<EntityVisualConfig>>;

  // Grouping configuration
  grouping?: ViewGroupingConfig;

  /** What a view made from a query is made of (`config.membership`); absent
   *  on every other view. */
  membership?: import('./membership').MembershipDefinition;

  /** A subset view's search (`config.search`): the matches of this search inside
   *  its base are what it shows. Written only by the server; absent on every other view. */
  search?: import('./searchView').SearchViewDefinition;

  /** Whether a Context View is meant to show everything in its source (`config.coverage`):
   *  'complete' — new top-level entities of its types are offered on the canvas as they
   *  arrive; 'specialised' — a lens on part of the source, never offered them. Absent on
   *  views made before views said: read as specialised. Changed on its own
   *  (`PUT /views/{id}` `coverage`), never by a layout write. */
  coverage?: 'complete' | 'specialised';

  // Permissions
  isDefault: boolean;
  /** The full visibility tier ('private' | 'workspace' | 'enterprise').
   *  Optional because store-cached configs may predate the field. */
  visibility?: 'private' | 'workspace' | 'enterprise';
  /** @deprecated Lossy flattening of `visibility` — read that instead. */
  isPublic: boolean;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

export interface ViewContentConfig {
  // Which entity types are visible in this view
  visibleEntityTypes: string[];

  // Which relationship types are visible
  visibleRelationshipTypes: string[];

  // Default hierarchy depth to show
  defaultDepth: number;

  // Max hierarchy depth allowed
  maxDepth: number;

  // Legacy, no longer written. Root types come from the data source's
  // ontology (useViewRootEntityTypes); older views may still carry it.
  rootEntityTypes?: string[];

  // Membership scope — decoupled from placement. Absent on legacy views
  // (derived by deriveEntityScope from whether any layer assignments exist).
  entityScope?: 'all' | 'curated';
}

export interface ViewLayoutConfig {
  type: 'graph' | 'tree' | 'hierarchy' | 'reference' | 'layered-lineage' | 'list' | 'grid' | 'timeline';

  // Graph-specific
  graphLayout?: {
    algorithm: 'dagre' | 'elk' | 'force' | 'radial' | 'manual';
    direction: 'LR' | 'RL' | 'TB' | 'BT';
    nodeSpacing: number;
    levelSpacing: number;
  };

  // Tree-specific
  treeLayout?: {
    orientation: 'horizontal' | 'vertical';
    compactMode: boolean;
  };

  // Reference Model specific (horizontal layer columns)
  referenceLayout?: {
    layers: ViewLayerConfig[];
    // Canonical flattened physical-root-urn -> layer assignment map. Legacy
    // views have no top-level `assignments` and are up-converted on read via
    // normalizeReferenceLayout() (frontend/src/utils/referenceLayout.ts).
    assignments?: Record<string, LayerAssignmentEntry>;
    // Property-Manager display rules (tag overlay), persisted here by the
    // canvas's debounced layout save and hydrated into referenceModelStore on
    // view open. Not part of the normalized layer/assignment shape.
    displayRules?: DisplayRuleConfig[];
    // View-wide default node sort for layers without an explicit
    // nodeSortMode. Absent = 'alpha-asc'. 'custom' is inherently per-layer
    // (it needs per-assignment orderKeys) so it can never be the default.
    defaultNodeSortMode?: LayerNodeSortAlgo;
  };

  // LOD (Level of Detail) configuration
  lod: LODConfig;

  // Projection/Aggregation configuration
  projection?: ViewProjectionConfig;

  /** The view's default arrangement on the new Graph canvas (`graphExplorerEnabled`), written
   *  only through PUT /views/{id}/arrangement. */
  graphArrangement?: GraphArrangement;
}

/**
 * A Graph view's arrangement on the new Graph canvas: how its containment is drawn, what is open,
 * where the reader is drilled into, how many of each container's children show, the cards moved
 * by hand (per arrangement, keyed `parent>child`, relative to what holds them; `__top__` for the
 * top of the board) and the camera. A view's default lives in its layout; each reader's own in
 * their browser — the same shape (backend: `GraphArrangement`).
 */
export interface GraphArrangement {
  v: 1;
  /** Islands (`nested`), Tree or Flow; directions and pins belong to the first two. */
  arrangement: 'nested' | 'tree' | 'flow';
  directions?: Partial<Record<'nested' | 'tree', 'LR' | 'TB'>>;
  expanded: string[];
  scope: string[];
  windows: Record<string, number>;
  pins?: Partial<Record<'nested' | 'tree', Record<string, { x: number; y: number }>>>;
  viewport?: { x: number; y: number; zoom: number };
  savedAt?: string;
}

/**
 * One entry in a `referenceLayout.assignments` map: a physical root urn's
 * placement into a layer (and optionally a logical node within it). This is
 * the canonical, flattened replacement for per-layer `entityAssignments[]`
 * and exact-urn `rules[]` — see normalizeReferenceLayout() in
 * frontend/src/utils/referenceLayout.ts.
 */
export interface LayerAssignmentEntry {
  layerId: string
  logicalNodeId?: string
  /** default true — descendants resolve via containment at read time */
  inheritsChildren: boolean
  /** `query`: the server's own entry in a view made from a query — it follows
   *  the data (see `types/membership.ts`); where it sits is the person's. */
  assignedBy?: 'user' | 'rule' | 'import' | 'query'
  assignedAt?: string
  /**
   * Fractional (LexoRank-style) position key for layers in 'custom' sort
   * mode — compared as a plain ASCII-ordinal string (see
   * frontend/src/utils/orderKeys.ts). Absent = the node sorts after all
   * keyed entries, alphabetically.
   */
  orderKey?: string
}

/**
 * Node sort mode for a layer column: alphabetical ascending/descending,
 * property-derived orders ('type-asc' groups by entity type; 'count-desc'
 * puts the biggest containers first), or user-defined manual order
 * ('custom', driven by LayerAssignmentEntry.orderKey). Property modes apply
 * to ROOT nodes client-side (roots are fully client-held, like custom);
 * children of expanded nodes always sort alphabetically server-side.
 */
export type LayerNodeSortMode = 'alpha-asc' | 'alpha-desc' | 'type-asc' | 'count-desc' | 'custom'

/** Every algorithmic mode — i.e. anything but 'custom', which is inherently
 *  per-layer (it needs per-assignment orderKeys) and can't be a view default. */
export type LayerNodeSortAlgo = Exclude<LayerNodeSortMode, 'custom'>

/**
 * Layer configuration for Reference Model view
 */
export interface ViewLayerConfig {
  id: string;
  name: string;
  description?: string;
  icon?: string;
  color?: string;
  entityTypes: string[];
  order: number;
  sequence?: number; // Visual order (left-to-right)
  /** Authored column width (px, 260–560). Part of the view definition:
   *  draft-mode resizes persist here and ship to every viewer. Viewers
   *  may still hold a personal (local) override on top. */
  width?: number;

  /**
   * Root-node ordering override for this layer's column. Absent = inherit
   * `referenceLayout.defaultNodeSortMode` (which defaults to 'alpha-asc').
   * 'custom' orders roots by their assignment `orderKey`; children of
   * expanded nodes always sort alphabetically asc/desc (server-side).
   */
  nodeSortMode?: LayerNodeSortMode;

  // Logical Hierarchy (New)
  logicalNodes?: LogicalNodeConfig[];
  showUnassigned?: boolean; // Whether to show unmapped physical entities

  /**
   * The entity this column IS, rather than one it merely contains.
   *
   * A column per Domain used to spend its first row on the Domain itself, with
   * the entities you actually came to see one expand deeper — the name said
   * twice and a level wasted. With an anchor, the column header is the entity
   * and its CHILDREN are the rows. They resolve through containment at read
   * time exactly as before, so the column keeps reflecting what the source adds,
   * renames or removes.
   *
   * Purely a rendering promotion: the anchor still carries its own assignment,
   * so a client that doesn't know this field renders the column the old way.
   * The two always change together (layerMutations `mapLayerToEntity` / `unmapLayer`).
   */
  anchorUrn?: string;

  /**
   * The column's name is its anchor's: the header shows the entity's live
   * display name while the column is mapped, and `name` holds the last one
   * seen (what any other reader of `name` shows). Set when a column is mapped
   * while nobody had named it; a rename clears it.
   */
  nameFromAnchor?: boolean;

  /**
   * The layer's own properties — an owner, a purpose, an SLA: whatever the
   * view's builders want a reader to know about the column. Shown on the
   * layer's card and edited in Layer settings. Part of the view definition,
   * so it travels with the view (drafts, view files, versions, templates).
   */
  properties?: Record<string, unknown>;

  // Advanced assignment rules (overrides entityTypes)
  rules?: LayerAssignmentRuleConfig[];

  /**
   * Instance-level assignments (highest priority - direct entity mapping)
   * @deprecated Legacy input only. Canonical storage is the flattened
   * `referenceLayout.assignments` map (LayerAssignmentEntry); this field is
   * up-converted by normalizeReferenceLayout() and no longer written.
   */
  entityAssignments?: EntityAssignmentConfig[];

  // Scope configuration - which edge types define containment hierarchy
  scopeEdges?: ScopeEdgeConfig;

  /**
   * The layout-template layer this column was made from, when the view was
   * built from a template. It is how a later version of that template is
   * matched to the view's columns (`templates/templateUpdate.ts`). One view's
   * history: templates never keep it.
   */
  templateLayerId?: string;
}

/**
 * Direct entity-to-layer assignment (overrides rule-based matching)
 * Enables assigning specific entities (e.g., "Finance Domain") to layers
 * regardless of their entity type.
 */
export interface EntityAssignmentConfig {
  /** URN or ID of the specific entity being assigned */
  entityId: string;

  /** Target layer ID */
  layerId: string;

  /** Optional logical node within the layer */
  logicalNodeId?: string;

  /**
   * If true, all descendants (children, grandchildren, etc.) inherit this assignment.
   * If false, only this specific entity is assigned; children use rules/defaults.
   */
  inheritsChildren: boolean;

  /**
   * Priority for conflict resolution (higher wins).
   * - 1000+ for manual user assignments
   * - 100-999 for rule-based assignments
   * - <100 for type-based defaults
   */
  priority: number;

  /** Optional: who/what assigned this (for audit trail) */
  assignedBy?: 'user' | 'rule' | 'inference';

  /** Timestamp of assignment */
  assignedAt?: string;
}

/**
 * Edge-based scope filtering for layer assignment.
 * Controls which relationship types define the containment hierarchy.
 */
export interface ScopeEdgeConfig {
  /**
   * Specific edge types to include in scope.
   * Examples: ['CONTAINS', 'BELONGS_TO', 'HAS_CHILD']
   */
  edgeTypes: string[];

  /**
   * If true, all edge types are included regardless of edgeTypes array.
   * Useful for "include everything except..." logic when combined with excludeEdgeTypes.
   */
  includeAll: boolean;

  /** Edge types to explicitly exclude (only applies when includeAll is true) */
  excludeEdgeTypes?: string[];
}

/**
 * Result of checking an assignment for conflicts
 */
export interface AssignmentConflict {
  /** The entity being assigned */
  entityId: string;

  /** Parent or child entity causing the conflict */
  conflictingEntityId: string;

  /** Type of conflict */
  type: 'parent_assigned' | 'child_assigned' | 'circular' | 'containment_locked';

  /** Human-readable message */
  message: string;

  /** The conflicting assignment's layer */
  conflictingLayerId: string;
}



/**
 * A saved "display rule" for the Property Manager.
 *
 * Each rule pairs a reused Advanced-Search predicate (the criteria that
 * finds matching entities) with a presentation-layer tag — a label +
 * color rendered as a chip on every matched canvas node. Rules are part
 * of the view blueprint, so they persist + sync via the Save Blueprint
 * flow (referenceModelStore → context-models API).
 *
 * `predicate` is typed as `unknown` here to avoid coupling the schema
 * module to the generated search types; the Property Manager casts it to
 * `Predicate` (from `@/types/search`) at the boundary. The shape stored
 * on disk is exactly the Advanced-Search predicate tree.
 */
export interface DisplayRuleConfig {
  id: string;
  /** Chip label shown on matched nodes. */
  name: string;
  /** Chip color (hex). Drives the tinted pill background + text color. */
  color: string;
  /** Optional Lucide icon name rendered on the chip (via DynamicIcon). */
  icon?: string;
  /** Reused Advanced-Search predicate tree (see `@/types/search` `Predicate`). */
  predicate: unknown;
  /** When false, the rule is kept but neither evaluated nor rendered. */
  enabled: boolean;
  /** ISO timestamp — set at creation, used for stable list ordering. */
  createdAt: string;
  /** Set by the server's library on a stored rule a rule may not be (one a
   *  bundle import or version restore stored as given): why. Never saved. */
  invalid?: string;
  /** How the rule paints what it matches, besides its chip. Absent: the chip
   *  alone, as every rule did before styles. */
  style?: DisplayRuleStyle;
  /** What the rule applies to. Absent: entities, as every rule did before
   *  relationship rules. `relationships`: its predicate is a Connections
   *  search, and it styles the lines of the relationships it matches. */
  target?: DisplayRuleTarget;
}

export type DisplayRuleTarget = 'entities' | 'relationships';

/**
 * A display rule's look on what it matches. Chips stack — every matching
 * rule adds its own — but a card has one tint and one frame, and a line one
 * colour, dash and width: where two rules paint the same card or line, the
 * one first in the view's list wins. `fill` and `frame` paint an entity's
 * card; `dash` and `width` a relationship's line, drawn in the rule's colour.
 */
export interface DisplayRuleStyle {
  /** Show the rule's tag chip. Absent: shown. */
  chip?: boolean;
  /** Tint the card in the rule's colour. */
  fill?: boolean;
  /** Draw a frame round the card, in the rule's colour. */
  frame?: 'solid' | 'dashed';
  /** Draw the line dashed or dotted. Absent: solid. */
  dash?: 'solid' | 'dashed' | 'dotted';
  /** The line's width, in pixels (1–6). Absent: 2.5. */
  width?: number;
}

export interface LogicalNodeConfig {
  id: string;
  name: string;
  description?: string;
  type: 'container' | 'system' | 'group';
  children?: LogicalNodeConfig[];
  rules?: LayerAssignmentRuleConfig[];

  // Visual state
  collapsed?: boolean;
}

export interface LayerAssignmentRuleConfig {
  id: string;
  name?: string;
  description?: string;

  // Match criteria: AND across fields, any-of within a list (entityTypes, tags)
  entityTypes?: string[];
  tags?: string[];
  urnPattern?: string;
  propertyMatch?: {
    field: string;
    operator: 'equals' | 'contains' | 'startsWith' | 'exists';
    value: unknown;
  };

  priority: number; // Higher wins

  /**
   * If true, when this rule matches an entity, all of its descendants
   * (children, grandchildren, etc.) automatically inherit this layer assignment.
   * Default: true (existing behavior)
   */
  inheritsFromParent?: boolean;

  // Compound Rules (Phase 3)
  // If present, ALL conditions must match (AND logic)
  // Replaces the single propertyMatch if both exist (or works in conjunction)
  conditions?: RuleCondition[];
}

export interface RuleCondition {
  field: string;
  operator: 'equals' | 'contains' | 'startsWith' | 'exists' | 'endsWith' | 'notEquals';
  value: unknown;
}

/**
 * How to project/aggregate the underlying data for this view
 */
export interface ViewProjectionConfig {
  // Target entity type ID for lineage aggregation (e.g. "dataset", "term").
  // null = no aggregation (show finest-grained lineage as-is).
  targetGranularityType: string | null;

  // Aggregate child lineage to parent level
  aggregateLineage: boolean;

  // Collapse children, show roll-up counts
  collapseChildren: boolean;

  // Entity types that act as visual containers
  containerTypes: string[];

  // Edge types that constitute a containment relationship
  containmentEdgeTypes?: string[];
}

// ============================================
// LINEAGE EXPLORATION CONFIGURATION
// ============================================

/**
 * Exploration Mode determines how lineage is initially loaded and expanded
 */
export type LineageExplorationMode =
  | 'overview'   // Top-down: Start aggregated, expand layer by layer
  | 'focused'    // Bottom-up: Start from a target, expand N levels
  | 'full'       // Show everything at once (for small graphs)
  | 'search';    // Search-based: Show results and their context

/**
 * Granularity determines what level of detail is shown
 */
export type LineageGranularity =
  | 'column'     // Show column-level lineage
  | 'table'      // Aggregate to table level
  | 'schema'     // Aggregate to schema level  
  | 'system'     // Aggregate to system level
  | 'domain';    // Aggregate to domain level

/**
 * Complete configuration for lineage exploration
 */
export interface LineageExplorationConfig {
  // Exploration Mode
  mode: LineageExplorationMode;

  // Current granularity level
  granularity: LineageGranularity;

  // Focus configuration (for 'focused' mode)
  focus?: {
    entityId: string;            // The entity to focus on
    includeAncestors: boolean;   // Show parent entities (table → schema → domain)
    includeDescendants: boolean; // Show child entities (table → columns)
  };

  // Trace configuration
  trace: {
    upstreamDepth: number;       // How many levels upstream (0 = none)
    downstreamDepth: number;     // How many levels downstream (0 = none)
    includeChildLineage: boolean; // When at table level, include column lineage in trace
    maxNodes: number;            // Max nodes to load (performance limit)
  };

  // Aggregation behavior
  aggregation: {
    // When true, if any child has lineage, parent shows lineage
    inheritFromChildren: boolean;

    // Show aggregated edges with source count badge
    showAggregatedEdges: boolean;

    // Min confidence to show aggregated edge (0-1)
    minConfidence: number;
  };

  // Expansion state
  expansion: {
    // Entity IDs that have been manually expanded
    expandedIds: Set<string>;

    // Whether to auto-expand on focus
    autoExpandOnFocus: boolean;

    // Default expansion depth for overview mode
    defaultExpandDepth: number;
  };

  // Visual toggles
  display: {
    showGhostNodes: boolean;     // Show collapsed/offscreen indicators
    showConfidence: boolean;     // Show confidence scores on edges
    showCounts: boolean;         // Show child counts on collapsed nodes
    highlightPath: boolean;      // Highlight lineage path on selection
  };

  // Hierarchy Configuration
  containmentEdgeTypes?: string[];
}

/**
 * Default exploration configurations for common use cases
 */
export const DEFAULT_EXPLORATION_CONFIGS: Record<string, Partial<LineageExplorationConfig>> = {
  // Overview: Start high-level, expand on demand
  overview: {
    mode: 'overview',
    granularity: 'table',
    trace: {
      upstreamDepth: 2,
      downstreamDepth: 2,
      includeChildLineage: true,
      maxNodes: 100,
    },
    aggregation: {
      inheritFromChildren: true,
      showAggregatedEdges: true,
      minConfidence: 0.3,
    },
    expansion: {
      expandedIds: new Set(),
      autoExpandOnFocus: false,
      defaultExpandDepth: 1,
    },
    display: {
      showGhostNodes: true,
      showConfidence: false,
      showCounts: true,
      highlightPath: true,
    },
  },

  // Technical: Deep dive from a specific entity
  technical: {
    mode: 'focused',
    granularity: 'column',
    trace: {
      upstreamDepth: 5,
      downstreamDepth: 5,
      includeChildLineage: false,
      maxNodes: 200,
    },
    aggregation: {
      inheritFromChildren: false,
      showAggregatedEdges: false,
      minConfidence: 0,
    },
    expansion: {
      expandedIds: new Set(),
      autoExpandOnFocus: true,
      defaultExpandDepth: 3,
    },
    display: {
      showGhostNodes: true,
      showConfidence: true,
      showCounts: false,
      highlightPath: true,
    },
  },

  // Impact Analysis: Table-level with child inheritance
  impact: {
    mode: 'focused',
    granularity: 'table',
    trace: {
      upstreamDepth: 10,
      downstreamDepth: 10,
      includeChildLineage: true, // Table shows impact from all columns
      maxNodes: 150,
    },
    aggregation: {
      inheritFromChildren: true,
      showAggregatedEdges: true,
      minConfidence: 0.5,
    },
    expansion: {
      expandedIds: new Set(),
      autoExpandOnFocus: true,
      defaultExpandDepth: 2,
    },
    display: {
      showGhostNodes: true,
      showConfidence: true,
      showCounts: true,
      highlightPath: true,
    },
  },
};

export interface LODConfig {
  enabled: boolean;
  levels: LODLevel[];
}

export interface LODLevel {
  name: string;
  zoomRange: [number, number];         // [minZoom, maxZoom]
  visibleEntityTypes: string[];
  showLabels: boolean;
  showIcons: boolean;
  showBadges: boolean;
  aggregateChildren: boolean;          // Show child count instead of nodes
}

export interface ViewFilterConfig {
  // Persistent filters for this view
  entityTypeFilters: string[];
  fieldFilters: FieldFilter[];

  // Search configuration
  searchableFields: string[];

  // Quick filter buttons
  quickFilters: QuickFilter[];
}

export interface FieldFilter {
  field: string;
  operator: 'equals' | 'contains' | 'startsWith' | 'endsWith' | 'gt' | 'lt' | 'in' | 'notIn';
  value: unknown;
}

export interface QuickFilter {
  id: string;
  label: string;
  icon?: string;
  filter: FieldFilter[];
}

export interface ViewGroupingConfig {
  enabled: boolean;
  groupByField: string;                // Field to group by
  groupVisual: {
    showHeader: boolean;
    collapsible: boolean;
    color?: string;
  };
}

// ============================================
// WORKSPACE SCHEMA
// ============================================

/**
 * Frontend store shape: ontology-derived schema, views, and active display scope.
 */
export interface WorkspaceSchema {
  id: string;
  name: string;
  version: string;

  // Entity type definitions
  entityTypes: EntityTypeSchema[];

  // Relationship type definitions
  relationshipTypes: RelationshipTypeSchema[];

  // View configurations
  views: ViewConfiguration[];

  // Default view ID
  defaultViewId: string;

  // Global visual settings
  globalVisuals: GlobalVisualConfig;

  /**
   * Default containment edge types for hierarchy traversal.
   * Used when building parent-child relationships for tree displays.
   * Examples: ['CONTAINS', 'HAS_SCHEMA', 'HAS_COLUMN', 'BELONGS_TO']
   * Can be overridden per-view via ViewLayerConfig.scopeEdges
   */
  containmentEdgeTypes?: string[];

  /**
   * Default lineage/flow edge types.
   * Derived from relationship definitions with isLineage = true.
   * Examples: ['FLOWS_TO', 'CONSUMES', 'PRODUCES', 'DERIVED_FROM']
   */
  lineageEdgeTypes?: string[];

  /**
   * Root entity types — entry points for graph traversal (e.g. 'domain').
   * Derived from ontology resolution.
   */
  rootEntityTypes?: string[];

  /**
   * SHA-256 of the ontology this schema was derived from, carried through from
   * `GraphSchema.ontologyDigest`. A view stamps the same hash onto its row when
   * saved, so the ViewWizard can compare the two and warn that the ontology has
   * moved underneath it (see `hasOntologyDrifted`).
   *
   * Null means "can't check" — a synthetic cache-miss schema, or an ontology the
   * backend couldn't digest. The drift check treats null as skip, never as drift.
   */
  ontologyDigest?: string | null;
}

export interface GlobalVisualConfig {
  theme: 'light' | 'dark' | 'system';
  accentColor: string;
  fontFamily: string;
  borderRadius: 'none' | 'sm' | 'md' | 'lg' | 'full';
  showConfidenceScores: boolean;
  animationsEnabled: boolean;
}

// ============================================
// ENTITY INSTANCE (Runtime Data)
// ============================================

/**
 * An actual entity instance in the graph
 */
export interface EntityInstance {
  id: string;
  typeId: string;                      // References EntityTypeSchema.id

  // Core data
  data: Record<string, unknown>;       // Field values

  // Hierarchy
  parentId?: string;
  childIds: string[];

  // Position (for graph layout)
  position?: { x: number; y: number };

  // Computed/cached values
  _computed?: {
    rollUps: Record<string, unknown>;
    depth: number;
    path: string[];                    // Ancestor IDs
  };
}

export interface RelationshipInstance {
  id: string;
  typeId: string;                      // References RelationshipTypeSchema.id
  sourceId: string;
  targetId: string;
  data?: Record<string, unknown>;
}

/**
 * Configuration for scope-based filtering
 */
export interface ScopeFilterConfig {
  id: string;
  name: string;
  description?: string;
  rules: ScopeFilterRule[];
}

export interface ScopeFilterRule {
  field: string;
  operator: 'equals' | 'contains' | 'startsWith' | 'in';
  value: unknown;
}

