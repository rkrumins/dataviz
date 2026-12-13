/**
 * The AI service's HTTP contract (v1), as the assistant reads it — `/api/v1/ai/*`.
 *
 * Shapes only. Every entity reference is an `Entity`; `path` is the containers it sits in, top
 * level first, names only.
 */
import type { Predicate } from '@/types/search'

export type AssistantPersona = 'data' | 'help'

// ─── Status ───────────────────────────────────────────────────────────────────

export interface AiStatus {
    /** A chat connection is set and enabled. */
    configured: boolean
    personas: { data: boolean; help: boolean }
    knowledge?: { docs: 'ready' | 'lexical' | 'unavailable'; views: 'ready' | 'disabled' | 'unavailable' }
    dataPolicy?: { sendDescriptions: boolean; sendPropertyValues: boolean; sendSampleValues: boolean }
    /** Shown as "Answers by …". */
    connectionName?: string | null
    limits?: { maxStepsPerTurn: number }
}

// ─── Chat ─────────────────────────────────────────────────────────────────────

export type AssistantPageKind = 'view' | 'workspace' | 'data_source' | 'explorer' | 'ontology' | 'doc'

/** The page the question is asked on. On a view: `{kind: 'view', id: viewId, title: viewName}`. */
export interface AssistantPage {
    kind: AssistantPageKind
    /** The viewId, workspaceId, catalogId (a data source page), ontologyId, or a doc's route. */
    id?: string
    /** What the page is called, for the chip and the model. */
    title?: string
}

export interface ChatContext {
    route?: string
    workspaceId?: string
    dataSourceId?: string
    viewId?: string
    viewName?: string
    /** What is selected on the canvas — at most 25. */
    selectedUrns?: string[]
    /** The entity the panel was opened about (its drawer, a right-click). */
    focusUrn?: string
    /** The Advanced Search draft, if any. */
    searchPredicate?: Predicate
    personaMode?: 'business' | 'technical'
    page?: AssistantPage
    /** What the question names with `@` — at most five. */
    mentions?: Mention[]
}

/** An entity or a view the question names with `@`. */
export interface Mention {
    kind: 'entity' | 'view'
    /** The entity's URN, or the view's id. */
    id: string
    name: string
}

export interface ClarificationAnswer {
    id: string
    optionId: string
    remember: boolean
}

export interface ChatRequest {
    /** Left out to start a new conversation. */
    conversationId?: string
    /** May be empty when `clarification` answers a question instead. */
    message: string
    persona: AssistantPersona | 'auto'
    context: ChatContext
    clarification?: ClarificationAnswer
    /** A question of this conversation (its message id) to ask again, with `message` in its
     *  place: it and everything after it are replaced. */
    replaceFrom?: string
}

export interface Entity {
    urn: string
    name: string
    type: string
    path?: string[]
}

export type StepStatus = 'running' | 'done' | 'error'

export interface Step {
    id: string
    label: string
    status: StepStatus
    detail?: string
    /** How long it took, once finished. */
    durationMs?: number
}

export type ActionKind = 'open_view' | 'open_trace' | 'open_search' | 'reveal' | 'open_doc' | 'open_cypher'

export interface AssistantAction {
    id: string
    kind: ActionKind | string
    label: string
    payload: Record<string, unknown>
}

export interface TurnError {
    code: string
    message: string
}

// ─── Blocks (§4) ──────────────────────────────────────────────────────────────

export interface TypeCount {
    type: string
    label: string
    count: number
}

export interface ContainerCount {
    entity: Entity
    count: number
}

/** Where a block's data came from — the scope its actions act in. */
export interface BlockScope {
    workspaceId?: string
    dataSourceId?: string
    viewId?: string
}

export interface BlockQuery {
    predicate: Predicate
    scopeMode: 'view' | 'data_source'
}

/** A match, with why it matched and which group it is in, when a search for something by meaning found it. */
export interface ResultItem extends Entity {
    why?: string
    /** `ready`: what people use (where flow ends, or inside it). */
    group?: 'ready' | 'also'
    certified?: boolean | null
}

export interface ResultsData extends BlockScope {
    title: string
    total: number
    totalExact: boolean
    byType?: TypeCount[]
    byContainer?: ContainerCount[]
    items: ResultItem[]
    resultRef?: string
    query?: BlockQuery
    notes?: string[]
    /** Searches for something by meaning: what is ready to use, then what else matched. */
    groups?: Array<{ key: 'ready' | 'also'; label: string; count: number }> | null
    /** The words it looked for. */
    terms?: string[]
}

// ─── Business answers: any graph, by what its parts do ───────────────────────

/** What a part of a graph does, whatever it is called. */
export type LinkRole = 'meaning' | 'belongs_to' | 'owned_by' | 'classified_as' | 'checked_by' | 'uses' | 'linked'

