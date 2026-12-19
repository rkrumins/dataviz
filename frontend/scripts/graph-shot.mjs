/**
 * Drive the new Graph canvas through the real browser and hold it to its promises: the REAL
 * `GraphExplorerCanvas` (graph-harness.html, src/harness/graphHarness.tsx) over a generated
 * enterprise of millions of entities.
 *
 *   node scripts/graph-shot.mjs [fixture[:dark][:business][:minimal|compact|spacious] ...]
 *
 *   top       the top level only
 *   deep      a domain opened seven levels deep — with REAL pointer presses that wander a pixel
 *             (a scripted .click() would hide the bug where a chevron press became a drag)
 *   zoom      after `deep`: a zoom sweep 0.1 → 2 → 0.1 moves nothing and opens/closes nothing
 *   huge      a container of 1,200 tables: a window of 12, a "+N more" tile, Show more
 *   islands-deep  `deep` with one application per system: the system holding only the opened
 *             application merges into its island (one tab names both), and at most two levels are
 *             ever tinted — the rest are sections
 *   flow      Flow: a domain and a system opened, their cards laid out by lineage — every line
 *             reads left to right, each container's cards stay together in a column, and each card
 *             names where it sits
 *   flow-columns  `columns` in Flow: column-to-column lines between two tables, left to right
 *   dive      the board's default (lines at rest): six levels opened one by one — after each, its
 *             lineage is drawn without hovering and reaches the new level; links (the estate's other
 *             relationship types) are drawn in their own style
 *   dive:tree `dive` in the Tree: lines that run back or between lanes take the gaps between lanes
 *   links     the links on an opened domain: their type's style, and the legend hides and restores them
 *   tree      `deep`, in the Tree (an org chart): one branch to every card in a row, each open card
 *             centred over what hangs below it, every card in its depth's lane, decks for the rest
 *   business  `deep` in the Business view
 *   lines     the top level's roll-up lineage (Adaptive): every line reads left to right
 *   system    a domain opened: its systems ordered by their lineage, their lines out of it
 *   columns   two tables a flow joins, opened: lines from column to column
 *   hover     On hover (the default): no lines at rest; pointing at a domain draws its lines in
 *             one notification and changes only the cards it lights
 *   focus     focus inside a domain, then a system: breadcrumbs, the board re-rooted, and lineage
 *             leaving it as chips at the board's edge — one of which goes back out to its entity
 *   arrange   drag a card by hand: it stays where it was let go, nothing overlaps, a reload brings
 *             it back there, and Tidy up puts it back in line
 *   restore   open a path, reload: the board comes back as it was, what was open loaded again
 *   where     three levels open and a container selected: the trail at the top names where it sits,
 *             and the islands (and the section) around it light; pointing at a step of the trail
 *             lights that island; pointing at another card notifies the board once
 *   where:tree  `where` in the Tree: its route down from the top is lit, and a step lights the
 *             lines of what hangs below it
 *   where:flow  `where` in Flow: its path chip names it lit; pointing at a container on a chip lights
 *             that container's cards in every column
 *   types     the structure's Types tab: every type with its count; Tables opened, a page of them
 *             from the server, one found by name and gone to on the board
 *   search    type a table's name in the toolbar's box: closed containers holding matches say how
 *             many, the rest steps back; the box's top match goes there, however deep (its path
 *             alone); the results open beside the board (⌘⇧F)
 *   reveal    go to the 40th table of a container of 1,200 no page has loaded (as the drawer's
 *             Locate does): the board opens the way, draws its path alone (the table kept beside
 *             the window) and centres on it
 *   morph     with motion on: switching Islands → Tree → Flow → Islands glides the cards there (most
 *             of them under way at 60 and 150 ms), the selected card holding still on screen
 *   overview  every domain open a level, zoomed out past 20%: the board read by its blocks — one per
 *             domain (Islands), per level (`:tree`), per column (`:flow`), each saying what it holds,
 *             their labels never over each other — and a click flies into one
 *   navigator the structure beside the board: its chevrons open the board level after level, a click
 *             (and Home, ↓, Enter) selects and goes there, pointing at a row lights it on the board,
 *             its in-view bars follow a pan, and a search keeps what matches and what holds it
 *   trace     a column selected and traced (T): its lineage in hop columns — what feeds it on the
 *             left, what it feeds on the right — with the trace's dock at the foot; Esc gives the
 *             board back as it was, its camera too
 *   edit      in a draft (as every fixture below): in Finance a system renamed, one added and one
 *             deleted; in Sales two changes already saved on the draft; in Marketing one renamed,
 *             then the domain closed — each card marked new, edited or deleted (dashed while staged,
 *             solid once saved), the deleted one's name struck through, Marketing saying it changed
 *             inside
 *   grip      a system taken by its grip and held over another domain: the chip under the pointer
 *             says what the drop would do and the domain is ringed; let go, it moves inside
 *   connect   a link drawn from a system's handle onto a system of another domain: two relationship
 *             types fit, so the picker asks which; the link is staged and its line drawn marked new
 *   review    a rename and a new system, then Review & Save: the panel lists both over the board
 *   rules     the view's display rules: a domain tinted, one framed dashed, chips naming them, lines
 *             styled by a relationship rule; then a path opened to a column — the system, the
 *             section, the table and its rows in their rules' looks
 *   status    the status chrome: a banner in the stack above the board (the roll-ups came back short
 *             under the store's memory limit), pushing the board down; the connect pill and the
 *             selection's trail in the stack's activity lane; the tab's memory, Data loads (a
 *             deletion's notice) and the map down the dock at the bottom right
 *   empty     a blank model with nothing in it: its "Start building"; `empty:failed`, the same load
 *             failed — the board says nothing of being empty (that is the router's to tell)
 *   filter    a table of 150 columns narrowed by name on its card: the four on its first page and
 *             the two the server found past it, the footer counting them, the filter a chip once kept
 *   isolate   a search shown as Show only: what matches and what holds it stay, the rest is left out
 *             (said on the tiles standing for it), inside an opened domain too; Highlight gives the
 *             board back as it was
 *   shortcuts `?` lists the board's keys (no edit keys on Published) and Esc closes only the list;
 *             ⌘0 frames the board again from 200%
 *   keyboard  Tab from the page's start reaches the board on one card, ringed: the ring 2–3.5 px
 *             wide on screen at 100%, zoomed out to 55% and 25%, and at 100% again after zooming
 *             out (`graph-keyboard-{mid,far,near}.png`); ↓ moves the focus and the selection to the
 *             next card; Shift+F10 opens its menu, and Esc gives the focus back to it
 * `top`, `deep`, `navigator`, `trace` (while traced) and `keyboard` also run axe over the page, and
 * fail on anything serious or critical it finds — but for what is known and shared with the Context
 * View (KNOWN_AXE), which is said. Colour contrast is left out: the app's muted text is one shared
 * token, a follow-up of its own.
 *
 * Every fixture checks the board's geometry — no two siblings overlap, every child sits inside
 * its frame, no two cards share a spot — and its budgets: the slowest layout, and the longest task
 * while it works. Screenshots land in .harness/. Exits 1 on any failure, so a regression fails
 * where it is introduced. Reuses a harness already serving on 5199 (`npm run harness`), else
 * starts its own.
 */
import { spawn } from 'node:child_process'
import { mkdirSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const { chromium } = createRequire(import.meta.url)('playwright')
const AXE = readFileSync(createRequire(import.meta.url).resolve('axe-core/axe.min.js'), 'utf8')
const PORT = 5199
const OUT = '.harness'
const FIXTURES = process.argv.slice(2).length ? process.argv.slice(2)
  : ['top', 'deep', 'islands-deep', 'islands-deep:dark', 'zoom', 'huge', 'tree', 'tree:dark', 'deep:dark', 'business', 'lines', 'system',
    'columns', 'columns:dark', 'flow', 'flow:dark', 'flow-columns', 'dive', 'dive:tree', 'dive:dark', 'links', 'hover', 'focus',
    'focus:dark', 'arrange', 'restore', 'where', 'where:tree', 'where:flow', 'where:dark', 'reveal', 'search', 'search:dark', 'types', 'types:dark',
    'navigator', 'navigator:dark', 'navigator:business', 'morph', 'overview', 'overview:tree', 'overview:flow', 'overview:dark', 'trace', 'trace:dark',
    'edit', 'edit:dark', 'grip', 'connect', 'review', 'rules', 'rules:dark', 'status', 'empty', 'empty:failed', 'filter', 'isolate',
    'shortcuts', 'keyboard', 'alias', 'alias:dark', 'pause', 'map', 'map:dark', 'large-draft', 'large-draft:dark']
/** The board's Edge density per fixture (Display › Lines); the rest keep its default, Adaptive. */
const LINE_MODE = { lines: 'auto', system: 'auto', columns: 'auto', focus: 'auto', arrange: 'auto', flow: 'auto', 'flow-columns': 'auto', hover: 'stubs' }

/** The fixtures that edit: the harness opens a draft on the view for them (`draft=1`). */
const EDITING = ['edit', 'grip', 'connect', 'review', 'status', 'large-draft']

/** Budgets: the slowest single layout (ms) and the longest main-thread task (ms) while stepping. */
const BUDGET = { layoutMs: 20, longTaskMs: 200 }
const CHAIN = ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:1', 'd:0/s:0/a:0/c:0/n:1/t:3']

mkdirSync(OUT, { recursive: true })

async function serving() {
  try { return (await fetch(`http://localhost:${PORT}/graph-harness.html`)).ok } catch { return false }
}
let vite = null
if (!(await serving())) {
  vite = spawn('npx', ['vite', '--port', String(PORT), '--strictPort'], { stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Vite did not start in 60s')), 60_000)
    vite.stdout.on('data', (d) => { if (String(d).includes('Local:')) { clearTimeout(timer); resolve() } })
  })
}

const failures = []
const fail = (fixture, message) => { failures.push(`${fixture}: ${message}`); console.error(`  ✗ ${message}`) }
const ok = (message) => console.log(`  ✓ ${message}`)

/** Press, wander a pixel, release — what a hand does. */
async function press(page, locator) {
  const box = await locator.boundingBox()
  if (!box) throw new Error('nothing to press')
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + 1, y + 1)
  await page.mouse.up()
}

/** The board's lineage has landed: a container's children re-sort once when it does, so a press
 *  waits for it rather than landing mid-glide. */
async function settled(page) {
  await page.waitForFunction(() => window.__gxLineageSettled === true, null, { timeout: 15_000 })
  await page.waitForTimeout(300)
}

async function centreOn(page, id, zoom = 0.9) {
  await page.evaluate(({ id, zoom }) => {
    const n = window.__rf.getInternalNode(id)
    // A card's middle — a frame's header, whose controls are what a press wants.
    const w = n?.measured?.width ?? n?.width ?? 264
    const h = Math.min(n?.measured?.height ?? n?.height ?? 76, 76)
    if (n) window.__rf.setCenter(n.internals.positionAbsolute.x + w / 2, n.internals.positionAbsolute.y + h / 2, { zoom })
  }, { id, zoom })
  await page.waitForTimeout(150)
}

async function openChain(page, fixture, chain = CHAIN) {
  for (const id of chain) {
    await settled(page)
    await centreOn(page, id)
    const chevron = page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"] .gx-chevron`).first()
    await chevron.waitFor({ timeout: 10_000 })
    await press(page, chevron)
    await page.waitForFunction((id) => {
      const el = document.querySelector(`.react-flow__node[data-id="${id}"] .gx-chevron`)
      return el?.getAttribute('aria-expanded') === 'true'
    }, id, { timeout: 10_000 }).then(() => {}, () => fail(fixture, `pressing ${id}'s chevron did not open it`))
    await page.waitForTimeout(450)
  }
}
const CSS_ESCAPE = (s) => s.replace(/[\\"]/g, '\\$&')

/** The board's geometry, read from React Flow's own internals. */
async function geometry(page) {
  return page.evaluate(() => window.__rf.getNodes().map((n) => {
    const i = window.__rf.getInternalNode(n.id)
    return { id: n.id, parent: n.parentId ?? null, x: i.internals.positionAbsolute.x, y: i.internals.positionAbsolute.y, w: n.width, h: n.height }
  }))
}

function checkGeometry(fixture, nodes, { nested = true } = {}) {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const overlaps = (a, b) => a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5
  const siblings = new Map()
  for (const n of nodes) {
    const key = nested ? n.parent ?? '__top__' : '__all__'
    if (!siblings.has(key)) siblings.set(key, [])
    siblings.get(key).push(n)
  }
  let problems = 0
  for (const [, group] of siblings) {
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        if (overlaps(group[i], group[j])) { problems++; if (problems < 4) fail(fixture, `${group[i].id} overlaps ${group[j].id}`) }
      }
    }
  }
  for (const n of nodes) {
    if (!n.parent) continue
    const p = byId.get(n.parent)
    if (!p) continue
    if (n.x < p.x || n.y < p.y || n.x + n.w > p.x + p.w + 0.5 || n.y + n.h > p.y + p.h + 0.5) {
      problems++
      if (problems < 6) fail(fixture, `${n.id} spills out of its frame ${n.parent}`)
    }
  }
  const spots = new Map()
  for (const n of nodes) {
    const key = `${Math.round(n.x)},${Math.round(n.y)}`
    if (spots.has(key) && n.parent === spots.get(key).parent) { problems++; if (problems < 8) fail(fixture, `${n.id} and ${spots.get(key).id} share a spot`) }
    spots.set(key, n)
  }
  if (problems === 0) ok(`geometry holds for ${nodes.length} nodes (no overlaps, children inside frames, no shared spots)`)
}

/** The tree (an org chart): one branch to every card in a row, each open card centred over the row
 *  hanging below it, and every card in its depth's lane. */
