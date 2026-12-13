import type { ComponentProps } from 'react'
import { Children, isValidElement, useState } from 'react'
import type { Components } from 'react-markdown'
import { Link as RouterLink } from 'react-router-dom'
import { Hash, Info, Lightbulb, AlertCircle, AlertTriangle, Check, Copy, ClipboardCheck, LifeBuoy, ShieldCheck, type LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import { MermaidBlock } from './MermaidBlock'
import { ZoomableImage } from './reading/ZoomableImage'
import { LineageTraceDemo } from '../guide/demo/LineageTraceDemo'
import { MarkdownTourButton } from './MarkdownTourButton'

// Map the actual filenames from docs/ to route slugs. Adding a new doc to
// docsConfig.ts? Add its filename here too, or its relative .md links from
// other docs will fall through to the "external link" branch below instead
// of routing in-SPA.
export const filenameMap: Record<string, string> = {
  'OVERVIEW.md': 'overview',
  'SETUP.md': 'setup',
  'ARCHITECTURE.md': 'architecture',
  'DECISIONS.md': 'decisions',
  'CHANGELOG.md': 'changelog',
  'BACKEND.md': 'backend',
  'FRONTEND.md': 'frontend',
  'DATA_ARCHITECTURE.md': 'data-architecture',
  'API_FEATURES.md': 'api-features',
  'SIGNUP_USER_SERVICE_PLAN.md': 'signup-service',
  'architecture-when-scaling.md': 'scaling-architecture',
  'AGGREGATION_PIPELINE.md': 'aggregation-pipeline',
  'local-integration-testing.md': 'integration-testing',
  'VERSIONING_E2E.md': 'versioning-e2e',
  '01-overview-and-architecture.md': 'versioning-overview',
  '06-api-reference.md': 'versioning-api-reference',
  'README-index.md': 'versioning-deep-dives',
  'RBAC.md': 'rbac',
  'SSO.md': 'sso',
  'MULTI_ENVIRONMENT_SESSIONS.md': 'multi-environment-sessions',
  'SSO_INTEGRATION.md': 'sso-integration',
  'DEPLOYMENT.md': 'deployment',
  'MIGRATIONS.md': 'migrations',
  'FALKORDB_DEPLOYMENT.md': 'falkordb-deployment',
  'CONCURRENCY_TUNING.md': 'concurrency-tuning',
  'SCALING_CONCURRENT_USERS.md': 'scaling-concurrent-users',
  'FALKORDB_DR_RUNBOOK.md': 'falkordb-dr',
  'INFRASTRUCTURE_LAUNCH_SCALE.md': 'infra-launch-scale',
  'INFRASTRUCTURE_SCALING_250M.md': 'infra-scaling-250m',
  'CONTRIBUTING.md': 'contributing',
  'TESTING_AND_CI.md': 'testing-and-ci',
  'CONFIGURATION.md': 'configuration',
  'SECURITY_OVERVIEW.md': 'security-overview',
  'NATIVE_QUERIES.md': 'native-queries',
  'SSO_BACKCHANNEL_CONTRACT.md': 'sso-backchannel-contract',
  'INTEGRATION_QUICKSTART.md': 'integration-quickstart',
  'API_GUIDE.md': 'api-guide',
  'CONNECTOR_GUIDE.md': 'connector-guide',
  'IMPORT_EXPORT_API.md': 'import-export-api',
  'IMPORT_FROM_YOUR_SERVICE.md': 'import-from-your-service',
  'KEY_MANAGEMENT_API.md': 'key-management-api',
  'GRAPH_METADATA_API.md': 'graph-metadata-api',
  'ONBOARDING_A_SOURCE.md': 'onboarding-a-source',
  'KUBERNETES.md': 'kubernetes',
  'OBSERVABILITY.md': 'observability',
  'RUNBOOKS.md': 'runbooks',
  'UPGRADE_2026-09-10_graph-availability.md': 'upgrade-2026-09-10',
  'PROPERTY_STORAGE.md': 'property-storage',
  'TOP_LEVEL_NODES_PERFORMANCE.md': 'top-level-nodes-performance',
  // Registered docs that live outside docs/, keyed by their repository path
  'backend/app/db/DOMAIN_OWNERSHIP.md': 'domain-ownership',
  'deploy/k8s/overlays/production-cluster/README.md': 'kubernetes-cluster-overlay',
  // Platform Services (subfolder; keys path-qualified to avoid basename clashes)
  'services/OVERVIEW.md': 'services-overview',
  'services/INSIGHTS.md': 'services-insights',
  'services/SEARCH.md': 'services-search',
  'services/AI.md': 'services-ai',
  'services/CONTEXT_ENGINE.md': 'services-context-engine',
  'services/ASSIGNMENTS.md': 'services-assignments',
  'INSIGHTS.md': 'services-insights',
  'SEARCH.md': 'services-search',
  'AI.md': 'services-ai',
  'CONTEXT_ENGINE.md': 'services-context-engine',
  'ASSIGNMENTS.md': 'services-assignments',
  // Feature docs (subfolder; the two link each other by basename)
  'features/aggregation-reconciliation.md': 'feature-aggregation-reconciliation',
  'features/external-change-notification.md': 'feature-external-change-notification',
  'features/view-portability.md': 'feature-view-portability',
  'features/search-and-rules-reference.md': 'feature-search-and-rules-reference',
  'features/feature-flags.md': 'feature-flags-lifecycle',
  'aggregation-reconciliation.md': 'feature-aggregation-reconciliation',
  'external-change-notification.md': 'feature-external-change-notification',
  // Versioning suite (subfolder; the chapters link each other by basename and
  // other docs link them by path). Only docs/versioning/ links a bare README.md.
  'versioning/README.md': 'versioning-guide',
  'versioning/README-index.md': 'versioning-deep-dives',
  'versioning/01-overview-and-architecture.md': 'versioning-overview',
  'versioning/02-data-model.md': 'versioning-data-model',
  'versioning/03-branching-commits-merge.md': 'versioning-branching-and-merge',
  'versioning/04-projection-and-cache.md': 'versioning-projection-and-cache',
  'versioning/05-ontology-governance.md': 'versioning-ontology-governance',
  'versioning/06-api-reference.md': 'versioning-api-reference',
  'versioning/07-frontend-integration.md': 'versioning-frontend-integration',
  'versioning/08-import-export.md': 'versioning-import-export',
  'versioning/09-scale-limits-and-roadmap.md': 'versioning-scale-and-roadmap',
  'versioning/10-authoritative-sources-datahub-openmetadata.md': 'versioning-authoritative-sources',
  'versioning/11-resync-at-any-scale.md': 'versioning-resync-at-any-scale',
  'versioning/12-streaming-ingestion.md': 'versioning-streaming-ingestion',
  'versioning/13-access-and-review.md': 'versioning-access-and-review',
  'versioning/14-graph-lifecycle-v2.md': 'versioning-graph-lifecycle-v2',
  'versioning/15-shared-contracts.md': 'versioning-shared-contracts',
  'versioning/16-go-live-stages-1-2.md': 'versioning-go-live-stages-1-2',
  'versioning/17-forks-and-residency.md': 'versioning-forks-and-residency',
  'versioning/18-identity.md': 'versioning-identity',
  'versioning/19-change-streams.md': 'versioning-change-streams',
  'versioning/20-parallel-relationships.md': 'versioning-parallel-relationships',
  'README.md': 'versioning-guide',
  '02-data-model.md': 'versioning-data-model',
  '03-branching-commits-merge.md': 'versioning-branching-and-merge',
  '04-projection-and-cache.md': 'versioning-projection-and-cache',
  '05-ontology-governance.md': 'versioning-ontology-governance',
  '07-frontend-integration.md': 'versioning-frontend-integration',
  '08-import-export.md': 'versioning-import-export',
  '09-scale-limits-and-roadmap.md': 'versioning-scale-and-roadmap',
  '10-authoritative-sources-datahub-openmetadata.md': 'versioning-authoritative-sources',
  '11-resync-at-any-scale.md': 'versioning-resync-at-any-scale',
  '12-streaming-ingestion.md': 'versioning-streaming-ingestion',
  '18-identity.md': 'versioning-identity',
  '19-change-streams.md': 'versioning-change-streams',
  '20-parallel-relationships.md': 'versioning-parallel-relationships',
  '13-access-and-review.md': 'versioning-access-and-review',
  '14-graph-lifecycle-v2.md': 'versioning-graph-lifecycle-v2',
  '15-shared-contracts.md': 'versioning-shared-contracts',
  '16-go-live-stages-1-2.md': 'versioning-go-live-stages-1-2',
  '17-forks-and-residency.md': 'versioning-forks-and-residency',
  'VERSIONING_DRAFTS_LINEAGE_AND_MERGE.md': 'versioning-drafts-and-merge',
}

// ── Callouts ────────────────────────────────────────────────────────
// A blockquote whose first line begins with a recognised label renders as
// an accented callout box. Authors write either GitHub-alert syntax
// (`> [!NOTE]`) or a bold label (`> **Note:** …`); anything else stays a
// plain blockquote. One place, so docs and guide share the treatment.

const CALLOUTS: Record<string, { icon: LucideIcon; box: string; icon_cls: string }> = {
  note: { icon: Info, box: 'border-sky-500/30 bg-sky-500/[0.06]', icon_cls: 'text-sky-500' },
  tip: { icon: Lightbulb, box: 'border-emerald-500/30 bg-emerald-500/[0.06]', icon_cls: 'text-emerald-500' },
  important: { icon: AlertCircle, box: 'border-violet-500/30 bg-violet-500/[0.06]', icon_cls: 'text-violet-500' },
  warning: { icon: AlertTriangle, box: 'border-amber-500/30 bg-amber-500/[0.08]', icon_cls: 'text-amber-500' },
  caution: { icon: AlertTriangle, box: 'border-red-500/30 bg-red-500/[0.06]', icon_cls: 'text-red-500' },
  // The guide's own bold labels: what to have ready before a task, what to do
  // when the screen doesn't match the steps, and what only administrators need.
  prerequisites: { icon: ClipboardCheck, box: 'border-indigo-500/30 bg-indigo-500/[0.06]', icon_cls: 'text-indigo-500' },
  fallback: { icon: LifeBuoy, box: 'border-orange-500/30 bg-orange-500/[0.06]', icon_cls: 'text-orange-500' },
  admins: { icon: ShieldCheck, box: 'border-teal-500/30 bg-teal-500/[0.06]', icon_cls: 'text-teal-500' },
}

/** Bold labels (`> **Before you start:** …`) that open one of the guide's callouts. */
const LABELLED_CALLOUTS: Array<[RegExp, keyof typeof CALLOUTS]> = [
  [/^before you start:$/i, 'prerequisites'],
  [/^if\b.+:$/i, 'fallback'],
  [/^admins:$/i, 'admins'],
]

/** Recursively pull the plain text out of react-markdown children. */
function nodeText(node: React.ReactNode): string {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(nodeText).join('')
  if (isValidElement(node)) {
    return nodeText((node.props as { children?: React.ReactNode }).children)
  }
  return ''
}

/** The text of a bold label opening the blockquote's first paragraph, if any. */
function leadingBoldLabel(children: React.ReactNode): string | null {
  const first = Children.toArray(children).find(isValidElement)
  if (!first) return null
  const lead = Children.toArray((first.props as { children?: React.ReactNode }).children)[0]
  return isValidElement(lead) && lead.type === 'strong' ? nodeText(lead).trim() : null
}

/** Detect a leading callout label, tolerant of `[!NOTE]` or `**Note:**`. */
function calloutKind(children: React.ReactNode): keyof typeof CALLOUTS | null {
  const text = nodeText(children).trimStart()
  const m = /^\[!(\w+)\]|^(note|tip|important|warning|caution)\b\s*:/i.exec(text)
  const raw = (m?.[1] ?? m?.[2] ?? '').toLowerCase()
  if (raw in CALLOUTS) return raw as keyof typeof CALLOUTS
  const label = leadingBoldLabel(children)
  return label ? LABELLED_CALLOUTS.find(([re]) => re.test(label))?.[1] ?? null : null
}

/**
 * Route a relative markdown link to its in-app doc. The path is read the way
 * it resolves in the repository — leading `./` and `../` segments, and the
 * `docs/` prefix that root-level docs such as CHANGELOG.md write, are dropped
 * before the lookup — and an `#anchor` is kept, so one relative link works
 * both on disk and in this reader. Anything else comes back unchanged.
 */
export function rewriteDocLink(href: string): string {
  const hashAt = href.indexOf('#')
  const path = hashAt === -1 ? href : href.slice(0, hashAt)
  const key = path.replace(/^(?:\.\.?\/)+/, '').replace(/^docs\//, '')
  if (key.endsWith('.md')) {
    const slug = filenameMap[key]
    if (slug) return `/docs/${slug}${hashAt === -1 ? '' : href.slice(hashAt)}`
  }
  return href
}

/** The hash affordance on a heading — clicking copies a deep link to it. */
function CopyAnchor({ id }: { id: string }) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    const url = `${window.location.origin}${window.location.pathname}#${id}`
    void navigator.clipboard?.writeText(url).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    })
    window.history.replaceState(null, '', `#${id}`)
  }
  return (
    <button
      type="button"
      onClick={copy}
      aria-label="Copy link to this section"
      title="Copy link to this section"
      className="heading-anchor"
    >
      {copied ? (
        <Check className="w-4 h-4 inline text-emerald-500" />
      ) : (
        <Hash className="w-4 h-4 inline" />
      )}
    </button>
  )
}