/** Which business parts a graph records: null when the catalogue is incomplete and absence proves nothing. */
export type GraphRecords = Partial<Record<'owners' | 'checks' | 'logic' | 'timing' | 'meaning', boolean | null>>

export interface OverviewSide {
    total?: number | null
    byType: TypeCount[]
    items: Entity[]
}

export interface OverviewData extends BlockScope {
    about: { name?: string; description?: string | null; workspace?: string; dataSource?: string; semanticLayer?: string }
    entities: number
    layers: Array<{ name: string; types?: string[] }>
    /** The types in the order things flow through them; several in a stage run side by side. */
    stages: Array<{ types: Array<{ type: string; label: string; count: number | null }> }>
    /** With no flow: root-to-leaf chains of type ids. */
    hierarchy: string[][]
    /** Where flow begins and what it produces; null when nothing is recorded as flow. */
    starts: OverviewSide | null
    ends: OverviewSide | null
    busiest: Entity[]
    describes: Array<{ role: LinkRole; label: string; relationship: string; from: string[]; to: string[]; count?: number | null }>
    /** ``atLeast``: the count was cut short on a very large graph, so there may be more. */
    coverage: Array<{ key: string; label: string; count: number | null; of: number; note?: string; atLeast?: boolean }>
    gaps: string[]
    records: GraphRecords
}

/** A link from (or, `via`, near) the entity: on it, on what holds it, or on what it holds. */
export interface LinkedEntity {
    entity: Entity
    relationship: string
    description?: string | null
    via?: 'on' | 'parent' | 'inside'
}

export type SignalState = 'yes' | 'partly' | 'no' | 'unknown'

export interface ProfileSignal {
    key: 'documented' | 'defined' | 'owned' | 'checked' | 'timed' | 'certified' | 'flow' | string
    label: string
    state: SignalState
    evidence: string
}

export interface ProfileCheck {
    entity: Entity
    detail?: string | null
    description?: string | null
}

/** A property's value, `label` the name its semantic layer field gives the `key`. */
export interface PropertyValue {
    key: string
    label?: string
    value: string
}

export interface ProfileData extends BlockScope {
    target: Entity
    description?: string | null
    meaning: LinkedEntity[]
    /** What its own properties say it means (a "Business definition" field). */
    definitions?: PropertyValue[]
    belongsTo: LinkedEntity[]
    /** The domain or unit its properties record — `on`: the container's, when it records none. */
    belongsToValues?: Array<PropertyValue & { on: string | null }>
    tags: string[]
    links: LinkedEntity[]
    /** What points here: what this defines, owns or describes. */
    referencedBy: LinkedEntity[]
    owners: Array<{ owner: string; property: string | null; label?: string; on: string | null; relationship?: string }>
    upstream: { total: number; exact: boolean; items: Array<Entity & { hops?: number }> } | null
    downstream: { total: number; exact: boolean; items: Array<Entity & { hops?: number }> } | null
    checks: { onIt: ProfileCheck[]; upstream: number; upstreamItems: ProfileCheck[] }
    timing: Array<PropertyValue & { entity: (Entity & { hops?: number }) | null; human?: string | null }>
    facts: Array<PropertyValue & { role: string }>
    properties: PropertyValue[]
    signals: ProfileSignal[]
    missing: string[]
    trace: { urn: string } | null
}

export interface DerivationStep {
    entity: Entity
    description?: string | null
    logic: PropertyValue[]
    /** The connection into this step, and what it records doing. */
    via: { type: string; detail?: string | null } | null
}

export interface DerivationData extends BlockScope {
    target: Entity
    /** When it has no flow of its own: what shows it, whose making is traced instead. */
    shownOn: Entity | null
    definition: LinkedEntity[]
    formula: PropertyValue[]
    /** From a source to it, most informative first; `gap`: steps left out of a long chain. */
    paths: Array<{ steps: Array<DerivationStep | { gap: number }> }>
    hasLogic: boolean
    sources: Entity[]
    notes: string[]
    trace: { urn: string; direction: 'upstream'; depth: number }
}

/** Matches counted by type, container or a property's value (`chart_counts`). */
export interface ChartData extends BlockScope {
    title: string
    groupBy: 'type' | 'container' | 'property'
    propertyKey?: string | null
    /** The largest groups, at most twelve. */
    series: Array<{ key: string; label: string; count: number }>
    /** What the groups shown don't cover; null when the total is a lower bound. */
    other?: number | null
    total: number
    totalExact: boolean
    resultRef?: string
    query?: BlockQuery
}

export type ImpactChange = 'drop' | 'rename' | 'type_change' | 'remove'

export interface ImpactOwner {
    owner: string
    property: string
    count: number
    assets: Entity[]
}