async function checkTree(page, fixture) {
  const { lanes, rows, decks } = await page.evaluate(() => window.__gxTree)
  const byId = new Map((await geometry(page)).map((n) => [n.id, n]))
  const rowOf = new Map(rows)
  const parents = rows.filter(([p]) => p != null).map(([p]) => p)
  const expected = parents.reduce((sum, p) => sum + rowOf.get(p).length, 0)
  const branches = await page.locator('.gx-branch').count()
  if (branches !== expected) fail(fixture, `${branches} branches for ${expected} cards in rows`)
  else ok(`one branch to every card in a row (${branches}), ${decks.length} deck${decks.length === 1 ? '' : 's'}`)
  const offCentre = parents.filter((p) => {
    const row = rowOf.get(p).map((c) => byId.get(c.id)).filter(Boolean)
    const card = byId.get(p)
    if (!card || row.length === 0) return false
    const l = Math.min(...row.map((n) => n.x))
    const r = Math.max(...row.map((n) => n.x + n.w))
    return Math.abs(card.x + card.w / 2 - (l + r) / 2) > 1
  })
  if (offCentre.length) fail(fixture, `not centred over their row: ${offCentre.slice(0, 3).join(', ')}`)
  else ok('every open card is centred over the row hanging below it')
  const outside = []
  const walk = (parent, depth) => {
    for (const c of rowOf.get(parent) ?? []) {
      const n = byId.get(c.id)
      const lane = lanes[depth]
      if (n && (n.y < lane.y - 0.5 || n.y + n.h > lane.y + lane.h + 0.5)) outside.push(c.id)
      if (c.kind === 'branch') walk(c.id, depth + 1)
    }
  }
  walk(null, 0)
  if (outside.length) fail(fixture, `outside their lane: ${outside.slice(0, 3).join(', ')}`)
  else ok(`every card sits in its depth's lane (${lanes.length} lanes)`)
}

/** The lineage lines drawn (links — the view's other relationships — are counted apart). */
const lineIds = (page) => page.$$eval('.gx-lines .gx-line[data-line-kind="lineage"]', (els) => els.map((e) => e.getAttribute('data-line-id')))

/** The first nested container of Finance whose id hashes huge (1,200 tables). */
const hugeContainer = (page) => page.evaluate(() => {
  const h = (s) => { let x = 2166136261; for (let i = 0; i < s.length; i++) { x ^= s.charCodeAt(i); x = Math.imul(x, 16777619) } return x >>> 0 }
  for (let s = 0; s < 8; s++) for (let a = 0; a < 6; a++) for (let c = 0; c < 5; c++) for (let n = 0; n < 4; n++) {
    const id = `d:0/s:${s}/a:${a}/c:${c}/n:${n}`
    if (h(id) % 13 === 0) return id
  }
  return null
})

/** Where the reader is, on the board: what is lit as here, on the path, or inside it. */
const whereLit = (page) => page.evaluate(() => ({
  islands: document.querySelectorAll('.gx-island.gx-on-path').length,
  hereIslands: [...document.querySelectorAll('.gx-island.gx-here')].map((e) => e.closest('.react-flow__node').getAttribute('data-id')),
  sections: document.querySelectorAll('.gx-section.gx-on-path').length,
  cards: document.querySelectorAll('.gx-card.gx-on-path').length,
  inside: document.querySelectorAll('.gx-card.gx-inside').length,
  steps: document.querySelectorAll('.gx-step.gx-on-path, .gx-step.gx-here').length,
  route: document.querySelectorAll('.gx-structure__lit[data-route="path"]').length,
  lit: document.querySelectorAll('.gx-structure__lit').length,
}))