/** Copy-to-clipboard control overlaid on a fenced code block. */
function CodeCopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      aria-label="Copy code"
      onClick={() =>
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true)
          window.setTimeout(() => setCopied(false), 1500)
        })
      }
      className="absolute right-2 top-2 z-10 flex items-center gap-1 rounded-lg border border-glass-border bg-canvas-elevated/80 px-2 py-1 text-[11px] text-ink-muted backdrop-blur-sm transition-opacity hover:text-ink [@media(hover:hover)]:opacity-0 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40 group-hover:opacity-100"
    >
      {copied ? (
        <>
          <Check className="w-3.5 h-3.5 text-emerald-500" /> Copied
        </>
      ) : (
        <>
          <Copy className="w-3.5 h-3.5" /> Copy
        </>
      )}
    </button>
  )
}

function HeadingWithAnchor({
  level,
  id,
  children,
}: {
  level: number
  id?: string
  children: React.ReactNode
}) {
  const content = (
    <>
      {children}
      {id && <CopyAnchor id={id} />}
    </>
  )

  switch (level) {
    case 1: return <h1 id={id}>{content}</h1>
    case 2: return <h2 id={id}>{content}</h2>
    case 3: return <h3 id={id}>{content}</h3>
    case 4: return <h4 id={id}>{content}</h4>
    case 5: return <h5 id={id}>{content}</h5>
    default: return <h6 id={id}>{content}</h6>
  }
}