export interface ImpactPath {
    nodes: Entity[]
    edges: Array<{ type: string; detail?: string | null }>
}

export interface ImpactTiming {
    schedules: Array<{ job: Entity; schedule: string; human: string }>
    note?: string
}

export interface ImpactData extends BlockScope {
    direction: 'downstream' | 'upstream'
    target: Entity
    /** Null for a plain lineage trace: nothing is changing. */
    change: ImpactChange | null
    severity: 'high' | 'medium' | 'low'
    severityReasons?: string[]
    summary: string
    totals: { entities: number; exact: boolean; byType?: TypeCount[] }
    byContainer?: ContainerCount[]
    /** Downstream: the terminal consumers. Upstream: the original sources. */
    consumers?: Array<Entity & { hops?: number }>
    owners?: ImpactOwner[]
    paths?: ImpactPath[]
    timing?: ImpactTiming | null
    /** `fine`: physical lineage. `coarse`: rolled up from coarser links. */
    grain?: 'fine' | 'coarse'
    truncated?: boolean
    notes?: string[]
    trace?: { urn: string; direction: 'downstream' | 'upstream'; depth: number }
    resultRef?: string
    query?: BlockQuery
}

export interface QueryData extends BlockScope {
    language: 'search' | 'cypher'
    predicate?: Predicate | null
    cypher?: string | null
    explanation?: string
    assumptions?: string[]
    count?: number | null
    countExact?: boolean
    /** Cypher only. */
    guard?: { ok: true } | { ok: false; message: string } | null
}

export interface ViewSuggestion {
    id: string
    name: string
    description?: string | null
    workspaceName?: string | null
    dataSourceName?: string | null
    tags?: string[]
    reason?: string | null
    updatedAt?: string | null
}

export interface ViewsData {
    items: ViewSuggestion[]
}

export interface Citation {
    n: number
    title: string
    section?: string | null
    href?: string | null
    snippet?: string | null
    source: string
    trust: 'product' | 'external'
}

export interface CitationsData {
    items: Citation[]
}

export interface EntityData extends BlockScope {
    entity: Entity
    description?: string | null
    properties?: Array<{ key: string; value: unknown }>
    tags?: string[]
}

export interface NoticeData {
    tone: 'info' | 'warning'
    text: string
}

// ─── Clarify (§5) ─────────────────────────────────────────────────────────────

export interface ClarifyOption {
    id: string
    label: string
    description?: string | null
    count?: number | null
}

export interface Clarification {
    id: string
    question: string
    /** The business term it is about, when there is one. */
    concept?: string | null
    options: ClarifyOption[]
    allowRemember?: boolean
    allowOther?: boolean
    /** Stored ones say whether they were answered. */
    answered?: boolean
    /** The option chosen here, once answered in this session. */
    chosen?: string
}

// ─── Context brief (GET /context, and the `context` block) ────────────────────

/** What the page knows about itself; send what it knows. */
export interface ContextBriefParams {
    viewId?: string
    workspaceId?: string
    dataSourceId?: string
    pageKind?: AssistantPageKind
    pageId?: string
    pageTitle?: string
}

export interface BriefType {
    id: string
    name: string
    plural?: string | null
    description?: string | null
    /** 0 = top of the hierarchy. */
    level?: number | null
    /** Entities of this type in the view (catalogue). */
    inView?: number | null
    /** Entities of this type in the whole data source (introspection). */
    inSource?: number | null
    /** Type ids. */
    contains: string[]
    containedBy: string[]
    root: boolean
}

export interface BriefConnection {
    id: string
    name: string
    class: 'containment' | 'lineage' | 'other'
    category?: string | null
    description?: string | null
    /** Type ids. */
    from: string[]
    to: string[]
    /** Edges of this type in the data source. */
    count?: number | null
}

export interface BriefCaveat {
    code: string
    text: string
    action?: 'confirm_type' | null
}

