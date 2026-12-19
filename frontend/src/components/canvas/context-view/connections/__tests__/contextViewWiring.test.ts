/**
 * The Connections panel's wiring into the Context View canvas.
 *
 * This class of wiring cannot be reached in jsdom without mounting the whole
 * 5k-line canvas, so it is pinned at the source level — the same idiom as
 * `noBackdropFilterInScrollers.test.ts`. Three tight assertions guard the
 * three things a future edit could silently undo: that the panel is what is
 * mounted, that it still lives inside the band-reserving wrapper (or the
 * bottom row of every column slides under it), and that its highlight goes
 * to the overlay ONLY — routing it to the columns as well would dim every
 * card on the board, because the panel carries no node set.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const source = readFileSync(resolve(__dirname, '../../ContextViewCanvas.tsx'), 'utf8')
// The canvas's data banners, which the Graph board shows too.
const banners = readFileSync(resolve(__dirname, '../../CanvasDataBanners.tsx'), 'utf8')

describe('the Connections panel is wired into the Context View', () => {
  it('the Context View mounts ConnectionsPanel and no longer mounts EdgeLegend', () => {
    expect(source).toContain('<ConnectionsPanel')
    expect(source).not.toMatch(/<EdgeLegend/)
    expect(source).not.toMatch(/from '\.\.\/EdgeLegend'/)
  })

  it('the panel stays inside the band-reserving wrapper', () => {
    expect(source).toContain(
      "useBandReservation(edgeLegendRef, '--edge-legend-height', measureLegendHeader)"
    )
    const wrapperStart = source.indexOf('ref={edgeLegendRef}')
    expect(wrapperStart).toBeGreaterThan(-1)
    const wrapperBlock = source.slice(wrapperStart, source.indexOf('</div>', wrapperStart))
    expect(wrapperBlock).toContain('<ConnectionsPanel')
  })

  it('the panel is keyed by view, and its type resolver hands over a description', () => {
    // A pinned highlight or an opened panel must not survive a view switch.
    expect(source).toContain('key={connectionsViewId}')
    // getEdgeTypeDefinition fabricates prose when the ontology has none; the
    // resolver overrides it so the panel prints the schema's words or none.
    // The RULE, not its formatting: the schema's own description, and an
    // empty string — never a sentence nobody wrote — when it has none.
    expect(source).toMatch(
      /getEdgeTypeFromSchema\([^)]*\)\?\.description\s*\|\|\s*''/
    )
  })

  it('the adaptive budget culls by how many lines a line REPLACES, not by its weight', () => {
    // The budget rations room on the board, so it must rank on `bundleSize` —
    // the number of lines this one line stands in for. `edgeCount` is the
    // WEIGHT that bundle carries, and the two diverge on a roll-up: a
    // "Combined flow" can speak for thousands of table-level flows while
    // occupying exactly one line. Ranking on weight let such a roll-up outrank
    // and therefore EVICT the raw edges a user had just expanded a container to
    // see — lineage disappearing at the moment they asked for more of it.
    // `edgeCount` stays the weight everywhere it is read for display. The
    // ranking lives in lineDensity.ts, shared with the overlay's hover budget.
    const density = readFileSync(resolve(__dirname, '../../lineDensity.ts'), 'utf8')
    expect(density).toMatch(
      /\(b\.bundleSize \?\? b\.edgeCount \?\? 1\) - \(a\.bundleSize \?\? a\.edgeCount \?\? 1\)/
    )
    expect(source).toContain("import { bySignificance } from './lineDensity'")
    expect(source).toMatch(/\.sort\(bySignificance\)\.slice\(0, autoStubThreshold\)/)
  })

  it('the budget, the hubs, the ribbons and the panel read one list of drawable lines', () => {
    // A line that stands aside for its children's finer ones draws only
    // while one of its ends is hovered. Counted in a budget, it took a slot
    // it never filled; listed in the panel, it was a flow nobody could see.
    expect(source).toMatch(/drawableLineageEdges = useMemo\(\s*\(\) => visibleLineageEdges\.filter\(e => !e\.isDelegated\)/)
    expect(source).toMatch(/\[\.\.\.drawableLineageEdges\]\.sort\(bySignificance\)/)
    expect(source).toMatch(/aggregateFlowRibbons\(\s*drawableLineageEdges,/)
    expect(source).toMatch(/for \(const e of drawableLineageEdges\) \{/)
    // The panel lists every drawable line, not the budgeted subset the
    // overlay is handed — in On Hover that subset is empty until a hover.
    expect(source).toContain('buildConnectionModel(drawableLineageEdges)')
    expect(source).not.toContain('buildConnectionModel(effectiveLineageEdges)')
    // The hover pool keeps everything: hovering an end brings a delegated
    // line back — except in On Click, where a hover draws nothing at all.
    expect(source).toContain("hoverPool={isStubsMode && !overlay.active && lineageRenderMode !== 'click' ? visibleLineageEdges : undefined}")
  })

  it('the panel and search highlights reach the overlay only — cards keep their own highlight', () => {
    expect(source).toContain(
      'isHighlightActive={connectionHighlight !== null || isHighlightActive || searchLit}'
    )
    expect(source).toMatch(/isHighlightActive=\{isHighlightActive\}/)
  })
})

/**
 * The canvas's own copy, held to the same rule the panel is.
 *
 * The discriminator is the SOURCE of each number, not the word that happens
 * to be next to it:
 *   - `aggregatedEdges` are AGGREGATED lineage rollups → flows;
 *   - `useCanvasStore.edges` is the RAW fetch, the very set `lineageEdges`
 *     filters `isContainmentEdge` out of, so it carries structural edges →
 *     the covering word, "relationships", and never "flow";
 *   - the frame pill counts distinct neighbour NODE IDS → entities, which
 *     is neither.
 */