/**
 * Extract the language and text from a <pre><code class="language-X">...</code></pre>
 * structure that react-markdown produces for fenced code blocks.
 */
function extractCodeFromPre(children: React.ReactNode): { lang: string | null; text: string } | null {
  const child = Children.toArray(children)[0]
  if (!isValidElement(child)) return null
  const props = child.props as { className?: string; children?: React.ReactNode }
  const match = /language-([\w-]+)/.exec(props.className || '')
  return {
    lang: match?.[1] ?? null,
    text: String(props.children ?? '').replace(/\n$/, ''),
  }
}

/**
 * A fenced code block with a copy button, and nothing else.
 *
 * Factored out so the user-content map below can reuse the ordinary
 * rendering without inheriting the widget escapes above it.
 */
function PlainCodeBlock({ children, ...props }: ComponentProps<'pre'>) {
  const info = extractCodeFromPre(children)
  return (
    <div className="group relative">
      {info?.text ? <CodeCopyButton text={info.text} /> : null}
      <pre {...props}>{children}</pre>
    </div>
  )
}

export const markdownComponents: Components = {
  h1: ({ children, id }) => <HeadingWithAnchor level={1} id={id}>{children}</HeadingWithAnchor>,
  h2: ({ children, id }) => <HeadingWithAnchor level={2} id={id}>{children}</HeadingWithAnchor>,
  h3: ({ children, id }) => <HeadingWithAnchor level={3} id={id}>{children}</HeadingWithAnchor>,
  h4: ({ children, id }) => <HeadingWithAnchor level={4} id={id}>{children}</HeadingWithAnchor>,
  h5: ({ children, id }) => <HeadingWithAnchor level={5} id={id}>{children}</HeadingWithAnchor>,
  h6: ({ children, id }) => <HeadingWithAnchor level={6} id={id}>{children}</HeadingWithAnchor>,

  // Intercept <pre> to detect mermaid blocks (avoids nesting <div> inside <pre>)
  // and to overlay a copy-to-clipboard control on ordinary code blocks.
  // `node` is react-markdown's syntax-tree node: not an attribute for the DOM.
  pre: ({ node: _node, children, ...props }) => {
    const info = extractCodeFromPre(children)
    if (info?.lang === 'mermaid') {
      return <MermaidBlock code={info.text} />
    }
    // Interactive "trace lineage" demo — the fenced block body is ignored;
    // the widget is fully self-contained.
    if (info?.lang === 'lineage-demo') {
      return <LineageTraceDemo />
    }
    // ```tour-<id>``` embeds a "Take the tour" CTA. The id rides in the fence
    // language (not the body) so highlighting never garbles it.
    if (info?.lang?.startsWith('tour-')) {
      return <MarkdownTourButton tourId={info.lang.slice('tour-'.length)} />
    }
    return <PlainCodeBlock {...props}>{children}</PlainCodeBlock>
  },

  // Tables: scrollable wrapper
  table: ({ node: _node, children, ...props }) => (
    <div className="overflow-x-auto my-4 rounded-xl border border-glass-border">
      <table {...props}>{children}</table>
    </div>
  ),

  // Blockquotes: render a labelled callout box, else a plain quote
  blockquote: ({ children }) => {
    const kind = calloutKind(children)
    if (!kind) return <blockquote>{children}</blockquote>
    const { icon: Icon, box, icon_cls } = CALLOUTS[kind]
    return (
      <div
        className={cn(
          'my-4 flex gap-3 rounded-xl border px-4 py-3',
          '[&>p]:m-0 [&>p+p]:mt-2 [&_code]:text-[0.85em]',
          box,
        )}
        role="note"
      >
        <Icon className={cn('w-5 h-5 shrink-0 mt-0.5', icon_cls)} aria-hidden />
        <div className="min-w-0 flex-1 text-sm leading-relaxed">{children}</div>
      </div>
    )
  },

  // Links: rewrite .md links to SPA routes
  a: ({ node: _node, href, children, ...props }) => {
    if (!href) return <a {...props}>{children}</a>

    const rewritten = rewriteDocLink(href)

    if (/^\/(docs|guide)(\/|#|$)/.test(rewritten)) {
      return (
        <RouterLink to={rewritten} {...props}>
          {children}
        </RouterLink>
      )
    }

    if (rewritten.startsWith('#')) {
      return <a href={rewritten} {...props}>{children}</a>
    }

    return (
      <a href={href} target="_blank" rel="noopener noreferrer" {...props}>
        {children}
      </a>
    )
  },

  // Images: framed, with click-to-zoom
  img: ({ src, alt }) => (
    <ZoomableImage src={typeof src === 'string' ? src : undefined} alt={alt} />
  ),
}

/**
 * The docs map, minus the fenced-block widgets, for USER-AUTHORED text.
 *
 * `markdownComponents` turns three fence languages into interactive
 * widgets: ```mermaid renders a diagram, ```lineage-demo mounts the
 * trace demo, and ```tour-<id> mounts a tour button. Those are docs
 * affordances, and the markdown they were written for is imported at
 * build time from this repository.
 *
 * Property values are not that. They are written by users, and pointing
 * the docs map at them has two problems that happen to share a fix:
 *
 *   * `MermaidBlock` runs mermaid at `securityLevel: 'loose'` and
 *     injects the result with `dangerouslySetInnerHTML`. Mermaid does
 *     no sanitising at that level and node labels accept raw HTML, so
 *     the fence body becomes a script-execution primitive. Sanitising
 *     the output was tried and rejected: DOMPurify strips the
 *     `foreignObject` HTML labels that around fifty shipped diagrams
 *     rely on, so it would have blanked the docs to protect a surface
 *     that should not have had the widget in the first place.
 *   * The preview was lying. A saved property value is rendered by
 *     `InlineMarkdown` (see `panels/property/valueWidgets.tsx`), whose
 *     `liteBlock` map has none of these widgets — so a mermaid fence
 *     previewed as a diagram and then displayed to every reader as a
 *     plain code block.
 *
 * Dropping them fixes both: nothing user-authored reaches the widgets,
 * and the preview now shows what readers will actually see.
 */
export const userContentMarkdownComponents: Components = {
  ...markdownComponents,
  pre: PlainCodeBlock,
}