/** What the assistant knows about the page — everything the person can read, never cut by policy. */
export interface ContextBrief {
    kind: AssistantPageKind | 'app'
    about: {
        name: string
        description?: string | null
        workspace?: string | null
        dataSource?: string | null
        semanticLayer?: string | null
        template?: string | null
        layout?: string | null
        tags?: string[]
        owner?: string | null
        updatedAt?: string | null
        dataUpdatedAt?: string | null
        visibility?: string | null
        viewId?: string | null
        workspaceId?: string | null
        dataSourceId?: string | null
    }
    scope?: {
        entityScope?: 'all' | 'curated' | null
        visibleTypes?: string[]
        maxDepth?: number | null
        roots?: number | null
    } | null
    /** In order. */
    layers?: Array<{ name: string; description?: string | null; types: string[] }>
    /** Ranked: in view, then level. */
    types?: BriefType[]
    /** Up to 3 root→leaf chains of type ids. */
    hierarchy?: { chains: string[][] }
    /** Ranked by count. */
    connections?: BriefConnection[]
    contents?: {
        entities?: number | null
        /** False while the catalogue is still being read. */
        complete: boolean
        properties: Array<{ key: string; count: number; coverage?: number | null; kinds: string[] }>
        propertiesNotShown: number
        tags: Array<{ tag: string; count: number }>
    } | null
    /** The property that says what kind of thing each entity is, on a generic schema. */
    typeProperty?: {
        status: 'suggested' | 'confirmed'
        on: string
        key: string
        values: Array<{ value: string; count: number }>
        alternatives?: Array<{ key: string; coverage: number; distinct: number }>
    } | null
    /** Which business parts the graph records (owners, checks, logic, timing, meaning). */
    records?: GraphRecords | null
    caveats: BriefCaveat[]
    notes: string[]
    /** Data source and Explorer pages: the view the answers read through. */
    seenThrough?: { viewId: string; name: string } | null
    /** Workspace page. */
    dataSources?: Array<{ id: string; name: string; semanticLayer?: string | null }>
    /** Semantic layer page. */
    usedBy?: Array<{ workspace: string; dataSource: string }>
    /** Doc page: its section headings. */
    headings?: string[]
}

export type Block =
    | { id: string; type: 'results'; data: ResultsData }
    | { id: string; type: 'chart'; data: ChartData }
    | { id: string; type: 'impact'; data: ImpactData }
    | { id: string; type: 'query'; data: QueryData }
    | { id: string; type: 'views'; data: ViewsData }
    | { id: string; type: 'citations'; data: CitationsData }
    | { id: string; type: 'entity'; data: EntityData }
    | { id: string; type: 'notice'; data: NoticeData }
    | { id: string; type: 'clarify'; data: Clarification }
    | { id: string; type: 'context'; data: ContextBrief }
    | { id: string; type: 'overview'; data: OverviewData }
    | { id: string; type: 'profile'; data: ProfileData }
    | { id: string; type: 'derivation'; data: DerivationData }

// ─── Conversations (§3) ───────────────────────────────────────────────────────

export interface ConversationSummary {
    id: string
    title: string
    persona: AssistantPersona
    workspaceId?: string | null
    viewId?: string | null
    updatedAt: string
    messageCount: number
}

export interface StoredMessage {
    id: string
    role: 'user' | 'assistant'
    content: string
    blocks?: Block[]
    steps?: Step[]
    followups?: string[]
    actions?: AssistantAction[]
    /** `stopped`: the person stopped it; `interrupted`: the service making it went away. */
    status?: 'ok' | 'clarify' | 'error' | 'stopped' | 'interrupted'
    feedback?: -1 | 1 | null
    createdAt?: string
}

export interface Conversation {
    id: string
    title: string
    persona: AssistantPersona
    messages: StoredMessage[]
    /** An answer still being made — follow it with `aiService.followTurn`. */
    runningTurnId?: string | null
}

// ─── Query drafting (§7) ──────────────────────────────────────────────────────

export interface DraftRequest {
    context: BlockScope
    question: string
    mode: 'search' | 'cypher'
    currentPredicate?: Predicate
    /** Answers to the draft's clarifications, by clarification id. */
    choices?: Record<string, string>
}

export interface DraftResponse {
    mode: 'search' | 'cypher'
    predicate: Predicate | null
    cypher: string | null
    explanation: string
    assumptions: string[]
    count?: number | null
    countExact?: boolean
    clarification: Clarification | null
    guard: { ok: true } | { ok: false; message: string } | null
}

// ─── Concepts (§8) ────────────────────────────────────────────────────────────

export interface Concept {
    id: string
    concept: string
    label: string
    scope: 'personal' | 'workspace'
    predicate: Predicate
    uses: number
    updatedAt: string
}

/** A question kept on a view for everyone who can read it; each reader's answer is their own. */
export interface SavedQuestion {
    id: string
    question: string
    createdBy: string
    createdByName?: string | null
    createdAt: string
    /** The person who saved it, or someone who can edit the view. */
    canRemove: boolean
}

/** What depends on an entity (or where it comes from), as the person last saw it. */
export interface ImpactWatch {
    id: string
    viewId: string
    urn: string
    name: string
    direction: 'downstream' | 'upstream'
    total?: number | null
    exact?: boolean | null
    /** What the last change added and removed. */
    changes?: {
        added: Array<{ urn: string; name: string; type?: string }>
        removed: Array<{ urn: string; name: string; type?: string }>
        totalBefore?: number | null
        totalAfter?: number | null
    } | null
    /** Changed since the person last looked. */
    changed: boolean
    /** Why the last check could not run. */
    error?: string | null
    lastCheckedAt: string
    changedAt?: string | null
}