describe('the Context View canvas names the kind of thing it is counting', () => {
  it('summarising rollups is about flows — that stream is lineage-only', () => {
    expect(source).toContain("'Summarising flows…'")
    expect(source).not.toContain("'Summarising connections…'")
  })

  it('the raw edge fetch says "relationships" — it carries structural edges too', () => {
    expect(source).toContain("'Loading relationships…'")
    expect(banners).toContain('Some relationships could not be loaded')
    expect(banners).toContain('Showing the largest relationships')
    for (const src of [source, banners]) {
      expect(src).not.toContain("'Loading connections…'")
      expect(src).not.toContain('Some connections could not be loaded')
      expect(src).not.toContain('Showing the largest connections')
    }
  })

  it('a raw-edge count is never called a flow', () => {
    // The one place the hard boundary could be crossed by accident: these
    // banners sit beside lineage copy and read as if they belonged to it.
    for (const src of [source, banners]) {
      expect(src).not.toContain('Loading flows…')
      expect(src).not.toContain('Some flows could not be loaded')
    }
  })

  it('the frame pill counts entities, because that is what it counts', () => {
    // `framePill.neighborIds` is a Set of node ids and `framedContext.count`
    // is its size — distinct entities, not relationships of any kind.
    expect(source).toMatch(/entit\{framePill\.offCount === 1 \? 'y' : 'ies'\}/)
    expect(source).toMatch(/entit\{framedContext\.count === 1 \? 'y' : 'ies'\}/)
    expect(source).not.toMatch(/connection\{framePill\.offCount/)
    expect(source).not.toMatch(/connection\{framedContext\.count/)
  })
})

/**
 * The edge banner reports a failed EDGE read, so its Retry refetches edges.
 * It used to re-run the whole view (every node batch, every anchored page,
 * /edges/between over everything) and drop every canvas's cached roll-ups,
 * on every mounted canvas, whatever had failed. For the roll-ups it asks
 * again about the rows still missing, not the whole V × V set.
 */
describe('the edge banner\'s Retry fetches the edges, not the whole view', () => {
  it('refetches the edges, and the missing roll-ups only when those are what failed', () => {
    const start = banners.indexOf('Some relationships could not be loaded')
    expect(start).toBeGreaterThan(-1)
    const block = banners.slice(start, banners.indexOf('</button>', start))
    expect(block).toContain('retryEdges()')
    expect(block).toMatch(/if \(aggregationError\) void retryAggregated\(\)/)
    expect(block).not.toContain('retryHydration()')
    expect(block).not.toContain('invalidateAggregatedEdges()')
    expect(block).not.toContain('invalidateAggregatedEdgesForScope(')
  })
})