/** Open each of these domains by its chevron (a real press), lineage let land between. */
async function openDomains(page, ids, fixture) {
  for (const id of ids) {
    await settled(page)
    await centreOn(page, id)
    await press(page, page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"] .gx-chevron`).first())
    await page.waitForFunction((id) => document.querySelector(`.react-flow__node[data-id="${id}"] .gx-chevron`)?.getAttribute('aria-expanded') === 'true', id, { timeout: 10_000 })
      .then(() => {}, () => fail(fixture, `pressing ${id}'s chevron did not open it`))
    await page.waitForTimeout(450)
  }
  await settled(page)
}

/** The camera between these cards (an open one's header), at a zoom where a card's tools show. */
async function between(page, ids, zoom = 0.8) {
  await page.evaluate(({ ids, zoom }) => {
    const boxes = ids.map((id) => window.__rf.getInternalNode(id)).filter(Boolean).map((n) => ({
      x: n.internals.positionAbsolute.x, y: n.internals.positionAbsolute.y, w: n.measured?.width ?? n.width, h: Math.min(n.measured?.height ?? n.height, 76),
    }))
    const left = Math.min(...boxes.map((b) => b.x))
    const right = Math.max(...boxes.map((b) => b.x + b.w))
    const top = Math.min(...boxes.map((b) => b.y))
    const bottom = Math.max(...boxes.map((b) => b.y + b.h))
    window.__rf.setCenter((left + right) / 2, (top + bottom) / 2, { zoom })
  }, { ids, zoom })
  await page.waitForTimeout(250)
}

/** Point at a card, so its tools show, and find one of them. */
async function toolOf(page, id, selector) {
  const box = await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"]`).boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + Math.min(box.height, 76) / 2)
  const tool = page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"] ${selector}`).first()
  await tool.waitFor({ timeout: 5000 })
  return tool
}

/** The draft's change mark on each card drawn: id → `added|modified|removed:staged|committed`. */
const changeMarks = (page) => page.evaluate(() => Object.fromEntries([...document.querySelectorAll('.react-flow__node')]
  .map((n) => [n.getAttribute('data-id'), n.querySelector('[data-gx-change]')?.getAttribute('data-gx-change')])
  .filter(([, mark]) => mark)))

/** The display rules' looks drawn: id → `fill` (a tint), or its frame's style (`dashed`). */
const ruleLooks = (page) => page.evaluate(() => Object.fromEntries([...document.querySelectorAll('[data-entity-id], [data-row-id]')]
  .map((el) => [el.getAttribute('data-entity-id') ?? el.getAttribute('data-row-id'), el.hasAttribute('data-gx-rule-fill') ? 'fill' : el.getAttribute('data-gx-rule-frame')])
  .filter(([, look]) => look)))

/** One of the harness's edits (`draft=1`): `rename`, `addChild`, `saved`, `staged`. */
const harness = (page, fn, ...args) => page.evaluate(({ fn, args }) => window.__harness[fn](...args), { fn, args })

async function watchLongTasks(page) {
  await page.evaluate(() => {
    window.__longest = 0
    new PerformanceObserver((list) => { for (const e of list.getEntries()) window.__longest = Math.max(window.__longest, e.duration) })
      .observe({ type: 'longtask', buffered: false })
  })
}

async function budgets(page, fixture) {
  const { layout, longest } = await page.evaluate(() => ({ layout: window.__gxLayoutMs ?? 0, longest: window.__longest ?? 0 }))
  if (layout > BUDGET.layoutMs) fail(fixture, `last layout took ${layout.toFixed(1)} ms (budget ${BUDGET.layoutMs})`)
  else ok(`last layout ${layout.toFixed(1)} ms`)
  if (longest > BUDGET.longTaskMs) fail(fixture, `a ${longest.toFixed(0)} ms task (budget ${BUDGET.longTaskMs})`)
  else ok(`longest task ${longest.toFixed(0)} ms`)
}

/** Found by axe in what the board shares with the Context View, older than the board and left to a
 *  follow-up of their own: excused where they are, and said. */
const KNOWN_AXE = [
  {
    rule: 'label-content-name-mismatch', where: '[data-trace-control]',
    why: 'the trace dock’s buttons named in other words than they show (“id COLUMN”, “Export & save”, “Recent 1”)',
  },
]

/** What axe finds on the page as it stands: anything serious or critical fails, but for what
 *  KNOWN_AXE excuses. Colour contrast is left out (the app's muted text is one shared token, a
 *  follow-up of its own), and so are landmarks, which the harness's page has none of. axe's own
 *  work is no task of the board's. */
async function axeCheck(page, fixture) {
  const before = await page.evaluate(() => window.__longest ?? 0)
  await page.evaluate(AXE)
  const { found, excused } = await page.evaluate(async (known) => {
    const r = await window.axe.run(document, {
      resultTypes: ['violations'],
      rules: { 'color-contrast': { enabled: false }, region: { enabled: false } },
    })
    const found = []
    const excused = new Set()
    for (const v of r.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')) {
      const left = v.nodes.filter((n) => {
        const el = document.querySelector(n.target[0])
        const k = known.find((k) => k.rule === v.id && el?.matches(k.where))
        if (k) excused.add(k.why)
        return !k
      })
      if (left.length) found.push(`${v.id} (${v.impact}) ×${left.length} at ${left.slice(0, 2).map((n) => n.target.join(' ')).join(' | ')}`)
    }
    return { found, excused: [...excused] }
  }, KNOWN_AXE)
  await page.waitForTimeout(150)
  await page.evaluate((v) => { window.__longest = v }, before)
  for (const why of excused) console.log(`  · known, not the board's own: ${why}`)
  if (found.length) fail(fixture, `axe: ${found.join('; ')}`)
  else ok('axe finds nothing serious or critical')
}

const browser = await chromium.launch()
try {
  for (const spec of FIXTURES) {
    const [name, ...flags] = spec.split(':')
    const flag = flags.includes('dark') ? 'dark' : undefined
    const density = flags.find((f) => ['minimal', 'compact', 'spacious'].includes(f))
    console.log(`${spec}`)
    const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 2 })
    const errors = []
    page.on('pageerror', (e) => errors.push(String(e)))
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
    const query = new URLSearchParams({
      latency: '20',
      ...(flag === 'dark' ? { theme: 'dark' } : {}),
      ...(name === 'business' || flags.includes('business') ? { persona: 'business' } : {}),
      ...(density ? { density } : {}),
      ...(name === 'islands-deep' ? { applications: '1' } : {}),
      // Three domains: their tiers feed one another (d:0 → d:1 → d:2), as in boardTrace.test.tsx.
      ...(name === 'trace' ? { domains: '3' } : {}),
      ...(LINE_MODE[name] ? { lines: LINE_MODE[name] } : {}),
      ...(name === 'morph' ? { motion: 'on' } : {}),
      ...(EDITING.includes(name) ? { draft: '1' } : {}),
      // A draft past the change tree's cap: its total known at once, its containers' counts asked.
      ...(name === 'large-draft' ? { large: '1' } : {}),
      ...(name === 'rules' ? { rules: '1' } : {}),
      ...(name === 'status' ? { status: '1' } : {}),
      // An estate with nothing in it, a blank model's — its load failed, for `empty:failed`.
      ...(name === 'empty' ? { domains: '0', blank: '1', ...(flags.includes('failed') ? { load: 'unavailable' } : {}) } : {}),
      // Tables wider than their first page (100 columns).
      ...(name === 'filter' ? { columns: '150' } : {}),
      // An application two systems hold: each system's first is also held by the next one.
      ...(name === 'alias' ? { shared: '1', domains: '3', applications: '4' } : {}),
      // Domains whose first pages make 2,000 entities by the 20th: Open level's checkpoint.
      ...(name === 'pause' ? { domains: '22', systems: '100', applications: '1' } : {}),
    })
    await page.goto(`http://localhost:${PORT}/graph-harness.html?${query}`)
    await page.waitForSelector(name === 'empty' ? '[data-testid="graph-board"]' : '.react-flow__node', { timeout: 30_000 })
    await page.waitForTimeout(600)
    if (name.startsWith('flow')) {
      await page.getByRole('radio', { name: 'Flow' }).click()
      await page.waitForTimeout(500)
    }
    if (name === 'dive' && flags.includes('tree')) {
      await page.getByRole('radio', { name: 'Tree' }).click()
      await page.waitForTimeout(500)
    }

    if (name === 'dive') {
      const drawn = () => page.$$eval('.gx-lines .gx-line', (els) => els.map((e) => ({ id: e.getAttribute('data-line-id'), kind: e.getAttribute('data-line-kind'), type: e.getAttribute('data-line-type'), route: e.getAttribute('data-route') })))
      await settled(page)
      await page.waitForTimeout(600)
      const atTop = await drawn()
      const report = [`top: ${atTop.filter((l) => l.kind === 'lineage').length} lineage, ${atTop.filter((l) => l.kind === 'link').length} links`]
      if (atTop.filter((l) => l.kind === 'lineage').length === 0) fail(spec, 'no lineage drawn at rest at the top level')
      const linkTypes = new Set(atTop.filter((l) => l.kind === 'link').map((l) => l.type))
      // Down to a table the estate's flows reach (they run through each application's first zone).
      const zone = 'd:0/s:0/a:0/c:0/n:0'
      const table = await page.evaluate((zone) => {
        const shown = window.__harness.childrenOf(zone).slice(0, 12)
        return shown.find((t) => [0, 1, 2, 3, 4].some((k) => t === `${zone}/t:${k}`)) ?? shown[0]
      }, zone)
      for (const id of ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', zone, table]) {
        // (React Flow draws only what is on screen: ask it whether the card is on the board at all.)
        if (!(await page.evaluate((id) => !!window.__rf.getNode(id), id))) {
          // The Tree folded it into its row's deck: take it out, as a reader would.
          const parent = id.split('/').slice(0, -1).join('/') || '__top__'
          await centreOn(page, `deck:${parent}`)
          await page.locator(`.react-flow__node[data-id="deck:${CSS_ESCAPE(parent)}"] .gx-deck`).click()
          await page.locator(`[data-deck-row="${CSS_ESCAPE(id)}"]`).click()
          await page.waitForSelector(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"]`, { timeout: 10_000 })
            .then(() => ok(`${id.split('/').pop()} taken out of its row's deck`), () => fail(spec, `the deck did not give back ${id}`))
          await page.waitForTimeout(500)
        }
        await centreOn(page, id)
        await press(page, page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"] .gx-chevron`).first())
        await page.waitForTimeout(450)
        await settled(page)
        await page.waitForTimeout(400)
        const lines = await drawn()
        const lineage = lines.filter((l) => l.kind === 'lineage')
        const links = lines.filter((l) => l.kind === 'link')
        for (const l of links) linkTypes.add(l.type)
        // At rest, the new level's lineage is drawn: a line meets something inside what just opened.
        // (A table's columns are rows of its card: `table#row:column`; in the Tree, the cards a row
        // folds away are its deck: `deck:container`.)
        const reaches = lineage.some((l) => l.id.split('>').some((end) => end.startsWith(`${id}/`) || end.startsWith(`${id}#row:`) || end === `deck:${id}`))
        report.push(`${id.split('/').pop()}: ${lineage.length} lineage${reaches ? ' (reaching in)' : ''}, ${links.length} links`)
        if (lineage.length === 0) fail(spec, `opening ${id} left no lineage drawn at rest`)
        else if (!reaches) fail(spec, `opening ${id} drew no line to what it holds`)
      }
      ok(`lines at rest at every level — ${report.join(' · ')}`)
      if (linkTypes.size === 0) fail(spec, 'no links (the other relationship types) drawn on the dive')
      else ok(`links drawn in their own style: ${[...linkTypes].join(', ')}`)
      if (flags.includes('tree')) {
        const routed = (await drawn()).filter((l) => l.route === 'gutter').length
        if (routed === 0) fail(spec, 'no Tree line took the gaps between lanes')
        else ok(`${routed} Tree lines run through the gaps between lanes`)
      }
      checkGeometry(spec, await geometry(page), { nested: !flags.includes('tree') })
    }

    if (name === 'links') {
      await settled(page)
      await centreOn(page, 'd:0')
      await press(page, page.locator('.react-flow__node[data-id="d:0"] .gx-chevron').first())
      await page.waitForTimeout(450)
      await settled(page)
      await page.waitForTimeout(500)
      const links = () => page.$$eval('.gx-lines .gx-line[data-line-kind="link"]', (els) => els.map((e) => ({ type: e.getAttribute('data-line-type'), dash: e.querySelector('path')?.getAttribute('stroke-dasharray') })))
      const before = await links()
      // Dotted — a long one's dots wider apart (`dashFor`), in the link pattern's proportions.
      const dotted = (dash) => { const [on, off] = String(dash ?? '').split(/[\s,]+/).map(Number); return on > 0 && Math.abs(off / on - 5) < 0.2 }
      const stretched = before.filter((l) => l.dash !== '1 5').length
      if (before.length === 0) fail(spec, 'no links drawn on an opened domain')
      else if (!before.every((l) => dotted(l.dash))) fail(spec, 'a link is not drawn in the link style')
      else ok(`${before.length} links, dotted in their type's colour (${[...new Set(before.map((l) => l.type))].join(', ')})${stretched ? `; ${stretched} long, their dots wider apart` : ''}`)
      if (before.length > 0) {
        const type = before[0].type
        await page.getByRole('button', { name: /^Legend/ }).click()
        await page.waitForTimeout(200)
        const row = page.getByRole('list', { name: 'Relationships on the board' }).getByRole('button', { name: /^Hide / })
        const labels = await row.evaluateAll((els) => els.map((e) => e.getAttribute('aria-label')))
        const label = labels.find((l) => l && l !== 'Hide Lineage')
        await page.getByRole('button', { name: label }).click()
        await page.waitForTimeout(400)
        const hidden = await links()
        if (hidden.length >= before.length) fail(spec, `hiding ${label?.slice(5)} in the legend hid no links`)
        else ok(`the legend hides ${label?.slice(5)}: ${before.length} → ${hidden.length} links`)
        await page.getByRole('button', { name: 'Show all' }).click()
        await page.waitForTimeout(400)
        const back = await links()
        if (back.length !== before.length) fail(spec, `Show all brought back ${back.length} of ${before.length} links`)
        else ok('Show all brings them back')
        await page.getByRole('button', { name: 'Close the legend' }).click()
        void type
      }
    }
    await watchLongTasks(page)

    if (name === 'flow') {
      for (const id of ['d:0', 'd:0/s:0']) {
        await settled(page)
        await centreOn(page, id)
        await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
        await page.waitForTimeout(450)
      }
      await settled(page)
      await page.waitForTimeout(500)
      const nodes = await geometry(page)
      const at = new Map(nodes.map((n) => [n.id, n]))
      const ids = (await lineIds(page)).filter((id) => !id.includes('stub:'))
      const ends = (id) => id.split('>').map((end) => end.split('#')[0])
      const backwards = ids.filter((id) => { const [s, t] = ends(id); return s !== t && at.get(s) && at.get(t) && at.get(s).x >= at.get(t).x })
      if (ids.length === 0) fail(spec, 'no lineage drawn in Flow')
      else if (backwards.length) fail(spec, `${backwards.length} of ${ids.length} lines read right to left: ${backwards.slice(0, 3).join(', ')}`)
      else ok(`all ${ids.length} lines read left to right`)
      const { groups } = await page.evaluate(() => window.__gxFlow)
      const groupOf = new Map(groups)
      const columns = new Map()
      for (const n of [...nodes].sort((a, b) => a.y - b.y)) if (groupOf.has(n.id)) columns.set(n.x, [...(columns.get(n.x) ?? []), n.id])
      const split = []
      for (const column of columns.values()) {
        const seen = new Set()
        column.forEach((id, i) => {
          const g = groupOf.get(id)
          if (i > 0 && g !== groupOf.get(column[i - 1]) && seen.has(g)) split.push(id)
          seen.add(g)
        })
      }
      if (split.length) fail(spec, `a container's cards split up in a column: ${split.slice(0, 3).join(', ')}`)
      else ok(`each container's cards stay together in each of ${columns.size} columns`)
      const paths = await page.locator('.gx-path').count()
      if (paths === 0) fail(spec, 'no card names where it sits')
      else ok(`${paths} cards name where they sit`)
      checkGeometry(spec, nodes, { nested: false })
      await page.evaluate(() => window.__rf.fitView({ padding: 0.06 }))
      await page.waitForTimeout(400)
    }

    if (name === 'where') {
      const tree = flags.includes('tree')
      const flow = flags.includes('flow')
      if (flow) { await page.getByRole('radio', { name: 'Flow' }).click(); await page.waitForTimeout(500) }
      for (const id of ['d:0', 'd:0/s:0', 'd:0/s:0/a:0']) {
        await settled(page)
        await centreOn(page, id)
        await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
        await page.waitForTimeout(450)
      }
      if (tree) { await page.getByRole('radio', { name: 'Tree' }).click(); await page.waitForTimeout(500) }
      await settled(page)
      const picked = 'd:0/s:0/a:0/c:0'
      await centreOn(page, picked)
      await page.locator(`.react-flow__node[data-id="${picked}"] .gx-name`).first().click()
      await page.mouse.move(5, 995)
      // The whole board in view: React Flow draws only what is on screen.
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.waitForTimeout(400)
      const trail = page.getByRole('navigation', { name: 'Where the selection is' })
      const steps = await trail.getByRole('button').count()
      if (steps !== 4) fail(spec, `the trail holds ${steps} steps, not the selection and the three containers above it`)
      else ok(`the trail names where it sits: ${(await trail.innerText()).replace(/\s+/g, ' ').trim()}`)
      const lit = await whereLit(page)
      /** Flow: the cards drawn whose path chip names this container. */
      const holding = (id) => page.evaluate((id) => [...document.querySelectorAll('.react-flow__node')]
        .filter((el) => window.__rf.getNode(el.getAttribute('data-id'))?.data?.path?.includes(id)).length, id)
      if (tree) {
        if (lit.route !== 1 || lit.cards !== 3) fail(spec, `the Tree lit ${lit.route} routes and ${lit.cards} open cards on the way (expected 1 and 3)`)
        else ok('its route down from the top is lit, and the three open cards on the way')
      } else if (flow) {
        const chip = await page.locator(`.react-flow__node[data-id="${picked}"] .gx-step:is(.gx-on-path, .gx-here)`).count()
        if (chip !== 2) fail(spec, `its path chip lit ${chip} of its two steps`)
        else ok('its path chip names the containers above it, lit')
      } else if (lit.islands !== 2 || lit.sections !== 1) {
        fail(spec, `${lit.islands} islands and ${lit.sections} sections lit around it (expected 2 and 1)`)
      } else ok('the two islands and the section around it light')
      // Pointing at a step of the trail shows it on the board.
      await trail.getByRole('button').nth(1).hover()
      await page.waitForTimeout(300)
      const shown = await whereLit(page)
      if (tree) {
        if (shown.lit < 3) fail(spec, `pointing at the trail's system lit ${shown.lit - 1} lines below it`)
        else ok(`pointing at a step lights the ${shown.lit - 1} lines below it`)
      } else if (flow) {
        const expected = await holding('d:0/s:0')
        if (expected === 0 || shown.inside !== expected) fail(spec, `pointing at the trail's system lit ${shown.inside} of its ${expected} cards`)
        else ok(`pointing at a step lights its ${shown.inside} cards, wherever their columns put them`)
      } else if (!shown.hereIslands.includes('d:0/s:0')) fail(spec, 'pointing at the trail’s system did not light its island')
      else ok('pointing at a step lights its island')
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-step.png` })
      if (flow) {
        // A container named on a chip lights its cards (the chip reads at near zoom).
        await centreOn(page, picked, 0.8)
        await page.locator(`.react-flow__node[data-id="${picked}"] .gx-step[data-menu-id="d:0/s:0/a:0"]`).first().hover()
        await page.waitForTimeout(300)
        const inside = (await whereLit(page)).inside
        const expected = await holding('d:0/s:0/a:0')
        if (expected === 0 || inside !== expected) fail(spec, `pointing at its application on a chip lit ${inside} of its ${expected} cards`)
        else ok(`pointing at its application on a chip lights its ${inside} card${inside === 1 ? "" : "s"} in view`)
      }
      // From nowhere onto a card: one notification.
      const other = 'd:0/s:0/a:0/c:1'
      await centreOn(page, other)
      await page.mouse.move(5, 995)
      await page.waitForTimeout(200)
      await page.evaluate(() => { window.__notified = 0; window.__gxFocus.subscribe(() => { window.__notified++ }) })
      const box = await page.locator(`.react-flow__node[data-id="${other}"] .gx-name`).first().boundingBox()
      await page.mouse.move(box.x + 4, box.y + box.height / 2)
      await page.waitForTimeout(200)
      const notified = await page.evaluate(() => window.__notified)
      if (notified > 2) fail(spec, `pointing at a card notified the board ${notified} times (budget 2)`)
      else ok(`pointing at a card notified the board ${notified} time${notified === 1 ? '' : 's'}`)
      await page.mouse.move(5, 995)
      checkGeometry(spec, await geometry(page), { nested: !tree && !flow })
      await page.evaluate((whole) => window.__rf.fitView(whole ? { padding: 0.05 } : { nodes: [{ id: 'd:0/s:0' }], padding: 0.05 }), tree || flow)
      await page.waitForTimeout(400)
    }

    if (name === 'navigator') {
      const panel = page.getByRole('complementary', { name: 'Structure' })
      const tree = panel.getByRole('tree')
      const row = (id) => panel.locator(`[data-row="${id}"]`)
      const here = () => page.evaluate(() => window.__gxFocus.hereId())
      await settled(page)
      const top = await tree.getByRole('treeitem').count()
      if (top !== 12) fail(spec, `the structure lists ${top} rows, not the 12 domains`)
      else ok('the structure lists the 12 domains')
      // Its chevrons open the board's cards, level after level.
      for (const id of ['d:0', 'd:0/s:0', 'd:0/s:0/a:0']) {
        await row(id).locator('.gx-nav-chevron').click()
        await page.waitForFunction((id) => document.querySelector(`.react-flow__node[data-id="${id}"] .gx-chevron`)?.getAttribute('aria-expanded') === 'true', id, { timeout: 10_000 })
          .then(() => {}, () => fail(spec, `the structure's chevron did not open ${id} on the board`))
        await settled(page)
      }
      ok('its chevrons open the board, level after level')
      // A click selects it and goes there.
      const target = 'd:0/s:0/a:0/c:3'
      await row(target).click()
      await page.mouse.move(5, 995)
      await page.waitForTimeout(900)
      const box = await page.locator(`.react-flow__node[data-id="${target}"]`).boundingBox()
      const board = await page.locator('[data-testid="graph-board"]').boundingBox()
      const off = box && board ? Math.hypot(box.x + box.width / 2 - (board.x + board.width / 2), box.y + box.height / 2 - (board.y + board.height / 2)) : Infinity
      const picked = await here()
      if (off > 40 || picked !== target) fail(spec, `a click on its row left it ${Math.round(off)}px off centre, selected ${picked}`)
      else ok(`a click selects it and the board centres on it (${Math.round(off)}px off)`)
      // Pointing at a row shows it on the board.
      await row('d:0/s:0').hover()
      await page.waitForTimeout(250)
      const lit = await page.evaluate(() => document.querySelector('.react-flow__node[data-id="d:0/s:0"] .gx-island')?.classList.contains('gx-here'))
      if (!lit) fail(spec, 'pointing at a row did not light it on the board')
      else ok('pointing at a row lights its island on the board')
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-point.png` })
      await page.mouse.move(5, 995)
      // The in-view bars follow the camera.
      const inView = () => panel.locator('[data-in-view]').count()
      const before = await inView()
      await page.evaluate(() => window.__rf.setViewport({ x: 40_000, y: 40_000, zoom: 1 }))
      await page.waitForTimeout(600)
      const away = await inView()
      if (before === 0 || away >= before) fail(spec, `the in-view bars did not follow a pan (${before} → ${away})`)
      else ok(`the in-view bars follow the camera (${before} → ${away})`)
      // Keys: one tab stop; the arrows walk it, Enter goes there.
      await tree.focus()
      await page.keyboard.press('Home')
      await page.keyboard.press('ArrowDown')
      const second = await tree.getByRole('treeitem').nth(1).getAttribute('data-row')
      await page.keyboard.press('Enter')
      await page.waitForTimeout(900)
      const keyed = await here()
      if (keyed !== second) fail(spec, `Home, ↓, Enter selected ${keyed}, not ${second}`)
      else ok('Home, ↓, Enter selects the second row and goes there')
      // A search keeps what matches and the containers above it.
      const word = (await row(target).locator('.gx-nav-name').innerText()).slice(0, 5)
      await panel.getByRole('searchbox', { name: 'Find in what’s loaded' }).fill(word)
      await page.waitForTimeout(400)
      const kept = await tree.getByRole('treeitem').evaluateAll((els) => els.map((e) => e.getAttribute('data-row')))
      if (!kept.includes(target) || !kept.every((id) => target.startsWith(id) || id.startsWith('d:0/'))) fail(spec, `searching "${word}" kept ${kept.join(', ')}`)
      else ok(`searching "${word}" keeps ${kept.length} rows: what matches, and what holds it`)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-search.png` })
      await panel.getByRole('button', { name: 'Clear the search' }).click()
      checkGeometry(spec, await geometry(page))
      await page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0/s:0' }], padding: 0.05 }))
      await page.waitForTimeout(400)
    }

    if (name === 'morph') {
      // Islands with a domain and a system open, a card selected near the middle of the view.
      for (const id of ['d:0', 'd:0/s:0']) {
        await settled(page)
        await centreOn(page, id)
        await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
        await page.waitForTimeout(500)
      }
      await settled(page)
      const still = 'd:0/s:0/a:1'
      await centreOn(page, still)
      await page.locator(`.react-flow__node[data-id="${still}"] .gx-name`).first().click()
      await page.mouse.move(5, 995)
      await page.waitForTimeout(700)
      const onScreen = async (id) => {
        const b = await page.locator(`.react-flow__node[data-id="${id}"]`).boundingBox()
        return b && { x: b.x, y: b.y }
      }
      // Where each card is drawn — mid-glide, where the glide has it (React Flow has it where it goes).
      const positions = () => page.evaluate(() => window.__gxDrawn())
      for (const [label, arrangement] of [['Tree', 'tree'], ['Flow', 'flow'], ['Islands', 'nested']]) {
        const before = await onScreen(still)
        const start = await positions()
        await page.getByRole('radio', { name: label }).click()
        const t0 = Date.now()
        const samples = []
        for (const t of [60, 150, 240]) {
          await page.waitForTimeout(Math.max(0, t - (Date.now() - t0)))
          samples.push(await positions())
        }
        await page.waitForTimeout(600)
        const end = await positions()
        const after = await onScreen(still)
        const away = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1])
        const moved = Object.keys(end).filter((id) => start[id] && away(start[id], end[id]) > 8)
        const underway = samples.map((mid) => moved.filter((id) => mid[id] && away(mid[id], start[id]) > 2 && away(mid[id], end[id]) > 2).length)
        // Eased out: most of the way is travelled early — under way at 60 and 150 ms, arriving by 240.
        if (moved.length === 0 || underway[0] < moved.length / 2 || underway[1] < moved.length / 2) {
          fail(spec, `→ ${label}: of ${moved.length} cards moving, ${underway.join(' · ')} on their way at 60 · 150 · 240 ms`)
        } else ok(`→ ${label}: of ${moved.length} cards moving, ${underway.join(' · ')} on their way at 60 · 150 · 240 ms`)
        const drift = before && after ? Math.hypot(after.x - before.x, after.y - before.y) : Infinity
        if (drift > 4) fail(spec, `→ ${label}: the selected card drifted ${drift.toFixed(1)}px on screen`)
        else ok(`→ ${label}: the selected card held still (${drift.toFixed(1)}px)`)
        checkGeometry(spec, await geometry(page), { nested: arrangement === 'nested' })
        if (arrangement === 'tree') await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-tree.png` })
      }
    }

    if (name === 'overview') {
      const tree = flags.includes('tree')
      const flow = flags.includes('flow')
      if (flow) { await page.getByRole('radio', { name: 'Flow' }).click(); await page.waitForTimeout(500) }
      if (tree) { await page.getByRole('radio', { name: 'Tree' }).click(); await page.waitForTimeout(500) }
      // A board worth a map: every domain open a level.
      await settled(page)
      await page.getByRole('button', { name: /Open level/ }).click()
      await page.waitForFunction(() => window.__rf.getNodes().length > 60, null, { timeout: 15_000 })
      await settled(page)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.evaluate(() => window.__rf.zoomTo(Math.min(0.15, window.__rf.getZoom())))
      await page.mouse.move(5, 995)
      await page.waitForTimeout(500)
      const map = await page.locator('.gx-board').getAttribute('data-map')
      const blocks = await page.$$eval('[data-map-block]', (els) => els.map((e) => ({ id: e.getAttribute('data-map-block'), text: e.innerText.replace(/\s+/g, ' ').trim() })))
      const expected = tree
        ? (await page.evaluate(() => window.__gxTree.lanes.length))
        : flow
          ? await page.locator('.gx-flow-head').count()
          : await page.evaluate(() => window.__rf.getNodes().filter((n) => !n.parentId && n.type === 'gxEntity').length)
      const labels = await page.$$eval('.gx-map-block__label', (els) => els.map((e) => e.getBoundingClientRect()).map((r) => ({ x: r.x, y: r.y, w: r.width, h: r.height })))
      const clash = labels.some((a, i) => labels.some((b, j) => j > i && a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h))
      const said = await page.$$eval('[data-map-block]', (els) => els.map((e) => e.getAttribute('aria-label')))
      if (map == null) fail(spec, 'zoomed out past 20% the board is not read as a map')
      if (blocks.length !== expected) fail(spec, `${blocks.length} overview blocks, expected ${expected}`)
      else if (!said.every((t) => /drawn/.test(t ?? ''))) fail(spec, `a block says nothing of what it holds: ${said.join(' | ')}`)
      else if (labels.length === 0 || clash) fail(spec, `${labels.length} labels on the map${clash ? ', two of them over each other' : ''}`)
      else ok(`${blocks.length} blocks to read the board by, ${labels.length} labelled, none over another — ${blocks.filter((b) => b.text).slice(0, 3).map((b) => `“${b.text}”`).join(', ')}`)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-map.png` })
      if (blocks.length > 0) {
        // A click flies into a labelled block, near enough to read.
        const target = blocks.find((b) => b.text) ?? blocks[0]
        await page.locator(`[data-map-block="${CSS_ESCAPE(target.id)}"]`).click()
        await page.waitForTimeout(800)
        const zoom = await page.evaluate(() => window.__rf.getZoom())
        const still = await page.locator('.gx-board').getAttribute('data-map')
        if (zoom < 0.39 || still != null) fail(spec, `a click on “${target.text}” left the board at ${Math.round(zoom * 100)}%`)
        else ok(`a click flies into “${target.text.split(' ')[0]}”, at ${Math.round(zoom * 100)}%`)
      }
    }

    if (name === 'reveal') {
      await settled(page)
      const huge = await hugeContainer(page)
      const target = await page.evaluate((c) => window.__harness.childrenOf(c)[39], huge)
      await page.evaluate((t) => window.__harness.reveal(t), target)
      await page.waitForFunction((t) => !!document.querySelector(`.react-flow__node[data-id="${t}"]`), target, { timeout: 15_000 })
        .catch(() => fail(spec, `going to ${target} never drew it`))
      await page.waitForTimeout(900)
      // No page brought it: its path alone is drawn — the 40th kept beside the window, not the 39
      // before it (and a "+N more" for the rest).
      const shown = await page.evaluate((c) => window.__rf.getNodes().filter((n) => n.parentId === c && n.type === 'gxEntity').length, huge)
      const tile = await page.evaluate((c) => !!window.__rf.getInternalNode(`more:${c}`), huge)
      if (shown !== 1 || !tile) fail(spec, `the container draws ${shown} tables${tile ? '' : ' and no "+N more"'}, not the one gone to beside its "+N more"`)
      else ok('its path alone: the one table, kept beside the window, and a "+N more" for the rest')
      const box = await page.locator(`.react-flow__node[data-id="${target}"]`).boundingBox()
      const board = await page.locator('[data-testid="graph-board"]').boundingBox()
      const off = box && board ? Math.hypot(box.x + box.width / 2 - (board.x + board.width / 2), box.y + box.height / 2 - (board.y + board.height / 2)) : Infinity
      if (off > 40) fail(spec, `it is ${Math.round(off)}px from the board's centre`)
      else ok(`it is drawn and centred (${Math.round(off)}px off)`)
      checkGeometry(spec, await geometry(page))
    }

    if (name === 'search') {
      await settled(page)
      const box = page.getByRole('combobox', { name: 'Search this view' })
      await box.click()
      await box.fill('fx_rates_1')
      // The answer: what holds matches says how many; what holds none steps back.
      await page.waitForFunction(() => document.querySelector('[data-testid="graph-board"]')?.getAttribute('data-gx-search') === 'on', null, { timeout: 15_000 })
        .then(() => ok('the search marks the board'), () => fail(spec, 'the search never marked the board'))
      await page.waitForTimeout(400)
      const badges = await page.locator('.react-flow__node .gx-match-badge').count()
      if (badges === 0) fail(spec, 'no container says how many matches it holds')
      else ok(`${badges} containers say how many matches they hold`)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-marked.png` })
      // The box's top match: gone to, however deep — its path alone, the hit marked.
      const before = await page.evaluate(() => window.__rf.getNodes().length)
      await page.getByRole('option').first().click()
      await page.waitForFunction(() => !!document.querySelector('.react-flow__node .gx-card.gx-match'), null, { timeout: 15_000 })
        .then(() => ok('its top match is drawn, marked'), () => fail(spec, 'going to the top match drew no matching card'))
      await page.waitForTimeout(900)
      const after = await page.evaluate(() => window.__rf.getNodes().length)
      if (after - before > 40) fail(spec, `going to it drew ${after - before} cards, not its path`)
      else ok(`going to it drew its path: ${after - before} cards`)
      checkGeometry(spec, await geometry(page))
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-hit.png` })
      // The results beside the board (the keys from the board, not the box).
      await page.evaluate(() => (document.activeElement instanceof HTMLElement) && document.activeElement.blur())
      await page.keyboard.press('Control+Shift+F')
      await page.waitForTimeout(700)
    }

    if (name === 'types') {
      await settled(page)
      const panel = page.getByRole('complementary', { name: 'Structure' })
      await panel.getByRole('tab', { name: /Types/ }).click()
      const tables = panel.locator('[data-type="table"]')
      await tables.waitFor({ timeout: 10_000 })
      await page.waitForFunction(() => /\d/.test(document.querySelector('[data-type="table"]')?.textContent ?? ''), null, { timeout: 15_000 })
        .then(() => ok('each type says how many the graph holds'), () => fail(spec, 'the types never said how many they hold'))
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-list.png` })
      await tables.click()
      const rows = panel.locator('[data-entity]')
      await rows.first().waitFor({ timeout: 15_000 }).then(() => ok('Tables opens on a page of them from the server'), () => fail(spec, 'Tables listed nothing'))
      const urn = await rows.first().getAttribute('data-entity')
      const name = (await rows.first().textContent())?.trim() ?? ''
      await panel.getByRole('searchbox', { name: 'Find in Tables' }).fill(name)
      // The server's answer, once it lands (every row then holds the words).
      await page.waitForFunction((name) => {
        const els = [...document.querySelectorAll('[data-entity]')]
        return els.length > 0 && els.every((el) => el.textContent?.includes(name))
      }, name, { timeout: 15_000 }).catch(() => {})
      const hits = await rows.allTextContents()
      if (hits.length === 0 || hits.some((t) => !t.includes(name))) fail(spec, `finding "${name}" listed ${hits.length} rows, not only its matches`)
      else ok(`finding "${name}" keeps its ${hits.length} matches`)
      await panel.locator(`[data-entity="${urn}"]`).click()
      await page.waitForFunction((u) => !!document.querySelector(`.react-flow__node[data-id="${u}"]`), urn, { timeout: 15_000 })
        .then(() => ok('a click goes there on the board'), () => fail(spec, `${urn} was not drawn`))
      await page.waitForTimeout(900)
      checkGeometry(spec, await geometry(page))
    }

    if (name === 'top') {
      // Framed again once its lineage lands and re-sorts it.
      await settled(page)
      await page.waitForTimeout(700)
      const count = await page.locator('.react-flow__node').count()
      if (count !== 12) fail(spec, `expected the 12 domains, found ${count} nodes`)
      else ok('the top level alone: 12 domains')
      checkGeometry(spec, await geometry(page))
    }

    if (['deep', 'zoom', 'tree', 'business', 'islands-deep'].includes(name)) {
      await openChain(page, spec)
      ok('opened 6 containers by pointer, down to a table’s columns')
      const rows = await page.locator(`.react-flow__node[data-id="${CHAIN.at(-1)}"] [data-row-id]`).count()
      if (rows < 12) fail(spec, `the table shows ${rows} columns, expected its first 12`)
      else ok(`the table lists its first ${rows} columns as rows`)
      if (name === 'tree') {
        await page.getByRole('radio', { name: 'Tree' }).click()
        await page.waitForTimeout(500)
        await checkTree(page, spec)
        // Close up: the branches into a row, a summary card's figures, a deck.
        await centreOn(page, 'd:0/s:0/a:0/c:0', 0.7)
        await page.mouse.move(5, 995)
        await page.waitForTimeout(300)
        await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-near.png` })
        await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
        await page.waitForTimeout(300)
      }
      checkGeometry(spec, await geometry(page), { nested: name !== 'tree' })
      if (name !== 'tree') {
        const levels = await page.$$eval('[data-island-level]', (els) => els.map((e) => Number(e.getAttribute('data-island-level'))))
        if (levels.length === 0 || Math.max(...levels) > 2) fail(spec, `islands at levels ${levels.join(', ')} — at most two levels are tinted`)
        else ok(`${levels.length} islands, at levels ${[...new Set(levels)].join(' and ')}; ${await page.locator('.gx-section').count()} sections below them`)
      }
      if (name === 'islands-deep') {
        const merged = 'd:0/s:0'
        const drawn = await page.locator(`.react-flow__node[data-id="${merged}"] > *`).count()
        const named = await page.locator(`.react-flow__node[data-id="d:0/s:0/a:0"] .gx-tab [data-menu-id="${merged}"]`).count()
        if (drawn !== 0 || named !== 1) fail(spec, `the system holding only its application is not merged (draws ${drawn}, named in the tab ${named} times)`)
        else ok('the system holding only its opened application is one island with it, named in its tab')
      }
      // A card stays light: the board holds hundreds of them.
      const heaviest = await page.$$eval('.react-flow__node .gx-card:not(.gx-rows)', (cards) => Math.max(0, ...cards.map((c) => c.querySelectorAll('*').length)))
      if (heaviest > 45) fail(spec, `a card holds ${heaviest} elements (budget 45)`)
      else ok(`the heaviest card holds ${heaviest} elements`)
      if (name !== 'tree' && name !== 'zoom') {
        // Close up: the domain's header, what it holds closed, and what is open below it.
        await page.evaluate(() => {
          const p = window.__rf.getInternalNode('d:0').internals.positionAbsolute
          window.__rf.setViewport({ x: -p.x * 0.75 + 40, y: -p.y * 0.75 + 40, zoom: 0.75 })
        })
        // Off the board and off the structure panel's rows (pointing at one lights it).
        await page.mouse.move(600, 6)
        await page.waitForTimeout(300)
        await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-near.png` })
      }
    }

    if (name === 'zoom') {
      const before = JSON.stringify(await geometry(page))
      const bands = new Set()
      for (const z of [1, 0.6, 0.3, 0.15, 0.1, 0.25, 0.5, 1, 1.5, 2, 1, 0.4, 0.1]) {
        await page.evaluate((z) => window.__rf.zoomTo(z), z)
        await page.waitForTimeout(120)
        const board = page.locator('.gx-board')
        bands.add(await board.getAttribute('data-lod'))
        if ((await board.getAttribute('data-map')) != null) bands.add('map')
      }
      const after = JSON.stringify(await geometry(page))
      if (before !== after) fail(spec, 'zooming moved, opened or closed something')
      else ok('a zoom sweep 0.1 → 2 → 0.1 moved nothing and opened nothing')
      if (bands.size < 4) fail(spec, `zoom crossed only ${[...bands].join(', ')} — expected near, mid, far and the map`)
      else ok(`level of detail followed the zoom: ${[...bands].join(' · ')}`)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.waitForTimeout(300)
    }

    if (name === 'huge') {
      // The first nested container whose id hashes huge: open the path to it.
      const target = await hugeContainer(page)
      if (!target) fail(spec, 'no huge container in the estate')
      else {
        const parts = target.split('/')
        for (let i = 1; i <= parts.length; i++) {
          const id = parts.slice(0, i).join('/')
          await settled(page)
          await centreOn(page, id)
          await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
          await page.waitForTimeout(450)
        }
        const kids = await page.evaluate((t) => window.__rf.getNodes().filter((n) => n.parentId === t).length, target)
        const tile = page.locator(`.react-flow__node[data-id="more:${target}"]`)
        if (kids !== 13 || (await tile.count()) !== 1) fail(spec, `expected a window of 12 and a more tile, found ${kids} children`)
        else ok(`a window of 12 tables and "${(await tile.innerText()).replace(/\s+/g, ' ')}"`)
        await centreOn(page, `more:${target}`, 0.9)
        await press(page, tile.locator('button.gx-more'))
        await page.waitForTimeout(700)
        const more = await page.evaluate((t) => window.__rf.getNodes().filter((n) => n.parentId === t).length, target)
        if (more !== 37) fail(spec, `Show more: expected 36 tables and the tile, found ${more} children`)
        else ok('Show more: 36 tables now shown')
        checkGeometry(spec, await geometry(page))
        await page.evaluate((t) => window.__rf.fitView({ nodes: [{ id: t }], padding: 0.05 }), target)
        await page.waitForTimeout(300)
      }
    }

    if (name === 'lines') {
      await settled(page)
      const ids = await lineIds(page)
      if (ids.length === 0) fail(spec, 'no lineage between the domains')
      else ok(`${ids.length} roll-up lines between the domains`)
      const at = new Map((await geometry(page)).map((n) => [n.id, n]))
      const backwards = ids.filter((id) => { const [s, t] = id.split('>'); return at.get(s).x >= at.get(t).x })
      if (backwards.length) fail(spec, `${backwards.length} lines read right to left: ${backwards.slice(0, 3).join(', ')}`)
      else ok('every line reads left to right: sources first, consumers after')
      const ports = await page.locator('.nx-lineage-port').count()
      if (ports === 0) fail(spec, 'no lineage ports on the cards')
      else ok(`${ports} lineage ports on the cards`)
      checkGeometry(spec, await geometry(page))
      await page.evaluate(() => window.__rf.fitView({ padding: 0.08 }))
      await page.waitForTimeout(300)
    }

    if (name === 'system') {
      await settled(page)
      await centreOn(page, 'd:0')
      await press(page, page.locator('.react-flow__node[data-id="d:0"] .gx-chevron').first())
      await settled(page)
      const ids = await lineIds(page)
      const at = new Map((await geometry(page)).map((n) => [n.id, n]))
      const inside = ids.map((id) => id.split('>')).filter(([s, t]) => at.get(s)?.parent === 'd:0' && at.get(t)?.parent === 'd:0')
      const fromInside = ids.filter((id) => at.get(id.split('>')[0])?.parent === 'd:0')
      if (fromInside.length === 0) fail(spec, 'no lines out of the opened domain’s systems')
      else ok(`${fromInside.length} lines out of Finance’s systems, ${inside.length} between them`)
      const backwards = inside.filter(([s, t]) => at.get(s).x >= at.get(t).x)
      if (backwards.length) fail(spec, `${backwards.length} lines between systems read right to left`)
      else ok('its systems read in their lineage’s direction')
      checkGeometry(spec, await geometry(page))
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.waitForTimeout(300)
    }

    if (name === 'columns' || name === 'flow-columns') {
      // Two tables a flow joins: the first flow table shown in both containers' windows.
      const pick = await page.evaluate(() => {
        const H = window.__harness
        const app = 'd:0/s:0/a:0'
        const to = H.appLinks(app)[0]
        const shown = (urn) => H.childrenOf(urn).slice(0, 12)
        const k = [0, 1, 2, 3, 4].find((k) => shown(`${app}/c:0/n:0`).includes(`${app}/c:0/n:0/t:${k}`) && shown(`${to}/c:0/n:0`).includes(`${to}/c:0/n:0/t:${k}`))
        return k === undefined ? null : { from: `${app}/c:0/n:0/t:${k}`, to: `${to}/c:0/n:0/t:${k}` }
      })
      if (!pick) fail(spec, 'no flow table shown on both sides')
      else {
        for (const table of [pick.from, pick.to]) {
          const parts = table.split('/')
          for (let i = 1; i <= parts.length; i++) {
            const id = parts.slice(0, i).join('/')
            await settled(page)
            await centreOn(page, id)
            await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
            await page.waitForTimeout(450)
          }
        }
        await settled(page)
        const rows = (await lineIds(page)).filter((id) => id.split('>').every((end) => end.includes('#row:')))
        if (rows.length === 0) fail(spec, 'no column-to-column lines between the two tables')
        else ok(`${rows.length} column-to-column lines between ${pick.from.split('/').pop()} and its consumer`)
        await page.evaluate((id) => {
          const n = window.__rf.getInternalNode(id)
          window.__rf.setCenter(n.internals.positionAbsolute.x + 420, n.internals.positionAbsolute.y + 200, { zoom: 1 })
        }, pick.from)
        await page.waitForTimeout(400)
      }
    }

    if (name === 'hover') {
      await settled(page)
      const atRest = (await lineIds(page)).length
      if (atRest !== 0) fail(spec, `${atRest} lines at rest in On hover`)
      else ok('no lines at rest in On hover; ports say where lineage is')
      await page.evaluate(() => {
        window.__notified = 0
        window.__gxFocus.subscribe(() => { window.__notified++ })
        window.__mutated = new Set()
        new MutationObserver((list) => {
          for (const m of list) {
            const node = (m.target.nodeType === 1 ? m.target : m.target.parentElement)?.closest('.react-flow__node')
            if (node) window.__mutated.add(node.getAttribute('data-id'))
          }
        }).observe(document.querySelector('.react-flow__nodes'), { attributes: true, childList: true, subtree: true, characterData: true })
      })
      const card = page.locator('.react-flow__node[data-id="d:9"] .gx-card').first()
      const box = await card.boundingBox()
      await page.mouse.move(box.x + box.width / 2, box.y + 12, { steps: 4 })
      await page.waitForTimeout(400)
      const seen = await page.evaluate(() => ({
        notified: window.__notified,
        mutated: [...window.__mutated],
        lit: [...document.querySelectorAll('.react-flow__node :is(.gx-lit, .gx-here, .gx-on-path, .gx-inside)')].map((e) => e.closest('.react-flow__node').getAttribute('data-id')),
        lines: document.querySelectorAll('.gx-lines .gx-line').length,
      }))
      if (seen.lines === 0) fail(spec, 'pointing at a domain drew none of its lines')
      else ok(`pointing at Data Platform draws its ${seen.lines} lines`)
      if (seen.notified > 2) fail(spec, `a hover notified the board ${seen.notified} times (budget 2)`)
      else ok(`a hover notified the board ${seen.notified} time${seen.notified === 1 ? '' : 's'}`)
      const stray = seen.mutated.filter((id) => !seen.lit.includes(id))
      if (stray.length) fail(spec, `a hover changed cards it does not light: ${stray.slice(0, 4).join(', ')}`)
      else ok(`a hover changed only the ${seen.mutated.length} cards it lights`)
    }

    if (name === 'focus') {
      await settled(page)
      const card = page.locator('.react-flow__node[data-id="d:9"] .gx-card').first()
      const box = await card.boundingBox()
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
      await page.getByRole('button', { name: 'Focus inside Data Platform' }).click()
      await settled(page)
      await page.waitForTimeout(500)
      const crumbs = (await page.locator('nav[aria-label="Where the board is"]').innerText()).replace(/\s+/g, ' ').trim()
      if (crumbs !== 'Graph Data Platform') fail(spec, `breadcrumbs read "${crumbs}"`)
      else ok('breadcrumbs: Graph › Data Platform')
      const top = await page.evaluate(() => window.__rf.getNodes().filter((n) => !n.parentId && n.type === 'gxEntity').map((n) => n.id))
      if (top.length === 0 || !top.every((id) => id.startsWith('d:9/'))) fail(spec, `the board is not Data Platform's systems: ${top.slice(0, 4).join(', ')}`)
      else ok(`the board is Data Platform's ${top.length} systems`)
      const chips = await page.$$eval('.gx-stub', (els) => els.map((e) => e.getAttribute('aria-label')))
      const sides = await page.evaluate(() => window.__rf.getNodes().filter((n) => n.type === 'gxStub').map((n) => n.data.side))
      if (!sides.includes('in') || !sides.includes('out')) fail(spec, `expected chips on both sides, found ${sides.join(', ')}`)
      else ok(`${chips.length} chips for lineage leaving it: ${chips.slice(0, 2).join(' · ')}`)
      const toChips = (await lineIds(page)).filter((id) => id.includes('stub:'))
      if (toChips.length === 0) fail(spec, 'no lines to the chips')
      else ok(`${toChips.length} lines to them`)
      checkGeometry(spec, await geometry(page))
      await page.evaluate(() => window.__rf.fitView({ padding: 0.06 }))
      await page.waitForTimeout(400)
      if (flag !== 'dark') {
        // A chip goes back out to its entity.
        const target = await page.evaluate(() => window.__rf.getNodes().find((n) => n.type === 'gxStub')?.data.entity)
        await page.locator('.gx-stub').first().click()
        await settled(page)
        const there = await page.locator(`.react-flow__node[data-id="${target}"]`).count()
        const back = (await page.locator('nav[aria-label="Where the board is"]').innerText()).replace(/\s+/g, ' ').trim()
        if (!there) fail(spec, `the chip did not go to ${target} (path: ${back})`)
        else ok(`its chip went back out to ${target} (path: ${back})`)
        await page.evaluate(() => window.__rf.fitView({ padding: 0.06 }))
        await page.waitForTimeout(400)
      }
    }

    if (name === 'arrange') {
      await settled(page)
      const at = (id) => page.evaluate((id) => {
        const n = window.__rf.getInternalNode(id)
        return n && { x: Math.round(n.internals.positionAbsolute.x), y: Math.round(n.internals.positionAbsolute.y) }
      }, id)
      const before = await at('d:4')
      const box = await page.locator('.react-flow__node[data-id="d:4"] .gx-card').first().boundingBox()
      const x0 = box.x + box.width / 2 + 40
      const y0 = box.y + 20
      await page.mouse.move(x0, y0)
      await page.mouse.down()
      for (let i = 1; i <= 12; i++) { await page.mouse.move(x0 + i * 25, y0 + i * 22); await page.waitForTimeout(16) }
      await page.mouse.up()
      await page.waitForTimeout(700)
      const dropped = await at('d:4')
      if (!dropped || Math.abs(dropped.x - before.x) < 100) fail(spec, `the card did not stay where it was let go (${JSON.stringify(before)} → ${JSON.stringify(dropped)})`)
      else ok(`dragged by hand: ${JSON.stringify(before)} → ${JSON.stringify(dropped)}`)
      checkGeometry(spec, await geometry(page))
      await page.waitForTimeout(1200)               // the reader's arrangement saves itself
      await page.reload()
      await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
      await settled(page)
      const reloaded = await at('d:4')
      if (JSON.stringify(reloaded) !== JSON.stringify(dropped)) fail(spec, `after a reload the card is at ${JSON.stringify(reloaded)}, not ${JSON.stringify(dropped)}`)
      else ok('a reload brings it back where it was left')
      await page.screenshot({ path: `${OUT}/graph-arrange-moved.png` })
      await page.getByRole('button', { name: /Arrange/ }).click()
      await page.getByText('Tidy up', { exact: true }).click()
      await page.waitForTimeout(700)
      const tidied = await at('d:4')
      if (JSON.stringify(tidied) !== JSON.stringify(before)) fail(spec, `Tidy up left it at ${JSON.stringify(tidied)}, not back at ${JSON.stringify(before)}`)
      else ok('Tidy up put it back in line')
    }

    if (name === 'restore') {
      await settled(page)
      for (const id of ['d:0', 'd:0/s:0']) {
        await settled(page)
        await centreOn(page, id)
        await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
        await page.waitForTimeout(500)
      }
      await settled(page)
      const opened = await geometry(page)
      await page.waitForTimeout(1200)
      await page.reload()
      await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
      await page.waitForFunction(() => window.__rf.getNodes().some((n) => n.id.startsWith('d:0/s:0/')), null, { timeout: 15_000 })
        .catch(() => fail(spec, 'after a reload, what was open did not load again'))
      await settled(page)
      const back = await geometry(page)
      const same = (a, b) => JSON.stringify(a.map((n) => n.id).sort()) === JSON.stringify(b.map((n) => n.id).sort())
      if (!same(opened, back)) fail(spec, `after a reload the board holds ${back.length} nodes, not the ${opened.length} it had`)
      else ok(`a reload brings back the same board: ${back.length} nodes, d:0 and d:0/s:0 open`)
      checkGeometry(spec, back)
      await page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0' }], padding: 0.04 }))
      await page.waitForTimeout(400)
    }

    if (name === 'trace') {
      // Fed from two Finance columns, feeding one in Marketing (the estate's tiers).
      const focus = 'd:1/s:0/a:1/c:0/n:0/t:0/col:0'
      const table = 'd:1/s:0/a:1/c:0/n:0/t:0'
      const up = ['d:0/s:0/a:4/c:0/n:0/t:0', 'd:0/s:6/a:0/c:0/n:0/t:0']
      const down = 'd:2/s:0/a:0/c:0/n:0/t:0'
      await settled(page)
      await page.evaluate((t) => window.__harness.reveal(t), focus)
      const row = page.locator(`.react-flow__node [data-row-id="${CSS_ESCAPE(focus)}"]`).first()
      await row.waitFor({ timeout: 15_000 }).catch(() => fail(spec, `going to ${focus} never drew it`))
      await settled(page)
      await page.waitForTimeout(600)
      await row.click()
      await page.mouse.move(5, 995)
      await page.waitForTimeout(300)
      const drawn = async () => (await geometry(page)).map((n) => n.id).sort().join(' ')
      const board = await drawn()
      const camera = await page.evaluate(() => window.__rf.getViewport())
      await page.keyboard.press('t')
      await page.locator(`[data-row-id="${CSS_ESCAPE(focus)}"][data-trace-role="focus"]`).waitFor({ timeout: 15_000 })
        .then(() => ok('T traces the selected column'), () => fail(spec, 'T drew no trace'))
      // The walk is narrated until it is done.
      await page.waitForFunction(() => !document.querySelector('.nx-trace-stages'), null, { timeout: 30_000 })
        .catch(() => fail(spec, 'the trace’s walk never finished'))
      await page.waitForTimeout(700)
      const heads = await page.$$eval('[data-flow-column][data-hop]', (els) => Object.fromEntries(els.map((e) => [e.getAttribute('data-hop'), e.textContent.trim()])))
      if (!/^1 up/.test(heads['-1'] ?? '') || !/^Focus/.test(heads['0'] ?? '') || !/^1 down/.test(heads['1'] ?? '')) fail(spec, `its columns read ${JSON.stringify(heads)}`)
      else ok('its columns read 1 up · Focus · 1 down')
      const traced = await geometry(page)
      const x = (id) => traced.find((n) => n.id === id)?.x ?? NaN
      if (!(up.every((u) => x(u) < x(table)) && x(down) > x(table))) fail(spec, 'what feeds it is not on its left, or what it feeds not on its right')
      else ok('what feeds it sits on its left, what it feeds on its right')
      checkGeometry(spec, traced)
      if (!(await page.getByRole('region', { name: 'Trace dock' }).isVisible().catch(() => false))) fail(spec, 'no trace dock at the board’s foot')
      else ok('the trace’s dock sits at the board’s foot')
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-traced.png` })
      await axeCheck(page, spec)
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-trace-role]'), null, { timeout: 10_000 })
        .catch(() => fail(spec, 'Esc did not leave the trace'))
      await page.waitForTimeout(700)
      if (await drawn() !== board) fail(spec, 'leaving the trace did not give the board back as it was')
      else ok('Esc gives the board back as it was')
      const back = await page.evaluate(() => window.__rf.getViewport())
      if (Math.abs(back.x - camera.x) > 1 || Math.abs(back.y - camera.y) > 1 || Math.abs(back.zoom - camera.zoom) > 0.001) {
        fail(spec, `the camera came back to ${JSON.stringify(back)}, not ${JSON.stringify(camera)}`)
      } else ok('and its camera')
    }

    if (name === 'edit') {
      await openDomains(page, ['d:0', 'd:1', 'd:2'], spec)
      // Finance: one renamed (as F2 saves it), one added (as the builder stages it), one deleted (Delete).
      await harness(page, 'rename', 'd:0/s:1', 'Billing ledger')
      const added = await harness(page, 'addChild', 'd:0', 'Payments gateway')
      await centreOn(page, 'd:0/s:2')
      await press(page, page.locator('.react-flow__node[data-id="d:0/s:2"] .gx-card').first())
      await page.keyboard.press('Delete')
      // Sales: saved on the draft already. Marketing: renamed inside, then closed.
      await harness(page, 'saved', [{ id: 'd:1/s:0', status: 'modified' }, { id: 'd:1/s:1', status: 'added' }])
      await harness(page, 'rename', 'd:2/s:0', 'Partner analytics')
      await centreOn(page, 'd:2')
      // An open island closes by its own pill, at the right of its header: brought to the middle.
      await page.evaluate(() => {
        const b = document.querySelector('.react-flow__node[data-id="d:2"] .gx-chevron').getBoundingClientRect()
        const at = window.__rf.screenToFlowPosition({ x: b.x + b.width / 2, y: b.y + b.height / 2 })
        window.__rf.setCenter(at.x, at.y, { zoom: window.__rf.getZoom() })
      })
      await page.waitForTimeout(250)
      await press(page, page.locator('.react-flow__node[data-id="d:2"] .gx-chevron').first())
      // Closed, it is a card again, and may be off screen (not drawn): nothing is left inside it.
      await page.waitForFunction(() => !window.__rf.getNodes().some((n) => n.parentId === 'd:2'), null, { timeout: 10_000 })
        .catch(() => fail(spec, 'pressing d:2’s pill did not close it'))
      await settled(page)
      const staged = await harness(page, 'staged')
      if (staged.join() !== 'rename_entity,create_entity,delete_entity,rename_entity') fail(spec, `staged ${JSON.stringify(staged)}`)
      else ok('staged: two renames, a new system and a deletion')
      await page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0' }, { id: 'd:1' }, { id: 'd:2' }], padding: 0.04 }))
      await page.waitForTimeout(500)
      const marks = await changeMarks(page)
      const want = { 'd:0/s:1': 'modified:staged', [added]: 'added:staged', 'd:0/s:2': 'removed:staged', 'd:1/s:0': 'modified:committed', 'd:1/s:1': 'added:committed' }
      const wrong = Object.entries(want).filter(([id, mark]) => marks[id] !== mark)
      if (wrong.length) fail(spec, wrong.map(([id, mark]) => `${id} is marked ${marks[id] ?? 'not at all'}, not ${mark}`).join('; '))
      else ok(`each change marked on its card: ${Object.values(want).join(', ')}`)
      const unmarked = Object.keys(marks).filter((id) => !(id in want))
      if (unmarked.length) fail(spec, `marked though unchanged: ${unmarked.slice(0, 3).join(', ')}`)
      if ((await page.evaluate((id) => window.__rf.getNode(id)?.parentId, added)) !== 'd:0') fail(spec, 'the new system is not drawn inside Finance')
      else ok('the new system is drawn inside Finance')
      const struck = await page.evaluate(() => getComputedStyle(document.querySelector('.react-flow__node[data-id="d:0/s:2"] .gx-name')).textDecorationLine)
      if (!struck.includes('line-through')) fail(spec, `the deleted system's name reads ${struck}, not struck through`)
      else ok('the deleted system’s name is struck through')
      if (await page.locator('.react-flow__node[data-id="d:2"] .gx-changed-inside').count() !== 1) fail(spec, 'closed, Marketing does not say it changed inside')
      else if (await page.locator('.gx-changed-inside').count() !== 1) fail(spec, 'another container says it changed inside')
      else ok('closed, Marketing says it changed inside — and no other container does')
      checkGeometry(spec, await geometry(page))
    }

    if (name === 'grip') {
      await openDomains(page, ['d:0', 'd:1'], spec)
      const moved = 'd:0/s:3'
      await between(page, [moved, 'd:1'])
      const grip = await toolOf(page, moved, '[aria-label$="to another parent"]').catch(() => null)
      if (!grip) fail(spec, `pointing at ${moved} offered no grip`)
      else {
        const g = await grip.boundingBox()
        await page.mouse.move(g.x + g.width / 2, g.y + g.height / 2)
        await page.mouse.down()
        // Over Sales' header, clear of the systems it holds.
        const target = await page.locator('.react-flow__node[data-id="d:1"]').boundingBox()
        await page.mouse.move(target.x + Math.min(target.width / 2, 420), target.y + 26, { steps: 16 })
        const hint = page.locator('[data-drop-hint]')
        await hint.waitFor({ timeout: 5000 }).catch(() => {})
        const says = await hint.textContent().catch(() => '')
        if ((await hint.getAttribute('data-drop-hint').catch(() => null)) !== 'data' || !/Move inside Sales.*changes the data/.test(says)) fail(spec, `held over Sales, the chip reads “${says}”`)
        else ok(`held over Sales, the chip reads “${says.trim()}”`)
        if (await page.locator('.react-flow__node[data-id="d:1"][data-gx-drop="data"]').count() !== 1) fail(spec, 'Sales is not ringed as where it would go')
        else ok('Sales is ringed as where it would go')
        if (!(await page.getByTestId('grip-ghost').isVisible())) fail(spec, 'no ghost of the card under the pointer')
        await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-held.png` })
        await page.mouse.up()
        await page.waitForFunction((id) => window.__rf.getNode(id)?.parentId === 'd:1', moved, { timeout: 10_000 })
          .then(() => ok('let go, it is drawn inside Sales'), () => fail(spec, 'let go, it is not drawn inside Sales'))
        const staged = await harness(page, 'staged')
        if (staged.join() !== 'move_entity') fail(spec, `staged ${JSON.stringify(staged)}, not one move`)
        else ok('one move staged')
        if (await page.locator('[data-drop-hint], [data-gx-drop], [data-gx-gesture]').count()) fail(spec, 'the chip, ring or gesture outlived the drop')
        await settled(page)
        await page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0' }, { id: 'd:1' }], padding: 0.04 }))
        await page.waitForTimeout(500)
        checkGeometry(spec, await geometry(page))
      }
    }

    if (name === 'connect') {
      await openDomains(page, ['d:0', 'd:1'], spec)
      const from = 'd:0/s:3'
      const to = 'd:1/s:2'
      await between(page, [from, to])
      const handle = await toolOf(page, from, 'button[data-connect-handle]').catch(() => null)
      if (!handle) fail(spec, `pointing at ${from} offered no link handle`)
      else {
        const h = await handle.boundingBox()
        await page.mouse.move(h.x + h.width / 2, h.y + h.height / 2)
        await page.mouse.down()
        const target = await page.locator(`.react-flow__node[data-id="${to}"]`).boundingBox()
        await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 16 })
        await page.waitForTimeout(300)
        if (await page.locator('[data-gx-gesture="connect"]').count() !== 1) fail(spec, 'the board does not say a link is in hand')
        else ok('a link in hand: the board aims, its lines seen through')
        await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-drag.png` })
        await page.mouse.up()
        const picker = page.getByRole('heading', { name: 'Connect', exact: true })
        await picker.waitFor({ timeout: 5000 }).then(() => ok('dropped on a system of Sales, two types fit: the picker asks which'), () => fail(spec, 'no picker asked which type'))
        for (const type of ['Flows to', 'Feeds']) {
          if (await page.getByRole('button', { name: new RegExp(`^${type}`) }).count() !== 1) fail(spec, `the picker offers no ${type}`)
        }
        await page.waitForTimeout(250)
        await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-picker.png` })
        await page.getByRole('button', { name: /^Flows to/ }).click()
        const staged = await harness(page, 'staged')
        if (staged.join() !== 'create_edge') fail(spec, `staged ${JSON.stringify(staged)}, not one link`)
        else ok('one link staged')
        await page.waitForSelector('.gx-line[data-line-change="added"]', { timeout: 10_000 })
          .then(() => ok('its line is drawn, marked new'), () => fail(spec, 'no line drawn marked new'))
        await page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0' }, { id: 'd:1' }], padding: 0.04 }))
        await page.waitForTimeout(500)
        checkGeometry(spec, await geometry(page))
      }
    }

    if (name === 'review') {
      await openDomains(page, ['d:0'], spec)
      await harness(page, 'rename', 'd:0/s:1', 'Billing ledger')
      await harness(page, 'addChild', 'd:0', 'Payments gateway')
      await page.waitForTimeout(300)
      await page.getByRole('button', { name: /^Review & Save/ }).click()
      const panel = page.getByRole('dialog', { name: 'Review & Save Changes' })
      await panel.waitFor({ timeout: 5000 }).then(() => ok('Review & Save opens the panel over the board'), () => fail(spec, 'Review & Save opened no panel'))
      await page.waitForTimeout(600)
      if (!(await panel.getByRole('button', { name: 'Save 2 changes' }).isVisible().catch(() => false))) fail(spec, 'the panel does not offer to save the 2 changes')
      else ok('it lists the 2 changes, and offers to save them')
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-open.png` })
      await page.keyboard.press('Escape')
      await panel.waitFor({ state: 'hidden', timeout: 5000 }).then(() => ok('Esc closes it'), () => fail(spec, 'Esc did not close the panel'))
    }

    if (name === 'large-draft') {
      // Closed cards count what they hold saved on the draft: the server's counts, asked about the
      // closed cards drawn (the harness's: each container shares its count out among its children).
      const counts = () => page.$$eval('.react-flow__node[data-id] [data-changes-inside]', (els) => els.map((el) => {
        const node = el.closest('.react-flow__node')
        return { id: node.getAttribute('data-id'), text: el.textContent.trim(), open: node.querySelector('.gx-chevron')?.getAttribute('aria-expanded') === 'true' }
      }))
      await settled(page)
      await page.waitForSelector('.react-flow__node [data-changes-inside]', { timeout: 10_000 })
        .then(() => ok('closed cards say how many saved changes they hold'), () => fail(spec, 'no closed card shows the changes inside it'))
      const top = await counts()
      const tenth = top.find((c) => c.id === 'd:10')
      if (tenth?.text !== '1.7K') fail(spec, `Domain 10's count reads ${JSON.stringify(tenth)}, not 1.7K`)
      else ok(`${top.length} closed cards at the top count theirs, past a thousand shortly (1.7K)`)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-top.png` })
      // Opened, a domain's count goes, and the systems it draws say theirs.
      await openDomains(page, ['d:7'], spec)
      await page.waitForSelector('.react-flow__node[data-id^="d:7/"] [data-changes-inside]', { timeout: 10_000 })
        .then(() => ok('the systems drawn inside an opened card count theirs'), () => fail(spec, 'no system inside the opened domain shows its count'))
      if ((await counts()).some((c) => c.open)) fail(spec, 'an open card still shows a count of the changes inside it')
      // The pointer off the board, so nothing is lit over the rest.
      await page.mouse.move(2, 2)
      await page.waitForTimeout(300)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-open.png` })
      // Review & Save with nothing staged: what the draft holds, by its total, and Publish.
      await page.getByRole('button', { name: /^Review & Save/ }).click({ timeout: 5000 })
        .catch(() => fail(spec, 'Review & Save cannot be pressed with nothing staged on a draft that holds changes'))
      const panel = page.getByRole('dialog', { name: 'Review & Save Changes' })
      await panel.waitFor({ timeout: 5000 }).then(() => ok('Review & Save opens with nothing staged'), () => fail(spec, 'Review & Save opened no panel'))
      if (!(await panel.getByText(/250,000 changes/).first().isVisible().catch(() => false))) fail(spec, 'the panel does not say the draft holds 250,000 changes')
      else ok('it says what the draft holds, by its total')
      if (!(await panel.getByRole('button', { name: /Publish this draft/ }).isVisible().catch(() => false))) fail(spec, 'the panel offers no Publish')
      else ok('and offers to publish it')
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-review.png` })
      await page.keyboard.press('Escape')
    }

    if (name === 'rules') {
      await settled(page)
      // The top level: Finance and Marketing tinted (Gold tier), Sales framed dashed (Needs review).
      const sorted = (looks) => JSON.stringify(Object.entries(looks).sort())
      const top = await ruleLooks(page)
      const wantTop = { 'd:0': 'fill', 'd:1': 'dashed', 'd:2': 'fill' }
      if (sorted(top) !== sorted(wantTop)) fail(spec, `the top level wears ${JSON.stringify(top)}, not ${JSON.stringify(wantTop)}`)
      else ok('Finance and Marketing tinted, Sales framed dashed — and no other domain')
      const facts = await page.locator('.react-flow__node[data-id="d:0"] .gx-facts').textContent().catch(() => '')
      if (!facts.includes('Gold tier')) fail(spec, `Finance's facts line reads “${facts}”, naming no rule`)
      else ok('Finance names its rule in its facts line')
      await page.waitForSelector('[data-line-rule]', { timeout: 10_000 })
        .then(() => ok('a relationship rule styles the lines it matches'), () => fail(spec, 'no line wears a relationship rule'))
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-top.png` })
      // A path opened down to a table: the system (tinted), the application (a dashed frame), the
      // table (tinted) and its rows — created_at tinted, amount framed.
      const table = 'd:0/s:1/a:2/c:0/n:0/t:0'
      await openChain(page, spec, table.split('/').map((_, i, steps) => steps.slice(0, i + 1).join('/')))
      await settled(page)
      await page.evaluate((id) => window.__rf.fitView({ nodes: [{ id }], padding: 0.1 }), 'd:0/s:1')
      await page.waitForTimeout(500)
      const path = await ruleLooks(page)
      const wantPath = { 'd:0/s:1': 'fill', 'd:0/s:1/a:2': 'dashed', [table]: 'fill', [`${table}/col:1`]: 'fill', [`${table}/col:3`]: 'dashed' }
      const wrong = Object.entries(wantPath).filter(([id, look]) => path[id] !== look)
      if (wrong.length) fail(spec, wrong.map(([id, look]) => `${id} wears ${path[id] ?? 'no look'}, not ${look}`).join('; '))
      else ok('down the path: the system tinted, the application framed, the table and its rows in their rules’ looks')
      checkGeometry(spec, await geometry(page))
    }

    if (name === 'status') {
      // Every roll-up came back short under the store's memory limit: a banner says so, in the stack
      // over the board — which it pushes down, never covers.
      await page.getByTestId('canvas-read-pressure-banner').waitFor({ timeout: 15_000 })
        .then(() => ok('a banner says the roll-ups came back short'), () => fail(spec, 'no banner said the roll-ups came back short'))
      const placed = await page.evaluate(() => {
        const banner = document.querySelector('[data-testid="canvas-read-pressure-banner"]')
        return {
          inStack: !!document.querySelector('[data-canvas-status-stack]')?.contains(banner),
          bannerBottom: banner?.getBoundingClientRect().bottom ?? NaN,
          boardTop: document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect().top ?? NaN,
        }
      })
      if (!placed.inStack) fail(spec, 'the banner is not in the status stack')
      else if (!(placed.bannerBottom <= placed.boardTop + 0.5)) fail(spec, `the banner (to ${placed.bannerBottom} px) lies over the board (from ${placed.boardTop} px)`)
      else ok('it sits in the stack, the board below it')
      // A system deleted from the data: its notice, with Undo, is what Data loads lists.
      await openDomains(page, ['d:0'], spec)
      await centreOn(page, 'd:0/s:2')
      await press(page, page.locator('.react-flow__node[data-id="d:0/s:2"] .gx-card').first())
      await page.keyboard.press('Delete')
      // Another selected — the trail names where it sits — and C, to link from it: the pill and the
      // trail share the stack's activity lane, the pill first.
      await centreOn(page, 'd:0/s:1')
      await press(page, page.locator('.react-flow__node[data-id="d:0/s:1"] .gx-card').first())
      await page.keyboard.press('c')
      await page.locator('[data-connect-ui]').first().waitFor({ timeout: 5000 }).catch(() => fail(spec, 'C armed no link'))
      const lane = await page.evaluate(() => {
        const activity = document.querySelector('[data-canvas-status-activity]')
        const pill = document.querySelector('[data-connect-ui]')
        const trail = document.querySelector('[aria-label="Where the selection is"]')
        return {
          pill: !!pill && !!activity?.contains(pill),
          trail: !!trail && !!activity?.contains(trail),
          first: !!pill && !!trail && !!(pill.compareDocumentPosition(trail) & Node.DOCUMENT_POSITION_FOLLOWING),
        }
      })
      if (!lane.pill || !lane.trail) fail(spec, `the activity lane holds ${lane.pill ? 'the pill' : 'no pill'} and ${lane.trail ? 'the trail' : 'no trail'}`)
      else if (!lane.first) fail(spec, 'the trail comes before the pill')
      else ok('the connect pill and the trail share the stack’s activity lane, the pill first')
      // Down the dock at the bottom right: the tab's memory (pinned), Data loads, then the map.
      const dock = page.locator('[data-board-dock]')
      const at = (locator) => locator.boundingBox({ timeout: 5000 }).catch(() => null)
      const gauge = await at(dock.getByText('Memory', { exact: true }))
      const loads = await at(dock.getByRole('button', { name: /Data loads/ }))
      const map = await at(dock.getByRole('region', { name: 'Map of the board' }))
      if (!gauge || !loads || !map) fail(spec, `the dock lacks ${[!gauge && 'the memory gauge', !loads && 'Data loads', !map && 'the map'].filter(Boolean).join(', ')}`)
      else if (!(gauge.y < loads.y && loads.y < map.y)) fail(spec, 'the dock does not read memory, Data loads, then the map')
      else ok('the dock holds the tab’s memory, Data loads and the map, top to bottom')
      checkGeometry(spec, await geometry(page))
    }

    if (name === 'empty') {
      const said = page.getByRole('heading', { name: /Start building|Start your model|is empty/ })
      if (flags.includes('failed')) {
        // The load failed: the router's overlay tells that, never the board.
        await page.waitForTimeout(1500)
        if (await said.count()) fail(spec, `over a load that failed, the board says “${await said.first().textContent()}”`)
        else ok('over a load that failed, the board says nothing of being empty')
      } else {
        await page.getByRole('heading', { name: 'Start building Enterprise estate' }).waitFor({ timeout: 10_000 })
          .then(() => ok('a blank model opens on “Start building”'), () => fail(spec, 'a blank model opened on no “Start building”'))
        if (!(await page.getByRole('button', { name: /^Start building/ }).isVisible().catch(() => false))) fail(spec, 'it offers no Start building')
        if (await said.count() !== 1) fail(spec, `the board says ${await said.count()} things of being empty`)
      }
    }

    if (name === 'filter') {
      // A table of 150 columns, opened: its first page brought 100 of them.
      await openChain(page, spec)
      const table = CHAIN.at(-1)
      await settled(page)
      await centreOn(page, table)
      const tool = await toolOf(page, table, 'button[aria-label^="Filter columns of"]').catch(() => null)
      if (!tool) fail(spec, `pointing at ${table} offered no Filter columns`)
      else {
        await tool.click()
        const box = page.getByRole('textbox', { name: /^Column filter for/ })
        await box.fill('risk')
        // The four its first page brought, then the two the server found past it: six, by name.
        const rows = () => page.$$eval(`.react-flow__node[data-id="${CSS_ESCAPE(table)}"] [data-row-id] .gx-row-name`, (els) => els.map((e) => e.textContent))
        await page.waitForFunction((t) => document.querySelectorAll(`.react-flow__node[data-id="${t}"] [data-row-id]`).length === 6, table, { timeout: 10_000 }).catch(() => {})
        const names = await rows()
        if (names.length !== 6 || !names.every((n) => n.includes('risk'))) fail(spec, `it lists ${JSON.stringify(names)}, not the six risk_band columns`)
        else ok(`it lists the six that match: ${names.join(', ')}`)
        const count = await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(table)}"] .gx-match-count`).textContent().catch(() => '')
        if (!/6 of 150 match/.test(count)) fail(spec, `its footer reads “${count}”`)
        else ok(`its footer reads “${count.trim()}”`)
        await box.press('Enter')
        const chip = await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(table)}"] .gx-filter-chip`).textContent().catch(() => '')
        if (!chip.includes('risk')) fail(spec, 'Enter kept no filter on its type line')
        else ok('Enter keeps it, a chip on the type line')
        await settled(page)
        checkGeometry(spec, await geometry(page))
        await page.evaluate((id) => window.__rf.fitView({ nodes: [{ id }], padding: 0.25, maxZoom: 1.2 }), table)
        await page.waitForTimeout(400)
      }
    }

    if (name === 'isolate') {
      await settled(page)
      const topIds = () => page.evaluate(() => window.__rf.getNodes().filter((n) => !n.parentId).map((n) => n.id).sort().join(' '))
      const before = await topIds()
      const box = page.getByRole('combobox', { name: 'Search this view' })
      await box.click()
      await box.fill('fx_rates_1')
      await page.waitForFunction(() => document.querySelector('[data-testid="graph-board"]')?.getAttribute('data-gx-search') === 'on', null, { timeout: 15_000 })
        .catch(() => fail(spec, 'the search never marked the board'))
      await page.waitForTimeout(400)
      // Show only, from the search's token.
      await page.getByRole('button', { name: /^Highlighting/ }).click()
      await page.getByRole('radio', { name: 'Show only' }).click()
      await page.getByRole('button', { name: /^Showing only/ }).click()
      await page.waitForFunction((n) => window.__rf.getNodes().filter((x) => !x.parentId).length < n, before.split(' ').length, { timeout: 10_000 })
        .catch(() => fail(spec, 'Show only left the board as it was'))
      await settled(page)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.1 }))
      await page.waitForTimeout(400)
      // Drawn (on screen, every one of them): only what holds matches; told on a tile, what was
      // left out.
      const unmatched = (parent) => page.evaluate((parent) => window.__rf.getNodes()
        .filter((n) => (n.parentId ?? null) === parent && !n.id.startsWith('more:'))
        .map((n) => n.id)
        .filter((id) => !document.querySelector(`.react-flow__node[data-id="${id}"] :is(.gx-match-badge, .gx-match)`)), parent)
      const leftOut = (parent) => page.locator(`.react-flow__node[data-id="more:${parent ?? '__top__'}"] .gx-more`).innerText({ timeout: 3000 })
        .then((text) => text.replace(/\s*\n+\s*/g, ' · '), () => '')
      const stray = await unmatched(null)
      const told = await leftOut(null)
      if (stray.length) fail(spec, `drawn though they show no match: ${stray.slice(0, 3).join(', ')}`)
      else if (!told.includes('left out')) fail(spec, `the top's tile reads “${told}”`)
      else ok(`the top keeps what holds matches; its tile says “${told.trim()}”`)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-top.png` })
      // Inside a domain too.
      const domain = (await topIds()).split(' ').find((id) => !id.startsWith('more:'))
      await openDomains(page, [domain], spec)
      await settled(page)
      await page.evaluate((id) => window.__rf.fitView({ nodes: [{ id }], padding: 0.06 }), domain)
      await page.waitForTimeout(400)
      const strayInside = await unmatched(domain)
      const toldInside = await leftOut(domain)
      if (strayInside.length) fail(spec, `inside ${domain}, drawn though they show no match: ${strayInside.slice(0, 3).join(', ')}`)
      else if (!toldInside.includes('left out')) fail(spec, `inside ${domain}, its tile reads “${toldInside}”`)
      else ok(`inside ${domain} too; its tile says “${toldInside.trim()}”`)
      checkGeometry(spec, await geometry(page))
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-inside.png` })
      // Highlight gives the board back.
      await page.getByRole('button', { name: /^Showing only/ }).click()
      await page.getByRole('radio', { name: 'Highlight' }).click()
      await page.getByRole('button', { name: /^Highlighting/ }).click()
      await page.waitForFunction((ids) => window.__rf.getNodes().filter((n) => !n.parentId).map((n) => n.id).sort().join(' ') === ids, before, { timeout: 10_000 })
        .then(() => ok('Highlight gives the top level back as it was'), () => fail(spec, 'Highlight did not give the top level back'))
      await settled(page)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.06 }))
      await page.waitForTimeout(400)
    }

    if (name === 'shortcuts') {
      await settled(page)
      await centreOn(page, 'd:0')
      await press(page, page.locator('.react-flow__node[data-id="d:0"] .gx-card').first())
      // ? lists the board's keys — no edit keys on Published.
      await page.keyboard.press('?')
      const list = page.getByRole('dialog', { name: 'Keyboard shortcuts' })
      await list.waitFor({ timeout: 5000 }).then(() => ok('? lists the board’s keys'), () => fail(spec, '? listed no keys'))
      for (const key of ['Fit the board', 'Trace what is selected']) {
        if (!(await list.getByText(key, { exact: true }).count())) fail(spec, `the list lacks “${key}”`)
      }
      if (await list.getByText('New entity', { exact: true }).count()) fail(spec, 'it lists the edit keys on Published')
      else ok('no edit keys on Published')
      await page.waitForTimeout(300)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-list.png` })
      // Esc closes the list, and nothing else: the card stays selected.
      await page.keyboard.press('Escape')
      await list.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => fail(spec, 'Esc did not close the list'))
      if (!(await page.locator('.react-flow__node[data-id="d:0"] .gx-selected').count())) fail(spec, 'Esc let go of the selection too')
      else ok('Esc closes the list, and only the list')
      // ⌘0 frames the board as the zoom pill's Fit does — from 200%.
      await page.getByRole('button', { name: 'Fit the board' }).click()
      await page.waitForTimeout(500)
      const fitted = await page.evaluate(() => window.__rf.getViewport())
      await page.evaluate(() => window.__rf.setViewport({ x: 0, y: 0, zoom: 2 }))
      await page.waitForTimeout(300)
      await page.keyboard.press('Control+0')
      await page.waitForFunction((v) => {
        const now = window.__rf.getViewport()
        return Math.abs(now.zoom - v.zoom) < 0.001 && Math.abs(now.x - v.x) < 1 && Math.abs(now.y - v.y) < 1
      }, fitted, { timeout: 5000 })
        .then(() => ok('⌘0 frames the board as Fit does'), async () => fail(spec, `⌘0 left the camera at ${JSON.stringify(await page.evaluate(() => window.__rf.getViewport()))}, not ${JSON.stringify(fitted)}`))
    }

    if (name === 'alias') {
      // An application two systems hold: opened in its own system first, it is drawn there, and as
      // an alias in the other, which says where the card is — in Islands and in Tree, as a closed
      // card. Flow draws no alias: the card appears once, with its path.
      const shared = 'd:0/s:0/a:0'
      const alias = `alias:d:0/s:1:${shared}`
      await openDomains(page, ['d:0', 'd:0/s:0', 'd:0/s:1'], spec)
      const drawn = () => page.evaluate(({ shared, alias }) => ({
        cards: window.__rf.getNodes().filter((n) => n.id === shared).length,
        in: window.__rf.getInternalNode(shared)?.parentId ?? null,
        alias: !!window.__rf.getInternalNode(alias),
      }), { shared, alias })
      const both = () => page.evaluate(() => window.__rf.fitView({ nodes: [{ id: 'd:0/s:0' }, { id: 'd:0/s:1' }], padding: 0.08 }))
      let now = await drawn()
      if (now.cards !== 1 || now.in !== 'd:0/s:0' || !now.alias) fail(spec, `${shared}: drawn ${now.cards}× (in ${now.in}); its alias in d:0/s:1 ${now.alias ? 'drawn' : 'not drawn'}`)
      else ok(`${shared} is drawn once, in d:0/s:0, and as an alias in d:0/s:1`)
      // The navigator lists it once too, and in d:0/s:1 a row saying where it is.
      const says = (await page.locator(`[role="treeitem"][data-row="${CSS_ESCAPE(alias)}"]`).first().innerText({ timeout: 5000 }).catch(() => '')).replace(/\s+/g, ' ').trim()
      const rows = await page.locator(`[role="treeitem"][data-row="${CSS_ESCAPE(shared)}"]`).count()
      if (rows !== 1 || !/in Payments Hub/.test(says)) fail(spec, `the navigator lists ${shared} ${rows}×, and in d:0/s:1 says “${says}”`)
      else ok(`the navigator lists it once, and in d:0/s:1 a row: “${says}”`)
      // Read where a reader would: up close (off screen, the board draws none of it).
      await centreOn(page, alias, 1)
      await page.waitForTimeout(300)
      const card = (await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(alias)}"]`).innerText({ timeout: 5000 }).catch(() => '')).replace(/\s+/g, ' ').trim()
      if (!/Shown in/.test(card)) fail(spec, `the alias says “${card}”, not where its card is`)
      else ok(`the alias says where its card is: “${card}”`)
      checkGeometry(spec, await geometry(page))
      await page.getByRole('radio', { name: 'Tree' }).click()
      await page.waitForTimeout(800)
      now = await drawn()
      if (now.cards !== 1 || !now.alias) fail(spec, `in Tree: ${shared} drawn ${now.cards}×; its alias ${now.alias ? 'drawn' : 'not drawn'}`)
      else ok('in Tree too: the card once, and its alias in the other system')
      await checkTree(page, spec)
      checkGeometry(spec, await geometry(page), { nested: false })
      await both()
      await page.mouse.move(5, 995)
      await page.waitForTimeout(400)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-tree.png` })
      await page.getByRole('radio', { name: 'Flow' }).click()
      await page.waitForTimeout(800)
      now = await drawn()
      if (now.cards !== 1 || now.alias) fail(spec, `in Flow: ${shared} drawn ${now.cards}×, ${now.alias ? 'and an alias' : 'no alias'}`)
      else ok('Flow draws the card once, and no alias')
      // Islands again, for the board's own picture.
      await page.getByRole('radio', { name: 'Islands' }).click()
      await page.waitForTimeout(800)
      await both()
      await page.waitForTimeout(400)
    }

    if (name === 'pause') {
      // 22 domains of 100 systems: Open level opens the 20 nearest — 2,000 entities, its checkpoint
      // — and asks before the rest. Paused, the board is not busy (Open level would start afresh),
      // and the notice's Load 2,000 more goes on: the other 2 open.
      await settled(page)
      const opened = () => page.evaluate(() => window.__rf.getNodes().filter((n) => /^d:\d+$/.test(n.id) && n.data?.entity?.expanded).length)
      const level = page.getByRole('button', { name: /Open level/ }).first()
      await press(page, level)
      await page.getByText(/^Paused opening/).first().waitFor({ timeout: 30_000 })
        .then(() => ok('Open level stops at its checkpoint and asks'), () => fail(spec, 'Open level never paused'))
      await settled(page)
      const first = await opened()
      if (first !== 20) fail(spec, `${first} domains open at the checkpoint, not 20`)
      else ok('20 domains open at the checkpoint (2,000 loaded), 2 waiting')
      if (!(await level.isEnabled())) fail(spec, 'Open level is disabled while the run is paused')
      else ok('paused, Open level can be pressed again')
      // Its 2,000 entities land at once: one task longer than the dev build's budget — said here,
      // and the budget holds for the rest. graph-scale times that landing on the production build,
      // against PS2's targets (scale-fanout's "open level").
      const landing = await page.evaluate(() => window.__longest)
      console.log(`  · the landing of 2,000: a ${landing.toFixed(0)} ms task (dev build)`)
      await page.evaluate(() => { window.__longest = 0 })
      await page.evaluate(() => window.__rf.fitView({ padding: 0.04 }))
      await page.mouse.move(5, 995)
      await page.waitForTimeout(400)
      await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-paused.png` })
      await page.getByRole('button', { name: 'Load 2,000 more' }).first().click()
      await page.waitForFunction(() => window.__rf.getNodes().filter((n) => /^d:\d+$/.test(n.id) && n.data?.entity?.expanded).length === 22, null, { timeout: 30_000 })
        .then(() => ok('Load 2,000 more opens the other 2'), async () => fail(spec, `after Load 2,000 more, ${await opened()} of 22 domains open`))
      await settled(page)
      // And its 200 land on a board drawing 2,000: said too.
      const more = await page.evaluate(() => window.__longest)
      console.log(`  · the landing of 200 more, with 2,000 drawn: a ${more.toFixed(0)} ms task (dev build)`)
      await page.evaluate(() => { window.__longest = 0 })
      checkGeometry(spec, await geometry(page))
      await page.evaluate(() => window.__rf.fitView({ padding: 0.04 }))
      await page.waitForTimeout(400)
    }

    if (name === 'keyboard') {
      await settled(page)
      await page.waitForTimeout(700)
      // From the page's start, Tab as a reader does until the board takes focus: on a card.
      const focusedCard = () => page.evaluate(() => {
        const el = document.activeElement
        return el?.classList.contains('react-flow__node') ? el.getAttribute('data-id') : null
      })
      let presses = 0
      let card = null
      while (!card && presses < 80) {
        await page.keyboard.press('Tab')
        presses += 1
        card = await focusedCard()
      }
      if (!card) fail(spec, `${presses} presses of Tab never reached a card`)
      else ok(`Tab reaches the board in ${presses} presses, on ${card}`)
      if (card) {
        // The ring's width on screen: its outline, times the zoom.
        const ring = () => page.evaluate(() => {
          const el = document.activeElement
          if (!el?.classList.contains('react-flow__node')) return null
          const width = parseFloat(getComputedStyle(el, '::after').outlineWidth)
          return { shown: el.matches(':focus-visible'), px: width * window.__rf.getViewport().zoom }
        })
        // At 100% (before any zoom out), 55%, 25% — and at 100% again, after them.
        for (const [zoom, label] of [[1, null], [0.55, 'mid'], [0.25, 'far'], [1, 'near']]) {
          await centreOn(page, card, zoom)
          await page.waitForTimeout(250)
          const r = await ring()
          if (!r?.shown) fail(spec, `at ${Math.round(zoom * 100)}% the card lost its ring (${JSON.stringify(r)})`)
          else if (r.px < 2 || r.px > 3.5) fail(spec, `at ${Math.round(zoom * 100)}% the ring is ${r.px.toFixed(2)} px wide on screen`)
          else ok(`at ${Math.round(zoom * 100)}%${label === 'near' ? ' again' : ''}, the ring is ${r.px.toFixed(2)} px wide on screen`)
          if (label) {
            const box = await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(card)}"]`).boundingBox()
            const pad = 48
            if (box) await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-${label}.png`, clip: { x: box.x - pad, y: box.y - pad, width: box.width + 2 * pad, height: box.height + 2 * pad } })
          }
        }
        // ↓ takes the focus — and the selection — to the next card, bringing it on screen first.
        await page.keyboard.press('ArrowDown')
        await page.waitForFunction((id) => {
          const el = document.activeElement
          return el?.classList.contains('react-flow__node') && el.getAttribute('data-id') !== id
        }, card, { timeout: 5000 }).catch(() => {})
        await page.waitForTimeout(300)
        const next = await focusedCard()
        const selected = next && await page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(next)}"] .gx-selected`).count()
        if (!next || next === card || !selected) fail(spec, `↓ left the focus on ${next}, selected: ${!!selected}`)
        else ok(`↓ takes the focus and the selection on, to ${next}`)
        // Shift+F10: its menu, focus in it; Esc: back to the card.
        await page.keyboard.press('Shift+F10')
        const inMenu = await page.waitForFunction(() => !!document.activeElement?.closest('[role="menu"]'), null, { timeout: 5000 }).then(() => true, () => false)
        if (!inMenu) fail(spec, 'Shift+F10 put no focus in a menu')
        else ok('Shift+F10 opens the card’s menu, focus in it')
        await page.keyboard.press('Escape')
        await page.waitForFunction((id) => document.activeElement?.getAttribute('data-id') === id, next, { timeout: 5000 })
          .then(() => ok('Esc gives the focus back to the card'), () => fail(spec, 'Esc did not give the focus back to the card'))
      }
    }

    if (name === 'map') {
      // The board's own map: its boxes, and the camera's frame, which follows the camera; a click
      // on a card there goes to the card.
      await openDomains(page, ['d:0', 'd:1'], spec)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.04 }))
      await page.waitForTimeout(400)
      const read = () => page.evaluate(() => {
        const svg = document.querySelector('svg.gx-map')
        return {
          boxes: [...(svg?.querySelectorAll('path:not(.gx-map__mask)') ?? [])].filter((p) => (p.getAttribute('d') ?? '').length > 2).length,
          frame: svg?.querySelector('.gx-map__mask')?.getAttribute('d') ?? '',
        }
      })
      const before = await read()
      if (!before.boxes) fail(spec, 'the map draws none of the board')
      else ok(`the map draws the board (${before.boxes} paths)`)
      await centreOn(page, 'd:1', 1.2)
      await page.waitForTimeout(300)
      if ((await read()).frame === before.frame) fail(spec, 'the camera moved, and the map’s frame did not')
      else ok('the map’s frame follows the camera')
      // d:0's header, where it is on the map: pressed, the board goes to d:0.
      const at = await page.evaluate(() => {
        const svg = document.querySelector('svg.gx-map')
        const [bx, by, bw] = svg.getAttribute('viewBox').split(' ').map(Number)
        const r = svg.getBoundingClientRect()
        const k = bw / r.width
        const n = window.__rf.getInternalNode('d:0')
        return { x: r.left + (n.internals.positionAbsolute.x + (n.measured?.width ?? n.width) / 2 - bx) / k, y: r.top + (n.internals.positionAbsolute.y + 20 - by) / k }
      })
      await page.mouse.click(at.x, at.y)
      await page.waitForTimeout(700)
      const centred = await page.evaluate(() => {
        const r = document.querySelector('.react-flow__node[data-id="d:0"]')?.getBoundingClientRect()
        const b = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
        return !!r && !!b && Math.abs(r.x + r.width / 2 - (b.x + b.width / 2)) < b.width / 6 && Math.abs(r.y + r.height / 2 - (b.y + b.height / 2)) < b.height / 6
      })
      if (!centred) fail(spec, 'pressing d:0 on the map did not bring the board to it')
      else ok('pressing a card on the map brings the board to it')
      await page.mouse.move(5, 995)
      await page.waitForTimeout(300)
      await page.locator('section[aria-label="Map of the board"]').first().screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}-close.png` })
    }

    if (!['zoom', 'huge', 'top', 'lines', 'system', 'columns', 'flow', 'flow-columns', 'dive', 'links', 'hover', 'focus', 'arrange', 'restore', 'where', 'reveal', 'search', 'types', 'navigator', 'morph', 'overview', 'trace', 'edit', 'grip', 'connect', 'empty', 'filter', 'isolate', 'shortcuts', 'keyboard', 'alias', 'pause', 'map'].includes(name)) {
      // Tree: the whole board; Islands: the opened domain (Flow frames itself: it draws no domain).
      await page.evaluate((tree) => window.__rf.fitView(tree ? { padding: 0.04 } : { nodes: [{ id: 'd:0' }], padding: 0.04 }), name === 'tree')
      await page.waitForTimeout(400)
    }
    // No tooltip or hover state in the picture (but for the hover fixture's).
    if (name !== 'hover') {
      await page.mouse.move(5, 995)
      await page.waitForTimeout(300)
    }
    await budgets(page, spec)
    if (['top', 'deep', 'navigator', 'keyboard'].includes(name)) await axeCheck(page, spec)
    if (errors.length) fail(spec, `console errors: ${errors.slice(0, 3).join(' | ')}`)
    await page.screenshot({ path: `${OUT}/graph-${spec.replaceAll(':', '-')}.png` })
    await page.close()
  }
} finally {
  await browser.close()
  if (vite) process.kill(-vite.pid)
}

if (failures.length) {
  console.error(`\n${failures.length} failure(s):\n  ${failures.join('\n  ')}`)
  process.exit(1)
}
console.log('\nAll fixtures held.')
